#!/usr/bin/env python3
"""Drives the launcher in the Docker sim under headless labwc (run.sh) and
checks it. Screenshots are grim's, of the whole 1920x1080 output.

  screens  against console/tests/fake_library_supervisor.py and couchmix-bt's
           fake backend, with presses from a fake couchmix-input socket:
           every screen, screenshotted, in light or dark (--appearance,
           which run.sh starts the launcher in).
  real     against the real supervisor, couchmix-input (no pads: no /dev)
           and runner: start probe.cmx from home (keys through wtype),
           then Home and Resume (A on it, or through the supervisor
           socket), timing Home to the painted home screen and checking
           nothing is drawn while the game is in front; Close game from
           its Options.
  systemd  under the user manager, with the unit from launcher/systemd
           (after console/sim/systemd-run-checks.sh; see init.sh): kill and
           restart, a restart while a game is in front, and Home the
           moment one has drawn its first frame.
  design   against the fake's design seed: the screens the milestone 014
           mockups draw, in light and dark, each beside its mockup.

Writes the screenshots and summary.json to --out; exits non-zero if a
check fails.
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from couchmix_launcher import library_ui as lib  # noqa: E402
from couchmix_launcher import osk  # noqa: E402
from couchmix_launcher import profiles as prof  # noqa: E402
from couchmix_launcher.theme import THEMES  # noqa: E402


def read_jsonl(path, since=0.0):
    out = []
    try:
        with open(path) as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("t", 0) >= since:
                    out.append(e)
    except FileNotFoundError:
        pass
    return out


def typed_back(log_path, input_path):
    """What the presses logged while the password keyboard was up spell,
    replayed on a keyboard of its own: each time it was up, from the
    launcher's log (pad_button) and from couchmix-input's (press, cut to the
    same times). Milestone 018's review: they spelled the password exactly,
    so the check for it in the logs has to look past the literal string."""
    recs = read_jsonl(log_path)
    windows, start = [], None
    for r in recs:
        if r.get("kind") == "wifipass_open":
            start = r["t"]
        elif start is not None and r.get("kind") in ("wifipass_close", "screen"):
            windows.append((start, r["t"]))
            start = None

    def replay(presses):
        kb = osk.Keyboard("", password=True)
        for a in presses:
            if a in osk.MOVES:
                kb.move(*osk.MOVES[a])
            elif a == "confirm":
                kb.press()
            elif a == "x":
                kb.backspace()
            elif a == "y":
                kb.toggle_shift()
        return kb.value()

    inputs = read_jsonl(input_path) if input_path and os.path.exists(input_path) else []
    out = []
    for a, b in windows:
        out.append(replay([r.get("action") for r in recs if r.get("kind") == "pad_button" and a < r["t"] < b]))
        out.append(replay([r.get("action") for r in inputs if r.get("kind") == "press" and a < r["t"] < b]))
    return out


def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


class Client:
    """JSON lines to a service (the supervisor, couchmix-bt): commands and
    replies, and events."""

    def __init__(self, path, timeout=10):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        deadline = time.monotonic() + timeout
        while True:
            try:
                self.sock.connect(path)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
        self.cv = threading.Condition()
        self.msgs = []
        threading.Thread(target=self.reader, daemon=True).start()

    def reader(self):
        buf = b""
        while True:
            data = self.sock.recv(65536)
            if not data:
                return
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                with self.cv:
                    msg["_t"] = time.monotonic()
                    self.msgs.append(msg)
                    self.cv.notify_all()

    def wait(self, pred, since, timeout):
        deadline = time.monotonic() + timeout
        with self.cv:
            while True:
                for m in self.msgs:
                    if m["_t"] >= since and pred(m):
                        return m
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self.cv.wait(left)

    def call(self, cmd, timeout=5, **kw):
        t = time.monotonic()
        self.sock.sendall((json.dumps({"cmd": cmd, **kw}) + "\n").encode())
        return self.wait(lambda m: m.get("reply_to") == cmd, t, timeout)

    def wait_state(self, state, since, timeout=15):
        return self.wait(lambda m: m.get("event") == "state" and m.get("state") == state, since, timeout)


class FakeInput:
    """Stands in for couchmix-input's socket: one pad, presses on demand."""

    PAD = {"key": "sim/pad0", "slot": 0, "name": "Xbox 360 Controller", "battery": None,
           "has_home": True, "silent": False}

    def __init__(self, path):
        if os.path.exists(path):
            os.unlink(path)
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(path)
        self.srv.listen(4)
        self.clients = []
        self.pads = [dict(self.PAD)]
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            c, _ = self.srv.accept()
            self.clients.append(c)
            self.send(c, {"event": "pads", "t": time.monotonic(), "pads": self.pads})

    def send(self, c, msg):
        try:
            c.sendall((json.dumps(msg) + "\n").encode())
        except OSError:
            pass

    def set_pads(self, pads):
        self.pads = pads
        for c in list(self.clients):
            self.send(c, {"event": "pads", "t": time.monotonic(), "pads": pads})

    def press(self, action, gap=0.12, key="sim/pad0", slot=0):
        """To every client: the launcher, and couchmix-bt, which listens
        for A on a pad it paired by itself."""
        t = time.monotonic()
        for c in list(self.clients):
            self.send(c, {"event": "press", "t": t, "action": action, "slot": slot, "key": key,
                          "repeat": False, "via": "button"})
            self.send(c, {"event": "release", "t": t, "action": action, "slot": slot, "key": key})
        time.sleep(gap)
        return t

    def pad_state(self, buttons, key="sim/pad0", **axes):
        """couchmix-input's test stream (milestone 016), for the test screen."""
        msg = {"event": "pad_state", "t": time.monotonic(), "key": key, "layout": "xbox", "buttons": buttons,
               "axes": {k: axes.get(k, 0) for k in ("lx", "ly", "rx", "ry", "lt", "rt")}}
        for c in list(self.clients):
            self.send(c, msg)
        time.sleep(0.1)

    def hold(self, action, seconds, key="sim/pad0", slot=0):
        """Down for seconds, then up (Home held opened the power menu
        before milestone 012)."""
        t = time.monotonic()
        for c in list(self.clients):
            self.send(c, {"event": "press", "t": t, "action": action, "slot": slot, "key": key,
                          "repeat": False, "via": "button", "sent": None})
        time.sleep(seconds)
        for c in list(self.clients):
            self.send(c, {"event": "release", "t": time.monotonic(), "action": action, "slot": slot, "key": key})
        return t


class Ctx:
    def __init__(self, args):
        self.args = args
        os.makedirs(args.out, exist_ok=True)
        self.log_path = os.path.join(args.results, "launcher.jsonl")
        self.summary = {"checks": {}}

    def events(self, since=0.0):
        return read_jsonl(self.log_path, since)

    def wait_log(self, kind, since, timeout=5.0, **match):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for e in self.events(since):
                if e["kind"] == kind and all(e.get(k) == v for k, v in match.items()):
                    return e
            time.sleep(0.02)
        return None

    def check(self, name, ok, detail=None):
        self.summary["checks"][name] = {"ok": bool(ok), **({"detail": detail} if detail is not None else {})}
        print(("ok  " if ok else "FAIL"), name, detail if detail is not None else "", flush=True)

    def shot(self, name, settle=0.5):
        time.sleep(settle)  # fades are 180 ms; software GL is slow
        subprocess.run(["grim", os.path.join(self.args.out, name + ".png")], capture_output=True)
        print("screenshot", name, flush=True)

    def launcher_pid(self):
        r = subprocess.run(["pgrep", "-f", "-n", "couchmix_launcher"], capture_output=True, text=True)
        return int(r.stdout.split()[0]) if r.stdout.split() else None

    def memory(self, pid):
        out = {}
        try:
            with open(f"/proc/{pid}/smaps_rollup") as f:
                for line in f:
                    if line.startswith(("Rss:", "Pss:")):
                        k, v = line.split(":", 1)
                        out[k] = v.strip()
        except OSError:
            pass
        return out

    def cpu_s(self, pid):
        with open(f"/proc/{pid}/stat") as f:
            parts = f.read().rsplit(")", 1)[1].split()
        return (int(parts[11]) + int(parts[12])) / os.sysconf("SC_CLK_TCK")

    def hidden(self, since=0.0):
        return len([e for e in self.events(since) if e["kind"] == "hidden_frame"])

    def save(self):
        failed = [k for k, v in self.summary["checks"].items() if not v["ok"]]
        self.summary["failed"] = failed
        with open(os.path.join(self.args.out, "summary.json"), "w") as f:
            json.dump(self.summary, f, indent=2)
        print(json.dumps(self.summary, indent=2))
        return 1 if failed else 0


