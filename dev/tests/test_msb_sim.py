"""The installed CLI owns its sandbox, persistent state and loopback viewer."""
import argparse
from contextlib import redirect_stderr
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import ANY, Mock, patch

from test_tool import load_tool, TOOL

cli = load_tool()
REFERENCE = "ghcr.io/couchmix/dev-console@sha256:" + "1" * 64


class Simulator(unittest.TestCase):
    def setUp(self):
        cli.dev_modules()
        import msb_host
        self.host_issue = self.enter(patch.object(msb_host, "sim_host_issue", return_value=None))
        self.sim = cli.Sim(port=6190)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.enter(patch.dict(os.environ, COUCHMIX_DEV_IMAGE=REFERENCE, XDG_CONFIG_HOME=self.tmp.name))
        self.sim.binary = "msb"
        self.calls = self.enter(patch.object(self.sim, "run"))
        self.record = self.enter(patch.object(self.sim, "record", return_value=None))
        self.enter(patch.object(self.sim, "viewer_ready", return_value=True))

    def enter(self, manager):
        value = manager.__enter__()
        self.addCleanup(manager.__exit__, None, None, None)
        return value

    def labels(self, ref=REFERENCE, mode="1920x1080"):
        key = self.sim.owner
        return {key: "1", key + ".image": ref, key + ".volume": self.sim.volume,
                key + ".port": str(self.sim.port), key + ".mode": mode, key + ".storage": "ext4"}

    def test_ready_after_first_launcher_frame(self):
        with patch("http.client.HTTPConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 503
            self.assertFalse(cli.Sim.viewer_ready(self.sim))
            connection.return_value.request.assert_called_once_with(
                "GET", "/api/stats?ready=1", headers={"X-Couchmix-Dev": "1"})
            response.status = 200
            response.read.return_value = b'{"state":"idle"}'
            self.assertTrue(cli.Sim.viewer_ready(self.sim))

    def test_new_guest_and_binary_safe_transport(self):
        self.sim.up("1280x720")
        args = self.calls.call_args.args
        self.assertEqual(args[:2], ("create", REFERENCE))
        self.assertIn("127.0.0.1:6190:5901", args)
        mount = self.sim.volume + ":/home/couch/couchmix"
        self.assertIn(mount + (":kind=disk,size=8G" if self.sim.disk_state else ""), args)
        self.assertIn("/usr/local/bin/couchmix-init", args)
        self.assertIn("COUCHMIX_DEV_MODE=1280x720", args)
        self.assertEqual(self.sim.python("script", "arg"), [
            "msb", "--local", "exec", "--stream", "-q", "--user", "couch", "-e", "HOME=/home/couch",
            "-e", "XDG_RUNTIME_DIR=/tmp/xdg", "-e", "WAYLAND_DISPLAY=wayland-0",
            self.sim.container, "--", "python3", "-u", "-c", "script", "arg"])

    def test_preflight_rejects_mode_or_unsupported_host_without_install(self):
        with patch.object(self.sim, "_ensure_binary") as install:
            for invalid in ("", "salad", "80x"):
                with self.subTest(invalid=invalid), self.assertRaisesRegex(cli.Fail, "--mode"):
                    self.sim.up(invalid)
            self.host_issue.assert_not_called()
            self.host_issue.return_value = "KVM unavailable"
            with self.assertRaisesRegex(cli.Fail, "KVM unavailable"):
                self.sim.up("1920x1080")
            install.assert_not_called()

    def test_direct_up_reports_runtime_and_image_progress(self):
        progress_log = io.StringIO()
        with redirect_stderr(progress_log), patch.object(cli, "say"):
            cli.cmd_up(argparse.Namespace(no_open=True), self.sim, None)
        self.assertIn("[1/2] Simulator runtime", progress_log.getvalue())
        self.assertIn("[2/2] Console image  Pulling image", progress_log.getvalue())
        self.assertIn("[2/2] Console image  Ready", progress_log.getvalue())
        self.assertNotIn("toolchain", progress_log.getvalue())

    def test_directory_cart_negotiates_delta_with_current_guest(self):
        agent = Mock(target=self.sim)
        agent.sup.side_effect = [
            {"dev_delta_v1": True, "dev_delta_max_bytes": 8192, "dev_delta_large_first": True},
            {},  # A restarted guest can be running an older supervisor.
        ]
        self.assertEqual(cli.delta_pack_options(agent), {"stored_limit": 8192, "large_first": True})
        self.assertEqual(cli.delta_pack_options(agent), {})
        self.assertEqual(agent.ensure.call_count, 2)

    def test_windows_uses_a_persistent_ext4_disk(self):
        self.sim.disk_state = True
        self.sim.up()
        args = self.calls.call_args.args
        self.assertIn(self.sim.volume + ":/home/couch/couchmix:kind=disk,size=8G", args)
        self.assertIn(self.sim.owner + ".storage=ext4", args)
        self.assertTrue(self.sim.compatible(self.labels()))
        self.assertFalse(self.sim.compatible(dict(self.labels(), **{self.sim.owner + ".storage": "dir"})))

    def test_hosted_windows_up_uses_the_same_guest_and_restarts_its_attached_owner(self):
        self.sim.disk_state = True
        self.sim.up("1280x720")
        _, image, *settings = self.calls.call_args.args
        self.calls.reset_mock()
        self.enter(patch.dict(os.environ, COUCHMIX_SIM_ATTACHED="1"))
        owner = self.enter(patch.object(self.sim, "attached_run"))
        owner.return_value.poll.return_value = None
        label = self.sim.owner + ".attached"
        started = "running", dict(self.labels(mode="1280x720"), **{label: "1"})
        self.record.side_effect = [None, started]
        self.sim.up("1280x720")
        owner.assert_called_once_with(*settings, "--label", label + "=1",
                                      "--entrypoint", "/bin/sleep", image, "--", "infinity")
        stopped = "stopped", started[1]
        self.record.side_effect = [stopped, started]
        self.sim.up()
        self.record.side_effect = None
        self.record.return_value = stopped
        self.assertEqual(owner.call_args.args, ("--name", self.sim.container, "--", "infinity"))
        owner.return_value.poll.return_value = 1
        with self.assertRaisesRegex(cli.Fail, "exited 1"):
            self.sim.up()
        self.calls.assert_not_called()

    def test_switch_to_attached_preserves_the_stopped_guests_disk_and_display(self):
        self.sim.disk_state = True
        labels = self.labels(mode="1280x720")
        started = "running", dict(labels, **{self.sim.owner + ".attached": "1"})
        self.record.side_effect = [("stopped", labels), started]
        with patch.dict(os.environ, COUCHMIX_SIM_ATTACHED="1"), patch.object(self.sim, "attached_run") as launch:
            launch.return_value.poll.return_value = None
            self.sim.up()
            self.assertIn("COUCHMIX_DEV_MODE=1280x720", launch.call_args.args)
            self.assertIn(self.sim.volume + ":/home/couch/couchmix:kind=disk,size=8G", launch.call_args.args)
            self.calls.assert_called_once_with("remove", self.sim.container)
            launch.return_value.terminate.assert_not_called()
        self.calls.reset_mock()
        self.record.side_effect = [("stopped", started[1])]
        with patch.dict(os.environ, COUCHMIX_SIM_ATTACHED="0"):
            self.sim.up()
        self.assertEqual([call.args[0] for call in self.calls.call_args_list], ["remove", "create"])
        self.assertIn("COUCHMIX_DEV_MODE=1280x720", self.calls.call_args.args)

    def test_attached_start_reaps_owner_on_mismatched_guest_without_stopping_it(self):
        self.sim.disk_state = True
        self.record.side_effect = [None, ("running", self.labels(ref="other")), ("running", self.labels(ref="other"))]
        with patch.dict(os.environ, COUCHMIX_SIM_ATTACHED="1"), patch.object(self.sim, "attached_run") as launch:
            owner = launch.return_value
            owner.poll.return_value = None
            with self.assertRaisesRegex(cli.Fail, "configuration differs"):
                self.sim.up()
            owner.terminate.assert_called_once_with()
            owner.wait.assert_called_once_with(timeout=10)
            self.calls.assert_not_called()

    def test_attached_pull_finishes_before_owner_start_and_surfaces_boot_error(self):
        self.sim.disk_state = True
        self.assertEqual(self.sim.command("pull", REFERENCE), ["msb", "pull", REFERENCE])
        events = []
        self.calls.side_effect = lambda *args, **options: events.append(args)
        progress = Mock()
        progress.update.side_effect = lambda *args: events.append(args)
        Path(self.sim.attached_log()).parent.mkdir(parents=True, exist_ok=True)
        Path(self.sim.attached_log()).write_bytes(b"Failed to activate the VM\n")

        def launch(*args):
            events.append(("launch",))
            return Mock(**{"poll.return_value": 5})

        with patch.dict(os.environ, COUCHMIX_SIM_ATTACHED="1"), patch.object(self.sim, "attached_run", launch):
            with self.assertRaisesRegex(cli.Fail, "Failed to activate the VM"):
                self.sim.up(progress=progress)
        self.assertEqual(events, [(2, "Pulling image"), ("pull", REFERENCE), (2, "Starting simulator"),
                                  ("launch",), (2, "Waiting for the TV")])
        self.calls.assert_called_once_with("pull", REFERENCE, timeout=1800, progress=progress)

    def test_attached_deadline_reaps_owner_even_when_graceful_stop_fails(self):
        self.sim.disk_state = True
        labels = dict(self.labels(), **{self.sim.owner + ".attached": "1"})
        self.record.side_effect = [None, ("running", labels), ("running", labels)]
        self.calls.side_effect = cli.Fail("simulated stop error")
        with patch.dict(os.environ, COUCHMIX_SIM_ATTACHED="1"), patch.object(self.sim, "attached_run") as launch, \
                patch.object(cli.time, "monotonic", side_effect=[0, 1801]):
            owner = launch.return_value
            owner.poll.return_value = None
            owner.wait.side_effect = [subprocess.TimeoutExpired("msb", 10), 0]
            with self.assertRaisesRegex(cli.Fail, "startup deadline"):
                self.sim.up()
            self.calls.assert_called_once_with("stop", "-t", "30", self.sim.container, timeout=40)
            owner.terminate.assert_called_once_with()
            owner.kill.assert_called_once_with()
            self.assertEqual(owner.wait.call_count, 2)

    def test_attached_owner_releases_the_callers_working_directory(self):
        state = Path(cli.state_dir())
        state.mkdir(parents=True)
        caller = Path(self.tmp.name) / "disposable"
        caller.mkdir()
        before = os.getcwd()
        probe = ("import json, os, time; print(json.dumps([os.getcwd(), os.environ['MSB_HOME']]), "
                 "flush=True); time.sleep(30)")
        with patch.dict(os.environ, MSB_HOME="../catalog"), \
                patch.object(self.sim, "command", return_value=[sys.executable, "-c", probe]):
            try:
                os.chdir(caller)
                owner = self.sim.attached_run()
            finally:
                os.chdir(before)
        try:
            log = state / ("msb-" + self.sim.container + ".log")
            deadline = time.monotonic() + 10
            while not log.stat().st_size and time.monotonic() < deadline:
                time.sleep(.02)
            cwd, catalog = json.loads(log.read_text(encoding="utf-8"))
            self.assertEqual(Path(cwd).resolve(), state.resolve())
            self.assertEqual(Path(catalog).resolve(), (caller.parent / "catalog").resolve())
            caller.rmdir()
            self.assertIsNone(owner.poll())
        finally:
            owner.terminate()
            owner.wait(timeout=10)

    def test_start_existing_guest_and_reconfigure_only_while_stopped(self):
        for status, action in (("running", []), ("stopped", ["start"])):
            self.record.return_value = status, self.labels(mode="1280x720")
            self.sim.up()
            self.assertEqual([call.args[0] for call in self.calls.call_args_list], action)
            self.calls.reset_mock()
        self.record.return_value = "running", self.labels(ref="old")
        with self.assertRaisesRegex(cli.Fail, "stop"):
            self.sim.up()
        self.calls.assert_not_called()
        self.record.return_value = "stopped", self.labels(ref="old")
        self.sim.up()
        self.assertEqual([call.args[0] for call in self.calls.call_args_list], ["remove", "create"])

    def test_mac_guest_creation_failure_reports_hvf_after_doctor_succeeded(self):
        result = subprocess.CompletedProcess([], 1, "", "build_microvm: Internal(Vm(VmSetup(VmCreate)))")
        with patch.object(cli.sys, "platform", "darwin"), patch.object(cli.subprocess, "run", return_value=result):
            for operation in ("create", "start"):
                with self.subTest(operation), self.assertRaisesRegex(cli.Fail, "HVF.*nested virtualization"):
                    cli.Sim.run(self.sim, operation, self.sim.container)
            with self.assertRaisesRegex(cli.Fail, "msb stop failed"):
                cli.Sim.run(self.sim, "stop", self.sim.container)

    def test_win32_access_denied_explains_job_contained_start(self):
        result = subprocess.CompletedProcess([], 1, "Access is denied. (os error 5)", "")
        with patch.object(cli.sys, "platform", "win32"), patch.object(cli.subprocess, "run", return_value=result):
            for operation in ("create", "start"):
                with self.subTest(operation), self.assertRaisesRegex(cli.Fail, "os error 5.*COUCHMIX_SIM_ATTACHED"):
                    cli.Sim.run(self.sim, operation, self.sim.container)
            result.stdout = "(os error 50)"
            with self.assertRaises(cli.Fail) as error:
                cli.Sim.run(self.sim, "start", self.sim.container)
            self.assertNotIn("COUCHMIX_SIM_ATTACHED", str(error.exception))

    def test_image_failure_keeps_diagnostics_after_partial_redraws(self):
        result = subprocess.CompletedProcess([], 1, "x" * 2400 + "\nregistry refused the pull",
                                             "y" * 4000 + "\n401 Unauthorized")
        with patch("sdk.progress.run_image", return_value=result):
            with self.assertRaises(cli.Fail) as failure:
                cli.Sim.run(self.sim, "pull", REFERENCE, progress=Mock())
        self.assertIn("registry refused the pull", str(failure.exception))
        self.assertIn("401 Unauthorized", str(failure.exception))
        self.assertLess(len(str(failure.exception)), 1700)

    def test_foreign_sandbox_and_stop_timeout(self):
        self.calls.side_effect = [json.dumps([{"name": self.sim.container}]),
                                  json.dumps({"config": {"labels": {}}, "status": "Running"})]
        with self.assertRaisesRegex(cli.Fail, "another sandbox"):
            cli.Sim.record(self.sim)
        self.record.return_value = "running", self.labels()
        self.calls.side_effect = cli.Fail("no kill was requested")
        with self.assertRaisesRegex(cli.Fail, "no kill was requested"):
            self.sim.down()
        self.assertEqual(self.calls.call_args.args, ("stop", "-t", "30", self.sim.container))

    def test_lifecycle_claim_released_on_error(self):
        other = cli.Sim(container=self.sim.container)
        with self.sim.lifecycle():
            with self.assertRaisesRegex(cli.Fail, "in progress"), other.lifecycle():
                self.fail("two lifecycle commands acquired the same lock")
        with other.lifecycle():
            pass

    def test_installed_release_pin_wins_over_the_environment(self):
        app = Path(self.tmp.name, "couchmix.pyz")
        subprocess.run([sys.executable, Path(TOOL).parent / "build-zipapp.py", "--image-pin",
                        json.dumps({"reference": REFERENCE}), "-o", app], check=True)
        env = dict(os.environ, COUCHMIX_DEV_IMAGE="example.com/cart:latest")
        cmd = "import sys,runpy; sys.path.insert(0,sys.argv[1]); print(runpy.run_path(sys.argv[1])['Sim']().image())"
        result = subprocess.run([sys.executable, "-I", "-c", cmd, app], cwd=self.tmp.name,
                                env=env, capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.strip(), REFERENCE)
        with patch.dict(os.environ, COUCHMIX_DEV_IMAGE="example.com/cart:latest"):
            with self.assertRaisesRegex(cli.Fail, "digest-pinned"):
                self.sim.up()
            self.calls.assert_not_called()

    def test_automatic_selection_and_explicit_hardware(self):
        project = argparse.Namespace(cfg={})
        args = argparse.Namespace(console=None, target=None)
        store = {"consoles": {}, "default": None}
        with patch.object(cli, "load_consoles", return_value=store), patch.dict(os.environ, COUCHMIX_CONSOLE=""), \
                patch.object(cli, "discover", side_effect=AssertionError("unexpected LAN discovery")):
            self.assertIsInstance(cli.dev_target(args, project), cli.Sim)
            args.target, args.console = None, "existing-tv"
            self.assertIsInstance(cli.dev_target(args, project), cli.Console)
        with patch.object(cli, "load_consoles", return_value=store), patch.dict(os.environ, COUCHMIX_CONSOLE=""), \
                patch.object(cli, "discover", return_value=([], [], cli.new_report())) as discover:
            args.target, args.console = "console", None
            with self.assertRaises(cli.Fail):
                cli.dev_target(args, project)
            discover.assert_called_once()

    def test_down_and_ready_skip_install_while_up_auto_installs(self):
        cli.dev_modules()
        import msb_host
        fresh = cli.Sim(port=6190)
        with patch.object(msb_host, "find_msb", return_value=None) as find_msb, \
                patch.object(msb_host, "ensure_msb", return_value="/fake/msb") as ensure_msb, \
                patch.object(cli, "say"):
            fresh.down()
            with self.assertRaisesRegex(cli.Fail, "isn't up"):
                fresh.ready()
            ensure_msb.assert_not_called()
            self.assertEqual(find_msb.call_count, 2)
            with patch.object(fresh, "record", return_value=("running", self.labels())), \
                    patch.object(fresh, "viewer_ready", return_value=True):
                fresh.up()
            ensure_msb.assert_called_once_with()
            self.assertEqual(fresh.binary, "/fake/msb")

    def test_install_msb_flag_remains_accepted(self):
        with patch.object(cli.Sim, "up") as up, patch.object(cli, "say"):
            cli.main(["up", "--target", "sim", "--install-msb", "--no-open"])
            up.assert_called_once_with(None, progress=ANY)


if __name__ == "__main__":
    unittest.main()
