"""Publisher URL stability and the lifetime of the SSH child process."""
import concurrent.futures
from contextlib import nullcontext
import json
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
    def test_invalid_publisher_input_never_builds(self):
        project = SimpleNamespace(name="game", build_lock=nullcontext)
        grant = mock.Mock()
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(distribution, "_build") as build, mock.patch("sys.stderr"):
                self.assertEqual(distribution.run(SimpleNamespace(command="serve", port=65536), project,
                                                  grant, "a" * 32), 1)
                build.assert_not_called()
            with mock.patch.object(distribution, "_build", return_value=(None, {})), \
                    mock.patch.object(distribution, "_stage", side_effect=ValueError("missing cart")), \
                    self.assertRaisesRegex(ValueError, "missing cart"):
                distribution._serve(SimpleNamespace(port=0), project, Path(tmp), grant, "a" * 32)
            with self.assertRaisesRegex(ValueError, "needs its project token"):
                distribution._serve(SimpleNamespace(port=0), project, Path(tmp), grant, None)
        grant.assert_not_called()

    def test_routed_address_routes_to_the_consoles_ssh_port(self):
        target = SimpleNamespace(addr="192.0.2.10", reach=mock.Mock())
        with mock.patch.object(socket, "socket") as create:
            sock = create.return_value.__enter__.return_value
            sock.getsockname.return_value = ("192.0.2.20", 43123)
            self.assertEqual(lan_serve.routed_address(target), "192.0.2.20")
            sock.connect.assert_called_once_with(("192.0.2.10", 22))

    def test_serve_target_selection(self):
        cli = load_tool()
        project = SimpleNamespace(cfg={}, dir="project")
        store = {"default": "first", "consoles": {"first": {}, "second": {}}}
        with mock.patch.object(cli, "find_project", return_value=project), \
                mock.patch.object(cli, "load_consoles", return_value=store), \
                mock.patch.object(cli, "remembered", side_effect=lambda which, store: which), \
                mock.patch.object(cli, "PinnedConsole") as pinned, \
                mock.patch.object(lan_serve, "routed_address", return_value="192.168.2.2"), \
                mock.patch.object(lan_serve, "project_token", return_value="test-token"), \
                mock.patch.object(distribution, "run", return_value=0) as run:
            self.assertEqual(cli.main(["serve"]), 0)
            pinned.assert_called_once_with("first", {})
            self.assertEqual(cli.main(["serve", "--target", "console", "--console", "second"]), 0)
            pinned.assert_called_with("second", {})
            args, selected, grant, token = run.call_args.args
            self.assertIs(selected, project)
            self.assertTrue(callable(grant))
            self.assertEqual((args.bind, token), ("192.168.2.2", "test-token"))

            # Nothing paired: served on the LAN, with nothing granted.
            store["default"] = None
            pinned.reset_mock()
            self.assertEqual(cli.main(["serve"]), 0)
            self.assertEqual(len(run.call_args.args), 2)
            self.assertEqual(run.call_args.kwargs, {})
            pinned.assert_not_called()

            with mock.patch.object(cli, "say") as say, self.assertRaises(SystemExit):
                cli.main(["--target", "sim", "serve"])
            self.assertIn("the simulator was removed", say.call_args.args[0])

    @unittest.skipUnless(sys.platform.startswith("linux"), "uses Linux abstract Unix sockets")
    def test_local_serve_is_live_only_for_its_loopback_port_and_project(self):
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
            with lan_serve.local_server(LocalTarget("unused"), root, token, 0,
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

    @unittest.skipUnless(sys.platform.startswith("linux"), "runs the Linux console publisher in a subprocess")
    def test_local_port_conflict_fails_before_reading_any_assets(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, HOME=tmp):
            state = Path(tmp) / "couchmix"
            state.mkdir()
            output = mock.Mock(spec=Path)
            with socket.socket() as taken:
                taken.bind(("127.0.0.1", 0))
                taken.listen()
                with self.assertRaisesRegex(ValueError, "port is already in use"), \
                        lan_serve.local_server(LocalTarget("unused"), output, "ab" * 16, taken.getsockname()[1],
                                               console_dir=str(DEV.parent / "console")):
                    self.fail("publisher should have failed")
            output.rglob.assert_not_called()
            self.assertEqual(list(state.iterdir()), [])

    @unittest.skipUnless(sys.platform.startswith("linux"), "runs the Linux console publisher in a subprocess")
    def test_local_cleans_up_truncated_upload(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, HOME=tmp):
            state = Path(tmp) / "couchmix"
            state.mkdir()
            command = LocalTarget("unused").python(
                "from library.dev_publisher import serve_local\nserve_local('11'*16, 0)")
            result = subprocess.run(command, input=b'["packs/set/a.bin",10]\n123',
                                    capture_output=True, timeout=5)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b"upload\n")
            self.assertIn(b"incomplete staged file", result.stderr)
            self.assertEqual(list(state.iterdir()), [])

    def test_local_reports_disk_failure_when_pipe_closes_during_upload(self):
        target = mock.Mock()
        target.python.return_value = [sys.executable, "-c",
                                      "import sys; sys.stdout.buffer.write(b'upload\\nerror ENOSPC\\n')"]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            with (output / "big.cmx").open("wb") as file:
                file.truncate(2 << 20)
            with self.assertRaisesRegex(ValueError, "insufficient space"), \
                    lan_serve.local_server(target, output, "ab" * 16, 0):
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

    @unittest.skipUnless(sys.platform.startswith("linux"), "uses the Linux console's abstract Unix sockets")
    def test_serve_local_handles_symlinked_home_missing_couchmix_dir_and_bad_entries(self):
        with tempfile.TemporaryDirectory() as root:
            real_home = Path(root) / "real-home"
            real_home.mkdir()
            link_home = Path(root) / "link-home"
            os.symlink(real_home, link_home)
            # Notice ~/couchmix does NOT exist yet under link_home/real_home.
            env = dict(os.environ, HOME=str(link_home))
            out_dir = Path(root) / "out"
            out_dir.mkdir()
            (out_dir / "catalog.json").write_text('{"ok": true}')

            class EnvTarget:
                def python(self, code, *args):
                    return [sys.executable, "-c", code, *args]

            console_dir = str(DEV.parent / "console")
            with mock.patch.dict(os.environ, env):
                with lan_serve.local_server(EnvTarget(), out_dir, "22" * 16, 0,
                                            console_dir=console_dir) as (url, _):
                    with urllib.request.urlopen(url, timeout=2) as f:
                        self.assertEqual(json.loads(f.read()), {"ok": True})
            # Malformed entry types raise ValueError (mapped to error invalid-upload), not unhandled TypeError.
            proc = subprocess.run(
                [sys.executable, "-c",
                 f"import sys; sys.path.insert(0, {console_dir!r}); "
                 "from library.dev_publisher import serve_local\n"
                 "try:\n    serve_local('33'*16, 0)\nexcept ValueError:\n    print('value-error')\n"],
                input=b'[123, "bad"]\n', env=env, capture_output=True, timeout=5,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn(b"value-error", proc.stdout)
