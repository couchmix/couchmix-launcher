"""Bound process evidence without putting proc reads on a deadline path."""

from contextlib import ExitStack
import hashlib
import os
import re
import signal
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path

THREAD_LIMIT = 64
STAT_BYTES = 4096
WAIT_BYTES = 128
SAMPLE_SECONDS = 0.25
FRESH_NS = 1_000_000_000


def symbolize_crash(game, bwrap):
    """Read this run's last crash marker and resolve it against its still-pinned cart."""
    from runner.jail import seccomp_filter_fd

    try:
        with open(game.log_path, "rb") as log:
            log.seek(max(0, os.fstat(log.fileno()).st_size - 8192))
            matches = re.findall(rb"(?:^couchmix-executable: ([a-f0-9]{1,16}) ([a-f0-9]{1,16}) ([a-f0-9]{0,2048})\n)?"
                                 rb"^couchmix-backtrace:((?: [a-f0-9]{16}){1,25})$", log.read(8192), re.M)
    except OSError:
        return []
    if not matches:
        return []
    device, inode, encoded, offsets = matches[-1]
    addresses = offsets.decode("ascii").split()[:16]
    frames = [{"address": hex(int(offset, 16))} for offset in addresses]
    # Debug sections are cart input. Give the native decoder just the exact
    # executable it needs, with the game's syscall restrictions and no network.
    # Bound memory, runtime and output independently of the contents of DWARF.
    try:
        # Pin the leaf through directory descriptors. Treat every marker in
        # the game-controlled log as untrusted, including the reported path.
        if not device or not inode:
            return frames
        relative = os.fsdecode(bytes.fromhex(encoded.decode())) if encoded else game.man.program
        parts = relative.split("/")
        if any(part in ("", ".", "..") for part in parts):
            return frames
        with ExitStack() as stack:
            directory = os.open(game.tree, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, directory)
            for part in parts[:-1]:
                directory = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                stack.callback(os.close, directory)
            binary = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            stack.callback(os.close, binary)
            identity = os.fstat(binary)
            if not stat.S_ISREG(identity.st_mode) or (identity.st_dev, identity.st_ino) != (int(device, 16), int(inode, 16)):
                return frames
            policy = stack.enter_context(os.fdopen(seccomp_filter_fd(), "rb"))
            output = stack.enter_context(tempfile.TemporaryFile())
            command = [bwrap, "--unshare-all", "--unshare-user", "--die-with-parent",
                       "--disable-userns", "--assert-userns-disabled", "--clearenv",
                       "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib"]
            if os.path.isdir("/usr/lib64"):
                command += ["--symlink", "usr/lib64", "/lib64"]
            command += ["--ro-bind", f"/proc/self/fd/{binary}", "/game",
                        "--remount-ro", "/", "--seccomp", str(policy.fileno()), "--",
                        "/usr/bin/prlimit", "--as=536870912", "--cpu=2", "--fsize=1048576", "--",
                        "/usr/bin/addr2line", "-f", "-C", "-e", "/game", *addresses]
            result = subprocess.run(command, pass_fds=(policy.fileno(), binary), stdin=subprocess.DEVNULL,
                                    stdout=output, stderr=subprocess.DEVNULL, timeout=3)
            if result.returncode not in (0, -signal.SIGXFSZ, 128 + signal.SIGXFSZ):
                return frames
            output.seek(0)
            lines = output.read(1048576).decode("utf-8", "replace").splitlines()
            clean = lambda s, limit: "".join(ch for ch in s if ch.isprintable())[:limit]
            for frame, function, location in zip(frames, lines[::2], lines[1::2]):
                if function != "??":
                    fn = clean(function, 160)
                    if fn:
                        frame["function"] = fn
                match = re.fullmatch(r"(.+):([1-9][0-9]{0,8})(?: \(discriminator [0-9]+\))?", location)
                if match:
                    path = clean(match[1], 512)
                    if path:
                        frame.update(file=path, line=int(match[2]))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        pass  # A stripped executable, old image or decoder failure still has PCs.
    return frames


