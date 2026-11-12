#!/usr/bin/env python3
"""Unit tests for DRM display-loss watchdog grace and auto-pause in couchmix_supervisor."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
CONSOLE_DIR = os.path.dirname(TESTS_DIR)
for _d in (TESTS_DIR, CONSOLE_DIR):
    if _d not in sys.path:
        sys.path.insert(0, _d)

from supervisor import couchmix_supervisor as sup_mod  # noqa: E402


class FakeClock:
    def __init__(self, start=100.0):
        self.now = float(start)

    def __call__(self):
        return self.now

    def advance(self, dt):
        self.now += float(dt)
        return self.now


class RecordingClient:
    """Minimal non-socket Client sink for capturing Supervisor.broadcast() payloads."""

    def __init__(self):
        self.out = bytearray()
        self.messages = []

    def decode_new(self):
        while b"\n" in self.out:
            line, _, rest = self.out.partition(b"\n")
            self.out = bytearray(rest)
            if line:
                self.messages.append(json.loads(line.decode("utf-8")))
        return self.messages


def write_connector(drm_root, name, status):
    cdir = os.path.join(drm_root, name)
    os.makedirs(cdir, exist_ok=True)
    if status is not None:
        with open(os.path.join(cdir, "status"), "w") as f:
            f.write(status + "\n")


class SupervisorDisplayLossBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="cmx-display-loss-")
        self.root = self.tmp.name
        self.drm_dir = os.path.join(self.root, "drm")
        os.makedirs(self.drm_dir, exist_ok=True)
        for sub in ("carts", "results", "library", "downloads", "saves", "runtime"):
            os.makedirs(os.path.join(self.root, sub), exist_ok=True)
        self.pipes = []
        self.sups = []
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            try:
                p.kill()
                p.wait(timeout=2.0)
            except Exception:
                pass
        for sup in self.sups:
            try:
                sup.library.writer.flush()
            except Exception:
                pass
            try:
                sup.events.close(timeout=2.0)
            except Exception:
                pass
            for fd in (getattr(sup, "wake_r", None), getattr(sup, "wake_w", None)):
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
        for fd in self.pipes:
            try:
                os.close(fd)
            except OSError:
                pass
        self.tmp.cleanup()

    def make_supervisor(self, extra_args=()):
        base = [
            "--socket", os.path.join(self.root, "runtime", "couchmix.sock"),
            "--runtime-dir", os.path.join(self.root, "runtime"),
            "--carts", os.path.join(self.root, "carts"),
            "--results", os.path.join(self.root, "results"),
            "--library", os.path.join(self.root, "library"),
            "--downloads", os.path.join(self.root, "downloads"),
            "--saves", os.path.join(self.root, "saves"),
            "--focus", "none",
            "--no-scope",
            "--drm", self.drm_dir,
            "--heartbeat-deadline", "2.0",
            "--launch-deadline", "15.0",
            "--warmup", "10.0",
            "--load-deadline", "30.0",
            "--display-loss-pause", "5.0",
        ]
        args = sup_mod.arg_parser().parse_args(base + list(extra_args))
        sup = sup_mod.Supervisor(args)
        self.sups.append(sup)
        sup.sent_signals = []

        def fake_to_game(game, sig):
            if game.proc is None or game.exited.is_set():
                return
            sup.sent_signals.append(sig)
            if sig in (signal.SIGUSR1, signal.SIGUSR2, signal.SIGTERM) and game.ctl_w is not None:
                try:
                    os.write(
                        game.ctl_w,
                        {signal.SIGUSR1: b"S", signal.SIGUSR2: b"R", signal.SIGTERM: b"Q"}[sig],
                    )
                except OSError:
                    pass

        sup.to_game = fake_to_game
        sup.flush_client = lambda c: c.decode_new()
        client = RecordingClient()
        sup.clients.append(client)
        sup.test_client = client
        return sup

    def attach_game(self, sup, clock, state="running", cart="sbc-defold-vk.cmx", game_id="defold-vk",
                    warmup_done=True):
        game = sup.new_game(
            key=cart,
            gid=game_id,
            profile="default",
            label="testcart",
            save_dir=os.path.join(self.root, "saves", "default", "testcart"),
            cache_dir=os.path.join(self.root, "saves", "cache"),
            spec={"cart": cart},
        )
        ctl_r, ctl_w = os.pipe()
        os.set_blocking(ctl_r, False)
        self.pipes.extend([ctl_r, ctl_w])
        game.proc = types.SimpleNamespace(pid=999991, poll=lambda: None, returncode=None)
        game.pid = 999991
        game.game_pid = 999992
        game.jail = types.SimpleNamespace(child_pid=999991)
        game.ctl_w = ctl_w
        game.ctl_r = ctl_r
        game.cgroup = ""
        game.started = clock.now - (25.0 if warmup_done else 0.0)
        if state == "launching":
            game.first_frame = None
            game.last_beat = None
            game.frame_beat = None
            game.pending = True
        else:
            first = clock.now - (20.0 if warmup_done else 1.0)
            game.first_frame = first
            game.last_beat = clock.now
            game.frame_beat = clock.now
            game.pending = not warmup_done
            game.front_since = clock.now
        sup.game = game
        sup.state = state
        return game

    def read_ctl(self, game):
        try:
            return os.read(game.ctl_r, 64)
        except BlockingIOError:
            return b""

    def read_events(self, sup):
        sup.events.flush(timeout=2.0)
        path = os.path.join(sup.args.results, "events.jsonl")
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(line) for line in f if line.strip()]


class CliAndConnectorCheckTests(unittest.TestCase):
    def test_cli_flag_defaults_and_overrides(self):
        args = sup_mod.arg_parser().parse_args([])
        self.assertEqual(args.drm, "/sys/class/drm")
        self.assertEqual(args.display_loss_pause, 5.0)

        custom = sup_mod.arg_parser().parse_args(["--drm", "", "--display-loss-pause", "0"])
        self.assertEqual(custom.drm, "")
        self.assertEqual(custom.display_loss_pause, 0.0)

        custom2 = sup_mod.arg_parser().parse_args(["--drm", "/tmp/fake-drm", "--display-loss-pause", "3.25"])
        self.assertEqual(custom2.drm, "/tmp/fake-drm")
        self.assertEqual(custom2.display_loss_pause, 3.25)

    def test_missing_or_empty_drm_treated_as_connected(self):
        self.assertTrue(sup_mod.has_connected_display(""))
        self.assertTrue(sup_mod.has_connected_display(None))
        self.assertTrue(sup_mod.has_connected_display("/nonexistent/sys/class/drm/path"))

        with tempfile.TemporaryDirectory() as d:
            # Empty drm root -> connected
            self.assertTrue(sup_mod.has_connected_display(d))
            # Non-connector sysfs entries (version, card0, renderD128) -> still zero connectors -> connected
            with open(os.path.join(d, "version"), "w") as f:
                f.write("drm 1.1.0 20060810\n")
            os.makedirs(os.path.join(d, "card0"))
            os.makedirs(os.path.join(d, "renderD128"))
            os.makedirs(os.path.join(d, "card0-HDMI-A-1"))  # directory without status file
            self.assertTrue(sup_mod.has_connected_display(d))

    def test_writeback_connector_ignored_alone_and_with_hdmi(self):
        # Writeback alone (Rockchip VOP2 / vc4 / vkms) with any status -> treated as zero real connectors -> True
        for wb_status in ("unknown", "disconnected", "connected"):
            with tempfile.TemporaryDirectory() as d:
                write_connector(d, "card0-Writeback-1", wb_status)
                self.assertTrue(
                    sup_mod.has_connected_display(d),
                    f"Writeback alone ({wb_status}) must be ignored and treated as headless/connected",
                )

        # Writeback + disconnected HDMI-A-1 -> False (even if Writeback reports unknown or connected)
        for wb_status in ("unknown", "disconnected", "connected"):
            with tempfile.TemporaryDirectory() as d:
                write_connector(d, "card0-Writeback-1", wb_status)
                write_connector(d, "card0-HDMI-A-1", "disconnected")
                self.assertFalse(
                    sup_mod.has_connected_display(d),
                    f"Disconnected HDMI-A-1 with Writeback ({wb_status}) must report disconnected",
                )

        # Writeback + connected HDMI-A-1 -> True
        with tempfile.TemporaryDirectory() as d:
            write_connector(d, "card0-Writeback-1", "unknown")
            write_connector(d, "card0-HDMI-A-1", "connected")
            self.assertTrue(sup_mod.has_connected_display(d))

    def test_multiple_real_connectors(self):
        with tempfile.TemporaryDirectory() as d:
            write_connector(d, "card0-HDMI-A-1", "disconnected")
            write_connector(d, "card0-DP-1", "unknown")
            self.assertFalse(sup_mod.has_connected_display(d))

            write_connector(d, "card1-DSI-1", "connected")
            self.assertTrue(sup_mod.has_connected_display(d))


class WatchdogDisplayLossTests(SupervisorDisplayLossBase):
    def test_no_connector_files_or_disabled_drm_preserves_normal_launch_timeouts(self):
        clock = FakeClock(200.0)
        with mock.patch.object(sup_mod.time, "monotonic", clock):
            # Empty drm_dir (zero card*-*/status files) -> normal 15.0s launch_timeout
            sup = self.make_supervisor()
            game = self.attach_game(sup, clock, state="launching", warmup_done=False)
            clock.advance(14.9)
            sup.watchdog_tick(clock.now)
            self.assertIsNone(game.kill_reason)
            clock.advance(0.2)  # 15.1s > 15.0s launch_deadline
            sup.watchdog_tick(clock.now)
            self.assertEqual(game.kill_reason, "launch_timeout")
            self.assertIn("no frame within 15.0s", game.kill_detail)

            # Disabled --drm "" with disconnected file present -> neither pauses running game nor holds off launch_timeout
            write_connector(self.drm_dir, "card0-HDMI-A-1", "disconnected")
            sup_disabled = self.make_supervisor(["--drm", ""])
            game2 = self.attach_game(sup_disabled, clock, state="running")
            clock.advance(10.0)  # > 5.0s display_loss_pause, but --drm is disabled
            sup_disabled.watchdog_tick(clock.now)
            self.assertEqual(sup_disabled.state, "running")
            self.assertIsNone(game2.kill_reason)

            sup_disabled_launch = self.make_supervisor(["--drm", ""])
            game2b = self.attach_game(sup_disabled_launch, clock, state="launching", warmup_done=False)
            clock.advance(15.1)
            sup_disabled_launch.watchdog_tick(clock.now)
            self.assertEqual(game2b.kill_reason, "launch_timeout")

            # Missing --drm path during launching -> normal 15.0s launch_timeout
            sup_missing = self.make_supervisor(["--drm", os.path.join(self.root, "no-such-drm")])
            game3 = self.attach_game(sup_missing, clock, state="launching", warmup_done=False)
            clock.advance(15.1)
            sup_missing.watchdog_tick(clock.now)
            self.assertEqual(game3.kill_reason, "launch_timeout")
            self.assertIn("no frame within 15.0s", game3.kill_detail)

    def test_writeback_ignored_in_supervisor_watchdog(self):
        clock = FakeClock(300.0)
        with mock.patch.object(sup_mod.time, "monotonic", clock):
            # Case 1: Writeback is the ONLY connector (status=disconnected) -> treated as headless -> 15s launch_timeout works, running never auto-pauses
            write_connector(self.drm_dir, "card0-Writeback-1", "disconnected")
            sup_wb_launch = self.make_supervisor()
            game_wb_launch = self.attach_game(sup_wb_launch, clock, state="launching", warmup_done=False)
            clock.advance(15.1)
            sup_wb_launch.watchdog_tick(clock.now)
            self.assertEqual(game_wb_launch.kill_reason, "launch_timeout")

            sup_wb_run = self.make_supervisor()
            game_wb_run = self.attach_game(sup_wb_run, clock, state="running")
            clock.advance(10.0)
            sup_wb_run.watchdog_tick(clock.now)
            self.assertEqual(sup_wb_run.state, "running")
            self.assertIsNone(game_wb_run.kill_reason)

            # Case 2: Writeback (unknown) + HDMI-A-1 (disconnected) -> treated as display lost -> holdoff + auto-pause at 5.0s
            write_connector(self.drm_dir, "card0-Writeback-1", "unknown")
            write_connector(self.drm_dir, "card0-HDMI-A-1", "disconnected")
            sup = self.make_supervisor()
            game = self.attach_game(sup, clock, state="running")
            sup.watchdog_tick(clock.now)
            clock.advance(3.0)
            sup.watchdog_tick(clock.now)
            self.assertIsNone(game.kill_reason)
            self.assertEqual(sup.state, "running")

            clock.advance(2.0)  # 5.0s disconnected -> auto-pause
            sup.watchdog_tick(clock.now)
            self.assertIsNone(game.kill_reason)
            self.assertEqual(sup.state, "paused")
            self.assertEqual(self.read_ctl(game), b"S")

    def test_brief_hdmi_flicker_does_not_autopause_and_tracks_reconnect(self):
        clock = FakeClock(500.0)
        with mock.patch.object(sup_mod.time, "monotonic", clock):
            write_connector(self.drm_dir, "card0-HDMI-A-1", "connected")
            sup = self.make_supervisor()
            game = self.attach_game(sup, clock, state="running")
            sup.watchdog_tick(clock.now)
            self.assertIsNone(sup.display_lost_since)

            # HDMI drops (AVR ALLM / mode-switch resync) for 3.0s (< 5.0s pause)
            write_connector(self.drm_dir, "card0-HDMI-A-1", "disconnected")
            sup.watchdog_tick(clock.now)  # t = 500.0: loss begins
            self.assertEqual(sup.display_lost_since, 500.0)

            for step in (1.0, 1.1, 0.9):  # reaches t = 503.0
                clock.advance(step)
                sup.watchdog_tick(clock.now)
                self.assertIsNone(game.kill_reason)
                self.assertEqual(sup.state, "running")

            # At t = 503.05, HDMI reconnects -> display_lost_since cleared, display_resumed_at recorded
            write_connector(self.drm_dir, "card0-HDMI-A-1", "connected")
            clock.advance(0.05)
            sup.watchdog_tick(clock.now)
            self.assertIsNone(sup.display_lost_since)
            self.assertEqual(sup.display_resumed_at, 503.05)
            self.assertIsNone(game.kill_reason)
            self.assertEqual(sup.state, "running")

            # A later brief 3.0s drop starts a fresh 5.0s timer rather than accumulating with the earlier 3.0s drop
            clock.advance(1.0)
            write_connector(self.drm_dir, "card0-HDMI-A-1", "disconnected")
            sup.watchdog_tick(clock.now)
            clock.advance(3.0)
            sup.watchdog_tick(clock.now)
            self.assertEqual(sup.state, "running")

            kinds = [e["kind"] for e in self.read_events(sup)]
            self.assertNotIn("display_loss_pause", kinds)

    def test_launching_display_loss_holds_off_launch_timeout_and_grants_reconnect_grace(self):
        clock = FakeClock(700.0)
        with mock.patch.object(sup_mod.time, "monotonic", clock):
            write_connector(self.drm_dir, "card0-HDMI-A-1", "disconnected")
            sup = self.make_supervisor()
            game = self.attach_game(sup, clock, state="launching", warmup_done=False)
            sup.watchdog_tick(clock.now)  # t = 700.0

            # 20s with TV off (> 15s launch_deadline, > 5s display_loss_pause): launching neither times out nor pauses
            clock.advance(20.0)
            sup.watchdog_tick(clock.now)
            self.assertIsNone(game.kill_reason)
            self.assertEqual(sup.state, "launching")

            # TV wakes at t = 720.0 -> game gets full 15s launch_deadline from reconnect
            write_connector(self.drm_dir, "card0-HDMI-A-1", "connected")
            sup.watchdog_tick(clock.now)
            clock.advance(14.5)  # t = 734.5 (34.5s since proc start, 14.5s since TV wake)
            sup.watchdog_tick(clock.now)
            self.assertIsNone(game.kill_reason)

            # Exceeding 15s after TV wake without a frame -> launch_timeout
            clock.advance(0.6)  # t = 735.1 (15.1s since TV wake)
            sup.watchdog_tick(clock.now)
            self.assertEqual(game.kill_reason, "launch_timeout")

    def test_sustained_hdmi_loss_autopauses_wayland_blocked_game_and_escalates_sigstop_fallback(self):
        """Simulates Defold on Wayland: blocked inside wl_surface.frame when HDMI is off, so it
        cannot emit S cooperatively; auto-pauses at 5.0s and escalates to SIGSTOP via coop_pause_fallback."""
        clock = FakeClock(1000.0)
        with mock.patch.object(sup_mod.time, "monotonic", clock):
            write_connector(self.drm_dir, "card0-HDMI-A-1", "disconnected")
            sup = self.make_supervisor()
            game = self.attach_game(sup, clock, state="running", cart="sbc-defold-vk.cmx", game_id="defold-vk")
            sup.watchdog_tick(clock.now)  # t = 1000.0: display_lost_since = 1000.0

            # At 4.9s: still running
            clock.advance(4.9)
            sup.watchdog_tick(clock.now)
            self.assertEqual(sup.state, "running")
            self.assertIsNone(game.kill_reason)

            # At 5.0s: auto-pause fires via normal home() path
            clock.advance(0.1)  # t = 1005.0
            sup.watchdog_tick(clock.now)
            self.assertEqual(sup.state, "paused")
            self.assertTrue(game.paused)
            self.assertFalse(game.suspended)  # blocked in Wayland poll: hasn't sent 'S' yet!
            self.assertFalse(game.sigstop_fallback)
            self.assertIsNone(game.kill_reason)
            self.assertEqual(self.read_ctl(game), b"S")

            # 0.35s later (>= 0.3s coop_pause_fallback): SIGSTOP fallback freezes the blocked game cleanly
            clock.advance(0.35)
            sup.watchdog_tick(clock.now)
            self.assertTrue(game.sigstop_fallback)
            self.assertIn(signal.SIGSTOP, sup.sent_signals)

            events = self.read_events(sup)
            pause_ev = [e for e in events if e["kind"] == "display_loss_pause"]
            self.assertEqual(len(pause_ev), 1)
            self.assertEqual(pause_ev[0]["cart"], "sbc-defold-vk.cmx")
            self.assertEqual(pause_ev[0]["game"], "defold-vk")
            self.assertEqual(pause_ev[0]["disconnected_s"], 5.0)
            self.assertIn("pause", [e["kind"] for e in events])
            self.assertIn("home_done", [e["kind"] for e in events])
            self.assertIn("pause_fallback", [e["kind"] for e in events])
            bcast = [m for m in sup.test_client.messages if m.get("event") == "display_loss_pause"]
            self.assertEqual(len(bcast), 1)
            self.assertEqual(bcast[0]["disconnected_s"], 5.0)

            # TV stays off for 120 seconds while game is paused -> remains cleanly paused without kill
            for _ in range(24):
                clock.advance(5.0)
                sup.watchdog_tick(clock.now)
                self.assertEqual(sup.state, "paused")
                self.assertIsNone(game.kill_reason)

            # TV turns back on and player resumes -> sends SIGUSR2 + SIGCONT cleanly
            write_connector(self.drm_dir, "card0-HDMI-A-1", "connected")
            clock.advance(0.1)
            sup.watchdog_tick(clock.now)
            self.assertTrue(sup.resume().get("ok"))
            self.assertEqual(sup.state, "running")
            self.assertIn(signal.SIGCONT, sup.sent_signals)

    def test_sustained_hdmi_loss_autopauses_uncapped_presenting_game(self):
        """Simulates Godot uncapped: keeps presenting at 145 FPS while TV is off, auto-pauses at
        5.0s so gameplay does not run blind, and stays cooperatively paused when S arrives promptly."""
        clock = FakeClock(1200.0)
        with mock.patch.object(sup_mod.time, "monotonic", clock):
            write_connector(self.drm_dir, "card0-HDMI-A-1", "disconnected")
            sup = self.make_supervisor()
            game = self.attach_game(sup, clock, state="running", cart="sbc-godot-mobile.cmx", game_id="godot-mobile")
            sup.watchdog_tick(clock.now)

            for _ in range(49):
                clock.advance(0.1)
                game.last_beat = game.frame_beat = clock.now  # keeps presenting blind
                sup.watchdog_tick(clock.now)
                self.assertEqual(sup.state, "running")

            clock.advance(0.15)  # 5.05s disconnected
            game.last_beat = game.frame_beat = clock.now
            sup.watchdog_tick(clock.now)
            self.assertEqual(sup.state, "paused")
            self.assertIsNone(game.kill_reason)
            self.assertEqual(self.read_ctl(game), b"S")

            # Game acknowledges cooperative pause immediately -> no SIGSTOP fallback
            game.suspended = True
            clock.advance(1.0)
            sup.watchdog_tick(clock.now)
            self.assertFalse(game.sigstop_fallback)

    def test_zero_display_loss_pause_disables_autopause_but_keeps_launch_holdoff(self):
        clock = FakeClock(1400.0)
        with mock.patch.object(sup_mod.time, "monotonic", clock):
            write_connector(self.drm_dir, "card0-HDMI-A-1", "disconnected")
            sup = self.make_supervisor(["--display-loss-pause", "0"])
            game = self.attach_game(sup, clock, state="running")
            sup.watchdog_tick(clock.now)

            clock.advance(30.0)
            sup.watchdog_tick(clock.now)
            self.assertEqual(sup.state, "running")
            self.assertIsNone(game.kill_reason)

            sup_launch = self.make_supervisor(["--display-loss-pause", "0"])
            game_launch = self.attach_game(sup_launch, clock, state="launching", warmup_done=False)
            sup_launch.watchdog_tick(clock.now)
            clock.advance(25.0)
            sup_launch.watchdog_tick(clock.now)
            self.assertEqual(sup_launch.state, "launching")
            self.assertIsNone(game_launch.kill_reason)

    def test_explicit_resume_while_disconnected_gets_fresh_autopause_window(self):
        clock = FakeClock(1500.0)
        with mock.patch.object(sup_mod.time, "monotonic", clock):
            write_connector(self.drm_dir, "card0-HDMI-A-1", "disconnected")
            sup = self.make_supervisor()
            game = self.attach_game(sup, clock, state="running")
            sup.watchdog_tick(clock.now)
            clock.advance(5.0)
            sup.watchdog_tick(clock.now)
            self.assertEqual(sup.state, "paused")
            self.assertEqual(self.read_ctl(game), b"S")

            # Player/tool explicitly resumes while HDMI is still disconnected
            clock.advance(1.0)
            self.assertTrue(sup.resume().get("ok"))
            self.assertEqual(sup.state, "running")
            self.assertEqual(self.read_ctl(game), b"R")

            # Should NOT immediately re-pause 0.1s later; gets a fresh 5.0s window
            clock.advance(0.1)
            sup.watchdog_tick(clock.now)
            self.assertEqual(sup.state, "running")
            clock.advance(4.8)
            sup.watchdog_tick(clock.now)
            self.assertEqual(sup.state, "running")
            clock.advance(0.2)
            sup.watchdog_tick(clock.now)
            self.assertEqual(sup.state, "paused")

    def test_launching_load_deadline_and_tasks_max_still_enforced_during_display_loss(self):
        clock = FakeClock(1600.0)
        with mock.patch.object(sup_mod.time, "monotonic", clock):
            write_connector(self.drm_dir, "card0-HDMI-A-1", "disconnected")
            sup = self.make_supervisor(["--display-loss-pause", "0"])
            game = self.attach_game(sup, clock, state="launching", warmup_done=False)
            game.in_load = True
            game.load = (1, 10 << 20, 100 << 20)
            sup.watchdog_tick(clock.now)

            # Moving load during launch past --load-deadline (30s) still kills as launch_timeout even with HDMI disconnected
            clock.advance(30.5)
            game.last_beat = game.load_at = clock.now
            sup.watchdog_tick(clock.now)
            self.assertEqual(game.kill_reason, "launch_timeout")
            self.assertIn("still loading (--load-deadline 30.0s)", game.kill_detail)

            # tasks_max refusal still triggers SIGTERM kill even with HDMI disconnected
            sup2 = self.make_supervisor(["--display-loss-pause", "0"])
            game2 = self.attach_game(sup2, clock, state="running")
            game2.tasks_refused = 1
            sup2.watchdog_tick(clock.now)
            self.assertEqual(game2.kill_reason, "tasks_max")

    def test_live_watchdog_thread_flicker_and_autopause_end_to_end(self):
        """End-to-end check with a real child process, real heartbeat pipe, and real watchdog thread."""
        write_connector(self.drm_dir, "card0-Writeback-1", "unknown")
        write_connector(self.drm_dir, "card0-HDMI-A-1", "disconnected")
        sup = self.make_supervisor([
            "--heartbeat-deadline", "0.5",
            "--warmup", "0.0",
            "--display-loss-pause", "0.35",
        ])
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            start_new_session=True,
        )
        self.procs.append(proc)
        hb_r, hb_w = os.pipe()
        ctl_r, ctl_w = os.pipe()
        os.set_blocking(ctl_r, False)
        self.pipes.extend([hb_r, hb_w, ctl_r, ctl_w])

        game = sup.new_game(
            key="live-cart.cmx",
            gid="live-cart",
            profile="default",
            label="livecart",
            save_dir=os.path.join(self.root, "saves", "default", "livecart"),
            cache_dir=os.path.join(self.root, "saves", "cache"),
            spec={"cart": "live-cart.cmx"},
        )
        # game.start takes ownership of hb_r via os.fdopen
        self.pipes.remove(hb_r)
        game.start(proc, hb_r, unit=None)
        game.ctl_w = ctl_w
        game.ctl_r = ctl_r
        game.jail = types.SimpleNamespace(child_pid=proc.pid)
        game.first_frame = time.monotonic() - 1.0
        game.last_beat = game.frame_beat = time.monotonic()
        sup.game = game
        sup.state = "running"

        wd = threading.Thread(target=sup.watchdog, daemon=True)
        wd.start()

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and sup.state != "paused":
            time.sleep(0.03)
        self.assertEqual(sup.state, "paused")
        self.assertIsNone(game.kill_reason)
        self.assertEqual(self.read_ctl(game), b"S")

        # Stay disconnected past 0.5s heartbeat_deadline while paused -> still not killed!
        time.sleep(0.65)
        self.assertEqual(sup.state, "paused")
        self.assertIsNone(game.kill_reason)

        # Mark game exited so daemon watchdog goes idle cleanly before teardown
        with sup.lock:
            game.exited.set()
        game.hb.close()


if __name__ == "__main__":
    unittest.main()
