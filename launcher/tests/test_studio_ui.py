"""Headless Qt Quick UI tests for controller-native AI Create/Mix-It-Up wizard, Popular shelf, Publish, and AI Accounts."""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from test_library_screens import Base, qt  # noqa: E402


@unittest.skipIf(qt is None, "requires PySide6")
class StudioLauncherUITests(Base, unittest.TestCase):
    def test_controller_create_wizard_mix_it_up_catalog_and_ai_accounts(self):
        la = self.start(seed="demo")
        # Push a mock Popular catalog game into fake supervisor and refresh.
        self.fake.handle({
            "cmd": "fake", "op": "catalog_games",
            "games": [{
                "id": "pop-1", "title": "Lava Sumo 3D", "creator_name": "Alex",
                "description": "4-player volcano arena.", "players": 4,
                "size_bytes": 420_000, "play_count": 18, "remix_count": 4,
                "cmx_url": "https://catalog.example/lava-sumo.cmx",
            }],
        })
        la.refresh_catalog()
        self.assertTrue(self.pump(lambda: len(la.catalog_games) == 1))

        # Shelf 3 is "Create & Popular" with "Make a game" first, then "Lava Sumo 3D".
        self.tap("down", 3)
        self.assertEqual(la.screen, "shelves")
        self.assertEqual(la.shelf, 3)
        row = la.home_view()["browse"]["rows"][3]
        self.assertEqual(row["title"], "Create & Popular")
        self.assertEqual([c["name"] for c in row["cards"]], ["Make a game", "Lava Sumo 3D"])

        # ── 1. Controller-native Create Wizard (NO phone QR!) ──
        self.tap("a")
        self.assertEqual(la.screen, "studio")
        self.assertTrue(self.pump(lambda: not la.studio_wizard["loading"] and len(la.studio_wizard["options"]) == 6))
        self.draw()
        self.assertEqual(la.studio_view()["viewKind"], "wizard")
        self.assertTrue(self.item("studioWizard").isVisible())
        self.assertFalse(self.item("studioAuthQrPane").isVisible())

        # Y shuffles to fresh options on Step 1 (Style)
        first_ids = [o["id"] for o in la.studio_wizard["options"]]
        self.tap("y")
        self.assertTrue(self.pump(lambda: not la.studio_wizard["loading"] and [o["id"] for o in la.studio_wizard["options"]] != first_ids))
        self.draw()

        # Pick Style -> advances to Step 2 (Look & World)
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.studio_wizard["step"] == "look" and not la.studio_wizard["loading"]))
        self.assertEqual(len(la.studio_wizard["options"]), 6)
        self.draw()

        # Navigate right & pick Look -> advances to Step 3 (Twists, multi-select)
        self.tap("right")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.studio_wizard["step"] == "mechanics" and not la.studio_wizard["loading"]))
        self.assertTrue(la.studio_wizard["allow_multi"])
        self.tap("a")  # pick twist 1
        self.tap("right")
        self.tap("a")  # pick twist 2
        self.assertEqual(len(la.studio_wizard["selected_ids"]), 2)
        self.draw()

        # Focus CTA button via Down, Down -> A advances to Step 4 (Pitches)
        self.tap("down", 2)
        self.assertTrue(la.studio_view()["ctaFocused"])
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.studio_wizard["step"] == "pitch" and not la.studio_wizard["loading"]))
        self.assertEqual(len(la.studio_wizard["options"]), 3)

        # Cycle player count with X (2P -> 4P) and hit A to build!
        self.assertEqual(la.studio_wizard["players"], 2)
        self.tap("x")
        self.assertEqual(la.studio_wizard["players"], 4)
        self.draw()

        self.tap("a")  # Start build
        self.assertTrue(self.pump(lambda: la.studio_view().get("viewKind") == "building"
                                  and (la.studio_view().get("job") or {}).get("stage") == "coding"))
        self.draw()
        self.assertTrue(self.item("studioBuilding").isVisible())
        self.assertEqual(len(la.studio_view()["steps"]), 4)
        self.tap("b")
        self.assertEqual(la.screen, "shelves")

        # ── 2. Popular catalog game page -> Download & Play, Mix it up, Report ──
        self.tap("right")
        self.tap("a")
        self.assertEqual(la.screen, "game")
        self.assertEqual([a[0] for a in la.page_actions()], ["Download & Play", "Mix it up", "Report"])
        self.draw()
        self.tap("b")

        # ── 3. Mix It Up controller wizard on an installed game ──
        self.fake.handle({"cmd": "studio_link_key", "provider": "claude", "api_key": "sk-ant-12345678"})
        self.assertTrue(self.pump(lambda: la.studio_state.get("linked") is True))
        installed = next(g for g in la.games if g.get("state") == "installed")
        la.open_game(installed["id"])
        self.assertIn("Mix it up", [a[0] for a in la.page_actions()])
        self.assertIn("Publish", [a[0] for a in la.page_actions()])
        self.draw()

        la.game_action("remix")
        self.assertEqual(la.screen, "studio")
        self.assertTrue(self.pump(lambda: la.studio_wizard["step"] == "areas" and not la.studio_wizard["loading"]))
        self.assertIn(installed["name"], la.studio_view()["heading"])
        self.draw()

        # Pick an area -> loads tailored multi-select mutations -> toggle & Start to build remix
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.studio_wizard["step"] == "changes" and not la.studio_wizard["loading"]))
        self.tap("a")
        self.draw()
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.studio_view().get("viewKind") == "building"))
        self.draw()
        self.tap("b")
        self.assertEqual(la.screen, "game")

        # ── 4. One-tap Publish updates catalog ──
        la.game_action("publish")
        self.assertTrue(self.pump(lambda: any(g["title"] == installed["name"] for g in self.fake.catalog_games)))

        # ── 5. Settings -> AI Accounts one-time QR view still works cleanly ──
        la.open_settings("ai")
        sv = la.settings_view()
        self.assertEqual(sv["sections"][sv["focus"]]["label"], "AI Accounts")
        self.assertIn("Claude", sv["sections"][sv["focus"]]["detail"])
        self.draw()

        la.open_studio(mode="ai_auth", back_to="settings")
        self.assertTrue(self.pump(lambda: la.studio_screen.get("active") is True))
        self.draw()
        self.assertTrue(self.item("studioAuthQrPane").isVisible())
        self.assertTrue(self.item("studioQr").isVisible())


if __name__ == "__main__":
    unittest.main()
