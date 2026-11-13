"""Supervisor network lifecycle and consent races, without real namespaces.

Run from console/tests: python3 -m unittest -v test_supervisor_network
The production transport is replaced at its import boundary. These tests
exercise decisions and ordering; the runner suite tests packet enforcement.
"""

import json
import os
import signal
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

from test_library_kit import DEFAULT_MANIFEST
from test_library_supervisor import ENDPOINT, load_supervisor
from runner import network_policy


class NetworkLifecycle(unittest.TestCase):
    def setUp(self):
        self.mod = load_supervisor()
        self.sup = self.mod.Supervisor.__new__(self.mod.Supervisor)
        self.sup.lock = threading.RLock()
        self.sup.args = types.SimpleNamespace(scope=False)
        self.sup.events = mock.Mock()
        self.sup.watch_network = mock.Mock()
        self.sup.find_game = mock.Mock()
        self.sup.to_game = mock.Mock()
        self.game = self.mod.Game("cart", "unused.log", "unused.frames", game_id="game", stem="000001-game")
        self.game.network_endpoints = [ENDPOINT]
        self.game.network_starting = True
        self.game.proc = mock.Mock()
        self.game.proc.poll.return_value = None
        self.game.jail = mock.Mock()
        self.game.jail.read_info.return_value = 321
        self.game.jail.namespace_ids = {"net": 41, "user": 42}
        self.sup.game = self.game
        self.transport = mock.Mock()
        self.module = types.ModuleType("runner.network")
        self.module.NetworkSession = mock.Mock(return_value=self.transport)
        patch = mock.patch.dict(sys.modules, {"runner.network": self.module})
        patch.start()
        self.addCleanup(patch.stop)

    def start(self):
        self.sup.start_network(self.game)

    def network_event(self):
        return self.sup.events.write.call_args.kwargs

    def test_setup_finishes_before_the_game_barrier_opens(self):
        ordered = mock.Mock()
        ordered.attach_mock(self.transport.start, "start")
        ordered.attach_mock(self.game.jail.release_network, "release")
        self.start()
        self.module.NetworkSession.assert_called_once_with(
            321, [ENDPOINT], namespace_ids={"net": 41, "user": 42}, launch_id="000001-game", scope=False)
        self.assertEqual(ordered.mock_calls, [mock.call.start(timeout=10.0), mock.call.release()])
        self.assertIs(self.game.network, self.transport)
        self.assertFalse(self.game.network_starting)
        self.assertEqual(self.network_event()["state"], "online")
        self.sup.watch_network.assert_called_once_with(self.game)

    def test_partial_setup_is_closed_before_offline_game_is_released(self):
        ordered = mock.Mock()
        ordered.attach_mock(self.transport.close, "close")
        ordered.attach_mock(self.game.jail.release_network, "release")
        self.transport.start.side_effect = RuntimeError("DNS unavailable")
        self.start()
        self.assertEqual(ordered.mock_calls, [mock.call.close(), mock.call.release()])
        self.assertIsNone(self.game.network)
        self.assertEqual((self.network_event()["state"], self.network_event()["detail"]),
                         ("offline", "DNS unavailable"))
        self.sup.watch_network.assert_not_called()

    def test_failed_teardown_kills_game_without_opening_barrier(self):
        self.transport.start.side_effect = RuntimeError("setup failed")
        self.transport.close.side_effect = RuntimeError("transport is still alive")
        self.start()
        self.sup.to_game.assert_called_once_with(self.game, signal.SIGKILL)
        self.game.jail.release_network.assert_not_called()
        self.sup.watch_network.assert_not_called()
        self.sup.find_game.assert_not_called()
        self.assertEqual(self.network_event()["state"], "failed")

    def test_pid_discovery_starts_only_after_setup_and_barrier_release(self):
        entered, finish, discovered = threading.Event(), threading.Event(), threading.Event()
        ordered = []

        def start(**kw):
            entered.set()
            if not finish.wait(3):
                raise RuntimeError("test did not release setup")
            ordered.append("ready")

        def find(game):
            ordered.append("find_game")
            discovered.set()

        self.transport.start.side_effect = start
        self.game.jail.release_network.side_effect = lambda: ordered.append("release")
        self.sup.find_game.side_effect = find
        worker = threading.Thread(target=self.start)
        worker.start()
        try:
            self.assertTrue(entered.wait(2))
            self.sup.find_game.assert_not_called()
            self.game.jail.release_network.assert_not_called()
            finish.set()
            self.assertTrue(discovered.wait(2))
        finally:
            finish.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(ordered, ["ready", "release", "find_game"])

    def test_cancel_before_worker_starts_never_constructs_transport(self):
        self.game.network_cancel.set()
        self.start()
        self.game.jail.read_info.assert_not_called()
        self.module.NetworkSession.assert_not_called()
        self.game.jail.release_network.assert_called_once_with()
        self.assertFalse(self.game.network_starting)
        self.assertEqual(self.network_event()["state"], "offline")
        self.sup.find_game.assert_called_once_with(self.game)

    def test_cancel_while_waiting_for_namespace_never_constructs_transport(self):
        def namespace_ready(timeout):
            self.game.network_cancel.set()
            return 321

        self.game.jail.read_info.side_effect = namespace_ready
        self.start()
        self.module.NetworkSession.assert_not_called()
        self.game.jail.release_network.assert_called_once_with()
        self.assertEqual(self.network_event()["state"], "offline")
        self.sup.find_game.assert_called_once_with(self.game)

    def test_early_cancel_runs_find_game_so_subsequent_quit_uses_sigterm(self):
        self.game.network_cancel.set()
        found = threading.Event()

        def populate_game_pid(g):
            with self.sup.lock:
                g.game_pid = 4321
            found.set()

        self.sup.find_game.side_effect = populate_game_pid
        self.sup.to_game = self.mod.Supervisor.to_game.__get__(self.sup, self.mod.Supervisor)
        self.sup.args.quit_grace = 3.0
        self.sup.args.save_sync_wait = 5.0
        self.sup.args.load_deadline = 30.0
        self.sup.args.pause = "coop"
        self.sup.args.focus = "none"
        self.sup.clients = []
        self.start()
        self.assertTrue(found.wait(2.0))
        self.assertEqual(self.game.game_pid, 4321)
        self.sup.state = "running"
        self.game.first_frame = 1.0
        with mock.patch("os.kill") as kill_mock, mock.patch.object(self.mod, "later"):
            reply = self.sup.quit(force=False)
        self.assertTrue(reply["ok"])
        kill_mock.assert_called_once_with(4321, signal.SIGTERM)

    def test_missing_namespace_stays_offline(self):
        self.game.jail.read_info.return_value = None
        self.start()
        self.module.NetworkSession.assert_not_called()
        self.assertEqual(self.network_event()["state"], "offline")
        self.game.jail.release_network.assert_called_once_with()

    def test_game_exit_during_setup_closes_transport_before_release(self):
        self.transport.start.side_effect = lambda **kw: setattr(self.game.proc.poll, "return_value", 0)
        self.start()
        self.transport.close.assert_called_once_with()
        self.assertIsNone(self.game.network)
        self.game.jail.release_network.assert_called_once_with()
        self.sup.watch_network.assert_not_called()

    def test_denial_during_startup_waits_for_teardown_before_ack(self):
        entered, finish, acknowledged = threading.Event(), threading.Event(), threading.Event()
        ordered = []
        answers = []

        def start(**kw):
            entered.set()
            if not finish.wait(3):
                raise RuntimeError("test did not release setup")

        def reply(error):
            ordered.append("reply")
            answers.append(error)
            acknowledged.set()

        self.transport.start.side_effect = start
        self.transport.close.side_effect = lambda: ordered.append("close")
        self.game.jail.release_network.side_effect = lambda: ordered.append("release")
        worker = threading.Thread(target=self.start)
        worker.start()
        try:
            self.assertTrue(entered.wait(2))
            with self.sup.lock:
                self.sup.revoke_game_network("game", reply)
            self.assertTrue(self.game.network_cancel.is_set())
            self.assertFalse(acknowledged.is_set())
            # Network setup and teardown cannot block supervisor commands.
            self.assertTrue(self.sup.lock.acquire(timeout=0.2))
            self.sup.lock.release()
            finish.set()
            self.assertTrue(acknowledged.wait(2))
        finally:
            finish.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(answers, [None])
        self.assertEqual(ordered, ["close", "release", "reply"])
        self.assertIsNone(self.game.network)

    def test_close_is_idempotent_and_cancellation_stays_set(self):
        self.game.network = self.transport
        self.sup.close_network(self.game)
        self.sup.close_network(self.game)
        self.transport.close.assert_called_once_with()
        self.assertIsNone(self.game.network)
        self.assertTrue(self.game.network_cancel.is_set())

    def test_denial_teardown_failure_kills_game_before_error_ack(self):
        acknowledged = threading.Event()
        ordered, answers = [], []
        self.game.network = self.transport
        self.transport.close.side_effect = RuntimeError("cannot confirm transport exit")
        self.sup.to_game.side_effect = lambda game, sig: ordered.append("kill")

        def reply(error):
            ordered.append("reply")
            answers.append(error)
            acknowledged.set()

        self.sup.revoke_game_network("game", reply)
        self.assertTrue(acknowledged.wait(2))
        self.sup.to_game.assert_called_once_with(self.game, signal.SIGKILL)
        self.assertEqual(ordered, ["kill", "reply"])
        self.assertEqual(answers, ["cannot confirm transport exit"])
        self.assertTrue(self.game.network_cancel.is_set())
        self.assertEqual(self.network_event()["state"], "failed")

    def test_denial_for_another_game_leaves_the_active_session_alone(self):
        reply = mock.Mock()
        self.game.network = self.transport
        self.sup.revoke_game_network("different-game", reply)
        reply.assert_called_once_with(None)
        self.transport.close.assert_not_called()
        self.assertFalse(self.game.network_cancel.is_set())

    def test_dead_worker_disconnects_without_restarting(self):
        self.game.network = self.transport
        self.transport.alive.return_value = False
        self.transport.error = "DNS worker exited"
        self.mod.Supervisor.watch_network(self.sup, self.game)
        self.transport.close.assert_called_once_with()
        self.assertIsNone(self.game.network)
        self.assertTrue(self.game.network_cancel.is_set())
        self.assertEqual((self.network_event()["state"], self.network_event()["detail"]),
                         ("offline", "DNS worker exited"))
        self.module.NetworkSession.assert_not_called()


