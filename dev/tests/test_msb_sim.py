"""The installed CLI owns its sandbox, persistent state and loopback viewer."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_tool import load_tool, TOOL

cli = load_tool()
REFERENCE = "ghcr.io/couchmix/dev-console@sha256:" + "1" * 64


class Simulator(unittest.TestCase):
    def setUp(self):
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
            connection.return_value.request.assert_called_once_with("GET", "/api/stats?ready=1")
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
        self.record.return_value = "stopped", self.labels()
        with self.assertRaisesRegex(cli.Fail, "fresh"):
            self.sim.up()
        self.calls.assert_not_called()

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
                patch.object(cli, "discover", return_value=([], [], cli.new_report())):
            self.assertIsInstance(cli.dev_target(args, project), cli.Sim)
            args.target = "console"
            with self.assertRaises(cli.Fail):
                cli.dev_target(args, project)
            args.target, args.console = None, "existing-tv"
            self.assertIsInstance(cli.dev_target(args, project), cli.Console)


if __name__ == "__main__":
    unittest.main()
