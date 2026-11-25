"""Unit tests for Milestone 023 Launcher UI (Moonlight PC streaming)."""

import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

LAUNCHER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if LAUNCHER not in sys.path:
    sys.path.insert(0, LAUNCHER)

from couchmix_launcher import library_ui as lib  # noqa: E402
from couchmix_launcher import moonlight_ui  # noqa: E402
from couchmix_launcher.console import SECTIONS, Console  # noqa: E402


class FakeSock:
    def __init__(self, up=True):
        self.up = up
        self.sent = []

    def send(self, **msg):
        if not self.up:
            return False
        self.sent.append(msg)
        return True

    def cmds(self):
        return [m.get("cmd") for m in self.sent]

    def last(self, cmd=None):
        items = [m for m in self.sent if cmd is None or m.get("cmd") == cmd]
        return items[-1] if items else None


class FakeClock:
    def __init__(self):
        self.now = 500.0
        self.timers = []

    def __call__(self):
        return self.now

    def timer(self, delay, fn):
        self.timers.append((self.now + delay, fn))

    def advance(self, dt):
        self.now += dt
        ready = [t for t in self.timers if t[0] <= self.now]
        self.timers = [t for t in self.timers if t[0] > self.now]
        for _, fn in ready:
            fn()


HOST_1 = {
    "uuid": "a1b2c3d4-e5f6-4789-abcd-0123456789ab",
    "name": "Living Room PC",
    "address": "192.168.1.50",
    "port": 47984,
    "http_port": 47989,
    "mac": "AA:BB:CC:DD:EE:FF",
    "online": True,
    "status": "online",
    "current_game": 0,
    "codecs": ["h264", "hevc"],
    "paired_at": 1700000000,
}

HOST_2 = {
    "uuid": "b2c3d4e5-f6a7-4890-bcde-1234567890bc",
    "name": "Office Rig",
    "address": "192.168.1.77",
    "port": 47984,
    "http_port": 47989,
    "mac": "11:22:33:44:55:66",
    "online": False,
    "status": "asleep",
    "current_game": 0,
    "codecs": ["h264", "hevc", "av1"],
    "paired_at": 1700000100,
}


def make_ml_game(gid="ml_steam_1", name="Steam Big Picture", host=HOST_1, app_id=881448767, **extra):
    return {
        "id": gid,
        "name": name,
        "state": "installed",
        "runtime": "couchmix-moonlight",
        "adapter": "moonlight",
        "runtime_label": "Stream",
        "online_only": True,
        "no_local_saves": True,
        "source": {
            "kind": "moonlight",
            "host_uuid": host["uuid"],
            "host_name": host["name"],
            "app_id": app_id,
            "app_name": name,
            "mac": host["mac"],
        },
        **extra,
    }


