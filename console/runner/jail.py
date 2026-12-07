"""Build the filesystem and device view of a non-Steam game."""
import errno
import os
from pathlib import Path
import re
import sys

from .manifest import resolve
from .saves import DATA_CAP


def command(root, save, *, cache=None, environ=None, bwrap="bwrap", seccomp_fd=None, upper=None, work=None, native_fd=None,
            data=None, network_options=()):
    root, save = Path(root).resolve(strict=True), Path(save).resolve(strict=True)
    env = os.environ if environ is None else environ
    target = resolve(root)
    path = Path("/app") / target.path.relative_to(root)
    run = Path(env.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    cmd = [bwrap, "--die-with-parent", "--unshare-all", "--unshare-user", "--cap-drop", "ALL", "--clearenv",
           "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin", "--symlink", "usr/sbin", "/sbin",
           "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64", "--proc", "/proc",
           "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/home", "--dir", "/run/game",
           "--perms", "0700", "--tmpfs", "/run/user/game"]
    if target.kind != "web":
        # WebKit creates renderer namespaces. Other games cannot create user namespaces.
        cmd.extend(["--disable-userns", "--assert-userns-disabled"])
    cmd.extend(network_options)
    if upper is None:
        cmd.extend(["--ro-bind", str(root), "/app"])
    elif work is not None:
        cmd.extend(["--overlay-src", str(root), "--overlay", str(upper), str(work), "/app"])
    else:
        cmd.extend(["--overlay-src", str(root), "--overlay-src", str(upper), "--ro-overlay", "/app"])
    if work is None:
        cmd.extend(["--bind", str(save), "/save"])
    else:
        cmd.extend(["--tmpfs", "/save"])
    if work is None and cache is not None:
        cmd.extend(["--bind", str(cache), "/cache"])
    else:
        cmd.extend(["--tmpfs", "/cache"])
    cmd.extend(["--dir", "/cache/xdg", "--dir", "/cache/mesa", "--chdir", "/app"])
    for name in ("/etc/fonts", "/etc/alternatives", "/etc/ld.so.cache", "/etc/localtime", "/etc/vulkan",
                 "/etc/ssl/certs", "/etc/passwd", "/etc/group", "/etc/os-release", "/etc/machine-id",
                 "/etc/pipewire", "/etc/pulse", "/etc/alsa", "/etc/drirc", "/sys/dev/char",
                 "/sys/devices", "/sys/class/drm", "/sys/class/input", "/sys/bus/pci", "/run/udev/data"):
        cmd.extend(["--ro-bind-try", name, name])
    for pattern in ("renderD[0-9]*", "card[0-9]*"):
        for device in sorted(Path("/dev/dri").glob(pattern)):
            cmd.extend(["--dev-bind", str(device), str(device)])
    if target.kind == "web":
        # WPE creates additional renderer namespaces whose mount lists include
        # sysfs paths such as /sys/block and /sys/bus. Keep the host tree read-only.
        cmd.extend(["--ro-bind", "/sys", "/sys"])
    pads = "/dev/couchmix-pads/by-kernel" if target.kind == "web" else "/dev/couchmix-pads"
    cmd.extend(["--dev-bind-try", pads, "/dev/input"])
    variables = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/save", "XDG_DATA_HOME": "/save/data",
                 "XDG_CONFIG_HOME": "/save/config", "XDG_CACHE_HOME": "/cache/xdg", "MESA_SHADER_CACHE_DIR": "/cache/mesa",
                 "XDG_RUNTIME_DIR": "/run/user/game", "SDL_JOYSTICK_HIDAPI": "0",
                 "SDL_GAMECONTROLLER_USE_BUTTON_LABELS": "0", "SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS": "1",
                 "SDL_JOYSTICK_DISABLE_UDEV": "1", "LANG": env.get("LANG", "C.UTF-8")}
    if data is not None and work is None:
        data = Path(data)
        data.mkdir(mode=0o755, parents=True, exist_ok=True)
        if data.is_symlink() or not data.is_dir():
            raise ValueError("The game's downloaded data path must be a directory.")
        cmd.extend(["--bind", str(data), "/data"])
        variables.update(COUCHMIX_DATA_DIR="/data", COUCHMIX_DATA_MAX=str(DATA_CAP))
    # Gamescope supplies its nested Wayland and/or Xwayland endpoints to this
    # process. Bind individual sockets, never the entire session runtime dir.
    if wayland := env.get("WAYLAND_DISPLAY"):
        socket_path = run / wayland
        cmd.extend(["--ro-bind", str(socket_path), "/run/user/game/wayland-0"])
        variables["WAYLAND_DISPLAY"] = "wayland-0"
    display = re.fullmatch(r":([0-9]+)(?:\.[0-9]+)?", env.get("DISPLAY", ""))
    if display:
        socket_path = f"/tmp/.X11-unix/X{display[1]}"
        cmd.extend(["--ro-bind-try", socket_path, socket_path])
        variables["DISPLAY"] = env["DISPLAY"]
        if env.get("XAUTHORITY") and Path(env["XAUTHORITY"]).is_file():
            cmd.extend(["--ro-bind", env["XAUTHORITY"], "/run/game/Xauthority"])
            variables["XAUTHORITY"] = "/run/game/Xauthority"
    cmd.extend(["--ro-bind-try", str(run / "pipewire-0"), "/run/user/game/pipewire-0",
                "--ro-bind-try", str(run / "pulse/native"), "/run/user/game/pulse/native"])
    variables["PULSE_SERVER"] = "unix:/run/user/game/pulse/native"
    variables["PULSE_COOKIE"] = "/cache/xdg/pulse-cookie"
    # PID namespaces assign different PIDs inside the jail. Tag audio clients
    # with the trusted session token so Home can also mute their new streams.
    if token := env.get("COUCHMIX_AUDIO_TAG"):
        variables["PULSE_PROP"] = f"application.id={token}"
        variables["PIPEWIRE_PROPS"] = f"{{ application.id = \"{token}\" }}"
    for key in ("LIBGL_ALWAYS_SOFTWARE", "GALLIUM_DRIVER"):
        if key in env:
            variables[key] = env[key]
    if target.kind == "native":
        if native_fd is not None:
            # ZIPs can discard Unix mode bits. Give this one file execute permission
            # at its original path in the read-only game, preserving relative resources.
            cmd.extend(["--perms", "0555", "--ro-bind-data", str(native_fd), str(path)])
        argv = [str(path)]
    elif target.kind == "love":
        argv = ["love", str(path.parent if path.name == "main.lua" else path)]
    elif target.kind == "godot":
        flag, value = ("--path", path.parent) if path.name == "project.godot" else ("--main-pack", path)
        if work is not None:
            argv = ["/usr/local/bin/godot4", "--headless", "--path", str(path.parent), "--import"]
        else:
            argv = ["/usr/local/bin/godot4", flag, str(value), "--fullscreen", "--log-file", "/cache/xdg/godot.log"]
    else:
        variables["COG_PLATFORM_WL_VIEW_FULLSCREEN"] = "1"
        cmd.extend(["--ro-bind", str(Path(__file__).with_name("web.py")), "/run/game/web.py"])
        argv = ["/usr/bin/python3", "-I", "/run/game/web.py", str(path.relative_to("/app"))]
    for key, value in variables.items():
        cmd.extend(["--setenv", key, value])
    if seccomp_fd is not None:
        cmd.extend(["--seccomp", str(seccomp_fd)])
    return [*cmd, "--remount-ro", "/", "--", *argv, *(target.args if work is None else ())]


