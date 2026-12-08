"""The jail a game runs in: the bwrap
command line, the seccomp filter, and finding the game's pid.

    j = Jail(root, save_dir, manifest.Manifest(...), heartbeat_fd=w, control_fd=r)
    argv, fds = j.build()        # run argv with pass_fds=fds, then j.close()
    j.start_network()           # releases the game after the filtered TAP is ready
    pid = j.game_pid(timeout)    # the game's pid outside, once bwrap has said

bwrap runs the game as the only thing in new user, pid, network, ipc, uts
and cgroup namespaces: /usr read-only, the cart's tree read-only at /app,
its saves at /save, shared downloads at /data, its shader cache at /var/cache/mesa (when it's given
one), a tmpfs /tmp, the GPU's nodes, its pads (the clones in
/dev/couchmix-pads, as /dev/input), the Wayland and PipeWire PulseAudio
(pulse/native) sockets, the shim, and nothing else. No capabilities, and a
seccomp filter on top. Needs bubblewrap and python3-seccomp. Online launches
also use pasta, iproute2 and libnftables to configure the private network.

Its add-ons (docs/DEVELOPING.md, "Add-ons") are read-only at
/addons/<add-on id>: /addons is there for every game, maybe empty,
COUCHMIX_ADDONS_DIR says where, and it's never on LD_LIBRARY_PATH: an
add-on is data.
"""

import errno
import glob
import json
import os
import pwd
import select
import stat
import threading
import time

from runner import hardware, manifest as mf, network as game_network, wayland
from runner.saves import DATA_CAP

try:
    import seccomp
except ImportError:  # the Mac's Python: build() needs it, the rest doesn't
    seccomp = None

HERE = os.path.dirname(os.path.abspath(__file__))
BWRAP = "bwrap"
JAIL_SHIM = "/run/couchmix/couchmix-shim.so"
TMP_BYTES = 256 << 20
RUN_BYTES = 16 << 20
# The game's own cache directory (the supervisor's caches/<id>/), split into
# two subdirectories bound separately into the jail:
#   mesa/ -> /var/cache/mesa (MESA_SHADER_CACHE_DIR, capped by Mesa at 128 MiB)
#   xdg/  -> /var/cache/xdg  (XDG_CACHE_HOME, for engines/libraries that follow XDG)
# Both are kept across launches, shared across profiles, not counted in saves,
# not synced, and cleared when the game is removed. Combined size is capped at
# CACHE_CAP; anything past it ends the game (cache_too_large) and clears it.
JAIL_CACHE = "/var/cache/mesa"
JAIL_XDG_CACHE = "/var/cache/xdg"
CACHE_MESA_MAX = "128M"
CACHE_CAP = 256 << 20
# The game's pads: couchmix-input's clones of the real ones, whose nodes are
# made here (console/input/virtualpad.py). The jail's /dev/input is this, so
# a game never sees a real pad or a keyboard.
PADS_DIR = "/dev/couchmix-pads"
APP_ID = "couchmix-game"
# A game's add-ons: each read-only at /addons/<its id>. At most ADDONS_MAX.
JAIL_ADDONS = "/addons"
ADDONS_MAX = 32

# Where the shim is looked for, first found wins.
SHIM_PLACES = (
    os.path.join(HERE, "couchmix-shim.so"),
    os.path.expanduser("~/couchmix/lib/couchmix-shim.so"),
    "/usr/local/lib/couchmix/couchmix-shim.so",
)

# Files from the host's /etc a game's libraries read.
ETC = ("/etc/ld.so.cache", "/etc/localtime", "/etc/drirc", "/etc/fonts", "/etc/alsa",
       "/etc/gai.conf", "/etc/vulkan", "/etc/ssl/certs")

# What Mesa needs to find the GPU from its render node (libdrm reads the
# device's sysfs entry). Read-only.
SYSFS = ("/sys/dev/char", "/sys/devices", "/sys/class/drm", "/sys/bus/platform")

