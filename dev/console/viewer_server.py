"""Serve the browser TV and bridge its binary WebSockets to the console."""
import argparse
import asyncio
import json
import os
import re
import secrets
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import WSMsgType, web

from viewer_audio import audio
from viewer_controls import register as register_controls
from viewer_session import SESSION, finish_on_eof, register as register_session

WEB = Path(__file__).with_name("viewer")
DEFAULT_CLI = WEB.parents[1] / "couchmix-dev"


def viewer_keys(path):
    """Publish a complete mode-0600 key file, even if two viewers start together."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w") as tmp:
            json.dump({kind: secrets.token_hex(32) for kind in ("host", "browser")}, tmp)
            tmp.flush()
            try:
                os.link(tmp.name, path)
            except FileExistsError:
                pass
    keys = json.loads(path.read_bytes())
    if not isinstance(keys, dict) or any(not re.fullmatch("[0-9a-f]{64}", keys.get(kind, ""))
                                         for kind in ("host", "browser")):
        raise ValueError(f"Invalid viewer keys in {path}")
    return keys


KEYS = web.AppKey("viewer_keys", dict)


@web.middleware
async def loopback_origin(request, handler):
    # A forwarded localhost port is reachable from the user's browser. Check
    # Host on all resources and Origin on upgrades to keep other sites out.
    try:
        host = urlsplit("//" + request.host)
        allowed = host.hostname in {"localhost", "127.0.0.1", "::1"} and not (
            host.username or host.password or host.path or host.query or host.fragment)
    except ValueError:
        allowed = False
    if not allowed:
        raise web.HTTPForbidden()
    host_request = request.path.startswith("/_dev/") or (
        request.path == "/api/stats" and request.query.get("ready") == "1")
    if host_request:
        if "Origin" in request.headers or any(key.lower().startswith("sec-fetch-") for key in request.headers):
            raise web.HTTPForbidden()
        if not secrets.compare_digest(request.headers.get("X-Couchmix-Host", "").encode(),
                                      request.app[KEYS]["host"].encode()):
            raise web.HTTPUnauthorized(headers={"WWW-Authenticate": "Couchmix-Viewer"})
        return await handler(request)
    if request.path.startswith("/ws/") or request.method == "POST":
        if request.headers.get("Origin") != "http://" + request.host:
            raise web.HTTPForbidden()
    if request.path in ("/ws/viewer", "/ws/dev"):
        protocols = request.headers.get("Sec-WebSocket-Protocol", "").split(",")
        if not any(secrets.compare_digest(p.strip().encode(), request.app[KEYS]["browser"].encode())
                   for p in protocols):
            raise web.HTTPForbidden()
    elif request.path == "/api/login" and request.method == "POST":
        return await handler(request)
    elif request.path == "/api/viewer" and request.method == "GET":
        if not secrets.compare_digest(request.headers.get("X-Couchmix-Access", "").encode(),
                                      request.app[KEYS]["browser"].encode()):
            raise web.HTTPForbidden()
    elif request.path.startswith(("/ws/", "/api/")):
        return await request.app[SESSION].owned(request, handler)
    return await handler(request)


async def video(request):
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", request.app[RFB_PORT])
    except OSError:
        raise web.HTTPServiceUnavailable(text="The console display is starting.")
    ws = web.WebSocketResponse(protocols=("binary",), max_msg_size=2 << 20)

    async def from_screen():
        while chunk := await reader.read(65536):
            await ws.send_bytes(chunk)

    async def from_browser():
        async for msg in ws:
            if msg.type != WSMsgType.BINARY:
                await ws.close(code=1003)
                return
            writer.write(msg.data)
            await writer.drain()

    try:
        await ws.prepare(request)
        await finish_on_eof(from_screen(), from_browser(), request.app[SESSION].revoked.wait())
    finally:
        writer.close()
        await writer.wait_closed()
    return ws


async def pads(request):
    try:
        reader, writer = await asyncio.open_unix_connection(request.app[INPUT_SOCKET])
    except OSError:
        raise web.HTTPServiceUnavailable(text="The input service is starting.")
    ws = web.WebSocketResponse(max_msg_size=4096)

    async def replies():
        oversized = False
        while True:
            try:
                line = await reader.readuntil(b"\n")
            except asyncio.LimitOverrunError as error:
                # The delimiter may arrive in a later chunk. Discard this
                # whole record before interpreting the next JSON reply.
                await reader.readexactly(error.consumed)
                oversized = True
                continue
            except asyncio.IncompleteReadError:
                return
            if oversized:
                oversized = False
                continue
            try:
                reply = json.loads(line)
            except (ValueError, UnicodeError, RecursionError):
                continue
            if isinstance(reply, dict) and reply.get("reply_to") == "dev_input" and not reply.get("ok"):
                await ws.send_json({"error": reply.get("error", "Gamepad input failed.")})

    async def reports():
        async for msg in ws:
            try:
                if msg.type != WSMsgType.TEXT:
                    raise ValueError()
                data = json.loads(msg.data)
                if not isinstance(data, dict) or not set(data) <= {"op", "pad", "buttons", "axes"}:
                    raise ValueError()
                if data.get("op") not in ("state", "disconnect") or type(data.get("pad")) is not int:
                    raise ValueError()
                writer.write((json.dumps(dict(data, cmd="dev_input")) + "\n").encode())
                await writer.drain()
            except (ValueError, RecursionError):
                await ws.close(code=1007)
                return

    try:
        await ws.prepare(request)
        await finish_on_eof(replies(), reports(), request.app[SESSION].revoked.wait())
    finally:
        # couchmix-input releases all slots owned by this connection at EOF.
        writer.close()
        await writer.wait_closed()
    return ws


RFB_PORT = web.AppKey("rfb_port", int)
INPUT_SOCKET = web.AppKey("input_socket", Path)


def application(novnc, rfb_port, input_socket, cli_path=DEFAULT_CLI, *, key_file=None, active_file=None):
    app = web.Application(middlewares=[loopback_origin])
    key_file = key_file or Path.home() / "couchmix/.viewer-keys"
    app[KEYS] = viewer_keys(key_file)
    app[RFB_PORT] = rfb_port
    app[INPUT_SOCKET] = input_socket

    async def index(request):
        return web.FileResponse(WEB / "index.html")

    async def login(request):
        session = request.app[SESSION]
        ticket = request.headers.get("X-Couchmix-Launch", "")
        if (not session.launch_ticket or time.monotonic() >= session.launch_expires or
                not secrets.compare_digest(ticket.encode(), session.launch_ticket.encode())):
            raise web.HTTPForbidden()
        session.launch_ticket = None
        return web.json_response({"access": app[KEYS]["browser"]}, headers={"Cache-Control": "no-store"})

    async def font(request):
        name = request.match_info["name"]
        for directory in (Path.home() / "couchmix-launcher/fonts", WEB.parents[2] / "launcher/fonts"):
            source = directory / name
            if source.is_file():
                return web.FileResponse(source)
        raise web.HTTPNotFound()

    app.router.add_get(r"/fonts/{name:Figtree-(?:SemiBold|Bold)\.ttf}", font)
    app.router.add_get("/", index)
    app.router.add_post("/api/login", login)
    app.router.add_static("/tv", WEB)
    for part in ("core", "vendor"):
        app.router.add_static("/novnc/" + part, novnc / part)
    app.router.add_get("/ws/video", video)
    app.router.add_get("/ws/pads", pads)
    app.router.add_get("/ws/audio", audio)
    register_session(app, key_file.with_suffix(".owner"), active_file=active_file)
    register_controls(app, cli_path)
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listen", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5901)
    parser.add_argument("--rfb-port", type=int, default=5902)
    parser.add_argument("--novnc", type=Path, default=Path("/usr/share/novnc"))
    parser.add_argument("--cli", type=Path, default=DEFAULT_CLI,
                        help="path to the guest's couchmix.pyz or couchmix-dev")
    args = parser.parse_args()
    runtime = Path(os.environ["XDG_RUNTIME_DIR"])
    app = application(args.novnc, args.rfb_port, runtime / "couchmix-input.sock", args.cli,
                      active_file=runtime / "viewer/connected")
    if sys.stdout.isatty():
        print(f'Open http://127.0.0.1:{args.port}/#access={app[KEYS]["browser"]}', flush=True)
    web.run_app(app, host=args.listen, port=args.port, shutdown_timeout=1, access_log=None)
