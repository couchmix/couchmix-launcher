"""Stream the console's PipeWire playback monitor as 48 kHz stereo PCM."""
import asyncio

from aiohttp import WSMsgType, web

from viewer_session import SESSION


# The supported guest architectures are little-endian. 480 stereo s16 frames
# occupy 10 ms, independent of the quantum chosen by the PipeWire graph.
CHUNK_BYTES = 480 * 2 * 2
# WirePlumber waits for the named monitor when it first appears or restarts.
# Without node.linger it can destroy a new pw-cat stream during discovery.
CAPTURE = (
    "pw-cat", "--record", "--raw", "--target", "couchmix-viewer",
    "--properties", "{ stream.capture.sink=true node.dont-fallback=true node.linger=true }",
    "--rate", "48000", "--channels", "2", "--channel-map", "stereo",
    "--format", "s16", "--latency", "10ms", "-",
)


async def _write_pcm(reader, ws):
    try:
        while True:
            chunk = await reader.readexactly(CHUNK_BYTES)
            await asyncio.wait_for(ws.send_bytes(chunk), timeout=1)
    except asyncio.IncompleteReadError:
        return 1011, b"PipeWire playback monitor stopped"
    except asyncio.TimeoutError:
        return 1013, b"Audio receiver fell behind"
    except ConnectionError:
        return 1001, b"Audio receiver disconnected"


async def _stop_capture(proc):
    # Draining the pipe also lets asyncio reap a producer which disconnected
    # with a full stdout buffer.
    if proc.returncode is None:
        try:
            proc.terminate()
        except ProcessLookupError:
            pass
    try:
        await asyncio.wait_for(proc.communicate(), timeout=1)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.communicate()


async def audio(request):
    """GET /ws/audio after the viewer's loopback and Origin checks."""
    ws = web.WebSocketResponse(compress=False, max_msg_size=512, heartbeat=30)
    if not ws.can_prepare(request).ok:
        raise web.HTTPBadRequest(text="Audio requires a WebSocket connection.")
    try:
        proc = await asyncio.create_subprocess_exec(
            *CAPTURE, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            limit=CHUNK_BYTES * 4,
        )
    except OSError:
        raise web.HTTPServiceUnavailable(text="PipeWire capture could not start.")

    tasks = []
    session = request.app.get(SESSION)
    try:
        await ws.prepare(request)
        send = asyncio.create_task(_write_pcm(proc.stdout, ws))
        receive = asyncio.create_task(ws.receive())
        tasks.extend((send, receive))
        if session is not None:
            tasks.append(asyncio.create_task(session.revoked.wait()))
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        code, reason = 1000, b""
        if send in done:
            code, reason = send.result()
        elif receive in done and receive.result().type in (WSMsgType.TEXT, WSMsgType.BINARY):
            code, reason = 1003, b"Audio accepts no application messages"
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await _stop_capture(proc)
    if code != 1000 and not (session and session.revoked.is_set()):
        await ws.close(code=code, message=reason)
    return ws
