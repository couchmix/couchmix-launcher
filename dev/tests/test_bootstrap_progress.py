"""The bootstrap dashboard consumes real msb telemetry without losing failures."""
import io
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sdk.progress import BootstrapProgress, run_image


class BootstrapDisplay(unittest.TestCase):
    def test_redirected_output_reports_transitions_only(self):
        stream = io.StringIO()
        with BootstrapProgress("demo", stream) as progress:
            progress.start(3, "Preparing SDK")
            for received in (0, 5, 10):
                progress.update(3, "Downloading Zig", received, 10)
            progress.update(3, "Extracting Zig")
            progress.done(3)
            progress.close()
            progress.close()
        output = stream.getvalue()
        self.assertEqual(output.count("Downloading Zig"), 1)
        self.assertIn("[3/4] Arm64 toolchain & sysroot", output)
        self.assertIn("Extracting Zig", output)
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
        progress.steps[1].started = 5
        line = progress._line(2, 79, now=6)
        self.assertIn("50%", line)
        self.assertIn("2.1 MB/s", line)
        self.assertTrue(progress.image_line("  ⠋ Activating sandbox"))
        self.assertTrue(progress.image_line("    layer 2/2  ✓"))
        self.assertIn("Starting simulator", progress._line(2, 79, now=6))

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

    @unittest.skipIf(os.name == "nt", "Windows terminal requires a console handle")
    def test_terminal_cleanup_and_safe_log_lines(self):
        stream = io.StringIO()
        with patch.object(stream, "isatty", return_value=True), patch.dict(os.environ, TERM="xterm"):
            with self.assertRaises(KeyboardInterrupt), BootstrapProgress("demo", stream) as progress:
                progress.start(4, "Building")
                progress.log("message\x1b[31m\nnext line\x1b[0m\x07")
                raise KeyboardInterrupt()
        self.assertIn("message\nnext line", stream.getvalue())
        self.assertNotIn("\x1b[31m", stream.getvalue())
        self.assertIn("[4/4] Building & launching demo  Interrupted", stream.getvalue())
        self.assertTrue(progress.closed)