class NetworkLaunchThreads(unittest.TestCase):
    def test_online_pid_discovery_waits_for_network_setup_but_offline_does_not(self):
        mod = load_supervisor()
        with tempfile.TemporaryDirectory(prefix="couchmix-network-threads-") as root:
            for online in (False, True):
                with self.subTest(online=online):
                    sup = mod.Supervisor.__new__(mod.Supervisor)
                    sup.args = types.SimpleNamespace(video_driver=None, game_env=[], runner_arg=[],
                                                     bwrap="bwrap", scope=False, heartbeat_deadline=2.0)
                    sup.thread_sampler = mod.ThreadSampler({})
                    sup.events = mock.Mock()
                    for name in ("cgroup_of", "tasks_fallback", "write_pidfile", "save_failures",
                                 "read_heartbeat", "wait_game", "start_network", "find_game", "watch_saves",
                                 "prune_runs"):
                        setattr(sup, name, mock.Mock())
                    sup.cgroup_of.return_value = None
                    sup.tasks_fallback.return_value = None
                    game = mod.Game("cart", os.path.join(root, "run.log"), "unused.frames",
                                    profile="default", man=types.SimpleNamespace(save_max=4096), tree=root,
                                    save_path=root, stem="000001-cart")
                    game.network_endpoints = [ENDPOINT] if online else []
                    descriptors = []

                    def started(proc, heartbeat_fd, unit, **kw):
                        game.proc, game.pid = proc, proc.pid
                        descriptors.append(heartbeat_fd)

                    game.start = mock.Mock(side_effect=started)
                    with mock.patch.object(mod.cartjail, "Jail") as jail, \
                            mock.patch.object(mod.subprocess, "Popen") as popen, \
                            mock.patch.object(mod, "SaveWatch"), \
                            mock.patch.object(mod.threading, "Thread") as thread:
                        jail.return_value.build.return_value = (["bwrap"], ())
                        popen.return_value.pid = 123
                        try:
                            self.assertTrue(sup.spawn_game(game)["ok"])
                            targets = [call.kwargs["target"] for call in thread.call_args_list]
                            self.assertEqual(sup.start_network in targets, online)
                            self.assertEqual(sup.find_game in targets, not online)
                        finally:
                            for fd in descriptors + ([game.ctl_w] if game.ctl_w is not None else []):
                                os.close(fd)


