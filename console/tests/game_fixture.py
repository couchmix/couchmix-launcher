"""Directory games, a socket client, and a disposable supervisor for console tests."""
import functools
import io
import json
import os
from pathlib import Path
import platform
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)
FIXTURES = Path(__file__).parent / "fixtures"
MiB = 1 << 20


def stage_game(dev_dir, slug, manifest=None, program=None):
    """Stage an executable as the SSH publisher does, before dev_register."""
    tree = Path(dev_dir, slug)
    executable = tree / "bin" / "game"
    executable.parent.mkdir(parents=True, exist_ok=True)
    executable.write_bytes(program if program is not None else b"#!/bin/sh\nexit 0\n")
    executable.chmod(0o755)
    entry = {"exec": ["bin/game"], **(manifest or {})}
    (tree / "couchmix.json").write_text(json.dumps({"games": {slug: entry}}))
    return tree


def release_archive(slug, entry):
    """A runnable one-game tarball for GitHub transport fixtures."""
    bundle = io.BytesIO()
    with tarfile.open(fileobj=bundle, mode="w:gz") as archive:
        for path, data, mode in (
            ("bin/game", b"#!/bin/sh\nexit 0\n", 0o755),
            ("couchmix.json", json.dumps({"games": {slug: entry}}).encode(), 0o644),
        ):
            info = tarfile.TarInfo(path)
            info.mode, info.size = mode, len(data)
            archive.addfile(info, io.BytesIO(data))
    return bundle.getvalue()


def bwrap_args(argv):
    """bwrap's arguments as the fake reads them: {"env": --setenv's,
    "binds": destination -> source (--bind, --ro-bind[-try], --dev-bind),
    "ro": the --ro-bind[-try] destinations, "flags": switches and launch barriers,
    "cmd": what runs in the jail}. argv is bwrap's arguments, without
    its name."""
    env, binds, ro, flags, cmd, i = {}, {}, set(), [], [], 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            cmd = argv[i + 1:]
            break
        n = BWRAP_ARITY.get(a, 0)
        if a == "--setenv":
            env[argv[i + 1]] = argv[i + 2]
        elif a in ("--bind", "--ro-bind", "--ro-bind-try", "--dev-bind"):
            binds[argv[i + 2]] = argv[i + 1]
            if a in ("--ro-bind", "--ro-bind-try"):
                ro.add(argv[i + 2])
        elif n == 0 or a == "--block-fd":
            flags.append(a)
        i += 1 + n
    return {"env": env, "binds": binds, "ro": ro, "flags": flags, "cmd": cmd}


BWRAP_ARITY = {"--setenv": 2, "--bind": 2, "--ro-bind": 2, "--ro-bind-try": 2, "--dev-bind": 2,
               "--dev-bind-try": 2, "--symlink": 2, "--file": 2, "--perms": 1, "--size": 1, "--tmpfs": 1,
               "--dir": 1, "--proc": 1, "--dev": 1, "--chdir": 1, "--hostname": 1, "--seccomp": 1,
               "--info-fd": 1, "--remount-ro": 1, "--ro-bind-data": 2, "--block-fd": 1, "--sync-fd": 1}


def fake_starts(root):
    """Each start of the fake bwrap under root, in order, as bwrap_args()."""
    try:
        with open(os.path.join(root, "fake-argv.jsonl")) as f:
            return [bwrap_args(json.loads(line)) for line in f]
    except FileNotFoundError:
        return []


def fake_pids(root):
    """Each fake jail's pids, in order: {"jail": its first process, "game"}."""
    try:
        with open(os.path.join(root, "fake-pids.jsonl")) as f:
            return [json.loads(line) for line in f]
    except FileNotFoundError:
        return []


# ─── a supervisor to talk to ──────────────────────────────────────────────

SUPERVISOR = os.path.join(CONSOLE, "supervisor", "couchmix_supervisor.py")


class Client:
    """One connection to the supervisor's socket. Every message it sends
    back (replies and broadcast events) is kept, in order."""

    def __init__(self, path, timeout=10):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        deadline = time.monotonic() + timeout
        while True:
            try:
                self.sock.connect(path)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
        self.msgs = []
        self.cond = threading.Condition()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        buf = b""
        while True:
            try:
                data = self.sock.recv(65536)
            except OSError:
                data = b""
            if not data:
                with self.cond:
                    self.msgs.append({"event": "_closed"})
                    self.cond.notify_all()
                return
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                with self.cond:
                    self.msgs.append(json.loads(line))
                    self.cond.notify_all()

    def mark(self):
        with self.cond:
            return len(self.msgs)

    def wait(self, pred, since=0, timeout=10):
        deadline = time.monotonic() + timeout
        with self.cond:
            while True:
                for m in self.msgs[since:]:
                    if pred(m):
                        return m
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self.cond.wait(left)

    def call(self, cmd, timeout=15, **kw):
        since = self.mark()
        self.sock.sendall((json.dumps({"cmd": cmd, **kw}) + "\n").encode())
        r = self.wait(lambda m: m.get("reply_to") == cmd, since, timeout)
        if r is None:
            raise TimeoutError(f"no reply to {cmd}")
        return r

    def events(self, name, since=0, **match):
        with self.cond:
            return [m for m in self.msgs[since:] if m.get("event") == name
                    and all(m.get(k) == v for k, v in match.items())]

    def wait_event(self, name, since=0, timeout=10, **match):
        return self.wait(lambda m: m.get("event") == name and all(m.get(k) == v for k, v in match.items()),
                         since, timeout)

    def close(self):
        # shutdown first: on Linux a close doesn't end the recv() _read is
        # blocked in, and the supervisor wouldn't see this client go.
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


