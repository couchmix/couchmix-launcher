"""Offline checks for the screenshot and game smoke-test commands."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from test_tool import agent_namespace, cmdev


class Screenshot(unittest.TestCase):
    def capture_client(self, power, fail=False, outputs=""):
        calls = []
        def run(argv, **kwargs):
            calls.append(list(argv))
            if argv[0] == "wlopm":
                return subprocess.CompletedProcess(argv, 0, power.encode())
            if argv[0] == "wlr-randr":
                return subprocess.CompletedProcess(argv, 0, outputs.encode())
            return subprocess.CompletedProcess(argv, int(fail), stderr=b"failed to copy output HDMI-A-1")
        with mock.patch.object(subprocess, "run", side_effect=run):
            try:
                exec(cmdev.CAPTURE, {})
            except SystemExit as e:
                return calls, str(e)
        return calls, None

    def test_sleeping_display_is_reported_without_waking_it(self):
        calls, err = self.capture_client("HDMI-A-1 off\n")
        self.assertIn("powered off HDMI-A-1", err)
        self.assertEqual(calls, [["wlopm"]])
        calls, err = self.capture_client("HDMI-A-1 off\nHDMI-A-2 on\n")
        self.assertIsNone(err)
        self.assertEqual(calls, [["wlopm"], ["grim", "-t", "png", "-o", "HDMI-A-2", "-"]])

    def test_disconnected_and_unknown_outputs_keep_distinct_diagnostics(self):
        _, err = self.capture_client("", fail=True, outputs="[]")
        self.assertIn("no enabled output", err)
        _, err = self.capture_client("", fail=True)
        self.assertEqual(err, "failed to copy output HDMI-A-1")
        calls, err = self.capture_client("")
        self.assertIsNone(err)
        self.assertEqual(calls, [["wlopm"], ["grim", "-t", "png", "-"]])

    def test_frame_and_truncation(self):
        from test_tool import png_bytes
        data = png_bytes()
        target = mock.Mock()
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "shot.png"
            idat = data.index(b"IDAT")
            damaged = bytearray(data)
            damaged[idat + 4] ^= 0xff
            for current in (data, data[:24], bytes(damaged), data[:33] + data[-12:]):
                source = Path(tmp) / "from-compositor"
                source.write_bytes(current)
                target.python.return_value = [
                    sys.executable, "-c", "import sys; from pathlib import Path; "
                    "sys.stdout.buffer.write(Path(sys.argv[1]).read_bytes())", str(source)]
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
                self.assertEqual(set(Path(tmp).iterdir()), {output, source})


class SmokeTest(unittest.TestCase):
    def run_smoke(self, termination, memory=None, final=None, board=None, minimum=None):
        state = {"cart": "dev.cmx", "state": "running", "pid": 20, "hardware": {"memory_max_mb": 3900},
                 "game_pid": 22, "process_start_ticks": 123, "launch_id": "tested-launch"}
        agent = mock.Mock()

        def supervisor(cmd):
            if cmd in ("home", "resume"):
                state["state"] = "paused" if cmd == "home" else "running"
            return {"ok": True, **state}

        def wait(predicate, mark, timeout):
            event = {"cart": "dev.cmx", "event": "terminated", "reason": termination}
            if final is not None:
                event.update(launch_id="tested-launch", memory_peak=final)
                self.assertFalse(predicate({**event, "launch_id": "a-different-launch"}))
            state["state"] = "idle"
            self.assertTrue(predicate(event))
            return event

        agent.sup.side_effect = supervisor
        agent.wait.side_effect = wait
        samples = memory if memory is not None else [{"source": "scope", "peak": 2000 << 20}] * 2
        samples = iter(samples)
        def operation(cmd, **fields):
            if cmd == "memory":
                return {"ok": True, "memory": next(samples)}
            if cmd == "qa_mark":
                return {"ok": True}
            if cmd == "qa_transition":
                self.assertIn(fields["phase"], ("pause", "resume"))
                return {"ok": True, "mode": "cooperative"}
            self.fail(cmd)
        agent.op.side_effect = operation
        agent.target.python.return_value = ["transport", "test-sigterm"]
        project = mock.Mock(console_cart="dev.cmx", tree=False)
        project.packed.return_value = ("cart.cmx", None)
        with mock.patch.object(cmdev, "install_cart"), mock.patch.object(cmdev, "play", return_value=("launched", 1)), \
             mock.patch.object(cmdev.time, "sleep"), mock.patch.object(cmdev.subprocess, "run") as remote:
            remote.return_value = SimpleNamespace(returncode=0, stdout=b".101\n")
            report = {}
            cmdev.check_runtime(agent, project, report, board, hardware={"memory_mb": minimum})
        script, pid, ticks = agent.target.python.call_args.args
        self.assertIn("pidfd_send_signal", script)
        self.assertEqual((pid, ticks), ("22", "123"))
        return report

    def test_memory_and_sigterm(self):
        result = self.run_smoke("exited")
        self.assertEqual(result["signal"], "SIGTERM")
        self.assertEqual(result["pause_mode"], "cooperative")
        self.assertEqual(result["exit_reason"], "exited")
        self.assertEqual(result["fits_memory_budget"], {"2GB": False, "4GB": True, "8GB": True})

    def test_check_reports_hardware_and_warns_about_declared_memory(self):
        report = self.run_smoke("exited", minimum=1024)
        self.assertEqual(report["hardware"]["memory_max_mb"], 3900)
        self.assertIn("2000 MiB", report["warnings"][0])
        self.assertNotIn("warnings", self.run_smoke("exited", minimum=2000))

    def test_selected_board_memory_budget(self):
        with self.assertRaisesRegex(cmdev.Fail, "2GB board memory budget"):
            self.run_smoke("exited", board="2GB")
        self.assertTrue(self.run_smoke("exited", board="4GB")["fits_memory_budget"]["4GB"])

    def test_quit_peak_against_real_scope_and_representative_budgets(self):
        samples = [{"source": "scope", "peak": 1000 << 20, "max": 1240 << 20},
                   {"source": "scope", "peak": 1100 << 20, "max": 1240 << 20}]
        report = self.run_smoke("exited", samples, final=1220 << 20)
        self.assertEqual(report["peak_bytes"], 1220 << 20)
        self.assertEqual(report["scope_budget_bytes"], 1240 << 20)
        self.assertTrue(report["fits_scope_budget"])
        self.assertTrue(report["fits_memory_budget"]["2GB"])
        self.assertEqual(report["board_budget_bytes"], {k: v << 20 for k, v in
                         [("2GB", 1433), ("4GB", 3276), ("8GB", 7680)]})

    def test_unscoped_game_uses_maximum_local_rss_sample(self):
        report = self.run_smoke("exited", [{"source": "rss", "peak": 99 << 20},
                                           {"source": "rss", "peak": 150 << 20}])
        self.assertEqual(report["peak_bytes"], 150 << 20)
        self.assertEqual(report["memory_source"], "rss")
        self.assertNotIn("scope_budget_bytes", report)
        self.assertNotIn("fits_scope_budget", report)

    def test_scope_accounting_takes_priority_over_rss_estimate(self):
        report = self.run_smoke("exited", [{"source": "rss", "peak": 2048 << 20},
                                           {"source": "scope", "peak": 1024 << 20, "max": 1536 << 20}])
        self.assertEqual(report["memory_source"], "scope")
        self.assertEqual(report["peak_bytes"], 1024 << 20)

    def test_over_budget_is_a_failed_check(self):
        for sample in ({"source": "rss", "peak": 4096 << 20},
                       {"source": "scope", "peak": 1200 << 20, "max": 1100 << 20}):
            with self.subTest(sample=sample), self.assertRaisesRegex(cmdev.Fail, "memory budget"):
                self.run_smoke("exited", [sample, sample])

    def test_signal_death_is_not_a_clean_exit(self):
        with self.assertRaisesRegex(cmdev.Fail, "did not exit cleanly"):
            self.run_smoke("crashed")


class TransitionEvidence(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "22").mkdir()
        self.process("S")
        self.log = self.root / "events.jsonl"
        self.log.touch()
        self.stream = self.log.open("rb")
        self.addCleanup(self.stream.close)
        self.observe = agent_namespace()["qa_transition"]

    def process(self, state):
        (self.root / "22/stat").write_text("22 (hello) " + state + " 0" * 18 + " 123\n")

    def event(self, kind, stamp=10, **fields):
        with self.log.open("a") as log:
            print(json.dumps(dict(fields, kind=kind, t=stamp)), file=log)

    def phase(self, requested, timeout=0):
        return self.observe({"phase": requested, "pid": 22, "ticks": 123, "cart": "dev.cmx"},
                            self.stream, 10, self.root, timeout)

    def test_public_state_and_stale_acknowledgements_do_not_pass(self):
        self.event("runner_suspended", 9)
        self.event("state", state="paused")
        with self.assertRaisesRegex(ValueError, "no game acknowledgement"):
            self.phase("pause")
        self.event("runner_suspended")
        self.assertEqual(self.phase("pause"), "cooperative")
        self.event("state", state="running")
        with self.assertRaisesRegex(ValueError, "no game acknowledgement"):
            self.phase("resume")
        self.log.rename(self.log.with_suffix(".old"))
        self.event("runner_resumed")
        self.assertEqual(self.phase("resume", timeout=1), "cooperative")

    def test_fallback_verifies_a_kernel_stop_and_continue(self):
        self.event("pause_fallback", cart="dev.cmx")
        with self.assertRaisesRegex(ValueError, "no game acknowledgement"):
            self.phase("pause")
        self.process("T")
        self.event("pause_fallback", cart="other.cmx")
        with self.assertRaisesRegex(ValueError, "no game acknowledgement"):
            self.phase("pause")
        self.event("pause_fallback", cart="dev.cmx")
        self.assertEqual(self.phase("pause"), "sigstop")
        with self.assertRaisesRegex(ValueError, "no game acknowledgement"):
            self.phase("continue")
        self.process("S")
        self.assertEqual(self.phase("continue"), "sigstop")