def screens(ctx):
    """Every screen against the fake's demo library, in the appearance
    run.sh started the launcher in (light, or dark with APPEARANCE=dark):
    home and its top bar, All games, the Options menu, Game info in each
    state, Add a game, Settings' sections, the pairing screen with a BlueZ
    prompt on it, toasts, a game suspended by Home and by a lost pad (and
    the pairing screen over it), the starting screen, every dialog and the
    power menu. The shots are named the same in both appearances
    (compare.py lays them side by side)."""
    a = ctx.args
    pad = FakeInput(a.input_socket)
    sup = Client(a.socket)
    bt = Client(a.bt_socket)
    system = Client(a.system_socket)
    if not ctx.wait_log("first_content", 0, timeout=30):
        sys.exit("no first frame with content")
    time.sleep(1.0)
    pid = ctx.launcher_pid()
    ctx.summary["memory_at_start"] = ctx.memory(pid)
    ctx.summary["appearance"] = a.appearance
    if a.appearance == "dark":
        ctx.check("starts_dark", ctx.wait_log("place_restored", 0, timeout=1, background="late-night"))

    def library():
        return lib.sort_games((sup.call("library") or {}).get("games") or [])

    carts = (sup.call("list") or {}).get("carts") or []
    games = library()

    def gid(fragment):
        return next(g["id"] for g in games if fragment in g["url"])

    def row(paused=None):
        """Home's row, worked out as the launcher does: the suspended game
        first, then the games, recently played first, and the dev carts,
        twelve in all; then All games."""
        keys = [("game", g["id"]) for g in library()] + [("cart", c) for c in carts]
        if paused in keys:
            keys.remove(paused)
            keys.insert(0, paused)
        return keys[:12] + [("all",)]

    def to(key, paused=None):
        """Focus a tile on home's row: left to its start (it doesn't wrap),
        then right."""
        keys = row(paused)
        for _ in range(len(keys)):
            pad.press("left", 0.03)
        for _ in range(keys.index(key)):
            pad.press("right", 0.05)
        time.sleep(0.4)

    def all_to(i):
        """Focus All games' i-th tile: left to the first, then down and
        right (six across)."""
        for _ in range(len(library()) + len(carts) + 1):
            pad.press("left", 0.03)
        for _ in range(i // 6):
            pad.press("down", 0.08)
        for _ in range(i % 6):
            pad.press("right", 0.05)
        time.sleep(0.4)

    def system_state(pred, since, timeout=5):
        return system.wait(lambda m: m.get("event") == "system" and pred(m), since, timeout)

    def mode_of(m):
        return ((m["display"].get("outputs") or [{}])[0].get("mode") or {}).get("id")

    probe, hello, lantern = gid("probe"), gid("hello"), gid("lantern")
    longname, starfield, missing = gid("knights"), gid("starfield"), gid("missing")
    neon, blocks, hog = gid("neon"), gid("blocks"), gid("savehog")

    # Home: the row, its end, and the top bar.
    ctx.shot("01-home")
    to(("all",))
    ctx.shot("02-home-end")
    pad.press("up", 0.2)
    pad.press("right", 0.2)
    t = pad.press("right", 0.3)
    ctx.check("up_reaches_the_gear", ctx.wait_log("focus_moved", t, timeout=1, screen="home", to="gear"))
    ctx.shot("03-settings-tab")
    pad.press("back", 0.3)

    # All games, and its end: Add a game.
    t = pad.press("confirm", 0.4)
    ctx.check("all_games_opens", ctx.wait_log("screen", t, timeout=2, screen="all"))
    ctx.shot("04-all-games")
    all_to(len(games) + len(carts))
    ctx.shot("05-all-games-end")
    pad.press("back", 0.4)

    # Options on a game, and Game info in each state, from its Options.
    to(("game", probe))
    t = pad.press("start", 0.3)
    ctx.check("options_open", ctx.wait_log("options_open", t, timeout=2))
    ctx.shot("06-options")
    t = pad.press("confirm", 0.4)  # Game info, the menu's first item
    ctx.check("options_game_info", ctx.wait_log("game_open", t, timeout=2, id=probe))
    ctx.shot("07-game-info")
    for _ in range(6):
        pad.press("down", 0.05)  # Clear save data, the last button
    t = pad.press("confirm", 0.4)
    ctx.check("clear_save_asks", ctx.wait_log("confirm_open", t, timeout=2, cmd="clear_save"))
    ctx.shot("08-dialog-clear-save")
    pad.press("back", 0.2)
    pad.press("back", 0.4)
    for g, name in ((starfield, "09-game-info-downloading"), (missing, "10-game-info-failed"),
                    (neon, "11-game-info-unplayable"), (longname, "12-game-info-long-name"),
                    (lantern, "13-game-info-not-installed"), (blocks, "14-game-info-network")):
        to(("game", g))
        pad.press("start", 0.25)
        t = pad.press("confirm", 0.4)
        ctx.check(f"game_info_{name[3:]}", ctx.wait_log("game_open", t, timeout=2, id=g))
        ctx.shot(name, 0.8 if g == starfield else 0.5)
        pad.press("back", 0.3)
    # Delete asks first, from the Options menu, on Cancel (milestone 015).
    to(("game", hello))
    pad.press("start", 0.25)
    pad.press("down", 0.1)
    t = pad.press("confirm", 0.4)
    ctx.check("delete_asks", ctx.wait_log("confirm_open", t, timeout=2, cmd="remove"))
    ctx.shot("15-dialog-delete")
    t = pad.press("confirm", 0.3)  # A on Cancel
    ctx.check("delete_opens_on_cancel", ctx.wait_log("confirm_cancel", t, timeout=1, cmd="remove"))

    # A game the supervisor has blocked for failing again and again: A on
    # it is Game info, which says so, with Play anyway.
    sup.call("fake", op="event", event={"event": "rejected", "game": hog, "reason": "repeated_failures",
                                        "detail": None})
    time.sleep(0.3)
    to(("game", hog))
    t = pad.press("confirm", 0.4)
    ctx.check("blocked_opens_game_info", ctx.wait_log("game_open", t, timeout=2, id=hog))
    ctx.shot("16-game-info-blocked")
    pad.press("back", 0.3)

    # Add a game: typing on the pad, then an address the supervisor refuses.
    to(("all",))
    pad.press("confirm", 0.4)
    all_to(len(library()) + len(carts))
    t = pad.press("confirm", 0.4)
    ctx.check("add_opens", ctx.wait_log("screen", t, timeout=2, screen="add"))
    ctx.shot("17-add")
    url = "https://github.com/example/rocket/releases/download/v1.0/rocket.cmx"
    for action in ("down", "down", "confirm"):
        pad.press(action, 0.1)
    for act in osk.plan(url)[:-1]:
        pad.press(act, 0.025)
    ctx.shot("18-add-typed")
    t = pad.press("start", 0.1)
    ok = ctx.wait_log("add_reply", t, timeout=5)
    ctx.check("add_by_pad_opens_game_info", ok and ctx.wait_log("screen", t, timeout=3, screen="game"))
    ctx.shot("19-game-info-added", 1.2)
    t = pad.press("back", 0.3)
    ctx.check("b_goes_back_to_all_games", ctx.wait_log("screen", t, timeout=2, screen="all"))
    all_to(len(library()) + len(carts))
    pad.press("confirm", 0.4)
    for action in ("down", "down", "confirm"):
        pad.press(action, 0.1)
    for act in osk.plan("ftp://example.com/x.cmx")[:-1]:
        pad.press(act, 0.025)
    t = pad.press("start", 0.1)
    ctx.check("refused_address_says_why", ctx.wait_log("add_refused", t, timeout=5))
    ctx.shot("20-add-refused")
    pad.press("back", 0.3)  # back to the source list
    pad.press("back", 0.3)
    pad.press("back", 0.3)
    time.sleep(3)  # the last toast goes

    # Settings, from the gear, with couchmix-system over a recorded 4K30
    # TV's wlr-randr and a stand-in PipeWire (run.sh).
    first = system_state(lambda m: True, 0, 10)
    ctx.check("4k30_tv_put_in_1080p60", first and mode_of(first) == "1920x1080@60000", first and mode_of(first))
    t = pad.press("up", 0.2)
    pad.press("right", 0.2)
    pad.press("right", 0.2)
    pad.press("confirm", 0.5)
    ctx.check("gear_opens_settings", ctx.wait_log("screen", t, timeout=2, screen="settings"))
    ctx.shot("21-settings-display")
    pad.press("down", 0.1)
    pad.press("down", 0.5)
    ctx.shot("22-settings-controllers")

    # The pairing screen (milestone 012), from Controllers' Pair a
    # controller: couchmix-bt's fake has a pad of its own in pairing mode,
    # and a second one pairs on the same visit, in the same session. Then
    # a BlueZ prompt over it.
    pad.press("confirm", 0.2)  # in among Controllers' rows, on Pair a controller
    t = pad.press("confirm", 0.1)
    ctx.check("pairing_opens", ctx.wait_log("pair_open", t, timeout=3, why="menu"))
    ctx.shot("23-pairing", 0.8)
    ctx.check("pairing_finds_a_pad", ctx.wait_log("pair_pad", t, timeout=15, state="connecting"))
    ctx.shot("24-paired")
    t2 = time.monotonic()
    bt.call("fake", op="advertise", address="E4:17:D8:00:04:01", name="Pro Controller", after=0.3)
    ctx.check("a_second_pad_pairs_on_the_same_screen",
              ctx.wait_log("pair_pad", t2, timeout=15, address="E4:17:D8:00:04:01", state="connecting"))
    starts = [e for e in ctx.events(t) if e["kind"] == "pair_start_sent"]
    ctx.check("one_session_for_both", len(starts) == 1, len(starts))
    pad.set_pads([dict(FakeInput.PAD), dict(FakeInput.PAD, key="e4:17:d8:00:04:01", slot=1,
                                            name="Pro Controller", layout="nintendo")])
    ctx.shot("25-paired-two", 0.6)
    bt.call("fake", op="authorize", address="1C:A0:B8:00:00:01")
    t = time.monotonic()
    ctx.check("prompt_shown", ctx.wait_log("prompt", t - 1, timeout=5))
    ctx.shot("26-dialog-bluez-prompt")
    t = pad.press("confirm", 0.3)
    ctx.check("prompt_answered", ctx.wait_log("prompt_answer", t, timeout=3, accept=True))
    ctx.check("pairing_stays_after_the_prompt", not ctx.wait_log("pair_close", t, timeout=0.3))
    t = pad.press("back", 0.4)
    ctx.check("b_closes_pairing", ctx.wait_log("pair_close", t, timeout=2, why="back"))
    ctx.check("back_on_controllers", ctx.wait_log("screen", t, timeout=1, screen="settings"))
    # Change player order (milestone 015), with the two pads: A on the
    # Pro Controller makes it player 1.
    pad.press("down", 0.15)
    t = pad.press("confirm", 0.4)
    ctx.check("order_opens", ctx.wait_log("order_open", t, timeout=2))
    ctx.shot("27-order")
    t = pad.press("confirm", 0.4, key="e4:17:d8:00:04:01", slot=1)
    ctx.check("order_a_on_a_pad", ctx.wait_log("player_order", t, timeout=2))
    ctx.shot("27-order-pressed")
    # Milestone 018: no Done until every pad has pressed; then it's there,
    # focused, and A presses it.
    p = ctx.wait_log("order_press", t, timeout=1)
    ctx.check("order_no_done_yet", p and p.get("done") is False, p)
    t = pad.press("confirm", 0.4)
    p = ctx.wait_log("order_press", t, timeout=2, key="sim/pad0")
    ctx.check("order_done_once_every_pad_pressed", p and p.get("done") is True, p)
    ctx.shot("27-order-done")
    t = pad.press("confirm", 0.4)
    ctx.check("order_a_on_done", ctx.wait_log("order_close", t, timeout=2, why="done"))
    # Forget, on a pad paired over Bluetooth (the first is the sim's own,
    # by cable, which has nothing to forget: A opens its test). A connected
    # one offers Test and Forget (milestone 016). It opens on Cancel.
    asked = None
    for _ in range(4):
        pad.press("down", 0.15)
        t = pad.press("confirm", 0.3)
        if ctx.wait_log("test_open", t, timeout=0.3):
            # Its own B leaves only held (milestone 018).
            t = time.monotonic()
            pad.pad_state(["b"])
            ctx.wait_log("test_close", t, timeout=3)
            pad.pad_state([])
            continue
        if ctx.wait_log("picker_open", t, timeout=0.3, list="pad"):
            ctx.shot("27-pad-menu")
            pad.press("down", 0.1)
            t = pad.press("confirm", 0.3)
        asked = ctx.wait_log("confirm_open", t, timeout=0.5, cmd="forget")
        if asked:
            break
    ctx.check("forget_asks", asked)
    ctx.shot("27-dialog-forget")
    pad.press("back", 0.3)
    pad.press("back", 0.2)  # out of the rows, onto the sections
    bt.call("forget", address="E4:17:D8:00:04:01")
    pad.set_pads([dict(FakeInput.PAD)])

    # Display: the TV mode's picker (milestone 015), a mode on trial, and
    # back.
    pad.press("up", 0.1)
    pad.press("up", 0.3)
    pad.press("confirm", 0.3)  # in, on the TV mode
    t = pad.press("confirm", 0.4)  # its picker, on the mode in use: Automatic
    ctx.check("picker_opens", ctx.wait_log("picker_open", t, timeout=2))
    ctx.shot("28-settings-display-picker")
    o = first["display"]["outputs"][0] if first else {}
    auto = (o.get("auto") or {}).get("id")
    rows = [m["id"] for m in o.get("modes", []) if m["id"] != auto]
    for _ in range(1 + rows.index("1280x720@60000") if "1280x720@60000" in rows else 0):
        pad.press("down", 0.04)
    t = pad.press("confirm", 0.1)
    ctx.check("mode_on_trial", system_state(
        lambda m: (m["display"].get("trial") or {}).get("mode", {}).get("id") == "1280x720@60000", t))
    ctx.shot("28-dialog-keep-mode")
    t = pad.press("back", 0.1)  # Go back
    ctx.check("mode_went_back", system_state(lambda m: not m["display"].get("trial")
                                             and mode_of(m) == "1920x1080@60000", t))
    ctx.shot("29-settings-display-in", 0.8)
    pad.press("back", 0.2)
    pad.press("down", 0.3)  # Sound
    pad.press("confirm", 0.2)  # in, on Volume
    t = pad.press("right", 0.1)
    ctx.check("volume_up", system_state(lambda m: m["sound"]["volume"] == 85, t))
    # Its tick (milestone 015): the stand-in pw-play's record, on the HDMI
    # sink, at the new level.
    played = os.path.join(os.environ.get("COUCHMIX_FAKE_DIR") or os.path.join(
        os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "couchmix-fakes"), "pw-play.jsonl")
    time.sleep(0.3)
    ticks = [e for e in read_jsonl(played) if e.get("file") == "tick.wav"]
    ctx.check("volume_tick_at_the_new_level", ticks and ticks[-1]["volume"] == 0.85
              and "hdmi" in ticks[-1]["sink"], ticks[-1:] or None)
    ctx.shot("30-settings-sound")
    pad.press("back", 0.2)
    pad.press("down", 0.1)  # Controllers
    pad.press("down", 0.1)  # Network (milestone 018: network_part has its shots)
    pad.press("down", 0.5)  # Storage
    ctx.shot("31-settings-storage")
    t = pad.press("down", 0.5)  # Time zone (decided 2026-10-08)
    ctx.check("time_zone_section", ctx.wait_log("focus_moved", t, timeout=2, screen="settings", to=5))
    ctx.shot("31-settings-timezone")
    pad.press("down", 0.5)  # About
    ctx.shot("32-settings-about")
    t = pad.press("down", 0.3)  # Power
    ctx.check("power_section", ctx.wait_log("focus_moved", t, timeout=2, screen="settings", to=7))
    ctx.shot("33-settings-power")
    pad.press("confirm", 0.2)  # in, on Restart
    t = pad.press("confirm", 0.4)
    ctx.check("restart_asks_on_cancel", ctx.wait_log("power_ask", t, timeout=2, action="reboot"))
    ctx.shot("34-dialog-restart")
    pad.press("left", 0.3)  # to Restart
    t = pad.press("confirm", 0.1)
    ctx.check("restart_is_a_dry_run_here",
              system_state(lambda m: (m.get("power") or {}).get("state") == "dry_run", t, 10))
    ctx.shot("35-toast-dry-run", 0.6)
    pad.press("back", 0.2)
    pad.press("back", 0.4)  # Settings tab
    t = pad.press("back", 0.3)
    ctx.check("b_goes_back_to_home", ctx.wait_log("screen", t, timeout=1, screen="home"))
    time.sleep(4.5)  # the toasts go

    # Toasts: a pad connecting, a download done.
    pad.set_pads([dict(FakeInput.PAD), dict(FakeInput.PAD, key="sim/pad1", slot=1, name="DualSense",
                                            battery="60%")])
    ctx.shot("36-toast-pad-connected", 0.7)
    time.sleep(5)
    sup.call("fake", op="event", event={"event": "download", "id": "nope", "state": "installed"})
    ctx.shot("37-toast-download-done", 0.7)
    time.sleep(5)

    # A plays a game. A pad lost mid-game suspends it: home, the game first;
    # then the last pad goes, and the pairing screen comes over it. B goes
    # back to home, and A on the game resumes it.
    to(("game", probe))
    m = time.monotonic()
    pad.press("confirm", 0.1)
    ctx.check("a_starts", sup.wait_state("running", m, 5))
    time.sleep(0.5)
    swaps = len([e for e in ctx.events(m) if e["kind"] == "frames"])
    m = time.monotonic()
    sup.call("pad_lost", key="sim/pad1", why="silent")  # the second pad dropped: suspended
    p = ctx.wait_log("painted", m, timeout=3, state="paused")
    ctx.check("pad_lost_shows_home", p, round((p["t"] - m) * 1000, 1) if p else None)
    ctx.shot("38-home-pad-lost")
    # The last pad goes quiet (milestone 015): the pairing screen about
    # 5 s into the silence, without waiting for the kernel to drop it
    # (couchmix-input says silent 0.5 s in; here it says so at once).
    m = time.monotonic()
    pad.set_pads([dict(FakeInput.PAD, silent=True)])
    opened = ctx.wait_log("pair_open", m, timeout=8, why="no_controller", state="paused")
    ctx.check("pairing_over_the_suspended_game", opened)
    ctx.check("a_silent_pad_brings_it_in_about_5_s", opened and 4.4 <= opened["t"] - m <= 5.5,
              round(opened["t"] - m, 2) if opened else None)
    pad.set_pads([])
    ctx.shot("39-pairing-over-a-suspended-game", 0.8)
    pad.set_pads([dict(FakeInput.PAD)])
    t = pad.press("back", 0.4)
    ctx.check("b_goes_back_home", ctx.wait_log("pair_close", t, timeout=2, state="paused")
              and ctx.wait_log("screen", t, timeout=1, screen="home"))
    time.sleep(4)  # the toasts go
    ctx.shot("40-home-suspended")
    m = time.monotonic()
    pad.press("confirm", 0.1)  # A on the suspended game, first and focused
    ctx.check("a_resumes", sup.wait_state("running", m, 3))
    time.sleep(0.5)
    m = time.monotonic()
    sup.call("home", t=m)
    p = ctx.wait_log("painted", m, timeout=3, state="paused")
    ctx.check("home_painted", p, round((p["t"] - m) * 1000, 1) if p else None)
    t = pad.press("start", 0.3)
    ctx.check("options_has_close_game", ctx.wait_log("options_open", t, timeout=2))
    ctx.shot("41-options-suspended")
    pad.press("back", 0.2)
    pad.press("right", 0.3)  # another game
    t = pad.press("confirm", 0.4)
    ctx.check("another_game_asks_first", ctx.wait_log("confirm_open", t, timeout=2, cmd="switch"))
    ctx.shot("42-dialog-switch")
    pad.press("back", 0.2)
    pad.press("left", 0.3)
    pad.press("start", 0.3)
    # Close game, with a game that takes 2.5 s to save and go: its tile says
    # Closing meanwhile, and A or Home on it resumes nothing (milestone
    # 014's review).
    sup.call("fake", op="quit_seconds", seconds=2.5)
    m = time.monotonic()
    pad.press("confirm", 0.6)  # Close game
    ctx.shot("43-home-closing", 0)
    pad.press("confirm", 0.2)
    wtype("F1")  # Home, from the keyboard
    ctx.check("closing_resumes_nothing", not [e for e in ctx.events(m) if e["kind"] == "resume_press"]
              and sup.call("status").get("state") == "paused")
    ctx.check("close_game_quits", sup.wait_state("idle", m, 8))
    sup.call("fake", op="quit_seconds", seconds=0)
    ctx.check("painted_after_close", ctx.wait_log("painted", m, timeout=3, state="idle"))
    ctx.shot("43-home-after-close", 0.8)

    # The network question, before a game that wants it is first played:
    # Play offline records denial before starting.
    time.sleep(0.5)
    to(("game", blocks))
    t = pad.press("confirm", 0.4)
    ctx.check("network_question", ctx.wait_log("confirm_open", t, timeout=2, cmd="network"))
    ctx.shot("44-dialog-network")
    m = time.monotonic()
    pad.press("right", 0.1)
    pad.press("confirm", 0.1)  # Play offline
    ok = sup.wait_state("running", m, 5)
    rec = ((sup.call("game", id=blocks) or {}).get("game") or {})
    ctx.check("play_offline_waits_for_choice", ok and rec.get("network") == "deny", rec.get("network"))
    m = time.monotonic()
    sup.call("quit")
    sup.wait_state("idle", m, 8)

    # The starting screen: a game that takes a while to start.
    time.sleep(1.0)
    sup.call("fake", op="launch_seconds", seconds=4)
    to(("game", probe))
    m = time.monotonic()
    pad.press("confirm", 0.1)
    ctx.check("starting_screen", ctx.wait_log("launch_shown", m, timeout=3))
    ctx.shot("45-starting", 0.6)
    ctx.check("starts", sup.wait_state("running", m, 10))
    sup.call("fake", op="launch_seconds", seconds=0.5)
    time.sleep(0.5)
    m = time.monotonic()
    sup.call("quit")
    sup.wait_state("idle", m, 8)
    time.sleep(1.0)

    living_room(ctx, pad, sup, system, to, probe, blocks)
    profiles_part(ctx, pad, sup, system, to, probe)
    network_part(ctx, pad, sup, bt, system)

    # The power menu, from the Pi's power button (a key here); Home held
    # is nothing.
    t = pad.hold("home", 2.4)
    ctx.check("home_held_is_nothing", not ctx.wait_log("power_menu", t, timeout=0.5))
    t = time.monotonic()
    wtype("XF86PowerOff")  # as the Pi's power button
    ctx.check("power_key_opens_the_power_menu", ctx.wait_log("power_menu", t, timeout=2))
    ctx.shot("46-power-menu")
    pad.press("back", 0.3)

    ctx.check("no_hidden_frames", ctx.hidden() == 0, ctx.hidden())
    ctx.summary["frames_records_during_game"] = swaps
    ctx.summary["memory_after"] = ctx.memory(pid)
    ctx.summary["frames"] = [e for e in ctx.events() if e["kind"] == "frames"][-4:]
    ctx.summary["toasts"] = [e["text"] for e in ctx.events() if e["kind"] == "toast"]


def living_room(ctx, pad, sup, system, to, probe, blocks):
    """Milestone 016: B on the starting screen cancels; Game info's
    playtime; Settings > Display's Screen off after and its choices; a
    pad's test screen; the screen dimming, then off (the stand-in wlopm),
    and the waking press doing nothing else."""
    # B on the starting screen.
    sup.call("fake", op="launch_seconds", seconds=6)
    to(("game", blocks))
    m = time.monotonic()
    pad.press("confirm", 0.3)  # asked already: it starts
    ctx.check("cancel_starting_screen_up", ctx.wait_log("launch_shown", m, timeout=4))
    ctx.shot("47-starting-b-cancel", 0.4)
    t = pad.press("back", 0.1)
    ctx.check("cancel_logged", ctx.wait_log("launch_cancel", t, timeout=2))
    ctx.check("cancelled_back_to_home", sup.wait_state("idle", m, 5)
              and ctx.wait_log("painted", t, timeout=3, state="idle"))
    ctx.check("cancel_says_nothing", not ctx.wait_log("toast", t, timeout=0.8))
    ctx.shot("48-cancelled-home", 0.4)
    sup.call("fake", op="launch_seconds", seconds=0.5)

    # Game info: Played and Last played (the fake's Probe: 3 h 20 min).
    to(("game", probe))
    pad.press("start", 0.2)
    t = pad.press("confirm", 0.4)  # Game info, the menu's first
    ctx.check("game_info_playtime", ctx.wait_log("game_open", t, timeout=2, id=probe))
    ctx.shot("49-game-info-playtime")
    pad.press("back", 0.4)

    # Screen off after: Settings > Display, its row and its choices.
    t = pad.press("up", 0.2)
    pad.press("right", 0.2)
    pad.press("right", 0.2)
    pad.press("confirm", 0.5)  # the gear
    ctx.wait_log("screen", t, timeout=2, screen="settings")
    pad.press("confirm", 0.1)
    pad.press("down", 0.1)
    ctx.shot("50-settings-screen-off", 0.4)
    t = pad.press("confirm", 0.3)
    ctx.check("screen_off_picker", ctx.wait_log("picker_open", t, timeout=2, list="screen_off"))
    ctx.shot("51-screen-off-picker")
    pad.press("back", 0.3)

    # A pad's test screen: Controllers, the sim's pad (by cable: A opens it).
    pad.press("back", 0.1)
    pad.press("down", 0.1)
    pad.press("down", 0.2)
    pad.press("confirm", 0.1)
    pad.press("down", 0.1)
    pad.press("down", 0.2)
    t = pad.press("confirm", 0.3)
    ctx.check("pad_test_opens", ctx.wait_log("test_open", t, timeout=2, key="sim/pad0"))
    pad.pad_state([])
    ctx.shot("52-padtest")
    t = time.monotonic()
    pad.pad_state(["b", "lb", "up", "rs"], lx=-30000, ly=-20000, rx=32767, lt=32767, rt=12000)
    ctx.check("pad_test_shows_it", ctx.wait_log("test_input", t, timeout=2, held=["b", "lb", "rs", "up"]))
    ctx.shot("53-padtest-held")
    pad.pad_state([])
    for a in ("confirm", "up", "start", "x"):
        pad.press(a, 0.05)
    t = pad.hold("home", 0.1)
    t = pad.press("back", 0.1)  # a tap of its B: shown, not acted on (milestone 018)
    ctx.check("pad_test_only_b_held_leaves", not ctx.wait_log("test_close", t, timeout=0.6))
    t = time.monotonic()
    pad.pad_state(["b"])  # held: the ring fills, and at 2 s it's gone
    ctx.shot("53b-padtest-holding-b", 0.9)
    closed = ctx.wait_log("test_close", t, timeout=3, why="held")
    pad.pad_state([])
    ctx.check("pad_test_b_held_2_s_leaves", closed and 1.9 <= closed["t"] - t <= 2.6,
              closed and round(closed["t"] - t, 2))
    pad.press("back", 0.1)
    pad.press("back", 0.2)  # Settings tab
    pad.press("back", 0.5)  # home

    # Dim, then off, on a short timer (a tool's), then a press wakes it.
    pid = ctx.launcher_pid()
    t = t0 = time.monotonic()
    r = system.call("set_screen_off", seconds=16, dim_seconds=6)
    ctx.check("short_screen_off_set", r and r.get("ok"), r)
    dim = ctx.wait_log("screen_dim", t, timeout=10)
    frozen = ctx.wait_log("frozen", t, timeout=3, why="sleep")
    ctx.check("dims", dim and frozen, dim and round(dim["after_s"], 1))
    cpu = ctx.cpu_s(pid)
    time.sleep(4)
    dim_cpu = ctx.cpu_s(pid) - cpu
    swaps = [e for e in ctx.events(frozen["t"] if frozen else t) if e["kind"] in ("frames", "hidden_frame")]
    # The fake's download sends progress four times a second, which the
    # launcher still reads: a little CPU, but no frame.
    ctx.check("nothing_drawn_while_dim", frozen and not swaps and dim_cpu < 0.1,
              {"cpu_s": round(dim_cpu, 3), "frame_records": len(swaps)})
    ctx.shot("54-dim", 0)
    off = ctx.wait_log("screen_off", t, timeout=14)
    power = ctx.wait_log("screen_power", t, timeout=3, on=False)
    # The launcher logs its ask as it sends it; couchmix-system's wlopm
    # takes some tens of ms after.
    deadline = time.monotonic() + 2
    while " off" not in (wl := wlopm()) and time.monotonic() < deadline:
        time.sleep(0.05)
    ctx.check("goes_off", off and power and " off" in wl, wl)
    ctx.shot("55-off", 0.5)
    t = pad.press("right", 0.6)
    woke = ctx.wait_log("screen_wake", t, timeout=2)
    wl = wlopm()
    moved = [e for e in ctx.events(t) if e["kind"] == "focus_moved"]
    ctx.check("a_press_wakes_it_and_does_nothing_else", woke and woke.get("from") == "off" and not moved
              and " on" in wl, {"wake": woke and woke.get("source"), "moved": len(moved), "wlopm": wl})
    slept = [e for e in ctx.events(t0) if e["kind"] == "slept"]
    ctx.check("no_frames_while_dim_or_off",
              len(slept) == 2 and not any(e["drawn"] or e["frames"] > 1 for e in slept),
              [(e["seconds"], e["frames"], e["drawn"]) for e in slept])
    ctx.shot("56-awake", 0.4)
    system.call("set_screen_off", seconds=900)


def profiles_part(ctx, pad, sup, system, to, probe):
    """Milestone 017: the avatar's profile menu, Add profile typed on the
    pad, home as the new profile, Edit profile with Delete
    and its question, a switch with a game suspended and its question,
    Who's playing after the screen was off and at boot (the launcher
    started again with the runtime directory's mark gone), and the new
    profile deleted, so one is left. With one profile, the screen waking
    from off earlier asked nothing."""
    ctx.check("one_profile_asks_nothing", not [e for e in ctx.events() if e["kind"] == "whos_open"])
    t = pad.press("up", 0.1)
    pad.press("right", 0.2)
    pad.press("confirm", 0.3)
    ctx.check("avatar_opens_the_profile_menu", ctx.wait_log("profile_menu_open", t, timeout=2, profiles=1))
    ctx.shot("57-profile-menu")
    pad.press("right", 0.1)
    pad.press("right", 0.1)
    t = pad.press("confirm", 0.3)  # Add profile
    ctx.check("add_profile_opens", ctx.wait_log("profile_form_open", t, timeout=2, id=None))
    ctx.shot("58-profile-add")
    for a in prof.plan("Sam"):
        pad.press(a, 0.05)
    time.sleep(0.3)
    ctx.shot("59-profile-add-typed")
    t = pad.press("start", 0.1)
    sub = ctx.wait_log("profile_submit", t, timeout=2)
    ctx.check("add_profile_sends_the_name_and_avatar", sub and sub["name"] == "Sam"
              and sub["avatar"] in range(len(prof.AVATARS)), sub)
    switched = ctx.wait_log("profile", t, timeout=3, ours=True)
    sam = switched and switched["id"]
    ctx.check("switches_to_the_new_profile", sam and sup.call("status").get("profile") == sam, switched)
    ctx.shot("60-home-new-profile", 0.6)

    # Edit profile, Delete, and its question (Cancel).
    t = pad.press("up", 0.1)
    pad.press("right", 0.2)
    pad.press("confirm", 0.3)
    ctx.check("menu_with_two", ctx.wait_log("profile_menu_open", t, timeout=2, profiles=2))
    ctx.shot("61-profile-menu-two")
    pad.press("up", 0.1)
    pad.press("up", 0.1)
    t = pad.press("right", 0.2)
    ctx.check("edit_profile_opens", ctx.wait_log("profile_form_open", t, timeout=2, id=sam, deletable=True))
    pad.press("down", 0.1)
    pad.press("down", 0.1)
    ctx.shot("62-profile-edit")
    t = pad.press("confirm", 0.3)
    ctx.check("delete_asks", ctx.wait_log("confirm_open", t, timeout=2, cmd="delete_profile"))
    ctx.shot("63-dialog-delete-profile")
    pad.press("confirm", 0.2)  # Cancel: where its focus starts
    ctx.check("cancel_deletes_nothing", len((sup.call("profiles") or {}).get("profiles") or []) == 2)
    pad.press("back", 0.4)  # Profile grid
    pad.press("back", 0.2)  # Profile tab
    pad.press("back", 0.3)

    # Player 1, with Sam's game suspended: close it first.
    m = time.monotonic()
    to(("game", probe))
    pad.press("confirm", 0.1)
    ctx.check("sam_plays", sup.wait_state("running", m, 5))
    time.sleep(0.5)
    m = time.monotonic()
    sup.call("home", t=m)
    sup.wait_state("paused", m, 3)
    time.sleep(0.8)
    pad.press("up", 0.1)
    pad.press("right", 0.2)
    t = pad.press("confirm", 0.2)
    pad.press("right", 0.1)
    pad.press("left", 0.1)
    t = pad.press("confirm", 0.3)  # Player 1
    ctx.check("switch_asks_first", ctx.wait_log("confirm_open", t, timeout=2, cmd="profile_switch"))
    ctx.shot("64-dialog-profile-switch")
    m = time.monotonic()
    pad.press("confirm", 0.1)  # Close and switch
    ctx.check("closes_then_switches", sup.wait_state("idle", m, 8)
              and ctx.wait_log("profile", m, timeout=3, id="default", ours=True))
    time.sleep(1.0)

    # Who's playing, when the screen wakes from off.
    t = time.monotonic()
    r = system.call("set_screen_off", seconds=16, dim_seconds=6)  # 5 s is the least dim it takes
    ctx.check("short_screen_off_again", r and r.get("ok"), r)
    ctx.check("off_again", ctx.wait_log("screen_off", t, timeout=20))
    time.sleep(0.8)
    t = pad.press("confirm", 0.6)
    ctx.check("whos_playing_after_off", ctx.wait_log("whos_open", t, timeout=2, why="wake"))
    system.call("set_screen_off", seconds=900)
    ctx.shot("65-whos-playing")
    pad.press("back", 0.2)
    ctx.check("whos_playing_needs_an_a", not ctx.wait_log("screen", t, timeout=0.3, screen="home"))
    t = pad.press("confirm", 0.4)
    ctx.check("one_a_carries_on", ctx.wait_log("screen", t, timeout=2, screen="home")
              and sup.call("status").get("profile") == "default")

    # And at boot: the launcher again, the runtime directory's mark gone.
    mark = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "couchmix-whos-playing")
    ctx.check("boot_mark_made", os.path.exists(mark))
    pid = ctx.launcher_pid()
    os.kill(pid, 15)
    time.sleep(1.0)
    os.remove(mark)
    t = time.monotonic()
    env = {**os.environ, "PYTHONPATH": os.path.dirname(HERE)}
    with open(os.path.join(ctx.args.results, "launcher.out"), "a") as out:
        subprocess.Popen([sys.executable, "-m", "couchmix_launcher", "--results", ctx.args.results,
                          "--state", "/tmp/couchmix-launcher-state.json"], env=env, stdout=out, stderr=out)
    ctx.check("whos_playing_at_boot", ctx.wait_log("whos_open", t, timeout=20, why="boot"))
    ctx.wait_log("first_content", t, timeout=20)
    ctx.shot("66-whos-playing-boot", 1.0)
    pad.press("right", 0.1)
    pad.press("confirm", 0.5)  # Sam
    ctx.check("boot_choice_switches", ctx.wait_log("profile", t, timeout=3, id=sam, ours=True))

    # Sam deleted, from Edit profile: Player 1 alone again.
    time.sleep(0.5)
    pad.press("up", 0.1)
    pad.press("right", 0.2)
    pad.press("confirm", 0.2)
    pad.press("up", 0.1)
    pad.press("up", 0.1)
    pad.press("right", 0.1)
    pad.press("down", 0.1)
    pad.press("down", 0.1)
    pad.press("confirm", 0.2)
    pad.press("left", 0.1)
    t = pad.press("confirm", 0.5)  # Delete
    ps = (sup.call("profiles") or {})
    ctx.check("deleted_one_left", ctx.wait_log("delete_profile_press", t, timeout=2)
              and [p["id"] for p in ps.get("profiles") or []] == ["default"] and ps.get("active") == "default", ps)
    ctx.check("deleted_back_home", ctx.wait_log("profile", t, timeout=2, id="default"))
    ctx.shot("67-home-after-delete", 0.6)


