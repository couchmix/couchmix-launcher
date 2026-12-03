"""Exercise playback monitor capture over a real loopback WebSocket."""
import asyncio
import math
import os
import socket
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

try:
    from aiohttp import WSMsgType, WSServerHandshakeError, web
    from aiohttp.test_utils import TestClient, TestServer
except ImportError:
    TestClient = None

CONSOLE = Path(__file__).resolve().parents[1] / "console"
sys.path.insert(0, str(CONSOLE))


@unittest.skipUnless(sys.platform.startswith("linux"), "guest audio uses Linux flock")
class AudioShutdown(unittest.TestCase):
    def test_reaps_term_resistant_daemon_without_leaking_lock(self):
        import time
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            daemon = root / "pipewire"
            daemon.write_text("""#!/usr/bin/env python3
import os, signal, socket, sys
from pathlib import Path
root = Path(os.environ['XDG_RUNTIME_DIR'])
name = Path(sys.argv[0]).name
signal.signal(signal.SIGTERM, signal.SIG_IGN)
(root / (name + '.pid')).write_text(str(os.getpid()))
(root / (name + '.fd')).write_text(str(Path('/proc/self/fd/9').exists()))
if name != 'wireplumber':
    path = root / ('pulse/native' if name == 'pipewire-pulse' else 'pipewire-0')
    path.parent.mkdir(exist_ok=True)
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(str(path))
while True:
    signal.pause()
""")
            daemon.chmod(0o755)
            (root / "wireplumber").symlink_to(daemon)
            (root / "pipewire-pulse").symlink_to(daemon)
            (root / "pw-cli").symlink_to("/bin/true")
            env = dict(os.environ, XDG_RUNTIME_DIR=tmp, PATH=tmp + os.pathsep + os.environ["PATH"],
                       DBUS_SESSION_BUS_ADDRESS="unused")
            service = subprocess.Popen([str(CONSOLE / "start-audio")], env=env, start_new_session=True)
            try:
                deadline = time.monotonic() + 5
                while not (root / "pulse/native").is_socket():
                    self.assertIsNone(service.poll())
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.05)
                service.terminate()
                self.assertEqual(service.wait(timeout=4), 0)
                for name in ("pipewire", "wireplumber", "pipewire-pulse"):
                    self.assertEqual((root / (name + ".fd")).read_text(), "False")
                    self.assertFalse((Path("/proc") / (root / (name + ".pid")).read_text()).exists())
            finally:
                try:
                    os.killpg(service.pid, 9)
                except ProcessLookupError:
                    pass
                service.wait()


