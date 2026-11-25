"""The jail a game runs in (docs/MILESTONE_021.md, "The jail"): the bwrap
command line, the seccomp filter, and finding the game's pid.

    j = Jail(root, save_dir, manifest.Manifest(...), heartbeat_fd=w, control_fd=r)
    argv, fds = j.build()        # run argv with pass_fds=fds, then j.close()
    pid = j.game_pid(timeout)    # the game's pid outside, once bwrap has said

bwrap runs the game as the only thing in new user, pid, network, ipc, uts
and cgroup namespaces: /usr read-only, the cart's tree read-only at /app,
its saves at /save, its shader cache at /var/cache/mesa (when it's given
one), a tmpfs /tmp, the GPU's nodes, its pads (the clones in
/dev/couchmix-pads, as /dev/input), the Wayland and PipeWire PulseAudio
(pulse/native) sockets, the shim, and nothing else. No capabilities, and a
seccomp filter on top. Needs bubblewrap and python3-seccomp.
"""

import errno
import json
import os
import pwd
import select
import stat
import threading
import time

from runner import wayland

try:
    import seccomp
except ImportError:  # the Mac's Python: build() needs it, the rest doesn't
    seccomp = None

HERE = os.path.dirname(os.path.abspath(__file__))
BWRAP = "bwrap"
JAIL_SHIM = "/run/couchmix/couchmix-shim.so"
JAIL_DISK_AUDIO = "/run/couchmix/disk-audio.raw"
JAIL_MOONLIGHT_LAUNCH = "/run/couchmix/stream-launch.json"
JAIL_MOONLIGHT_CREDS = "/run/couchmix/moonlight-creds"
JAIL_CHIAKI_CREDS = "/run/chiaki-creds"
JAIL_CLOUD_PROFILE = "/run/cloud-profile"
JAIL_RA_DIR = "/run/couchmix-ra"
JAIL_PORTMASTER_DIR = "/opt/tools/PortMaster"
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

# Where the shim is looked for, first found wins.
SHIM_PLACES = (
    os.path.join(HERE, "couchmix-shim.so"),
    os.path.expanduser("~/couchmix/lib/couchmix-shim.so"),
    "/usr/local/lib/couchmix/couchmix-shim.so",
)

# Where console-owned built-in runtime adapters live, first found wins.
RUNTIMES_PLACES = (
    "/usr/lib/couchmix/runtimes",
    os.path.expanduser("~/couchmix/runtimes"),
    os.path.join(HERE, "runtimes"),
)

# Files from the host's /etc a game's libraries read.
ETC = ("/etc/ld.so.cache", "/etc/localtime", "/etc/drirc", "/etc/fonts", "/etc/alsa",
       "/etc/gai.conf", "/etc/vulkan")

# Read-only CA bundle & resolver switch exposed ONLY to jails with granted
# public-internet networking (never host /etc/resolv.conf or /etc/hosts).
PUBLIC_NET_ETC = ("/etc/nsswitch.conf", "/etc/ssl/certs")
STREAMING_RUNTIMES = frozenset(("couchmix-chiaki", "couchmix-cloud"))
STREAMING_NET_MODES = frozenset(("lan_stream", "public-internet", "cloud_stream"))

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


def find_runtimes_dir(environ=None):
    env = os.environ if environ is None else environ
    override = env.get("COUCHMIX_RUNTIMES_DIR") or ""
    for p in (override, *RUNTIMES_PLACES):
        if p and os.path.isdir(p):
            return p
    return None


