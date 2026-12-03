"""Terminal progress for the local simulator bootstrap."""
from collections import deque
from dataclasses import dataclass
import errno
import os
import re
import shutil
import signal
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
    started: float = None
    phase_started: float = 0.0
    finished: float = None


# msb 0.8.4's indicatif display prints one line per layer. Layer sizes are
# human-readable (rounded), and unknown sizes initially show as "1 B".
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_LAYER = re.compile(r"\blayer\s+(\d{1,6})/(\d{1,6})\s+")
_SIZE = r"(\d{1,16}(?:\.\d{1,6})?)\s*([KMGT]?i?B)"
_LAYER_BODY = re.compile(r"(?:[━╌]+\s+)?" + _SIZE + r"\s*/\s*" + _SIZE
                         + r"\s+(downloading|verifying|materializing|writing image)")
# ConPTY positions the cursor instead of separating screen redraws with
# newlines. Consume the previous row/frame as soon as the cursor moves.
_FRAME_BREAK = re.compile(rb"[\r\n]+|\x1b\[[0-9;]*[Hf]")
_SPINNER = re.compile(r"^[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏✓✔]\s+")
_IMAGE_PHASE = re.compile(r"(Pulling|Resolving|Merging|Writing fsmeta|Writing vmdk|Stitched)"
                          r"\s+\S+(?:\s+\(\d{1,6} layers?\))?")
_BOOT_PHASE = re.compile(r"(Preparing sandbox|Waiting for RAM backing|Preparing RAM backing|"
                         r"Reusing RAM backing|Syncing RAM backing|Activating sandbox)"
                         r"(?:\s+[—-]\s+\d+ / \d+ MiB)?")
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


def plain_text(line):
    """Remove terminal controls while preserving printable lines and indentation."""
    return "\n".join("".join(char for char in part if char.isprintable())
                     for part in _ANSI.sub("", str(line)).expandtabs().splitlines())


