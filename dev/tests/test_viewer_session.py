"""Viewer launch coordination and compiler feedback, without starting a VM."""
import asyncio
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from test_tool import load_tool

try:
    from aiohttp.test_utils import TestClient, TestServer
except ImportError:
    TestClient = None

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "console"))


class HostViewer(unittest.TestCase):
    def test_reload_poll_and_batched_logs_share_the_build_session(self):
        cli = load_tool()
        cli.dev_modules()
        from viewer_push import DevEvents
        queued = threading.Event()
        sent = threading.Event()
        events, sessions = [], set()

        def post(port, endpoint, payload, session):
            sessions.add(session)
            if endpoint == "/_dev/reload":
                queued.wait(2)
                return {"reload": True}
            events.append(payload)
            if payload.get("lines") == ["line 32"]:
                sent.set()
            return {}

        with DevEvents(5901, post) as viewer:
            viewer.publish({"state": "building"})
            for i in range(33):
                viewer.append_log(f"line {i}")
            queued.set()
            self.assertTrue(sent.wait(3))
            self.assertTrue(viewer.take_reload())
            self.assertFalse(viewer.take_reload())
        self.assertEqual([event["state"] for event in events], ["building", "log", "log", "idle"])
        self.assertEqual(events[1]["lines"], [f"line {i}" for i in range(32)])
        self.assertEqual(len(sessions), 1)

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
        self.rfb_port = server.sockets[0].getsockname()[1]
        self.root = root
        self.client = TestClient(TestServer(application(root, self.rfb_port, root / "sock")))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.origin = str(self.client.make_url("/")).rstrip("/")
        self.headers = {"X-Couchmix-Dev": "1"}

    async def test_open_claim_and_viewer_disconnect(self):
        async def claim():
            return await (await self.client.post("/_dev/open", headers=self.headers)).json()

        async def status():
            return await (await self.client.get("/api/viewer")).json()

        self.assertEqual(await claim(), {"open": True})
        self.assertEqual(await claim(), {"open": False})
        async with self.client.ws_connect("/ws/viewer", origin=self.origin) as tab:
            self.assertTrue((await tab.receive_json())["active"])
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

    async def test_takeover_releases_streams_and_invalidates_previous_token(self):
        from aiohttp import WSServerHandshakeError, WSMsgType
        async with self.client.ws_connect("/ws/viewer", origin=self.origin) as first:
            owner = await first.receive_json()
            self.assertTrue(owner["active"])
            video = await self.client.ws_connect("/ws/video?viewer=" + owner["token"], origin=self.origin)
            async with self.client.ws_connect("/ws/viewer", origin=self.origin) as second:
                self.assertEqual(await second.receive_json(), {"active": False})
                await second.send_json({"takeover": True})
                self.assertEqual(await first.receive_json(timeout=2), {"active": False})
                new = await second.receive_json(timeout=2)
                self.assertTrue(new["active"])
                self.assertNotEqual(new["token"], owner["token"])
                closed = await video.receive(timeout=2)
                self.assertEqual((closed.type, closed.data), (WSMsgType.CLOSE, 1000))
                for stream in ("video", "pads", "audio"):
                    with self.assertRaises(WSServerHandshakeError) as error:
                        await self.client.ws_connect("/ws/" + stream + "?viewer=" + owner["token"], origin=self.origin)
                    self.assertEqual(error.exception.status, 409)
                headers = {"Origin": self.origin, "X-Couchmix-Viewer": owner["token"]}
                res = await self.client.post("/api/home", json={}, headers=headers)
                self.assertEqual(res.status, 409)
                async with self.client.ws_connect("/ws/video?viewer=" + new["token"], origin=self.origin):
                    pass
            restored = await first.receive_json(timeout=2)
            self.assertTrue(restored["active"])
            self.assertNotEqual(restored["token"], owner["token"])

    async def test_reload_from_active_tab_reaches_only_live_host(self):
        host = dict(self.headers, **{"X-Couchmix-Session": "foreground"})
        async with self.client.ws_connect("/ws/viewer", origin=self.origin) as tab:
            controls = {"Origin": self.origin, "X-Couchmix-Viewer": (await tab.receive_json())["token"]}
            self.assertEqual((await self.client.post("/api/reload", headers=controls)).status, 409)
            await self.client.post("/_dev/build", json={"state": "building"}, headers=host)
            async def poll():
                return await (await self.client.post("/_dev/reload", json={}, headers=host)).json()
            # The first build enables the control before the first poll.
            self.assertEqual((await self.client.post("/api/reload", headers=controls)).status, 200)
            stale = dict(self.headers, **{"X-Couchmix-Session": "stale"})
            self.assertEqual((await self.client.post("/_dev/reload", json={}, headers=stale)).status, 409)
            self.assertEqual(await poll(), {"reload": True})
            self.assertEqual(await poll(), {"reload": False})
            import time
            from unittest.mock import Mock
            with patch("viewer_session.time", Mock(monotonic=lambda: time.monotonic() + 6)):
                self.assertEqual((await self.client.post("/api/reload", headers=controls)).status, 409)
            await self.client.post("/_dev/build", json={"state": "idle"}, headers=host)
            self.assertEqual((await self.client.post("/api/reload", headers=controls)).status, 409)

    async def test_host_recovers_after_late_forward_and_guest_restart(self):
        from viewer_server import application
        cli = load_tool()
        cli.dev_modules()
        from viewer_push import DevEvents

        # Start the foreground CLI before its forward is available.
        host = DevEvents(self.client.port, lambda *args: None)
        crash = {"state": "crashed", "message": "Game exited", "building": True}
        host.publish({"state": "building"})
        host.publish(crash)
        host.append_log("game output")
        host.post = cli.viewer_post

        async def verify_recovery(client):
            await asyncio.to_thread(host.exchange)
            origin = str(client.make_url("/")).rstrip("/")
            async with client.ws_connect("/ws/viewer", origin=origin) as tab:
                token = (await tab.receive_json(timeout=2))["token"]
                response = await client.post("/api/reload", headers={"Origin": origin, "X-Couchmix-Viewer": token})
                self.assertEqual(response.status, 200)
                await asyncio.to_thread(host.exchange)
                self.assertTrue(host.take_reload())
            async with client.ws_connect("/ws/dev", origin=origin) as ws:
                self.assertEqual(await ws.receive_json(timeout=2), {"state": "log", "lines": ["game output"]})
                self.assertEqual(await ws.receive_json(timeout=2), crash)

        await verify_recovery(self.client)
        # The same host has already sent all of its events. The replacement
        # guest must request its current diagnostic and recent log history.
        replacement = TestClient(TestServer(application(self.root, self.rfb_port, self.root / "sock")))
        await replacement.start_server()
        self.addAsyncCleanup(replacement.close)
        host.port = replacement.port
        await verify_recovery(replacement)

    async def test_log_retry_is_idempotent_and_reload_toast_is_live_only(self):
        host = dict(self.headers, **{"X-Couchmix-Session": "host"})
        clean = {"state": "reloaded", "duration_s": .4}
        async def post(event):
            self.assertEqual((await self.client.post("/_dev/build", headers=host, json=event)).status, 200)
        await post({"state": "building"})
        async with self.client.ws_connect("/ws/dev", origin=self.origin) as ws:
            self.assertEqual(await ws.receive_json(timeout=2), {"state": "building"})
            await post({"state": "log", "start": 4, "lines": ["line 4", "line 5"]})
            await post({"state": "log", "start": 4, "lines": ["line 4", "line 5"]})
            self.assertEqual(await ws.receive_json(timeout=2), {"state": "log", "lines": ["line 4", "line 5"]})
            await post(clean)
            self.assertEqual(await ws.receive_json(timeout=2), clean)
        async with self.client.ws_connect("/ws/dev", origin=self.origin) as ws:
            self.assertEqual(await ws.receive_json(timeout=2), {"state": "log", "lines": ["line 4", "line 5"]})
            self.assertEqual(await ws.receive_json(timeout=2), {"state": "idle"})

    async def test_log_replay_keeps_latest_lines_and_crash_through_rebuild(self):
        host = dict(self.headers, **{"X-Couchmix-Session": "host"})
        async def post(event):
            return (await self.client.post("/_dev/build", headers=host, json=event)).status
        self.assertEqual(await post({"state": "building"}), 200)
        self.assertEqual(await post({"state": "log", "lines": ["x" * 1025]}), 400)
        self.assertEqual(await post({"state": "log", "lines": ["x"] * 33}), 400)
        crash = {"state": "crashed", "message": "Demo exited with signal 11"}
        self.assertEqual(await post(crash), 200)
        for i in range(0, 224, 32):
            self.assertEqual(await post({"state": "log", "lines": list(map(str, range(i, i + 32)))}), 200)
        self.assertEqual(await post({"state": "building"}), 200)
        async with self.client.ws_connect("/ws/dev", origin=self.origin) as dev:
            lines = []
            while (event := await dev.receive_json(timeout=2))["state"] == "log":
                lines.extend(event["lines"])
            self.assertEqual(lines, list(map(str, range(24, 224))))
            self.assertEqual(event, crash)
            self.assertEqual(await dev.receive_json(timeout=2), {"state": "building"})
            clean = {"state": "reloaded", "duration_s": .4}
            self.assertEqual(await post(clean), 200)
            self.assertEqual(await dev.receive_json(timeout=2), clean)
            new_host = dict(host, **{"X-Couchmix-Session": "next"})
            await self.client.post("/_dev/build", json={"state": "building"}, headers=new_host)
            self.assertEqual(await dev.receive_json(timeout=2), {"state": "history_reset"})
            self.assertEqual(await dev.receive_json(timeout=2), {"state": "building"})