def settings_from_home(ctx, pad):
    """Settings, from home's row: up to the top bar, the gear, A."""
    t = pad.press("up", 0.2)
    pad.press("right", 0.2)
    pad.press("right", 0.2)
    pad.press("confirm", 0.5)
    return ctx.wait_log("screen", t, timeout=2, screen="settings")


def network_part(ctx, pad, sup, bt, system):
    """Milestone 018: Settings > Network against the pretend nmcli
    (system/sim/fake_nmcli.py); a password typed on the pad and a join; a
    wrong password, and back on the network that was in use; forgetting
    the network in use, asked twice (cancelled); Ethernet above Wi-Fi; the
    fake's bonded pad dropping its key in pairing mode and paired fresh on
    the pairing screen (the hands-on case of 2026-10-06); and the
    first-time setup, started by its hidden command, from the pairing
    screen to home."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "system", "sim"))
    import copy
    import fake_nmcli
    world = copy.deepcopy(fake_nmcli.WORLD)
    fake_nmcli.save(world)
    system.call("network")
    passwords = ("up the stairs", "not the password")

    def wifi_done(t, timeout=15):
        return ctx.wait_log("wifi_result", t, timeout=timeout)

    def top_of_pane():
        for _ in range(8):
            pad.press("up", 0.05)

    ok = settings_from_home(ctx, pad)
    for _ in range(3):
        pad.press("down", 0.1)
    t = time.monotonic()
    scan = system.wait(lambda m: m.get("event") == "system" and (m.get("network") or {}).get("scanned"), t - 5, 5)
    ctx.check("network_screen_scans", ok and scan)
    ctx.shot("70-settings-network", 0.6)
    pad.press("confirm", 0.3)
    ctx.shot("71-settings-network-in")
    # Upstairs, secured and not saved: its password.
    pad.press("down", 0.1)
    t = pad.press("confirm", 0.3)
    ctx.check("password_keyboard_opens", ctx.wait_log("wifipass_open", t, timeout=2, ssid="Upstairs"))
    ctx.shot("72-wifi-password")
    plan = osk.plan_password(passwords[0])
    for a in plan[:-1]:
        pad.press(a, 0.03)
    ctx.shot("73-wifi-password-typed", 0.4)
    t = pad.press("start", 0.3)
    ctx.check("join_sent", ctx.wait_log("wifi_join_press", t, timeout=2, ssid="Upstairs", password=True))
    ctx.shot("74-wifi-joining", 0.2)
    r = wifi_done(t)
    ctx.check("joined", r and r.get("result") == "joined", r)
    ctx.shot("75-wifi-joined", 0.4)
    pad.press("confirm", 0.4)
    # Neighbours 5G with a wrong password: back on Upstairs.
    top_of_pane()
    pad.press("down", 0.1)
    pad.press("down", 0.1)
    t = pad.press("confirm", 0.3)
    ctx.check("wrong_password_keyboard", ctx.wait_log("wifipass_open", t, timeout=2, ssid="Neighbours 5G"))
    for a in osk.plan_password(passwords[1]):
        pad.press(a, 0.03)
    r = wifi_done(t)
    ctx.check("wrong_password_falls_back", r and (r.get("result"), r.get("error"), r.get("back_to"))
              == ("fell_back", "wrong_password", "Upstairs"), r)
    ctx.shot("76-wifi-wrong-password", 0.4)
    st = system.call("network") or {}
    ctx.check("back_on_upstairs", ((st.get("network") or {}).get("wifi") or {}).get("ssid") == "Upstairs")
    pad.press("back", 0.4)  # Done
    # Forgetting the network in use asks twice; Cancel.
    top_of_pane()
    t = pad.press("confirm", 0.3)
    ctx.check("network_menu", ctx.wait_log("picker_open", t, timeout=2, list="net"))
    ctx.shot("77-network-menu")
    pad.press("down", 0.1)  # Forget, under Enter password
    t = pad.press("confirm", 0.3)
    ctx.check("forget_asks", ctx.wait_log("confirm_open", t, timeout=2, cmd="forget_net"))
    ctx.shot("78-dialog-forget-network")
    pad.press("left", 0.1)
    t = pad.press("confirm", 0.3)
    ctx.check("forget_in_use_asks_again", ctx.wait_log("confirm_open", t, timeout=2, cmd="forget_net", again=True))
    ctx.shot("79-dialog-forget-network-in-use")
    t = pad.press("confirm", 0.3)  # Cancel
    ctx.check("forget_cancelled", not ctx.wait_log("forget_net_press", t, timeout=0.5))
    # Ethernet, plugged in: above Wi-Fi.
    w = fake_nmcli.load()
    w["devices"][1]["plugged"] = True
    w["active"]["eth0"] = fake_nmcli.ETH_UUID
    fake_nmcli.save(w)
    system.call("network")
    time.sleep(0.8)
    ctx.shot("80-settings-network-ethernet")
    with open(ctx.log_path) as f:
        text = f.read()
    with open(os.path.join(ctx.args.results, "system.jsonl")) as f:
        text += f.read()
    typed = typed_back(ctx.log_path, os.path.join(ctx.args.results, "input.jsonl"))
    ctx.check("no_password_in_the_logs", not any(p in text for p in passwords)
              and not any(p in typed for p in passwords), {"keyboards": len(typed) // 2})
    for _ in range(3):
        pad.press("back", 0.2)

    # The 8BitDo's case: the fake's bonded pad, in pairing mode, has
    # dropped its key. On the pairing screen it's paired fresh.
    settings_from_home(ctx, pad)
    pad.press("down", 0.1)
    pad.press("down", 0.2)
    pad.press("confirm", 0.2)
    t = pad.press("confirm", 0.3)  # Pair a controller
    ctx.check("pairing_for_the_stale_pad", ctx.wait_log("pair_open", t, timeout=3))
    t = time.monotonic()
    bt.call("fake", op="stale", address="E4:17:D8:00:00:01")
    fresh = bt.wait(lambda m: m.get("event") == "forgotten" and m.get("reason") == "repair", t, 20)
    back = bt.wait(lambda m: m.get("event") == "connected" and m.get("address") == "E4:17:D8:00:00:01", t, 40)
    failed = bt.wait(lambda m: m.get("event") == "failed" and m.get("address") == "E4:17:D8:00:00:01", t, 0.1)
    ctx.check("stale_pad_paired_fresh", fresh and back and not failed,
              {"repair": bool(fresh), "connected": bool(back), "failed": failed and failed.get("reason")})
    ctx.shot("88-pairing-stale-paired", 0.4)
    pad.press("back", 0.3)
    for _ in range(3):
        pad.press("back", 0.2)

    # The first-time setup, by its hidden command, offline so the Wi-Fi
    # step shows.
    w = copy.deepcopy(fake_nmcli.WORLD)
    w["active"]["wlan0"] = None
    fake_nmcli.save(w)
    system.call("network")
    time.sleep(0.5)
    t = time.monotonic()
    r = system.call("setup", run=True)
    ctx.check("setup_by_its_hidden_command", r and r.get("wanted") and ctx.wait_log("setup_start", t, timeout=3), r)
    ctx.shot("81-setup-1-pairing", 0.8)
    t = pad.press("confirm", 0.4)
    ctx.check("setup_step_2", ctx.wait_log("setup_step", t, timeout=2, step=2))
    ctx.shot("82-setup-2-wifi", 0.6)
    t = pad.press("confirm", 0.3)  # Couchmix Home: saved, joined straight away
    r = wifi_done(t)
    ctx.check("setup_joins", r and r.get("result") == "joined", r)
    ctx.shot("83-setup-2-joined", 0.4)
    t = pad.press("confirm", 0.4)  # Next
    ctx.check("setup_step_3", ctx.wait_log("setup_step", t, timeout=2, step=3))
    ctx.shot("84-setup-3-profile")
    t = pad.press("start", 0.5)
    ctx.check("setup_step_4", ctx.wait_log("setup_step", t, timeout=3, step=4))
    ctx.shot("85-setup-4-tv")
    pad.press("right", 0.1)
    t = pad.press("confirm", 0.3)
    ctx.check("setup_tv_modes", ctx.wait_log("picker_open", t, timeout=2, list="modes"))
    ctx.shot("86-setup-4-tv-modes")
    pad.press("back", 0.2)
    pad.press("left", 0.1)
    t = pad.press("confirm", 0.5)
    done = ctx.wait_log("setup_done", t, timeout=2)
    st = (system.call("status") or {}).get("setup") or {}
    ctx.check("setup_ends_on_home", done and ctx.wait_log("screen", t, timeout=2, screen="home")
              and st.get("wanted") is False, st)
    ctx.shot("87-setup-done-home", 0.6)


def wlopm():
    """What wlopm says of the outputs: run.sh's stand-in, with the PATH
    couchmix-system has (its fake wlr-randr names the outputs)."""
    env = {**os.environ, "PATH": "/tmp/couchmix-fakes-bin:" + os.environ.get("PATH", "")}
    return subprocess.run(["wlopm"], capture_output=True, text=True, env=env).stdout.strip()


def wtype(*keys):
    for k in keys:
        subprocess.run(["wtype", "-k", k], capture_output=True)
        time.sleep(0.15)


def real(ctx):
    a = ctx.args
    sup = Client(a.socket)
    if not ctx.wait_log("first_content", 0, timeout=30):
        sys.exit("no first frame with content")
    # No pads here (no /dev), and couchmix-bt's fake is up: the pairing
    # screen comes up by itself. Escape closes it, and it stays closed.
    opened = ctx.wait_log("pair_open", 0, timeout=8, why="no_controller")
    ctx.check("no_controller_opens_pairing", opened)
    ctx.shot("r0-pairing-no-controller", 0.8)
    m = time.monotonic()
    wtype("Escape")
    ctx.check("escape_closes_it", ctx.wait_log("pair_close", m, timeout=2))
    time.sleep(1.5)
    pid = ctx.launcher_pid()
    ctx.summary["memory_at_start"] = ctx.memory(pid)
    c0 = ctx.cpu_s(pid)
    time.sleep(5)
    ctx.summary["home_idle_5s_cpu_s"] = round(ctx.cpu_s(pid) - c0, 2)
    ctx.check("pairing_stays_closed", not [e for e in ctx.events(m) if e["kind"] == "pair_open"])
    ctx.shot("r1-home-dev-carts")
    carts = (sup.call("list") or {}).get("carts") or []
    games = (sup.call("library") or {}).get("games") or []
    if "probe.cmx" not in carts:
        sys.exit(f"no probe.cmx in {carts}")
    idx = len(games) + carts.index("probe.cmx")  # home's row: the games, then the dev carts
    # wtype can drop a key, so each move is checked against focus_moved.
    at = 0
    for _ in range(4 * idx + 4):
        if at == idx:
            break
        m = time.monotonic()
        wtype("Right")
        e = ctx.wait_log("focus_moved", m, timeout=1.0, screen="home")
        if e:
            at = e["to"]
    ctx.check("keyboard_moves_focus", at == idx, at)
    m = time.monotonic()
    wtype("Return")  # A on a game starts it
    ctx.check("probe_runs", sup.wait_state("running", m, 20))
    launch = ctx.wait_log("launch_sent", m, timeout=2)
    ctx.summary["launch_sent_via"] = launch and launch.get("via")
    time.sleep(2.0)
    ctx.shot("r2-game-in-front")
    c0 = ctx.cpu_s(pid)
    time.sleep(5)
    ctx.summary["hidden_5s_cpu_s"] = round(ctx.cpu_s(pid) - c0, 2)
    lat, focus = [], []
    for i in range(a.cycles):
        m = time.monotonic()
        sup.call("home", t=m)
        p = ctx.wait_log("painted", m, timeout=3, state="paused")
        if p:
            lat.append(p["t"] - m)
        if i == 0:
            ctx.shot("r3-home-over-suspended-game", 0.5)
        time.sleep(0.4)
        m = time.monotonic()
        if i % 2:
            sup.call("resume", t=m)
        else:
            wtype("Return")  # A on the suspended game, first and focused
        if not sup.wait_state("running", m, 3):
            ctx.check("resume_cycle", False, i)
            break
        r = subprocess.run(["wlrctl", "toplevel", "find", "app_id:couchmix-game", "state:active"])
        focus.append(r.returncode == 0)
        time.sleep(0.5)
        if i == 0:
            ctx.shot("r4-resumed")
    ms = lambda v: round(v * 1000, 1) if v is not None else None  # noqa: E731
    ctx.summary["home_to_painted_ms"] = {"n": len(lat), "p50": ms(pct(lat, 50)), "p95": ms(pct(lat, 95)),
                                         "max": ms(max(lat) if lat else None)}
    ctx.check("home_painted_every_time", len(lat) == a.cycles, len(lat))
    ctx.check("game_focused_after_resume", focus and all(focus))
    m = time.monotonic()
    sup.call("home", t=m)
    ctx.wait_log("painted", m, timeout=3, state="paused")
    time.sleep(0.3)
    t = time.monotonic()
    wtype("F3")  # Options (Start on a pad): Close game is first
    ctx.check("options_open", ctx.wait_log("options_open", t, timeout=2))
    wtype("Return")
    ctx.check("close_game_quits", sup.wait_state("idle", m, 10))
    ctx.check("painted_after_quit", ctx.wait_log("painted", m, timeout=3, state="idle"))
    ctx.shot("r5-after-close", 0.8)
    ctx.check("no_hidden_frames", ctx.hidden() == 0, ctx.hidden())
    ctx.summary["memory_after"] = ctx.memory(pid)
    ctx.summary["frames"] = [e for e in ctx.events() if e["kind"] == "frames"][-4:]


def restart(ctx, content=True):
    """Kill the unit; seconds to launcher_start, first_frame and (unless a
    game is in front) first_content, the first frame with the library.
    reset-failed first: five starts in a minute is the unit's start limit
    (milestone 007, the reboot), and these kills are on purpose."""
    subprocess.run(["systemctl", "--user", "reset-failed", "couchmix-launcher.service"])
    t = time.monotonic()
    subprocess.run(["systemctl", "--user", "kill", "--kill-whom=main", "-s", "KILL", "couchmix-launcher.service"])
    s = ctx.wait_log("launcher_start", t, timeout=15)
    f = ctx.wait_log("first_frame", t, timeout=15)
    c = ctx.wait_log("first_content", t, timeout=15 if content else 2)
    r = lambda e: round(e["t"] - t, 3) if e else None  # noqa: E731
    return {"launcher_start_s": r(s), "first_frame_s": r(f), "first_content_s": r(c)}


def systemd(ctx):
    """Under the user manager (console/sim/systemd-run-checks.sh has set it
    up with launcher/systemd's unit): kill and restart, and a restart while
    a game is in front, which must draw nothing over it and leave it focused."""
    a = ctx.args
    if not ctx.wait_log("first_frame", 0, timeout=20):
        sys.exit("no first frame from couchmix-launcher.service")
    apps = subprocess.run(["wlrctl", "toplevel", "list"], capture_output=True, text=True).stdout
    ctx.check("app_id", "couchmix-launcher" in apps, apps.strip())
    kills = [restart(ctx) for _ in range(3)]
    ctx.summary["kill_restart"] = kills
    ctx.check("restart_under_2s", all(k["first_content_s"] and k["first_content_s"] < 2 for k in kills),
              [k["first_content_s"] for k in kills])
    # Home's place comes back after a kill (milestone 006): two tiles
    # right, then killed once launcher-state.json has it.
    time.sleep(0.5)
    m = time.monotonic()
    wtype("Right", "Right")
    moved = [e["to"] for e in ctx.events(m) if e["kind"] == "focus_moved" and e["screen"] == "home"]
    time.sleep(1.0)
    t = time.monotonic()
    restart(ctx)
    back = ctx.wait_log("place_restored", t, timeout=5)
    ctx.check("place_kept_across_a_kill", moved and back and back["index"] == moved[-1],
              {"moved_to": moved[-1] if moved else None, "restored": back and back["index"]})
    sup = Client(a.socket)
    m = time.monotonic()
    sup.call("launch", cart="probe.cmx")
    ctx.check("probe_runs", sup.wait_state("running", m, 20))
    time.sleep(1)
    t = time.monotonic()
    k = restart(ctx, content=False)
    time.sleep(1.5)
    ctx.summary["restart_under_game"] = k
    ctx.check("restarted_under_game", k["first_frame_s"] is not None, k)
    ctx.check("nothing_drawn_over_the_game", k["first_content_s"] is None and ctx.hidden(t) == 0)
    ctx.check("refocused_the_game", ctx.wait_log("refocus_game", t, timeout=1))
    # The new launcher's window takes the focus as it maps: the game has it
    # again only if refocus gave it back. With no launcher back, nothing
    # took it, so that alone proves nothing.
    r = subprocess.run(["wlrctl", "toplevel", "find", "app_id:couchmix-game", "state:active"])
    ctx.check("game_kept_focus", k["first_frame_s"] is not None and r.returncode == 0)
    ctx.shot("s1-after-restart-under-game")
    m = time.monotonic()
    sup.call("home", t=m)
    p = ctx.wait_log("painted", m, timeout=3, state="paused")
    ctx.check("home_after_restart", p, round((p["t"] - m) * 1000, 1) if p else None)
    ctx.shot("s2-home-after-restart")
    # Killed with the game suspended (milestone 014's review): home comes
    # back with the game's tile first and focused, over the place kept
    # above, and A on it resumes.
    k = restart(ctx)
    ctx.summary["restart_under_suspended_game"] = k
    ctx.check("home_after_a_kill_while_suspended", k["first_content_s"] is not None and k["first_content_s"] < 2, k)
    time.sleep(0.5)
    ctx.shot("s2b-home-after-a-kill-while-suspended")
    m = time.monotonic()
    wtype("Return")
    r = ctx.wait_log("resume_press", m, timeout=2)
    ctx.check("a_resumes_after_the_kill", bool(r and r.get("source") == "tile" and sup.wait_state("running", m, 5)),
              r and r.get("source"))
    m = time.monotonic()
    sup.call("force_quit")
    ctx.check("back_to_the_library", sup.wait_state("idle", m, 10)
              and ctx.wait_log("painted", m, timeout=3, state="idle"))
    quick_home_after_restart(ctx, sup)


def quick_home_after_restart(ctx, sup):
    """Home the moment a launcher restarted under the game draws its first
    frame. The launcher handed the focus back to the game with its own
    wlrctl, which could land after the Home had raised the menu and put
    the game over it, so the menu was gone and the next Resume froze
    without a clear frame (milestone 010's soak). The supervisor does it
    now, and not once the game is paused."""
    sup.call("reset_failures", cart="probe.cmx")  # the force quits before count as failures
    m = time.monotonic()
    sup.call("launch", cart="probe.cmx")
    if not sup.wait_state("running", m, 20):
        return ctx.check("menu_kept_after_a_quick_home", False, "probe didn't run")
    time.sleep(1)
    subprocess.run(["systemctl", "--user", "reset-failed", "couchmix-launcher.service"])
    t = time.monotonic()
    subprocess.run(["systemctl", "--user", "kill", "--kill-whom=main", "-s", "KILL", "couchmix-launcher.service"])
    first, deadline = None, t + 15
    while first is None and time.monotonic() < deadline:
        first = next((e for e in ctx.events(t) if e["kind"] == "first_frame"), None)
        time.sleep(0.002)
    h = time.monotonic()
    sup.call("home", t=h)
    painted = ctx.wait_log("painted", h, timeout=3, state="paused")
    time.sleep(0.6)  # past any refocus still on its way
    r = subprocess.run(["wlrctl", "toplevel", "find", "app_id:couchmix-launcher", "state:active"])
    ctx.check("menu_kept_after_a_quick_home", first and painted and r.returncode == 0,
              {"home_after_first_frame_ms": round((h - first["t"]) * 1000, 1) if first else None,
               "launcher_active": r.returncode == 0})
    ctx.shot("s3-quick-home-after-restart", 0)
    m = time.monotonic()
    sup.call("resume", t=m)
    frozen = ctx.wait_log("frozen", m, timeout=2)
    ctx.check("resume_after_it_freezes_on_a_clear_frame",
              frozen and not [e for e in ctx.events(m) if e["kind"] == "freeze_without_clear_frame"],
              frozen and frozen.get("clear_ms"))
    sup.call("force_quit")


MOCKS = os.path.join(os.path.dirname(os.path.dirname(HERE)), "docs", "design", "shots")
CLOCK = (1396, 38, 1566, 94)  # the top bar's time: the mockups say 7:42 PM
# The top bar's avatar (and its ring): the active profile's since milestone
# 017, where the mockups draw a placeholder "C".
AVATAR = (1562, 24, 1646, 108)


# What milestone 015 changed on purpose, left out of the comparison:
# Display's TV mode is one row now (a picker has the modes), with
# the room background under it, so the pane at the right isn't the mockup's; and
# the pairing screen's looking row is as tall as a pad's, which moves Done
# down. Milestone 018 put Network after Controllers: the sections from it
# down are a row lower than the mockup's.
SKIP = {"settings": [(700, 250, 1920, 960), (100, 540, 700, 960)], "pairing": [(480, 570, 1440, 830)]}


def differs(shot, mock, stride=2, by=40, skip=()):
    """The share of pixels (every stride-th each way) that differ by more
    than by in a channel, the clock, the avatar and the skip boxes left out, and a
    side-by-side of the two at half size with the difference, next to the
    shot."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter
    QGuiApplication.instance() or QGuiApplication([])
    a = QImage(shot).convertToFormat(QImage.Format.Format_RGB32)
    b = QImage(mock).convertToFormat(QImage.Format.Format_RGB32)
    if a.size() != b.size():
        return 1.0
    w, h, line = a.width(), a.height(), a.bytesPerLine()
    pa, pb = bytes(a.constBits()), bytes(b.constBits())
    diff = QImage(w, h, QImage.Format.Format_RGB32)
    diff.fill(QColor("black"))
    bad = n = 0
    for y in range(0, h, stride):
        for x in range(0, w, stride):
            if any(l <= x < r and t <= y < bo for l, t, r, bo in (CLOCK, AVATAR) + tuple(skip)):
                continue
            i = y * line + 4 * x
            d = max(abs(pa[i] - pb[i]), abs(pa[i + 1] - pb[i + 1]), abs(pa[i + 2] - pb[i + 2]))
            n += 1
            bad += d > by
            v = min(255, 3 * d)
            diff.setPixel(x, y, 0xff000000 | v << 16 | v << 8 | v)
    side = QImage(w * 3 // 2, h // 2, QImage.Format.Format_RGB32)
    p = QPainter(side)
    for k, img in enumerate((b, a, diff)):
        p.drawImage(QRect(k * w // 2, 0, w // 2, h // 2), img)
    p.end()
    side.save(shot[:-4] + "-vs-mockup.png")
    return bad / n


# Text on the ground in each mocked-up screen, as (x0, y0, x1, y1): what
# ink() weighs. differs() can't see a whole weight's change (milestone 014's
# review found every word a step lighter than the mockups at 0.25-0.78%).
INK = {
    "home": [(1528, 980, 1640, 1032), (1730, 980, 1805, 1032)],  # the hints' words
    "suspended": [(1528, 980, 1640, 1032), (1730, 980, 1805, 1032)],
    "all": [(115, 100, 335, 160), (1510, 192, 1805, 235), (1565, 980, 1805, 1032)],
    "settings": [(145, 307, 600, 452), (715, 192, 880, 227)],
    "pairing": [(650, 225, 1270, 410)],
}


def ink(shot, mock, regions, ground, text):
    """How much ink the shot's text has against the mockup's, in regions
    of text on the ground: each pixel counts as far as it is from the
    ground towards the text's colour, by luma. 1.0 is the same weight."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QColor, QGuiApplication, QImage
    QGuiApplication.instance() or QGuiApplication([])

    def luma(c):
        c = QColor(c)
        return 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()

    g, span = luma(ground), luma(text) - luma(ground)
    total = []
    for path in (shot, mock):
        img = QImage(path).convertToFormat(QImage.Format.Format_RGB32)
        line, px = img.bytesPerLine(), bytes(img.constBits())
        s = 0.0
        for x0, y0, x1, y1 in regions:
            for y in range(y0, y1):
                for x in range(x0, x1):
                    i = y * line + 4 * x
                    v = (0.114 * px[i] + 0.587 * px[i + 1] + 0.299 * px[i + 2] - g) / span
                    s += min(1.0, max(0.0, v))
        total.append(s)
    return total[0] / total[1] if total[1] else 0.0


def all_games(ctx, pad, shot, appearance):
    """All games in dark, then light, before anything is played (its order
    is the mockup's): from the row's last tile and back to it, then back in
    dark on the row's first game, Breakout, where design() goes on."""
    row = len(DESIGN_GAMES)  # the games, then All games
    for _ in range(row):
        pad.press("right", 0.1)
    t = pad.press("confirm", 0.3)
    ctx.check("all_games_opens", ctx.wait_log("screen", t, timeout=2, screen="all"))
    shot("d-all-dark", "G-AllGames-dark")
    pad.press("back", 0.3)
    appearance("light")
    pad.press("confirm", 0.3)
    shot("d-all-light", "G-AllGames-light")
    pad.press("back", 0.3)
    appearance("dark")
    for _ in range(row):
        pad.press("left", 0.1)
    time.sleep(0.3)


# The fake's design seed, recently played first (console/tests/fake_library_supervisor.py).
DESIGN_GAMES = ["Breakout", "Planetoid", "Snowline", "Mansion", "Pathfinder", "Exolon", "Pixelcrypt", "Sub Strike",
                "Unit 4", "Blocks4", "Columns"]


def design(ctx):
    """Home, All games, a suspended game and its Options menu, Settings and
    the pairing screen, in light and dark, against the fake's design seed
    (the mockups' own library) and the Settings mockup's TV
    (design-tv.json), on a Nintendo pad as the mockups draw its +: each shot
    beside its mockup (docs/design/shots), and how much of it differs. The
    pad is keyed as the Pro Controller couchmix-bt's fake pairs first, so
    the pairing screen lists the two as one, as the mockup does."""
    a = ctx.args
    pad = FakeInput(a.input_socket)
    pad.set_pads([dict(FakeInput.PAD, key="e4:17:d8:00:01:01", name="Pro Controller", layout="nintendo")])
    sup = Client(a.socket)
    if not ctx.wait_log("first_content", 0, timeout=30):
        sys.exit("no first frame with content")
    time.sleep(1.5)  # Snowline says it's at 35%

    def shot(name, mock):
        ctx.shot(name, 0.8)
        screen, mode = name[2:].rsplit("-", 1)
        share = differs(os.path.join(a.out, name + ".png"), os.path.join(MOCKS, mock + ".png"),
                        skip=SKIP.get(screen, ()))
        ctx.summary.setdefault("differs", {})[name] = round(share, 4)
        ctx.check(f"{name}_matches_{mock}", share < 0.01, f"{share:.2%}")
        if screen in INK:
            t = THEMES[mode]
            k = ink(os.path.join(a.out, name + ".png"), os.path.join(MOCKS, mock + ".png"), INK[screen],
                    t["ground"], t["text"])
            ctx.summary.setdefault("ink", {})[name] = round(k, 3)
            ctx.check(f"{name}_weight_of_{mock}", 0.9 <= k <= 1.1, f"{k:.0%} of its ink")

    def settings():
        """Open Settings from the Library carousel."""
        pad.press("up", 0.2)
        pad.press("right", 0.2)
        pad.press("right", 0.2)
        pad.press("confirm", 0.4)

    def look(mode):
        """Choose a room through Display, then return to the sections."""
        scene = "midday" if mode == "light" else "late-night"
        pad.press("confirm", 0.2)
        pad.press("down", 0.12)
        pad.press("down", 0.12)
        pad.press("confirm", 0.2)
        for _ in range(5):  # first entry is Automatic
            pad.press("up", 0.1)
        for _ in range(2 if mode == "light" else 5):
            pad.press("down", 0.12)
        t = pad.press("confirm", 0.3)
        ctx.check(f"room_{scene}", ctx.wait_log("picker_close", t, timeout=2, chosen=scene))
        pad.press("back", 0.3)

    def appearance(mode):
        """From home and back, the gear's focus then left for the row."""
        settings()
        look(mode)
        pad.press("back", 0.3)
        pad.press("back", 0.3)

    def pairing(name, mock):
        """Settings' Controllers, Pair a controller; shot before
        couchmix-bt's fake puts a pad of its own in pairing mode (2 s in,
        on a visit after the first); Done, and back to Display."""
        pad.press("down", 0.12)
        pad.press("down", 0.2)
        pad.press("confirm", 0.2)
        t = pad.press("confirm", 0.1)
        ctx.check(f"{name}_opens", ctx.wait_log("pair_open", t, timeout=3, why="menu"))
        shot(name, mock)
        pad.press("confirm", 0.3)  # Done
        pad.press("back", 0.2)
        pad.press("up", 0.12)
        pad.press("up", 0.3)

    shot("d-home-light", "G-Home-light")
    appearance("dark")
    shot("d-home-dark", "G-Home-dark")
    all_games(ctx, pad, shot, appearance)
    pad.press("right", 0.3)
    m = time.monotonic()
    pad.press("confirm", 0.1)  # Planetoid starts
    ctx.check("a_starts", sup.wait_state("running", m, 5))
    time.sleep(0.5)
    m = time.monotonic()
    sup.call("home", t=m)
    p = ctx.wait_log("painted", m, timeout=3, state="paused")
    ctx.check("home_suspends", p, round((p["t"] - m) * 1000, 1) if p else None)
    shot("d-suspended-dark", "G-Suspended-dark")
    pad.press("start", 0.3)
    shot("d-options-dark", "G-Options-dark")
    pad.press("back", 0.3)
    appearance("light")
    shot("d-suspended-light", "G-Suspended-light")
    pad.press("start", 0.3)
    shot("d-options-light", "G-Options-light")
    m = time.monotonic()
    pad.press("confirm", 0.1)  # Close game
    ctx.check("close_game_quits", sup.wait_state("idle", m, 8))
    settings()
    shot("d-settings-light", "G-Settings-light")
    pairing("d-pairing-light", "G-Pairing-light")
    look("dark")
    shot("d-settings-dark", "G-Settings-dark")
    pairing("d-pairing-dark", "G-Pairing-dark")
    look("light")
    pad.press("back", 0.3)
    ctx.check("no_hidden_frames", ctx.hidden() == 0, ctx.hidden())


def main():
    rt = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=["screens", "real", "systemd", "design"])
    p.add_argument("--socket", default=os.path.join(rt, "couchmix.sock"))
    p.add_argument("--input-socket", default=os.path.join(rt, "couchmix-input.sock"))
    p.add_argument("--bt-socket", default=os.path.join(rt, "couchmix-bt.sock"))
    p.add_argument("--system-socket", default=os.path.join(rt, "couchmix-system.sock"))
    p.add_argument("--results", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--cycles", type=int, default=10)
    p.add_argument("--appearance", choices=["light", "dark"], default="light",
                   help="screens: the appearance the launcher was started in")
    a = p.parse_args()
    ctx = Ctx(a)
    {"screens": screens, "real": real, "systemd": systemd, "design": design}[a.mode](ctx)
    sys.exit(ctx.save())


if __name__ == "__main__":
    main()