def process_stat(pid, proc="/proc"):
    """Return the process identity and scheduling fields, or None."""
    try:
        with open(f"{proc}/{pid}/stat", errors="replace") as stream:
            raw = stream.read(STAT_BYTES)
        end = raw.rindex(")")
        fields = raw[end + 2 :].split()
        return {
            "pid": int(raw.split(" ", 1)[0]),
            "parent": int(fields[1]),
            "start_ticks": int(fields[19]),
            "state": fields[0],
            "name": raw[raw.index("(") + 1 : end][:64],
            "cpu_ticks": int(fields[11]) + int(fields[12]),
        }
    except (OSError, ValueError, IndexError):
        return None


def thread_ids(pid, limit, proc):
    """Read at most one more directory entry than the capture can retain."""
    tids = [str(pid)]
    with os.scandir(f"{proc}/{pid}/task") as entries:
        for entry in entries:
            if entry.name.isdecimal() and entry.name != str(pid):
                tids.append(entry.name)
                if len(tids) > limit:
                    break
    return sorted(tids[:limit], key=int), len(tids) > limit


def threads_of(pid, limit=THREAD_LIMIT, proc="/proc"):
    """Capture a bounded thread subset and report any omitted threads."""
    if type(pid) is not int or pid < 1:
        return None
    limit = min(THREAD_LIMIT, max(1, limit))
    try:
        tids, truncated = thread_ids(pid, limit, proc)
    except (OSError, ValueError):
        return None
    tick = os.sysconf("SC_CLK_TCK")
    states, waits, running, each, main = {}, {}, [], [], None
    unreadable = 0
    for tid in tids:
        record = process_stat(int(tid), f"{proc}/{pid}/task")
        if record is None:
            unreadable += 1
            continue
        try:
            with open(f"{proc}/{pid}/task/{tid}/wchan", errors="replace") as stream:
                raw = stream.read(WAIT_BYTES)
                truncated = truncated or len(raw) == WAIT_BYTES
                wchan = raw.strip() or "0"
        except OSError:
            unreadable += 1
            wchan = "?"
        state, name = record["state"], record["name"]
        states[state] = states.get(state, 0) + 1
        if wchan != "0":
            waits[wchan] = waits.get(wchan, 0) + 1
        if state == "R":
            running.append(name)
        each.append(f"{name} {state} {wchan}")
        if int(tid) == pid:
            main = {
                "state": state,
                "wchan": wchan,
                "cpu_s": round(record["cpu_ticks"] / tick, 2),
            }
    return {
        "main": main,
        "states": states,
        "waits": waits,
        "running": running,
        "each": each,
        "sampled_threads": len(each),
        "unreadable_threads": unreadable,
        "truncated": truncated,
    }