def _check_payload_tree_no_symlinks(root):
    """Refuse any symlink or special file under root/payload."""
    from runner import manifest
    payload_root = os.path.join(root, "payload")
    try:
        st_p = os.lstat(payload_root)
    except FileNotFoundError:
        raise manifest.Refused("bad_exec", "payload directory isn't in the cart") from None
    if stat.S_ISLNK(st_p.st_mode) or not stat.S_ISDIR(st_p.st_mode):
        raise manifest.Refused("bad_tree", "payload isn't a directory")
    for dirpath, dirnames, filenames in os.walk(payload_root, followlinks=False):
        for d in list(dirnames):
            full_d = os.path.join(dirpath, d)
            if os.path.islink(full_d):
                rel = os.path.relpath(full_d, root).replace(os.sep, "/")
                raise manifest.Refused("bad_tree", f"{rel} is a symlink")
        for fn in filenames:
            full = os.path.join(dirpath, fn)
            st = os.lstat(full)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if stat.S_ISLNK(st.st_mode):
                raise manifest.Refused("bad_tree", f"{rel} is a symlink")
            if not stat.S_ISREG(st.st_mode):
                raise manifest.Refused("bad_tree", f"{rel} isn't a regular file")


def check_program(root, man, runtimes_dir=None):
    """The tree's program checked as the validator does: for couchmix-1, a
    regular file in the tree (no symlink on the way), a dynamically linked
    aarch64 ELF; for a built-in runtime, a validated payload file under
    payload/ and an installed console-owned runtime binary."""
    from runner import manifest
    if getattr(man, "is_builtin_runtime", False):
        _check_payload_tree_no_symlinks(root)
        rt_spec = manifest.RUNTIME_ADAPTERS[man.runtime]
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            parts = man.payload.split("/")
            for part in parts[:-1]:
                try:
                    nfd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                except OSError:
                    raise manifest.Refused("bad_exec", f"the payload {man.payload} isn't in the cart") from None
                os.close(fd)
                fd = nfd
            try:
                pfd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
            except OSError:
                raise manifest.Refused("bad_exec", f"the payload {man.payload} isn't in the cart") from None
        finally:
            os.close(fd)
        try:
            st = os.fstat(pfd)
            if not stat.S_ISREG(st.st_mode):
                raise manifest.Refused("bad_exec", f"the payload {man.payload} isn't a regular file")
            if st.st_size <= 0:
                raise manifest.Refused("bad_exec", f"the payload {man.payload} is empty")
            ad_spec = rt_spec["adapters"].get(man.adapter, {})
            max_payload = ad_spec.get("max_payload_bytes", rt_spec["max_payload_bytes"])
            if st.st_size > max_payload:
                raise manifest.Refused("file_too_large", f"the payload {man.payload} exceeds the runtime cap")
        finally:
            os.close(pfd)
        rdir = runtimes_dir or find_runtimes_dir()
        binary = os.path.join(rdir, rt_spec["binary"]) if rdir else None
        if not binary or not os.path.isfile(binary):
            raise manifest.Refused("runtime_unsupported",
                                   f"built-in runtime {man.runtime} isn't installed on this console")
        return {"runtime": man.runtime, "adapter": man.adapter, "payload": man.payload,
                "bytes": st.st_size, "needed": []}

    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        parts = man.exec[0].split("/")
        for part in parts[:-1]:
            try:
                nfd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except OSError:
                raise manifest.Refused("bad_exec", f"the program {man.exec[0]} isn't in the cart") from None
            os.close(fd)
            fd = nfd
        try:
            pfd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
        except OSError:
            raise manifest.Refused("bad_exec", f"the program {man.exec[0]} isn't in the cart") from None
    finally:
        os.close(fd)
    try:
        st = os.fstat(pfd)
        if not stat.S_ISREG(st.st_mode):
            raise manifest.Refused("bad_exec", f"the program {man.exec[0]} isn't a file")
        info = manifest.elf_info(lambda off, n: os.pread(pfd, n, off), st.st_size, f"the program {man.exec[0]}")
    finally:
        os.close(pfd)
    manifest.check_interp(info, f"the program {man.exec[0]}")
    return info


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
    falls back to llvmpipe (4 fps for 34 on the GPU, 2026-10-16).
    The compositor is that card's DRM master, and a client that didn't
    open it first can't become master, so a game can't set modes or take
    the screen. The GPU's own card node has no connector: nothing to set a
    mode on, and none of its ioctls needs master, so a game may have it
    too. Mesa's Vulkan drivers (v3dv, panvk) ask libdrm for each GPU's
    primary node and open it (VK_EXT_physical_device_drm's hasPrimary);
    without it, v3dv logged "Opening  failed" with an empty path at every
    start (2026-10-16)."""
    try:
        names = os.listdir("/dev/dri")
    except OSError:
        return []
    return [os.path.join("/dev/dri", n) for n in sorted(names) if n.startswith(("renderD", "card"))]


_VIDEO_DECODER_TOKENS = (
    "hevc", "vdec", "rkvdec", "hantro", "rockchip-vpu", "rga",
    "bcm2835-codec", "pispbe", "rpi-hevc-dec", "stateless", "codec", "decoder",
)
_MEDIA_DECODER_TOKENS = (
    "rpi-hevc-dec", "pispbe", "rkvdec", "hantro", "bcm2835-codec",
    "rockchip", "vdec", "hevc", "codec", "decoder",
)
_CAMERA_DENY_TOKENS = ("uvcvideo", "uvc camera", "webcam")
_MOONLIGHT_CREDS_FORBIDDEN = ("hosts.json", "settings.json")


def _read_sysfs_text(paths):
    parts = []
    for p in paths:
        try:
            with open(p, "r", encoding="utf-8", errors="replace") as f:
                text = f.read(4096).strip()
            if text:
                parts.append(text.lower())
        except OSError:
            continue
    return "\n".join(parts)


def _is_hardware_video_decoder(name, sys_root):
    text = _read_sysfs_text((
        os.path.join(sys_root, "class", "video4linux", name, "name"),
        os.path.join(sys_root, "class", "video4linux", name, "device", "uevent"),
    ))
    if not text or any(deny in text for deny in _CAMERA_DENY_TOKENS):
        return False
    return any(tok in text for tok in _VIDEO_DECODER_TOKENS)


def _is_hardware_media_decoder(name, sys_root):
    text = _read_sysfs_text((
        os.path.join(sys_root, "bus", "media", "devices", name, "model"),
        os.path.join(sys_root, "bus", "media", "devices", name, "device", "uevent"),
        os.path.join(sys_root, "class", "media", name, "model"),
        os.path.join(sys_root, "class", "media", name, "device", "uevent"),
    ))
    if not text or any(deny in text for deny in _CAMERA_DENY_TOKENS):
        return False
    return any(tok in text for tok in _MEDIA_DECODER_TOKENS)


def video_decoder_nodes(dev_root="/dev", sys_root="/sys"):
    """Hardware video decoder nodes exposed EXCLUSIVELY to couchmix-moonlight:
    Pi 5 V4L2 stateless HEVC (/dev/video*, /dev/media*, /dev/dma_heap) and
    Radxa ROCK 5C RK3588 MPP/RGA (/dev/mpp_service, /dev/rga, /dev/dma_heap,
    /dev/video*). Inspects sysfs to exclude USB webcams / UVC capture devices.
    Never exposed to .cmx carts or any other built-in runtime."""
    try:
        names = os.listdir(dev_root)
    except OSError:
        return []
    matched = []
    for name in sorted(names):
        if name in ("mpp_service", "rga", "dma_heap"):
            matched.append(os.path.join(dev_root, name))
        elif name.startswith("video") and _is_hardware_video_decoder(name, sys_root):
            matched.append(os.path.join(dev_root, name))
        elif name.startswith("media") and _is_hardware_media_decoder(name, sys_root):
            matched.append(os.path.join(dev_root, name))
    return matched


def _check_moonlight_creds_dir(creds_dir):
    for forbidden in _MOONLIGHT_CREDS_FORBIDDEN:
        if os.path.lexists(os.path.join(creds_dir, forbidden)):
            raise ValueError(
                f"moonlight_creds_dir must not contain {forbidden} (single-host credential isolation)"
            )


def _check_chiaki_creds_dir(creds_dir):
    if os.path.lexists(os.path.join(creds_dir, "consoles.json")):
        raise ValueError(
            "chiaki_creds_dir must not contain consoles.json (single-host credential isolation)"
        )
    creds_path = os.path.join(creds_dir, "creds.json")
    if os.path.lexists(creds_path):
        st = os.lstat(creds_path)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise ValueError("chiaki_creds_dir/creds.json must be a regular file")
        if stat.S_IMODE(st.st_mode) & 0o077:
            raise ValueError("chiaki_creds_dir/creds.json must have mode 0600 (no group/other permissions)")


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


def prepare_cache_dir(cache_dir):
    """Ensure cache_dir has separate mesa/ and xdg/ subdirectories.

    Upgrades a legacy flat Mesa cache directory (where Mesa files lived
    directly under cache_dir/) by moving pre-existing non-reserved entries
    into mesa/ when mesa/ does not exist yet. Symlinks are never followed.
    """
    os.makedirs(cache_dir, exist_ok=True)
    mesa_dir = os.path.join(cache_dir, "mesa")
    xdg_dir = os.path.join(cache_dir, "xdg")
    if not os.path.lexists(mesa_dir):
        legacy = [name for name in os.listdir(cache_dir) if name not in ("mesa", "xdg")]
        os.makedirs(mesa_dir, exist_ok=True)
        for name in legacy:
            src = os.path.join(cache_dir, name)
            dst = os.path.join(mesa_dir, name)
            try:
                if os.path.islink(src) or os.path.lexists(dst):
                    continue
                os.rename(src, dst)
            except OSError:
                pass
    else:
        os.makedirs(mesa_dir, exist_ok=True)
    os.makedirs(xdg_dir, exist_ok=True)
    return mesa_dir, xdg_dir


class Jail:
    """One launch's jail. build() makes the fds bwrap reads and returns the
    command; close() closes them once bwrap has started (or failed to)."""

    def __init__(self, root, save_dir, man, *, heartbeat_fd=None, control_fd=None, fullscreen=False,
                 environ=None, extra_env=None, input_dir=PADS_DIR, dri=None, bwrap=BWRAP, shim=None,
                 die_with_parent=True, cache_dir=None, network=False, require_shim=True, runtimes_dir=None,
                 network_mode=None, lan_stream_host=None, lan_stream_https_port=None, lan_stream_http_port=None,
                 lan_stream_profile=None,
                 moonlight_launch=None, moonlight_creds_dir=None,
                 chiaki_creds_dir=None, cloud_profile_dir=None, ra_ram_dir=None,
                 native_scale=None, video_decoders=None):
        from runner import manifest, network_linux
        self.root = os.path.abspath(root)
        self.save_dir = os.path.abspath(save_dir) if save_dir else None
        # Without one, Mesa's cache is in /tmp with the rest, and goes with it.
        self.cache_dir = os.path.abspath(cache_dir) if cache_dir else None
        self.man = man
        self.is_moonlight = man.runtime == "couchmix-moonlight"
        self.is_chiaki = man.runtime == "couchmix-chiaki"
        self.is_cloud = man.runtime == "couchmix-cloud"
        self.is_lan_stream_runtime = self.is_moonlight or self.is_chiaki
        self.is_builtin_offline = (
            getattr(man, "is_builtin_runtime", False)
            and not self.is_moonlight
            and not self.is_chiaki
            and not self.is_cloud
        )
        if network_mode not in (None, "public-internet", "lan_stream"):
            raise ValueError(f"unsupported network_mode: {network_mode!r}")
        tcp_ports = None
        udp_ports = None
        if network_mode == "lan_stream":
            if not self.is_lan_stream_runtime:
                raise manifest.Refused("runtime_unsupported",
                                       f"runtime {man.runtime} may not use network_mode='lan_stream'")
            if not lan_stream_host:
                raise ValueError("lan_stream_host is required for network_mode='lan_stream'")
            if self.is_chiaki:
                if not network:
                    raise ValueError("network=True is required for couchmix-chiaki network_mode='lan_stream'")
                if lan_stream_https_port is not None or lan_stream_http_port is not None:
                    raise ValueError("lan_stream https/http ports are only valid for couchmix-moonlight")
                if lan_stream_profile not in (None, "chiaki"):
                    raise ValueError(f"unsupported lan_stream_profile for couchmix-chiaki: {lan_stream_profile!r}")
                profile = "chiaki"
                https_port = None
                http_port = None
                try:
                    lan_stream_host = network_linux.validate_lan_stream_host(lan_stream_host)
                    tcp_ports, udp_ports = network_linux.lan_stream_ports(profile="chiaki")
                except network_linux.NetworkError as e:
                    raise ValueError(str(e)) from e
            else:
                if lan_stream_profile not in (None, "moonlight"):
                    raise ValueError(f"unsupported lan_stream_profile for couchmix-moonlight: {lan_stream_profile!r}")
                profile = "moonlight"
                https_port = (network_linux.DEFAULT_LAN_STREAM_HTTPS_PORT
                              if lan_stream_https_port is None else lan_stream_https_port)
                http_port = (network_linux.DEFAULT_LAN_STREAM_HTTP_PORT
                             if lan_stream_http_port is None else lan_stream_http_port)
                try:
                    lan_stream_host = network_linux.validate_lan_stream_host(lan_stream_host)
                    tcp_ports, udp_ports = network_linux.lan_stream_ports(
                        https_port=https_port, http_port=http_port, profile="moonlight",
                    )
                except network_linux.NetworkError as e:
                    raise ValueError(str(e)) from e
                network = True
        else:
            profile = None
            if lan_stream_profile is not None:
                raise ValueError("lan_stream_profile requires network_mode='lan_stream'")
            if lan_stream_host is not None:
                if not self.is_lan_stream_runtime:
                    raise manifest.Refused("runtime_unsupported",
                                           f"runtime {man.runtime} may not set lan_stream_host")
                raise ValueError("lan_stream_host requires network_mode='lan_stream'")
            if lan_stream_https_port is not None or lan_stream_http_port is not None:
                if not self.is_moonlight:
                    raise manifest.Refused("runtime_unsupported",
                                           f"runtime {man.runtime} may not set lan_stream ports")
                raise ValueError("lan_stream ports require network_mode='lan_stream'")
            if network_mode == "public-internet":
                if self.is_lan_stream_runtime:
                    raise manifest.Refused("runtime_unsupported",
                                           f"{man.runtime} may not use network_mode='public-internet'")
                if self.is_builtin_offline:
                    raise manifest.Refused("runtime_unsupported",
                                           f"runtime {man.runtime} is offline only")
            if self.is_builtin_offline:
                # Offline built-in runtimes can never enable networking.
                network = False
            elif self.is_lan_stream_runtime:
                # Never fail open: Moonlight/Chiaki require explicit network_mode='lan_stream'.
                network = False
            elif self.is_cloud:
                # Never fail open: couchmix-cloud requires BOTH network=True AND network_mode='public-internet'.
                network = bool(network) and (network_mode == "public-internet")
            https_port = None
            http_port = None
        if moonlight_launch is not None and not self.is_moonlight:
            raise manifest.Refused("runtime_unsupported",
                                   f"runtime {man.runtime} may not mount moonlight_launch")
        if moonlight_creds_dir is not None and not self.is_moonlight:
            raise manifest.Refused("runtime_unsupported",
                                   f"runtime {man.runtime} may not mount moonlight_creds_dir")
        if chiaki_creds_dir is not None and not self.is_chiaki:
            raise manifest.Refused("runtime_unsupported",
                                   f"runtime {man.runtime} may not mount chiaki_creds_dir")
        if cloud_profile_dir is not None and not self.is_cloud:
            raise manifest.Refused("runtime_unsupported",
                                   f"runtime {man.runtime} may not mount cloud_profile_dir")
        if ra_ram_dir is not None and man.runtime != "couchmix-libretro":
            raise manifest.Refused("runtime_unsupported",
                                   f"runtime {man.runtime} may not mount ra_ram_dir")
        if video_decoders is not None and not self.is_moonlight:
            raise manifest.Refused("runtime_unsupported",
                                   f"runtime {man.runtime} may not mount hardware video decoder devices")
        self.network_mode = network_mode if network else None
        self.lan_stream_host = lan_stream_host
        self.lan_stream_https_port = https_port
        self.lan_stream_http_port = http_port
        self.lan_stream_profile = profile
        self.lan_stream_tcp_ports = tcp_ports
        self.lan_stream_udp_ports = udp_ports
        self.moonlight_launch = os.path.abspath(moonlight_launch) if moonlight_launch else None
        self.moonlight_creds_dir = os.path.abspath(moonlight_creds_dir) if moonlight_creds_dir else None
        self.chiaki_creds_dir = os.path.abspath(chiaki_creds_dir) if chiaki_creds_dir else None
        self.cloud_profile_dir = os.path.abspath(cloud_profile_dir) if cloud_profile_dir else None
        self.ra_ram_dir = os.path.abspath(ra_ram_dir) if ra_ram_dir else None
        if self.is_moonlight and self.moonlight_creds_dir:
            _check_moonlight_creds_dir(self.moonlight_creds_dir)
        if self.is_chiaki and self.chiaki_creds_dir:
            _check_chiaki_creds_dir(self.chiaki_creds_dir)
        self.native_scale = man.native_scale if native_scale is None else bool(native_scale)
        self.has_writable_save = (
            bool(self.save_dir)
            and man.save_max > 0
            and not self.is_moonlight
            and not self.is_chiaki
            and not self.is_cloud
        )
        self.video_decoders = (
            (video_decoder_nodes() if video_decoders is None else list(video_decoders))
            if self.is_moonlight else []
        )
        self.heartbeat_fd = heartbeat_fd
        self.control_fd = control_fd
        self.fullscreen = fullscreen
        self.environ = dict(os.environ if environ is None else environ)
        self.extra_env = dict(extra_env or {})
        self.input_dir = input_dir
        self.dri = dri_nodes() if dri is None else list(dri)
        self.bwrap = bwrap
        # The supervisor's jails outlive it, as the old runner did: the next
        # supervisor SIGTERMs a game left behind, so it saves (reap_stale).
        self.die_with_parent = die_with_parent
        self.network = bool(network)
        self.network_block_r = None
        self.network_block_w = None
        self.resolv_fd = None
        self.network_lock = threading.Lock()
        self.require_shim = require_shim
        self.shim = shim or find_shim(self.environ)
        self.runtimes_dir = os.path.abspath(runtimes_dir) if runtimes_dir else find_runtimes_dir(self.environ)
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
        self.namespace_ids = {}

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
        if not self.native_scale:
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
        if self.disk_audio():
            # SDL2's name for the file, and SDL3's (which otherwise writes
            # to its working directory, /app, read-only).
            e["SDL_DISKAUDIOFILE"] = JAIL_DISK_AUDIO
            e["SDL_AUDIO_DISK_OUTPUT_FILE"] = JAIL_DISK_AUDIO
        if getattr(self.man, "is_builtin_runtime", False):
            from runner import manifest
            e.update(manifest.RUNTIME_ADAPTERS[self.man.runtime].get("env") or {})
        else:
            # Only native couchmix-1 cartridges may bundle shared libraries under /app/lib.
            e["LD_LIBRARY_PATH"] = "/app/lib"
        e.update(self.extra_env)
        e.update(self.man.env)  # the manifest can't set any key above
        if self.is_moonlight:
            e["COUCHMIX_LIVE_STREAM"] = "1"
        else:
            e.pop("COUCHMIX_LIVE_STREAM", None)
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

    def disk_audio(self):
        p = self.environ.get("SDL_DISKAUDIOFILE")
        return p if p and self.environ.get("SDL_AUDIODRIVER") == "disk" else None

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
        if self.network:
            if self.network_mode == "lan_stream":
                a += ["--block-fd", str(self.network_block_r)]
            else:
                if self.is_cloud:
                    for p in PUBLIC_NET_ETC:
                        a += ["--ro-bind-try", p, p]
                a += ["--ro-bind-data", str(self.resolv_fd), "/etc/resolv.conf",
                      "--block-fd", str(self.network_block_r)]
        a += ["--file", str(passwd_fd), "/etc/passwd", "--file", str(group_fd), "/etc/group",
              "--ro-bind", self.root, "/app"]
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
        if self.is_moonlight:
            for node in self.video_decoders:
                a += ["--dev-bind-try", node, node]
        if self.dri or (self.is_moonlight and self.video_decoders):
            for p in SYSFS:
                a += ["--ro-bind-try", p, p]
        if self.is_moonlight and self.video_decoders:
            a += ["--ro-bind-try", "/sys/class/video4linux", "/sys/class/video4linux"]
        if self.input_dir and os.path.isdir(self.input_dir):
            a += ["--dev-bind", self.input_dir, "/dev/input"]
        else:  # no pads to give it: an empty /dev/input, which SDL watches
            a += ["--dir", "/dev/input"]
        a += ["--size", str(RUN_BYTES), "--tmpfs", "/run", "--perms", "0700", "--dir", rt]
        way = self.wayland_socket()
        if way:
            a += ["--ro-bind", way, f"{rt}/wayland-0"]
        # Sound: only PipeWire's PulseAudio socket (pulse/native) is exposed to
        # couchmix-1 carts (SDL2, SDL3, OpenAL, and libpulse all use or fall back
        # to pulse/native). Raw pipewire-0 is omitted for graph isolation and
        # guaranteed Home-menu pause/fade via shim_pulse.c.
        a += ["--ro-bind-try", os.path.join(self.runtime_dir(), "pulse", "native"), f"{rt}/pulse/native"]
        if self.shim:
            a += ["--ro-bind", self.shim, JAIL_SHIM]
        if self.is_moonlight and self.moonlight_launch:
            a += ["--ro-bind", self.moonlight_launch, JAIL_MOONLIGHT_LAUNCH]
        if self.is_moonlight and self.moonlight_creds_dir:
            a += ["--ro-bind", self.moonlight_creds_dir, JAIL_MOONLIGHT_CREDS]
        if self.is_chiaki and self.chiaki_creds_dir:
            a += ["--ro-bind", self.chiaki_creds_dir, JAIL_CHIAKI_CREDS]
        if self.is_cloud:
            if self.cloud_profile_dir:
                a += ["--bind", self.cloud_profile_dir, JAIL_CLOUD_PROFILE]
            else:
                a += ["--perms", "0700", "--dir", JAIL_CLOUD_PROFILE]
        if self.man.runtime == "couchmix-libretro":
            if self.ra_ram_dir:
                a += ["--bind", self.ra_ram_dir, JAIL_RA_DIR]
            else:
                a += ["--perms", "0700", "--dir", JAIL_RA_DIR]
        from runner import manifest
        if getattr(self.man, "is_builtin_runtime", False):
            if not self.runtimes_dir or not os.path.isdir(self.runtimes_dir):
                raise RuntimeError(f"built-in runtime directory for {self.man.runtime} isn't installed")
            a += ["--ro-bind", self.runtimes_dir, manifest.RUNTIMES_DIR]
            # Debian's love package points /usr/bin/love -> /etc/alternatives/love;
            # expose that single symlink target inside /etc (before --remount-ro /).
            if self.man.runtime == "couchmix-love":
                real = os.path.realpath("/usr/bin/love")
                if os.path.isfile(real) and os.access(real, os.X_OK):
                    a += ["--ro-bind", real, "/etc/alternatives/love"]
            if self.man.runtime == "couchmix-portmaster":
                pm_dir = os.path.join(self.runtimes_dir, "portmaster")
                if os.path.isdir(pm_dir):
                    a += ["--ro-bind", pm_dir, JAIL_PORTMASTER_DIR]
        elif os.path.isdir(manifest.RUNTIMES_DIR):
            # Untrusted native couchmix-1 cartridges never see or invoke built-in runtimes.
            a += ["--size", "4096", "--tmpfs", manifest.RUNTIMES_DIR]
        audio = self.disk_audio()
        if audio:
            a += ["--bind", audio, JAIL_DISK_AUDIO]
        # The jail's own root (where /etc's files and the mount points
        # are) read-only too; /tmp, /save, /var/cache/mesa, /run and /dev
        # stay writable.
        a += ["--remount-ro", "/", "--chdir", "/app"]
        for k, v in sorted(self.env().items()):
            a += ["--setenv", k, v]
        cmd = self.man.host_exec(manifest.RUNTIMES_DIR) if getattr(self.man, "is_builtin_runtime", False) else (
            ["/app/" + self.man.exec[0]] + self.man.exec[1:]
        )
        a += ["--seccomp", str(seccomp_fd), "--info-fd", str(info_fd), "--"] + cmd
        return a

    def build(self):
        """(argv, pass_fds): run argv with these fds inherited. With a
        compositor, the game's Wayland socket is a security context made
        here; release() ends it once the game has. Raises
        wayland.WaylandError if the compositor won't make one, or
        RuntimeError if couchmix-shim.so is missing."""
        if self.require_shim and not self.shim:
            raise RuntimeError("couchmix-shim.so isn't installed")
        if self.is_moonlight and self.moonlight_creds_dir:
            _check_moonlight_creds_dir(self.moonlight_creds_dir)
        if self.is_chiaki and self.chiaki_creds_dir:
            _check_chiaki_creds_dir(self.chiaki_creds_dir)
        if self.cache_dir:
            prepare_cache_dir(self.cache_dir)
        display = self.display_socket()
        if display and self.wayland is None:
            path = os.path.join(self.runtime_dir(), f"couchmix-game-{os.getpid()}-{id(self) & 0xFFFFFF:x}.wayland")
            self.wayland = wayland.SecurityContext.open(display, path)
        audio = self.disk_audio()
        if audio and not os.path.exists(audio):
            open(audio, "ab").close()
        home_dir = JAIL_CLOUD_PROFILE if self.is_cloud else ("/save" if self.has_writable_save else "/tmp")
        passwd = (f"{self.user}:x:{self.uid}:{self.gid}:Couchmix game:{home_dir}:/usr/sbin/nologin\n"
                  "nobody:x:65534:65534:nobody:/nonexistent:/usr/sbin/nologin\n").encode()
        group = f"{self.user}:x:{self.gid}:\nnogroup:x:65534:\n".encode()
        sec = seccomp_filter_fd()
        pw = _memfd("couchmix-passwd", passwd)
        gr = _memfd("couchmix-group", group)
        self.info_r, info_w = os.pipe()
        os.set_inheritable(info_w, True)
        for fd in (sec, pw, gr):
            os.set_inheritable(fd, True)
        self.fds = [sec, pw, gr, info_w]
        if self.network:
            self.network_block_r, self.network_block_w = os.pipe()
            if self.network_mode == "lan_stream":
                self.fds.append(self.network_block_r)
            else:
                self.resolv_fd = _memfd("couchmix-resolv", b"nameserver 127.0.0.53\noptions timeout:1 attempts:2\n")
                self.fds.extend((self.network_block_r, self.resolv_fd))
        argv = self.argv(sec, pw, gr, info_w)
        fds = list(self.fds)
        for fd in (self.heartbeat_fd, self.control_fd):
            if fd is not None:
                os.set_inheritable(fd, True)
                fds.append(fd)
        return argv, fds

    def release(self):
        """The game is over: its Wayland socket goes (and close()), and
        bwrap's info fd unless a reader has it, which closes it as bwrap's
        end goes."""
        self.close()
        self.release_network()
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

    def release_network(self):
        """Release bwrap only after network setup or complete teardown.

        EOF also releases bwrap's barrier: callers must tear down any
        partial transport before releasing a failed launch offline.
        """
        with self.network_lock:
            fd, self.network_block_w = self.network_block_w, None
            if fd is not None:
                try:
                    os.write(fd, b"1")
                except OSError:
                    pass
                finally:
                    os.close(fd)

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
                    self.namespace_ids = {k: v for k, v in info.items() if k.endswith("-namespace")}
                except (ValueError, KeyError, TypeError):
                    continue
            if self.child_pid is not None:
                self._close_info()
            return self.child_pid
        finally:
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
