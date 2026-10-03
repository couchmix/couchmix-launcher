#!/usr/bin/env python3
"""Stand-in launcher for Couchmix milestones 001 and 002.

A fullscreen pygame window with a cart list and a Home menu. It reads every
gamepad even while the game has focus (SDL ignores unfocused gamepad input
unless SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS=1), so it can catch the Home
button. Everything else goes through the supervisor socket.

Controls: d-pad or arrows to move, A or Enter to choose, B or Escape to go
back, Home (Guide) or F1 to open the Home menu. A pad without a Home button
opens it by holding Start for 2 s.

Player slots: pads are numbered in connection order, keyed by the same
identity the runner uses (the input node's uniq, else its phys), and the
table goes to the supervisor, which hands it to the next game.
"""

import argparse
import ctypes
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
# The same input setup the supervisor gives games: evdev only, and the bottom
# face button is A whatever its label, so confirm is the same button here as
# in a game.
os.environ.setdefault("SDL_JOYSTICK_HIDAPI", "0")
os.environ.setdefault("SDL_GAMECONTROLLER_USE_BUTTON_LABELS", "0")

import pygame  # noqa: E402
from pygame._sdl2 import controller  # noqa: E402

BG = (18, 20, 28)
FG = (235, 235, 240)
DIM = (130, 135, 150)
ACCENT = (255, 196, 64)
WARN = (255, 110, 90)

MAX_SLOTS = 4
LOST_AFTER_S = 0.5  # a pad that streams and goes this quiet has dropped
HOME_HOLD_S = 2.0  # hold Start this long on a pad with no Home button


def _sdl():
    """The SDL pygame already loaded, for the calls pygame doesn't wrap."""
    for name in ("libSDL2-2.0.so.0", "libSDL2.so"):
        try:
            lib = ctypes.CDLL(name)
            lib.SDL_JoystickPathForIndex.restype = ctypes.c_char_p
            lib.SDL_JoystickPathForIndex.argtypes = [ctypes.c_int]
            return lib
        except (OSError, AttributeError):
            pass
    return None


SDL = _sdl()


def clean_key(key):
    """Match pad_key_clean() in the runner (src/pad_slots.h)."""
    out = []
    for ch in key:
        if ch <= " " or ch in ",=" or ch == "\x7f":
            out.append("_")
        else:
            out.append(ch.lower())
    return "".join(out)[:63]


def read_sys(path):
    try:
        with open(path) as f:
            return f.readline().strip()
    except OSError:
        return ""


def pad_identity(device_index, instance_id):
    """(key, event node) for a pad: the same key the runner computes."""
    node = None
    if SDL:
        path = SDL.SDL_JoystickPathForIndex(device_index)
        if path and path.startswith(b"/dev/input/") and b"/" not in path[11:]:
            node = path[11:].decode()
    key = ""
    if node:
        key = read_sys(f"/sys/class/input/{node}/device/uniq") or \
            read_sys(f"/sys/class/input/{node}/device/phys")
    return clean_key(key) if key else f"sdl-{instance_id}", node


def battery(node):
    """The pad's battery from sysfs, or None. SDL's evdev backend has none.

    The power supply hangs off the HID device, two levels up from the input
    node. hid-playstation gives a percentage; hid-nintendo only a level.
    """
    if not node:
        return None
    base = f"/sys/class/input/{node}/device/device/power_supply"
    try:
        supply = sorted(os.listdir(base))[0]
    except (OSError, IndexError):
        return None
    cap = read_sys(f"{base}/{supply}/capacity")
    level = read_sys(f"{base}/{supply}/capacity_level")
    status = read_sys(f"{base}/{supply}/status")
    text = f"{cap}%" if cap else (level.lower() if level and level != "Unknown" else "")
    if status == "Charging":
        text += " charging"
    return text or None


# Player LEDs, the way each console family numbers players. A pad's LED class
# devices hang off its HID device and are renamed on every reconnect, so they
# are found from the pad's current input node each time.
PLAYER_LEDS = {
    4: [{1}, {2}, {3}, {4}],                    # Switch: one LED per player
    5: [{3}, {2, 4}, {1, 3, 5}, {1, 2, 4, 5}],  # DualSense, as on a PS5
}
LIGHTBAR = [(0, 0, 64), (64, 0, 0), (0, 64, 0), (32, 0, 32)]  # DualShock 4, as on a PS4


def write_sys(path, value):
    try:
        with open(path, "w") as f:
            f.write(str(value))
        return True
    except OSError:
        return False


