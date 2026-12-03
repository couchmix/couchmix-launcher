"""Terminal progress for the local simulator bootstrap."""
from collections import deque
from dataclasses import dataclass
import errno
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time


@dataclass
class _Step:
    label: str
    status: str = "pending"
    detail: str = "Waiting"
    received: int = None
    total: int = None
    started: float = 0.0


# msb 0.8.4's indicatif display prints one line per layer. Layer sizes are
# human-readable (rounded), and unknown sizes initially show as "1 B".
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_LAYER = re.compile(r"\blayer\s+(\d+)/(\d+)\s+")
_SIZE = r"([\d.]+)\s*([KMGT]?i?B)"
_BYTES = re.compile(_SIZE + r"\s*/\s*" + _SIZE)
_PHASES = {
    "Resolving": "Resolving image",
    "Merging": "Merging layers",
    "Writing fsmeta": "Writing filesystem metadata",
    "Writing vmdk": "Writing image",
    "Stitched": "Starting simulator",
    "Preparing sandbox": "Preparing sandbox",
    "Waiting for RAM backing": "Waiting for memory",
    "Preparing RAM backing": "Preparing memory",
    "Reusing RAM backing": "Reusing memory",
    "Syncing RAM backing": "Syncing memory",
    "Activating sandbox": "Starting simulator",
}


def _bytes(amount, unit):
    base = 1024 if "i" in unit else 1000
    power = "BKMGT".index(unit[0])
    return int(float(amount) * base ** power)


class BootstrapProgress:
    """A fixed four-row checklist. Workers update state, one timer paints the TTY."""

    def __init__(self, game, stream=None):
        self.stream = stream if stream is not None else sys.stderr
        self.tty = self.stream.isatty() and os.environ.get("TERM") != "dumb"
        self.steps = [_Step(label) for label in (
            "Simulator runtime", "Console image", "Arm64 toolchain & sysroot", f"Building & launching {game}")]
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread = None
        self.drawn = False
        self.layers = {}
        self.materializing = set()
        self.image_assembled = False
        self.console_mode = None

    def __enter__(self):
        if self.tty and os.name == "nt":
            import ctypes
            import msvcrt
            from ctypes import wintypes
            handle = wintypes.HANDLE(msvcrt.get_osfhandle(self.stream.fileno()))
            mode = wintypes.DWORD()
            kernel = ctypes.windll.kernel32
            if kernel.GetConsoleMode(handle, ctypes.byref(mode)) and kernel.SetConsoleMode(handle, mode.value | 4):
                self.console_mode = (handle, mode.value)
            else:
                self.tty = False
        if self.tty:
            self._draw()
            self.thread = threading.Thread(target=self._animate, daemon=True)
            self.thread.start()
        return self

    def __exit__(self, *exc):
        if exc[0] is not None and not self.closed:
            detail = "Interrupted" if exc[0] is KeyboardInterrupt else "Stopped"
            for number, step in enumerate(self.steps, 1):
                if step.status == "active":
                    self.fail(number, detail)
        self.close()

    @property
    def closed(self):
        return self.stop.is_set()

    def close(self):
        with self.lock:
            if self.stop.is_set():
                return
            self.stop.set()
            if self.drawn:
                self._draw()
        if self.thread:
            self.thread.join()
        if self.console_mode:
            import ctypes
            ctypes.windll.kernel32.SetConsoleMode(*self.console_mode)

    def _animate(self):
        while not self.stop.wait(.12):
            with self.lock:
                if not self.stop.is_set():
                    self._draw()

    def start(self, step, detail):
        self.update(step, detail)

    def done(self, step, detail="Ready"):
        self._set(step, "done", detail)

    def fail(self, step, detail="Failed"):
        self._set(step, "failed", detail)

    def update(self, step, detail, received=None, total=None):
        self._set(step, "active", detail, received, total)

    def _set(self, number, status, detail, received=None, total=None):
        with self.lock:
            if self.stop.is_set():
                return
            step = self.steps[number - 1]
            changed = (status, detail) != (step.status, step.detail)
            if changed or (received is not None and step.received is None):
                step.started = time.monotonic()
            step.status, step.detail = status, detail
            step.received, step.total = received, total
            if changed and not self.tty:
                print(f"[{number}/4] {step.label}  {detail}", file=self.stream, flush=True)

    def _line(self, number, width, now):
        step = self.steps[number - 1]
        spinner = "|/-\\"[int(now / .12) % 4]
        icon = {"active": spinner, "done": "+", "failed": "!", "pending": " "}[step.status]
        prefix = f"{icon} [{number}/4] {step.label}  "
        if step.received is None:
            return (prefix + step.detail)[:width]
        speed = step.received / max(now - step.started, .001) / 1_000_000
        rate = f"{speed:.1f} MB/s"
        stats = f"{step.received / 1_000_000:.1f} MB  {rate}"
        percent = f" {min(step.received / step.total, 1):.0%}" if step.total else ""
        available_bar = width - len(prefix + step.detail + percent + stats) - 6
        bar_length = min(16, max(4, available_bar))
        if step.total:
            ratio = min(step.received / step.total, 1)
            filled = int(ratio * bar_length)
            bar = "#" * filled + "-" * (bar_length - filled)
        else:
            position = int(now / .12) % bar_length
            bar = " " * position + ">" + " " * (bar_length - position - 1)
        meter = f"[{bar}]{percent}  "
        if len(prefix + meter + stats) > width:
            stats = rate
        stats = meter + stats
        prefix = prefix[:max(0, width - len(stats))]
        available = width - len(prefix + stats) - 2
        detail = step.detail + "  " if available >= len(step.detail) else ""
        return (prefix + detail + stats)[:width]

    def _draw(self):
        try:
            columns = os.get_terminal_size(self.stream.fileno()).columns
        except (AttributeError, OSError, ValueError):
            columns = shutil.get_terminal_size().columns
        width = max(1, columns - 1)
        now = time.monotonic()
        rows = ["\r\033[2K" + self._line(n, width, now) for n in range(1, 5)]
        self.stream.write(("\033[4A" if self.drawn else "") + "\n".join(rows) + "\n")
        self.stream.flush()
        self.drawn = True

    def log(self, line):
        line = "\n".join("".join(c for c in part if c.isprintable())
                         for part in _ANSI.sub("", str(line)).expandtabs().splitlines())
        with self.lock:
            if self.tty and self.drawn and not self.stop.is_set():
                self.stream.write("\033[4A\r\033[J")
                print(line, file=self.stream)
                self.drawn = False
                self._draw()
            else:
                print(line, file=self.stream, flush=True)

    def image_line(self, line):
        """Consume a single PTY line; keep cosmetic cursor movement inside msb."""
        line = _ANSI.sub("", line).strip()
        # indicatif may rely on the PTY's auto-wrap and put an entire screen
        # (header + many padded layer rows) on a single physical line.
        parts = _LAYER.split(line)
        header = parts[0].strip().lstrip("⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏ ")
        for prefix, detail in _PHASES.items():
            if header.startswith(prefix):
                if prefix != "Resolving":
                    self.image_assembled = True
                self.update(2, detail)
                return True
        if header and not header.startswith("Pulling "):
            return False
        if len(parts) == 1:
            return True
        if self.image_assembled:
            return True
        count = int(parts[2])
        for index, _, body in zip(parts[1::3], parts[2::3], parts[3::3]):
            index = int(index)
            body = body.rstrip()
            size = _BYTES.search(body)
            if size and body.endswith(("downloading", "verifying")):
                got, total = _bytes(*size.groups()[:2]), _bytes(*size.groups()[2:])
                self.layers[index] = (got, total)
            elif body.endswith(("materializing", "writing image", "✓")):
                self.materializing.add(index)
                # Cached layers may skip downloading altogether.
                got, total = self.layers.get(index, (0, 0))
                self.layers[index] = (max(got, total) if total > 1 else got, total)
        if len(self.materializing) == count:
            self.update(2, "Preparing image")
        elif self.layers:
            known = len(self.layers) == count and all(
                size > 1 or i in self.materializing for i, (_, size) in self.layers.items())
            self.update(2, "Pulling layers", sum(got for got, _ in self.layers.values()),
                        sum(size for _, size in self.layers.values()) if known else None)
        return True


