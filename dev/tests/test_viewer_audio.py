"""Exercise playback monitor capture over a real loopback WebSocket."""
import asyncio
import math
import os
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "console"))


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

    @unittest.skipUnless(os.environ.get("COUCHMIX_TEST_PIPEWIRE"), "set COUCHMIX_TEST_PIPEWIRE=1")
    async def test_private_pipewire_stereo_monitor(self):
        runtime = self.root
        env = {
            "XDG_RUNTIME_DIR": str(runtime), "PIPEWIRE_RUNTIME_DIR": str(runtime),
            "PIPEWIRE_REMOTE": "pipewire-0", "XDG_CONFIG_HOME": str(runtime / "config"),
            "XDG_STATE_HOME": str(runtime / "state"), "XDG_DATA_HOME": str(runtime / "data"),
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + str(runtime / "bus"),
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

        bus = start("dbus-daemon", "--session", "--nofork", "--address=" + env["DBUS_SESSION_BUS_ADDRESS"])
        await wait_for_socket("bus", bus)
        pw = start("pipewire")
        await wait_for_socket("pipewire-0", pw)
        # This profile manages links but doesn't discover host audio devices.
        start("wireplumber", "--profile", "policy")
        subprocess.run([
            "pw-cli", "create-node", "adapter",
            "{ factory.name=support.null-audio-sink node.name=couchmix-viewer-test"
            " media.class=Audio/Sink object.linger=true audio.position=[FL FR] }",
        ], check=True, stdout=subprocess.DEVNULL, timeout=5)

        def sine(hz, index):
            return round(12000 * math.sin(2 * math.pi * hz * index / 48000))

        tone = runtime / "tone.pcm"
        tone.write_bytes(b"".join(struct.pack("<hh", sine(440, i), sine(660, i))
                                  for i in range(4800)) * 100)
        async with self.client.ws_connect("/ws/audio") as ws:
            with tone.open("rb") as samples:
                start("pw-cat", "--playback", "--raw", "--rate", "48000", "--channels", "2",
                      "--format", "s16", "--target", "couchmix-viewer-test", "-", stdin=samples)

            async def listen():
                heard = []
                while len(heard) < 4800:
                    pcm = await ws.receive_bytes()
                    self.assertEqual(len(pcm), 1920)
                    frames = list(struct.iter_unpack("<hh", pcm))
                    if heard or max(left for left, _ in frames) > 2000:
                        heard.extend(frames)
                return list(zip(*heard))

            left, right = await asyncio.wait_for(listen(), timeout=8)
            for channel, hz in ((left, 440), (right, 660)):
                crossings = sum(a <= 0 < b for a, b in zip(channel, channel[1:]))
                self.assertAlmostEqual(crossings, hz / 10, delta=5)
