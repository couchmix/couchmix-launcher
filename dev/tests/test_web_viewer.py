"""Exercise the guest viewer without a VM. Browser coverage uses an installed noVNC tree."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

try:
    from aiohttp import WSMsgType, WSServerHandshakeError
    from aiohttp.test_utils import TestClient, TestServer
except ImportError:
    TestClient = None

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "console"))


@unittest.skipUnless(TestClient, "requires the guest's aiohttp package")
class Viewer(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from viewer_server import application, KEYS
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.novnc = Path(os.environ.get("COUCHMIX_TEST_NOVNC", root))
        for name in ("core", "vendor"):
            (root / name).mkdir()
        self.reports = asyncio.Queue()

        self.input_clients = asyncio.Queue()
        async def input_client(reader, writer):
            self.input_clients.put_nowait(writer)
            try:
                while line := await reader.readline():
                    self.reports.put_nowait(json.loads(line))
            finally:
                self.reports.put_nowait(None)
                writer.close()
                await writer.wait_closed()

        self.sock = root / "input.sock"
        server = await asyncio.start_unix_server(input_client, path=self.sock)
        self.addAsyncCleanup(server.wait_closed)
        self.addCleanup(server.close)
        self.rfb_client = asyncio.Queue()

        async def display(reader, writer):
            self.rfb_client.put_nowait((reader, writer))

        rfb = await asyncio.start_server(display, "127.0.0.1", 0)
        self.addAsyncCleanup(rfb.wait_closed)
        self.addCleanup(rfb.close)

        async def close_unused_displays():
            # Takeover and automatic promotion can open additional RFB peers
            # after the one-frame fixture has completed its handshake.
            while not self.rfb_client.empty():
                _, writer = self.rfb_client.get_nowait()
                writer.close()
                await writer.wait_closed()

        self.addAsyncCleanup(close_unused_displays)
        app = application(self.novnc, rfb.sockets[0].getsockname()[1], self.sock, key_file=root / ".viewer-keys")
        self.keys = app[KEYS]
        self.protocols = ("couchmix", self.keys["browser"])
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.origin = str(self.client.make_url("/")).rstrip("/")

    async def own_viewer(self):
        tab = await self.client.ws_connect("/ws/viewer", origin=self.origin, protocols=self.protocols)
        self.addAsyncCleanup(tab.close)
        return (await tab.receive_json())["token"]

    async def test_binary_display_bridge(self):
        async with self.client.ws_connect("/ws/video?viewer=" + await self.own_viewer(), origin=self.origin, protocols=["binary"]) as ws:
            reader, writer = await asyncio.wait_for(self.rfb_client.get(), 2)
            data = bytes(range(256))
            writer.write(data)
            self.assertEqual(await ws.receive_bytes(timeout=2), data)
            await ws.send_bytes(data[::-1])
            self.assertEqual(await asyncio.wait_for(reader.readexactly(256), 2), data[::-1])
            writer.close()
            await writer.wait_closed()

    async def test_viewer_fonts(self):
        import viewer_server
        root = self.sock.parent
        with patch.object(Path, "home", return_value=root):
            for weight in ("SemiBold", "Bold"):
                name = f"Figtree-{weight}.ttf"
                response = await self.client.get("/fonts/" + name)
                self.assertEqual(response.status, 200)
                self.assertEqual(await response.read(), (viewer_server.WEB.parents[2] / "launcher/fonts" / name).read_bytes())
            with patch.object(viewer_server, "WEB", root / "dev/console/viewer"):
                self.assertEqual((await self.client.get("/fonts/Figtree-Bold.ttf")).status, 404)
                font = root / "couchmix-launcher/fonts/Figtree-Bold.ttf"
                font.parent.mkdir(parents=True)
                font.write_bytes(b"guest font")
                self.assertEqual(await (await self.client.get("/fonts/Figtree-Bold.ttf")).read(), b"guest font")

    async def test_origin_and_input_ownership(self):
        for origin in ("http://example.org", None):
            with self.assertRaises(WSServerHandshakeError):
                await self.client.ws_connect("/ws/pads", origin=origin)
        async with self.client.ws_connect("/ws/pads?viewer=" + await self.own_viewer(), origin=self.origin) as ws:
            await ws.send_json({"pad": 2, "op": "state", "buttons": ["guide"]})
            self.assertEqual(await asyncio.wait_for(self.reports.get(), 2),
                             {"cmd":"dev_input","pad":2,"op":"state","buttons":["guide"]})
            await ws.send_json({"cmd":"quit"})
            await ws.receive(timeout=2)
        self.assertIsNone(await asyncio.wait_for(self.reports.get(), 2))

    async def test_pads_recovers_after_invalid_guest_events(self):
        url = "/ws/pads?viewer=" + await self.own_viewer()
        async with self.client.ws_connect(url, origin=self.origin) as pad:
            writer = await asyncio.wait_for(self.input_clients.get(), 2)
            writer.write(b"[" * 1100 + b"]" * 1100 + b"\n")
            writer.write(b"x" * 100000)
            await writer.drain()
            writer.write(b'y' * 100000 + b'\n{"reply_to":"dev_input","error":"slot busy"}\n')
            await writer.drain()
            self.assertEqual(await pad.receive_json(timeout=2), {"error": "slot busy"})
            await pad.send_str("[" * 1200 + "]" * 1200)
            self.assertEqual((await pad.receive(timeout=2)).data, 1007)

    async def test_takeover_releases_pressed_pad_before_next_owner(self):
        first = await self.own_viewer()
        async with self.client.ws_connect("/ws/pads?viewer=" + first, origin=self.origin) as pad:
            await pad.send_json({"pad": 1, "op": "state", "buttons": ["a"]})
            self.assertEqual((await asyncio.wait_for(self.reports.get(), 2))["buttons"], ["a"])
            async with self.client.ws_connect("/ws/viewer", origin=self.origin, protocols=self.protocols) as tab:
                self.assertEqual(await tab.receive_json(), {"active": False})
                await tab.send_json({"takeover": True})
                second = (await tab.receive_json(timeout=2))["token"]
                self.assertIsNone(await asyncio.wait_for(self.reports.get(), 2))
                closed = await pad.receive(timeout=2)
                self.assertEqual((closed.type, closed.data), (WSMsgType.CLOSE, 1000))
                async with self.client.ws_connect("/ws/pads?viewer=" + second, origin=self.origin) as replacement:
                    await replacement.send_json({"pad": 1, "op": "state", "buttons": ["start"]})
                    self.assertEqual((await asyncio.wait_for(self.reports.get(), 2))["buttons"], ["start"])

    async def test_takeover_notifies_previous_tab_during_audio_cleanup(self):
        import viewer_audio
        stopping, release = asyncio.Event(), asyncio.Event()
        stop_capture = viewer_audio._stop_capture

        async def delayed_stop(proc):
            stopping.set()
            try:
                await release.wait()
            finally:
                await stop_capture(proc)

        producer = (sys.executable, "-c", "import time; time.sleep(60)")
        with patch.object(viewer_audio, "CAPTURE", producer), patch.object(viewer_audio, "_stop_capture", delayed_stop):
            async with self.client.ws_connect("/ws/viewer", origin=self.origin, protocols=self.protocols) as first:
                owner = (await first.receive_json(timeout=2))["token"]
                async with self.client.ws_connect("/ws/audio?viewer=" + owner, origin=self.origin) as audio, \
                        self.client.ws_connect("/ws/viewer", origin=self.origin, protocols=self.protocols) as second:
                    self.assertEqual(await second.receive_json(timeout=2), {"active": False})
                    await second.send_json({"takeover": True})
                    try:
                        await asyncio.wait_for(stopping.wait(), 2)
                        self.assertEqual(await first.receive_json(timeout=2), {"active": False})
                    finally:
                        release.set()
                    self.assertTrue((await second.receive_json(timeout=2))["active"])
                    closed = await audio.receive(timeout=2)
                    self.assertEqual((closed.type, closed.data), (WSMsgType.CLOSE, 1000))

    @unittest.skipUnless(os.environ.get("COUCHMIX_TEST_NOVNC"), "requires noVNC and Chromium")
    async def test_app_window_starts_keyboard_and_audio_without_gesture(self):
        from playwright.async_api import async_playwright
        import viewer_audio

        # Supply deterministic PCM to the TV without booting a console.
        producer = ("import sys,time; sys.stdout.buffer.write(bytes(1920));"
                    "sys.stdout.buffer.flush(); time.sleep(60)")
        async with async_playwright() as p:
            browser = await p.chromium.launch(executable_path=os.getenv("COUCHMIX_TEST_CHROMIUM"),
                                              args=["--autoplay-policy=no-user-gesture-required"])
            try:
                page = await browser.new_page()
                await page.add_init_script("""
                    const start = AudioBufferSourceNode.prototype.start;
                    AudioBufferSourceNode.prototype.start = function (...args) {
                        window.audioStarted = true;
                        window.playedWithoutGesture = !navigator.userActivation.hasBeenActive;
                        return start.apply(this, args);
                    };
                """)
                with patch.object(viewer_audio, "CAPTURE", [sys.executable, "-c", producer]):
                    launched = await self.client.post("/_dev/open?launch=1",
                                                      headers={"X-Couchmix-Host": self.keys["host"]})
                    await page.goto(self.origin + "/#launch=" + (await launched.json())["launch"])
                    state = await asyncio.wait_for(self.reports.get(), 3)
                    self.assertEqual((state["pad"], state["buttons"]), (1, []))
                    await page.wait_for_function("window.audioStarted === true", timeout=3000)
                    self.assertTrue(await page.evaluate("window.playedWithoutGesture"))
                    await page.locator("#audio").click()
                    await page.reload()
                    await page.wait_for_function("document.querySelector('#keyboard').getAttribute('aria-pressed') === 'true'")
                    self.assertEqual(await page.locator("#audio").get_attribute("aria-label"), "Unmute audio")
                    self.assertFalse(await page.evaluate("!!window.audioStarted"))
            finally:
                await browser.close()

    @unittest.skipUnless(os.environ.get("COUCHMIX_TEST_NOVNC"), "requires noVNC and Chromium")
    async def test_browser_displays_rfb_frame_and_routes_controller(self):
        from playwright.async_api import async_playwright
        import struct
        video_ready = asyncio.Event()
        async def send_frame():
            r, w = await self.rfb_client.get()
            try:
                await video_ready.wait()
                w.write(b"RFB 003.008\n")
                self.assertEqual(await r.readexactly(12), b"RFB 003.008\n")
                w.write(b"\x01\x01")
                self.assertEqual(await r.readexactly(1), b"\x01")
                w.write(bytes(4))
                await r.readexactly(1)
                fmt = struct.pack(">BBBBHHHBBB3x",32,24,0,1,255,255,255,0,8,16)
                w.write(struct.pack(">HH",16,9) + fmt + struct.pack(">I",2) + b"TV")
                while True:
                    kind = await r.readexactly(1)
                    if kind == b"\x00":
                        await r.readexactly(19)
                    elif kind == b"\x02":
                        n = int.from_bytes((await r.readexactly(3))[1:],"big")
                        await r.readexactly(n * 4)
                    elif kind == b"\x03":
                        await r.readexactly(9)
                        w.write(struct.pack(">BBHHHHHi",0,0,1,0,0,16,9,0) + bytes([41,77,19,0])*144)
                        await w.drain()
                        await r.read()
                        return
                    else:
                        self.fail(f"unexpected RFB message {kind!r}")
            finally:
                w.close()
                await w.wait_closed()

        fixture = asyncio.create_task(send_frame())
        async with async_playwright() as p:
            browser = await p.chromium.launch(executable_path=os.getenv("COUCHMIX_TEST_CHROMIUM"))
            try:
                context = await browser.new_context(permissions=["clipboard-read", "clipboard-write"])
                page = await context.new_page()
                await page.add_init_script("""window.fixturePads = [{index:0, mapping:'standard', buttons:[], axes:[]}];
                    Object.defineProperty(navigator, 'getGamepads', {value: () => window.fixturePads});
                    const resume = AudioContext.prototype.resume;
                    AudioContext.prototype.resume = function () {
                        window.audioContext = this;
                        return resume.call(this);
                    };""")
                stats = {"state":"running", "fps":60.0, "p99_ms":17.1,
                         "memory":{"current":8 * 1048576}, "screen":{"mode":"1920x1080"}}
                await page.route("**/api/stats", lambda route: route.fulfill(json=stats))
                async def switch_display(route):
                    mode = route.request.post_data_json["mode"]
                    stats["screen"]["mode"] = {"1080p": "1920x1080", "4k": "3840x2160"}[mode]
                    await route.fulfill(json={"mode": stats["screen"]["mode"]})
                await page.route("**/api/display", switch_display)
                await page.route("**/api/home", lambda route: route.fulfill(json={"ok":True}))
                await page.route("**/api/reset-save", lambda route: route.fulfill(
                    status=409, json={"error":"An active dev cart is required."}))
                async def build_event(state, **fields):
                    response = await self.client.post("/_dev/build", headers={"X-Couchmix-Host": self.keys["host"],
                                                      "X-Couchmix-Session": "browser-test"},
                                                      json={"state": state, **fields})
                    self.assertEqual(response.status, 200, await response.text())

                await build_event("building")
                diagnostic = dict(file="src/main.c", line=12, editor_url="vscode://file/project/src/main.c:12",
                                  message="expected expression",
                                  snippet="SDL_Log(<broken>);")
                await build_event("build_error", **diagnostic)
                unavailable = self.sock.with_name("starting-input.sock")
                self.sock.rename(unavailable)
                await page.goto(self.origin + "/#access=" + self.keys["browser"])
                await page.wait_for_function("document.querySelector('#pads').textContent === '0 controllers'")
                self.assertNotIn("connected", await page.locator("#status").text_content())
                unavailable.rename(self.sock)
                self.assertEqual((await asyncio.wait_for(self.reports.get(), 4))["pad"], 1)
                video_ready.set()
                await page.wait_for_function("""() => {
                    const c = document.querySelector('canvas');
                    return c?.width === 16 && c.getContext('2d').getImageData(0,0,1,1).data[1] === 77;
                }""", timeout=6000)
                self.assertEqual(await page.locator("#status").text_content(), "Player 1 connected")
                self.assertTrue(await page.evaluate("document.activeElement === document.querySelector('canvas')"))
                # The viewer attempts audio on connect. With autoplay blocked the
                # first keyboard gesture resumes the same context without a panel visit.
                await page.wait_for_function("window.audioContext !== undefined")
                await page.evaluate("window.initialAudio = window.audioContext")
                await page.evaluate("fixturePads = [{index:0, mapping:'', buttons:[{pressed:true}]}]")
                self.assertEqual((await asyncio.wait_for(self.reports.get(), 2))["op"], "disconnect")
                keyboard = await asyncio.wait_for(self.reports.get(), 2)
                self.assertEqual((keyboard["pad"], keyboard["buttons"]), (1, []))
                self.assertIn("WASD", await page.locator("#status").inner_text())
                await page.keyboard.press("j")
                await page.wait_for_function("window.audioContext.state === 'running'")
                self.assertTrue(await page.evaluate("initialAudio === audioContext"))
                await page.evaluate("fixturePads = []")
                await page.locator("#build-error").wait_for()
                self.assertEqual(await page.locator("#error-location").inner_text(), "src/main.c:12")
                self.assertEqual(await page.locator("#error-snippet").inner_text(), diagnostic["snippet"])
                self.assertEqual(await page.locator("#error-location").get_attribute("href"), diagnostic["editor_url"])
                await page.locator("#copy-error").click()
                self.assertIn("src/main.c:12\nexpected expression", await page.evaluate("navigator.clipboard.readText()"))
                await page.locator("#dismiss-error").click()
                self.assertTrue(await page.locator("#build-error").is_hidden())
                await build_event("build_error", **diagnostic)
                await page.locator("#build-error").wait_for()
                await build_event("building")
                await page.wait_for_function("document.querySelector('#build-state').textContent === 'Building…'")
                await build_event("reloading")
                held = page.locator("#held-frame")
                await held.wait_for()
                self.assertEqual(await held.evaluate("c => c.getContext('2d').getImageData(0,0,1,1).data[1]"), 77)
                self.assertEqual(await page.locator("#build-state").inner_text(), "Reloading…")
                await build_event("reloaded", duration_s=.4)
                await held.wait_for(state="detached")
                await page.wait_for_function("document.querySelector('#build-state').textContent === 'Reloaded in 0.4s'")
                self.assertTrue(await page.locator("#build-error").is_hidden())
                await build_event("log", lines=["hello from SDL", "<literal game output>"])
                await build_event("building")
                await build_event("crashed", message="Game exited with signal 11", building=True)
                await page.locator("#build-error").wait_for()
                self.assertEqual(await page.locator("#error-title").inner_text(), "Game crashed")
                self.assertTrue(await page.locator("#build-state").is_visible())
                self.assertEqual(await page.locator("#build-state").inner_text(), "Building…")
                await page.locator("#logs").click()
                await page.wait_for_function("document.querySelector('#log-lines').textContent.includes('<literal game output>')")
                await page.locator("#copy-logs").click()
                self.assertEqual(await page.evaluate("navigator.clipboard.readText()"), "hello from SDL\n<literal game output>")
                await page.set_viewport_size({"width": 320, "height": 640})
                await page.locator("summary").click()
                panel = await page.locator(".panel").bounding_box()
                self.assertGreaterEqual(panel["x"], 0)
                self.assertLessEqual(panel["x"] + panel["width"], 320)
                await page.locator("summary").click()
                # The error's dismiss control stays clickable above the open drawer.
                await page.locator("#dismiss-error").click(timeout=2500)
                await page.set_viewport_size({"width": 1280, "height": 720})
                await page.locator("#close-logs").click()
                await build_event("building")
                await build_event("reloaded", duration_s=.2)
                await page.locator("#build-error").wait_for(state="hidden")
                self.assertEqual(await page.locator("#glance").inner_text(), "60 fps · 8 MB")
                await page.get_by_role("button", name="Switch to 4K").click()
                await page.get_by_role("button", name="Switch to 1080p").click()
                await page.get_by_role("button", name="Switch to 4K").wait_for()
                self.assertTrue(await page.evaluate("document.activeElement === document.querySelector('canvas')"))
                host = {"X-Couchmix-Host": self.keys["host"], "X-Couchmix-Session": "browser-test"}
                await self.client.post("/_dev/reload", headers=host)
                await page.locator("#reload").click()
                await page.wait_for_function("document.querySelector('#status').textContent === 'Reload requested'")
                polled = await self.client.post("/_dev/reload", headers=host)
                self.assertEqual(await polled.json(), {"reload": True})
                # Auto keeps P1 until a physical button is pressed. The handoff
                # releases held keys without disconnecting P1 (which pauses carts).
                await page.keyboard.down("w")
                key = await asyncio.wait_for(self.reports.get(), 2)
                self.assertEqual((key["pad"], key["buttons"]), (1, ["up"]))
                await page.evaluate("window.fixturePads = [{index:2, mapping:'standard', buttons:[], axes:[]}]")
                await page.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                self.assertEqual(await page.locator("#keyboard").get_attribute("aria-pressed"), "true")
                await page.evaluate("""window.fixturePads = [{index:2, mapping:'standard',
                    buttons:[{pressed:true},{},{},{},{},{},{value:1.01},{value:-.01}], axes:[-1,0,0,0]}]""")
                released = await asyncio.wait_for(self.reports.get(), 2)
                self.assertEqual((released["op"], released["pad"], released["buttons"]), ("state", 1, []))
                state = await asyncio.wait_for(self.reports.get(), 2)
                self.assertEqual((state["pad"], state["buttons"], state["axes"][0]), (1, ["a"], -32767))
                self.assertEqual(state["axes"][4:], [32767, 0])
                self.assertEqual(await page.locator("#status").text_content(), "Player 1 connected")
                await page.keyboard.up("w")
                # The virtual pad takes the free slot beside the physical pad.
                await page.locator("#keyboard").click()
                self.assertEqual((await asyncio.wait_for(self.reports.get(), 2))["pad"], 2)
                await page.keyboard.down("ArrowLeft")
                self.assertEqual((await asyncio.wait_for(self.reports.get(), 2))["buttons"], ["left"])
                await page.keyboard.down("z")
                self.assertEqual((await asyncio.wait_for(self.reports.get(), 2))["buttons"], ["left", "a"])
                await page.keyboard.down("Space")
                await page.keyboard.up("z")  # Space continues holding A.
                await page.keyboard.up("ArrowLeft")
                self.assertEqual((await asyncio.wait_for(self.reports.get(), 2))["buttons"], ["a"])
                await page.locator("summary").focus()
                self.assertEqual((await asyncio.wait_for(self.reports.get(), 2))["buttons"], [])
                await page.keyboard.up("Space")
                await page.locator("summary").click()
                await page.locator("#split-keyboard").click()
                self.assertEqual((await asyncio.wait_for(self.reports.get(), 2))["pad"], 3)
                for key, slot, button in [("Tab", 2, "back"), ("w", 2, "up"),
                                          ("ArrowDown", 3, "down"), ("i", 3, "a"),
                                          ("ShiftRight", 3, "start")]:
                    await page.keyboard.down(key)
                    state = await asyncio.wait_for(self.reports.get(), 2)
                    self.assertEqual((state["pad"], state["buttons"]), (slot, [button]))
                    await page.keyboard.up(key)
                    self.assertEqual((await asyncio.wait_for(self.reports.get(), 2))["buttons"], [])
                await page.keyboard.down("ShiftRight")
                self.assertEqual((await asyncio.wait_for(self.reports.get(), 2))["buttons"], ["start"])
                await page.keyboard.down("Tab")
                state = await asyncio.wait_for(self.reports.get(), 2)
                self.assertEqual((state["pad"], state["buttons"]), (2, ["back"]))
                self.assertTrue(await page.evaluate("document.activeElement === document.querySelector('canvas')"))
                for key, slot in [("Tab", 2), ("ShiftRight", 3)]:
                    await page.keyboard.up(key)
                    state = await asyncio.wait_for(self.reports.get(), 2)
                    self.assertEqual((state["pad"], state["buttons"]), (slot, []))

                await page.locator("#fullscreen").click()
                await page.wait_for_function("!!document.fullscreenElement")
                await page.keyboard.press("Escape")
                await page.evaluate("document.fullscreenElement && document.exitFullscreen()")
                await page.keyboard.down("z")
                self.assertEqual((await asyncio.wait_for(self.reports.get(), 2))["buttons"], ["a"])
                await page.keyboard.up("z")
                self.assertEqual((await asyncio.wait_for(self.reports.get(), 2))["buttons"], [])
                await page.locator("#split-keyboard").click()
                self.assertEqual(await asyncio.wait_for(self.reports.get(), 2),
                                 {"cmd": "dev_input", "op": "disconnect", "pad": 3})
                await page.locator("summary").click()
                await page.locator("#keyboard").click()
                self.assertEqual(await asyncio.wait_for(self.reports.get(), 2),
                                 {"cmd": "dev_input", "op": "disconnect", "pad": 2})
                await page.evaluate("fixturePads.push({index:8, mapping:''})")
                await page.wait_for_function("document.querySelector('#pads').textContent.includes('Unsupported controller mapping')")
                await page.evaluate("fixturePads.pop()")
                # Browsers can expose sparse device indexes. Exercise all four player
                # slots and verify that replacing one controller preserves the others.
                await page.evaluate("""for (const [index, button] of [[4,1], [7,2], [9,3]]) {
                    const buttons = []; buttons[button] = {pressed:true};
                    fixturePads.push({index, mapping:'standard', buttons, axes:[0,0,0,0]});
                }""")
                reports = [await asyncio.wait_for(self.reports.get(), 2) for _ in range(3)]
                self.assertEqual({r["pad"]: r["buttons"] for r in reports}, {2:["b"], 3:["x"], 4:["y"]})
                await page.evaluate("fixturePads[2] = null")
                self.assertEqual(await asyncio.wait_for(self.reports.get(), 2),
                                 {"cmd":"dev_input", "pad":3, "op":"disconnect"})
                await page.evaluate("""fixturePads.push({index:12, mapping:'standard',
                    buttons:[], axes:[0.5,0,0,0]})""")
                replacement = await asyncio.wait_for(self.reports.get(), 2)
                self.assertEqual((replacement["pad"], replacement["buttons"], replacement["axes"][0]),
                                 (3, [], 16384))
                await page.evaluate("fixturePads.length = 1")
                releases = [await asyncio.wait_for(self.reports.get(), 2) for _ in range(3)]
                self.assertCountEqual([(r["pad"], r["op"]) for r in releases],
                                      [(2,"disconnect"), (3,"disconnect"), (4,"disconnect")])
                await page.locator("summary").click()
                await page.wait_for_function("document.querySelector('#metrics').textContent.includes('17.1 ms p99')")
                self.assertIn("8 MiB", await page.locator("#metrics").inner_text())
                self.assertTrue(await page.locator("#push-tv").is_hidden())
                host = {"X-Couchmix-Dev": "c" * 64, "X-Couchmix-Host": self.keys["host"]}
                offer = {"offer": "d" * 32, "result": None}
                await self.client.post("/_dev/tv", json=offer, headers=host)
                await page.locator("#push-tv").click(timeout=3500)
                polled = await self.client.post("/_dev/tv", json=offer, headers=host)
                self.assertEqual(await polled.json(), {"push": offer["offer"]})
                await self.client.post("/_dev/tv", headers=host, json={
                    "offer": "e" * 32, "result": {"id": offer["offer"], "ok": True}})
                await page.wait_for_function("document.querySelector('#push-result').textContent === 'Pushed'")
                async with page.expect_request("**/api/home") as request:
                    await page.locator("#home").click()
                self.assertEqual((await request.value).method, "POST")
                await page.locator("#reset").click()
                await page.wait_for_function("document.querySelector('#status').textContent === 'An active dev cart is required.'")
                for code, message in ((429, "Another capture is in progress."), (503, "Capture failed.")):
                    await page.route("**/api/screenshot", lambda route: route.fulfill(
                        status=code, json={"error": message}), times=1)
                    await page.locator("#screenshot").click()
                    await page.wait_for_function("msg => document.querySelector('#status').textContent === msg",
                                                 arg=message)
                    self.assertEqual(page.url, self.origin + "/")
                frame = b"\x89PNG\r\n\x1a\nfixture"
                await page.route("**/api/screenshot", lambda route: route.fulfill(content_type="image/png", body=frame))
                async with page.expect_download() as capture:
                    await page.locator("#screenshot").click()
                download = await capture.value
                self.assertEqual(download.suggested_filename, "couchmix.png")
                self.assertEqual((await download.path()).read_bytes(), frame)
                await page.locator("#pad-toggle").click()
                self.assertEqual((await asyncio.wait_for(self.reports.get(),2))["op"], "disconnect")
                await page.locator("#pad-toggle").click()
                self.assertEqual((await asyncio.wait_for(self.reports.get(),2))["buttons"], ["a"])
                await page.evaluate("window.dispatchEvent(new Event('blur'))")
                neutral = await asyncio.wait_for(self.reports.get(), 2)
                self.assertEqual((neutral["buttons"], neutral["axes"]), ([], [0] * 6))
                await page.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                self.assertTrue(self.reports.empty())
                await page.evaluate("window.dispatchEvent(new Event('focus'))")
                self.assertEqual((await asyncio.wait_for(self.reports.get(), 2))["buttons"], ["a"])
                await page.evaluate("""Object.defineProperty(document, 'hidden', {value:true, configurable:true});
                    document.dispatchEvent(new Event('visibilitychange'));""")
                hidden = await asyncio.wait_for(self.reports.get(),2)
                self.assertEqual((hidden["op"], hidden["buttons"], hidden["axes"]), ("state", [], [0]*6))
                await page.evaluate("""delete document.hidden;
                    document.dispatchEvent(new Event('visibilitychange'));""")
                self.assertEqual((await asyncio.wait_for(self.reports.get(),2))["buttons"], ["a"])
                await page.evaluate("window.fixturePads=[]")
                self.assertEqual(await asyncio.wait_for(self.reports.get(),2),
                                 {"cmd":"dev_input","op":"disconnect","pad":1})
                await page.locator("#overscan").click()
                self.assertTrue(await page.locator("#safe").is_visible())
                # Observe the samples delivered to the browser audio graph.
                # The separate PipeWire integration test exercises the real monitor.
                from unittest.mock import patch
                import viewer_audio
                generator = ("import sys,time; block=bytes([0,32,0,192])*480;"
                             "sys.stdout.buffer.write(block);sys.stdout.buffer.flush();time.sleep(.15)")
                await page.evaluate("""() => {
                    const start = AudioBufferSourceNode.prototype.start;
                    AudioBufferSourceNode.prototype.start = function (...args) {
                        window.blocks = (window.blocks || 0) + 1;
                        window.played = [this.buffer.sampleRate, this.buffer.length,
                            this.buffer.getChannelData(0)[0], this.buffer.getChannelData(1)[0]];
                        return start.apply(this, args);
                    };
                }""")
                with patch.object(viewer_audio, "CAPTURE", [sys.executable, "-c", generator]):
                    # The earlier UI gestures have already enabled audio. A reconnect
                    # now picks up the deterministic PCM producer.
                    await page.keyboard.press("Shift")
                    await page.wait_for_function("window.played !== undefined", timeout=3000)
                    await page.wait_for_function("window.blocks >= 2", timeout=5000)
                    self.assertEqual(await page.evaluate("window.played"), [48000, 480, .25, -.5])
                    await page.locator("#audio").click()
                    await page.wait_for_function("document.querySelector('#audio').getAttribute('aria-pressed') === 'false'")
                    await page.keyboard.press("j")
                    self.assertEqual(await page.evaluate("audioContext.state"), "closed")

                second = await page.context.new_page()
                await second.goto(self.origin + "/#access=" + self.keys["browser"])
                await second.locator("#standby").wait_for()
                self.assertEqual(await second.locator("#display canvas").count(), 0)
                await second.locator("#takeover").click()
                await page.locator("#standby").wait_for()
                await second.locator("#standby").wait_for(state="hidden")
                self.assertTrue(await page.locator("#toolbar").is_hidden())
                await second.close()
                await page.wait_for_function("document.querySelector('#glance').classList.contains('live')")
                self.assertEqual(await page.locator("#keyboard-mode").input_value(), "off")
                from viewer_session import SESSION
                await self.client.server.app[SESSION].active.close()
                await page.wait_for_function("""() => {
                    const pill = document.querySelector('#glance');
                    return !pill.hidden && !pill.classList.contains('live') && pill.textContent === 'Connecting…';
                }""")

            finally:
                video_ready.set()
                await browser.close()
                await asyncio.wait_for(fixture, 5)
