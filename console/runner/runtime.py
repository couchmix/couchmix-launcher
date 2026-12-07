"""Start and control a graphical session. Steam owns a single persistent scope."""
import asyncio
from contextlib import ExitStack
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runner import diagnostics, game_network, hardware, jail
from library import steam

LOCAL_UNIT = "couchmix-local-game.scope"
STEAM_UNIT = "couchmix-steam.scope"


async def tool(argv, timeout=3):
    try:
        proc = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.DEVNULL)
    except OSError:
        return 127, ""
    try:
        data, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError):
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await proc.wait()
        if asyncio.current_task().cancelling():
            raise
        return 124, ""
    return proc.returncode, data.decode(errors="replace")


def scope_command(unit, command):
    return ["systemd-run", "--user", "--scope", "--collect", "--quiet", f"--unit={unit}",
            "-p", "TasksMax=" + ("infinity" if unit == STEAM_UNIT else "4096"),
            "-p", f"MemoryMax={hardware.auto_memory_max(hardware.memtotal_bytes())}",
            "-p", "TimeoutStopSec=4s", "--", *command]


async def output_size():
    rc, text = await tool(["wlr-randr", "--json"], timeout=1)
    if not rc:
        try:
            for output in json.loads(text):
                if output.get("enabled"):
                    for mode in output["modes"]:
                        if mode.get("current"):
                            return int(mode["width"]), int(mode["height"])
        except (KeyError, TypeError, ValueError):
            pass
    return 1920, 1080


@dataclass
class Session:
    process: asyncio.subprocess.Process
    unit: str | None
    log_path: Path
    stats_path: Path
    window: str
    steam: bool
    audio_tag: str
    existing_windows: frozenset = frozenset()
    import_marker: Path | None = None
    nested: bool = False
    network_task: asyncio.Task | None = None
    network_pending: bool = False
    network_error: str | None = None
    fps_limit_supported: bool = False
    pending_fps_limit: int | None = None
    capped: bool = False
    stats_task: asyncio.Task | None = None

    @property
    def preparing(self):
        return self.process.returncode is None and (self.network_pending or
                (self.import_marker is not None and not self.import_marker.exists()))

    @property
    def pid(self):
        return self.process.pid


async def start(gid, root, save, logs, scoped=True, bwrap="bwrap", cache=None, *, alongside_steam=False, steam_consent=None,
                data=None, internet=True):
    # A client has no game ID. Only Valve handles Steam game launches.
    is_steam = gid is None
    stamp = str(time.time_ns())
    logs.mkdir(parents=True, exist_ok=True)
    log = logs / (stamp + "-" + (gid or "steam").replace(":", "-") + ".log")
    stats = log.with_suffix(".stats")
    stats.touch()
    env = os.environ.copy()
    tag = "couchmix.game." + stamp
    env.update(COUCHMIX_AUDIO_TAG=tag, PULSE_PROP=f"application.id={tag}", PIPEWIRE_PROPS=f'{{ application.id = "{tag}" }}')
    env.pop("COUCHMIX_NETWORK_GATE", None)
    env.pop("COUCHMIX_SHARED_DATA", None)
    import_marker = None
    if is_steam:
        if steam_consent is None or not steam_consent.is_file():
            raise ValueError("Steam download consent is required.")
        window = "steam"
        command = [sys.executable, "-I", str(Path(__file__).with_name("steam_client.py")),
                   str(steam_consent), str(root), str(log.with_suffix(".bootstrap")), "-gamepadui", "-tenfoot"]
    else:
        from runner.manifest import resolve
        target = resolve(root)
        window = {"native": target.path.stem, "godot": "Godot", "love": "love", "web": "cog"}[target.kind]
        if data is not None:
            env["COUCHMIX_SHARED_DATA"] = str(data)
        save.mkdir(parents=True, exist_ok=True)
        command = [sys.executable, "-I", str(Path(__file__).resolve()), str(root), str(save), bwrap,
                   str(cache) if cache is not None else ""]
        if target.path.name == "project.godot":
            import_marker = log.with_suffix(".ready")
            command.append(str(import_marker))
    nested = bool(shutil.which("gamescope")) and os.environ.get("COUCHMIX_NO_GAMESCOPE") != "1"
    stats_fifo = log.with_suffix(".stats-pipe") if is_steam and nested else None
    if nested:
        width, height = await output_size()
        display = log.with_suffix(".display")
        display.touch(mode=0o600)
        backend = []
        window = "gamescope"
        if alongside_steam:
            # The native Wayland backend hardcodes its app_id. SDL lets labwc
            # distinguish this window from the still-running Steam compositor.
            window = "gamescope-steam" if is_steam else "gamescope-local"
            backend = ["--backend", "sdl"]
            env.update(SDL_VIDEODRIVER="wayland", SDL_VIDEO_WAYLAND_WMCLASS=window, SDL_VIDEO_X11_WMCLASS=window)
        command = ["gamescope", "-W", str(width), "-H", str(height), "-w", "1920", "-h", "1080",
                   "-f", "--expose-wayland", "--force-grab-cursor", "--stats-path", str(stats_fifo or stats),
                   "--ready-fd", str(display), *backend, *(["-e"] if is_steam else []), "--", *command]
    unit = (STEAM_UNIT if is_steam else LOCAL_UNIT) if scoped else None
    if unit:
        command = scope_command(unit, command)
    before = await toplevels()
    gate = game_network.GameNetwork() if not is_steam and internet else None
    try:
        if gate:
            env["COUCHMIX_NETWORK_GATE"] = str(gate.directory)
        if stats_fifo:
            os.mkfifo(stats_fifo, 0o600)
        with log.open("ab") as stream:
            proc = await asyncio.create_subprocess_exec(*command, stdin=asyncio.subprocess.DEVNULL, stdout=stream,
                                                       stderr=stream, env=env, start_new_session=True)
    except BaseException:
        if gate:
            gate.close()
        if stats_fifo:
            stats_fifo.unlink(missing_ok=True)
        raise
    session = Session(proc, unit, log, stats, window, is_steam, tag, before, import_marker, nested)
    if stats_fifo:
        session.stats_task = asyncio.create_task(diagnostics.capture_steam_stats(proc, stats_fifo, stats))
    # Stock trixie-backports 3.16.22 accepts the X property but overwrites
    # its effect on each paint. Only use it on explicitly verified builds.
    session.fps_limit_supported = bool(nested and shutil.which("xprop") and
                                       os.environ.get("COUCHMIX_GAMESCOPE_FPS_LIMIT") == "1")
    if gate:
        session.network_pending = True
        session.network_task = asyncio.create_task(watch_network(session, gate))
    return session