class Supervisor:
    """The real supervisor in a subprocess, --no-scope, everything under root.
    scope=True runs each game in a systemd user scope, as on the Pi: that
    needs a user manager (the systemd sim, run-scope-tests.sh)."""

    def __init__(self, root, runner="bwrap", extra=(), env=None, scope=False):
        self.root = root
        self.env = {**os.environ, **(env or {})}
        self.dirs = {key: os.path.join(root, key) for key in ("dev", "results", "saves", "run")}
        for directory in self.dirs.values():
            os.makedirs(directory, exist_ok=True)
        self.sock = os.path.join(self.dirs["run"], "s.sock")
        entry = SUPERVISOR if runner == "bwrap" else __file__
        self.cmd = [sys.executable, "-B", entry, "--scope" if scope else "--no-scope", "--focus", "none",
                    "--home", str(root), "--socket", self.sock, "--runtime-dir", self.dirs["run"],
                    "--bwrap", runner, "--drm", "", "--video-driver", "offscreen",
                    "--game-env", "SDL_AUDIODRIVER=dummy", "--game-env", "LP_NUM_THREADS=0",
                    *extra]
        self.proc = None
        self.clients = []
        self.log_client = None

    def start(self):
        if os.path.exists(self.sock):
            os.remove(self.sock)
        log = open(os.path.join(self.root, "supervisor.out"), "a")
        self.proc = subprocess.Popen(self.cmd, stdout=log, stderr=subprocess.STDOUT, env=self.env)
        log.close()
        deadline = time.monotonic() + 15
        while not os.path.exists(self.sock):
            if self.proc.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("supervisor didn't start:\n" + self.output())
            time.sleep(0.05)
        # The socket is bound before the reap and reconcile; the first reply
        # comes after them.
        c = self.client()
        c.call("status", timeout=30)
        return c

    def client(self):
        c = Client(self.sock)
        self.clients.append(c)
        return c

    def output(self):
        try:
            with open(os.path.join(self.root, "supervisor.out")) as f:
                return f.read()[-4000:]
        except OSError:
            return ""

    def kill(self, sig=signal.SIGKILL):
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(sig)
            self.proc.wait(timeout=10)
        for c in self.clients:
            c.close()
        self.clients = []

    def pidfile(self):
        """The game's pidfile as the supervisor writes it: {"bwrap", "unit",
        "game", "jail"} (pids 0 when it didn't know them yet), or None."""
        try:
            with open(os.path.join(self.dirs["run"], "couchmix-game.pid")) as f:
                b, unit, game, jail = f.read().split()[:4]
            return {"bwrap": int(b), "unit": None if unit == "-" else unit, "game": int(game), "jail": int(jail)}
        except (OSError, ValueError):
            return None

    def cleanup(self):
        try:
            self.kill(signal.SIGTERM)
        finally:
            self.kill()
            # Detached games survive a supervisor restart. Clean up an unfinished
            # test's game if it did not make it through normal termination.
            record = self.pidfile()
            if record:
                for name in ("game", "jail", "bwrap"):
                    pid = record[name]
                    if pid:
                        try:
                            os.kill(pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass

    def sync_log(self, timeout=10):
        """Every event the supervisor has logged so far in events.jsonl: it
        writes them from a thread of its own (JsonLog), a moment after the
        reply or event they go with. Nothing to wait for once it has
        stopped: SIGTERM flushes the log, SIGKILL loses what was queued."""
        if not self.proc or self.proc.poll() is not None:
            return
        if self.log_client is None or self.log_client not in self.clients:
            try:
                self.log_client = self.client()
            except OSError:
                return
        try:
            self.log_client.call("sync_log", timeout=timeout)
        except (OSError, TimeoutError):
            pass  # gone meanwhile: what's in the file is all there is

    def events(self):
        """events.jsonl, with events.jsonl.1 before it once it has rotated:
        everything logged before the call, while the supervisor runs."""
        self.sync_log()
        out = []
        for name in ("events.jsonl.1", "events.jsonl"):
            try:
                with open(os.path.join(self.dirs["results"], name)) as f:
                    for line in f:
                        if line.endswith("\n"):  # a concurrent append may still be in progress
                            out.append(json.loads(line))
            except OSError:
                pass
        return out

    def save_path(self, gid, profile="default"):
        return os.path.join(self.dirs["saves"], profile, *gid.split(":", 1))


def fake_runner(root):
    path = os.path.join(root, "fake-bwrap")
    shutil.copyfile(FIXTURES / "fake_bwrap.py", path)
    os.chmod(path, 0o755)
    return path


FAKE_WLRCTL = r'''#!/bin/sh
# A stand-in for wlrctl, on the supervisor's PATH: each call goes in
# <dir>/fake-wlrctl.log. "toplevel close" tells the fake game its window
# was closed (fake-closed), and fails as wlrctl does when there's no such
# window (no fake-window: the game hasn't drawn, or has gone). With
# <dir>/fake-wlrctl-hang a close hangs instead, as a wlrctl that gets no
# answer.
here="$(dirname "$(dirname "$(readlink -f "$0")")")"
echo "$*" >> "$here/fake-wlrctl.log"
if [ "$1 $2" = "toplevel close" ]; then
  [ -e "$here/fake-wlrctl-hang" ] && exec sleep 5
  [ -e "$here/fake-window" ] || exit 1
  touch "$here/fake-closed"
fi
exit 0
'''


def fake_wlrctl(root):
    """The kit's wlrctl in <root>/bin: put that first on the supervisor's
    PATH. -> the directory."""
    d = os.path.join(root, "bin")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "wlrctl")
    with open(path, "w") as f:
        f.write(FAKE_WLRCTL)
    os.chmod(path, 0o755)
    return d


