"""Viewer launch coordination and compiler feedback, without starting a VM."""
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from test_tool import Here, load_tool

try:
    from aiohttp.test_utils import TestClient, TestServer
except ImportError:
    TestClient = None

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "console"))


class HostViewer(unittest.TestCase):
    def test_reload_poll_and_batched_logs_share_the_build_session(self):
        cli = load_tool()
        cli.dev_modules()
        from viewer_events import DevEvents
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
        with patch.object(sys, "platform", "linux"), patch.object(cli, "viewer_post", return_value={"open": False}) as post, \
                patch("webbrowser.open") as browser, patch.object(cli, "mac_tv_window") as mac:
            self.assertTrue(cli.open_viewer("http://127.0.0.1:5933/"))
        post.assert_called_once_with(5933, "/_dev/open?focus=1", {})
        browser.assert_not_called()
        mac.assert_not_called()

    def test_mac_open_raises_existing_tv_process_without_opening_a_second_window(self):
        cli = load_tool()
        url = "http://127.0.0.1:5995/"
        with patch.object(sys, "platform", "darwin"), \
                patch.object(cli, "viewer_post", return_value={"open": False, "connected": True}), \
                patch("os.readlink", return_value="my-mac-5432"), patch("subprocess.run") as activate, \
                patch("subprocess.Popen") as launch, patch("webbrowser.open") as browser:
            self.assertTrue(cli.open_viewer(url))
            self.assertEqual(activate.call_args.args[0][0], "/usr/bin/osascript")
            self.assertEqual(activate.call_args.args[0][-3:], ["5432", url, "1"])
            self.assertEqual(activate.call_args.kwargs["stdin"], subprocess.DEVNULL)
            launch.assert_not_called()
            browser.assert_not_called()

    def test_mac_app_launch_and_default_fallback(self):
        cli = load_tool()
        url = "http://127.0.0.1:5995/"
        with patch.object(sys, "platform", "darwin"), patch.object(cli, "viewer_post"), \
                patch("os.access", side_effect=lambda path, mode: path.endswith("/Brave Browser")), \
                patch("subprocess.Popen") as launch, patch("webbrowser.open", return_value=True) as browser:
            self.assertTrue(cli.open_viewer(url))
            self.assertEqual(launch.call_args.args[0], [
                "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
                "--user-data-dir=" + str(Path.home() / "Library/Caches/couchmix/tv-profile"),
                "--app=" + url, "--window-size=1280,720", "--no-first-run", "--no-default-browser-check",
                "--autoplay-policy=no-user-gesture-required"])
            browser.assert_not_called()
            launch.side_effect = OSError()
            self.assertTrue(cli.open_viewer(url))
            browser.assert_called_once_with(url, new=0, autoraise=True)

    def test_viewer_rejects_bad_event(self):
        from unittest.mock import Mock
        cli = load_tool()
        client = Mock()
        client.getresponse.return_value.status = 400
        event = {"state": "crashed", "message": "", "editor_url": "vscode://file/game.c:1"}
        with patch("http.client.HTTPConnection", return_value=client):
            self.assertIsNone(cli.viewer_post(5901, "/_dev/build", event, "session", host_key="a" * 64))
        client.request.assert_called_once()

    def test_error_and_crash_link_only_existing_project_sources(self):
        cli = load_tool()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "game #1.c"
            source.touch()
            with patch.dict("os.environ", {"TERM_PROGRAM": "cursor"}):
                error = cli.build_diagnostic(f"{source}:12: error: expected expression", directory)
                trace = cli.crash_diagnostic([{"file": str(source), "line": 12, "function": "main"}], directory)
            self.assertEqual(trace["editor_url"], error["editor_url"])
            self.assertTrue(trace["editor_url"].startswith("cursor://file/"))
            self.assertTrue(trace["editor_url"].endswith("game%20%231.c:12"))
            self.assertEqual(trace["snippet"], "game #1.c:12 in main")
            self.assertNotIn("editor_url", cli.source_location(__file__, 1, root))
            self.assertNotIn("editor_url", cli.source_location("missing.c", 1, root))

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
        from viewer_server import application, KEYS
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
        self.key_file = root / ".viewer-keys"
        app = application(root, self.rfb_port, root / "sock", key_file=self.key_file)
        self.keys = app[KEYS]
        self.protocols = ("couchmix", self.keys["browser"])
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.origin = str(self.client.make_url("/")).rstrip("/")
        self.headers = {"X-Couchmix-Host": self.keys["host"]}

    @unittest.skipUnless(os.name == "posix", "uses local guest Python transport")
    async def test_guest_agent_relays_remote_dev_session_to_its_own_viewer(self):
        cli = load_tool()
        cli.dev_modules()
        port = self.client.port

        class Guest(Here, cli.Console):
            def python(self, script, *args):
                # Redirect the guest's fixed loopback endpoint to this isolated viewer.
                fixture = f"""import http.client
connect = http.client.HTTPConnection
def viewer_connection(host, port, *, timeout):
    assert (host, port) == ("127.0.0.1", 5901)
    return connect(host, {port}, timeout=timeout)
http.client.HTTPConnection = viewer_connection
"""
                return super().python(fixture + script, *args)

        target = Guest(str(self.root))
        with closing(cli.Agent(target)) as agent:
            self.assertFalse(agent.hello["viewer"])
            key_file = self.root / "couchmix/.viewer-keys"
            key_file.parent.mkdir()
            key_file.write_bytes(self.key_file.read_bytes())
            agent.hello = agent.op("hello")
            self.assertTrue(agent.hello["viewer"])
            events = cli.dev_events(agent, target, None, {})
            agent.poll_keys = lambda: self.fail("viewer polled the user's keyboard")
            async def post(endpoint, payload, session=None):
                return await asyncio.to_thread(events.post, events.transport, endpoint, payload,
                                               session or events.session)
            for invalid in ({"endpoint": "/api/stats"}, {"payload": "x"}, {"session": ""}, {"session": "x" * 129}):
                fields = dict(endpoint="/_dev/build", payload={}, session="test")
                fields.update(invalid)
                with self.assertRaisesRegex(cli.Fail, "invalid viewer event"):
                    await asyncio.to_thread(agent.op, "viewer_post", interactive=False, **fields)
            self.assertEqual(await post("/_dev/build", {"state": "building"}), {})
            self.assertIsNone(await post("/_dev/reload", {}, "another-session"))
            # Replace the viewer's key during a live session. The next request
            # must retry with the current key without returning it to the host.
            self.keys["host"] = "a" * 64
            key_file.write_text(json.dumps(self.keys))
            error = {"state": "build_error", "message": "bad expression", "file": "src/game.c",
                     "line": 42, "editor_url": "vscode://file/home/dev/src/game.c:42"}
            await asyncio.to_thread(events.publish, error)
            self.assertFalse(events.dirty)
            crash = dict(error, state="crashed", message="segmentation fault")
            agent.p.kill()
            agent.reader.join(2)
            self.assertTrue(agent.closed)
            await asyncio.to_thread(events.publish, crash)
            self.assertTrue(events.dirty)
            events.append_log("from game")
            agent.poll_keys = None
            agent.ensure()
            await asyncio.to_thread(events.exchange)
            self.assertFalse(events.dirty)
            async with self.client.ws_connect("/ws/dev", origin=self.origin, protocols=self.protocols) as ws:
                self.assertEqual(await ws.receive_json(timeout=2), {"state": "log", "lines": ["from game"]})
                self.assertEqual(await ws.receive_json(timeout=2), {k: v for k, v in crash.items() if k != "editor_url"})
                await asyncio.to_thread(events.publish, error)
                self.assertEqual(await ws.receive_json(timeout=2), {k: v for k, v in error.items() if k != "editor_url"})
                async with self.client.ws_connect("/ws/viewer", origin=self.origin, protocols=self.protocols) as tab:
                    token = (await tab.receive_json())["token"]
                    response = await self.client.post("/api/reload", headers={"Origin": self.origin,
                                                                              "X-Couchmix-Viewer": token})
                    self.assertEqual(response.status, 200)
                    await asyncio.to_thread(events.exchange)
                    self.assertTrue(events.take_reload())
                success = {"state": "reloaded", "duration_s": .45}
                await asyncio.to_thread(events.publish, success)
                self.assertEqual(await ws.receive_json(timeout=2), success)
                await asyncio.to_thread(events.__exit__, None, None, None)
                self.assertEqual(await ws.receive_json(timeout=2), {"state": "idle"})
            await self.client.close()
            self.assertIsNone(await post("/_dev/reload", {}))
            self.assertFalse(agent.closed)

    async def test_open_claim_and_viewer_disconnect(self):
        async def claim():
            return await (await self.client.post("/_dev/open", headers=self.headers)).json()

        async def status():
            return await (await self.client.get("/api/viewer", headers={"X-Couchmix-Access": self.keys["browser"]})).json()

        self.assertEqual(await claim(), {"open": True})
        self.assertEqual(await claim(), {"open": False})
        async with self.client.ws_connect("/ws/viewer", origin=self.origin, protocols=self.protocols) as tab:
            self.assertTrue((await tab.receive_json())["active"])
            self.assertEqual(await status(), {"connected": True})
            self.assertEqual(await claim(), {"open": False})
            with self.assertRaises(asyncio.TimeoutError):
                await tab.receive_json(timeout=.05)
            await self.client.post("/_dev/open?focus=1", headers=self.headers)
            focused = await tab.receive_json(timeout=2)
            self.assertTrue(focused["focus"] and focused["active"] and focused["token"])
        for _ in range(100):
            if not (await status())["connected"]:
                break
            await asyncio.sleep(.01)
        self.assertEqual(await status(), {"connected": False})
        self.assertEqual(await claim(), {"open": True})

    async def test_active_marker_tracks_connected_tabs(self):
        from viewer_server import application
        active_file = self.root / "viewer" / "connected"
        active_file.parent.mkdir(parents=True)
        active_file.touch()  # Stale marker from an earlier crash must clear on startup.
        app = application(self.root, self.rfb_port, self.root / "sock", key_file=self.key_file, active_file=active_file)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        origin = f"http://{client.host}:{client.port}"
        self.assertFalse(active_file.exists())
        async with client.ws_connect("/ws/viewer", origin=origin, protocols=self.protocols) as first:
            self.assertTrue((await first.receive_json())["active"])
            self.assertTrue(active_file.exists())
            async with client.ws_connect("/ws/viewer", origin=origin, protocols=self.protocols) as second:
                self.assertFalse((await second.receive_json())["active"])
                self.assertTrue(active_file.exists())
            self.assertTrue(active_file.exists())
        for _ in range(100):
            if not active_file.exists():
                break
            await asyncio.sleep(.01)
        self.assertFalse(active_file.exists())

    async def test_host_and_browser_have_separate_authority(self):
        from aiohttp import WSServerHandshakeError
        for key in (None, self.keys["host"]):
            with self.assertRaises(WSServerHandshakeError):
                await self.client.ws_connect("/ws/viewer", origin=self.origin,
                                             protocols=("couchmix", key) if key else ())
        for headers in ({"X-Couchmix-Dev": "1"}, {"X-Couchmix-Host": self.keys["browser"]}):
            self.assertEqual((await self.client.post("/_dev/open", headers=headers)).status, 401)

    async def test_browser_launch_ticket_is_single_use(self):
        response = await self.client.post("/_dev/open?launch=1", headers=self.headers)
        ticket = (await response.json())["launch"]
        headers = {"X-Couchmix-Launch": ticket, "Origin": self.origin}
        response = await self.client.post("/api/login", headers=headers)
        self.assertEqual(await response.json(), {"access": self.keys["browser"]})
        self.assertEqual((await self.client.post("/api/login", headers=headers)).status, 403)

    async def test_active_tab_resumes_before_standby_promotion(self):
        tab = await self.client.ws_connect("/ws/viewer", origin=self.origin, protocols=self.protocols)
        first = await tab.receive_json()
        async with self.client.ws_connect("/ws/viewer", origin=self.origin, protocols=self.protocols) as standby:
            self.assertFalse((await standby.receive_json())["active"])
            await tab.close()
            path = "/ws/viewer?resume=" + first["resume"]
            async with self.client.ws_connect(path, origin=self.origin, protocols=self.protocols) as refreshed:
                restored = await refreshed.receive_json(timeout=1)
                self.assertTrue(restored["active"])
                self.assertNotEqual(restored["token"], first["token"])
                self.assertNotEqual(restored["resume"], first["resume"])

    async def test_guest_restart_restores_owner_after_background_tab_arrives(self):
        from viewer_server import application
        async with self.client.ws_connect("/ws/viewer", origin=self.origin, protocols=self.protocols) as tab:
            resume = (await tab.receive_json())["resume"]
            async with self.client.ws_connect("/ws/viewer?resume=" + resume, origin=self.origin,
                                              protocols=self.protocols) as duplicate:
                self.assertFalse((await duplicate.receive_json())["active"])
        app = application(self.root, self.rfb_port, self.root / "sock", key_file=self.key_file)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        origin = str(client.make_url("/")).rstrip("/")
        async with client.ws_connect("/ws/viewer", origin=origin, protocols=self.protocols) as background:
            self.assertFalse((await background.receive_json())["active"])
            self.assertTrue((await background.receive_json(timeout=4))["active"])
            async with client.ws_connect("/ws/viewer?resume=" + resume, origin=origin,
                                         protocols=self.protocols) as owner:
                self.assertTrue((await owner.receive_json(timeout=1))["active"])
                self.assertFalse((await background.receive_json(timeout=1))["active"])

    async def test_publish_replay_and_close(self):
        headers = dict(self.headers, **{"X-Couchmix-Session": "session"})
        error = {"state": "build_error", "message": "syntax error", "line": 7, "file": "game.c"}
        async def publish(event, **extra_headers):
            return (await self.client.post("/_dev/build", json=event, headers=dict(headers, **extra_headers))).status

        self.assertEqual(await publish(error, Origin=self.origin), 403)
        self.assertEqual(await publish({"state": "bogus"}), 400)
        async with self.client.ws_connect("/ws/dev", origin=self.origin, protocols=self.protocols) as ws:
            self.assertEqual(await ws.receive_json(timeout=2), {"state": "idle"})
            self.assertEqual(await publish({"state": "building"}), 200)
            self.assertEqual(await ws.receive_json(timeout=2), {"state": "building"})
            self.assertEqual(await publish(error), 200)
            self.assertEqual(await ws.receive_json(timeout=2), error)
        async with self.client.ws_connect("/ws/dev", origin=self.origin, protocols=self.protocols) as ws:
            self.assertEqual(await ws.receive_json(timeout=2), error)
            self.assertEqual(await publish({"state": "idle"}, **{"X-Couchmix-Session": "old"}), 409)
            self.assertEqual(await publish({"state": "idle"}), 200)
            self.assertEqual(await ws.receive_json(timeout=2), {"state": "idle"})

    async def test_takeover_releases_streams_and_invalidates_previous_token(self):
        from aiohttp import WSServerHandshakeError, WSMsgType
        async with self.client.ws_connect("/ws/viewer", origin=self.origin, protocols=self.protocols) as first:
            owner = await first.receive_json()
            self.assertTrue(owner["active"])
            video = await self.client.ws_connect("/ws/video?viewer=" + owner["token"], origin=self.origin)
            async with self.client.ws_connect("/ws/viewer", origin=self.origin, protocols=self.protocols) as second:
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
            restored = await first.receive_json(timeout=4)
            self.assertTrue(restored["active"])
            self.assertNotEqual(restored["token"], owner["token"])

    async def test_reload_from_active_tab_reaches_only_live_host(self):
        host = dict(self.headers, **{"X-Couchmix-Session": "foreground"})
        async with self.client.ws_connect("/ws/viewer", origin=self.origin, protocols=self.protocols) as tab:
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
        from viewer_server import application, KEYS
        cli = load_tool()
        cli.dev_modules()
        from viewer_events import DevEvents

        # Start the foreground CLI before its forward is available.
        host = DevEvents(self.client.port, lambda *args: None)
        crash = {"state": "crashed", "message": "Game exited", "building": True}
        host.publish({"state": "building"})
        host.publish(crash)
        host.append_log("game output")
        from functools import partial
        host.post = partial(cli.viewer_post, host_key=self.keys["host"])

        async def verify_recovery(client):
            await asyncio.to_thread(host.exchange)
            origin = str(client.make_url("/")).rstrip("/")
            async with client.ws_connect("/ws/viewer", origin=origin, protocols=self.protocols) as tab:
                owner = await tab.receive_json(timeout=2)
                if not owner["active"]:
                    await tab.send_json({"takeover": True})
                    owner = await tab.receive_json(timeout=2)
                token = owner["token"]
                response = await client.post("/api/reload", headers={"Origin": origin, "X-Couchmix-Viewer": token})
                self.assertEqual(response.status, 200)
                await asyncio.to_thread(host.exchange)
                self.assertTrue(host.take_reload())
            async with client.ws_connect("/ws/dev", origin=origin, protocols=self.protocols) as ws:
                self.assertEqual(await ws.receive_json(timeout=2), {"state": "log", "lines": ["game output"]})
                self.assertEqual(await ws.receive_json(timeout=2), crash)

        await verify_recovery(self.client)
        # The same host has already sent all of its events. The replacement
        # guest must request its current diagnostic and recent log history.
        replacement = TestClient(TestServer(application(self.root, self.rfb_port, self.root / "sock", key_file=self.key_file)))
        await replacement.start_server()
        self.addAsyncCleanup(replacement.close)
        host.transport = replacement.port
        await verify_recovery(replacement)

    async def test_log_retry_is_idempotent_and_reload_toast_is_live_only(self):
        host = dict(self.headers, **{"X-Couchmix-Session": "host"})
        clean = {"state": "reloaded", "duration_s": .4}
        async def post(event):
            self.assertEqual((await self.client.post("/_dev/build", headers=host, json=event)).status, 200)
        await post({"state": "building"})
        async with self.client.ws_connect("/ws/dev", origin=self.origin, protocols=self.protocols) as ws:
            self.assertEqual(await ws.receive_json(timeout=2), {"state": "building"})
            await post({"state": "log", "start": 4, "lines": ["line 4", "line 5"]})
            await post({"state": "log", "start": 4, "lines": ["line 4", "line 5"]})
            self.assertEqual(await ws.receive_json(timeout=2), {"state": "log", "lines": ["line 4", "line 5"]})
            await post(clean)
            self.assertEqual(await ws.receive_json(timeout=2), clean)
        async with self.client.ws_connect("/ws/dev", origin=self.origin, protocols=self.protocols) as ws:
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
        async with self.client.ws_connect("/ws/dev", origin=self.origin, protocols=self.protocols) as dev:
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
