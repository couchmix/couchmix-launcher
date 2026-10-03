#!/usr/bin/env python3
"""Stand-in launcher for Couchmix milestone 001.

A fullscreen pygame window with a cart list and a Home menu. It reads every
gamepad even while the game has focus (SDL ignores unfocused gamepad input
unless SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS=1), so it can catch the Home
button. Everything else goes through the supervisor socket.

Controls: d-pad or arrows to move, A or Enter to choose, B or Escape to go
back, Home (Guide) or F1 to open the Home menu.
"""

import argparse
import json
import os
import queue
import socket
import threading
import time

# Both must be set before SDL initializes.
os.environ.setdefault("SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", "1")
os.environ.setdefault("SDL_VIDEO_WAYLAND_WMCLASS", "couchmix-launcher")
os.environ.setdefault("SDL_VIDEO_X11_WMCLASS", "couchmix-launcher")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import pygame  # noqa: E402
from pygame._sdl2 import controller  # noqa: E402

BG = (18, 20, 28)
FG = (235, 235, 240)
DIM = (130, 135, 150)
ACCENT = (255, 196, 64)
WARN = (255, 110, 90)

REASONS = {
    "hang": "stopped responding",
    "launch_timeout": "took too long to start",
    "oom": "ran out of memory",
    "trap": "crashed",
    "crashed": "crashed",
    "load_failed": "could not be loaded",
    "force_quit": "was force quit",
    "quit_timeout": "did not quit in time and was stopped",
    "malformed": "is not a valid cartridge",
    "cart_too_large": "is too large",
    "memory_over_budget": "needs more memory than this console allows",
    "repeated_failures": "keeps failing, so it was blocked",
}


class Client:
    """Line-delimited JSON over the supervisor socket, reconnecting forever."""

    def __init__(self, path, inbox):
        self.path = path
        self.inbox = inbox
        self.sock = None
        self.lock = threading.Lock()
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(self.path)
            except OSError:
                time.sleep(0.5)
                continue
            with self.lock:
                self.sock = s
            self.inbox.put({"event": "connected"})
            buf = b""
            while True:
                try:
                    data = s.recv(65536)
                except OSError:
                    data = b""
                if not data:
                    break
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    try:
                        self.inbox.put(json.loads(line))
                    except ValueError:
                        pass
            with self.lock:
                self.sock = None
            self.inbox.put({"event": "disconnected"})
            time.sleep(0.5)

    def send(self, **msg):
        msg.setdefault("t", time.monotonic())
        with self.lock:
            if not self.sock:
                return False
            try:
                self.sock.sendall((json.dumps(msg) + "\n").encode())
                return True
            except OSError:
                return False


