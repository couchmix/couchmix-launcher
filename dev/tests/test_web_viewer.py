"""Exercise the guest viewer without a VM. Browser coverage uses an installed noVNC tree."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

try:
    from aiohttp import WSServerHandshakeError
    from aiohttp.test_utils import TestClient, TestServer
except ImportError:
    TestClient = None

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "console"))


@unittest.skipUnless(TestClient, "requires the guest's aiohttp package")
class Viewer(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from viewer_server import application
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.novnc = Path(os.environ.get("COUCHMIX_TEST_NOVNC", root))
        for name in ("core", "vendor"):
            (root / name).mkdir()
        self.reports = asyncio.Queue()

        async def input_client(reader, writer):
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
        app = application(self.novnc, rfb.sockets[0].getsockname()[1], self.sock)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.origin = str(self.client.make_url("/")).rstrip("/")

    async def test_binary_display_bridge(self):
        async with self.client.ws_connect("/ws/video", origin=self.origin, protocols=["binary"]) as ws:
            reader, writer = await asyncio.wait_for(self.rfb_client.get(), 2)
            data = bytes(range(256))
            writer.write(data)
            self.assertEqual(await ws.receive_bytes(timeout=2), data)
            await ws.send_bytes(data[::-1])
            self.assertEqual(await asyncio.wait_for(reader.readexactly(256), 2), data[::-1])
            writer.close()
            await writer.wait_closed()

    async def test_origin_and_input_ownership(self):
        for origin in ("http://example.org", None):
            with self.assertRaises(WSServerHandshakeError):
                await self.client.ws_connect("/ws/pads", origin=origin)
        async with self.client.ws_connect("/ws/pads", origin=self.origin) as ws:
            await ws.send_json({"pad": 2, "op": "state", "buttons": ["guide"]})
            self.assertEqual(await asyncio.wait_for(self.reports.get(), 2),
                             {"cmd":"dev_input","pad":2,"op":"state","buttons":["guide"]})
            await ws.send_json({"cmd":"quit"})
            await ws.receive(timeout=2)
        self.assertIsNone(await asyncio.wait_for(self.reports.get(), 2))

    @unittest.skipUnless(os.environ.get("COUCHMIX_TEST_NOVNC"), "requires noVNC and Chromium")
    async def test_browser_displays_rfb_frame_and_routes_controller(self):
        from playwright.async_api import async_playwright
        import struct
        async def send_frame():
            r, w = await self.rfb_client.get()
            try:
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
                page = await browser.new_page()
                await page.add_init_script("""window.fixturePads = [];
                    Object.defineProperty(navigator, 'getGamepads', {value: () => window.fixturePads});
                    const resume = AudioContext.prototype.resume;
                    AudioContext.prototype.resume = function () {
                        window.audioContext = this;
                        return resume.call(this);
                    };""")
                stats = {"state":"running", "fps":60.0, "p99_ms":17.1,
                         "memory":{"current":8 * 1048576}, "screen":{"mode":"1920x1080"}}
                await page.route("**/api/stats", lambda route: route.fulfill(json=stats))
                await page.route("**/api/home", lambda route: route.fulfill(json={"ok":True}))
                await page.route("**/api/reset-save", lambda route: route.fulfill(
                    status=409, json={"error":"An active dev cart is required."}))
                async def build_event(state, **fields):
                    response = await self.client.post("/_dev/build", headers={"X-Couchmix-Dev": "1"},
                                                      json={"state": state, **fields})
                    self.assertEqual(response.status, 200, await response.text())

                diagnostic = dict(file="src/main.c", line=12, message="expected expression",
                                  snippet="SDL_Log(<broken>);")
                await build_event("build_error", **diagnostic)
                await page.goto(self.origin)
                await page.wait_for_function("""() => {
                    const c = document.querySelector('canvas');
                    return c?.width === 16 && c.getContext('2d').getImageData(0,0,1,1).data[1] === 77;
                }""", timeout=6000)
                self.assertTrue(await page.evaluate("document.activeElement === document.querySelector('canvas')"))
                # A gamepad alone requests audio. With autoplay blocked, the first
                # keyboard gesture resumes that same context without a sound-panel visit.
                await page.evaluate("fixturePads = [{index:0, mapping:'', buttons:[{pressed:true}]}]")
                await page.wait_for_function("window.audioContext !== undefined")
                await page.keyboard.press("j")
                await page.wait_for_function("window.audioContext.state === 'running'")
                await page.evaluate("fixturePads = []")
                await page.locator("#build-error").wait_for()
                self.assertEqual(await page.locator("#error-location").inner_text(), "src/main.c:12")
                self.assertEqual(await page.locator("#error-snippet").inner_text(), diagnostic["snippet"])
                await page.locator("#dismiss-error").click()
                self.assertTrue(await page.locator("#build-error").is_hidden())
                await build_event("build_error", **diagnostic)
                await page.locator("#build-error").wait_for()
                await build_event("building")
                await page.wait_for_function("document.querySelector('#build-state').textContent === 'Building…'")
                await build_event("reloaded", duration_s=.4)
                await page.wait_for_function("document.querySelector('#build-state').textContent === 'Reloaded in 0.4s'")
                self.assertTrue(await page.locator("#build-error").is_hidden())
                await page.evaluate("""window.fixturePads = [{index:2, mapping:'standard',
                    buttons:[{pressed:true},{},{},{},{},{},{value:1.01},{value:-.01}], axes:[-1,0,0,0]}]""")
                state = await asyncio.wait_for(self.reports.get(), 2)
                self.assertEqual((state["pad"], state["buttons"], state["axes"][0]), (1, ["a"], -32767))
                self.assertEqual(state["axes"][4:], [32767, 0])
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
                host = {"X-Couchmix-Dev": "c" * 64}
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
                await page.locator("#overscan").check()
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

            finally:
                await browser.close()
                await asyncio.wait_for(fixture, 5)