async def watch_network(session, gate):
    # The game can exit before its namespace is announced or while pasta
    # configures the TAP. In either case interrupt startup and close its fds.
    game_exit = asyncio.create_task(session.process.wait())

    def serve():
        gate.start_network(timeout=None if session.import_marker else 30)
        session.network_pending = False
        gate.wait_network()

    transport = asyncio.create_task(asyncio.to_thread(serve))
    try:
        await asyncio.wait((game_exit, transport), return_when=asyncio.FIRST_COMPLETED)
        if transport.done():
            try:
                transport.result()
            except (ValueError, OSError, RuntimeError) as exc:
                if session.process.returncode is None:
                    session.network_error = f"Could not start the game's internet connection: {exc}"
                    with session.log_path.open("a") as stream:
                        print(session.network_error, file=stream)
                    # The game is still behind bwrap's startup barrier.
                    await close(session, close_window=False)
    finally:
        await asyncio.to_thread(gate.release)
        await asyncio.gather(transport, return_exceptions=True)
        gate.close()
        game_exit.cancel()
        await asyncio.gather(game_exit, return_exceptions=True)


async def toplevels(*matches):
    rc, output = await tool(["wlrctl", "toplevel", "list", *matches], timeout=1)
    if rc:
        return frozenset()
    selectors = set()
    for line in output.splitlines():
        app, sep, title = line.partition(": ")
        if sep and (app or title):
            selectors.add(app or f"title:{title}")
    return frozenset(selectors)


def steam_client_window(selector):
    return selector.casefold() in ("steam", "steamwebhelper", "title:steam", "title:steam big picture mode")


async def steam_focused(session):
    active = await toplevels("state:active")
    if session.nested:
        return session.window in active
    return any(steam_client_window(w) or w.casefold().startswith("steam_app_") or w.casefold() == "zenity"
               for w in active)


async def steam_uri(uri):
    rc, _ = await tool(["/usr/games/steam", uri], timeout=8)
    if rc:
        raise ValueError("Steam did not accept the request.")


def gamescope_display(session):
    try:
        fields = session.log_path.with_suffix(".display").read_text().split()
    except OSError:
        return None
    return fields[0] if fields and re.fullmatch(r":[0-9]+", fields[0]) else None


async def set_fps_limit(session, limit):
    display = gamescope_display(session)
    if not session.nested or not display:
        return False
    rc, _ = await tool(["xprop", "-display", display, "-root", "-format", "GAMESCOPE_FPS_LIMIT", "32c",
                        "-set", "GAMESCOPE_FPS_LIMIT", str(limit)], timeout=1)
    return rc == 0