class Launcher:
    def __init__(self, args):
        self.args = args
        self.inbox = queue.Queue()
        self.client = Client(args.socket, self.inbox)
        os.makedirs(args.results, exist_ok=True)
        self.log_f = open(os.path.join(args.results, "launcher.jsonl"), "a", buffering=1)
        self.connected = False
        self.carts = []
        self.sel = 0
        self.state = "idle"
        self.cart = None
        self.menu_sel = 0
        self.message = None
        self.pads = {}
        self.pending_paint = None  # log the first paint after this state change

    def log(self, kind, **fields):
        self.log_f.write(json.dumps({"t": time.monotonic(), "kind": kind, **fields}) + "\n")

    # ── input ──
    def press(self, action, source):
        t = time.monotonic()
        if action == "home":
            self.log("home_press", source=source, state=self.state)
            if self.state in ("running", "launching"):
                self.client.send(cmd="home", t=t)
            elif self.state == "paused":
                self.client.send(cmd="resume", t=t)
            return
        # The game owns every other input while it is in front.
        if self.state in ("running", "launching"):
            return
        if self.state == "paused":
            items = self.menu_items()
            if action == "up":
                self.menu_sel = (self.menu_sel - 1) % len(items)
            elif action == "down":
                self.menu_sel = (self.menu_sel + 1) % len(items)
            elif action == "back":
                self.log("resume_press", source=source)
                self.client.send(cmd="resume", t=t)
            elif action == "confirm":
                cmd = items[self.menu_sel][1]
                if cmd == "resume":
                    self.log("resume_press", source=source)
                self.client.send(cmd=cmd, t=t)
            return
        if not self.carts:
            return
        if action == "up":
            self.sel = (self.sel - 1) % len(self.carts)
        elif action == "down":
            self.sel = (self.sel + 1) % len(self.carts)
        elif action == "confirm":
            self.message = None
            self.log("launch_press", cart=self.carts[self.sel])
            self.client.send(cmd="launch", cart=self.carts[self.sel])

    def menu_items(self):
        return [("Resume", "resume"), ("Quit to library", "quit"), ("Force quit", "force_quit")]

    def handle_pygame(self, ev):
        if ev.type == pygame.QUIT:
            return False
        if ev.type == pygame.KEYDOWN:
            keymap = {pygame.K_UP: "up", pygame.K_DOWN: "down", pygame.K_RETURN: "confirm",
                      pygame.K_ESCAPE: "back", pygame.K_F1: "home", pygame.K_HOME: "home"}
            if ev.key in keymap:
                self.press(keymap[ev.key], "keyboard")
        elif ev.type == pygame.CONTROLLERDEVICEADDED:
            c = controller.Controller(ev.device_index)
            self.pads[c.as_joystick().get_instance_id()] = c
            self.log("pad_added", name=c.name)
        elif ev.type == pygame.CONTROLLERDEVICEREMOVED:
            c = self.pads.pop(ev.instance_id, None)
            self.log("pad_removed", name=c.name if c else None)
        elif ev.type == pygame.CONTROLLERBUTTONDOWN:
            btnmap = {pygame.CONTROLLER_BUTTON_DPAD_UP: "up",
                      pygame.CONTROLLER_BUTTON_DPAD_DOWN: "down",
                      pygame.CONTROLLER_BUTTON_A: "confirm",
                      pygame.CONTROLLER_BUTTON_B: "back",
                      pygame.CONTROLLER_BUTTON_GUIDE: "home"}
            self.log("pad_button", button=ev.button, focused=pygame.key.get_focused())
            if ev.button in btnmap:
                self.press(btnmap[ev.button], f"pad{ev.instance_id}")
        elif ev.type == pygame.WINDOWFOCUSGAINED:
            self.log("focus_gained", state=self.state)
        elif ev.type == pygame.WINDOWFOCUSLOST:
            self.log("focus_lost", state=self.state)
        return True

    def handle_msg(self, msg):
        ev = msg.get("event")
        if ev == "connected":
            self.connected = True
            self.client.send(cmd="list")
            self.client.send(cmd="status")
        elif ev == "disconnected":
            self.connected = False
        elif ev == "state":
            self.state = msg["state"]
            self.cart = msg.get("cart")
            self.menu_sel = 0
            self.pending_paint = self.state
            self.log("state", state=self.state)
        elif ev in ("terminated", "rejected"):
            reason = msg.get("reason")
            if reason not in ("quit", "exited"):
                why = REASONS.get(reason, reason)
                self.message = f"{msg.get('cart')} {why}."
                if msg.get("detail"):
                    self.message += f" ({msg['detail']})"
            self.client.send(cmd="list")
        elif msg.get("reply_to") == "list" and msg.get("ok"):
            self.carts = msg["carts"]
            self.sel = min(self.sel, max(0, len(self.carts) - 1))
        elif msg.get("reply_to") == "status" and msg.get("ok"):
            self.state = msg["state"]
            self.cart = msg.get("cart")
        elif msg.get("reply_to") and not msg.get("ok"):
            self.message = msg.get("detail") or msg.get("error")

    # ── drawing ──
    def draw(self, screen, fonts):
        big, mid, small = fonts
        screen.fill(BG)
        w, h = screen.get_size()
        x = int(w * 0.08)
        y = int(h * 0.08)
        screen.blit(big.render("Couchmix", True, FG), (x, y))
        status = "connected" if self.connected else "waiting for supervisor..."
        screen.blit(small.render(status, True, DIM), (x, y + big.get_height()))
        y += int(big.get_height() * 1.8)

        if self.state == "paused":
            screen.blit(mid.render(f"Paused: {self.cart}", True, DIM), (x, y))
            y += int(mid.get_height() * 1.6)
            for i, (label, _) in enumerate(self.menu_items()):
                color = ACCENT if i == self.menu_sel else FG
                prefix = "> " if i == self.menu_sel else "  "
                screen.blit(mid.render(prefix + label, True, color), (x, y))
                y += int(mid.get_height() * 1.3)
        elif self.state in ("running", "launching"):
            screen.blit(mid.render(f"{self.state.title()}: {self.cart}", True, DIM), (x, y))
        else:
            for i, cart in enumerate(self.carts):
                color = ACCENT if i == self.sel else FG
                prefix = "> " if i == self.sel else "  "
                screen.blit(mid.render(prefix + cart, True, color), (x, y))
                y += int(mid.get_height() * 1.3)
        if self.message:
            screen.blit(small.render(self.message, True, WARN), (x, h - int(h * 0.1)))

    def run(self):
        pygame.init()
        controller.init()
        flags = 0 if self.args.windowed else pygame.FULLSCREEN
        size = (1280, 720) if self.args.windowed else (0, 0)
        screen = pygame.display.set_mode(size, flags)
        pygame.display.set_caption("Couchmix")
        pygame.mouse.set_visible(False)
        h = screen.get_height()
        fonts = [pygame.font.Font(None, max(12, int(h * f))) for f in (0.11, 0.06, 0.035)]
        self.log("launcher_start", size=screen.get_size(), driver=pygame.display.get_driver())
        clock = pygame.time.Clock()
        running = True
        dirty = True
        while running:
            for ev in pygame.event.get():
                running = self.handle_pygame(ev) and running
                dirty = True
            while True:
                try:
                    self.handle_msg(self.inbox.get_nowait())
                    dirty = True
                except queue.Empty:
                    break
            # Draw only when something changed, and never while a game is in
            # front: a hidden launcher redrawing 1080p at 60fps cost games on
            # the Pi 5 two thirds of their frame rate (a Godot cart went from
            # 27 fps to 9). Input is still polled at 60Hz, so Home stays quick.
            if self.state in ("running", "launching"):
                self.pending_paint = None
                dirty = False
            elif dirty:
                self.draw(screen, fonts)
                pygame.display.flip()
                if self.pending_paint:
                    self.log("painted", state=self.pending_paint)
                    self.pending_paint = None
                dirty = False
            clock.tick(60)


def main():
    rt = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--socket", default=os.path.join(rt, "couchmix.sock"))
    p.add_argument("--results", default=os.path.expanduser("~/couchmix/results"))
    p.add_argument("--windowed", action="store_true")
    Launcher(p.parse_args()).run()


if __name__ == "__main__":
    main()
