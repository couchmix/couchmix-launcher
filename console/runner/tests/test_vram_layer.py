"""Mount the real layer in the game jail and exercise the system Vulkan loader."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from runner import jail, manifest


class VulkanMemoryLayer(unittest.TestCase):
    @unittest.skipUnless(shutil.which("bwrap") and jail.seccomp, "needs bwrap and python3-seccomp")
    def test_loader_in_jail(self):
        if subprocess.run(["bwrap", "--unshare-user", "--ro-bind", "/", "/", "true"],
                          capture_output=True).returncode:
            self.skipTest("bwrap cannot create a user namespace")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # During the migration other game features may still use a preload.
            # Start a fresh interpreter without it to test the layer in isolation.
            script = root / "game"
            script.write_text("#!/bin/sh\nunset LD_PRELOAD\nexec /usr/bin/python3 /app/probe.py\n")
            script.chmod(0o755)
            shutil.copy(HERE / "vram_probe.py", root / "probe.py")
            man = manifest.Manifest({"exec": ["game"]})
            def run(budget, disabled=False):
                extra = {"COUCHMIX_VRAM_BUDGET": str(budget)}
                if disabled:
                    extra["COUCHMIX_DISABLE_VRAM_LAYER"] = "1"
                launch = jail.Jail(root, None, man, environ={}, extra_env=extra,
                                   network=False, allow_software_gpu=True)
                try:
                    argv, fds = launch.build()
                    proc = subprocess.run(argv, pass_fds=fds, text=True, capture_output=True, timeout=30)
                finally:
                    launch.close()
                    launch.release()
                if not budget and proc.returncode == 77:
                    self.skipTest("no usable Vulkan ICD in the jail")
                self.assertEqual(proc.returncode, 0, proc.stderr)
                return json.loads(proc.stdout)
            baseline = run(0)
            limit = 1 << 20
            self.assertGreater(max(baseline["heaps"]), limit)
            clamped = run(limit)
            self.assertEqual(clamped["heaps"], [min(v, limit) for v in baseline["heaps"]])
            self.assertEqual(len(clamped["budgets"]), len(baseline["budgets"]))
            self.assertTrue(all(v <= limit for v in clamped["budgets"]))
            self.assertEqual(run(limit, disabled=True)["heaps"], baseline["heaps"])