# Passed on from the runner's own environment.
PASS_PREFIXES = ("SDL_", "MESA_", "LIBGL_", "GALLIUM_", "EGL_", "LC_", "V3D_", "PAN_", "PANFROST_")
PASS_KEYS = ("LANG", "LANGUAGE", "TZ", "COUCHMIX_VRAM_BUDGET")

# The seccomp filter: allow by default, deny these (Flatpak's list, plus
# io_uring, whose operations seccomp can't see). (syscall, errno, why)
DENY = (
    ("io_uring_setup", errno.ENOSYS, "io_uring bypasses seccomp"),
    ("io_uring_enter", errno.ENOSYS, "io_uring bypasses seccomp"),
    ("io_uring_register", errno.ENOSYS, "io_uring bypasses seccomp"),
    ("clone3", errno.ENOSYS, "its flags are behind a pointer: glibc falls back to clone"),
    ("ptrace", errno.EPERM, "another process's memory"),
    ("process_vm_readv", errno.EPERM, "another process's memory"),
    ("process_vm_writev", errno.EPERM, "another process's memory"),
    ("mount", errno.EPERM, "mounts"),
    ("umount2", errno.EPERM, "mounts"),
    ("pivot_root", errno.EPERM, "mounts"),
    ("chroot", errno.EPERM, "mounts"),
    ("mount_setattr", errno.EPERM, "mounts"),
    ("move_mount", errno.EPERM, "mounts"),
    ("open_tree", errno.EPERM, "mounts"),
    ("fsopen", errno.EPERM, "mounts"),
    ("fsconfig", errno.EPERM, "mounts"),
    ("fsmount", errno.EPERM, "mounts"),
    ("fspick", errno.EPERM, "mounts"),
    ("unshare", errno.EPERM, "new namespaces"),
    ("setns", errno.EPERM, "other namespaces"),
    ("keyctl", errno.EPERM, "the kernel keyring"),
    ("add_key", errno.EPERM, "the kernel keyring"),
    ("request_key", errno.EPERM, "the kernel keyring"),
    ("userfaultfd", errno.EPERM, "a common exploit primitive"),
    ("bpf", errno.EPERM, "kernel programs"),
    ("perf_event_open", errno.EPERM, "kernel profiling"),
    ("init_module", errno.EPERM, "kernel modules"),
    ("finit_module", errno.EPERM, "kernel modules"),
    ("delete_module", errno.EPERM, "kernel modules"),
    ("kexec_load", errno.EPERM, "another kernel"),
    ("kexec_file_load", errno.EPERM, "another kernel"),
    ("reboot", errno.EPERM, "the machine"),
    ("swapon", errno.EPERM, "the machine"),
    ("swapoff", errno.EPERM, "the machine"),
    ("quotactl", errno.EPERM, "the machine"),
    ("settimeofday", errno.EPERM, "the clock"),
    ("clock_settime", errno.EPERM, "the clock"),
    ("clock_adjtime", errno.EPERM, "the clock"),
    ("adjtimex", errno.EPERM, "the clock"),
    ("syslog", errno.EPERM, "the kernel log"),
    ("acct", errno.EPERM, "process accounting"),
    ("vhangup", errno.EPERM, "terminals"),
    ("open_by_handle_at", errno.EPERM, "files outside the jail"),
    ("name_to_handle_at", errno.EPERM, "files outside the jail"),
    ("fanotify_init", errno.EPERM, "watching the filesystem"),
)
CLONE_NEWUSER = 0x10000000
TIOCSTI = 0x5412
TIOCLINUX = 0x541C
FALLOC_FL_KEEP_SIZE = 0x01


def find_shim(environ=None):
    env = os.environ if environ is None else environ
    override = env.get("COUCHMIX_SHIM") or ""
    for p in (override, *SHIM_PLACES):
        if p and os.path.isfile(p):
            return p
    return None


