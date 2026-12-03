"""Exercise guest TV controls through HTTP and the real local CLI agent."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

try:
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
except ImportError:
    TestClient = None

DEV = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEV / "console"))


@unittest.skipUnless(TestClient and os.name == "posix", "requires guest aiohttp and Unix sockets")
class ViewerControls(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from viewer_controls import register

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = self.root = Path(tmp.name)
        self.state = {"ok": True, "state": "running", "pid": os.getpid(),
                      "cart": "demo.cmx", "game": None, "launch_id": "current"}
        self.commands = []

        async def supervisor(reader, writer):
            try:
                while line := await reader.readline():
                    msg = json.loads(line)
                    cmd = msg["cmd"]
                    self.commands.append(msg)
                    if cmd == "status":
                        result = self.state
                    elif cmd == "home":
                        result = {"ok": self.state["state"] == "running"}
                    elif cmd == "resume":
                        result = {"ok": self.state["state"] == "paused"}
                    elif cmd == "reset_dev_save":
                        writer.write(b'{"event":"dev_save_reset","launch_id":"earlier","ok":false}\n')
                        writer.write(b'{"event":"dev_save_reset","launch_id":"current","ok":true,"had_save":true}\n')
                        result = {"ok": True, "within_s": 5}
                    else:
                        result = {"ok": False}
                    writer.write((json.dumps(dict(result, reply_to=cmd)) + "\n").encode())
                    await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        socket = root / "couchmix.sock"
        self.sup = await asyncio.start_unix_server(supervisor, path=socket)
        self.addAsyncCleanup(self.stop_supervisor)

        path = root / "wlr-randr"
        path.write_text("""#!/usr/bin/env python3
import json, pathlib, sys
path = pathlib.Path(__file__).with_name("display.json")
if sys.argv[1:] == ["--json"]:
    print(path.read_text())
else:
    assert sys.argv[1:4] == ["--output", "HEADLESS-1", "--custom-mode"]
    assert sys.argv[5] == "--scale" and len(sys.argv) == 7
    w, h = map(int, sys.argv[4].split("@")[0].split("x"))
    output = {"name": "HEADLESS-1", "enabled": True, "scale": int(sys.argv[6]),
              "modes": [{"current": True, "width": w, "height": h}]}
    path.write_text(json.dumps([output]))
""")
        path.chmod(0o755)
        from test_tool import png_bytes
        self.png = png_bytes()
        (root / "frame.png").write_bytes(self.png)
        path = root / "grim"
        path.write_text("""#!/usr/bin/env python3
