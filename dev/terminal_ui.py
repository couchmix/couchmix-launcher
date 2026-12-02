"""Terminal controls and streaming console output for couchmix dev."""
import os
from pathlib import Path
import queue
import shutil
import signal
import subprocess
import sys
import threading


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
        return self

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
            if not select.select([sys.stdin], [], [], 0)[0]:
                return ""
            key = os.read(sys.stdin.fileno(), 1).decode("ascii", "ignore")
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


def visible_files(root, snapshot):
    """Apply Git's own ignore rules, including nested files and negations."""
    if not snapshot:
        return snapshot
    git = shutil.which("git")
    if git:
        data = b"\0".join(os.fsencode(key) for key in snapshot) + b"\0"
        result = subprocess.run([git, "-C", root, "check-ignore", "-z", "--stdin"],
                                input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if result.returncode in (0, 1):
            excluded = {os.fsdecode(key) for key in result.stdout.split(b"\0")}
            return {k: v for k, v in snapshot.items() if k not in excluded}
    # A freshly scaffolded directory need not have a Git repository or binary.
    import fnmatch
    rules = {}
    def ignored(name):
        path = Path(name)
        excluded = False
        for parent in reversed(path.parents):
            key = Path(root) / parent / ".gitignore"
            if key not in rules:
                try:
                    rules[key] = key.read_text(encoding="utf-8").splitlines()
                except (OSError, UnicodeError):
                    rules[key] = []
            relative = path.relative_to(parent)
            for pattern in rules[key]:
                if not pattern or pattern.startswith("#"):
                    continue
                negate = pattern.startswith("!")
                pattern = pattern[1:] if negate else pattern
                anchored = "/" in pattern.rstrip("/")
                dirs = pattern.endswith("/")
                pattern = pattern.strip("/")
                parts = relative.parts[:-1] if dirs else relative.parts
                names = ["/".join(parts[:i + 1]) for i in range(len(parts))] if anchored else parts
                if any(fnmatch.fnmatchcase(part, pattern) for part in names):
                    excluded = not negate
        return excluded
    return {k: v for k, v in snapshot.items() if not ignored(k)}
