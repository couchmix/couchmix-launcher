"""The performance HUD has its own surface and bounded polling during gameplay."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from driver import qt

if qt:
    from couchmix_launcher import hud


@unittest.skipUnless(qt, "needs PySide6")
class PerformanceHud(unittest.TestCase):
    def test_format_only_available_metrics(self):
        self.assertEqual(hud.hud_text("detailed", {}, {}), "— FPS")
        stats = {"fps": 40.2, "frametime_ms": 24.9, "cpu_percent": 0, "memory_bytes": 2 << 30}
        sensors = {"gpu_busy_percent": 0, "temperature_c": 50.1, "power_w": None}
        self.assertEqual(hud.hud_text("fps", stats, sensors), "40 FPS")
        self.assertEqual(hud.hud_text("detailed", stats, sensors),
                         "40 FPS   24.9 ms\nCPU  0%   RAM  2.00 GiB\nGPU  0%   50 °C")
        self.assertEqual(hud.hud_text("fps", {"fps": float("nan")}, {}), "— FPS")

    def test_queries_wait_for_a_reply_and_fps_only_skips_sensors(self):
        with patch.object(hud, "LineSocket") as connect:
            readings = hud.Readings("fps", "supervisor", "system")
            readings.timer.stop()
            connect.assert_called_once()
            for _ in range(3):
                readings.sample()
            sock = connect.return_value
            sock.send.assert_called_once_with(cmd="stats")
            readings.receive("stats", {"event": "state"})
            self.assertIn("stats", readings.pending)
            readings.receive("stats", {"reply_to": "stats", "ok": True, "fps": 30})
            self.assertEqual(readings.text, "30 FPS")
            readings.sample()
            self.assertEqual(sock.send.call_count, 2)
            connect.call_args.kwargs["on_down"]()
            self.assertEqual(readings.text, "— FPS")

    def test_only_running_sessions_have_a_process_and_rapid_resume_restarts_it(self):
        c = SimpleNamespace(quick_menu=False, hud_mode="off", hud_available=True,
                            state="running", game="builtin:star-haul", steam_handoff=None)
        backend = Mock(console=c)
        manager = hud.HudProcess(backend, SimpleNamespace(socket="sup", system_socket="sys"))
        with patch.object(hud, "QProcess", side_effect=lambda *_: Mock()) as spawn:
            manager.sync()
            spawn.assert_not_called()
            c.hud_mode = "detailed"
            manager.sync()
            child = manager.child
            self.assertIsNotNone(child)
            manager.sync()
            self.assertEqual(spawn.call_count, 1)
            c.state, c.quick_menu = "paused", True
            manager.sync()
            child.kill.assert_called_once()
            c.state, c.quick_menu = "running", False
            manager.sync()
            child.finished.connect.call_args.args[0]()
            second = manager.child
            self.assertIsNot(child, second)
            self.assertTrue(c.hud_available)
            c.steam_handoff = "launch_prompt"
            manager.sync()
            second.kill.assert_called_once()
            second.finished.connect.call_args.args[0]()
            self.assertIsNone(manager.child)
            c.steam_handoff = None
            manager.sync()
            last = manager.child
            manager.close()
            last.kill.assert_called_once()
            self.assertIsNone(manager.child)

    def test_layer_shell_unavailable_offscreen(self):
        c = SimpleNamespace(quick_menu=True, hud_mode="fps", hud_available=False,
                            state="paused", game="steam:123", steam_handoff=None)
        manager = hud.HudProcess(Mock(console=c), SimpleNamespace(socket="sup", system_socket="sys"))
        with patch.object(hud, "QProcess") as spawn:
            manager.sync()
            spawn.assert_not_called()

    def test_wayland_probe_recognizes_the_global_and_handles_start_failure(self):
        for probe_output, failed, available in (
                (b"interface: 'zwlr_layer_shell_v1', version: 4", False, True),
                (b"interface: 'wl_compositor'", False, False),
                (b"", True, False)):
            with self.subTest(output=probe_output, failed=failed), patch.object(hud, "QProcess") as spawn:
                backend = Mock(console=SimpleNamespace(hud_available=False))
                manager = hud.HudProcess(backend, SimpleNamespace(socket="sup", system_socket="sys"))
                manager.check()
                probe = spawn.return_value
                probe.start.assert_called_once_with("wayland-info", ["-i", "zwlr_layer_shell_v1"])
                probe.readAllStandardOutput.return_value = probe_output
                if failed:
                    probe.errorOccurred.connect.call_args.args[0](spawn.FailedToStart)
                else:
                    probe.finished.connect.call_args.args[0](0)
                self.assertEqual(backend.console.hud_available, available)
                self.assertIsNone(manager.probe)
                backend.refresh.assert_called_once()

    def test_failed_hud_disables_the_control_for_the_session(self):
        c = SimpleNamespace(quick_menu=False, hud_mode="fps", hud_available=True,
                            state="running", game="steam:123", steam_handoff=None)
        backend = Mock(console=c)
        manager = hud.HudProcess(backend, SimpleNamespace(socket="sup", system_socket="sys"))
        with patch.object(hud, "QProcess") as spawn:
            manager.sync()
            child = manager.child
            child.finished.connect.call_args.args[0](1)
            self.assertFalse(c.hud_available)
            self.assertIsNone(manager.child)
            manager.sync()
            spawn.assert_called_once()
            backend.refresh.assert_called_once()