def fake_wlrctl_calls(root):
    try:
        with open(os.path.join(root, "fake-wlrctl.log")) as f:
            return f.read().splitlines()
    except FileNotFoundError:
        return []


def set_fake_mode(root, mode):
    with open(os.path.join(root, "fake-mode"), "w") as f:
        f.write(mode)


@functools.lru_cache(maxsize=1)
def counter_program():
    """Build the SDL2 game natively on an ARM64 test machine."""
    with tempfile.TemporaryDirectory(prefix="counter-") as tmp:
        executable = Path(tmp, "game")
        sdl = subprocess.run(["pkg-config", "--cflags", "--libs", "sdl2"], capture_output=True,
                             text=True, check=True).stdout.split()
        subprocess.run(["cc", "-O1", "-Wall", "-o", executable, FIXTURES / "counter.c", *sdl],
                       check=True, capture_output=True)
        return executable.read_bytes()


def read_counter(save_dir):
    """The counter in the counter's save, or None without one. A save that
    isn't a whole number fails the test that reads it."""
    try:
        with open(os.path.join(save_dir, "counter")) as f:
            text = f.read()
    except FileNotFoundError:
        return None
    if not text.endswith("\n") or not text.strip().isdigit():
        raise AssertionError(f"a torn save: {text!r}")
    return int(text)


@functools.lru_cache(maxsize=1)
def jail_works():
    """Whether the real jail can run here: bwrap able to make its
    namespaces and its own /proc (the sim with user namespaces, as
    run-library-tests.sh starts it), python3-seccomp, and cc
    with SDL2 for the counter. And an aarch64 machine: the counter is built
    here, and the validator takes only aarch64 programs."""
    ok = False
    try:
        from runner import jail
        if (platform.machine() in ("aarch64", "arm64") and shutil.which("bwrap") and shutil.which("cc")
                and jail.seccomp is not None
                and subprocess.run(["pkg-config", "--exists", "sdl2"]).returncode == 0):
            r = subprocess.run(["bwrap", "--unshare-user", "--unshare-pid", "--unshare-net", "--ro-bind", "/", "/",
                                "--proc", "/proc", "--dev", "/dev", "true"], capture_output=True)
            ok = r.returncode == 0
    except (ImportError, OSError):
        ok = False
    return ok


class FixtureProxy:
    """A fake compositor for fake_bwrap. Its one notification follows the game's window map."""

    def __init__(self):
        reader, self.writer = os.pipe()
        self.reader = os.fdopen(reader, "rb")

    def take_notification(self):
        reader, self.reader = self.reader, None
        return reader

    def set_frozen(self, frozen):
        return True

    def close(self):
        if self.reader is not None:
            self.reader.close()


if __name__ == "__main__":
    # The fake bwrap records the mounts and flags but creates no namespace.
    # Only the fake runner uses this entry point. Real-jail cases exercise
    # the production network handshake.
    from unittest.mock import patch
    from supervisor import couchmix_supervisor
    from runner import jail
    build = jail.Jail.build

    def fake_build(self):
        args, fds = build(self)
        self.proxy = FixtureProxy()
        # The extra option and descriptor exist only between this fake compositor
        # and fake_bwrap, which simulates both the compositor and the game.
        args[1:1] = ["--fixture-map-fd", str(self.proxy.writer)]
        self.fds.append(self.proxy.writer)
        return args, [*fds, self.proxy.writer]

    with (patch.object(jail.Jail, "display_socket", lambda self: None),
          patch.object(jail.Jail, "build", fake_build),
          patch.object(jail.Jail, "start_network", lambda self: None)):
        couchmix_supervisor.main()
