"""Publisher URL stability and the lifetime of the SSH child process."""
import concurrent.futures
from contextlib import nullcontext
import os
import socket
import subprocess
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
import urllib.request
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
    def test_invalid_publisher_input_never_starts_the_simulator(self):
        sim = mock.Mock()
        project = SimpleNamespace(name="game", build_lock=nullcontext)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(distribution, "_build") as build, mock.patch("sys.stderr"):
                self.assertEqual(distribution.run(SimpleNamespace(command="serve", port=65536), project,
                                                  lan_token="a" * 32, sim=sim), 1)
                build.assert_not_called()
            with mock.patch.object(distribution, "_build", return_value=(None, {})), \
                    mock.patch.object(distribution, "_stage", side_effect=ValueError("missing cart")), \
                    self.assertRaisesRegex(ValueError, "missing cart"):
                distribution._serve(SimpleNamespace(port=0), project, Path(tmp), None, "a" * 32, sim)
        sim.ready.assert_not_called()

    def test_routed_address_uses_selected_ssh_port(self):
        target = SimpleNamespace(addr="192.0.2.10", ssh_port=7922, reach=mock.Mock())
        with mock.patch.object(socket, "socket") as create:
            sock = create.return_value.__enter__.return_value
            sock.getsockname.return_value = ("192.0.2.20", 43123)
            self.assertEqual(lan_serve.routed_address(target), "192.0.2.20")
            sock.connect.assert_called_once_with(("192.0.2.10", 7922))

    def test_serve_target_selection(self):
        cli = load_tool()
        project = SimpleNamespace(cfg={"target": "sim"}, dir="project")
        store = {"default": "first", "consoles": {"first": {}, "second": {}}}
        with mock.patch.object(cli, "find_project", return_value=project), \
                mock.patch.object(cli, "load_consoles", return_value=store) as consoles, \
                mock.patch.object(cli, "Sim") as sim, \
                mock.patch.object(cli, "PinnedConsole") as pinned, \
                mock.patch.object(lan_serve, "routed_address", return_value="192.168.2.2"), \
                mock.patch.object(lan_serve, "project_token", return_value="test-token"), \
                mock.patch.object(distribution, "run", return_value=0) as run:
            sim.return_value.name = "sim"
            pinned.return_value.is_sim = False
            self.assertEqual(cli.main(["serve"]), 0)
            consoles.assert_not_called()
            self.assertEqual(run.call_args.kwargs, {"lan_token": "test-token", "sim": sim.return_value})

            self.assertEqual(cli.main(["serve", "--target", "console", "--console", "second"]), 0)
            pinned.assert_called_once_with("second", {})
            args, selected, grant, token = run.call_args.args
            self.assertIs(selected, project)
            self.assertTrue(callable(grant))
            self.assertEqual((args.bind, token), ("192.168.2.2", "test-token"))

            project.cfg["target"] = "console"
            self.assertEqual(cli.main(["--target", "sim", "serve"]), 0)
            self.assertEqual(run.call_args.kwargs, {"lan_token": "test-token", "sim": sim.return_value})
            pinned.assert_called_once()

            pinned.return_value.is_sim = True
            self.assertEqual(cli.main(["serve", "--console", "second"]), 0)
            self.assertEqual(run.call_args.kwargs, {"lan_token": "test-token", "sim": pinned.return_value})

            project.cfg.clear()
            store["default"] = None
            self.assertEqual(cli.main(["serve"]), 0)
            self.assertEqual(run.call_args.kwargs["sim"], sim.return_value)

    @unittest.skipUnless(sys.platform.startswith("linux"), "uses Linux abstract Unix sockets")
    def test_sim_serve_is_live_only_for_its_loopback_port_and_project(self):
        from library import catalog, fetch
        token = "a1" * 16
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, HOME=tmp):
            state = Path(tmp) / "couchmix"
            state.mkdir()
            root = Path(tmp) / "assets"
            nested = root / "packs" / "volumes" / "part.bin"
            nested.parent.mkdir(parents=True)
            nested.write_bytes(bytes(range(256)))
            (root / "catalog.json").write_text('{"couchmix_catalog":1,"name":"sim","games":[]}')
            with lan_serve.sim_server(LocalTarget("unused"), root, token, 0,
                                      console_dir=str(DEV.parent / "console")) as (url, _):
                self.assertEqual(catalog.fetch_catalog(url)[0]["name"], "sim")
                staged, = state.glob(".publisher-*/cmx/*/packs/volumes/part.bin")
                self.assertEqual(staged.read_bytes(), nested.read_bytes())
                with urllib.request.urlopen(url.replace("catalog.json", "packs/volumes/part.bin"), timeout=1) as f:
                    self.assertEqual(f.read(), nested.read_bytes())
                for other in [url.replace(token, "b1" * 16), url.replace("/cmx/", "/else/")]:
                    with self.assertRaises(fetch.Fail) as caught:
                        catalog.fetch_catalog(other)
                    self.assertEqual(caught.exception.kind, "access_denied")
            self.assertEqual(list(state.iterdir()), [])
            with self.assertRaises(fetch.Fail) as caught:
                catalog.fetch_catalog(url)
            self.assertEqual(caught.exception.kind, "access_denied")

    @unittest.skipUnless(sys.platform.startswith("linux"), "runs the Linux guest publisher in a subprocess")
    def test_sim_port_conflict_fails_before_reading_any_assets(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, HOME=tmp):
            state = Path(tmp) / "couchmix"
            state.mkdir()
            output = mock.Mock(spec=Path)
            with socket.socket() as taken:
                taken.bind(("127.0.0.1", 0))
                taken.listen()
                with self.assertRaisesRegex(ValueError, "port is already in use"), \
                        lan_serve.sim_server(LocalTarget("unused"), output, "ab" * 16, taken.getsockname()[1],
                                             console_dir=str(DEV.parent / "console")):
                    self.fail("publisher should have failed")
            output.rglob.assert_not_called()
            self.assertEqual(list(state.iterdir()), [])

    @unittest.skipUnless(sys.platform.startswith("linux"), "runs the Linux guest publisher in a subprocess")
    def test_sim_cleans_up_truncated_upload(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, HOME=tmp):
            state = Path(tmp) / "couchmix"
            state.mkdir()
            command = LocalTarget("unused").python(
                "from library.dev_publisher import serve_sim\nserve_sim('11'*16, 0)")
            result = subprocess.run(command, input=b'["packs/set/a.bin",10]\n123',
                                    capture_output=True, timeout=5)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b"upload\n")
            self.assertIn(b"incomplete staged file", result.stderr)
            self.assertEqual(list(state.iterdir()), [])

    def test_sim_reports_guest_disk_failure_when_pipe_closes_during_upload(self):
        target = mock.Mock()
        target.python.return_value = [sys.executable, "-c",
                                      "import sys; sys.stdout.buffer.write(b'upload\\nerror ENOSPC\\n')"]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            with (output / "big.cmx").open("wb") as file:
                file.truncate(2 << 20)
            with self.assertRaisesRegex(ValueError, "insufficient space"), \
                    lan_serve.sim_server(target, output, "ab" * 16, 0):
                self.fail("publisher should have reported the disk error")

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