import pathlib,sys
assert sys.argv[1:] == ["-t", "png", "-"]
sys.stdout.buffer.write(pathlib.Path(__file__).with_name("frame.png").read_bytes())
""")
        path.chmod(0o755)
        env = mock.patch.dict(os.environ, HOME=str(root), XDG_RUNTIME_DIR=str(root),
                              COUCHMIX_SOCKET=str(socket), PATH=str(root) + os.pathsep + os.environ["PATH"])
        env.start()
        self.addCleanup(env.stop)
        app = web.Application()
        register(app, DEV / "couchmix-dev")
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.origin = str(self.client.make_url("/")).rstrip("/")

    async def stop_supervisor(self):
        self.sup.close()
        await self.sup.wait_closed()

    async def post(self, path, **params):
        return await self.client.post("/api/" + path, json=params, headers={"Origin": self.origin})

    async def test_authority_and_control_input(self):
        for origin in (None, "null", "http://foreign.example"):
            for route in ("home", "reset-save", "display"):
                response = await self.client.post("/api/" + route, json={},
                                                  headers={"Origin": origin} if origin else {})
                self.assertEqual(response.status, 403)
        for route, params in (("home", {"cmd": "quit"}), ("reset-save", {"cart": "other.cmx"}),
                              ("display", {"mode": "4k --output HDMI-A-1"}), ("display", {"mode": []})):
            self.assertEqual((await self.post(route, **params)).status, 400)
        broken = await self.client.post("/api/display", data=b'{', headers={
            "Origin": self.origin, "Content-Type": "application/json"})
        self.assertEqual(broken.status, 400)
        self.assertEqual(self.commands, [])

    async def test_home_and_dev_save_reset(self):
        self.assertEqual((await self.post("home")).status, 200)
        reply = await self.post("reset-save")
        self.assertEqual(await reply.json(), {"ok": True, "had_save": True})
        self.assertEqual(self.commands[-1], {"cmd": "reset_dev_save", "launch_id": "current"})
        self.state.update(state="paused", game="library-id")
        self.assertEqual((await self.post("home")).status, 200)
        self.assertEqual(self.commands[-1]["cmd"], "resume")
        self.assertEqual((await self.post("reset-save")).status, 409)
        self.assertEqual(self.commands[-1]["cmd"], "status")
        self.state.update(state="idle", game=None)
        self.assertEqual((await self.post("reset-save")).status, 409)
        self.assertEqual((await self.post("home")).status, 409)

    async def test_stats_remain_available_before_the_first_launcher_frame(self):
        self.assertEqual((await self.client.get("/api/stats?ready=1")).status, 503)
        self.assertEqual(self.commands, [])
        response = await self.client.get("/api/stats")
        self.assertEqual((await response.json())["state"], "running")
        self.assertFalse(self.commands[-1]["retain_sim"])
        (self.root / "launcher-mapped").touch()
        response = await self.client.get("/api/stats?ready=1")
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())["state"], "running")
        self.assertFalse(self.commands[-1]["retain_sim"])
        headers = {"X-Couchmix-Dev": "1"}
        response = await self.client.get("/api/stats?ready=1", headers={**headers, "Origin": self.origin})
        self.assertFalse(self.commands[-1]["retain_sim"])
        response = await self.client.get("/api/stats?ready=1", headers=headers)
        self.assertTrue(self.commands[-1]["retain_sim"])

    async def test_display_and_live_stats(self):
        runs = self.root / "couchmix/results/runs"
        runs.mkdir(parents=True)
        for mode, size, scale in (("4k", "3840x2160", 2), ("1080p", "1920x1080", 1)):
            result = await self.post("display", mode=mode)
            self.assertEqual(await result.json(), {"ok": True, "mode": size, "scale": scale})
            now = int(time.monotonic() * 1e6)
            (runs / "0001-demo.frames").write_text(f"1 {now - 20000}\n2 {now}\n")
            response = await self.client.get("/api/stats")
            self.assertEqual(response.status, 200)
            stats = await response.json()
            self.assertEqual((stats["state"], stats["screen"]), ("running", {"mode": size, "scale": scale}))
            self.assertAlmostEqual(stats["fps"], 50, places=4)
            self.assertAlmostEqual(stats["p99_ms"], 20, places=4)
            self.assertGreater(stats["memory"]["current"], 0)

    async def test_png_capture_and_failure(self):
        image = await self.client.get("/api/screenshot")
        self.assertEqual((image.content_type, await image.read()), ("image/png", self.png))
        self.assertEqual(image.headers["Cross-Origin-Resource-Policy"], "same-origin")
        (self.root / "frame.png").write_bytes(self.png[:-1])
        failure = await self.client.get("/api/screenshot")
        self.assertEqual(failure.status, 503)
        self.assertEqual(failure.content_type, "application/json")

    async def test_capture_requires_local_origin_and_one_free_slot(self):
        started, finish = threading.Event(), threading.Event()

        def slow_capture():
            started.set()
            finish.wait(timeout=3)
            return self.png

        with mock.patch("viewer_controls.Controls.screenshot", side_effect=slow_capture) as capture:
            for headers in ({"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"},
                            {"Origin": "http://foreign.example"}):
                self.assertEqual((await self.client.get("/api/screenshot", headers=headers)).status, 403)
            capture.assert_not_called()
            task = asyncio.create_task(self.client.get("/api/screenshot"))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                busy = await self.client.get("/api/screenshot")
                self.assertEqual(busy.status, 429)
                self.assertEqual(await busy.json(), {"error": "Another capture is in progress."})
            finally:
                finish.set()
            self.assertEqual((await task).status, 200)
            capture.assert_called_once()

    async def test_repeated_metrics_share_display_query_and_run_in_process(self):
        with mock.patch("viewer_controls.screen", return_value={"mode": "1920x1080"}) as query, \
                mock.patch("subprocess.Popen", side_effect=AssertionError("unexpected process")):
            for _ in range(3):
                self.assertEqual((await self.client.get("/api/stats")).status, 200)
            query.assert_called_once()