class ConsoleMoonlightTests(unittest.TestCase):
    def make_console(self, games=(), hosts=()):
        sup, inp, bt, sys_sock = FakeSock(), FakeSock(), FakeSock(), FakeSock()
        clock = FakeClock()
        logs = []
        c = Console(sup, inp, bt, lambda ev, **kw: logs.append((ev, kw)), clock.timer, clock=clock, system=sys_sock)
        c.on_sup({"reply_to": "status", "ok": True, "state": "idle"})
        c.on_sup({"reply_to": "library", "ok": True, "games": [dict(g) for g in games]})
        c.on_sup({"reply_to": "profiles", "ok": True, "active": "default",
                  "profiles": [{"id": "default", "name": "Chris", "avatar": 0}]})
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad"}]})
        if hosts:
            c.on_sup({"reply_to": "moonlight_hosts", "ok": True, "hosts": [dict(h) for h in hosts]})
        sup.sent.clear()
        return c, sup, clock

    # ── 1. Entry points ──
    def test_entry_points_route_pair_vs_browse_and_settings_section(self):
        c, sup, _ = self.make_console()
        # No paired PCs: X on Home goes to MoonlightPair
        c.press("x", "pad0")
        self.assertEqual(c.screen, "moonlight_pair")
        self.assertIsNotNone(sup.last("moonlight_discover"))
        c.press("back", "pad0")
        self.assertEqual(c.screen, "home")

        # All Games X also goes to MoonlightPair when unpaired
        c.open_all()
        sup.sent.clear()
        c.press("x", "pad0")
        self.assertEqual(c.screen, "moonlight_pair")
        c.press("back", "pad0")
        self.assertEqual(c.screen, "all")

        # Once a PC is paired, Stream from PC goes directly to MoonlightBrowse
        c.on_sup({"reply_to": "moonlight_hosts", "ok": True, "hosts": [dict(HOST_1)]})
        sup.sent.clear()
        c.press("x", "pad0")
        self.assertEqual(c.screen, "moonlight_browse")
        self.assertEqual(sup.last("moonlight_apps")["host_uuid"], HOST_1["uuid"])
        c.press("back", "pad0")
        self.assertEqual(c.screen, "all")

        # Settings > Console Streaming section exists and reports paired PC count
        self.assertIn(("moonlight", "Console Streaming"), SECTIONS)
        c.open_settings("moonlight")
        sv = c.settings_view()
        sec = next(s for s in sv["sections"] if s["label"] == "Console Streaming")
        self.assertEqual(sec["detail"], "1 PC")
        self.assertIsNotNone(sup.last("moonlight_hosts"))
        self.assertIsNotNone(sup.last("moonlight_settings_get"))

    # ── 2. Discovery, 4-digit PIN pairing, QR code, Pin Steam Big Picture, cancel, manual IP ──
    def test_discover_pair_qr_pin_steam_and_cancel_and_manual_ip(self):
        c, sup, _ = self.make_console()
        c.open_moonlight(back_to="home")
        self.assertEqual(c.screen, "moonlight_pair")
        self.assertTrue(c.moonlight_pair_view()["discovering"])

        # Discovery result arrives
        c.on_sup({
            "reply_to": "moonlight_discover", "ok": True,
            "hosts": [
                {"uuid": HOST_1["uuid"], "name": "Living Room PC", "address": "192.168.1.50",
                 "port": 47984, "http_port": 47989, "mac": HOST_1["mac"], "paired": False, "online": True},
            ],
        })
        pv = c.moonlight_pair_view()
        self.assertFalse(pv["discovering"])
        self.assertEqual([r["label"] for r in pv["rows"]], ["Living Room PC", "Enter IP manually", "Scan again"])
        self.assertGreaterEqual(pv["qr"]["size"], 21)

        # Select discovered PC -> starts PIN pairing using http_port (NEVER HTTPS port 47984!)
        sup.sent.clear()
        c.press("confirm", "pad0")
        start = sup.last("moonlight_pair_start")
        self.assertEqual(start["address"], "192.168.1.50")
        self.assertEqual(start["http_port"], 47989)
        self.assertNotIn("port", start)
        self.assertEqual(c.moonlight_pair_view()["mode"], "pin")

        # Supervisor returns 4-digit PIN and setup_url
        c.on_sup({
            "reply_to": "moonlight_pair_start", "ok": True,
            "pin": "4829", "address": "192.168.1.50",
            "setup_url": "https://docs.lizardbyte.dev/projects/sunshine/latest/",
        })
        pv = c.moonlight_pair_view()
        self.assertEqual(pv["pin"], "4829")
        self.assertEqual(pv["pinDisplay"], "4 8 2 9")
        self.assertIn("Sunshine", pv["instructions"])
        self.assertGreaterEqual(pv["qr"]["size"], 21)
        self.assertEqual(len(pv["qr"]["modules"]), pv["qr"]["size"] ** 2)

        # Cancel with B sends moonlight_pair_cancel and returns to discovery
        sup.sent.clear()
        c.press("back", "pad0")
        self.assertIsNotNone(sup.last("moonlight_pair_cancel"))
        self.assertEqual(c.moonlight_pair_view()["mode"], "discover")

        # Enter IP manually via OSK
        c.press("down", "pad0")  # focus "Enter IP manually"
        c.press("confirm", "pad0")
        self.assertEqual(c.moonlight_pair_view()["mode"], "manual_ip")
        # Submitting empty IP shows validation error
        c.press("start", "pad0")
        self.assertIn("IP address", c.moonlight_pair_view()["kb"]["note"])
        self.assertIsNone(sup.last("moonlight_pair_start"))

        # Type IP:port and submit
        c.type_text("192.168.1.88:47989")
        self.assertEqual(c.moonlight_pair_view()["kb"]["text"], "192.168.1.88:47989")
        c.press("confirm", "pad0")  # field is focused after type_text -> submits
        start2 = sup.last("moonlight_pair_start")
        self.assertEqual(start2["address"], "192.168.1.88")
        self.assertEqual(start2["http_port"], 47989)
        self.assertNotIn("port", start2)
        self.assertEqual(c.moonlight_pair_view()["mode"], "pin")

        # Push events: pairing -> paired with steam_app
        c.on_sup({"event": "moonlight_pair", "state": "pairing", "pin": "1234", "address": "192.168.1.88"})
        self.assertEqual(c.moonlight_pair_view()["pairState"], "pairing")
        c.on_sup({
            "event": "moonlight_pair", "state": "paired", "pin": "1234", "address": "192.168.1.88",
            "host": dict(HOST_1),
            "steam_app": {"app_id": 881448767, "name": "Steam Big Picture"},
        })
        pv = c.moonlight_pair_view()
        self.assertEqual(pv["mode"], "paired")
        self.assertEqual(pv["buttons"][0], "Pin Steam Big Picture to Home")

        # One-press confirm pins Steam Big Picture to Home
        sup.sent.clear()
        c.press("confirm", "pad0")
        pin_cmd = sup.last("moonlight_pin_app")
        self.assertEqual(pin_cmd, {
            "cmd": "moonlight_pin_app",
            "host_uuid": HOST_1["uuid"],
            "app_id": 881448767,
            "app_name": "Steam Big Picture",
        })
        self.assertTrue(c.moonlight_pair_view()["pinnedSteam"])
        self.assertEqual(c.moonlight_pair_view()["buttons"], ["Browse PC apps", "Done"])

        # Failed pairing retry from discovered host preserves http_port (NEVER HTTPS port 47984)
        c.open_moonlight_pair(back_to="home")
        c.on_sup({
            "reply_to": "moonlight_discover", "ok": True,
            "hosts": [
                {"uuid": HOST_2["uuid"], "name": "Office Rig", "address": "192.168.1.77",
                 "port": 47984, "http_port": 47989, "mac": HOST_2["mac"], "paired": False, "online": True},
            ],
        })
        c.press("confirm", "pad0")
        c.on_sup({"event": "moonlight_pair", "state": "failed", "error": "Wrong PIN", "reason": "bad_pin"})
        self.assertEqual(c.moonlight_pair_view()["mode"], "failed")
        self.assertEqual(c.moonlight_pair_view()["error"], "Wrong PIN")
        sup.sent.clear()
        c.press("confirm", "pad0")  # Try again
        retry = sup.last("moonlight_pair_start")
        self.assertEqual(retry["address"], "192.168.1.77")
        self.assertEqual(retry["http_port"], 47989)
        self.assertNotIn("port", retry)

    # ── 3. Browse apps, multi-PC switcher, Pin/Unpin, Refresh, Play Now, Resume highlight ──
    def test_browse_multi_pc_pin_unpin_refresh_play_and_resume_highlight(self):
        steam_rec = make_ml_game("ml_steam", "Steam Big Picture", HOST_1, 881448767)
        c, sup, _ = self.make_console(games=[steam_rec], hosts=[HOST_1, HOST_2])
        c.open_moonlight_browse(back_to="home")
        self.assertEqual(sup.last("moonlight_apps")["host_uuid"], HOST_1["uuid"])

        # Apps reply with active session on Hades (app_id=202)
        c.on_sup({
            "reply_to": "moonlight_apps", "ok": True,
            "host": dict(HOST_1, current_game=202),
            "current_game": 202,
            "apps": [
                {"app_id": 881448767, "name": "Steam Big Picture", "is_hdr_supported": True,
                 "pinned": True, "game_id": "ml_steam", "cover": "", "running": False},
                {"app_id": 202, "name": "Hades", "is_hdr_supported": False,
                 "pinned": False, "game_id": None, "cover": "", "running": True},
            ],
        })
        bv = c.moonlight_browse_view()
        self.assertTrue(bv["multiHost"])
        self.assertEqual(bv["currentGame"], 202)
        self.assertEqual(bv["activeAppName"], "Hades")
        self.assertEqual(bv["apps"][0]["badge"], "Pinned")
        self.assertEqual(bv["apps"][1]["badge"], "Resume")
        self.assertTrue(bv["apps"][1]["running"])

        # Refresh with Y sends force=True
        sup.sent.clear()
        c.press("y", "pad0")
        self.assertEqual(sup.last("moonlight_apps"), {"cmd": "moonlight_apps", "host_uuid": HOST_1["uuid"], "force": True})

        # Unpin focused Steam Big Picture with X (works even with minimal supervisor reply!)
        sup.sent.clear()
        c.press("x", "pad0")
        unpin = sup.last("moonlight_unpin_app")
        self.assertEqual(unpin["host_uuid"], HOST_1["uuid"])
        self.assertEqual(unpin["app_id"], 881448767)
        self.assertEqual(unpin["game_id"], "ml_steam")
        c.on_sup({"reply_to": "moonlight_unpin_app", "ok": True, "save_kept": False})
        self.assertFalse(c.moonlight_browse_view()["apps"][0]["pinned"])
        self.assertEqual(c.moonlight_browse_view()["apps"][0]["badge"], "")
        self.assertIsNone(c.game_rec("ml_steam"))

        # Move to Hades (unpinned, running) -> hints show Resume & Pin
        c.press("right", "pad0")
        hints = dict((w, b) for b, w in c.hints())
        self.assertIn("Resume", hints)
        self.assertIn("Pin", hints)

        # Pin Hades with X
        sup.sent.clear()
        c.press("x", "pad0")
        self.assertEqual(sup.last("moonlight_pin_app")["app_id"], 202)

        # Switch PC with RB -> fetches apps for HOST_2
        sup.sent.clear()
        c.press("rb", "pad0")
        self.assertEqual(c.moonlight_browse_view()["hostUuid"], HOST_2["uuid"])
        self.assertEqual(sup.last("moonlight_apps")["host_uuid"], HOST_2["uuid"])

        # Switch back with LB and Play Now on unpinned app -> pins then auto-launches!
        c.press("lb", "pad0")
        c.ml_browse_sel = 1
        sup.sent.clear()
        c.press("confirm", "pad0")
        self.assertEqual(sup.last("moonlight_pin_app")["app_id"], 202)
        hades_rec = make_ml_game("ml_hades", "Hades", HOST_1, 202)
        c.on_sup({"reply_to": "moonlight_pin_app", "ok": True, "game": hades_rec})
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "ml_hades"})

    # ── 4. GamePage badge, live PC status, "Saves live on your PC", per-game stream preset ──
    def test_game_page_badge_live_status_saves_and_preset_override(self):
        rec = make_ml_game("ml_steam", "Steam Big Picture", HOST_1, 881448767)
        self.assertEqual(lib.runtime_badge(rec), "Stream · Living Room PC")
        self.assertEqual(lib.runtime_badge(rec, include_host=False), "Stream")
        self.assertEqual(lib.runtime_badge({"source": {"kind": "moonlight"}}), "Stream")
        self.assertFalse(lib.has_save(rec))
        self.assertEqual(lib.save_fact(rec), "Saves live on your PC")

        c, sup, _ = self.make_console(games=[rec], hosts=[HOST_1])
        c.open_game("ml_steam")
        self.assertIsNotNone(sup.last("moonlight_hosts"))
        self.assertEqual(sup.last("moonlight_settings_get")["game_id"], "ml_steam")

        # Online status
        pv = c.page_view()
        st = c.page_status_view()
        self.assertEqual(pv["badge"], "Stream · Living Room PC")
        self.assertEqual(pv["host_status"], "Online")
        self.assertIn("Online", st["status"])
        self.assertEqual(pv["actions"][0], "Play on Living Room PC")
        facts = {f["label"]: f["value"] for f in pv["facts"]}
        self.assertEqual(facts["Runtime"], "Stream · Living Room PC")
        self.assertEqual(facts["PC status"], "Online")
        self.assertEqual(facts["Save data"], "Saves live on your PC")
        self.assertNotIn("Size", facts)
        self.assertNotIn("Clear save data", pv["actions"])

        # Asleep status
        c.on_sup({"reply_to": "moonlight_hosts", "ok": True,
                  "hosts": [dict(HOST_1, online=False, status="asleep")]})
        self.assertIn("Asleep", c.page_status_view()["status"])
        self.assertIn("Wake-on-LAN", c.page_status_view()["detail"])

        # Unreachable status
        c.on_sup({"reply_to": "moonlight_hosts", "ok": True,
                  "hosts": [dict(HOST_1, online=False, status="unreachable")]})
        self.assertEqual(c.page_status_view()["tone"], "bad")
        self.assertIn("Unreachable", c.page_status_view()["status"])

        # Per-game stream preset override via Options button (start) on GamePage
        c.press("start", "pad0")
        pick = c.picker_view()
        self.assertEqual(pick["title"], "Stream preset")
        labels = [r["label"] for r in pick["rows"]]
        self.assertEqual(labels, ["Auto", "1080p60", "1440p60", "4K60", "Reset to default"])
        # Move from Reset to default (default ticked) up to 4K60 -> confirm
        c.press("up", "pad0")
        sup.sent.clear()
        c.press("confirm", "pad0")
        req = sup.last("moonlight_settings_set")
        self.assertEqual(req["game_id"], "ml_steam")
        self.assertEqual(req["settings"]["preset"], "4k60")
        self.assertEqual(req["settings"]["resolution"], "3840x2160")
        self.assertIn("4K60", c.page_view()["actions"][1])

        # Reset to default sends settings=None
        c.press("down", "pad0")
        c.press("confirm", "pad0")  # opens preset picker from GamePage button too
        c.press("down", "pad0")  # move to Reset to default
        sup.sent.clear()
        c.press("confirm", "pad0")
        req2 = sup.last("moonlight_settings_set")
        self.assertEqual(req2, {"cmd": "moonlight_settings_set", "game_id": "ml_steam", "settings": None})
        self.assertIn("Default", c.page_view()["actions"][1])

    # ── 5. Live-stream Home overlay: Resume, Disconnect, Quit PC Game ──
    def test_live_stream_home_overlay_resume_disconnect_and_quit_pc_game(self):
        rec = make_ml_game("ml_steam", "Steam Big Picture", HOST_1, 881448767)
        c, sup, _ = self.make_console(games=[rec], hosts=[HOST_1])
        c.on_sup({"event": "state", "state": "running", "game": "ml_steam"})
        c.on_sup({"event": "state", "state": "paused", "game": "ml_steam"})
        self.assertEqual(c.screen, "home")
        self.assertEqual(c.row_tiles()[0]["badge"], "Streaming")

        # Open Home Options overlay
        c.press("start", "pad0")
        self.assertEqual(c.options_view()["items"], ["Resume", "Disconnect", "Quit PC Game", "Game info"])

        # Resume sends resume
        sup.sent.clear()
        c.press("confirm", "pad0")
        self.assertEqual(sup.cmds()[-1], "resume")
        self.assertEqual(c.look(), "clear")
        c.on_sup({"reply_to": "resume", "ok": False, "error": "test_reset"})

        # Disconnect sends quit WITHOUT moonlight_quit_remote
        sup.sent.clear()
        c.press("start", "pad0")
        c.press("down", "pad0")
        c.press("confirm", "pad0")
        self.assertEqual(sup.last("quit")["cmd"], "quit")
        self.assertIsNone(sup.last("moonlight_quit_remote"))
        self.assertTrue(c.closing)

        # Reset paused state and test Quit PC Game
        c.closing = False
        sup.sent.clear()
        c.press("start", "pad0")
        c.press("down", "pad0")
        c.press("down", "pad0")
        c.press("confirm", "pad0")
        self.assertEqual(sup.last("moonlight_quit_remote"), {
            "cmd": "moonlight_quit_remote",
            "host_uuid": HOST_1["uuid"],
            "close_stream": True,
        })
        self.assertTrue(c.closing)

    # ── 6. Wake-on-LAN progress in Launching -> cancel with B or auto-connect ──
    def test_wake_on_lan_launching_progress_cancel_and_autoconnect(self):
        rec = make_ml_game("ml_steam", "Steam Big Picture", HOST_2, 881448767)
        c, sup, _ = self.make_console(games=[rec], hosts=[HOST_2])
        c.press("confirm", "pad0")
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "ml_steam"})

        # WoL waking event immediately displays Launching screen with determinate progress
        c.on_sup({
            "event": "moonlight_waking", "game_id": "ml_steam",
            "host_uuid": HOST_2["uuid"], "host_name": "Office Rig",
            "state": "waking", "elapsed_s": 9, "timeout_s": 45,
        })
        self.assertEqual(c.look(), "launching")
        lv = c.launch_view()
        self.assertEqual(lv["title"], "Waking Office Rig...")
        self.assertAlmostEqual(lv["progress"], 0.2)
        self.assertTrue(lv["waking"])
        self.assertEqual(c.hints(), [("B", "Cancel")])

        # Cancel WoL with B sends quit and returns to content
        sup.sent.clear()
        c.press("back", "pad0")
        self.assertEqual(sup.last("quit")["cmd"], "quit")
        self.assertEqual(c.look(), "content")
        c.on_sup({"event": "moonlight_waking", "game_id": "ml_steam", "host_name": "Office Rig", "state": "cancelled"})
        c.on_sup({"event": "state", "state": "idle"})

        # Second launch: WoL succeeds -> online -> running
        c.press("confirm", "pad0")
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "ml_steam"})
        c.on_sup({
            "event": "moonlight_waking", "game_id": "ml_steam",
            "host_uuid": HOST_2["uuid"], "host_name": "Office Rig",
            "state": "online", "elapsed_s": 12, "timeout_s": 45,
        })
        self.assertEqual(c.launch_view()["title"], "Connecting to Office Rig...")
        c.on_sup({"event": "state", "state": "running", "game": "ml_steam"})
        self.assertIsNone(c.ml_waking)
        self.assertEqual(c.look(), "clear")

    # ── 7. Mid-stream network loss -> friendly reconnect dialog ──
    def test_mid_stream_network_loss_shows_friendly_reconnect_dialog(self):
        rec = make_ml_game("ml_steam", "Steam Big Picture", HOST_1, 881448767)
        c, sup, _ = self.make_console(games=[rec], hosts=[HOST_1])
        c.on_sup({"event": "state", "state": "running", "game": "ml_steam"})
        c.on_sup({
            "event": "terminated", "game": "ml_steam", "game_id": "ml_steam",
            "reason": "crashed", "stream_disconnect_reason": "network_lost",
            "reconnectable": True, "host_name": "Living Room PC",
        })
        c.on_sup({"event": "state", "state": "idle"})

        # Friendly dialog (no generic crash toast, not blocked!)
        self.assertEqual(c.toasts_said, [])
        self.assertNotIn("ml_steam", c.blocked)
        dv = c.dialog_view()
        self.assertEqual(dv["title"], "Lost connection to Living Room PC")
        self.assertEqual(dv["yes"], "Reconnect")
        self.assertEqual(dv["no"], "Back to Library")
        self.assertEqual(dv["focus"], "yes")

        # Confirming Reconnect starts launch again
        c.press("confirm", "pad0")
        self.assertEqual(c.dialog_view(), {})
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "ml_steam"})

        # Trigger again and choose Back to Library
        c.launch_cmd = None
        c.on_sup({
            "event": "terminated", "game": "ml_steam", "game_id": "ml_steam",
            "reason": "crashed", "stream_disconnect_reason": "host_unreachable",
            "reconnectable": True, "host_name": "Living Room PC",
        })
        c.press("right", "pad0")
        c.press("confirm", "pad0")
        self.assertEqual(c.dialog_view(), {})
        self.assertIsNone(c.launch_cmd)

        # Clean disconnect is completely quiet
        c.on_sup({
            "event": "terminated", "game": "ml_steam", "game_id": "ml_steam",
            "reason": "exited", "stream_disconnect_reason": "clean_disconnect",
            "reconnectable": False, "host_name": "Living Room PC",
        })
        self.assertEqual(c.dialog_view(), {})
        self.assertEqual(c.toasts_said, [])

    # ── 8. Settings > Console Streaming presets, WoL, telemetry, Unpair confirmation ──
    def test_settings_pc_streaming_presets_toggles_and_unpair_confirm(self):
        c, sup, _ = self.make_console(hosts=[HOST_1])
        c.open_settings("moonlight")
        c.on_sup({
            "reply_to": "moonlight_settings_get", "ok": True,
            "settings": {"preset": "auto", "resolution": "1920x1080", "fps": 60,
                         "bitrate_kbps": 20000, "codec": "auto", "audio_config": "stereo",
                         "wol_enabled": True, "stats_overlay": False},
            "effective": {"resolution": "3840x2160", "fps": 60, "codec": "hevc", "bitrate_kbps": 45000},
        })
        # Enter Console Streaming pane
        c.press("confirm", "pad0")
        # Row 0: Pair a PC, Row 1: Living Room PC, Row 2: Quality preset, Row 3: Video codec,
        # Row 4: Bitrate, Row 5: Wake-on-LAN, Row 6: Stream telemetry overlay
        c.press("down", "pad0")  # Living Room PC
        c.press("confirm", "pad0")  # Host picker: Browse apps / Unpair PC
        self.assertEqual([r["label"] for r in c.picker_view()["rows"]], ["Browse apps", "Unpair PC"])
        c.press("down", "pad0")
        c.press("confirm", "pad0")  # Opens destructive Unpair confirm dialog
        dv = c.dialog_view()
        self.assertEqual(dv["title"], "Unpair Living Room PC?")
        self.assertEqual(dv["focus"], "no")  # destructive starts on Cancel
        c.press("left", "pad0")
        sup.sent.clear()
        c.press("confirm", "pad0")
        self.assertEqual(sup.last("moonlight_unpair"), {
            "cmd": "moonlight_unpair",
            "host_uuid": HOST_1["uuid"],
            "remove_pinned": True,
        })

        # Quality preset -> pick 4K at 60 fps
        c.press("down", "pad0")  # Quality preset
        c.press("confirm", "pad0")
        c.press("down", "pad0")  # 1080p60
        c.press("down", "pad0")  # 1440p60
        c.press("down", "pad0")  # 4K60
        sup.sent.clear()
        c.press("confirm", "pad0")
        self.assertEqual(sup.last("moonlight_settings_set")["settings"]["preset"], "4k60")

        # Video codec (currently "hevc" from 4k60 preset) -> move down to H.264
        c.press("down", "pad0")
        c.press("confirm", "pad0")
        c.press("down", "pad0")
        sup.sent.clear()
        c.press("confirm", "pad0")
        self.assertEqual(sup.last("moonlight_settings_set")["settings"]["codec"], "h264")

        # Bitrate (currently 45000 from 4k60 preset) -> move down to 60 Mbps
        c.press("down", "pad0")
        c.press("confirm", "pad0")
        c.press("down", "pad0")
        sup.sent.clear()
        c.press("confirm", "pad0")
        self.assertEqual(sup.last("moonlight_settings_set")["settings"]["bitrate_kbps"], 60000)

        # Wake-on-LAN toggle (True -> False)
        c.press("down", "pad0")
        sup.sent.clear()
        c.press("confirm", "pad0")
        self.assertEqual(sup.last("moonlight_settings_set"), {
            "cmd": "moonlight_settings_set",
            "settings": {"wol_enabled": False},
        })

        # Stream telemetry overlay toggle (False -> True)
        c.press("down", "pad0")
        sup.sent.clear()
        c.press("confirm", "pad0")
        self.assertEqual(sup.last("moonlight_settings_set"), {
            "cmd": "moonlight_settings_set",
            "settings": {"stats_overlay": True},
        })

        # All views serialize cleanly to JSON
        for view in (c.settings_view, c.moonlight_pair_view, c.moonlight_browse_view,
                     c.page_view, c.page_status_view, c.launch_view, c.dialog_view, c.options_view):
            json.dumps(view())

    # ── 9. Settings rollback on rejection & per-game reply without game_id ──
    def test_settings_720p60_and_rollback_on_rejection(self):
        rec = make_ml_game("ml_steam", "Steam Big Picture", HOST_1, 881448767)
        c, sup, _ = self.make_console(games=[rec], hosts=[HOST_1])
        c.open_settings("moonlight")
        c.on_sup({
            "reply_to": "moonlight_settings_get", "ok": True,
            "settings": {"preset": "1080p60", "resolution": "1920x1080", "fps": 60,
                         "bitrate_kbps": 20000, "codec": "auto", "audio_config": "stereo",
                         "wol_enabled": True, "stats_overlay": False},
            "effective": {"resolution": "1920x1080", "fps": 60, "codec": "hevc", "bitrate_kbps": 20000},
        })
        # Optimistically choose 720p60, then supervisor rejects it -> rolls back!
        sup.sent.clear()
        c.moonlight_picker_choose({"kind": "ml_preset"}, "720p60")
        self.assertEqual(c.ml_settings["preset"], "720p60")
        self.assertEqual(sup.last("moonlight_settings_set")["settings"]["preset"], "720p60")
        c.on_sup({"reply_to": "moonlight_settings_set", "ok": False, "error": "bad_settings",
                  "detail": "Preset not supported."})
        self.assertEqual(c.ml_settings["preset"], "1080p60")
        self.assertEqual(c.ml_settings["resolution"], "1920x1080")
        self.assertEqual(c.ml_settings["bitrate_kbps"], 20000)
        self.assertIsNotNone(sup.last("moonlight_settings_get"))
        self.assertEqual(c.toasts_said[-1], "Preset not supported.")

        # Per-game override: reply without game_id still updates game override without clobbering ml_effective
        c.open_game("ml_steam")
        sup.sent.clear()
        c.moonlight_picker_choose({"kind": "ml_game_preset", "game_id": "ml_steam"}, "4k60")
        c.on_sup({
            "reply_to": "moonlight_settings_set", "ok": True,
            "settings": dict(c.ml_settings),
            "effective": {"resolution": "3840x2160", "fps": 60, "codec": "hevc", "bitrate_kbps": 45000},
            "game_override": {"preset": "4k60", "resolution": "3840x2160", "fps": 60, "bitrate_kbps": 45000},
        })
        self.assertEqual(c.ml_game_overrides["ml_steam"]["preset"], "4k60")
        self.assertEqual(c.ml_effective["resolution"], "1920x1080", "global effective must not be clobbered")

        # Per-game override rejected -> reverts cleanly back to 4k60
        c.moonlight_picker_choose({"kind": "ml_game_preset", "game_id": "ml_steam"}, "1440p60")
        self.assertEqual(c.ml_game_overrides["ml_steam"]["preset"], "1440p60")
        c.on_sup({"reply_to": "moonlight_settings_set", "ok": False, "error": "bad_settings"})
        self.assertEqual(c.ml_game_overrides["ml_steam"]["preset"], "4k60")

    # ── 10. Friendly rejection & unreachable reconnect dialog ──
    def test_friendly_rejection_and_unreachable_reconnect_dialog(self):
        rec = make_ml_game("ml_steam", "Steam Big Picture", HOST_1, 881448767)
        c, sup, _ = self.make_console(games=[rec], hosts=[HOST_1])
        c.press("confirm", "pad0")
        c.send_launch("frame")
        c.on_sup({"event": "rejected", "game": "ml_steam", "reason": "host_unreachable"})

        # Opens friendly "Couldn't reach <PC>" dialog with Try again / Back to Library (no raw reason toast!)
        self.assertEqual(c.toasts_said, [])
        dv = c.dialog_view()
        self.assertEqual(dv["title"], "Couldn't reach Living Room PC")
        self.assertEqual(dv["yes"], "Try again")
        self.assertEqual(dv["no"], "Back to Library")
        self.assertEqual(dv["focus"], "yes")

        # Try again starts play again
        c.press("confirm", "pad0")
        self.assertEqual(c.dialog_view(), {})
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "ml_steam"})
        c.launch_cmd = None

        # host_not_paired and cert_mismatch show friendly toasts, NEVER raw reason codes
        for reason in ("host_not_paired", "cert_mismatch"):
            c.on_sup({"event": "rejected", "game": "ml_steam", "reason": reason})
            self.assertEqual(c.dialog_view(), {})
            self.assertNotIn(reason, c.toasts_said[-1])
            self.assertIn("Living Room PC", c.toasts_said[-1])

    # ── 11. open_moonlight auto-routes to Browse & Home/All Games X hint ──
    def test_open_moonlight_auto_routes_to_browse_and_shows_x_hint(self):
        sup, inp, bt, sys_sock = FakeSock(), FakeSock(), FakeSock(), FakeSock()
        clock = FakeClock()
        c = Console(sup, inp, bt, lambda *a, **kw: None, clock.timer, clock=clock, system=sys_sock)
        c.on_sup_up()
        self.assertIn("moonlight_hosts", sup.cmds())
        c.on_sup({"reply_to": "status", "ok": True, "state": "idle"})
        c.on_sup({"reply_to": "library", "ok": True, "games": []})
        c.on_sup({"reply_to": "profiles", "ok": True, "active": "default",
                  "profiles": [{"id": "default", "name": "Chris", "avatar": 0}]})
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad"}]})
        self.assertFalse(c.ml_hosts_loaded)

        # Pressed before hosts finish loading -> opens pair, marks auto-route
        c.open_moonlight(back_to="home")
        self.assertEqual(c.screen, "moonlight_pair")
        self.assertTrue(c.ml_auto_route_browse)

        # Hosts arrive with a paired PC -> auto-routes to moonlight_browse!
        c.on_sup({"reply_to": "moonlight_hosts", "ok": True, "hosts": [dict(HOST_1)]})
        self.assertEqual(c.screen, "moonlight_browse")
        self.assertEqual(c.ml_browse_from, "home")
        self.assertFalse(c.ml_auto_route_browse)

        # Back to Home & All Games: X Stream from PC hint is visible once Moonlight hosts loaded
        c.press("back", "pad0")
        self.assertEqual(c.screen, "home")
        self.assertIn(("X", "Stream from PC"), c.hints())
        c.open_all()
        self.assertIn(("X", "Stream from PC"), c.hints())

    # ── 12. Game Page Quit PC Game when running remotely after Disconnect ──
    def test_game_page_quit_pc_game_when_running_remotely(self):
        rec = make_ml_game("ml_steam", "Steam Big Picture", HOST_1, 881448767)
        running_host = dict(HOST_1, online=True, status="online", current_game=881448767)
        c, sup, _ = self.make_console(games=[rec], hosts=[running_host])
        c.open_game("ml_steam")
        actions = [a[0] for a in c.page_actions()]
        self.assertEqual(actions[0], "Play on Living Room PC")
        self.assertEqual(actions[1], "Quit PC Game")

        # Confirm Quit PC Game -> sends moonlight_quit_remote WITHOUT close_stream
        sup.sent.clear()
        c.press("down", "pad0")
        c.press("confirm", "pad0")
        req = sup.last("moonlight_quit_remote")
        self.assertEqual(req, {"cmd": "moonlight_quit_remote", "host_uuid": HOST_1["uuid"]})
        self.assertNotIn("close_stream", req)
        self.assertFalse(c.closing)

        # Reply clears current_game, removes Quit PC Game, and refreshes hosts
        sup.sent.clear()
        c.on_sup({"reply_to": "moonlight_quit_remote", "ok": True, "cancelled": True, "closed_stream": False})
        self.assertNotIn("Quit PC Game", [a[0] for a in c.page_actions()])
        self.assertIsNotNone(sup.last("moonlight_hosts"))

    # ── 13. AddGame shortcut bar activates Browse itch.io & Stream from PC ──
    def test_add_game_shortcut_bar_reaches_itch_and_moonlight(self):
        c, sup, _ = self.make_console(hosts=[HOST_1])
        c.open_all()
        c.open_add()
        self.assertEqual(c.kb_view()["row"], 0)
        self.assertEqual(c.kb_view()["shortcut"], -1)

        # Up to field, then Up again to shortcut bar (Browse itch.io)
        c.press("up", "pad0")
        self.assertEqual(c.kb_view()["row"], -1)
        self.assertEqual(c.kb_view()["shortcut"], -1)
        c.press("up", "pad0")
        self.assertEqual(c.kb_view()["row"], -2)
        self.assertEqual(c.kb_view()["shortcut"], 0)
        self.assertEqual(c.hints(), [("B", "Cancel"), ("A", "Select")])

        # Confirm on Browse itch.io opens itch screen and B returns to AddGame
        c.press("confirm", "pad0")
        self.assertEqual(c.screen, "itch")
        c.press("back", "pad0")
        self.assertEqual(c.screen, "add")
        self.assertEqual(c.kb_view()["shortcut"], 0)

        # Right moves to Stream from PC -> Confirm opens MoonlightBrowse, B returns to AddGame
        c.press("right", "pad0")
        self.assertEqual(c.kb_view()["shortcut"], 1)
        c.press("confirm", "pad0")
        self.assertEqual(c.screen, "moonlight_browse")
        c.press("back", "pad0")
        self.assertEqual(c.screen, "add")

        # Down returns to field, Down again returns to OSK row 0
        c.press("down", "pad0")
        self.assertEqual(c.kb_view()["row"], -1)
        self.assertEqual(c.kb_view()["shortcut"], -1)
        c.press("down", "pad0")
        self.assertEqual(c.kb_view()["row"], 0)


