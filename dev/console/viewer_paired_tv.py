"""Only the foreground developer CLI can offer an already-pinned TV for a push."""
import re
import time

from aiohttp import web


class PairedTV:
    def __init__(self):
        self.clear()

    def clear(self):
        self.token = self.offer = self.requested = self.result = None
        self.expires = 0

    def expire(self):
        if self.token and time.monotonic() >= self.expires:
            self.clear()

    async def host(self, request):
        # The custom header preflights cross-origin browser requests. Reject
        # every browser Origin, including null, plus fetch metadata. Never
        # expose the host token or offer through a browser endpoint.
        token = request.headers.get("X-Couchmix-Dev", "")
        if ("Origin" in request.headers or any(k.lower().startswith("sec-fetch-") for k in request.headers)
                or not re.fullmatch(r"[0-9a-f]{64}", token)):
            raise web.HTTPForbidden()
        try:
            data = await request.json()
        except (ValueError, LookupError, RecursionError):
            raise web.HTTPBadRequest()
        self.expire()
        if self.token and token != self.token:
            raise web.HTTPConflict()
        if data == {"close": True}:
            self.clear()
            return web.json_response({})
        if not isinstance(data, dict) or set(data) != {"offer", "result"}:
            raise web.HTTPBadRequest()
        offer, result = data["offer"], data["result"]
        if offer is not None and not (isinstance(offer, str) and re.fullmatch(r"[0-9a-f]{32}", offer)):
            raise web.HTTPBadRequest()
        if result is not None and not (isinstance(result, dict) and set(result) == {"id", "ok"}
                                       and isinstance(result["id"], str) and re.fullmatch(r"[0-9a-f]{32}", result["id"])
                                       and isinstance(result["ok"], bool)):
            raise web.HTTPBadRequest()
        if self.requested and self.requested != offer:
            self.result = "pushed" if result and result["id"] == self.requested and result["ok"] else "failed"
            self.requested = None
        self.offer, self.token = offer, token
        self.expires = time.monotonic() + 4
        return web.json_response({"push": self.requested})

    async def browser(self, request):
        if request.method == "POST":
            if request.headers.get("Origin") != "http://" + request.host:
                raise web.HTTPForbidden()
            if await request.read():
                return web.json_response({"error": "This control takes no parameters."}, status=400)
        self.expire()
        if request.method == "POST":
            if not self.offer or self.requested:
                return web.json_response({"error": "No push is available."}, status=409)
            self.requested = self.offer
            self.result = None
        state = self.result or "ready"
        if not self.offer:
            state = "offline"
        elif self.requested:
            state = "pushing"
        return web.json_response({"state": state}, headers={"Cache-Control": "no-store"})


def register(app):
    tv = PairedTV()
    app.router.add_post("/_dev/tv", tv.host)
    app.router.add_get("/api/push-tv", tv.browser)
    app.router.add_post("/api/push-tv", tv.browser)
