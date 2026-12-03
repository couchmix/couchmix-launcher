"""Viewer launch coordination and compiler feedback, without starting a VM."""
import asyncio
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_tool import load_tool

try:
    from aiohttp.test_utils import TestClient, TestServer
except ImportError:
    TestClient = None

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "console"))


class HostViewer(unittest.TestCase):
    def test_active_viewer_skips_browser_launch(self):
        cli = load_tool()
        with patch.object(cli, "viewer_post", return_value={"open": False}) as post, \
                patch("webbrowser.open") as browser, patch.object(cli, "mac_tv_window") as mac:
            self.assertTrue(cli.open_viewer("http://127.0.0.1:5933/"))
        post.assert_called_once_with(5933, "/_dev/open", {})
        browser.assert_not_called()
        mac.assert_not_called()

    def test_mac_app_launch_and_default_fallback(self):
        cli = load_tool()
        url = "http://127.0.0.1:5995/"
        with patch.object(sys, "platform", "darwin"), patch.object(cli, "viewer_post"), \
                patch("os.access", side_effect=lambda path, mode: path.endswith("/Brave Browser")), \
                patch("subprocess.Popen") as launch, patch("webbrowser.open", return_value=True) as browser:
            self.assertTrue(cli.open_viewer(url))
            self.assertEqual(launch.call_args.args[0], [
                "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
                "--app=" + url, "--window-size=1280,720"])
            browser.assert_not_called()
            launch.side_effect = OSError()
            self.assertTrue(cli.open_viewer(url))
            browser.assert_called_once_with(url, new=0, autoraise=True)

    def test_compiler_location_and_fallback(self):
        cli = load_tool()
        self.assertEqual(cli.build_diagnostic("\x1b[31msrc/game.c:7:4: error: expected ';'\x1b[0m\n"
                                              "    jump()\n          ^\n(exit 1)"),
                         {"state": "build_error", "file": "src/game.c", "line": 7,
                          "message": "expected ';'", "snippet": "    jump()"})
        with tempfile.TemporaryDirectory() as root:
            diagnostic = f"error[E0308]: mismatched types\n   --> {Path(root) / 'main.rs'}:7:5\n    |\n  7 |     x\n"
            self.assertEqual(cli.build_diagnostic(diagnostic, root), {
                "state": "build_error", "file": "main.rs", "line": 7, "message": "mismatched types", "snippet": "  7 |     x"})
        self.assertEqual(cli.build_diagnostic("tool missing\n(exit 1)")["message"], "tool missing")
        self.assertEqual(cli.build_diagnostic("src/a.c:3:1: error: bad\n\tfoo\x00()\n\t^\n"),
                         {"state": "build_error", "file": "src/a.c", "line": 3,
                          "message": "bad", "snippet": "        foo()"})


@unittest.skipUnless(TestClient, "requires the guest's aiohttp")
class GuestViewer(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from viewer_server import application
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name in ("core", "vendor"):
            (root / name).mkdir()
        writers = []

        def display(reader, writer):
            writers.append(writer)

        server = await asyncio.start_server(display, "127.0.0.1", 0)
        self.addAsyncCleanup(server.wait_closed)
        self.addCleanup(server.close)
        self.addCleanup(lambda: [w.close() for w in writers])
        self.client = TestClient(TestServer(application(root, server.sockets[0].getsockname()[1], root / "sock")))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.origin = str(self.client.make_url("/")).rstrip("/")
        self.headers = {"X-Couchmix-Dev": "1"}

    async def test_open_claim_and_video_disconnect(self):
        async def claim():
            return await (await self.client.post("/_dev/open", headers=self.headers)).json()

        async def status():
            return await (await self.client.get("/api/viewer")).json()

        self.assertEqual(await claim(), {"open": True})
        self.assertEqual(await claim(), {"open": False})
        async with self.client.ws_connect("/ws/video", origin=self.origin, protocols=["binary"]):
            self.assertEqual(await status(), {"connected": True})
            self.assertEqual(await claim(), {"open": False})
        for _ in range(100):
            if not (await status())["connected"]:
                break
            await asyncio.sleep(.01)
        self.assertEqual(await status(), {"connected": False})
        self.assertEqual(await claim(), {"open": True})

    async def test_publish_replay_and_close(self):
        headers = dict(self.headers, **{"X-Couchmix-Session": "session"})
        error = {"state": "build_error", "message": "syntax error", "line": 7, "file": "game.c"}
        async def publish(event, **extra_headers):
            return (await self.client.post("/_dev/build", json=event, headers=dict(headers, **extra_headers))).status

        self.assertEqual(await publish(error, Origin=self.origin), 403)
        self.assertEqual(await publish({"state": "bogus"}), 400)
        async with self.client.ws_connect("/ws/dev", origin=self.origin) as ws:
            self.assertEqual(await ws.receive_json(timeout=2), {"state": "idle"})
            self.assertEqual(await publish({"state": "building"}), 200)
            self.assertEqual(await ws.receive_json(timeout=2), {"state": "building"})
            self.assertEqual(await publish(error), 200)
            self.assertEqual(await ws.receive_json(timeout=2), error)
        async with self.client.ws_connect("/ws/dev", origin=self.origin) as ws:
            self.assertEqual(await ws.receive_json(timeout=2), error)
            self.assertEqual(await publish({"state": "idle"}, **{"X-Couchmix-Session": "old"}), 409)
            self.assertEqual(await publish({"state": "idle"}), 200)
            self.assertEqual(await ws.receive_json(timeout=2), {"state": "idle"})