async def focused_apps(session):
    display = gamescope_display(session)
    if display is None:
        return
    try:
        proc = await asyncio.create_subprocess_exec("xprop", "-display", display, "-root", "-notype",
                                                    "-spy", "GAMESCOPE_FOCUSED_APP_GFX",
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    except OSError:
        return
    try:
        while line := await proc.stdout.readline():
            value = re.search(rb" = (0x[0-9a-fA-F]+|[0-9]+)", line)
            yield int(value[1], 0) if value else None
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await proc.wait()


async def mapped(session, appid=None, *, client_ui=False):
    if session.nested:
        # Gamescope publishes the global focus window after its first completed
        # buffer commit. The outer labwc surface can be mapped much earlier.
        display = gamescope_display(session)
        if not display:
            return False
        rc, props = await tool(["xprop", "-display", display, "-root", "-notype",
                                "GAMESCOPE_FOCUSED_WINDOW", "GAMESCOPE_FOCUSED_APP_GFX"], timeout=1)
        values = {name: int(value, 0) for name, value in
                  re.findall(r"^(GAMESCOPE_FOCUSED_\w+) = (0x[0-9a-fA-F]+|[0-9]+)$", props, re.M)}
        if rc or not values.get("GAMESCOPE_FOCUSED_WINDOW"):
            return False
        if appid and values.get("GAMESCOPE_FOCUSED_APP_GFX") != int(appid):
            return False
        if client_ui:
            # The client updater can commit a surface and start Steam's IPC
            # before the sign-in or Big Picture UI exists. Inspect the X window
            # inside this Gamescope instance, not labwc's outer window.
            xid = hex(values["GAMESCOPE_FOCUSED_WINDOW"])
            rc, wm_class = await tool(["xprop", "-display", display, "-id", xid, "-notype", "WM_CLASS"], timeout=1)
            if rc or '"steamwebhelper"' not in wm_class.casefold():
                return False
        return await window("find", session.window)
    windows = await toplevels()
    new = windows - session.existing_windows - {"couchmix-launcher"}
    candidates = new
    if session.steam:
        clients = {w for w in new if steam_client_window(w)}
        if client_ui:
            # On labwc the Xwayland instance name is the toplevel app ID.
            # The updater can be just ": Steam", while both the signed-out
            # and signed-in Big Picture clients are steamwebhelper windows.
            candidates = {w for w in clients if w.casefold() == "steamwebhelper"}
        elif appid:
            candidates = {w for w in windows if w.casefold() == f"steam_app_{appid}"}
        else:
            candidates = {w for w in clients if w.casefold() == "steamwebhelper"} or clients
    # A direct Wayland/Xwayland game can choose its own app ID. Prefer a
    # known selector, then a single newly mapped window, for later focus.
    selected = session.window if session.window in candidates else None
    if selected is None and len(candidates) == 1:
        selected = next(iter(candidates))
    if selected is None or not await window("find", selected):
        return False
    session.window = selected
    return True


async def window(action, app_id):
    selector = app_id if app_id.startswith("title:") else f"app_id:{app_id}"
    rc, _ = await tool(["wlrctl", "toplevel", action, selector], timeout=1)
    return rc == 0


async def audio(session, mute, appid=None):
    rc, output = await tool(["pw-dump"], timeout=1.5)
    if rc:
        return
    try:
        nodes = json.loads(output)
    except ValueError:
        return
    pids = set(diagnostics.scope_pids(diagnostics.scope_path(session.pid, session.unit)))
    if appid and session.steam:
        pids.update(steam.game_processes(appid))
    ids = []
    for node in nodes:
        props = (node.get("info") or {}).get("props", {})
        if not str(props.get("media.class", "")).startswith("Stream/Output/Audio"):
            continue
        pid = str(props.get("application.process.id", ""))
        if props.get("application.id") == session.audio_tag or (pid.isdecimal() and int(pid) in pids):
            if type(node.get("id")) is int:
                ids.append(str(node["id"]))
    await asyncio.gather(*(tool(["wpctl", "set-mute", i, "1" if mute else "0"]) for i in ids))


async def freeze(session, paused):
    if session.unit:
        rc, _ = await tool(["systemctl", "--user", "freeze" if paused else "thaw", session.unit])
        if rc:
            raise ValueError("Could not suspend the game." if paused else "Could not resume the game.")
    else:
        os.killpg(session.pid, signal.SIGSTOP if paused else signal.SIGCONT)


async def close(session, *, was_frozen=False, close_window=True):
    if was_frozen:
        try:
            await freeze(session, False)
        except (ValueError, ProcessLookupError):
            pass
    if session.process.returncode is None:
        if close_window:
            await window("close", session.window)
        try:
            await asyncio.wait_for(session.process.wait(), .5)
        except TimeoutError:
            if session.unit:
                await tool(["systemctl", "--user", "stop", session.unit], timeout=6)
            else:
                try:
                    os.killpg(session.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
    if session.process.returncode is None:
        try:
            await asyncio.wait_for(session.process.wait(), 3)
        except TimeoutError:
            if session.unit:
                await tool(["systemctl", "--user", "kill", "--signal=KILL", session.unit])
            else:
                try:
                    os.killpg(session.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            await asyncio.wait_for(session.process.wait(), 2)
    if session.stats_task:
        await session.stats_task


def shader_work(session, proc=Path("/proc")):
    # Replaying downloaded pipelines continues after the ACF reports installed.
    # Check workers belonging to our Steam scope (or our session in --no-scope).
    scope = diagnostics.scope_path(session.pid, session.unit)
    if scope:
        paths = (proc / str(pid) for pid in diagnostics.scope_pids(scope))
    else:
        paths = (path for path in proc.iterdir() if path.name.isdecimal())
    for path in paths:
        try:
            exe = path.joinpath("exe").readlink().name
            if exe not in ("fossilize_replay", "fossilize-replay"):
                continue
            if scope or (session.unit and session.unit in (path / "cgroup").read_text().strip().split("/")):
                return True
            if os.getsid(int(path.name)) == session.pid:
                return True
        except OSError:
            continue
    return False


async def shutdown_steam(session, client_ready):
    if session.process.returncode is None and client_ready:
        # Do not re-invoke the Debian installer after an interrupted bootstrap.
        await tool(["/usr/games/steam", "-shutdown"], timeout=5)
        try:
            await asyncio.wait_for(session.process.wait(), 4)
        except TimeoutError:
            pass
    await close(session, close_window=False)


async def close_app(appid):
    # PID descriptors pin process identity if a launcher exits while we scan.
    for sig, wait in ((signal.SIGTERM, 2), (signal.SIGKILL, 1)):
        pids = steam.game_processes(appid)
        if not pids:
            return
        for pid in pids:
            try:
                fd = os.pidfd_open(pid)
                try:
                    if pid in steam.game_processes(appid, pids=[pid]):
                        signal.pidfd_send_signal(fd, sig)
                finally:
                    os.close(fd)
            except ProcessLookupError:
                pass
        until = time.monotonic() + wait
        while time.monotonic() < until:
            if not steam.game_processes(appid):
                return
            await asyncio.sleep(.15)
    if steam.game_processes(appid):
        raise ValueError("Steam is still closing the game.")


def enter(argv):
    root, save = Path(argv[0]).resolve(strict=True), Path(argv[1])
    bwrap = argv[2]
    cache = Path(argv[3]) if len(argv) > 3 and argv[3] else save.with_name(f".{save.name}.cache")
    runtime_cache = cache / "runtime"
    runtime_cache.mkdir(parents=True, exist_ok=True)
    target = jail.resolve(root)
    fd = jail.filter_fd(target.kind == "web")
    upper = None
    if target.path.name == "project.godot":
        from runner import godot
        version = subprocess.check_output([godot.GODOT, "--version"], timeout=10).strip()

        def run_import(upper, work):
            cmd = jail.command(root, save, bwrap=bwrap, seccomp_fd=fd, upper=upper, work=work)
            subprocess.run(cmd, check=True, pass_fds=(fd,))
            os.lseek(fd, 0, os.SEEK_SET)

        upper = godot.prepare(root, target.path.relative_to(root), cache, version, run_import)
        if len(argv) > 4:
            Path(argv[4]).touch()
    native_fd = None
    if target.kind == "native" and not os.access(target.path, os.X_OK):
        native_fd = os.open(target.path, os.O_RDONLY)
        os.set_inheritable(native_fd, True)
    with ExitStack() as stack:
        network_options = ()
        if directory := os.environ.get("COUCHMIX_NETWORK_GATE"):
            network_options, fds = game_network.bwrap_options(Path(directory), stack)
            for handle in fds:
                os.set_inheritable(handle, True)
        cmd = jail.command(root, save, cache=runtime_cache, bwrap=bwrap, seccomp_fd=fd, upper=upper, native_fd=native_fd,
                           data=os.environ.get("COUCHMIX_SHARED_DATA"), network_options=network_options)
        os.execvp(cmd[0], cmd)


if __name__ == "__main__":
    enter(sys.argv[1:])