class StaleNetworkScopes(unittest.TestCase):
    def test_network_processes_are_killed_before_game_scopes_stop(self):
        mod = load_supervisor()
        with tempfile.TemporaryDirectory(prefix="couchmix-network-scopes-") as root:
            sup = mod.Supervisor.__new__(mod.Supervisor)
            sup.args = types.SimpleNamespace(scope=True, runtime_dir=root)
            sup.events = mock.Mock()
            sup.write_pidfile = mock.Mock()
            listing = ("couchmix-game-9-1.scope loaded active running\n"
                       "couchmix-network-9-1.scope loaded active running\n"
                       "couchmix-game-8-1.scope loaded active running\n"
                       "couchmix-network-8-1.scope loaded active running\n")
            with mock.patch.object(mod.subprocess, "run", return_value=types.SimpleNamespace(stdout=listing)) as run:
                sup.reap_stale()
            commands = [call.args[0] for call in run.call_args_list]
            self.assertEqual(commands, [
                ["systemctl", "--user", "list-units", "--plain", "--no-legend",
                 "couchmix-game-*.scope", "couchmix-network-*.scope"],
                ["systemctl", "--user", "kill", "--kill-whom=all", "--signal=SIGKILL", "couchmix-network-9-1.scope"],
                ["systemctl", "--user", "stop", "couchmix-network-9-1.scope"],
                ["systemctl", "--user", "kill", "--kill-whom=all", "--signal=SIGKILL", "couchmix-network-8-1.scope"],
                ["systemctl", "--user", "stop", "couchmix-network-8-1.scope"],
                ["systemctl", "--user", "stop", "couchmix-game-9-1.scope"],
                ["systemctl", "--user", "stop", "couchmix-game-8-1.scope"],
            ])
            sup.write_pidfile.assert_called_once_with()


