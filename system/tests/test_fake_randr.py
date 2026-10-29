"""The simulated compositor accepts the output recovery commands."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class OutputRecovery(unittest.TestCase):
    def test_recreate_preserves_the_requested_mode_and_scale(self):
        command = Path(__file__).resolve().parents[1] / "sim/bin/wlr-randr"
        with tempfile.TemporaryDirectory() as directory:
            env = dict(os.environ, COUCHMIX_FAKE_DIR=directory)

            def run(*args):
                result = subprocess.run([sys.executable, str(command), *args], env=env,
                                        text=True, capture_output=True, check=True)
                return result.stdout

            run("--output", "HDMI-A-1", "--off")
            self.assertFalse(json.loads(run("--json"))[0]["enabled"])
            run("--output", "HDMI-A-1", "--on", "--mode", "1920x1080@60.000Hz", "--scale", "1")
            output = json.loads(run("--json"))[0]
            self.assertTrue(output["enabled"])
            self.assertEqual(output["scale"], 1)
            current = next(m for m in output["modes"] if m["current"])
            self.assertEqual((current["width"], current["height"], current["refresh"]), (1920, 1080, 60))
