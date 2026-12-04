"""The installed CLI owns its sandbox, persistent state and loopback viewer."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import threading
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

    def network_labels(self, bind="192.0.2.15", pair_port=17979, ssh_port=17922):
        owner = self.sim.owner
        return {owner + ".lan": "1", owner + ".lan_bind": bind,
                owner + ".pair_port": str(pair_port), owner + ".ssh_port": str(ssh_port)}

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

    def test_ready_reads_keys_over_sim_transport(self):
        keys = {"host": "a" * 64, "browser": "b" * 64}
        challenge = Mock(status=401, getheader=lambda name: "Couchmix-Viewer")
        ready = Mock(status=200, read=lambda n: b'{"state":"idle"}')
        with patch("http.client.HTTPConnection") as connection, patch("subprocess.run") as read:
            read.return_value = Mock(returncode=0, stdout=json.dumps(keys).encode())
            connection.return_value.getresponse.side_effect = [challenge, ready, ready]
            self.assertTrue(cli.Sim.viewer_ready(self.sim))
            self.assertTrue(cli.Sim.viewer_ready(self.sim))
            read.assert_called_once()
            self.assertIn(self.sim.container, read.call_args.args[0])
            headers = connection.return_value.request.call_args.kwargs["headers"]
            self.assertEqual(headers["X-Couchmix-Host"], keys["host"])
            self.assertEqual(cli.viewer_url(self.sim.port, self.sim.viewer_keys),
                             f"http://127.0.0.1:{self.sim.port}/#access=" + keys["browser"])

    def test_new_guest_and_binary_safe_transport(self):
        self.sim.up("1280x720")
        args = self.calls.call_args.args
        self.assertEqual(args[:2], ("create", REFERENCE))
        self.assertIn("127.0.0.1:6190:5901", args)
        self.assertEqual(args.count("-p"), 1)
        self.assertNotIn("COUCHMIX_DEV_LAN=1", args)
        mount = self.sim.volume + ":/home/couch/couchmix"
        self.assertIn(mount + (":kind=disk,size=8G" if self.sim.disk_state else ""), args)
        self.assertIn("/usr/local/bin/couchmix-init", args)
        self.assertIn("COUCHMIX_DEV_MODE=1280x720", args)
        self.assertEqual(self.sim.python("script", "arg"), [
            "msb", "--local", "exec", "--stream", "-q", "--user", "couch", "-e", "HOME=/home/couch",
            "-e", "XDG_RUNTIME_DIR=/tmp/xdg", "-e", "WAYLAND_DISPLAY=wayland-0",
            self.sim.container, "--", "python3", "-u", "-c", "script", "arg"])

    def test_lan_bind_publishes_pair_and_ssh_and_keeps_viewer_local(self):
        with patch.dict(os.environ, COUCHMIX_DEV_PAIR_PORT="17979", COUCHMIX_DEV_SSH_PORT="17922"):
            for addr, publish_addr in (("192.0.2.15", "192.0.2.15"), ("fd00::15", "[fd00::15]")):
                with self.subTest(addr=addr):
                    self.sim.up(lan_bind=addr)
                    args = self.calls.call_args.args
                    self.assertEqual([args[i + 1] for i, arg in enumerate(args) if arg == "-p"],
                                     ["127.0.0.1:6190:5901", f"{publish_addr}:17979:17979", f"{publish_addr}:17922:17922"])
                    for setting in ("LAN=1", "PAIR_PORT=17979", "SSH_PORT=17922"):
                        self.assertIn("COUCHMIX_DEV_" + setting, args)
                    for key, value in self.network_labels(addr).items():
                        self.assertIn(key + "=" + value, args)

    def test_invalid_lan_settings_preserve_guest(self):
        self.record.return_value = "stopped", self.labels()
        with self.assertRaisesRegex(cli.Fail, "--no-lan and --lan-bind"):
            self.sim.up(lan=False, lan_bind="0.0.0.0")
        with self.assertRaisesRegex(cli.Fail, "--lan-bind"):
            self.sim.up(lan_bind="bad.example")
        for port in ("bad", "65536", "0", "5901", "5902", "6190", "7922"):
            with self.subTest(port=port), patch.dict(os.environ, COUCHMIX_DEV_PAIR_PORT=port), self.assertRaises(cli.Fail):
                self.sim.up(lan=True)
        for var in ("COUCHMIX_DEV_PAIR_PORT", "COUCHMIX_DEV_SSH_PORT"):
            with self.subTest(var=var), patch.dict(os.environ, {var: "1023"}), self.assertRaisesRegex(cli.Fail, "1024"):
                self.sim.up(lan=True)
        self.calls.assert_not_called()

    def test_network_changes_require_stop_and_reuse_named_volume(self):
        for labels, flag, count in ((self.labels(), True, 3), (dict(self.labels(), **self.network_labels()), False, 1)):
            with self.subTest(lan=flag):
                self.calls.reset_mock()
                self.record.return_value = "running", labels
                with self.assertRaisesRegex(cli.Fail, "down --target sim"):
                    self.sim.up(lan=flag)
                self.calls.assert_not_called()
                self.record.return_value = "stopped", labels
                self.sim.up(lan=flag)
                self.assertEqual([c.args[0] for c in self.calls.call_args_list], ["remove", "create"])
                args = self.calls.call_args.args
                self.assertEqual(args.count("-p"), count)
                self.assertEqual(args[args.index("--mount-named") + 1].split(":")[0], self.sim.volume)
                if flag:
                    self.assertIn("0.0.0.0:7979:7979", args)
                    self.assertIn("0.0.0.0:7922:7922", args)

    def test_implicit_lan_reuses_configuration_even_across_interrupted_upgrade(self):
        labels = dict(self.labels(), **self.network_labels())
        self.record.return_value = "running", labels
        with patch.dict(os.environ, COUCHMIX_DEV_SSH_PORT="7923"):
            self.sim.ready(auto_start=True)
            self.calls.assert_not_called()
            with self.assertRaisesRegex(cli.Fail, "down --target sim"):
                self.sim.up(lan=True)
            self.sim.up()
        self.assertTrue(self.sim.compatible(labels))
        self.assertFalse(self.sim.compatible(dict(labels, **self.network_labels(ssh_port=7923))))
        with self.assertRaisesRegex(cli.Fail, "down --target sim"):
            self.sim.up(lan_bind="0.0.0.0")
        cli.write_private(self.sim.recovery_path, json.dumps(("stopped", labels)))
        self.record.return_value = None
        self.sim.up()
        args = self.calls.call_args.args
        self.assertIn("192.0.2.15:17979:17979", args)
        self.assertIn("192.0.2.15:17922:17922", args)

    def test_explicit_lan_replaces_saved_custom_bind_and_ports(self):
        labels = dict(self.labels(), **self.network_labels())
        self.record.return_value = "stopped", labels
        with patch.dict(os.environ):
            os.environ.pop("COUCHMIX_DEV_PAIR_PORT", None)
            os.environ.pop("COUCHMIX_DEV_SSH_PORT", None)
            self.sim.up(lan=True)
            args = self.calls.call_args.args
            self.assertIn("0.0.0.0:7979:7979", args)
            self.assertIn("0.0.0.0:7922:7922", args)
            os.environ["COUCHMIX_DEV_SSH_PORT"] = "17923"
            self.sim.up(lan_bind="192.0.2.24")
            args = self.calls.call_args.args
            self.assertIn("192.0.2.24:7979:7979", args)
            self.assertIn("192.0.2.24:17923:17923", args)

    def test_remote_up_reports_paired_sim_and_down_names_its_host(self):
        cid = "123456789abc"
        entry = dict(user="couch", key="key", addrs=["192.0.2.15"], sim=True, ssh_port=7922)
        with patch.object(cli, "read_pins", return_value={cid: "hostkey"}):
            remote = cli.PinnedConsole(cid, entry)
        with patch.object(remote, "ready"), patch.object(cli, "Agent") as agent, redirect_stdout(io.StringIO()) as out:
            agent.return_value.sup.return_value = {"state": "playing", "cart": "sample"}
            cli.cmd_up(argparse.Namespace(), remote, None)
        self.assertIn("playing sample (paired simulator)", out.getvalue())
        self.assertNotIn("hardware", out.getvalue())
        with self.assertRaisesRegex(cli.Fail, "down --target sim on its host"):
            cli.cmd_down(argparse.Namespace(), remote, None)

    def test_lan_command_prints_pairing_address_and_port(self):
        with patch.object(cli, "make_target", return_value=self.sim), patch.object(cli, "local_ipv4s", return_value=["192.0.2.21"]), \
                patch.dict(os.environ, COUCHMIX_DEV_PAIR_PORT="17979"), redirect_stdout(io.StringIO()) as out:
            cli.main(["up", "--target", "sim", "--lan", "--no-open"])
            self.assertIn("http://127.0.0.1:6190/", out.getvalue())
            self.assertIn("pair --console 192.0.2.21 --port 17979", out.getvalue())
            cli.main(["up", "--target", "sim", "--lan-bind", "192.0.2.40", "--no-open"])
            self.assertIn("pair --console 192.0.2.40 --port 17979", out.getvalue())
            cli.main(["up", "--target", "sim", "--no-lan", "--no-open"])
            self.assertFalse(self.sim.lan)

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

    def test_reuse_or_start_existing_guest(self):
        for status, action in (("running", []), ("stopped", ["start"])):
            self.record.return_value = status, self.labels(mode="1280x720")
            self.sim.up()
            self.assertEqual([call.args[0] for call in self.calls.call_args_list], action)
            self.calls.reset_mock()

    def test_reconfigure_reuses_stopped_guests_volume_and_display(self):
        for ref, requested_mode in (("old", None), (REFERENCE, "3840x2160")):
            with self.subTest(ref=ref, requested_mode=requested_mode):
                self.calls.reset_mock()
                self.record.return_value = "stopped", self.labels(ref=ref, mode="1280x720")
                self.sim.up(requested_mode)
                operations = [call.args[0] for call in self.calls.call_args_list]
                self.assertEqual(operations, (["pull"] if ref != REFERENCE else []) + ["remove", "create"])
                args = self.calls.call_args.args
                self.assertIn("COUCHMIX_DEV_MODE=" + (requested_mode or "1280x720"), args)
                mount = args[args.index("--mount-named") + 1]
                self.assertEqual(mount.split(":")[0], self.sim.volume)

    def test_configuration_change_requires_an_explicit_stop(self):
        for adjustments, mode in (({".image": "old"}, None), ({}, "1280x720"), ({".port": "6191"}, None),
                                  ({".volume": "other"}, None)):
            with self.subTest(adjustments=adjustments, mode=mode):
                labels = self.labels()
                labels.update((self.sim.owner + key, value) for key, value in adjustments.items())
                self.record.return_value = "running", labels
                with self.assertRaisesRegex(cli.Fail, "down --target sim"):
                    self.sim.up(mode)
                self.calls.assert_not_called()
                self.assertFalse(Path(self.sim.recovery_path).exists())

    def test_pull_failure_keeps_the_stopped_sandbox(self):
        self.record.return_value = "stopped", self.labels(ref="old")
        self.calls.side_effect = cli.Fail("unavailable image")
        with self.assertRaisesRegex(cli.Fail, "unavailable image"):
            self.sim.ready(auto_start=True)
        self.calls.assert_called_once_with("pull", "--quiet", REFERENCE, timeout=1800)

    def test_failed_recreation_restores_previous_config_and_state(self):
        old_ref = REFERENCE.replace("1" * 64, "2" * 64)
        labels = self.labels(ref=old_ref, mode="1280x720")
        labels.update(self.network_labels())
        labels[self.sim.owner + ".volume"] = "prior-volume"
        labels[self.sim.owner + ".port"] = "6191"
        for state in ("running", "stopped"):
            with self.subTest(state=state):
                self.record.side_effect = [("stopped", labels), None]
                if state == "running":
                    cli.write_private(self.sim.recovery_path, json.dumps((state, labels)))
                calls = []
                def operation(*args, **kwargs):
                    if args[:2] == ("create", REFERENCE):
                        raise cli.Fail("could not create replacement")
                    calls.append(args)
                self.calls.side_effect = operation
                with patch.object(cli.Sim, "run", side_effect=operation), \
                        patch.object(cli.Sim, "viewer_ready", return_value=True):
                    with self.assertRaisesRegex(cli.Fail, "could not create replacement"):
                        self.sim.up(lan=False)
                expected = ["pull", "remove", "create"]
                self.assertEqual([c[0] for c in calls], expected + (["stop"] if state == "stopped" else []))
                restore = next(c for c in calls if c[0] == "create")
                self.assertEqual(restore[1], old_ref)
                self.assertIn("127.0.0.1:6191:5901", restore)
                self.assertIn("192.0.2.15:17979:17979", restore)
                self.assertIn("192.0.2.15:17922:17922", restore)
                self.assertIn("COUCHMIX_DEV_MODE=1280x720", restore)
                self.assertTrue(restore[restore.index("--mount-named") + 1].startswith("prior-volume:"))
                self.assertFalse(Path(self.sim.recovery_path).exists())

    def test_interrupted_recreate_retries_with_former_mode(self):
        self.record.return_value = "stopped", self.labels(mode="1280x720", ref="old")
        self.calls.side_effect = [None, None, KeyboardInterrupt()]
        with self.assertRaises(KeyboardInterrupt):
            self.sim.up()
        self.record.return_value = None
        self.calls.side_effect = None
        self.sim.up()
        self.assertIn("COUCHMIX_DEV_MODE=1280x720", self.calls.call_args.args)
        self.assertFalse(Path(self.sim.recovery_path).exists())

    def test_interrupted_new_guest_must_be_ready_to_commit_upgrade(self):
        old_ref = REFERENCE.replace("1" * 64, "2" * 64)
        previous = ("running", self.labels(ref=old_ref, mode="1280x720"))
        cli.write_private(self.sim.recovery_path, json.dumps(previous))
        self.record.return_value = "running", self.labels(mode="1280x720")
        with patch.object(self.sim, "wait_ready", side_effect=cli.Fail("viewer not ready")), \
                patch.object(self.sim, "restore_previous") as rollback:
            with self.assertRaisesRegex(cli.Fail, "viewer not ready"):
                self.sim.ready(auto_start=True)
            rollback.assert_not_called()
            self.assertTrue(Path(self.sim.recovery_path).exists())
        self.sim.ready(auto_start=True)
        self.assertFalse(Path(self.sim.recovery_path).exists())

    def test_reuse_tolerates_unavailable_viewer_but_new_boot_must_wait(self):
        self.sim.viewer_ready.return_value = False
        self.record.return_value = "running", self.labels()
        with patch.object(self.sim, "wait_ready", side_effect=cli.Fail("viewer timeout")) as wait:
            self.sim.ready()
            self.sim.ready(auto_start=True)
            self.assertEqual(self.sim.viewer_ready.call_count, 2)
            wait.assert_not_called()
            with self.assertRaisesRegex(cli.Fail, "viewer timeout"):
                self.sim.up()
            self.record.return_value = "stopped", self.labels()
            with self.assertRaisesRegex(cli.Fail, "viewer timeout"):
                self.sim.ready(auto_start=True)

    def test_read_only_commands_leave_guest_stopped_or_unmodified(self):
        for record in (None, ("stopped", self.labels())):
            self.record.return_value = record
            with self.assertRaisesRegex(cli.Fail, "isn't up"):
                self.sim.ready()
        self.record.return_value = "running", self.labels(ref="old")
        self.sim.ready()
        self.calls.assert_not_called()

    def test_mac_guest_creation_failure_reports_hvf_after_doctor_succeeded(self):
        result = subprocess.CompletedProcess([], 1, "", "build_microvm: Internal(Vm(VmSetup(VmCreate)))")
        with patch.object(cli.sys, "platform", "darwin"), patch("kit.progress.run_image", return_value=result):
            for operation in ("create", "start"):
                with self.subTest(operation), self.assertRaisesRegex(cli.Fail, "HVF.*nested virtualization"):
                    cli.Sim.run(self.sim, operation, self.sim.container)
            with self.assertRaisesRegex(cli.Fail, "msb stop failed"):
                cli.Sim.run(self.sim, "stop", self.sim.container)

    def test_win32_access_denied_explains_job_contained_start(self):
        result = subprocess.CompletedProcess([], 1, "Access is denied. (os error 5)", "")
        with patch.object(cli.sys, "platform", "win32"), patch("kit.progress.run_image", return_value=result):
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
        with patch("kit.progress.run_image", return_value=result) as runner:
            with self.assertRaises(cli.Fail) as failure:
                cli.Sim.run(self.sim, "pull", REFERENCE, progress=Mock())
            self.assertEqual(runner.call_args.kwargs["env"]["MSB_BACKEND"], "local")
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

    def test_observation_fails_promptly_during_boot(self):
        with self.sim.lifecycle(), self.assertRaisesRegex(cli.Fail, "in progress"):
            self.sim.ready()
        self.record.assert_not_called()

    def test_concurrent_automatic_caller_waits_then_reuses_guest(self):
        entering = threading.Event()
        def reuse():
            entering.set()
            self.sim.ready(auto_start=True)
        with ThreadPoolExecutor() as worker:
            with self.sim.lifecycle():
                result = worker.submit(reuse)
                self.assertTrue(entering.wait(timeout=2))
                time.sleep(.1)
                self.assertFalse(result.done())
                self.record.return_value = "running", self.labels()
            result.result(timeout=2)
        self.calls.assert_not_called()
        self.sim.viewer_ready.assert_called_once_with()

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
            self.assertIsInstance(cli.dev_target(args, project), cli.Sim)  # nothing on the network
        with patch.object(cli, "load_consoles", return_value=store), patch.dict(os.environ, COUCHMIX_CONSOLE=""), \
                patch.object(cli, "discover", side_effect=AssertionError("unexpected LAN discovery")):
            args.target, args.console = None, "existing-tv"
            self.assertIsInstance(cli.dev_target(args, project), cli.Console)
        with patch.object(cli, "load_consoles", return_value=store), patch.dict(os.environ, COUCHMIX_CONSOLE=""), \
                patch.object(cli, "discover", return_value=([], [], cli.new_report())) as discover:
            args.target, args.console = "console", None
            with self.assertRaises(cli.Fail):
                cli.dev_target(args, project)
            discover.assert_called_once()

    def test_default_dev_discovers_a_tv_when_host_cannot_run_the_simulator(self):
        self.host_issue.return_value = "KVM unavailable"
        args = argparse.Namespace(console=None, target=None)
        project = argparse.Namespace(cfg={})
        store = {"consoles": {}, "default": None}
        discovered = {"id": "a" * 32, "next": "pair"}
        with patch.object(cli, "load_consoles", return_value=store), patch.dict(os.environ, COUCHMIX_CONSOLE=""), \
                patch.object(cli, "discover", return_value=([discovered], [], {})) as discover, \
                patch.object(cli.sys.stdin, "isatty", return_value=False):
            with self.assertRaisesRegex(cli.Fail, "pair --console " + discovered["id"]):
                cli.dev_target(args, project)
            args.target = "sim"
            self.assertIsInstance(cli.dev_target(args, project), cli.Sim)
            discover.assert_called_once()

    def test_down_skips_install_while_ready_auto_installs(self):
        cli.dev_modules()
        import msb_host
        fresh = cli.Sim(port=6190)
        with patch.object(msb_host, "find_msb", return_value=None) as find_msb, \
                patch.object(msb_host, "ensure_msb", return_value="/fake/msb") as ensure_msb, \
                patch.object(cli, "say"):
            fresh.down()
            ensure_msb.assert_not_called()
            find_msb.assert_called_once_with()
            with patch.object(fresh, "record", return_value=None), patch.object(fresh, "run") as run, \
                    patch.object(fresh, "viewer_ready", return_value=True):
                fresh.ready(auto_start=True)
                self.assertEqual(run.call_args.args[:2], ("create", REFERENCE))
            ensure_msb.assert_called_once_with()
            self.assertEqual(fresh.binary, "/fake/msb")

    def test_auto_started_tv_opens_only_on_an_interactive_terminal(self):
        for stdin, stdout, running in ((True, True, False), (False, True, False),
                                       (True, False, False), (True, True, True)):
            with self.subTest(stdin=stdin, stdout=stdout, running=running), \
                    redirect_stdout(io.StringIO()) as out, patch.object(out, "isatty", return_value=stdout), \
                    patch.object(sys.stdin, "isatty", return_value=stdin), patch.object(cli, "open_viewer") as open_tv:
                self.record.return_value = ("running", self.labels()) if running else None
                self.sim.ready(auto_start=True, open_browser=True)
                self.assertEqual(out.getvalue(), "")
                self.assertEqual(open_tv.called, stdin and stdout and not running)

    def test_explicit_up_honors_no_open_on_redirected_terminal(self):
        with patch.object(cli.Sim, "up"), patch.object(cli, "open_viewer") as open_tv, \
                redirect_stdout(io.StringIO()):
            cli.main(["up", "--target", "sim", "--no-open"])
            open_tv.assert_not_called()
            cli.main(["up", "--target", "sim"])
            open_tv.assert_called_once()

    def test_cold_start_from_project_commands(self):
        cli.dev_modules()
        cart = Path(self.tmp.name, "game.cmx")
        cart.touch()
        cart.with_suffix(".cmx.json").write_text("{}")
        project = argparse.Namespace(dir=self.tmp.name, name="game", cfg={}, build_cmd=None, cart=str(cart),
                                     build_lock=nullcontext)
        installed = {"uploaded": True, "reused": False, "took_s": None}
        # Run each command with an empty msb catalog and a stubbed guest workload.
        for args in (["run"], ["check", "--json"], ["push", str(cart)], ["serve"]):
            with self.subTest(command=args[0]), patch.object(cli, "find_project", return_value=project), \
                    patch.object(cli.Sim, "_ensure_binary", return_value="msb"), \
                    patch.object(cli.Sim, "record", return_value=None), patch.object(cli.Sim, "run") as run, \
                    patch.object(cli.Sim, "viewer_ready", return_value=True), patch.object(cli, "Agent"), \
                    patch.object(cli, "cycle", return_value=(True, None, False)), \
                    patch.object(cli, "install_cart", return_value=installed), \
                    patch.object(cli, "cart_audit", return_value={}), patch.object(cli, "check_runtime"), \
                    patch("distribution._build", return_value=(None, {"name": "game"})), patch("distribution._stage"), \
                    patch("lan_serve.sim_server", return_value=nullcontext(("http://127.0.0.1/", Mock()))), \
                    redirect_stdout(io.StringIO()) as output:
                result = cli.main([*args, "--target", "sim"])
                self.assertIn(result, (1,) if args[0] == "serve" else (None, 0))
                self.assertEqual(run.call_args.args[:2], ("create", REFERENCE))
                if args[0] == "check":
                    self.assertTrue(json.loads(output.getvalue())["ok"])


    def test_up_reports_and_configures_idle_timeout(self):
        with patch.object(cli, "make_target", return_value=self.sim), patch.object(cli, "open_viewer"), \
                redirect_stdout(io.StringIO()) as out:
            cli.main(["up", "--target", "sim", "--no-open"])
        self.assertIn("60 idle minutes", out.getvalue())
        self.assertIn("down --target sim", out.getvalue())
        with patch.object(cli, "make_target", return_value=self.sim), patch.object(cli, "open_viewer"), \
                patch.object(cli, "Agent") as make_agent, redirect_stdout(io.StringIO()) as out:
            make_agent.return_value.sup.return_value = {"ok": True, "accepted": True}
            cli.main(["up", "--target", "sim", "--no-open", "--idle-timeout", "15"])
            make_agent.return_value.sup.assert_called_once_with("sim_idle_stop", seconds=15 * 60)
            self.assertIn("15 idle minutes", out.getvalue())
        with patch.object(cli, "make_target", return_value=self.sim), patch.object(cli, "open_viewer"), \
                patch.object(cli, "Agent") as make_agent, redirect_stdout(io.StringIO()) as out:
            make_agent.return_value.sup.return_value = {"ok": True, "accepted": True}
            cli.main(["up", "--target", "sim", "--no-open", "--idle-timeout", "0"])
            make_agent.return_value.sup.assert_called_once_with("sim_idle_stop", seconds=0)
            self.assertIn("stay running", out.getvalue())
        with patch.object(cli, "make_target", return_value=self.sim), patch.dict(os.environ, COUCHMIX_IDLE_TIMEOUT="-5"):
            with self.assertRaises(SystemExit) as bad:
                cli.main(["up", "--target", "sim", "--no-open"])
            self.assertEqual(bad.exception.code, 1)

    def test_ready_auto_start_validates_idle_timeout_before_boot(self):
        for raw in ("abc", "-5", "inf"):
            with self.subTest(raw=raw), patch.dict(os.environ, COUCHMIX_IDLE_TIMEOUT=raw), \
                    patch.object(self.sim, "up") as boot:
                with self.assertRaises(cli.Fail):
                    self.sim.ready(auto_start=True)
                boot.assert_not_called()


if __name__ == "__main__":
    unittest.main()