def filter_fd(web=False):
    # The WebKit network and renderer processes create their own nested sandbox.
    # Other games have no reason to manipulate mount or user namespaces.
    import seccomp
    policy = seccomp.SyscallFilter(defaction=seccomp.ALLOW)
    policy.add_arch(seccomp.Arch.X86)
    deny = ("ptrace process_vm_readv process_vm_writev keyctl add_key request_key userfaultfd bpf "
            "perf_event_open init_module finit_module delete_module kexec_load kexec_file_load reboot "
            "swapon swapoff quotactl settimeofday clock_settime clock_adjtime adjtimex syslog acct "
            "vhangup open_by_handle_at name_to_handle_at fanotify_init").split()
    if not web:
        deny.extend(("mount umount2 pivot_root chroot mount_setattr move_mount open_tree fsopen fsconfig "
                     "fsmount fspick unshare setns").split())
        policy.add_rule(seccomp.ERRNO(errno.EPERM), "clone", seccomp.Arg(0, seccomp.MASKED_EQ, 0x10000000, 0x10000000))
    for name in deny:
        policy.add_rule(seccomp.ERRNO(errno.EPERM), name)
    for name in ("io_uring_setup", "io_uring_enter", "io_uring_register", "clone3"):
        policy.add_rule(seccomp.ERRNO(errno.ENOSYS), name)
    for ioctl in (0x5412, 0x541C):
        policy.add_rule(seccomp.ERRNO(errno.EPERM), "ioctl", seccomp.Arg(1, seccomp.MASKED_EQ, 0xffffffff, ioctl))
    policy.add_rule(seccomp.ERRNO(errno.EOPNOTSUPP), "fallocate", seccomp.Arg(1, seccomp.MASKED_EQ, 1, 1))
    fd = os.memfd_create("couchmix-seccomp", 0)
    with os.fdopen(os.dup(fd), "wb") as stream:
        policy.export_bpf(stream)
    os.lseek(fd, 0, os.SEEK_SET)
    return fd
