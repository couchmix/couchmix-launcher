"""Serve the browser TV and bridge its binary WebSockets to the console."""
import argparse
import asyncio
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import WSMsgType, web

from viewer_audio import audio
from viewer_controls import register as register_controls
from viewer_paired_tv import register as register_paired_tv
from viewer_session import SESSION, finish_on_eof, register as register_session

WEB = Path(__file__).with_name("viewer")
DEFAULT_CLI = WEB.parents[1] / "couchmix-dev"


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
    if request.path in ("/_dev/build", "/_dev/open", "/_dev/reload"):
        if ("Origin" in request.headers or request.headers.get("X-Couchmix-Dev") != "1"
                or any(key.lower().startswith("sec-fetch-") for key in request.headers)):
            raise web.HTTPForbidden()
        return await handler(request)
    protected = request.path.startswith("/ws/") or (request.method == "POST" and request.path != "/_dev/tv")
    if protected and request.headers.get("Origin") != "http://" + request.host:
        raise web.HTTPForbidden()
    if request.path in ("/ws/pads", "/ws/audio", "/ws/video") or (
            request.method == "POST" and request.path.startswith("/api/")):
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
        while line := await reader.readline():
            reply = json.loads(line)
            if reply.get("reply_to") == "dev_input" and not reply.get("ok"):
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
            except ValueError:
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


def application(novnc, rfb_port, input_socket, cli_path=DEFAULT_CLI):
    app = web.Application(middlewares=[loopback_origin])
    app[RFB_PORT] = rfb_port
    app[INPUT_SOCKET] = input_socket

    async def index(request):
        return web.FileResponse(WEB / "index.html")

    async def font(request):
        name = request.match_info["name"]
        for directory in (Path.home() / "couchmix-launcher/fonts", WEB.parents[2] / "launcher/fonts"):
            source = directory / name
            if source.is_file():
                return web.FileResponse(source)
        raise web.HTTPNotFound()

    app.router.add_get(r"/fonts/{name:Figtree-(?:SemiBold|Bold)\.ttf}", font)
    app.router.add_get("/", index)
    app.router.add_static("/tv", WEB)
    for part in ("core", "vendor"):
        app.router.add_static("/novnc/" + part, novnc / part)
    app.router.add_get("/ws/video", video)
    app.router.add_get("/ws/pads", pads)
    app.router.add_get("/ws/audio", audio)
    register_session(app)
    register_controls(app, cli_path)
    register_paired_tv(app)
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
    web.run_app(application(args.novnc, args.rfb_port, runtime / "couchmix-input.sock", args.cli),
                host=args.listen, port=args.port, shutdown_timeout=1)
