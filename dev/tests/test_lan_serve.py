"""Publisher URL stability and the lifetime of the SSH child process."""
import concurrent.futures
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from test_tool import load_tool

DEV = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEV))
sys.path.insert(0, str(DEV.parent / "console"))
import lan_serve
import distribution
from library import dev_publisher


class LocalTarget:
    def __init__(self, peer, expire=None):
        self.peer, self.expire = peer, expire

    def python(self, script, *args):
        setup = (f"import os, sys; sys.path.insert(0, {str(DEV.parent / 'console')!r}); "
                 f"os.environ['SSH_CONNECTION'] = {self.peer + ' 49112 192.168.2.3 22'!r}; ")
        if self.expire is not None:
            setup += f"from library import dev_publisher; dev_publisher.HEARTBEAT_TIMEOUT = {self.expire}; "
        return [sys.executable, "-c", setup + script, *args]


class LANServe(unittest.TestCase):
    def test_serve_target_selection(self):
        cli = load_tool()
        project = SimpleNamespace(cfg={"target": "sim"}, dir="project")
        store = {"default": "first", "consoles": {"first": {}, "second": {}}}
        with mock.patch.object(cli, "find_project", return_value=project), \
                mock.patch.object(cli, "load_consoles", return_value=store) as consoles, \
                mock.patch.object(cli, "PinnedConsole") as pinned, \
                mock.patch.object(lan_serve, "routed_address", return_value="192.168.2.2"), \
                mock.patch.object(lan_serve, "project_token", return_value="test-token"), \
                mock.patch.object(distribution, "run", return_value=0) as run:
            self.assertEqual(cli.main(["serve"]), 0)
            consoles.assert_not_called()
            self.assertEqual(len(run.call_args.args), 2)

            self.assertEqual(cli.main(["serve", "--target", "console", "--console", "second"]), 0)
            pinned.assert_called_once_with("second", {})
            args, selected, grant, token = run.call_args.args
            self.assertIs(selected, project)
            self.assertTrue(callable(grant))
            self.assertEqual((args.bind, token), ("192.168.2.2", "test-token"))

            project.cfg["target"] = "console"
            self.assertEqual(cli.main(["--target", "sim", "serve"]), 0)
            self.assertEqual(len(run.call_args.args), 2)
            pinned.assert_called_once()

    def test_stable_url_for_concurrent_project_serves(self):
        with tempfile.TemporaryDirectory() as root:
            with concurrent.futures.ThreadPoolExecutor() as pool:
                tokens = list(pool.map(lambda _: lan_serve.project_token("project", root), range(12)))
            self.assertEqual(len(set(tokens)), 1)
            self.assertNotEqual(lan_serve.project_token("second-project", root), tokens[0])

    @unittest.skipUnless(sys.platform.startswith("linux"), "uses the Linux console's abstract Unix sockets")
    def test_ssh_peer_and_connected_lifetime(self):
        peer, port = "192.168.2.2", 8940
        with tempfile.TemporaryDirectory() as root:
            token = lan_serve.project_token(os.getcwd(), root)
        url = f"http://{peer}:{port}/cmx/{token}/catalog.json"
        scope = dev_publisher.scope(url)
        def active():
            return dev_publisher.allowed(scope, peer, port, peer, port)
        with self.assertRaises(ValueError), lan_serve.grant(LocalTarget("192.168.2.7"), url):
            self.fail("a different SSH peer obtained the grant")
        with lan_serve.grant(LocalTarget(peer), url):
            self.assertTrue(active())
        self.assertFalse(active())
        with lan_serve.grant(LocalTarget(peer, expire=.1), url):
            end = time.monotonic() + 2
            while active() and time.monotonic() < end:
                time.sleep(.03)
            self.assertFalse(active())