def dri_nodes():
    """The GPU's nodes a game needs (none in the sim: software GL): every
    render node and every card node. Both Pi 5 (vc4 display + v3d render)
    and Radxa ROCK 5C (rockchip VOP2 display + panthor Mali-G610 render)
    use Mesa kmsro across split DRM nodes; without the display's card Mesa
    falls back to llvmpipe (4 fps for 34 on the GPU).
    The compositor is that card's DRM master, and a client that didn't
    open it first can't become master, so a game can't set modes or take
    the screen. The GPU's own card node has no connector: nothing to set a
    mode on, and none of its ioctls needs master, so a game may have it
    too. Mesa's Vulkan drivers (v3dv, panvk) ask libdrm for each GPU's
    primary node and open it (VK_EXT_physical_device_drm's hasPrimary);
    without it, v3dv logs "Opening  failed" with an empty path at every
    start."""
    try:
        names = os.listdir("/dev/dri")
    except OSError:
        return []
    return [os.path.join("/dev/dri", n) for n in sorted(names) if n.startswith(("renderD", "card"))]


def seccomp_filter_fd():
    """A memfd holding the filter's BPF program, at offset 0, inheritable."""
    if seccomp is None:
        raise RuntimeError("python3-seccomp isn't installed")
    f = seccomp.SyscallFilter(defaction=seccomp.ALLOW)
    for name, err, _ in DENY:
        try:
            f.add_rule(seccomp.ERRNO(err), name)
        except (RuntimeError, ValueError, OSError):
            pass  # not on this machine
    # Only clone without CLONE_NEWUSER (bwrap's --disable-userns also says so).
    f.add_rule(seccomp.ERRNO(errno.EPERM), "clone", seccomp.Arg(0, seccomp.MASKED_EQ, CLONE_NEWUSER, CLONE_NEWUSER))
    # No pushing keys into a terminal.
    for cmd in (TIOCSTI, TIOCLINUX):
        f.add_rule(seccomp.ERRNO(errno.EPERM), "ioctl", seccomp.Arg(1, seccomp.MASKED_EQ, 0xFFFFFFFF, cmd))
    # The default persona only (no ADDR_NO_RANDOMIZE, READ_IMPLIES_EXEC...).
    f.add_rule(seccomp.ERRNO(errno.EPERM), "personality", seccomp.Arg(0, seccomp.NE, 0))
    # No blocks past a file's size (fallocate with FALLOC_FL_KEEP_SIZE, which
    # a hole punched needs too): the save and cache caps count sizes, and
    # these would fill the card where they don't look. EOPNOTSUPP, as a
    # filesystem without them says; mode 0 (posix_fallocate, GLib's), which
    # grows the size, still works.
    f.add_rule(seccomp.ERRNO(errno.EOPNOTSUPP), "fallocate",
               seccomp.Arg(1, seccomp.MASKED_EQ, FALLOC_FL_KEEP_SIZE, FALLOC_FL_KEEP_SIZE))
    fd = os.memfd_create("couchmix-seccomp", 0)
    with os.fdopen(os.dup(fd), "wb") as out:
        f.export_bpf(out)
    os.lseek(fd, 0, os.SEEK_SET)
    return fd


def _memfd(name, data):
    fd = os.memfd_create(name, 0)
    os.write(fd, data)
    os.lseek(fd, 0, os.SEEK_SET)
    return fd


def checked_addons(addons):
    """A game's add-ons as Jail takes them ({"id", "root"}), each with a valid id, a root (made absolute,
    as the game's is) and no id twice, sorted by id, at most ADDONS_MAX.
    Anything else is the caller's mistake: ValueError."""
    out, seen = [], set()
    for a in addons or ():
        if not isinstance(a, dict) or not mf.valid_id(a.get("id")):
            raise ValueError(f"not an add-on with a valid id: {a!r:.120}")
        root = a.get("root")
        if not isinstance(root, str) or not root:
            raise ValueError(f"add-on {a['id']}: it has no root")
        if a["id"] in seen:
            raise ValueError(f"add-on {a['id']} given twice")
        seen.add(a["id"])
        out.append({**a, "root": os.path.abspath(root)})
    if len(out) > ADDONS_MAX:
        raise ValueError(f"{len(out)} add-ons; a game gets {ADDONS_MAX} at most")
    return sorted(out, key=lambda a: a["id"])


