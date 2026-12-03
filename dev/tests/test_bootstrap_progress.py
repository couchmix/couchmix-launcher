"""The bootstrap dashboard consumes real msb telemetry without losing failures."""
import io
import os
import ctypes
from pathlib import Path
import subprocess
import tempfile
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kit.progress import BootstrapProgress, plain_text, run_image


class BootstrapDisplay(unittest.TestCase):
    def test_redirected_output_reports_transitions_only(self):
        stream = io.StringIO()
        with BootstrapProgress("demo", stream) as progress:
            progress.start(1, "Checking runtime")
            for received in (0, 5, 10):
                progress.update(1, "Downloading microsandbox", received, 10)
            progress.update(1, "Extracting microsandbox")
            progress.done(1)
            progress.close()
            progress.close()
        output = stream.getvalue()
        self.assertEqual(output.count("Downloading microsandbox"), 1)
        self.assertIn("[1/3] Simulator runtime", output)
        self.assertIn("Extracting microsandbox", output)
        self.assertIn("Ready", output)
        self.assertNotIn("\x1b", output)

    def test_layers_aggregate_once_and_yield_to_boot(self):
        progress = BootstrapProgress("demo", io.StringIO())
        progress.tty = True
        half = "\x1b[2K    layer 1/2  ━━━╌   1.00 MiB/2.00 MiB  downloading"
        # A real msb PTY frame can use auto-wrap for every row, with no newline.
        frame = "  ⠋ Pulling   console    " + half + "    layer 2/2  ━━━╌   1.00 MiB/2.00 MiB  downloading"
        for line in (half, frame, frame):
            self.assertTrue(progress.image_line(line))
        progress.steps[1].phase_started = 5
        line = progress._line(2, 79, now=6)
        self.assertIn("50%", line)
        self.assertIn("2.1 MB/s", line)
        self.assertTrue(progress.image_line("  ⠋ Activating sandbox"))
        self.assertTrue(progress.image_line("    layer 2/2  ✓"))
        self.assertIn("Starting simulator", progress._line(2, 79, now=6))

    def test_headers_with_diagnostics_and_malformed_layers_are_retained(self):
        progress = BootstrapProgress("demo", io.StringIO())
        for line in ("Pulling ghcr.io/couchmix failed: 401 Unauthorized",
                     "Preparing sandbox: permission denied", "⠋ Merging image: missing blob",
                     "layer 1/1  1.2.3 MiB/2 MiB downloading",
                     "layer 1/1  . B/2 B downloading", "layer 0/1  ✓",
                     "layer 1/1  1 MiB/2 MiB downloading: broken connection"):
            self.assertFalse(progress.image_line(line), line)
        self.assertTrue(progress.image_line("✔ Pulling console   layer 1/1   ━╌   1 MiB/2 MiB   downloading"))
        self.assertEqual(progress.steps[1].received, 1 << 20)

    def test_80_column_meter_uses_space_from_long_detail(self):
        progress = BootstrapProgress("demo", io.StringIO())
        progress.update(1, "Downloading microsandbox", 12_000_000, 24_000_000)
        step = progress.steps[0]
        line = progress._line(1, 79, step.started + 1)
        self.assertRegex(line, r"\[#{8}-{8}\] 50%")
        self.assertIn("12.0 MB/s", line)
        self.assertLessEqual(len(line), 79)

    def test_interactive_glyphs_color_and_elapsed_time(self):
        for encoding, no_color in (("utf-8", ""), ("utf-8", "1"), ("ascii", "")):
            stream = io.TextIOWrapper(io.BytesIO(), encoding=encoding)
            with self.subTest(encoding=encoding, no_color=no_color), \
                    patch.object(stream, "isatty", return_value=True), \
                    patch.dict(os.environ, TERM="xterm-256color", NO_COLOR=no_color), \
                    patch("kit.progress.time.monotonic", side_effect=[10, 12, 15]):
                progress = BootstrapProgress("demo", stream)
                progress.start(1, "Checking runtime")
                progress.update(1, "Download", 5_500_000, 10_000_000)
                meter = progress._line(1, 79, now=13)
                self.assertIn("5.5 MB/s", meter)
                self.assertIn("━" if encoding == "utf-8" else "#", meter)
                self.assertLessEqual(len(plain_text(meter)), 79)
                progress.done(1)
                done = progress._line(1, 79, now=99)
                self.assertIn("Ready  5.0s", plain_text(done))
                self.assertEqual(plain_text(done)[0], "✓" if encoding == "utf-8" else "+")
                self.assertEqual("\033[32m" in done, not no_color)
                self.assertEqual("\033[2m" in done, not no_color)
                done.encode(encoding)

    def test_two_step_up_and_console_mode_restoration(self):
        with patch.object(ctypes, "windll", create=True) as win32:
            with BootstrapProgress(None, io.StringIO()) as progress:
                progress.console_mode = (12, 3)
                progress.start(2, "Pulling")
                progress.abort("Interrupted")
                progress.close()
                self.assertIn("[2/2] Console image  Interrupted", progress.stream.getvalue())
                win32.kernel32.SetConsoleMode.assert_not_called()
            win32.kernel32.SetConsoleMode.assert_called_once_with(12, 3)

    @unittest.skipIf(os.name == "nt", "replay captured VT bytes verbatim")
    def test_wrapped_console_redraws_without_newlines(self):
        progress = BootstrapProgress("demo", io.StringIO())
        progress.tty = True
        # A real ConPTY transcript uses absolute cursor movement between frames,
        # OSC for the window title, and adjacent layer rows inside each frame.
        frames = (
            "\x1b[H  ⠋ Pulling console   \x1b]0;msb.exe\x07",
            "\x1b[1;180H\x1b[H  ⠙ Pulling console (2 layers)  "
            "layer 1/2  ━╌ 1 MiB/2 MiB downloading    layer 2/2  ━╌ 2 MiB/2 MiB verifying",
            "\x1b[25;180H\x1b[H Preparing sandbox failed",
        )
        script = "import os; os.write(2," + repr("".join(frames).encode()) + "); raise SystemExit(3)"
        result = run_image([sys.executable, "-c", script], 5, progress)
        self.assertEqual(result.returncode, 3)
        self.assertIn("Preparing sandbox failed", result.stderr)
        self.assertNotIn("msb.exe", result.stderr)
        self.assertEqual(progress.steps[1].received, 3 << 20)

    @unittest.skipIf(os.name == "nt", "POSIX child terminal")
    def test_terminal_transport_preserves_stdout_errors_and_timeout(self):
        stream = io.StringIO()
        progress = BootstrapProgress("demo", stream)
        progress.tty = True
        script = ("import sys; assert sys.stderr.isatty(); print('output'); "
                  "print('    layer 1/1  ━╌  1 MiB/2 MiB  downloading', file=sys.stderr); "
                  "print('VmSetup(VmCreate)', file=sys.stderr); sys.exit(3)")
        result = run_image([sys.executable, "-c", script], 5, progress)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (3, "output\n", "VmSetup(VmCreate)"))
        self.assertEqual(progress.steps[1].received, 1 << 20)
        with self.assertRaises(subprocess.TimeoutExpired):
            run_image([sys.executable, "-c", "import time; time.sleep(10)"], .1, progress)

    def test_interrupt_allows_image_process_to_clean_up(self):
        progress = BootstrapProgress("demo", io.StringIO())
        progress.tty = True
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "cleaned"
            script = (
                "import signal, sys, time\nfrom pathlib import Path\n"
                "def clean(*_):\n    time.sleep(.3)\n    Path(sys.argv[1]).touch()\n    sys.exit(130)\n"
                "signal.signal(signal.SIGINT, clean)\n"
                "if hasattr(signal, 'SIGBREAK'): signal.signal(signal.SIGBREAK, clean)\n"
                "print('image started', file=sys.stderr, flush=True)\n"
                "time.sleep(30)"
            )
            # A deadline goes through the same interrupt-and-reap path as Ctrl-C.
            with self.assertRaises(subprocess.TimeoutExpired):
                run_image([sys.executable, "-c", script, str(marker)], 1, progress)
            self.assertTrue(marker.exists())

    @unittest.skipUnless(os.name == "nt", "Win32 ConPTY")
    def test_conpty_produces_telemetry_and_failure_diagnostic(self):
        progress = BootstrapProgress("demo", io.StringIO())
        progress.tty = True
        script = ("import sys; assert sys.stderr.isatty(); "
                  "print('  layer 1/1   ━╌   1 MiB/2 MiB   downloading', file=sys.stderr, flush=True); "
                  "print('Pulling image failed: 401 Unauthorized', file=sys.stderr); sys.exit(7)")
        result = run_image([sys.executable, "-c", script], 5, progress)
        self.assertEqual(result.returncode, 7)
        self.assertIn("401 Unauthorized", result.stderr)
        self.assertEqual(progress.steps[1].received, 1 << 20)
        with self.assertRaises(subprocess.TimeoutExpired):
            run_image([sys.executable, "-c", "import time; time.sleep(10)"], .25, progress)

    @unittest.skipUnless(os.name == "nt", "Win32 console mode")
    def test_live_terminal_keeps_vt_until_session_exit(self):
        progress = BootstrapProgress("demo", io.StringIO())
        progress.tty = True
        dev_path = str(Path(sys.modules["kit.progress"].__file__).parents[1])
        script = """import ctypes, msvcrt, sys
from ctypes import wintypes
sys.path.insert(0, sys.argv[1])
from kit.progress import BootstrapProgress
from terminal_ui import Terminal
kernel = ctypes.windll.kernel32
handle = wintypes.HANDLE(msvcrt.get_osfhandle(sys.stderr.fileno()))
def mode():
    result = wintypes.DWORD()
    assert kernel.GetConsoleMode(handle, ctypes.byref(result))
    return result.value
initial = mode() & ~4
assert kernel.SetConsoleMode(handle, initial)
with BootstrapProgress("demo") as display:
    with Terminal() as terminal:
        assert terminal.tty
        display.close()
        assert mode() & 4
assert mode() == initial
"""
        result = run_image([sys.executable, "-c", script, dev_path], 5, progress)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipIf(os.name == "nt", "Windows terminal requires a console handle")
    def test_terminal_cleanup_and_safe_log_lines(self):
        stream = io.StringIO()
        with patch.object(stream, "isatty", return_value=True), patch.dict(os.environ, TERM="xterm"):
            with self.assertRaises(KeyboardInterrupt), BootstrapProgress("demo", stream) as progress:
                progress.start(3, "Building")
                progress.log("message\x1b[31m\nnext line\x1b[0m\x07")
                raise KeyboardInterrupt()
        self.assertIn("message\nnext line", stream.getvalue())
        self.assertNotIn("\x1b[31m", stream.getvalue())
        self.assertIn("[3/3] Building & launching demo  Interrupted", stream.getvalue())
        self.assertTrue(progress.closed)