def set_pad_leds(node, slot):
    """Show the pad's player number on its LEDs. Needs the udev rule in
    spike/pi/setup.sh; without it the kernel's own numbering stays."""
    if not node:
        return False
    base = f"/sys/class/input/{node}/device/device/leds"
    try:
        leds = os.listdir(base)
    except OSError:
        return False
    players = sorted((l for l in leds if ":player-" in l), key=lambda l: int(l.rsplit("-", 1)[1]))
    ok = False
    if players and len(players) in PLAYER_LEDS and slot < len(PLAYER_LEDS[len(players)]):
        lit = PLAYER_LEDS[len(players)][slot]
        for i, led in enumerate(players, 1):
            ok = write_sys(f"{base}/{led}/brightness", 1 if i in lit else 0) or ok
    colors = {l.rsplit(":", 1)[-1]: l for l in leds if l.rsplit(":", 1)[-1] in ("red", "green", "blue")}
    if len(colors) == 3 and slot < len(LIGHTBAR):
        for name, v in zip(("red", "green", "blue"), LIGHTBAR[slot]):
            ok = write_sys(f"{base}/{colors[name]}/brightness", v) or ok
    return ok


class PadWatch:
    """Notices a pad that stopped talking before the kernel does.

    A Bluetooth pad that goes out of range or loses power stays "connected"
    until the link supervision timeout, 20 s by the spec, and the game holds
    its last input all that time. Switch and PlayStation pads send reports
    continuously even when untouched (through their motion-sensor node), so
    silence from one of them means it's gone. Pads that only report on
    change (Xbox, uinput) never stream, and only the kernel can call them.
    """

    def __init__(self):
        self.nodes = {}  # key -> [InputDevice]
        self.last = {}  # key -> monotonic of the last event
        self.streaming = {}  # key -> recent event times, to tell streamers
        self.lost = set()

    def watch(self, key, node):
        try:
            from evdev import InputDevice, ecodes
        except ImportError:
            return
        if not node or key in self.nodes:
            return
        devs = []
        for n in os.listdir("/sys/class/input"):
            if not n.startswith("event"):
                continue
            # Only the pad's motion-sensor node, which shares its key: that's
            # the one that streams while nobody touches the pad. A pad that
            # has none is never judged by silence.
            k = read_sys(f"/sys/class/input/{n}/device/uniq") or \
                read_sys(f"/sys/class/input/{n}/device/phys")
            if k and clean_key(k) == key:
                try:
                    d = InputDevice(f"/dev/input/{n}")
                except OSError:
                    continue
                if ecodes.INPUT_PROP_ACCELEROMETER in d.input_props():
                    devs.append(d)
                else:
                    d.close()
        self.nodes[key] = devs
        self.last[key] = time.monotonic()
        self.streaming[key] = []

    def forget(self, key):
        for d in self.nodes.pop(key, []):
            try:
                d.close()
            except OSError:
                pass
        self.last.pop(key, None)
        self.streaming.pop(key, None)
        self.lost.discard(key)

    def poll(self):
        """Read what's waiting. Returns ([newly lost keys], [keys back])."""
        now = time.monotonic()
        lost, back = [], []
        for key, devs in self.nodes.items():
            got = False
            for d in devs:
                try:
                    while d.read_one() is not None:
                        got = True
                except (BlockingIOError, OSError):
                    pass
            if got:
                self.last[key] = now
                times = self.streaming[key]
                times.append(now)
                del times[:-30]
                if key in self.lost:
                    self.lost.discard(key)
                    back.append(key)
            elif key not in self.lost and self.streams(key) and now - self.last[key] > LOST_AFTER_S:
                self.lost.add(key)
                lost.append(key)
        return lost, back

    def streams(self, key):
        # Input in 30 polls within a second at the launcher's 60 Hz: the
        # sensor streams, so silence means something.
        times = self.streaming.get(key) or []
        return len(times) >= 30 and times[-1] - times[0] < 1.0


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
        self.pads = {}  # SDL instance id -> {"c": Controller, "key": ..., "node": ..., "start": t}
        self.slots = {}  # slot -> key; in the library the launcher numbers players
        self.pending_paint = None  # log the first paint after this state change
        self.game_slots = {}  # the runner's slots while a game runs
        self.watch = PadWatch()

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
            self.client.send(cmd="launch", cart=self.carts[self.sel],
                             pads={str(s): k for s, k in self.slots.items()})

    # ── player slots ──
    def connected_keys(self):
        return {p["key"] for p in self.pads.values()}

    def assign_slot(self, key):
        """Connection order: a known key keeps its slot, else the lowest free."""
        if self.state in ("running", "launching", "paused"):
            return None  # the game numbers pads while it runs
        for slot, k in self.slots.items():
            if k == key:
                return slot
        for slot in range(MAX_SLOTS):
            if slot not in self.slots:
                self.slots[slot] = key
                self.push_slots()
                return slot
        return None

    def release_slot(self, key):
        if self.state in ("running", "launching", "paused"):
            return
        for slot, k in list(self.slots.items()):
            if k == key:
                del self.slots[slot]
                self.push_slots()

    def adopt_game_slots(self, slots):
        """Back in the library: keep the game's numbering for pads still here."""
        here = self.connected_keys()
        self.slots = {int(s): v["key"] for s, v in slots.items() if v["key"] in here}
        for key in sorted(here - set(self.slots.values())):
            self.assign_slot(key)
        self.push_slots()

    def push_slots(self):
        self.client.send(cmd="set_pads", pads={str(s): k for s, k in self.slots.items()})
        self.show_slots(self.slots)

    def show_slots(self, slots):
        """Light each connected pad's LEDs for its slot ({slot: key})."""
        by_key = {p["key"]: p for p in self.pads.values()}
        for slot, key in slots.items():
            pad = by_key.get(key)
            if pad and pad.get("shown") != int(slot):
                if set_pad_leds(pad["node"], int(slot)):
                    pad["shown"] = int(slot)
                    self.log("pad_leds", key=key, slot=int(slot))

    def check_home_hold(self):
        """Home for pads without one: Start held for HOME_HOLD_S."""
        now = time.monotonic()
        for iid, pad in self.pads.items():
            if pad["start"] is not None and now - pad["start"] >= HOME_HOLD_S:
                pad["start"] = None  # once per hold
                self.press("home", f"pad{iid}-start-hold")
                return True
        return False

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
            iid = c.as_joystick().get_instance_id()
            key, node = pad_identity(ev.device_index, iid)
            try:
                has_home = "guide" in c.get_mapping()
            except Exception:
                has_home = True
            self.pads[iid] = {"c": c, "key": key, "node": node, "start": None,
                              "has_home": has_home}
            self.watch.watch(key, node)
            slot = self.assign_slot(key)
            self.log("pad_added", name=c.name, key=key, node=node, slot=slot)
        elif ev.type == pygame.CONTROLLERDEVICEREMOVED:
            pad = self.pads.pop(ev.instance_id, None)
            if pad:
                self.release_slot(pad["key"])
                self.watch.forget(pad["key"])
                if self.state == "running":
                    self.client.send(cmd="pad_lost", key=pad["key"], why="removed")
            self.log("pad_removed", name=pad["c"].name if pad else None,
                     key=pad["key"] if pad else None)
        elif ev.type == pygame.CONTROLLERBUTTONDOWN:
            btnmap = {pygame.CONTROLLER_BUTTON_DPAD_UP: "up",
                      pygame.CONTROLLER_BUTTON_DPAD_DOWN: "down",
                      pygame.CONTROLLER_BUTTON_A: "confirm",
                      pygame.CONTROLLER_BUTTON_B: "back",
                      pygame.CONTROLLER_BUTTON_GUIDE: "home"}
            self.log("pad_button", button=ev.button, focused=pygame.key.get_focused())
            pad = self.pads.get(ev.instance_id)
            if pad and ev.button == pygame.CONTROLLER_BUTTON_START and not pad["has_home"]:
                pad["start"] = time.monotonic()
            if ev.button in btnmap:
                self.press(btnmap[ev.button], f"pad{ev.instance_id}")
        elif ev.type == pygame.CONTROLLERBUTTONUP:
            pad = self.pads.get(ev.instance_id)
            if pad and ev.button == pygame.CONTROLLER_BUTTON_START:
                pad["start"] = None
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
        elif ev == "slots":
            self.game_slots = msg.get("slots", {})
            self.show_slots({int(s): v["key"] for s, v in self.game_slots.items() if v["connected"]})
        elif ev == "state":
            if msg["state"] == "idle" and self.state != "idle" and self.game_slots:
                self.state = "idle"
                self.adopt_game_slots(self.game_slots)
                self.game_slots = {}
            self.state = msg["state"]
            self.cart = msg.get("cart")
            self.menu_sel = 0
            self.pending_paint = self.state
            self.log("state", state=self.state)
        elif ev == "pad_lost":
            slot = msg.get("slot")
            who = f"Player {slot + 1}'s controller" if slot is not None else "A controller"
            self.message = f"{who} disconnected. Reconnect it, then Resume."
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
            # A restarted launcher picks the numbering back up from the
            # supervisor, which kept it.
            if self.state == "idle":
                self.adopt_game_slots(msg.get("slots") or {})
            else:
                self.game_slots = msg.get("slots") or {}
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
            # Controllers, by player slot.
            y += int(small.get_height())
            by_key = {p["key"]: p for p in self.pads.values()}
            for slot in sorted(self.slots):
                pad = by_key.get(self.slots[slot])
                if not pad:
                    continue
                text = f"P{slot + 1}  {pad['c'].name}"
                bat = battery(pad["node"])
                if bat:
                    text += f"  ·  battery {bat}"
                screen.blit(small.render(text, True, DIM), (x, y))
                y += int(small.get_height() * 1.2)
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
            if self.check_home_hold():
                dirty = True
            lost, back = self.watch.poll()
            for key in lost:
                self.log("pad_silent", key=key)
                if self.state == "running":
                    self.client.send(cmd="pad_lost", key=key, why="silent")
            for key in back:
                self.log("pad_back", key=key)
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