def prepare_cache_dir(cache_dir):
    """Ensure cache_dir has separate mesa/ and xdg/ subdirectories."""
    mesa_dir = os.path.join(cache_dir, "mesa")
    xdg_dir = os.path.join(cache_dir, "xdg")
    os.makedirs(mesa_dir, exist_ok=True)
    os.makedirs(xdg_dir, exist_ok=True)
    return mesa_dir, xdg_dir


class Jail:
    """One launch's jail. build() makes the fds bwrap reads and returns the
    command; close() closes them once bwrap has started (or failed to)."""

    def __init__(self, root, save_dir, man, *, heartbeat_fd=None, control_fd=None, fullscreen=False,
                 environ=None, extra_env=None, dri=None, bwrap=BWRAP, shim=None,
                 die_with_parent=True, cache_dir=None, addons=None, allow_software_gpu=None,
                 network=True, data_dir=None):
        if getattr(man, "is_addon", False):
            raise man.not_a_game()  # an add-on is data for a game, not one to run
        self.addons = checked_addons(addons)
        self.root = os.path.abspath(root)
        self.save_dir = os.path.abspath(save_dir) if save_dir else None
        # Without one, Mesa's cache is in /tmp with the rest, and goes with it.
        self.cache_dir = os.path.abspath(cache_dir) if cache_dir else None
        self.data_dir = os.path.abspath(data_dir) if data_dir else None
        self.network = network
        self.network_lock = threading.Lock()
        self.network_start_lock = threading.Lock()
        self.network_session = None
        self.network_released = False
        self.block_read = self.block_write = None
        self.net_files = {}
        self.net_inode = None
        self.man = man
        self.has_writable_save = bool(self.save_dir) and man.save_max > 0
        self.heartbeat_fd = heartbeat_fd
        self.control_fd = control_fd
        self.fullscreen = fullscreen
        self.environ = dict(os.environ if environ is None else environ)
        self.allow_software_gpu = (hardware.software_gpu_allowed(self.environ) if allow_software_gpu is None
                                   else allow_software_gpu)
        self.extra_env = dict(extra_env or {})
        self.dri = dri_nodes() if dri is None else list(dri)
        self.bwrap = bwrap
        # The supervisor's jails outlive it: the next supervisor SIGTERMs a
        # game left behind, so it saves (reap_stale).
        self.die_with_parent = die_with_parent
        self.shim = shim or find_shim(self.environ)
        self.uid, self.gid = os.getuid(), os.getgid()
        try:
            self.user = pwd.getpwuid(self.uid).pw_name
        except KeyError:
            self.user = "couch"
        self.fds = []
        self.wayland = None  # the game's security-context socket, until release()
        # bwrap's info fd, read once (read_info): what it has said so far,
        # and one reader at a time.
        self.info_r = None
        self.info_buf = b""
        self.info_lock = threading.Lock()
        self.child_pid = None  # the jail's first process, outside: bwrap's reaper

    def env(self):
        """The game's whole environment."""
        uid = self.uid
        e = {}
        for k, v in self.environ.items():
            if k.startswith(PASS_PREFIXES) or k in PASS_KEYS:
                e[k] = v
        e.update({
            "HOME": "/save" if self.has_writable_save else "/tmp",
            "PATH": "/usr/bin:/bin", "USER": self.user, "LOGNAME": self.user,
            "TMPDIR": "/tmp", "XDG_RUNTIME_DIR": f"/run/user/{uid}",
            # Caches (fontconfig's, a game's own) aren't saves: without a
            # persistent cache_dir they live in /tmp; with one, both Mesa's
            # cache (/var/cache/mesa) and XDG_CACHE_HOME (/var/cache/xdg) live
            # under the bounded, profile-shared cache_dir.
            "XDG_CACHE_HOME": "/tmp/.cache",
            "SDL_VIDEO_WAYLAND_WMCLASS": APP_ID, "SDL_VIDEO_X11_WMCLASS": APP_ID, "SDL_APP_ID": APP_ID,
            "SDL_APP_NAME": APP_ID, "SDL_AUDIO_DEVICE_APP_NAME": APP_ID,
            # Pads through evdev only: with hidraw, SDL's HIDAPI drivers
            # and couchmix-input would each send pads their own commands.
            "SDL_JOYSTICK_HIDAPI": "0",
            # The bottom face button is A, whatever is printed on it.
            "SDL_GAMECONTROLLER_USE_BUTTON_LABELS": "0",
            # SDL drops pad input without keyboard focus otherwise.
            "SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS": "1",
            # No udev events cross the user namespace: SDL watches
            # /dev/input with inotify instead.
            "SDL_JOYSTICK_DISABLE_UDEV": "1",
            "COUCHMIX_SAVE_DIR": "/save", "COUCHMIX_SAVE_MAX": str(self.man.save_max),
            # Its add-ons, read-only, each in a directory named by its id.
            "COUCHMIX_ADDONS_DIR": JAIL_ADDONS,
            # The shim gives every window the game makes this app id, SDL's
            # or not (GLFW sets none): labwc's rules and the supervisor's
            # focus and close find the game's window by it.
            "COUCHMIX_APP_ID": APP_ID,
            # No pointer on the couch: the shim hides the cursor over the
            # game's windows, whichever way it sets one.
            "COUCHMIX_HIDE_CURSOR": "1",
            # Mesa owns shader/pipeline disk caching in /var/cache/mesa: hide
            # redundant driver-binary export APIs (EGL_ANDROID_blob_cache,
            # GLES program binaries, Vulkan pipeline-cache export) so engines
            # do not duplicate compiled shaders into /save.
            "COUCHMIX_HIDE_SHADER_CACHE": "1",
        })
        if self.data_dir:
            e["COUCHMIX_DATA_DIR"] = "/data"
            e["COUCHMIX_DATA_MAX"] = str(DATA_CAP)
        if not self.man.native_scale:
            # Every output at scale 1, at its logical size: a 4K TV, which
            # couchmix-system runs at scale 2, is a 1920x1080 screen to
            # the game, and labwc scales what it draws up to the TV.
            e["COUCHMIX_HIDE_SCALE"] = "1"
        if self.shim:
            e["LD_PRELOAD"] = JAIL_SHIM
        if self.cache_dir:
            e["MESA_SHADER_CACHE_DIR"] = JAIL_CACHE
            e["MESA_SHADER_CACHE_MAX_SIZE"] = CACHE_MESA_MAX
            e["XDG_CACHE_HOME"] = JAIL_XDG_CACHE
        if self.wayland_socket():
            e["WAYLAND_DISPLAY"] = "wayland-0"
            e["XDG_SESSION_TYPE"] = "wayland"
            e.setdefault("SDL_VIDEODRIVER", "wayland")
        if self.heartbeat_fd is not None:
            e["COUCHMIX_HEARTBEAT_FD"] = str(self.heartbeat_fd)
        if self.control_fd is not None:
            e["COUCHMIX_CONTROL_FD"] = str(self.control_fd)
        if self.fullscreen:
            e["COUCHMIX_FULLSCREEN"] = "1"
        # The cart's own shared libraries, in its lib/.
        e["LD_LIBRARY_PATH"] = "/app/lib"
        e.update(self.extra_env)
        e.update(self.man.env)  # the manifest can't set any key above (manifest.env_key_allowed)
        return e

    def runtime_dir(self):
        return self.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{self.uid}"

    def display_socket(self):
        """The compositor's own socket, or None."""
        d = self.environ.get("WAYLAND_DISPLAY")
        if not d:
            return None
        p = d if d.startswith("/") else os.path.join(self.runtime_dir(), d)
        return p if os.path.exists(p) else None

    def wayland_socket(self):
        """The socket the game gets as its wayland-0: its security context's
        once build() has made it (labwc keeps screen capture, a virtual
        keyboard and the like from clients on it)."""
        if self.wayland is not None:
            return self.wayland.path
        return self.display_socket()

    def argv(self, seccomp_fd, passwd_fd, group_fd, info_fd):
        rt = f"/run/user/{self.uid}"
        a = [self.bwrap,
             "--unshare-user", "--unshare-pid", "--unshare-net", "--unshare-ipc", "--unshare-uts",
             "--unshare-cgroup-try", "--disable-userns", "--assert-userns-disabled",
             "--hostname", "couchmix", "--clearenv",
             "--ro-bind", "/usr", "/usr",
             "--symlink", "usr/lib", "/lib", "--symlink", "usr/bin", "/bin", "--symlink", "usr/sbin", "/sbin"]
        if self.die_with_parent:
            a.insert(1, "--die-with-parent")
        if os.path.isdir("/usr/lib64"):
            a += ["--symlink", "usr/lib64", "/lib64"]
        for p in ETC:
            a += ["--ro-bind-try", p, p]
        if self.block_read is not None:
            # bwrap also holds a writer. EOF from a crashing supervisor can
            # never release the barrier; only start_network() writes a byte.
            a += ["--block-fd", str(self.block_read), "--sync-fd", str(self.block_write)]
            for path, fd in self.net_files.items():
                a += ["--ro-bind-data", str(fd), path]
        if not self.allow_software_gpu:
            # Hide the system software Vulkan driver even when a cart selects
            # its own VK_DRIVER_FILES. Keep the hardware ICDs visible as usual.
            for path in sorted(glob.glob("/usr/share/vulkan/icd.d/lvp_icd*.json")):
                a += ["--ro-bind", "/dev/null", path]
        a += ["--file", str(passwd_fd), "/etc/passwd", "--file", str(group_fd), "/etc/group",
              "--ro-bind", self.root, "/app"]
        # Read-only with the rest of the jail's root (--remount-ro, below).
        a += ["--dir", JAIL_ADDONS]
        for addon in self.addons:
            # -try: one gone since it was picked is missing, not in the way.
            a += ["--ro-bind-try", addon["root"], f"{JAIL_ADDONS}/{addon['id']}"]
        if self.data_dir:
            a += ["--bind", self.data_dir, "/data"]
        if self.has_writable_save:
            a += ["--bind", self.save_dir, "/save"]
        else:
            a += ["--dir", "/save"]
        a += ["--size", str(TMP_BYTES), "--tmpfs", "/tmp",
              "--proc", "/proc", "--dev", "/dev"]
        if self.cache_dir:
            a += ["--bind", os.path.join(self.cache_dir, "mesa"), JAIL_CACHE,
                  "--bind", os.path.join(self.cache_dir, "xdg"), JAIL_XDG_CACHE]
        for node in self.dri:
            a += ["--dev-bind", node, node]
        if self.dri:
            for p in SYSFS:
                a += ["--ro-bind-try", p, p]
        if os.path.isdir(PADS_DIR):
            a += ["--dev-bind", PADS_DIR, "/dev/input"]
        else:  # no pads to give it: an empty /dev/input, which SDL watches
            a += ["--dir", "/dev/input"]
        a += ["--size", str(RUN_BYTES), "--tmpfs", "/run", "--perms", "0700", "--dir", rt]
        way = self.wayland_socket()
        if way:
            a += ["--ro-bind", way, f"{rt}/wayland-0"]
        # Sound: only PipeWire's PulseAudio socket (pulse/native) is exposed to
        # games (SDL2, SDL3, OpenAL, and libpulse all use or fall back
        # to pulse/native). Raw pipewire-0 is omitted for graph isolation and
        # guaranteed Home-menu pause/fade via shim_pulse.c.
        a += ["--ro-bind-try", os.path.join(self.runtime_dir(), "pulse", "native"), f"{rt}/pulse/native"]
        if self.shim:
            a += ["--ro-bind", self.shim, JAIL_SHIM]
        # The jail's own root (where /etc's files and the mount points
        # are) read-only too; /tmp, /save, /var/cache/mesa, /run and /dev
        # stay writable.
        a += ["--remount-ro", "/", "--chdir", "/app"]
        for k, v in sorted(self.env().items()):
            a += ["--setenv", k, v]
        cmd = self.man.host_exec()
        a += ["--seccomp", str(seccomp_fd), "--info-fd", str(info_fd), "--"] + cmd
        return a

    def build(self):
        """(argv, pass_fds): run argv with these fds inherited. With a
        compositor, the game's Wayland socket is a security context made
        here; release() ends it once the game has. Raises
        wayland.WaylandError if the compositor won't make one, or
        RuntimeError if couchmix-shim.so is missing."""
        if not self.shim:
            raise RuntimeError("couchmix-shim.so isn't installed")
        if self.data_dir:
            os.makedirs(self.data_dir, mode=0o755, exist_ok=True)
            if not stat.S_ISDIR(os.lstat(self.data_dir).st_mode):
                raise ValueError("the game's downloaded data path must be a directory")
        if self.cache_dir:
            prepare_cache_dir(self.cache_dir)
        display = self.display_socket()
        if display and self.wayland is None:
            path = os.path.join(self.runtime_dir(), f"couchmix-game-{os.getpid()}-{id(self) & 0xFFFFFF:x}.wayland")
            self.wayland = wayland.SecurityContext.open(display, path)
        home_dir = "/save" if self.has_writable_save else "/tmp"
        passwd = (f"{self.user}:x:{self.uid}:{self.gid}:Couchmix game:{home_dir}:/usr/sbin/nologin\n"
                  "nobody:x:65534:65534:nobody:/nonexistent:/usr/sbin/nologin\n").encode()
        group = f"{self.user}:x:{self.gid}:\nnogroup:x:65534:\n".encode()
        sec = seccomp_filter_fd()
        self.fds.append(sec)
        pw = _memfd("couchmix-passwd", passwd)
        self.fds.append(pw)
        gr = _memfd("couchmix-group", group)
        self.fds.append(gr)
        self.info_r, info_w = os.pipe()
        self.fds.append(info_w)
        if self.network:
            self.block_read, self.block_write = os.pipe()
            self.fds.append(self.block_read)
            for path, content in (
                ("/etc/resolv.conf", f"nameserver {game_network.DNS}\noptions timeout:1 attempts:2\n"),
                ("/etc/hosts", "127.0.0.1 localhost\n"),
                ("/etc/nsswitch.conf", "hosts: files dns\n"),
            ):
                fd = _memfd("couchmix-" + os.path.basename(path), content.encode())
                self.net_files[path] = fd
                self.fds.append(fd)
        argv = self.argv(sec, pw, gr, info_w)
        fds = list(self.fds)
        if self.network:
            fds.append(self.block_write)  # retained by the supervisor until startup succeeds
        for fd in (self.heartbeat_fd, self.control_fd):
            if fd is not None:
                os.set_inheritable(fd, True)
                fds.append(fd)
        return argv, fds

    def start_network(self):
        """Called after bwrap starts. Failures leave the game behind its barrier."""
        if not self.network:
            return
        # Serialize repeat starts without making release() wait for bwrap
        # or pasta. Only publishing the session and opening the barrier need
        # to be atomic with teardown.
        with self.network_start_lock:
            pid = self.read_info(timeout=5)
            with self.network_lock:
                if self.network_released:
                    raise RuntimeError("this game network session has ended")
                if self.network_session is not None:
                    return
                if pid is None or type(self.net_inode) is not int:
                    raise RuntimeError("bwrap did not identify a private network namespace")
                session = self.network_session = game_network.Session(pid, self.net_inode)
            try:
                session.wait_ready()
                with self.network_lock:
                    if self.network_released:
                        raise RuntimeError("this game network session has ended")
                    os.write(self.block_write, b"1")
                    os.close(self.block_write)
                    self.block_write = None
            except BaseException:
                self._end_network()
                raise

    def wait_network(self):
        """Revoke the TAP even if the reaper itself crashes while the game runs."""
        with self.network_lock:
            session = self.network_session
        if session is None:
            return
        session.process.wait()  # release() may be closing it on another thread
        self._end_network()

    def _end_network(self):
        with self.network_lock:
            self.network_released = True
            session, self.network_session = self.network_session, None
            if self.block_write is not None:
                os.close(self.block_write)
                self.block_write = None
        if session is not None:
            session.close()

    def release(self):
        """The game is over: its Wayland socket goes (and close()), and
        bwrap's info fd unless a reader has it, which closes it as bwrap's
        end goes."""
        self.close()
        try:
            self._end_network()
        finally:
            if self.wayland is not None:
                self.wayland.close()
                self.wayland = None
            if self.info_lock.acquire(blocking=False):
                try:
                    self._close_info()
                finally:
                    self.info_lock.release()

    def close(self):
        """Closes the fds bwrap was given (once it has been started)."""
        for fd in self.fds:
            try:
                os.close(fd)
            except OSError:
                pass
        self.fds = []

    def read_info(self, timeout):
        """The jail's first process's pid outside it, from bwrap's info fd,
        or None if it didn't say within timeout (it failed, or is slow).

        From any thread (the supervisor's find_game, and whatever else asks
        game_pid): one reads at a time, since two readers of the fd would
        each get part of what bwrap wrote, and the others wait for it, up
        to their own timeout. What's read is kept, so a later call goes on
        from it; the fd is closed once bwrap has said, or gone."""
        deadline = time.monotonic() + timeout
        if not self.info_lock.acquire(timeout=max(0.0, timeout)):
            return self.child_pid
        try:
            while self.child_pid is None and self.info_r is not None:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                r, _, _ = select.select([self.info_r], [], [], left)
                if not r:
                    break
                chunk = os.read(self.info_r, 4096)
                if not chunk:  # bwrap's gone, or closed it without a word
                    self._close_info()
                    break
                self.info_buf += chunk
                try:
                    info = json.loads(self.info_buf)
                    self.child_pid = int(info["child-pid"])
                    self.net_inode = info.get("net-namespace")
                except (ValueError, KeyError, TypeError):
                    continue
            if self.child_pid is not None:
                self._close_info()
            return self.child_pid
        finally:
            if self.network_released:  # release() may have found a reader here
                self._close_info()
            self.info_lock.release()

    def _close_info(self):
        """Under info_lock."""
        if self.info_r is not None:
            try:
                os.close(self.info_r)
            except OSError:
                pass
            self.info_r = None

    def game_pid(self, timeout=2.0):
        """The game's pid outside the jail: the only child of bwrap's
        reaper. None if there's none within timeout."""
        deadline = time.monotonic() + timeout
        child = self.read_info(timeout)
        if child is None:
            return None
        while True:
            kids = children(child)
            if kids:
                return kids[0]
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.01)


def children(pid):
    """pid's children, from /proc (the kernel's list, else a scan)."""
    try:
        with open(f"/proc/{pid}/task/{pid}/children") as f:
            return [int(x) for x in f.read().split()]
    except OSError:
        pass
    out = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat") as f:
                stat = f.read()
        except OSError:
            continue
        # comm can hold spaces and parentheses: the fields start after the last ")".
        fields = stat[stat.rfind(")") + 2:].split()
        if len(fields) > 1 and fields[1] == str(pid):
            out.append(int(name))
    return sorted(out)


def exit_reason(rc):
    """bwrap's exit status as (signal number or None, exit code or None):
    bwrap exits 128 + n for a game killed by signal n."""
    if rc is None:
        return None, None
    if rc < 0:
        return -rc, None
    if 128 < rc < 128 + 65:
        return rc - 128, None
    return None, rc