class BootstrapProgress:
    """A fixed-row checklist. Workers update state, one timer paints the TTY."""

    def __init__(self, game=None, stream=None, *, sdk=False):
        self.stream = stream if stream is not None else sys.stderr
        self.tty = self.stream.isatty() and os.environ.get("TERM") != "dumb"
        self.color = self.tty and not os.environ.get("NO_COLOR")
        self.unicode = self.tty
        if self.unicode:
            try:
                "⠋✓━╸─".encode(getattr(self.stream, "encoding", None) or "ascii")
            except UnicodeEncodeError:
                self.unicode = False
        self.steps = [_Step("Simulator runtime"), _Step("Console image")]
        if sdk or game is not None:
            self.steps.append(_Step("Arm64 toolchain & sysroot"))
        if game is not None:
            self.steps.append(_Step(f"Building & launching {game}"))
        self.lock = threading.RLock()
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
        try:
            if exc[0] is not None:
                self.abort("Interrupted" if exc[0] is KeyboardInterrupt else "Stopped")
            else:
                self.close()
        finally:
            # dev_session's Terminal can share this console buffer. Its scope
            # ends before ours, even when the checklist itself closed earlier.
            if self.console_mode:
                import ctypes
                ctypes.windll.kernel32.SetConsoleMode(*self.console_mode)
                self.console_mode = None

    def abort(self, detail):
        self.close(interrupted=detail)

    @property
    def closed(self):
        return self.stop.is_set()

    def close(self, *, interrupted=None):
        with self.lock:
            if self.stop.is_set():
                return
            if interrupted:
                for number, step in enumerate(self.steps, 1):
                    if step.status == "active":
                        self.fail(number, interrupted)
            self.stop.set()
            if self.drawn:
                self._draw()
        if self.thread:
            self.thread.join()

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
            now = time.monotonic()
            changed = (status, detail) != (step.status, step.detail)
            if status == "active" and step.status != "active":
                step.started, step.finished = now, None
            elif step.status == "active" and status != "active":
                step.finished = now
            if changed or (received is not None and step.received is None):
                step.phase_started = now
            step.status, step.detail = status, detail
            step.received, step.total = received, total
            if changed and not self.tty:
                print(f"[{number}/{len(self.steps)}] {step.label}  {detail}", file=self.stream, flush=True)

    def _line(self, number, width, now):
        step = self.steps[number - 1]
        frames = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏" if self.unicode else "|/-\\"
        icon = {"active": frames[int(now / .12) % len(frames)], "done": "✓" if self.unicode else "+",
                "failed": "!", "pending": " "}[step.status]
        prefix = f"{icon} [{number}/{len(self.steps)}] {step.label}  "
        if step.received is None:
            timing = ""
            if step.started is not None:
                end = step.finished if step.finished is not None else now
                timing = f"  {end - step.started:.1f}s"
            detail = step.detail + timing
        else:
            detail = self._meter(step, width - len(prefix), now)
            prefix = prefix[:max(0, width - len(detail))]
        prefix = prefix[:width]
        detail = detail[:width - len(prefix)]
        if self.color:
            if step.status == "done" and prefix:
                prefix = "\033[32m" + prefix[0] + "\033[0m" + prefix[1:]
            if detail and step.status != "failed":
                detail = "\033[2m" + detail + "\033[0m"
        return prefix + detail

    def _meter(self, step, width, now):
        speed = step.received / max(now - step.phase_started, .001) / 1_000_000
        rate = f"{speed:.1f} MB/s"
        stats = f"{step.received / 1_000_000:.1f} MB  {rate}"
        percent = f" {min(step.received / step.total, 1):.0%}" if step.total else ""
        # Fit the complete label and transfer figures first, then use the
        # remaining columns for detail and the bar. Dropping a long phase
        # label gives its columns back to the meter.
        detail = step.detail + "  "
        budget = width - len(percent + stats) - 4  # brackets + spacing
        if budget < 4:
            stats = rate
            budget = width - len(percent + stats) - 4
        if budget < len(detail) + 4:
            detail = ""
        bar_length = min(16, max(4, budget - len(detail)))
        if step.total:
            ratio = min(step.received / step.total, 1)
            filled = int(ratio * bar_length)
            if self.unicode:
                tip = "╸" if ratio * bar_length - filled >= .5 else ""
                bar = "━" * filled + tip + "─" * (bar_length - filled - len(tip))
            else:
                bar = "#" * filled + "-" * (bar_length - filled)
        else:
            position = int(now / .12) % bar_length
            track, head = ("─", "╸") if self.unicode else (" ", ">")
            bar = track * position + head + track * (bar_length - position - 1)
        meter = bar if self.unicode else f"[{bar}]"
        return f"{detail}{meter}{percent}  {stats}"

    def _draw(self):
        try:
            columns = os.get_terminal_size(self.stream.fileno()).columns
        except (AttributeError, OSError, ValueError):
            columns = shutil.get_terminal_size().columns
        width = max(1, columns - 1)
        now = time.monotonic()
        rows = ["\r\033[2K" + self._line(n, width, now) for n in range(1, len(self.steps) + 1)]
        self.stream.write((f"\033[{len(self.steps)}A" if self.drawn else "") + "\n".join(rows) + "\n")
        self.stream.flush()
        self.drawn = True

    def log(self, line):
        line = plain_text(line)
        with self.lock:
            if self.tty and self.drawn and not self.stop.is_set():
                self.stream.write(f"\033[{len(self.steps)}A\r\033[J")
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
        header = parts[0].strip()
        if header:
            marker = _SPINNER.match(header)
            if not marker:
                return False
            words = header[marker.end():]
            phase = _IMAGE_PHASE.fullmatch(words) or _BOOT_PHASE.fullmatch(words)
            if not phase:
                return False
            verb = phase[1]
            if verb != "Pulling":
                if verb != "Resolving":
                    self.image_assembled = True
                self.update(2, _PHASES[verb])
        if len(parts) == 1:
            return True
        count = int(parts[2])
        for index, reported_count, body in zip(parts[1::3], parts[2::3], parts[3::3]):
            index = int(index)
            body = body.strip()
            if not (1 <= index <= count == int(reported_count)):
                return False
            size = _LAYER_BODY.fullmatch(body)
            if not size and body not in ("✓", "✔"):
                return False  # Keep unrecognized output, including msb errors.
            if self.image_assembled:
                continue
            if size and size[5] in ("downloading", "verifying"):
                self.layers[index] = (_bytes(size[1], size[2]), _bytes(size[3], size[4]))
            else:
                self.materializing.add(index)
                # Cached layers may skip downloading altogether.
                got, total = self.layers.get(index, (0, 0))
                self.layers[index] = (max(got, total) if total > 1 else got, total)
        if self.image_assembled:
            return True
        if len(self.materializing) == count:
            self.update(2, "Preparing image")
        elif self.layers:
            known = len(self.layers) == count and all(
                size > 1 or i in self.materializing for i, (_, size) in self.layers.items())
            self.update(2, "Pulling layers", sum(got for got, _ in self.layers.values()),
                        sum(size for _, size in self.layers.values()) if known else None)
        return True


