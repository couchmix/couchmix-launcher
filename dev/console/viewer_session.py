"""Loopback coordination between the developer CLI and browser TV."""
import asyncio
from collections import deque
import json
import secrets
import time

from aiohttp import WSMsgType, web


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
    def __init__(self, owner_file, active_file=None):
        self.owner_file = owner_file
        self.active_file = active_file
        try:
            self.resume = owner_file.read_text().strip()
        except FileNotFoundError:
            self.resume = None
        self.preferred_resume = self.resume
        self.promotion = None
        self.tabs = {}
        self.active = None
        self.rejoining = None
        self.token = None
        self.streams = set()
        self.revoked = asyncio.Event()
        self.tab_lock = asyncio.Lock()
        self.open_until = 0.0
        self.launch_ticket = None
        self.launch_expires = 0.0
        self.publisher = None
        self.needs_snapshot = False
        self.next_line = 0
        self.latest = {"state": "idle"}
        self.error = None
        self.logs = deque(maxlen=200)
        self.listeners = set()
        self.reload_until = 0.0
        self.reload_requested = False
        self._sync_active()

    def _sync_active(self):
        if self.active_file is None:
            return
        try:
            if self.tabs:
                self.active_file.parent.mkdir(parents=True, exist_ok=True)
                self.active_file.touch()
            else:
                self.active_file.unlink(missing_ok=True)
        except OSError:
            pass

    async def status(self, request):
        return web.json_response({"connected": bool(self.tabs)}, headers={"Cache-Control": "no-store"})

    async def claim(self, request):
        # Cover the time between launching a browser and its first connection.
        claimed = not self.tabs and time.monotonic() >= self.open_until
        if claimed:
            self.open_until = time.monotonic() + 8
        elif request.query.get("focus") == "1" and self.active in self.tabs:
            self.tabs[self.active].put_nowait({"active": True, "token": self.token, "focus": True})
        reply = {"open": claimed}
        if claimed and request.query.get("launch") == "1":
            self.launch_ticket = secrets.token_hex(32)
            self.launch_expires = time.monotonic() + 60
            reply["launch"] = self.launch_ticket
        if request.query.get("focus") == "1":
            reply["connected"] = self.active is not None
        return web.json_response(reply)

    async def activate(self, tab, *, provisional=False):
        # Invalidate the old token first and wait for streams to release the
        # console input socket and audio monitor before granting a new one.
        if self.promotion is not None and self.promotion is not asyncio.current_task():
            self.promotion.cancel()
        self.promotion = None
        previous, self.active, self.token = self.active, None, None
        if previous in self.tabs:
            self.tabs[previous].put_nowait({"active": False})
        self.revoked.set()
        await asyncio.gather(*self.streams, return_exceptions=True)
        if tab is not None:
            self.rejoining = None
            self.revoked = asyncio.Event()
            self.active, self.token = tab, secrets.token_hex(24)
            self.resume = secrets.token_hex(24)
            if not provisional:
                self.preferred_resume = self.resume
                self.owner_file.write_text(self.resume)
            self.tabs[tab].put_nowait({"active": True, "token": self.token, "resume": self.resume})

    def await_owner(self):
        if not self.tabs or self.promotion:
            return

        async def promote():
            await asyncio.sleep(2)
            async with self.tab_lock:
                self.promotion = None
                if self.active is None and self.tabs:
                    await self.activate(next(iter(self.tabs)), provisional=True)

        self.promotion = asyncio.create_task(promote())

    async def cleanup(self, app):
        if self.promotion:
            self.promotion.cancel()
            await asyncio.gather(self.promotion, return_exceptions=True)
        self.tabs.clear()
        self._sync_active()

    async def viewer(self, request):
        ws = web.WebSocketResponse(max_msg_size=256, heartbeat=15, protocols=("couchmix",))
        await ws.prepare(request)
        updates = asyncio.Queue()
        try:
            async with self.tab_lock:
                self.tabs[ws] = updates
                self._sync_active()
                self.open_until = 0
                resume = request.query.get("resume")
                returning = resume and resume == self.resume
                provisional = self.resume != self.preferred_resume
                if provisional and resume and resume == self.preferred_resume:
                    # A sleeping background tab may reconnect many seconds
                    # before the owner. Automatic promotion cannot supersede
                    # the saved preference. An explicit takeover always can.
                    await self.activate(ws)
                elif self.active is None and (returning or not self.resume):
                    await self.activate(ws, provisional=bool(returning and provisional))
                else:
                    if returning:
                        # A reload can overlap the old socket, and a duplicated
                        # tab can inherit sessionStorage. Keep the live owner.
                        self.rejoining = ws
                    updates.put_nowait({"active": False})
                    if self.active is None:
                        self.await_owner()

            async def notify():
                while True:
                    await ws.send_json(await updates.get())

            async def receive():
                async for message in ws:
                    try:
                        takeover = message.type == WSMsgType.TEXT and json.loads(message.data) == {"takeover": True}
                    except (ValueError, RecursionError):
                        takeover = False
                    if not takeover:
                        await ws.close(code=1008)
                        return
                    async with self.tab_lock:
                        if self.active is not ws:
                            await self.activate(ws)

            await finish_on_eof(receive(), notify())
        finally:
            async with self.tab_lock:
                self.tabs.pop(ws, None)
                self._sync_active()
                if self.rejoining is ws:
                    self.rejoining = None
                if self.active is ws:
                    await self.activate(self.rejoining, provisional=self.resume != self.preferred_resume)
                    if self.active is None:
                        self.await_owner()
        return ws

    async def owned(self, request, handler):
        stream = request.path.startswith("/ws/")
        token = request.query.get("viewer") if stream else request.headers.get("X-Couchmix-Viewer")
        if not token or token != self.token:
            return web.json_response({"error": "Take over this TV to use its controls."}, status=409)
        if not stream:
            return await handler(request)
        # Let each bridge return its prepared response after releasing the
        # guest resource. aiohttp then performs the normal close handshake.
        task = asyncio.create_task(handler(request))
        self.streams.add(task)
        try:
            return await task
        finally:
            self.streams.discard(task)

    def replay(self):
        lines = list(self.logs)
        for start in range(0, len(lines), 32):
            yield {"state": "log", "lines": lines[start:start + 32]}
        if self.error and self.latest["state"] == "building":
            yield self.error
        yield self.latest

    def broadcast(self, events, reset=False):
        for queue in self.listeners:
            if queue.qsize() + len(events) > queue.maxsize or reset:
                # Replace the stalled tab's backlog with current bounded history.
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait({"state": "history_reset"})
                for event in self.replay():
                    queue.put_nowait(event)
            else:
                for event in events:
                    queue.put_nowait(event)

    def set_publisher(self, publisher):
        reset = bool(self.logs or self.error or self.latest["state"] != "idle")
        self.publisher = publisher
        self.next_line = 0
        self.logs.clear()
        self.latest = {"state": "idle"}
        self.error = None
        self.reload_requested = False
        self.needs_snapshot = True
        return reset

    async def publish(self, request):
        try:
            data = await request.json()
        except (ValueError, UnicodeError, RecursionError):
            raise web.HTTPBadRequest()
        if not valid_event(data):
            raise web.HTTPBadRequest()
        publisher = request.headers.get("X-Couchmix-Session")
        state = data["state"]
        if not publisher or (state != "building" and publisher != self.publisher):
            raise web.HTTPConflict()
        reset = self.set_publisher(publisher) if publisher != self.publisher else False
        self.reload_until = time.monotonic() + 5
        if state == "log":
            # A lost HTTP acknowledgement can cause a batch to be retried.
            start = data.get("start", self.next_line)
            lines = data["lines"][max(0, self.next_line - start):]
            self.next_line = max(self.next_line, start + len(data["lines"]))
            self.logs.extend(lines)
            if lines:
                self.broadcast([{"state": "log", "lines": lines}])
            return web.json_response({})

        if state != "building":
            self.needs_snapshot = False
        # A successful reload is a live notification. A new tab needs only
        # the persistent status and diagnostic, even if it connects much later.
        self.latest = {"state": "idle"} if state == "reloaded" else data
        if state in ("crashed", "build_error"):
            self.error = data
        elif state != "building":
            self.error = None
        if state == "idle":
            self.publisher = None
            self.reload_requested = False
            self.reload_until = 0
        self.broadcast([data], reset)
        return web.json_response({})

    async def reload(self, request):
        if time.monotonic() >= self.reload_until:
            return web.json_response({"error": "Start couchmix dev to reload the project."}, status=409)
        self.reload_requested = True
        return web.json_response({"ok": True})

    async def poll_reload(self, request):
        try:
            data = await request.json() if request.can_read_body else {}
        except (ValueError, UnicodeError, RecursionError):
            raise web.HTTPBadRequest()
        if not isinstance(data, dict) or set(data) - {"follow", "snapshot"}:
            raise web.HTTPBadRequest()
        snapshot = data.get("snapshot")
        if snapshot is not None and not valid_snapshot(snapshot):
            raise web.HTTPBadRequest()
        publisher = request.headers.get("X-Couchmix-Session")
        now = time.monotonic()
        if not publisher or (publisher != self.publisher and now < self.reload_until):
            raise web.HTTPConflict()
        reset = self.set_publisher(publisher) if publisher != self.publisher else False
        self.reload_until = now + 5
        events = []
        if snapshot is not None:
            latest = snapshot[-1]
            first = snapshot[0]
            error = first if first["state"] in ("crashed", "build_error") else None
            if (latest, error) != (self.latest, self.error):
                events = snapshot
                if self.error and latest["state"] == "building" and error is None:
                    events = [{"state": "idle"}, latest]
                self.latest, self.error = latest, error
            self.needs_snapshot = False
        self.broadcast(events, reset)
        requested, self.reload_requested = self.reload_requested, False
        result = {"reload": requested}
        if data.get("follow") is True:
            result["next_line"] = self.next_line
            if self.needs_snapshot:
                result["sync"] = True
        return web.json_response(result)

    async def subscribe(self, request):
        ws = web.WebSocketResponse(max_msg_size=1024, protocols=("couchmix",))
        await ws.prepare(request)
        queue = asyncio.Queue(maxsize=64)
        for event in self.replay():
            queue.put_nowait(event)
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
    if state in ("building", "reloading", "idle"):
        return len(data) == 1
    if state == "reloaded":
        duration = data.get("duration_s")
        return (set(data) == {"state", "duration_s"} and type(duration) in (int, float)
                and 0 <= duration < 1e12)
    if state == "log":
        lines = data.get("lines")
        return (set(data) <= {"state", "lines", "start"}
                and type(data.get("start", 0)) is int and 0 <= data.get("start", 0) < 2**63
                and isinstance(lines, list) and 0 < len(lines) <= 32
                and all(isinstance(line, str) and len(line) <= 1024 for line in lines))
    if state in ("build_error", "crashed"):
        fields = {"state", "message", "file", "line", "snippet", "editor_url"}
        if state == "crashed":
            fields.add("log_tail")
        if state == "crashed" and data.get("building") is True:
            fields.add("building")
        url = data.get("editor_url")
        return (set(data) <= fields
                and ("editor_url" not in data or (isinstance(url, str) and len(url) <= 4096
                     and url.startswith(("vscode://file/", "cursor://file/"))))
                and isinstance(data.get("message"), str) and 0 < len(data["message"]) <= 2048
                and all(isinstance(data.get(key, ""), str) and len(data.get(key, "")) <= 1024
                        for key in ("file", "snippet", "log_tail"))
                and ("line" not in data or (type(data["line"]) is int and data["line"] > 0)))
    return False


def valid_snapshot(events):
    if not isinstance(events, list) or len(events) not in (1, 2):
        return False
    if not all(valid_event(event) and event["state"] in ("idle", "building", "reloading", "crashed", "build_error")
               for event in events):
        return False
    return (len(events) == 1 or
            (events[0]["state"] in ("crashed", "build_error") and events[1]["state"] == "building"))


SESSION = web.AppKey("viewer_session", ViewerSession)


def register(app, owner_file, active_file=None):
    session = app[SESSION] = ViewerSession(owner_file, active_file=active_file)
    app.on_cleanup.append(session.cleanup)
    app.router.add_get("/api/viewer", session.status)
    app.router.add_get("/ws/viewer", session.viewer)
    app.router.add_post("/_dev/open", session.claim)
    app.router.add_post("/_dev/build", session.publish)
    app.router.add_post("/_dev/reload", session.poll_reload)
    app.router.add_post("/api/reload", session.reload)
    app.router.add_get("/ws/dev", session.subscribe)