class _SupervisorAdapterSock:
    """In-process socket adapter wiring Console directly to a real Supervisor."""

    def __init__(self, sup, *, on_broadcast=None):
        self.sup = sup
        self.up = True
        self.sent = []
        self._outbox = queue.Queue()
        self._inbox = queue.Queue()
        self._on_broadcast_hook = on_broadcast
        self._orig_broadcast = sup.broadcast
        sup.broadcast = self._handle_broadcast

    def _handle_broadcast(self, msg, droppable=False):
        if self._on_broadcast_hook:
            self._on_broadcast_hook(msg)
        self._inbox.put(dict(msg))
        return self._orig_broadcast(msg, droppable)

    def send(self, **msg):
        if not self.up:
            return False
        self.sent.append(dict(msg))
        self._outbox.put(dict(msg))
        return True

    def last(self, cmd=None):
        items = [m for m in self.sent if cmd is None or m.get("cmd") == cmd]
        return items[-1] if items else None

    def drain(self, console):
        progressed = False
        while True:
            did_any = False
            while not self._outbox.empty():
                msg = self._outbox.get_nowait()
                cmd = msg.get("cmd")
                res = self.sup.handle(None, msg)
                if isinstance(res, dict):
                    self._inbox.put({**res, "reply_to": cmd})
                did_any = True
                progressed = True
            while not self._inbox.empty():
                ev = self._inbox.get_nowait()
                console.on_sup(ev)
                did_any = True
                progressed = True
            if not did_any:
                break
        return progressed

    def pump_until(self, console, pred, timeout=10.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.drain(console)
            if pred():
                return True
            time.sleep(0.02)
        self.drain(console)
        return bool(pred())


class ConsoleMoonlightEndToEndTests(unittest.TestCase):
    """End-to-end controller tests wiring real Console -> real Supervisor -> FakeSunshineServer."""

    def setUp(self):
        repo_root = os.path.dirname(LAUNCHER)
        console_dir = os.path.join(repo_root, "console")
        console_tests = os.path.join(console_dir, "tests")
        for p in (console_dir, console_tests):
            if p not in sys.path:
                sys.path.insert(0, p)
        import test_moonlight as tm

        self.tmp = tempfile.mkdtemp(prefix="cm-launcher-ml-e2e-")
        self.sunshine = tm.FakeSunshineServer(self.tmp)
        self.sup = tm._make_supervisor(self.tmp)

    def tearDown(self):
        try:
            self.sup.library.writer.flush()
        except Exception:
            pass
        try:
            self.sup.events.close()
        except Exception:
            pass
        self.sunshine.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_full_controller_flow_with_real_supervisor_and_fake_sunshine(self):
        def on_bcast(msg):
            if msg.get("event") == "moonlight_pair" and msg.get("state") == "pin" and msg.get("pin"):
                self.sunshine.expected_pin = msg["pin"]
                self.sunshine.pin_ready_event.set()

        sup_sock = _SupervisorAdapterSock(self.sup, on_broadcast=on_bcast)
        inp, bt, sys_sock = FakeSock(), FakeSock(), FakeSock()
        clock = FakeClock()
        c = Console(sup_sock, inp, bt, lambda *a, **kw: None, clock.timer, clock=clock, system=sys_sock)
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad"}]})
        c.on_sup_up()
        sup_sock.drain(c)
        self.assertTrue(c.ml_hosts_loaded)
        self.assertIn(("X", "Stream from PC"), c.hints())

        # 1. Discover fake Sunshine PC -> pair via discovered row (proves http_port works end-to-end!) -> pin Steam
        escaped_name = self.sunshine.hostname.replace(" ", r"\032")
        fake_avahi = (
            f"=;eth0;IPv4;{escaped_name};_nvstream._tcp;local;"
            f"gaming.local;127.0.0.1;{self.sunshine.http_port};\n"
        )
        real_run = subprocess.run

        def selective_run(cmd, *a, **kw):
            if cmd and cmd[0] == "avahi-browse":
                return subprocess.CompletedProcess(cmd, 0, stdout=fake_avahi, stderr="")
            return real_run(cmd, *a, **kw)

        with patch("subprocess.run", side_effect=selective_run):
            c.press("x", "pad0")  # Home -> Stream from PC (no paired hosts -> MoonlightPair)
            sup_sock.drain(c)

        self.assertEqual(c.screen, "moonlight_pair")
        pv = c.moonlight_pair_view()
        self.assertEqual(pv["rows"][0]["label"], self.sunshine.hostname)
        self.assertEqual(c.ml_discovered[0]["port"], self.sunshine.https_port)
        self.assertEqual(c.ml_discovered[0]["http_port"], self.sunshine.http_port)

        sup_sock.sent.clear()
        c.press("confirm", "pad0")  # Pair discovered host
        start_req = sup_sock.last("moonlight_pair_start")
        self.assertEqual(start_req["address"], "127.0.0.1")
        self.assertEqual(start_req["http_port"], self.sunshine.http_port)
        self.assertNotIn("port", start_req)

        self.assertTrue(sup_sock.pump_until(c, lambda: c.moonlight_pair_view().get("mode") == "paired", timeout=10.0))
        self.assertEqual(c.moonlight_pair_view()["buttons"][0], "Pin Steam Big Picture to Home")

        # One-press pin Steam Big Picture
        c.press("confirm", "pad0")
        sup_sock.drain(c)
        steam_games = [g for g in c.games if g.get("name") == "Steam Big Picture"]
        self.assertEqual(len(steam_games), 1)
        steam_gid = steam_games[0]["id"]

        # 2. Browse -> unpin (proving real supervisor reply clears Pinned badge!) -> re-pin
        c.press("confirm", "pad0")  # "Browse PC apps"
        sup_sock.drain(c)
        self.assertEqual(c.screen, "moonlight_browse")
        bv = c.moonlight_browse_view()
        self.assertEqual(bv["apps"][0]["name"], "Steam Big Picture")
        self.assertTrue(bv["apps"][0]["pinned"])
        self.assertEqual(bv["apps"][0]["badge"], "Pinned")

        c.press("x", "pad0")  # Unpin
        sup_sock.drain(c)
        bv_after = c.moonlight_browse_view()
        self.assertFalse(bv_after["apps"][0]["pinned"])
        self.assertEqual(bv_after["apps"][0]["badge"], "")
        self.assertIsNone(c.game_rec(steam_gid))

        c.press("x", "pad0")  # Re-pin
        sup_sock.drain(c)
        self.assertTrue(c.moonlight_browse_view()["apps"][0]["pinned"])
        self.assertIsNotNone(c.game_rec(steam_gid))

        # 3. Settings > Console Streaming -> select 720p60 and 4k60 + verify rollback on rejected setting
        c.open_settings("moonlight")
        sup_sock.drain(c)
        c.press("confirm", "pad0")  # Enter Console Streaming pane
        c.press("down", "pad0")     # Living Room PC
        c.press("down", "pad0")     # Quality preset
        c.press("confirm", "pad0")  # Open Quality preset picker (focused on Auto)
        for _ in range(4):
            c.press("down", "pad0")  # 1080p60 -> 1440p60 -> 4k60 -> 720p60
        c.press("confirm", "pad0")
        sup_sock.drain(c)
        self.assertEqual(c.ml_settings["preset"], "720p60")
        self.assertEqual(self.sup.library.moonlight_store.load_settings()["preset"], "720p60")

        c.press("confirm", "pad0")  # Open Quality preset picker (focused on 720p60)
        c.press("up", "pad0")       # 4k60
        c.press("confirm", "pad0")
        sup_sock.drain(c)
        self.assertEqual(c.ml_settings["preset"], "4k60")
        self.assertEqual(self.sup.library.moonlight_store.load_settings()["preset"], "4k60")

        # Rejected setting rolls back cleanly to 4k60
        c.moonlight_picker_choose({"kind": "ml_preset"}, "invalid_999p")
        sup_sock.drain(c)
        self.assertEqual(c.ml_settings["preset"], "4k60")
        self.assertEqual(self.sup.library.moonlight_store.load_settings()["preset"], "4k60")

        # 4. Game Page -> Quit PC Game when current_game == app_id (proves /cancel reaches FakeSunshineServer!)
        self.sunshine.current_game = 881448767
        c.open_game(steam_gid)
        sup_sock.drain(c)
        actions = [a[0] for a in c.page_actions()]
        self.assertEqual(actions[:2], ["Play on Living Room PC", "Quit PC Game"])
        c.press("down", "pad0")
        c.press("confirm", "pad0")
        sup_sock.drain(c)
        self.assertEqual(self.sunshine.cancelled_sessions, 1)
        self.assertEqual(self.sunshine.current_game, 0)
        self.assertNotIn("Quit PC Game", [a[0] for a in c.page_actions()])

        # 5. Add Game shortcut bar -> Stream from PC reaches Moonlight Browse!
        c.open_all()
        c.open_add()
        c.press("up", "pad0")       # Address field
        c.press("up", "pad0")       # Shortcut bar: Browse itch.io
        c.press("right", "pad0")    # Shortcut bar: Stream from PC
        c.press("confirm", "pad0")
        sup_sock.drain(c)
        self.assertEqual(c.screen, "moonlight_browse")
        c.press("back", "pad0")
        self.assertEqual(c.screen, "add")


if __name__ == "__main__":
    unittest.main()
