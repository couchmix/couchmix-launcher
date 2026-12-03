"""Loopback coordination between the developer CLI and browser TV."""
import asyncio
import time

from aiohttp import web


async def finish_on_eof(*streams):
    tasks = [asyncio.create_task(stream) for stream in streams]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


class ViewerSession:
    def __init__(self):
        self.displays = 0
        self.open_until = 0.0
        self.owner = None
        self.latest = {"state": "idle"}
        self.listeners = set()

    async def status(self, request):
        return web.json_response({"connected": self.displays > 0}, headers={"Cache-Control": "no-store"})

    async def claim(self, request):
        # Cover the time between launching a browser and its RFB handshake.
        claimed = not self.displays and time.monotonic() >= self.open_until
        if claimed:
            self.open_until = time.monotonic() + 8
        return web.json_response({"open": claimed})

    async def publish(self, request):
        try:
            data = await request.json()
        except (ValueError, UnicodeError, RecursionError):
            raise web.HTTPBadRequest()
        if not valid_event(data):
            raise web.HTTPBadRequest()
        owner = request.headers.get("X-Couchmix-Session")
        if data["state"] != "building" and owner != self.owner:
            return web.Response(status=409)
        self.owner = owner
        self.latest = data
        for queue in self.listeners:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(data)
        return web.json_response({})

    async def subscribe(self, request):
        ws = web.WebSocketResponse(max_msg_size=1024)
        await ws.prepare(request)
        queue = asyncio.Queue(maxsize=4)
        queue.put_nowait(self.latest)
        self.listeners.add(queue)

        async def deliver():
            while True:
                await ws.send_json(await queue.get())

        async def receive():
            async for _ in ws:
                await ws.close(code=1008)
                break

        try:
            await finish_on_eof(deliver(), receive())
        finally:
            self.listeners.discard(queue)
        return ws


def valid_event(data):
    if not isinstance(data, dict):
        return False
    state = data.get("state")
    if state in ("building", "idle"):
        return len(data) == 1
    if state == "reloaded":
        duration = data.get("duration_s")
        return (set(data) == {"state", "duration_s"} and type(duration) in (int, float)
                and 0 <= duration < 1e12)
    if state == "build_error":
        return (set(data) <= {"state", "message", "file", "line", "snippet"}
                and isinstance(data.get("message"), str) and 0 < len(data["message"]) <= 2048
                and all(isinstance(data.get(key, ""), str) and len(data.get(key, "")) <= 1024
                        for key in ("file", "snippet"))
                and ("line" not in data or (type(data["line"]) is int and data["line"] > 0)))
    return False


SESSION = web.AppKey("viewer_session", ViewerSession)


def register(app):
    session = app[SESSION] = ViewerSession()
    app.router.add_get("/api/viewer", session.status)
    app.router.add_post("/_dev/open", session.claim)
    app.router.add_post("/_dev/build", session.publish)
    app.router.add_get("/ws/dev", session.subscribe)