def run_image(command, timeout, progress, *, env=None):
    """Give msb its own stderr terminal to enable its per-layer pull telemetry."""
    def captured():
        from terminal_ui import run_build
        return run_build(command, lambda: None, timeout=timeout, interrupt_grace=5, env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         encoding="utf-8", errors="replace")

    if progress is None or not progress.tty:
        return captured()

    errors = deque(maxlen=64)
    pending = b""

    def consume(raw):
        line = raw.decode("utf-8", "replace")
        if not progress.image_line(line):
            errors.append(_ANSI.sub("", line)[-8192:])

    def write(chunk):
        nonlocal pending
        lines = _FRAME_BREAK.split(pending + chunk)
        pending = lines.pop()[-32768:]
        for line in lines:
            if line:
                consume(line)

    if os.name == "nt":
        from . import windows_pty
        # ConPTY supplies UTF-8 VT output for both of the child's streams.
        # Only interactive image operations take this path (all JSON queries
        # retain their separate ordinary pipes).
        try:
            code = windows_pty.run(command, timeout, write, env=env)
        except windows_pty.Unavailable:
            # Older WHP hosts can run the simulator without ConPTY. The
            # checklist animates while msb runs with ordinary captured pipes.
            return captured()
        if pending:
            consume(pending)
        return subprocess.CompletedProcess(command, code, "", "\n".join(errors))

    import fcntl
    import pty
    import select
    import struct
    import termios

    deadline = time.monotonic() + timeout
    # stdout remains separate for the caller. Retain diagnostics while discarding
    # thousands of redundant screen redraws on a slow pull.
    master, slave = pty.openpty()
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 100, 180, 0, 0))
        with tempfile.TemporaryFile() as stdout, subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=stdout, stderr=slave, env=env, start_new_session=True) as proc:
            try:
                os.close(slave)
                slave = None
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
                    write(chunk)
                if pending:
                    consume(pending)
                proc.wait(timeout=max(0, deadline - time.monotonic()))
            except BaseException:
                proc.send_signal(signal.SIGINT)
                # Drain redraws while msb rolls back its interrupted start.
                grace = time.monotonic() + 5
                while proc.poll() is None and time.monotonic() < grace:
                    if select.select([master], [], [], .1)[0]:
                        try:
                            os.read(master, 16384)
                        except OSError:
                            break
                if proc.poll() is None:
                    try:
                        proc.wait(timeout=max(0, grace - time.monotonic()))
                    except subprocess.TimeoutExpired:
                        proc.kill()
                raise
            stdout.seek(0)
            return subprocess.CompletedProcess(command, proc.returncode, stdout.read().decode("utf-8", "replace"),
                                               "\n".join(errors))
    finally:
        if slave is not None:
            os.close(slave)
        os.close(master)
