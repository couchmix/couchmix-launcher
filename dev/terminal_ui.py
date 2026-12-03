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

from templates.project_files import host_git, visible_files


def run_build(command, tick, *, timeout=None, interrupt_grace=1, **options):
    """Poll interactive controls while a cancellable subprocess runs."""
    group = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
             else {"start_new_session": True})
    deadline = time.monotonic() + timeout if timeout is not None else None
    with subprocess.Popen(command, **options, **group) as proc:
        try:
            while True:
                try:
                    output, errors = proc.communicate(timeout=.2)
                    return subprocess.CompletedProcess(command, proc.returncode, stdout=output, stderr=errors)
                except subprocess.TimeoutExpired:
                    tick()
                    if deadline is not None and time.monotonic() >= deadline:
                        raise subprocess.TimeoutExpired(command, timeout)
        except BaseException:
            # The shell and its compiler can both hold the output pipe open.
            try:
                if os.name == "nt":
                    proc.send_signal(signal.CTRL_BREAK_EVENT)
                else:
                    os.killpg(proc.pid, signal.SIGINT)
                proc.communicate(timeout=interrupt_grace)
            except (OSError, subprocess.TimeoutExpired):
                if os.name == "nt":
                    taskkill = Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"
                    subprocess.run([taskkill, "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
                    if proc.poll() is None:
                        proc.kill()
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

    def clear_footer(self, rows):
        if self.rows:
            # Reset the scrolling region and put normal output where the
            # footer began. The terminal may have shrunk since the last draw.
            row = max(1, min(self.rows, rows) - 1)
            sys.stdout.write(f"\033[r\033[{row};1H\033[J")
            self.rows = 0
            sys.stdout.flush()

    def hud(self, text, hotkeys, url):
        if not self.tty or os.environ.get("TERM") == "dumb":
            return False
        cols, rows = shutil.get_terminal_size()
        if rows != self.rows:
            self.clear_footer(rows)
            if rows < 4:
                return False
            self.rows = rows
            # Make room while the whole screen can still scroll. Jumping
            # directly to the new log row overwrites the last startup messages.
            sys.stdout.write(f"\n\n\n\033[1;{rows - 2}r\033[{rows - 2};1H")
        width = max(cols - 1, 0)
        def fit_fields(line, budget):
            while len(line) > budget and "  " in line:
                line = line.rsplit("  ", 1)[0]
            return line if len(line) <= budget else ""

        if url and len(url) <= width:
            stats = fit_fields(text, width - len(url) - 2)
            text = f"{stats}  {url}" if stats else url
        else:
            text = fit_fields(text, width) or text[:width]
        legend = self.style(fit_fields(hotkeys, width) or "q"[:width], "log")
        sys.stdout.write(f"\0337\033[{rows - 1};1H\033[2K{text}"
                         f"\033[{rows};1H\033[2K{legend}\0338")
        sys.stdout.flush()
        return True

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
                self.clear_footer(shutil.get_terminal_size().lines)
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
        home = Path.home().resolve()
        for directory in (self.root, *self.root.parents):
            if directory == home and directory != self.root:
                break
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
        git = host_git(root)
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
