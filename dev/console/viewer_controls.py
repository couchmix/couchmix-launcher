"""HTTP controls for the guest's local compositor and supervisor."""
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import runpy
import socket
import subprocess
import sys
import tempfile
import threading
import time

from aiohttp import web


MODES = {"1080p": ("1920x1080", 1), "4k": ("3840x2160", 2)}


class LocalConsole:
    """Run the same on-console helpers as the CLI directly in this guest."""

    def python(self, script, *args):
        return [sys.executable, "-c", script, *args]

    def ready(self):
        pass

    def __str__(self):
        return "local console"


class ControlRefused(Exception):
    pass


def screen():
    # couchmix-system can expose simulated TV settings. Query the real
    # headless output for the framebuffer noVNC is currently serving.
    result = subprocess.run(["wlr-randr", "--json"], capture_output=True, timeout=3)
    if result.returncode == 0:
        for output in json.loads(result.stdout):
            if output["name"] == "HEADLESS-1" and output.get("enabled"):
                for mode in output.get("modes", ()):
                    if mode.get("current"):
                        return {"mode": f"{mode['width']}x{mode['height']}", "scale": output["scale"]}
    return None


class Controls:
    def __init__(self, cli_path):
        self.cli = runpy.run_path(str(cli_path))
        self.target = LocalConsole()

        # Load the bundled agent's local metrics functions once. Its stdio
        # protocol starts only under __main__; this guest can read /proc,
        # the Wayland output and the supervisor socket directly.
        self.metrics = {"__name__": "viewer_metrics"}
        exec(self.cli["AGENT"], self.metrics)
        self.metrics["screen_now"] = self.current_screen
        self.screen_lock = threading.Lock()
        self.output = None
        self.screen_until = 0

    def current_screen(self):
        with self.screen_lock:
            if time.monotonic() >= self.screen_until:
                try:
                    self.output = screen()
                except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
                    self.output = None
                self.screen_until = time.monotonic() + (30 if self.output else 1)
            return self.output

    def stats(self, retain_sim=False):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(3)
            conn.connect(self.metrics["sock_path"]())
            conn.sendall((json.dumps({"cmd": "status", "retain_sim": retain_sim}) + "\n").encode())
            with conn.makefile("rb") as replies:
                for line in replies:
                    state = json.loads(line)
                    if state.get("reply_to") == "status":
                        break
                else:
                    raise OSError("The supervisor disconnected before sending status.")
        stats = self.metrics["op_stats"]({"pid": state.get("pid"), "window": 5})
        return {"state": state.get("state"), "screen": stats["screen"], "fps": stats.get("fps"),
                "p99_ms": stats.get("p99_ms"), "memory": stats.get("memory")}

    def screenshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "frame.png"
            self.cli["capture_frame"](self.target, path)
            return path.read_bytes()

    def home(self):
        with closing(self.cli["Agent"](self.target)) as agent:
            state = agent.sup("status").get("state")
            command = {"paused": "resume", "running": "home"}.get(state)
            if not command or not agent.sup(command).get("ok"):
                raise ControlRefused("Home requires a running or paused game.")
        return {"ok": True}

    def reset_save(self):
        with closing(self.cli["Agent"](self.target)) as agent:
            status = agent.sup("status")
            launch_id = status.get("launch_id")
            if status.get("state") not in ("running", "paused") or status.get("game") or not launch_id:
                raise ControlRefused("An active dev cart is required.")
            mark = agent.mark()
            reply = agent.sup("reset_dev_save", launch_id=launch_id)
            if not reply.get("ok"):
                raise ControlRefused("The dev cart could not be reset.")
            result = agent.wait(lambda m: m.get("event") == "dev_save_reset" and
                                m.get("launch_id") == launch_id, mark, reply["within_s"] + 5)
            if result is None:
                raise ControlRefused("The console did not confirm a save reset.")
            if not result.get("ok"):
                raise ControlRefused(result.get("error", "The dev cart could not be reset."))
            return {"ok": True, "had_save": result["had_save"]}

    def display(self, mode):
        resolution, scale = MODES[mode]
        result = subprocess.run(["wlr-randr", "--output", "HEADLESS-1", "--custom-mode",
                                 resolution + "@60Hz", "--scale", str(scale)],
                                capture_output=True, timeout=5)
        if result.returncode:
            raise ControlRefused("The compositor refused the display mode.")
        with self.screen_lock:
            self.screen_until = 0
        return {"ok": True, "mode": resolution, "scale": scale}


def register(app, cli_path):
    controls = Controls(cli_path)
    capture_lock = threading.Lock()

    def capture():
        try:
            return controls.screenshot()
        finally:
            capture_lock.release()

    async def handle(request):
        name = request.path.rsplit("/", 1)[1]
        # Keep metrics and video available throughout boot. Only the CLI's
        # startup probe waits for labwc to see the first launcher frame.
        if name == "stats" and request.query.get("ready") == "1":
            marker = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp/xdg")) / "launcher-mapped"
            if not marker.is_file():
                return web.json_response({"error": "Waiting for the first launcher frame."}, status=503)
        params = {}
        if (name == "stats" and request.query.get("ready") == "1"
                and request.headers.get("X-Couchmix-Dev") == "1" and "Origin" not in request.headers
                and not any(key.lower().startswith("sec-fetch-") for key in request.headers)):
            params["retain_sim"] = True
        if request.method == "POST":
            if request.headers.get("Origin") != "http://" + request.host:
                return web.json_response({"error": "Same-origin requests required."}, status=403)
            if request.can_read_body:
                if request.content_type != "application/json":
                    return web.json_response({"error": "Expected application/json."}, status=415)
                try:
                    params = await request.json()
                except (ValueError, LookupError, RecursionError):
                    return web.json_response({"error": "Invalid JSON."}, status=400)
            if name == "display":
                if (not isinstance(params, dict) or set(params) != {"mode"}
                        or not isinstance(params["mode"], str) or params["mode"] not in MODES):
                    return web.json_response({"error": "Choose 1080p or 4k."}, status=400)
            elif params != {}:
                return web.json_response({"error": "This control takes no parameters."}, status=400)
        try:
            if name == "screenshot":
                site = request.headers.get("Sec-Fetch-Site")
                origin = request.headers.get("Origin")
                if site not in (None, "none", "same-origin") or origin not in (None, "http://" + request.host):
                    raise web.HTTPForbidden()
                if not capture_lock.acquire(blocking=False):
                    return web.json_response({"error": "Another capture is in progress."}, status=429)
                action = capture
            else:
                action = getattr(controls, name.replace("-", "_"))
            result = await asyncio.to_thread(action, **params)
        except ControlRefused as error:
            return web.json_response({"error": str(error)}, status=409)
        except (OSError, subprocess.TimeoutExpired, controls.cli["Fail"]):
            return web.json_response({"error": "The guest console is unavailable."}, status=503)
        headers = {"Cache-Control": "no-store"}
        if name == "screenshot":
            headers["Cross-Origin-Resource-Policy"] = "same-origin"
            return web.Response(body=result, content_type="image/png", headers=headers)
        return web.json_response(result, headers=headers)

    for name in ("stats", "screenshot"):
        app.router.add_get("/api/" + name, handle)
    for name in ("home", "reset-save", "display"):
        app.router.add_post("/api/" + name, handle)
