"""Developer grants and the standalone runner's network startup barrier."""

import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from runner import network_grant, network_policy, run


ENDPOINT = {"host": "api.example.com", "port": 443, "proto": "tcp"}


class Grant(unittest.TestCase):
    def test_canonical_names_and_duplicate_endpoints(self):
        first = network_grant.endpoint("API.Example.com.:443/tcp")
        self.assertEqual(first, ENDPOINT)
        self.assertEqual(network_grant.canonical([first, ENDPOINT]), [ENDPOINT])

    def test_no_grant_means_offline_even_for_a_network_manifest(self):
        self.assertFalse(network_grant.matches_manifest([], [ENDPOINT]))

    def test_exact_policy_required(self):
        self.assertTrue(network_grant.matches_manifest([ENDPOINT], [ENDPOINT]))
        for requested in ([], [dict(ENDPOINT, port=8443)], [ENDPOINT, dict(ENDPOINT, proto="udp")]):
            with self.subTest(requested=requested), self.assertRaises(network_policy.PolicyError):
                network_grant.matches_manifest([ENDPOINT], requested)

    def test_invalid_and_local_addresses_are_not_grants(self):
        for value in ("api.example.com", "api.example.com:0/tcp", "api.example.com:443/https",
                      "127.0.0.1:443/tcp", "printer.local:443/tcp", "api.example.com:٤٤٣/tcp",
                      "api.example.com:443/tcp/path", "*.example.com:443/tcp"):
            with self.subTest(value=value), self.assertRaises(network_policy.PolicyError):
                network_grant.endpoint(value)


