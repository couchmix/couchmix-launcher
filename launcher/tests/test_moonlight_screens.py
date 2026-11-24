"""Headless QML screen tests for Milestone 023 Moonlight PC streaming views.

Gracefully skipped when PySide6 is not installed. Set COUCHMIX_SCREENS=<dir>
to capture light & dark screenshots of MoonlightPair, MoonlightBrowse,
Settings > PC Streaming, streamed GamePage, and Wake-on-LAN Launching.
"""

import unittest
from unittest.mock import patch

try:
    from .test_library_screens import Base, qt
except ImportError:
    from test_library_screens import Base, qt


HOST_1 = {
    "uuid": "a1b2c3d4-e5f6-4789-abcd-0123456789ab",
    "name": "Living Room PC",
    "address": "192.168.1.50",
    "port": 47984,
    "http_port": 47989,
    "mac": "AA:BB:CC:DD:EE:FF",
    "online": True,
    "status": "online",
    "current_game": 202,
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

ML_GAME = {
    "id": "ml_steam_1",
    "name": "Steam Big Picture",
    "state": "installed",
    "runtime": "couchmix-moonlight",
    "adapter": "moonlight",
    "runtime_label": "Stream",
    "online_only": True,
    "no_local_saves": True,
    "source": {
        "kind": "moonlight",
        "host_uuid": HOST_1["uuid"],
        "host_name": HOST_1["name"],
        "app_id": 881448767,
        "app_name": "Steam Big Picture",
        "mac": HOST_1["mac"],
    },
}


@unittest.skipIf(qt is None, "requires PySide6")
class MoonlightScreens(Base, unittest.TestCase):
    def test_moonlight_pair_browse_settings_game_and_wol_render_cleanly(self):
        from fake_library_supervisor import Fake

        original = Fake.handle

        def handle(server, msg):
            cmd = msg.get("cmd")
            if cmd == "moonlight_hosts":
                return {"ok": True, "hosts": [HOST_1, HOST_2]}
            if cmd == "moonlight_discover":
                return {"ok": True, "hosts": [
                    {"uuid": "c3d4e5f6-0000-4000-8000-000000000003", "name": "Gaming Desktop",
                     "address": "192.168.1.99", "port": 47984, "http_port": 47989,
                     "mac": "22:33:44:55:66:77", "paired": False, "online": True},
                ]}
            if cmd == "moonlight_pair_start":
                return {"ok": True, "pin": "4829", "address": msg.get("address", "192.168.1.50"),
                        "setup_url": "https://docs.lizardbyte.dev/projects/sunshine/latest/"}
            if cmd == "moonlight_pair_cancel":
                return {"ok": True}
            if cmd == "moonlight_apps":
                return {
                    "ok": True, "host": HOST_1, "current_game": 202,
                    "apps": [
                        {"app_id": 881448767, "name": "Steam Big Picture", "is_hdr_supported": True,
                         "pinned": True, "game_id": "ml_steam_1", "cover": "", "running": False},
                        {"app_id": 202, "name": "Hades", "is_hdr_supported": False,
                         "pinned": False, "game_id": None, "cover": "", "running": True},
                    ],
                }
            if cmd == "moonlight_settings_get":
                return {
                    "ok": True,
                    "settings": {"preset": "auto", "resolution": "1920x1080", "fps": 60,
                                 "bitrate_kbps": 20000, "codec": "auto", "audio_config": "stereo",
                                 "wol_enabled": True, "stats_overlay": False},
                    "effective": {"resolution": "3840x2160", "fps": 60, "codec": "hevc", "bitrate_kbps": 45000},
                    "game_override": None,
                }
            if cmd == "game" and msg.get("id") == "ml_steam_1":
                return {"ok": True, "game": ML_GAME}
            return original(server, msg)

        with patch.object(Fake, "handle", handle):
            la = self.start()

            # 1. MoonlightPair discovery & 4-digit PIN + QR code
            la.open_moonlight_pair(back_to="home")
            self.assertTrue(self.pump(lambda: not la.ml_discovering))
            self.both("moonlight-pair-discover")
            self.tap("a")
            self.assertTrue(self.pump(lambda: la.moonlight_pair_view().get("pin") == "4829"
                                      and self.item("moonlightPin").property("text") == "4 8 2 9"))
            self.assertEqual(self.item("moonlightPin").property("text"), "4 8 2 9")
            self.both("moonlight-pair-pin")

            # 2. MoonlightBrowse with multi-PC switcher & active session banner
            la.open_moonlight_browse(host_uuid=HOST_1["uuid"], back_to="home")
            self.assertTrue(self.pump(lambda: len(la.moonlight_browse_view().get("apps", [])) == 2
                                      and self.item("moonlightActiveSession").isVisible()))
            self.assertTrue(self.item("moonlightActiveSession").isVisible())
            self.both("moonlight-browse")

            # 3. Settings > PC Streaming
            la.open_settings("moonlight")
            self.pump(timeout=0.2)
            self.clear_of_hints("setPane")
            self.both("settings-pc-streaming")

            # 4. Streamed GamePage
            la.games.insert(0, dict(ML_GAME))
            la.open_game("ml_steam_1")
            self.assertTrue(self.pump(lambda: self.item("streamBadge").isVisible()))
            self.both("game-page-moonlight")

            # 5. Wake-on-LAN Launching progress
            self.backend.wrap(la.on_sup)({"event": "state", "state": "launching", "game": "ml_steam_1"})
            self.backend.wrap(la.on_sup)({
                "event": "moonlight_waking", "game_id": "ml_steam_1",
                "host_uuid": HOST_1["uuid"], "host_name": "Living Room PC",
                "state": "waking", "elapsed_s": 15, "timeout_s": 45,
            })
            self.assertTrue(self.pump(lambda: self.item("launchTitle").property("text") == "Waking Living Room PC..."
                                      and self.item("launchProgressFill").isVisible()))
            self.both("launching-wol")


if __name__ == "__main__":
    unittest.main()