def run_image(command, timeout, progress):
    """Give msb its own stderr terminal to enable its per-layer pull telemetry."""
    if not progress.tty or os.name == "nt":
        return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                              encoding="utf-8", errors="replace", timeout=timeout)

    import fcntl
    import pty
    import select
    import struct
    import termios

    deadline = time.monotonic() + timeout
    # stdout remains separate for the caller. Retain diagnostics while discarding
    # thousands of redundant screen redraws on a slow pull.
    errors = deque(maxlen=64)
    master, slave = pty.openpty()
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 100, 180, 0, 0))
        with tempfile.TemporaryFile() as stdout, subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=stdout, stderr=slave) as proc:
            try:
                os.close(slave)
                slave = None
                pending = b""

                def consume(raw):
                    line = raw.decode("utf-8", "replace")
                    if not progress.image_line(line):
                        errors.append(_ANSI.sub("", line)[-8192:])

                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, timeout)
                    if not select.select([master], [], [], min(.25, remaining))[0]:
                        if proc.poll() is not None:
                            break
                        continue
                    try:
                        chunk = os.read(master, 16384)
                    except OSError as error:
                        if error.errno != errno.EIO:
                            raise
                        break  # Linux reports EIO when the PTY slave closes.
                    if not chunk:
                        break
                    lines = re.split(b"[\r\n]+", pending + chunk)
                    pending = lines.pop()[-32768:]
                    for line in lines:
                        if line:
                            consume(line)
                if pending:
                    consume(pending)
                proc.wait(timeout=max(0, deadline - time.monotonic()))
            except BaseException:
                proc.kill()
                raise
            stdout.seek(0)
            return subprocess.CompletedProcess(command, proc.returncode, stdout.read().decode("utf-8", "replace"),
                                               "\n".join(errors))
    finally:
        if slave is not None:
            os.close(slave)
        os.close(master)