class LaunchNetworkPolicy(unittest.TestCase):
    def setUp(self):
        self.mod = load_supervisor()
        self.tmp = tempfile.TemporaryDirectory(prefix="couchmix-network-launch-")
        self.addCleanup(self.tmp.cleanup)
        self.tree = os.path.join(self.tmp.name, "game")
        os.mkdir(self.tree)
        self.manifest = {**DEFAULT_MANIFEST, "net": {"endpoints": [ENDPOINT]}}
        self.write_manifest()
        self.digest = network_policy.policy_hash([ENDPOINT])
        self.record = {"network": None, "network_policy_hash": self.digest, "network_grant_hash": None}
        self.sup = self.mod.Supervisor.__new__(self.mod.Supervisor)
        self.sup.lock = threading.RLock()
        self.sup.state = "idle"
        self.sup.game = None
        self.sup.args = types.SimpleNamespace(carts=self.tmp.name)
        self.sup.library = types.SimpleNamespace(
            active="default", network_pending={}, profile=lambda profile: True, cart=lambda gid: self.tree,
            profile_dir=lambda profile: os.path.join(self.tmp.name, "saves"),
            cache_dir=lambda gid: os.path.join(self.tmp.name, "cache", gid),
            dev_cache_dir=lambda label: os.path.join(self.tmp.name, "cache", "dev-" + label))
        self.sup.events = mock.Mock()
        self.sup.check_library_game = mock.Mock(return_value=(self.record, {}, None))
        self.sup.check_dev_cart = mock.Mock(return_value=({}, self.tree, None))
        self.sup.game_save_dir = mock.Mock(return_value=os.path.join(self.tmp.name, "saves", "game"))
        self.sup.precheck_limits = mock.Mock(return_value=None)
        self.sup.dev_build = mock.Mock()
        self.sup.launch_seq = 0
        self.sup.run_dir = os.path.join(self.tmp.name, "runs")
        self.sup.frames_max = 4096
        self.sup.pads_wait = mock.Mock(return_value=0)
        self.sup.start_game = mock.Mock(return_value={"ok": True})
        self.sup.set_state = mock.Mock()

    def write_manifest(self):
        with open(os.path.join(self.tree, "manifest.json"), "w") as f:
            json.dump(self.manifest, f)

    def launch(self, **kw):
        return self.sup.launch(**kw)

    def test_only_a_committed_matching_approval_enables_library_network(self):
        for answer, grant, enabled in ((None, None, False), ("deny", self.digest, False),
                                       ("allow", None, False), ("allow", "sha256:old", False),
                                       ("allow", self.digest, True)):
            with self.subTest(answer=answer, grant=grant):
                self.sup.game = None
                self.record.update(network=answer, network_grant_hash=grant)
                self.assertTrue(self.launch(game="game")["ok"])
                self.assertEqual(self.sup.game.network_endpoints, [ENDPOINT] if enabled else [])

    def test_current_manifest_is_compared_with_committed_grant(self):
        self.record.update(network="allow", network_grant_hash=self.digest)
        self.manifest["net"]["endpoints"] = [{**ENDPOINT, "port": 8443}]
        self.write_manifest()
        self.assertTrue(self.launch(game="game")["ok"])
        self.assertEqual(self.sup.game.network_endpoints, [])

    def test_uncommitted_choice_blocks_launch(self):
        self.sup.library.network_pending["game"] = {"allow": True}
        reply = self.launch(game="game")
        self.assertEqual((reply["ok"], reply["error"]), (False, "network_pending"))
        self.sup.start_game.assert_not_called()
        self.sup.check_library_game.assert_not_called()

    def test_dev_cart_without_explicit_grant_stays_offline(self):
        self.assertTrue(self.launch(cart="game")["ok"])
        self.assertEqual(self.sup.game.network_endpoints, [])

    def test_dev_grant_must_match_host_port_and_protocol(self):
        for grant in ([{**ENDPOINT, "host": "other.example.com"}], [{**ENDPOINT, "port": 8443}],
                      [{**ENDPOINT, "proto": "udp"}]):
            with self.subTest(grant=grant):
                reply = self.launch(cart="game", network_grant=grant)
                self.assertEqual((reply["ok"], reply["error"]), (False, "policy_changed"))
                self.assertIsNone(self.sup.game)
        self.sup.start_game.assert_not_called()

    def test_dev_grant_uses_canonical_names_and_retains_restart_spec(self):
        grant = [{**ENDPOINT, "host": "SCORES.EXAMPLE.COM."}, ENDPOINT]
        self.assertTrue(self.launch(cart="game", network_grant=grant)["ok"])
        self.assertEqual(self.sup.game.network_endpoints, [ENDPOINT])
        self.assertEqual(self.sup.game.spec["network_grant"], grant)

    def test_invalid_dev_grant_is_rejected_before_game_creation(self):
        reply = self.launch(cart="game", network_grant=[{**ENDPOINT, "host": "127.0.0.1"}])
        self.assertEqual((reply["ok"], reply["error"]), (False, "bad_network_grant"))
        self.assertIsNone(self.sup.game)

    def test_grant_cannot_add_endpoints_to_an_offline_cart(self):
        self.manifest.pop("net")
        self.write_manifest()
        reply = self.launch(cart="game", network_grant=[ENDPOINT])
        self.assertEqual((reply["ok"], reply["error"]), (False, "policy_changed"))


class NetworkCommand(unittest.TestCase):
    def test_set_network_sends_its_reply_only_when_receipt_completes(self):
        mod = load_supervisor()
        sup = mod.Supervisor.__new__(mod.Supervisor)
        sup.events = mock.Mock()
        sup.reply = mock.Mock()
        callbacks = []
        sup.library = types.SimpleNamespace(cmd_set_network=lambda msg, done: callbacks.append(done))
        conn = object()
        msg = {"cmd": "set_network", "id": "game", "allow": True, "expected_policy_hash": "sha256:policy"}
        self.assertIsNone(sup.handle(conn, msg))
        sup.reply.assert_not_called()
        result = {"ok": True, "id": "game", "network": "allow", "network_grant_hash": "sha256:policy"}
        callbacks[0](result)
        sup.reply.assert_called_once_with(conn, {**result, "reply_to": "set_network"})


if __name__ == "__main__":
    unittest.main()
