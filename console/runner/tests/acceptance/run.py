"""Run with python3 run.py [libretro|web] on Linux with bwrap and SDL2/WPE dev packages.
The web case needs a working EGL display. All payloads, cores and saves are temporary.
"""
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
RUNTIMES = HERE.parent.parent / "runtimes"


def compile_c(output, source, packages, *extra):
    flags = subprocess.check_output(["pkg-config", "--cflags", "--libs", *packages], text=True)
    subprocess.run(["cc", "-O2", *extra, str(source), "-o", str(output), *shlex.split(flags)], check=True)


def run_test(kind, tmp):
    payload = tmp / "payload"
    save = tmp / "save"
    payload.mkdir()
    save.mkdir()
    cmd = ["bwrap", "--die-with-parent", "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib",
           "--symlink", "usr/bin", "/bin", "--ro-bind", "/etc", "/etc", "--ro-bind", "/sys", "/sys", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--ro-bind", str(payload), "/app/payload",
           "--bind", str(save), "/save", "--ro-bind", str(tmp / "runtime"), "/runtime"]
    if Path("/lib64").exists():
        cmd += ["--symlink", "usr/lib64", "/lib64"]
    if kind == "libretro":
        compile_c(tmp / "runtime", RUNTIMES / "couchmix_libretro.c", ["sdl2"], '-DCOUCHMIX_CORE_DIR="/cores"', "-ldl", "-lm")
        cores = tmp / "cores"
        cores.mkdir()
        compile_c(cores / "gambatte_libretro.so", HERE / "core.c", ["sdl2"], "-shared", "-fPIC")
        (payload / "test.gb").write_bytes(b"X")
        cmd += ["--ro-bind", str(cores), "/cores",
                "--setenv", "SDL_VIDEODRIVER", "dummy", "--setenv", "SDL_AUDIODRIVER", "dummy",
                "/runtime", "--adapter", "libretro-gb", "/app/payload/test.gb"]
    else:
        packages = ["sdl2", "wpe-webkit-2.0", "wpebackend-fdo-1.0", "egl", "glesv2", "wayland-server"]
        compile_c(tmp / "runtime", RUNTIMES / "couchmix_web.c", packages, "-DHAVE_WPE_WEBKIT", "-pthread")
        compile_c(tmp / "probe.so", HERE / "web_probe.c", packages, "-shared", "-fPIC", "-ldl")
        shutil.copyfile(HERE / "index.html", payload / "index.html")
        # Keep physical controllers out of slot zero while allowing EGL to access the GPU.
        if Path("/dev/dri").exists():
            cmd += ["--dev-bind", "/dev/dri", "/dev/dri"]
        xdg = os.environ["XDG_RUNTIME_DIR"]
        cmd += ["--setenv", "SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", "1", "--bind", xdg, xdg, "--ro-bind", str(tmp / "probe.so"), "/probe.so",
                "--setenv", "LD_PRELOAD", "/probe.so", "/runtime", "--keymap", "arrows-zx"]
    for launch in (1, 2):
        try:
            result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=25)
        except subprocess.TimeoutExpired as exc:
            print((exc.stdout or b"").decode(), flush=True)
            raise
        log = result.stdout
        print(log, flush=True)
        if kind == "libretro":
            result.check_returncode()
            assert (save / "sram.bin").read_bytes() == bytes([launch])
            assert "frame 3 button 1" in log and "frame 7 button 0" in log
            assert 850 <= int(re.search(r"elapsed (\d+)", log)[1]) <= 1350
        elif launch == 1:
            result.check_returncode()
            assert all(f"fixture: {event}" in log for event in ("fresh", "keydown", "keyup"))
        else:
            assert result.returncode == 1 and "fixture: persisted" in log and "web process terminated" in log


if __name__ == "__main__":
    for kind in sys.argv[1:] or ["libretro", "web"]:
        if kind not in ("libretro", "web"):
            raise SystemExit("expected libretro or web")
        with tempfile.TemporaryDirectory() as directory:
            run_test(kind, Path(directory))
