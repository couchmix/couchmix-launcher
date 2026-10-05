#!/usr/bin/env python3
"""Drives the launcher in the Docker sim under headless labwc (run.sh) and
checks it. Screenshots are grim's, of the whole 1920x1080 output.

  screens  against spike/tests/fake_library_supervisor.py and couchmix-bt's
           fake backend, with presses from a fake couchmix-input socket:
           every screen, screenshotted.
  real     against the real supervisor, couchmix-input (no pads: no /dev)
           and runner: launch probe.wasc from the launcher (keys through
           wtype), then Home and Resume through the supervisor socket,
           timing Home to the painted menu and checking nothing is drawn
           while the game is in front.
  systemd  under the user manager, with the unit from launcher/systemd
           (after spike/sim/systemd-run-checks.sh; see init.sh): kill and
           restart, a restart while a game is in front, and Home the
           moment one has drawn its first frame.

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
    a = ctx.args
    pad = FakeInput(a.input_socket)
    sup = Client(a.socket)
    bt = Client(a.bt_socket)
    if not ctx.wait_log("first_content", 0, timeout=30):
        sys.exit("no first frame with content")
    time.sleep(1.0)
    pid = ctx.launcher_pid()
    ctx.summary["memory_at_start"] = ctx.memory(pid)

    def tiles():
        """The library's tiles, worked out as the launcher does."""
        games = lib.sort_games((sup.call("library") or {}).get("games") or [])
        carts = (sup.call("list") or {}).get("carts") or []
        return ([f"game:{g['id']}" for g in games] + [f"cart:{c}" for c in carts]
                + ["add", "controllers", "settings"])

    def to(key):
        """Focus a library tile (an index, or its key) from wherever focus
        is, along the grid."""
        keys = tiles()
        index = key if isinstance(key, int) else keys.index(key)
        e = [x for x in ctx.events() if x["kind"] == "focus_moved" and x["screen"] == "library"
             or x["kind"] == "screen" and x["screen"] == "library"]
        at = (e[-1].get("to") if e[-1]["kind"] == "focus_moved" else e[-1].get("focus")) if e else 0
        at = at or 0
        while at // 5 > index // 5:
            pad.press("up", 0.06)
            at -= 5
        while at // 5 < index // 5:
            pad.press("down", 0.06)
            at = min(len(keys) - 1, at + 5)  # onto a short last row: its last tile
        while at != index:
            pad.press("right" if index > at else "left", 0.06)
            at += 1 if index > at else -1

    # The fake's demo library, recently played first: 0 Probe, 1 Hello GL,
    # 2 Lantern Keep, 3 the long name; then by when added: 4 starfield-racer
    # (downloading), 5 missing (failed), 6 Neon Drift (can't be played),
    # 7 Blocks Party, 8 Save Hog; 9-14 dev carts; 15 Add a game; 16 Controllers;
    # 17 Settings.
    ctx.shot("01-library")
    to(17)
    ctx.shot("02-library-bottom")
    to(0)
    pad.press("confirm", 0.3)
    ctx.shot("03-game-installed")
    for _ in range(3):
        pad.press("down", 0.1)  # Clear save data
    pad.press("confirm", 0.3)
    ctx.shot("04-confirm-clear-save")
    pad.press("back", 0.2)
    pad.press("back", 0.3)
    for i, name in ((4, "05-game-downloading"), (5, "06-game-failed"), (6, "07-game-unplayable"),
                    (3, "08-game-long-name"), (2, "09-game-not-installed")):
        to(i)
        pad.press("confirm", 0.4)
        ctx.shot(name, 0.8 if i == 4 else 0.5)
        pad.press("back", 0.3)

    # Add a game: a shortcut key and typing on the pad, then an address the
    # supervisor refuses.
    to("add")
    pad.press("confirm", 0.4)
    ctx.shot("10-add")
    url = "https://github.com/example/rocket/releases/download/v1.0/rocket.wasc"
    for act in osk.plan(url)[:-1]:
        pad.press(act, 0.025)
    ctx.shot("11-add-typed")
    t = pad.press("start", 0.1)
    ok = ctx.wait_log("add_reply", t, timeout=5)
    ctx.check("add_by_pad_opens_the_page", ok and ctx.wait_log("screen", t, timeout=3, screen="game"))
    ctx.shot("12-game-added-downloading", 1.2)
    pad.press("back", 0.3)
    to("add")
    pad.press("confirm", 0.4)
    for act in osk.plan("ftp://example.com/x.wasc")[:-1]:
        pad.press(act, 0.025)
    t = pad.press("start", 0.1)
    ctx.check("refused_address_says_why", ctx.wait_log("add_refused", t, timeout=5))
    ctx.shot("13-add-refused")
    pad.press("back", 0.3)

    # Controllers, the pairing screen (milestone 012): couchmix-bt's fake
    # has a pad of its own in pairing mode, and a second one pairs on the
    # same visit, in the same session. Then a BlueZ prompt over it.
    to("controllers")
    pad.press("confirm", 0.4)
    ctx.shot("14-controllers")
    t = pad.press("confirm", 0.1)  # Pair controllers
    ctx.check("pairing_opens", ctx.wait_log("pair_open", t, timeout=3, why="menu"))
    ctx.shot("15-pairing", 0.8)
    ctx.check("pairing_finds_a_pad", ctx.wait_log("pair_pad", t, timeout=15, state="connecting"))
    ctx.shot("16-paired")
    t2 = time.monotonic()
    bt.call("fake", op="advertise", address="E4:17:D8:00:04:01", name="Pro Controller", after=0.3)
    ctx.check("a_second_pad_pairs_on_the_same_screen",
              ctx.wait_log("pair_pad", t2, timeout=15, address="E4:17:D8:00:04:01", state="connecting"))
    starts = [e for e in ctx.events(t) if e["kind"] == "pair_start_sent"]
    ctx.check("one_session_for_both", len(starts) == 1, len(starts))
    pad.set_pads([dict(FakeInput.PAD), dict(FakeInput.PAD, key="e4:17:d8:00:04:01", slot=1,
                                            name="Pro Controller", layout="nintendo")])
    ctx.shot("17-paired-two", 0.6)
    bt.call("fake", op="authorize", address="1C:A0:B8:00:00:01")
    t = time.monotonic()
    ctx.check("prompt_shown", ctx.wait_log("prompt", t - 1, timeout=5))
    ctx.shot("17b-bluez-prompt-on-the-pairing-screen")
    t = pad.press("confirm", 0.3)
    ctx.check("prompt_answered", ctx.wait_log("prompt_answer", t, timeout=3, accept=True))
    ctx.check("pairing_stays_after_the_prompt", not ctx.wait_log("pair_close", t, timeout=0.3))
    t = pad.press("back", 0.3)
    ctx.check("b_closes_pairing", ctx.wait_log("pair_close", t, timeout=2, why="back"))
    pad.press("back", 0.3)
    bt.call("forget", address="E4:17:D8:00:04:01")
    pad.set_pads([dict(FakeInput.PAD)])
    time.sleep(4.5)  # the toasts go

    # Toasts: a pad connecting, a download done.
    pad.set_pads([dict(FakeInput.PAD), dict(FakeInput.PAD, key="sim/pad1", slot=1, name="DualSense",
                                            battery="60%")])
    ctx.shot("18-toast-pad-connected", 0.7)
    time.sleep(5)
    sup.call("fake", op="event", event={"event": "download", "id": "nope", "state": "installed"})
    ctx.shot("19-toast-download-done", 0.7)
    time.sleep(5)

    # Home over a (pretend) game, and a pad lost mid-game.
    to(0)
    pad.press("confirm", 0.4)
    m = time.monotonic()
    pad.press("confirm", 0.1)  # Play
    ctx.check("play_launches", sup.wait_state("running", m, 5))
    time.sleep(0.5)
    swaps = len([e for e in ctx.events(m) if e["kind"] == "frames"])
    sup.call("pad_lost", key="sim/pad1", why="silent")  # the second pad dropped: paused
    m = time.monotonic()
    p = ctx.wait_log("painted", m - 1, timeout=3, state="paused")
    ctx.check("pad_lost_paints_the_menu", p)
    ctx.shot("20-home-menu-pad-lost")
    # Then the last one: the pairing screen over the paused game, and B
    # back to the Home menu.
    m = time.monotonic()
    pad.set_pads([])
    ctx.check("pairing_over_a_game_whose_last_pad_dropped",
              ctx.wait_log("pair_open", m, timeout=6, why="no_controller", state="paused"))
    ctx.shot("20b-pairing-over-the-paused-game", 0.8)
    pad.set_pads([dict(FakeInput.PAD)])
    t = pad.press("back", 0.4)
    ctx.check("b_goes_back_to_the_home_menu", ctx.wait_log("pair_close", t, timeout=2, state="paused"))
    sup.call("resume")
    sup.wait_state("running", m, 3)
    time.sleep(0.5)
    m = time.monotonic()
    sup.call("home", t=m)
    p = ctx.wait_log("painted", m, timeout=3, state="paused")
    ctx.check("home_painted", p, round((p["t"] - m) * 1000, 1) if p else None)
    pad.press("down", 0.3)
    ctx.shot("21-home-menu-focus-moved")
    pad.press("up", 0.1)
    m = time.monotonic()
    pad.press("confirm", 0.1)  # Resume
    ctx.check("resume", sup.wait_state("running", m, 3))
    time.sleep(0.5)
    m = time.monotonic()
    sup.call("home", t=m)
    ctx.wait_log("painted", m, timeout=3, state="paused")
    # Quit to library is second from the end: up wraps round to it.
    pad.press("up", 0.1)
    pad.press("up", 0.1)
    m = time.monotonic()
    pad.press("confirm", 0.1)  # Quit to library
    ctx.check("quit_to_library", sup.wait_state("idle", m, 8))
    ctx.check("painted_after_quit", ctx.wait_log("painted", m, timeout=3, state="idle"))
    ctx.shot("22-page-after-quit", 0.8)

    # Settings and the power menu (milestone 006), with couchmix-system over
    # a recorded 4K30 TV's wlr-randr and a stand-in PipeWire (run.sh).
    system = Client(a.system_socket)

    def system_state(pred, since, timeout=5):
        return system.wait(lambda m: m.get("event") == "system" and pred(m), since, timeout)

    def mode_of(m):
        return ((m["display"].get("outputs") or [{}])[0].get("mode") or {}).get("id")

    first = system_state(lambda m: True, 0, 10)
    ctx.check("4k30_tv_put_in_1080p60", first and mode_of(first) == "1920x1080@60000", first and mode_of(first))
    pad.press("back", 0.3)
    to("settings")
    pad.press("confirm", 0.5)
    ctx.shot("23-settings-display")
    pad.press("confirm", 0.4)  # Display: its modes
    ctx.shot("24-settings-modes")
    modes = [m["id"] for m in first["display"]["outputs"][0]["modes"]] if first else []
    for _ in range(1 + modes.index("1280x720@60000") if "1280x720@60000" in modes else 0):
        pad.press("down", 0.04)
    t = pad.press("confirm", 0.1)
    ctx.check("mode_on_trial", system_state(
        lambda m: (m["display"].get("trial") or {}).get("mode", {}).get("id") == "1280x720@60000", t))
    ctx.shot("25-keep-display-mode")
    t = pad.press("back", 0.1)  # Go back
    ctx.check("mode_went_back", system_state(lambda m: not m["display"].get("trial")
                                             and mode_of(m) == "1920x1080@60000", t))
    pad.press("down", 0.3)  # Sound
    t = pad.press("right", 0.1)
    ctx.check("volume_up", system_state(lambda m: m["sound"]["volume"] == 85, t))
    ctx.shot("26-settings-sound")
    pad.press("left", 0.1)
    pad.press("down", 0.3)  # Storage
    ctx.shot("27-settings-storage")
    pad.press("down", 0.5)  # About
    ctx.shot("28-settings-about")
    pad.press("down", 0.2)  # Restart
    pad.press("confirm", 0.4)
    ctx.shot("29-restart-confirm")  # on Cancel
    pad.press("left", 0.3)
    t = pad.press("confirm", 0.1)
    ctx.check("restart_is_a_dry_run_here",
              system_state(lambda m: (m.get("power") or {}).get("state") == "dry_run", t, 10))
    ctx.shot("30-restart-dry-run-toast", 0.6)
    pad.press("back", 0.4)  # the library
    t = pad.hold("home", 2.4)
    ctx.check("home_held_is_nothing", not ctx.wait_log("power_menu", t, timeout=0.5))
    t = time.monotonic()
    wtype("XF86PowerOff")  # as the Pi's power button
    ctx.check("power_key_opens_the_power_menu", ctx.wait_log("power_menu", t, timeout=2))
    ctx.shot("31-power-menu")
    pad.press("back", 0.3)

    ctx.check("no_hidden_frames", ctx.hidden() == 0, ctx.hidden())
    ctx.summary["frames_records_during_game"] = swaps
    ctx.summary["memory_after"] = ctx.memory(pid)
    ctx.summary["frames"] = [e for e in ctx.events() if e["kind"] == "frames"][-4:]
    ctx.summary["toasts"] = [e["text"] for e in ctx.events() if e["kind"] == "toast"]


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
    ctx.summary["library_idle_5s_cpu_s"] = round(ctx.cpu_s(pid) - c0, 2)
    ctx.check("pairing_stays_closed", not [e for e in ctx.events(m) if e["kind"] == "pair_open"])
    ctx.shot("r1-library-dev-carts")
    carts = (sup.call("list") or {}).get("carts") or []
    games = (sup.call("library") or {}).get("games") or []
    if "probe.wasc" not in carts:
        sys.exit(f"no probe.wasc in {carts}")
    idx = len(games) + carts.index("probe.wasc")
    # wtype can drop a key, so each move is checked against focus_moved.
    at = 0
    for _ in range(4 * idx + 4):
        if at == idx:
            break
        m = time.monotonic()
        wtype("Right")
        e = ctx.wait_log("focus_moved", m, timeout=1.0, screen="library")
        if e:
            at = e["to"]
    ctx.check("keyboard_moves_focus", at == idx, at)
    m = time.monotonic()
    wtype("Return")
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
            ctx.shot("r3-home-over-paused-game", 0.5)
        time.sleep(0.4)
        m = time.monotonic()
        if i % 2:
            sup.call("resume", t=m)
        else:
            wtype("Return")  # Resume, the menu's first item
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
    wtype("Up", "Up", "Return")  # Quit to library, second from the end
    ctx.check("quit_to_library", sup.wait_state("idle", m, 10))
    ctx.check("painted_after_quit", ctx.wait_log("painted", m, timeout=3, state="idle"))
    ctx.shot("r5-after-quit", 0.8)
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
    subprocess.run(["systemctl", "--user", "kill", "-s", "KILL", "couchmix-launcher.service"])
    s = ctx.wait_log("launcher_start", t, timeout=15)
    f = ctx.wait_log("first_frame", t, timeout=15)
    c = ctx.wait_log("first_content", t, timeout=15 if content else 2)
    r = lambda e: round(e["t"] - t, 3) if e else None  # noqa: E731
    return {"launcher_start_s": r(s), "first_frame_s": r(f), "first_content_s": r(c)}


