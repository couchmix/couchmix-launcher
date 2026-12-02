"""Offline checks for the screenshot and game smoke-test commands."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from test_tool import cmdev


class Screenshot(unittest.TestCase):
    def test_frame_and_truncation(self):
        png = Path(__file__).resolve().parents[1] / "templates/sdl3/cover.png"
        data = png.read_bytes()
        target = mock.Mock()
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "shot.png"
            for current in (data, data[:24]):
                target.python.return_value = [
                    sys.executable, "-c",
                    "import sys; from pathlib import Path; "
                    "sys.stdout.buffer.write(Path(sys.argv[1]).read_bytes()[:int(sys.argv[2])])",
                    str(png), str(len(current))]
                reply = io.StringIO()
                with contextlib.redirect_stdout(reply):
                    rc = cmdev.cmd_screenshot(SimpleNamespace(json=True, output=output), target, None)
                message = json.loads(reply.getvalue())
                if current == data:
                    self.assertEqual(rc, 0)
                    self.assertGreater(message["width"] * message["height"], 1)
                else:
                    self.assertEqual(rc, 1)
                    self.assertFalse(message["ok"])
                self.assertEqual(output.read_bytes(), data)
                self.assertEqual(list(Path(tmp).iterdir()), [output])


class SmokeTest(unittest.TestCase):
    def run_smoke(self, termination):
        state = {"cart": "dev.cmx", "state": "running", "pid": 20,
                 "game_pid": 22, "process_start_ticks": 123}
        agent = mock.Mock()

        def supervisor(cmd):
            if cmd in ("home", "resume"):
                state["state"] = "paused" if cmd == "home" else "running"
            return {"ok": True, **state}

        def wait(predicate, mark, timeout):
            event = {"cart": "dev.cmx", "event": "terminated", "reason": termination}
            state["state"] = "idle"
            self.assertTrue(predicate(event))
            return event

        agent.sup.side_effect = supervisor
        agent.wait.side_effect = wait
        agent.op.return_value = {"memory": {"source": "scope", "peak": 2000 << 20}}
        agent.target.python.return_value = ["transport", "test-sigterm"]
        project = mock.Mock(console_cart="dev.cmx")
        project.packed.return_value = ("cart.cmx", None)
        with mock.patch.object(cmdev, "install_cart"), mock.patch.object(cmdev, "play", return_value=("launched", 1)), \
             mock.patch.object(cmdev.time, "sleep"), mock.patch.object(cmdev.subprocess, "run") as remote:
            remote.return_value = SimpleNamespace(returncode=0, stdout=b".101\n")
            report = {}
            cmdev.check_runtime(agent, project, report)
        script, pid, ticks = agent.target.python.call_args.args
        self.assertIn("pidfd_send_signal", script)
        self.assertEqual((pid, ticks), ("22", "123"))
        return report

    def test_memory_and_sigterm(self):
        result = self.run_smoke("exited")
        self.assertEqual(result["signal"], "SIGTERM")
        self.assertEqual(result["exit_reason"], "exited")
        self.assertEqual(result["fits_memory_budget"], {"2GB": False, "4GB": True, "8GB": True})

    def test_signal_death_is_not_a_clean_exit(self):
        with self.assertRaisesRegex(cmdev.Fail, "did not exit cleanly"):
            self.run_smoke("crashed")