class Runner(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cart = self.tmp.name
        with open(os.path.join(self.cart, "manifest.json"), "w") as output:
            json.dump({"couchmix": 1, "exec": ["bin/game"], "net": {"endpoints": [ENDPOINT]}}, output)
        self.events = []
        self.jail = mock.Mock(namespace_ids={"net": 12}, child_pid=42)
        self.jail.build.return_value = (["bwrap"], [])
        self.jail.read_info.return_value = 42
        self.jail.game_pid.return_value = None
        self.jail.release_network.side_effect = lambda: self.events.append("release_network")
        self.jail.release.side_effect = lambda: self.events.append("release_jail")
        self.proc = mock.Mock(pid=41)
        self.alive = True
        self.proc.poll.side_effect = lambda: None if self.alive else 0

        def wait():
            self.events.append("wait")
            self.alive = False
            return 0

        def kill():
            self.events.append("kill")
            self.alive = False

        self.proc.wait.side_effect = wait
        self.proc.kill.side_effect = kill
        self.session = mock.Mock()
        self.session.start.side_effect = lambda **kw: self.events.append("start_network")
        self.session.close.side_effect = lambda: self.events.append("close_network")
        self.session_cls = mock.Mock(return_value=self.session)
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(mock.patch.object(run.jail, "check_program"))
        self.kill = self.stack.enter_context(mock.patch.object(run.os, "kill",
                          side_effect=lambda pid, sig: self.events.append(("kill_init", pid, sig))))
        self.killpg = self.stack.enter_context(mock.patch.object(run.os, "killpg",
                          side_effect=lambda pid, sig: self.events.append(("kill_group", pid, sig))))
        self.jail_cls = self.stack.enter_context(mock.patch.object(run.jail, "Jail", return_value=self.jail))
        self.popen = self.stack.enter_context(mock.patch.object(run.subprocess, "Popen", return_value=self.proc))
        self.stack.enter_context(mock.patch.dict(sys.modules, {
            "runner.network": types.SimpleNamespace(NetworkSession=self.session_cls)}))
        self.err = self.stack.enter_context(contextlib.redirect_stderr(io.StringIO()))

    def launch(self, *args):
        return run.main([self.cart, *args])

    def test_default_stays_offline(self):
        self.assertEqual(self.launch(), 0)
        self.assertFalse(self.jail_cls.call_args.kwargs["network"])
        self.assertTrue(self.popen.call_args.kwargs["start_new_session"])
        self.assertEqual(self.popen.call_args.kwargs["stdin"], run.subprocess.DEVNULL)
        self.session_cls.assert_not_called()
        self.jail.release_network.assert_not_called()

    def test_granted_policy_ready_before_game_and_closed_after_exit(self):
        self.assertEqual(self.launch("--allow-network", "API.Example.com.:443/tcp"), 0)
        self.assertTrue(self.jail_cls.call_args.kwargs["network"])
        self.session_cls.assert_called_once_with(42, [ENDPOINT], namespace_ids={"net": 12})
        self.assertEqual(self.events, ["start_network", "release_network", "wait",
                         ("kill_init", 42, signal.SIGKILL), ("kill_group", 41, signal.SIGKILL),
                         "wait", "close_network", "release_jail"])

    def test_changed_policy_refuses_before_spawn(self):
        self.assertEqual(self.launch("--allow-network", "api.example.com:8443/tcp"), 64)
        self.assertIn("network_grant_mismatch", self.err.getvalue())
        self.popen.assert_not_called()

    def test_setup_failure_reaps_before_releasing_barrier(self):
        self.session.start.side_effect = RuntimeError("no TAP")
        self.assertEqual(self.launch("--allow-network", "api.example.com:443/tcp"), 64)
        self.assertIn("network_setup_failed", self.err.getvalue())
        self.jail.release_network.assert_not_called()
        self.assertEqual(self.events, [("kill_init", 42, signal.SIGKILL), ("kill_group", 41, signal.SIGKILL),
                         "wait", "close_network", "release_jail"])

    def test_exit_cleans_descendants_even_after_outer_process_was_reaped(self):
        self.assertEqual(self.launch(), 0)
        self.kill.assert_called_once_with(42, signal.SIGKILL)
        self.killpg.assert_called_once_with(41, signal.SIGKILL)
        self.assertLess(self.events.index(("kill_group", 41, signal.SIGKILL)), self.events.index("release_jail"))

    def test_jail_exits_during_network_setup(self):
        self.session.start.side_effect = self.proc.kill
        self.assertEqual(self.launch("--allow-network", "api.example.com:443/tcp"), 64)
        self.jail.release_network.assert_not_called()
        self.session.close.assert_called_once()


@unittest.skipUnless(hasattr(os, "fork"), "requires POSIX process groups")
class ProcessCleanup(unittest.TestCase):
    def test_startup_failure_kills_waiting_child_before_barrier_eof(self):
        # The outer process stands in for bwrap. Its child waits on the
        # startup barrier and would write a marker if EOF released it.
        with tempfile.TemporaryDirectory() as directory:
            marker = os.path.join(directory, "game-started")
            read_fd, write_fd = os.pipe()
            script = """
import os, sys
child = os.fork()
if child == 0:
    os.read(int(sys.argv[1]), 1)
    with open(sys.argv[2], 'w') as output:
        output.write('started')
    os._exit(0)
print(child, flush=True)
os.waitpid(child, 0)
"""
            proc = subprocess.Popen([sys.executable, "-c", script, str(read_fd), marker],
                                    pass_fds=(read_fd,), stdout=subprocess.PIPE, text=True,
                                    start_new_session=True)
            os.close(read_fd)
            try:
                child = int(proc.stdout.readline())
                self.assertNotEqual(os.getpgrp(), proc.pid)
                run.kill_jail(proc, types.SimpleNamespace(child_pid=child))
                proc.wait(timeout=5)
                os.close(write_fd)
                write_fd = None
                time.sleep(0.05)
                self.assertFalse(os.path.exists(marker), "closing the barrier must never start a failed launch")
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait(timeout=5)
                if write_fd is not None:
                    os.close(write_fd)
                proc.stdout.close()


if __name__ == "__main__":
    unittest.main()