def systemd(ctx):
    """Under the user manager (spike/sim/systemd-run-checks.sh has set it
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
    # The library's place comes back after a kill (milestone 006): two
    # tiles right, then killed once launcher-state.json has it.
    time.sleep(0.5)
    m = time.monotonic()
    wtype("Right", "Right")
    moved = [e["to"] for e in ctx.events(m) if e["kind"] == "focus_moved" and e["screen"] == "library"]
    time.sleep(1.0)
    t = time.monotonic()
    restart(ctx)
    back = ctx.wait_log("place_restored", t, timeout=5)
    ctx.check("place_kept_across_a_kill", moved and back and back["index"] == moved[-1],
              {"moved_to": moved[-1] if moved else None, "restored": back and back["index"]})
    sup = Client(a.socket)
    m = time.monotonic()
    sup.call("launch", cart="probe.wasc")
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
    sup.call("reset_failures", cart="probe.wasc")  # the force quits before count as failures
    m = time.monotonic()
    sup.call("launch", cart="probe.wasc")
    if not sup.wait_state("running", m, 20):
        return ctx.check("menu_kept_after_a_quick_home", False, "probe didn't run")
    time.sleep(1)
    subprocess.run(["systemctl", "--user", "reset-failed", "couchmix-launcher.service"])
    t = time.monotonic()
    subprocess.run(["systemctl", "--user", "kill", "-s", "KILL", "couchmix-launcher.service"])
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
CLOCK = (1480, 60, 1650, 116)  # the top bar's time: the mockups say 7:42 PM


def differs(shot, mock, stride=2, by=40):
    """The share of pixels (every stride-th each way) that differ by more
    than by in a channel, the clock left out, and a side-by-side of the two
    at half size with the difference, next to the shot."""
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
            if CLOCK[0] <= x < CLOCK[2] and CLOCK[1] <= y < CLOCK[3]:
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


# The fake's design seed, recently played first (spike/tests/fake_library_supervisor.py).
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
        share = differs(os.path.join(a.out, name + ".png"), os.path.join(MOCKS, mock + ".png"))
        ctx.summary.setdefault("differs", {})[name] = round(share, 4)
        ctx.check(f"{name}_matches_{mock}", share < 0.01, f"{share:.2%}")

    def settings():
        """Settings, from the gear: up goes where the bar was left, the
        avatar the first time."""
        t = pad.press("up", 0.2)
        e = ctx.wait_log("focus_moved", t, timeout=1, screen="home")
        if e and e.get("to") == "avatar":
            pad.press("right", 0.2)
        pad.press("confirm", 0.4)

    def look(mode):
        """On Settings' Display: in among its settings (on Automatic, the
        TV mode in use), down past the TV's four modes to Light, or Dark
        under it, A; and back out to the sections."""
        pad.press("confirm", 0.2)
        for _ in range(4 if mode == "light" else 5):
            pad.press("down", 0.12)
        t = pad.press("confirm", 0.3)
        ctx.check(f"appearance_{mode}", ctx.wait_log("appearance", t, timeout=2, appearance=mode))
        pad.press("back", 0.3)

    def appearance(mode):
        """From home and back, the gear's focus then left for the row."""
        settings()
        look(mode)
        pad.press("back", 0.3)
        pad.press("down", 0.3)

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
    a = p.parse_args()
    ctx = Ctx(a)
    {"screens": screens, "real": real, "systemd": systemd, "design": design}[a.mode](ctx)
    sys.exit(ctx.save())


if __name__ == "__main__":
    main()