def file_sha256(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


CONSOLE_COMPATIBLE = ("raspberrypi,", "radxa,rock-5c")


def _is_console_hardware(release="/etc/couchmix-release", dt_compatible="/proc/device-tree/compatible"):
    try:
        with open(release, errors="replace") as stream:
            for line in stream:
                if line.startswith("BOARD=") and line.partition("=")[2].strip():
                    return True
    except OSError:
        pass
    try:
        with open(dt_compatible, "rb") as stream:
            compat = stream.read(512).decode("utf-8", "replace").lower()
        return any(token in compat for token in CONSOLE_COMPATIBLE)
    except OSError:
        return False


def gpu_render_status(
    dri="/dev/dri",
    environ=None,
    *,
    release="/etc/couchmix-release",
    dt_compatible="/proc/device-tree/compatible",
):
    """Inspect /dev/dri for a hardware GPU render node (renderD*).

    Surfaces GPU-less sibling boards (e.g. Radxa ROCK 5C Lite RK3582, where
    VOP2 creates card0 while Mali is fused off) and missing GPU firmware or
    DT overlays (panthor / v3d) when not running the headless software sim.
    """
    env = os.environ if environ is None else environ
    software_sim = (
        env.get("LIBGL_ALWAYS_SOFTWARE") == "1"
        or env.get("WLR_BACKENDS") == "headless"
        or env.get("WLR_RENDERER") == "pixman"
    )
    try:
        entries = sorted(os.listdir(dri))
    except OSError:
        entries = []
    cards = [name for name in entries if name.startswith("card")]
    renders = [name for name in entries if name.startswith("renderD")]
    if software_sim:
        return {
            "dri_cards": cards,
            "dri_render_nodes": renders,
            "gpu_render_ok": None,
            "gpu_render_error": None,
        }
    if renders:
        return {
            "dri_cards": cards,
            "dri_render_nodes": renders,
            "gpu_render_ok": True,
            "gpu_render_error": None,
        }
    if cards or _is_console_hardware(release, dt_compatible):
        return {
            "dri_cards": cards,
            "dri_render_nodes": [],
            "gpu_render_ok": False,
            "gpu_render_error": (
                f"no hardware GPU render node ({dri}/renderD*): "
                "unsupported GPU-less board (e.g. ROCK 5C Lite RK3582) or missing GPU driver/firmware"
            ),
        }
    return {
        "dri_cards": [],
        "dri_render_nodes": [],
        "gpu_render_ok": None,
        "gpu_render_error": None,
    }


def launcher_identity(root, shim, *, dri="/dev/dri", environ=None):
    """Hash the deployed services and the preloaded shim once, before launch
    deadlines. The shim runs inside the game and sets heartbeat, pause and
    checkpoint timing, so its binary is part of the identity."""
    root = Path(root)
    paths = sorted(
        path
        for directory, pattern in (
            ("supervisor", "*.py"),
            ("runner", "*.py"),
            ("runner", "*.c"),
            ("runner", "*.h"),
            ("library", "*.py"),
        )
        for path in (root / directory).glob(pattern)
    )
    digest = hashlib.sha256()
    names = []
    gpu = gpu_render_status(dri=dri, environ=environ)
    record = {
        "launcher_shim_path": shim,
        "launcher_shim_sha256": None,
        "dri_render_nodes": gpu["dri_render_nodes"],
        "gpu_render_error": gpu["gpu_render_error"],
    }
    try:
        for path in paths:
            name = path.relative_to(root).as_posix()
            digest.update(name.encode() + b"\0")
            digest.update(bytes.fromhex(file_sha256(path)))
            names.append(name)
        if not names:
            raise OSError("no deployed Python service sources")
        if shim is None:
            record["launcher_shim_error"] = "no preload shim found"
            digest.update(b"shim\0missing")
        else:
            record["launcher_shim_sha256"] = file_sha256(shim)
            digest.update(b"shim\0" + bytes.fromhex(record["launcher_shim_sha256"]))
        return {
            "launcher_source_sha256": digest.hexdigest(),
            "launcher_source_files": names,
            **record,
        }
    except OSError as error:
        return {
            "launcher_source_sha256": None,
            "launcher_source_files": names,
            "launcher_source_error": str(error)[:160],
            **record,
        }


class ThreadSampler:
    """One background worker retains only the latest immutable launch sample."""

    def __init__(
        self, identity, *, sample=threads_of, stat=process_stat, clock=time.monotonic_ns
    ):
        self.identity = identity
        self.sample, self.stat, self.clock = sample, stat, clock
        self.current = None
        self.latest = None
        self.started_ns = None
        self.sampling_game = None
        self.failures = 0
        self.wake = threading.Event()
        self.thread = None

    def watch(self, game):
        self.current = game
        if self.thread is None:
            self.thread = threading.Thread(
                target=self.run, daemon=True, name="thread evidence"
            )
            try:
                self.thread.start()
            except RuntimeError as error:
                self.failed(game, error)
                self.thread = None
        self.wake.set()

    def run(self):
        while True:
            game = self.current
            if game is not None and not game.exited.is_set():
                try:
                    self.capture(game)
                except Exception as error:
                    self.failed(game, error)
            self.wake.wait(SAMPLE_SECONDS)
            self.wake.clear()

    def failed(self, game, error=None):
        self.failures += 1
        game.diagnostic_failures = getattr(game, "diagnostic_failures", 0) + 1
        if error is not None:
            game.diagnostic_error = str(error)[:160]

    def capture(self, game):
        """Never publish a sample after its target launch or process changed.
        Return the published sample, or None. The kill path also calls this
        for a SIGTERM-first kill, so keep the start time local."""
        pid = game.game_pid or game.pid
        self.sampling_game = game
        started = self.started_ns = self.clock()
        before = self.stat(pid)
        if before is None:
            self.failed(game)
            return
        expected = getattr(game, "game_start_ticks", None) if game.game_pid else None
        if expected is not None and before["start_ticks"] != expected:
            self.failed(game)
            return
        threads = self.sample(pid)
        after = self.stat(pid)
        completed = self.clock()
        valid = after is not None and before["start_ticks"] == after["start_ticks"]
        if (
            not valid
            or threads is None
            or game.exited.is_set()
            or self.current is not game
            or pid != (game.game_pid or game.pid)
        ):
            self.failed(game)
            return
        progress = getattr(getattr(game, "saves", None), "sync_progress", None)
        try:
            saved = progress() if callable(progress) else None
        except Exception as error:
            saved = {"observer_failed": True, "error": str(error)[:160]}
        self.latest = (
            game,
            {
                "sampled_pid": pid,
                "process_start_ticks": before["start_ticks"],
                "observed_ns": started,
                "completed_ns": completed,
                "threads": threads,
                "save_progress": saved,
                "verified_process": expected is not None,
            },
        )
        return self.latest

    def snapshot(self, game, signal_ns, trigger_ns=None, latest=None):
        """Read evidence without locks, process reads, or output. A sample
        observed before trigger_ns is only "cached": the trigger can change
        the threads after it. latest is a sample the kill path just took."""
        record = {
            "version": 1,
            **self.identity,
            "launch_id": game.launch_id,
            "cart": game.cart,
            "game": game.game_id,
            "profile": game.profile,
            "wrapper_pid": game.pid,
            "game_pid": game.game_pid,
            "unit": game.unit,
            "signal_ns": signal_ns,
            "trigger_ns": trigger_ns,
            "sampling_started_ns": self.started_ns
            if self.sampling_game is game
            else None,
            "sample_failures": getattr(game, "diagnostic_failures", 0),
            "sampler_error": getattr(game, "diagnostic_error", None),
            "sample_status": "unavailable",
        }
        latest = latest or self.latest
        if latest is None or latest[0] is not game:
            return record
        sample = latest[1]
        record.update(sample, age_ns=max(0, signal_ns - sample["observed_ns"]))
        if sample["sampled_pid"] != game.game_pid:
            record["sample_status"] = "wrapper_only"
        elif (
            getattr(game, "game_start_ticks", None) is not None
            and sample["process_start_ticks"] != game.game_start_ticks
        ):
            record["sample_status"] = "process_changed"
        elif not sample["verified_process"]:
            record["sample_status"] = "unverified_process"
        elif (
            sample["completed_ns"] > signal_ns
            or sample["observed_ns"] > sample["completed_ns"]
        ):
            record["sample_status"] = "invalid_time"
        elif record["age_ns"] > FRESH_NS:
            record["sample_status"] = "stale"
        elif trigger_ns is not None and sample["observed_ns"] < trigger_ns:
            record["sample_status"] = "cached"
        elif (
            (sample["save_progress"] or {}).get("observer_failed")
            or sample["threads"].get("unreadable_threads")
            or sample["threads"]["main"] is None
        ):
            record["sample_status"] = "incomplete"
        elif sample["threads"]["truncated"]:
            record["sample_status"] = "truncated"
        else:
            record["sample_status"] = "ready"
        return record
