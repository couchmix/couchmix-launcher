"""Terminal controls and streaming console output for couchmix dev."""
from contextlib import contextmanager
import os
from pathlib import Path
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time


def run_build(command, tick, **options):
    """Keep console output live while the user's compiler runs; Ctrl-C cancels its job."""
    group = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
             else {"start_new_session": True})
    with subprocess.Popen(command, **options, **group) as proc:
        try:
            while True:
                try:
                    output, _ = proc.communicate(timeout=.2)
                    return subprocess.CompletedProcess(command, proc.returncode, stdout=output)
                except subprocess.TimeoutExpired:
                    tick()
        except BaseException:
            # The shell and its compiler can both hold the output pipe open.
            try:
                if os.name == "nt":
                    proc.send_signal(signal.CTRL_BREAK_EVENT)
                else:
                    os.killpg(proc.pid, signal.SIGINT)
                proc.communicate(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                if os.name == "nt":
                    subprocess.run(["taskkill.exe", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
                else:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            raise


class Terminal:
    def __enter__(self):
        self.tty = sys.stdout.isatty() and sys.stdin.isatty()
        self.handles = []
        self.rows = 0
        self.escape = ""
        if self.tty and os.name == "nt":
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.windll.kernel32
            kernel.GetStdHandle.restype = wintypes.HANDLE
            handle = wintypes.HANDLE(kernel.GetStdHandle(-11))
            mode = wintypes.DWORD()
            if kernel.GetConsoleMode(handle, ctypes.byref(mode)) and kernel.SetConsoleMode(handle, mode.value | 4):
                self.handles.append((handle, mode.value))
            else:
                self.tty = False
        elif self.tty:
            import termios
            import tty
            self.old = termios.tcgetattr(sys.stdin)
            tty.setcbreak(sys.stdin)
        self.color = self.tty and os.environ.get("TERM") != "dumb" and not os.environ.get("NO_COLOR")
        return self

    def style(self, text, kind):
        if not self.color or not text:
            return text
        code = {"timing": 32, "error": 31, "log": 2}[kind]
        return f"\033[{code}m{text}\033[0m"

    def key(self):
        if not self.tty:
            return ""
        if os.name == "nt":
            import msvcrt
            if not msvcrt.kbhit():
                return ""
            key = msvcrt.getwch()
            if key in ("\x00", "\xe0"):
                msvcrt.getwch()
                return ""
        else:
            import select
            if self.escape and time.monotonic() >= self.escape_deadline:
                self.escape = ""
            while select.select([sys.stdin], [], [], 0)[0]:
                raw = os.read(sys.stdin.fileno(), 1)
                if not raw:
                    return ""
                key = chr(raw[0])
                if key == "\x1b":
                    self.escape = "prefix"
                elif self.escape == "prefix":
                    self.escape = "csi" if key == "[" else "sequence" if key == "O" else ""
                elif self.escape == "csi" and key == "[":
                    # Linux virtual consoles encode F1-F5 as ESC [[ A-E.
                    self.escape = "sequence"
                elif self.escape in ("sequence", "csi"):
                    self.escape = "sequence"
                    if "@" <= key <= "~":
                        self.escape = ""
                else:
                    break
                if self.escape:
                    self.escape_deadline = time.monotonic() + 0.15
            else:
                return ""
        if key == "\x03":
            raise KeyboardInterrupt
        return key.lower()

    def hud(self, text):
        if not self.tty:
            return
        cols, rows = shutil.get_terminal_size()
        if rows < 3:
            return
        if rows != self.rows:
            self.rows = rows
            sys.stdout.write(f"\033[1;{rows - 1}r\033[{rows - 1};1H")
        sys.stdout.write(f"\0337\033[{rows};1H\033[2K" + text[:max(cols - 1, 1)] + "\0338")
        sys.stdout.flush()

    @contextmanager
    def prompt(self):
        self.__exit__(None, None, None)
        try:
            yield
        finally:
            self.__enter__()

    def __exit__(self, *exc):
        if self.tty:
            try:
                if self.rows:
                    sys.stdout.write(f"\033[r\033[{self.rows};1H\033[2K\n")
                    sys.stdout.flush()
            finally:
                if os.name == "nt":
                    import ctypes
                    for handle, mode in self.handles:
                        ctypes.windll.kernel32.SetConsoleMode(handle, mode)
                else:
                    import termios
                    termios.tcsetattr(sys.stdin, termios.TCSADRAIN, self.old)


class LiveLog:
    def __init__(self, argv):
        self.lines = queue.Queue(maxsize=512)
        self.start(argv)

    def start(self, argv):
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()

    def read(self):
        while line := self.proc.stdout.readline(8192):
            try:
                self.lines.put_nowait(line.decode("utf-8", "replace"))
            except queue.Full:
                pass

    def drain(self, emit):
        # Give hotkeys a turn even if the game produces logs faster than the terminal.
        for _ in range(self.lines.qsize()):
            try:
                line = self.lines.get_nowait()
            except queue.Empty:
                return
            emit(line)

    def close(self):
        try:
            self.proc.stdin.close()
        except BrokenPipeError:
            pass
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.reader.join()
        self.proc.stdout.close()


class WatchFilter:
    """Re-evaluate ignore rules when candidate paths or ignore metadata change."""
    def __init__(self, root):
        self.root = Path(root)
        self.names = None
        self.signature = None
        self.visible = ()
        self.dependencies = ()
        self.git_metadata = set()
        for directory in (self.root, *self.root.parents):
            self.git_metadata.add(directory / ".gitignore")
            marker = directory / ".git"
            if not marker.exists():
                continue
            gitdir = marker
            if marker.is_file():
                line = marker.read_text(errors="replace").strip()
                if line.startswith("gitdir: "):
                    gitdir = directory / line[8:]
            common = gitdir
            if (gitdir / "commondir").is_file():
                common = gitdir / (gitdir / "commondir").read_text().strip()
            self.git_metadata.update((gitdir / "index", common / "info/exclude", common / "config"))
            break
        self.git_metadata.add(Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "git/ignore")
        git = shutil.which("git")
        if git:
            configured = subprocess.run([git, "-C", str(root), "config", "--path", "--get", "core.excludesFile"],
                                        capture_output=True)
            if configured.returncode == 0:
                self.git_metadata.add(self.root / os.fsdecode(configured.stdout.rstrip(b"\r\n")))

    def apply(self, snapshot):
        names = snapshot.keys()
        changed = self.names != names
        if changed:
            directories = {p for name in names for p in Path(name).parents}
            self.dependencies = self.git_metadata | {self.root / p / ".gitignore" for p in directories}
        stamps = []
        for path in self.dependencies:
            try:
                st = path.stat()
                stamps.append((st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino))
            except OSError:
                stamps.append(None)
        if changed or stamps != self.signature:
            self.visible = tuple(visible_files(self.root, snapshot))
            self.names = set(names)
            self.signature = stamps
        return {name: snapshot[name] for name in self.visible}


def visible_files(root, snapshot):
    """Apply Git's own ignore rules, including nested files and negations."""
    if not snapshot:
        return snapshot
    git = shutil.which("git")
    if git:
        # Even on stdin Git interprets a leading colon as pathspec syntax.
        data = b"\0".join(b"./" + os.fsencode(key) for key in snapshot) + b"\0"
        result = subprocess.run([git, "-C", root, "check-ignore", "-z", "--stdin"],
                                input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if result.returncode in (0, 1):
            excluded = {os.fsdecode(key[2:]) for key in result.stdout.split(b"\0") if key}
            return {k: v for k, v in snapshot.items() if k not in excluded}
    # A freshly scaffolded directory need not have a Git repository or binary.
    import fnmatch
    import glob
    import re
    from functools import lru_cache

    def match_path(pattern, parts):
        # A whole ** component spans directories, while ordinary globs match
        # one component. A trailing /** matches descendants of its directory.
        @lru_cache(None)
        def visit(i, j):
            if i == len(pattern):
                return j == len(parts)
            if pattern[i] == "**":
                if i + 1 == len(pattern):
                    return j < len(parts)
                return visit(i + 1, j) or (j < len(parts) and visit(i, j + 1))
            return j < len(parts) and fnmatch.fnmatchcase(parts[j], pattern[i]) and visit(i + 1, j + 1)
        return visit(0, 0)

    @lru_cache(None)
    def rules(directory):
        try:
            lines = (Path(root) / directory / ".gitignore").read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError):
            return []
        result = []
        for pattern in lines:
            if not pattern or pattern.startswith("#"):
                continue
            negate = pattern.startswith("!")
            pattern = pattern[1:] if negate else pattern
            # Wildcards inside a bracket expression are already literal. Outside
            # it a backslash quotes one character, including a trailing space.
            pattern = re.sub(r"\\(.)|(\[!?]?[^]]+])| +$",
                             lambda m: m[2] or glob.escape(m[1] or ""), pattern)
            if not pattern:
                continue
            dirs = pattern.endswith("/")
            anchored = "/" in pattern.rstrip("/")
            result.append((pattern.strip("/").split("/"), anchored, dirs, negate))
        return result

    @lru_cache(None)
    def ignored(path, is_dir):
        if not path.parts:
            return False
        if ignored(path.parent, True):
            return True  # Git skips the subtree, including any negations inside it.
        excluded = False
        for parent in reversed(path.parents):
            for pattern, anchored, dirs, negate in rules(parent):
                parts = path.relative_to(parent).parts if anchored else (path.name,)
                if (is_dir or not dirs) and match_path(pattern, parts):
                    excluded = not negate
        return excluded

    return {k: v for k, v in snapshot.items() if not ignored(Path(k), False)}