@unittest.skipUnless(TestClient, "requires the guest aiohttp package")
class MonitorAudio(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import viewer_audio
        self.audio = viewer_audio
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        app = web.Application()
        app.router.add_get("/ws/audio", viewer_audio.audio)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_pcm_frames_and_disconnect(self):
        # Sleep after writing to exercise disconnect during a blocked pipe read.
        # Save the actual child handle to check that the handler reaps it.
        producer = (
            "import sys,time; sys.stdout.buffer.write(bytes(range(240))*16);"
            "sys.stdout.buffer.flush(); time.sleep(120)"
        )
        spawn = asyncio.create_subprocess_exec
        children = []

        async def record(*args, **kwargs):
            child = await spawn(*args, **kwargs)
            children.append(child)
            return child

        with patch.object(self.audio, "CAPTURE", (sys.executable, "-c", producer)), \
                patch.object(asyncio, "create_subprocess_exec", record):
            for _ in range(2):
                async with self.client.ws_connect("/ws/audio") as ws:
                    for _ in range(2):
                        self.assertEqual(await ws.receive_bytes(timeout=3), bytes(range(240)) * 8)
                await asyncio.wait_for(children[-1].wait(), timeout=3)

    async def test_unavailable_audio(self):
        with patch.object(self.audio, "CAPTURE", (str(self.root / "missing"),)):
            self.assertEqual((await self.client.get("/ws/audio")).status, 400)
            with self.assertRaises(WSServerHandshakeError) as error:
                await self.client.ws_connect("/ws/audio")
            self.assertEqual(error.exception.status, 503)
        with patch.object(self.audio, "CAPTURE", (sys.executable, "-c", "pass")):
            async with self.client.ws_connect("/ws/audio") as ws:
                message = await ws.receive(timeout=3)
                self.assertEqual((message.type, message.data), (WSMsgType.CLOSE, 1011))

    async def test_receive_only(self):
        with patch.object(self.audio, "CAPTURE", (sys.executable, "-c", "import time; time.sleep(120)")):
            async with self.client.ws_connect("/ws/audio") as ws:
                await ws.send_str("unused")
                message = await ws.receive(timeout=3)
                self.assertEqual((message.type, message.data), (WSMsgType.CLOSE, 1003))

    async def start_private_audio(self, stale_sockets=False):
        runtime = self.root
        env = {
            "XDG_RUNTIME_DIR": str(runtime), "PIPEWIRE_RUNTIME_DIR": str(runtime),
            "PIPEWIRE_REMOTE": "pipewire-0", "XDG_CONFIG_HOME": str(runtime / "config"),
            "XDG_STATE_HOME": str(runtime / "state"), "XDG_DATA_HOME": str(runtime / "data"),
            "PULSE_SERVER": "unix:" + str(runtime / "pulse/native"),
            "PULSE_COOKIE": str(runtime / "cookie"), "DBUS_SESSION_BUS_ADDRESS": "",
        }
        env_patch = patch.dict(os.environ, env)
        env_patch.start()
        self.addCleanup(env_patch.stop)

        def start(*argv, stdin=None):
            process = subprocess.Popen(argv, stdin=stdin, stdout=subprocess.DEVNULL)

            def stop():
                if process.poll() is None:
                    process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)
            self.addCleanup(stop)
            return process

        async def wait_for_socket(name, process):
            for _ in range(80):
                self.assertIsNone(process.poll(), f"{process.args[0]} exited")
                if (runtime / name).is_socket():
                    return
                await asyncio.sleep(0.05)
            self.fail(f"missing private socket {name}")

        if stale_sockets:
            (runtime / "pulse").mkdir()
            for name in ("couchmix-audio-bus", "pipewire-0", "pulse/native"):
                with socket.socket(socket.AF_UNIX) as stale:
                    stale.bind(str(runtime / name))
        service = start(str(CONSOLE / "start-audio"))
        await wait_for_socket("pulse/native", service)
        if stale_sockets:
            for _ in range(80):
                self.assertIsNone(service.poll(), "Could not recover the audio service")
                if not subprocess.run(["pactl", "info"], stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL).returncode:
                    break
                await asyncio.sleep(.05)
            else:
                self.fail("PulseAudio kept a stale socket")

        def sine(hz, index):
            return round(12000 * math.sin(2 * math.pi * hz * index / 48000))

        tone = runtime / "tone.pcm"
        tone.write_bytes(b"".join(struct.pack("<hh", sine(440, i), sine(660, i))
                                  for i in range(4800)) * 100)
        # Put the tones through the same PulseAudio socket the game jail binds.
        with tone.open("rb") as samples:
            start("pacat", "--playback", "--raw", "--rate=48000", "--channels=2",
                  "--format=s16le", stdin=samples)

    @unittest.skipUnless(os.environ.get("COUCHMIX_TEST_PIPEWIRE"), "set COUCHMIX_TEST_PIPEWIRE=1")
    async def test_private_pipewire_stereo_monitor(self):
        await self.start_private_audio(stale_sockets=True)
        async with self.client.ws_connect("/ws/audio") as ws:
            async def listen():
                heard = []
                playing = False
                while len(heard) < 4800:
                    pcm = await ws.receive_bytes()
                    self.assertEqual(len(pcm), 1920)
                    frames = list(struct.iter_unpack("<hh", pcm))
                    if playing:
                        heard.extend(frames)
                    else:
                        # The first non-silent chunk can begin with up to 10 ms
                        # of silence. Measure the following full 100 ms.
                        playing = max(left for left, _ in frames) > 2000
                return list(zip(*heard))

            left, right = await asyncio.wait_for(listen(), timeout=8)
            for channel, hz in ((left, 440), (right, 660)):
                crossings = sum(a <= 0 < b for a, b in zip(channel, channel[1:]))
                self.assertAlmostEqual(crossings, hz / 10, delta=2)

    @unittest.skipUnless(os.environ.get("COUCHMIX_TEST_PIPEWIRE"), "set COUCHMIX_TEST_PIPEWIRE=1")
    async def test_one_connection_waits_for_the_named_monitor(self):
        await self.start_private_audio()
        name = "couchmix-delayed-sink"
        capture = tuple(name if item == "couchmix-viewer" else item for item in self.audio.CAPTURE)
        with patch.object(self.audio, "CAPTURE", capture):
            async with self.client.ws_connect("/ws/audio") as ws:
                # The usual sink already exists and has a tone playing. Neither
                # close this stream nor silently capture the other sink.
                with self.assertRaises(asyncio.TimeoutError):
                    await ws.receive(timeout=.4)
                subprocess.run(["pw-cli", "create-node", "adapter",
                                "{ factory.name=support.null-audio-sink node.name=" + name +
                                " media.class=Audio/Sink object.linger=true audio.position=[FL FR] }"],
                               check=True, stdout=subprocess.DEVNULL)
                self.assertEqual(await ws.receive_bytes(timeout=5), bytes(self.audio.CHUNK_BYTES))

    @unittest.skipUnless(os.environ.get("COUCHMIX_TEST_PIPEWIRE") and os.environ.get("COUCHMIX_TEST_NOVNC"),
                         "requires PipeWire, noVNC, and Chromium")
    async def test_web_audio_plays_guest_stereo_after_click(self):
        from playwright.async_api import async_playwright
        from viewer_server import application, KEYS
        await self.start_private_audio()
        app = application(Path(os.environ["COUCHMIX_TEST_NOVNC"]), 0, self.root / "input.sock", key_file=self.root / ".viewer-keys")
        viewer = TestClient(TestServer(app))
        await viewer.start_server()
        self.addAsyncCleanup(viewer.close)
        async with async_playwright() as p:
            browser = await p.chromium.launch(executable_path=os.getenv("COUCHMIX_TEST_CHROMIUM"),
                                              args=["--autoplay-policy=document-user-activation-required"])
            try:
                context = await browser.new_context()
                page = await context.new_page()
                # Tap a channel splitter into the actual graph in parallel with
                # the browser's speaker destination. Read FFT peaks from rendered
                # samples, downstream of the viewer's PCM conversion/scheduling.
                await context.add_init_script("""
                    const connect = AudioNode.prototype.connect;
                    AudioNode.prototype.connect = function(dest, ...args) {
                        const result = connect.call(this, dest, ...args);
                        if (dest instanceof AudioDestinationNode && this instanceof AudioBufferSourceNode) {
                            const ctx = this.context;
                            if (window.probe?.ctx !== ctx) {
                                const splitter = ctx.createChannelSplitter(2);
                                const channels = [0, 1].map(i => {
                                    const analyser = ctx.createAnalyser();
                                    analyser.fftSize = 8192;
                                    analyser.smoothingTimeConstant = 0;
                                    connect.call(splitter, analyser, i);
                                    return analyser;
                                });
                                window.probe = {ctx, splitter, peaks: () => channels.map(a => {
                                    const bins = new Float32Array(a.frequencyBinCount);
                                    a.getFloatFrequencyData(bins);
                                    const peak = Math.max(...bins);
                                    return peak > -45 ? bins.indexOf(peak) * ctx.sampleRate / a.fftSize : 0;
                                })};
                            }
                            connect.call(this, window.probe.splitter);
                        }
                        return result;
                    };
                """)
                await page.goto(str(viewer.make_url("/")) + "#access=" + app[KEYS]["browser"])
                await page.wait_for_function("!document.querySelector('#toolbar').inert")
                button = page.locator("#audio")
                # Some Chromium builds allow localhost autoplay. Exercise a
                # real unmute gesture there too, then check rendered samples.
                if await button.get_attribute("aria-pressed") == "true":
                    await button.click()
                self.assertEqual(await button.get_attribute("aria-pressed"), "false")
                await button.click()
                await page.wait_for_function("""() => {
                    const [left, right] = window.probe?.peaks() || [0, 0];
                    return Math.abs(left - 440) < 10 && Math.abs(right - 660) < 10;
                }""", timeout=5000)
                self.assertEqual(await button.get_attribute("aria-label"), "Mute audio")
                self.assertEqual(await button.get_attribute("aria-pressed"), "true")
                await button.click()
                await page.wait_for_function("window.probe.ctx.state === 'closed'")
                self.assertEqual(await button.get_attribute("aria-pressed"), "false")
                # A fresh document should stay silent on its first gesture if
                # the developer muted the previous one.
                await page.reload()
                await page.wait_for_function("document.querySelector('#audio')?.getAttribute('aria-label') === 'Unmute audio'")
                await page.keyboard.press("j")
                self.assertIsNone(await page.evaluate("window.probe?.ctx.state"))
                await button.click()
                await page.wait_for_function("window.probe?.ctx.state === 'running'", timeout=5000)
                # Model browsers that only resume WebAudio in the synchronous
                # click handler. Takeover must arm the context before the
                # viewer WebSocket asynchronously grants ownership.
                second = await context.new_page()
                await second.add_init_script("""
                    let clicking = false;
                    window.addEventListener('click', () => { clicking = true; }, true);
                    window.addEventListener('click', () => { clicking = false; });
                    const resume = AudioContext.prototype.resume;
                    AudioContext.prototype.resume = function () {
                        if (!clicking) return new Promise(() => {});
                        window.resumedFromClick = true;
                        return resume.call(this);
                    };
                """)
                await second.goto(str(viewer.make_url("/")) + "#access=" + app[KEYS]["browser"])
                await second.locator("#takeover").click()
                self.assertTrue(await second.evaluate("window.resumedFromClick"))
                await second.wait_for_function("window.probe?.ctx.state === 'running'", timeout=5000)
                await page.wait_for_function("window.probe.ctx.state === 'closed'")
                # A reconnect without another click keeps the already unlocked
                # context and opens a fresh capture stream with its new token.
                from viewer_session import SESSION
                old_owner = app[SESSION].token
                await second.evaluate("window.unlocked = window.probe.ctx")
                await app[SESSION].active.close()
                await second.wait_for_function("!document.querySelector('#toolbar').inert && window.probe.ctx === window.unlocked")
                for _ in range(100):
                    if app[SESSION].token and app[SESSION].token != old_owner:
                        break
                    await asyncio.sleep(.05)
                self.assertTrue(app[SESSION].token and app[SESSION].token != old_owner)
                await second.wait_for_function("""() => {
                    const [left, right] = window.probe.peaks();
                    return window.unlocked === window.probe.ctx && window.unlocked.state === 'running'
                        && Math.abs(left - 440) < 10 && Math.abs(right - 660) < 10;
                }""", timeout=5000)
            finally:
                await browser.close()
