"""Public launcher actions for account linking, discovery, installs and launch prompts."""

import hashlib
import unittest

from couchmix_launcher.steam_ui import STEAM_NOTICE, store_qr
from test_console import NOW, game
from test_console_network import NetBase, network
from test_library_screens import Base as QtBase, qt


PERSONA = {"signed_in": True, "steamid64": "76561197960265770", "persona_name": "Test Player", "account_name": "example"}
PAD = game("steam:101", "Rocket Room", controller_support="full", players=2, playtime_s=600, last_played=NOW)
MOUSE = game("steam:102", "Point Away", "not_installed", controller_support="none", deck_rating="unsupported",
             playtime_s=1200, last_played=NOW - 1)
OTHER = game("steam:103", "Planet Race", "not_installed", deck_rating="verified")
STORE = game("steam:104", "Test Rally", "store", description="Race together on the couch.")


class Steam(NetBase):
    def library(self, *games, free=(STORE,)):
        self.c.on_sup({"reply_to": "library", "ok": True, "games": list(games),
                       "steam_free": list(free), "steam_account": PERSONA})

    def setUp(self):
        super().setUp()
        self.connect(games=[])
        self.sys()
        self.c.on_sup({"event": "steam_status", "steam_consent": True, "steam_bootstrap": "ready"})
        self.library(PAD, MOUSE, OTHER)

    def test_shelves_use_owned_history_and_deduplicate_discovery(self):
        c = self.c
        self.library(PAD, MOUSE, OTHER, free=(dict(PAD, state="store"), STORE))
        rows = {r["title"]: [t["name"] for t in r["cards"]] for r in c.home_view()["browse"]["rows"]}
        self.assertEqual(rows["Continue Playing"], ["Rocket Room", "All games"])
        self.assertEqual(rows["Most Played"], ["Point Away", "Rocket Room"])
        self.assertEqual(rows["Couch Co-op"], ["Rocket Room"])
        self.assertCountEqual(rows["Great with a Controller"], ["Rocket Room", "Planet Race"])
        self.assertEqual(rows["Free on Steam"], ["Rocket Room", "Test Rally"])
        self.assertEqual(len(c.all_items()), 3)
        c.open_all()
        self.press("x")
        self.assertEqual([g["id"] for _, g in c.all_items()], [PAD["id"]])
        self.press("x")
        self.assertCountEqual([g["id"] for _, g in c.all_items()], [PAD["id"], OTHER["id"]])
        c.start_search()
        self.assertEqual(c.home_view()["browse"]["count"], 4)
        c.type_text("rally")
        self.press("down", "confirm")
        self.assertEqual(c.page_view()["name"], "Test Rally")
        self.assertFalse(c.page_actions())
        self.assertIsNone(self.sup.last("game"))
        self.library(PAD, MOUSE, OTHER, dict(STORE, state="not_installed"))
        self.assertEqual(c.page_actions()[0], ("Install now", "steam_install"))

    def test_batch_warns_before_install_and_updates_queue_on_confirmation(self):
        c = self.c
        c.open_game(MOUSE["id"])
        self.press("down", "confirm", "back")
        c.open_game(OTHER["id"])
        self.press("down", "confirm", "back")
        c.open_all()
        self.assertIn("Install 2 queued games", c.all_view()["queue"])
        self.press("rb")
        self.assertIn("mouse and keyboard", c.dialog_view()["title"])
        self.press("back")
        self.assertIsNone(self.sup.last("install"))
        self.press("rb", "left", "confirm")
        self.assertEqual(self.sup.last("install"), {"cmd": "install", "ids": [MOUSE["id"], OTHER["id"]]})
        download = dict(MOUSE, state="downloading", progress=0.4, download_bytes=40, download_total=100)
        self.library(PAD, download, OTHER)
        self.assertEqual(c.install_queue, [OTHER["id"]])
        c.open_game(MOUSE["id"])
        self.assertEqual(c.page_status_view()["progress"], 0.4)
        self.assertEqual(c.page_status_view()["detail"], "40 bytes of 100 bytes")
        self.assertEqual(c.tile(("game", MOUSE["id"]), download)["progress"], 0.4)
        self.library(PAD, dict(MOUSE, state="installed", update_needed=True), OTHER)
        self.assertEqual(c.page_actions()[0][0], "Update & Play")
        self.assertEqual(c.tile(("game", MOUSE["id"]), c.page_rec)["brief"], "Update")
        self.press("down", "confirm", "left", "confirm")
        self.assertEqual(self.sup.last("remove"), {"cmd": "remove", "id": MOUSE["id"]})
        c.on_sup({"reply_to": "remove", "ok": True})
        self.assertEqual(c.screen, "game")
        self.library(PAD, MOUSE, OTHER)
        self.assertEqual(c.page_status_view()["status"], "Not installed")

    def test_single_install_shows_warning_and_offers_to_link_when_auth_expires(self):
        c = self.c
        c.choose(("game", MOUSE["id"]))
        self.press("confirm")
        self.assertIn("Install anyway?", c.dialog_view()["title"])
        self.press("left", "confirm")
        self.assertEqual(self.sup.last("install"), {"cmd": "install", "id": MOUSE["id"]})
        c.on_sup({"reply_to": "install", "ok": False, "reason": "steam_auth_required"})
        self.press("confirm")
        self.assertEqual((c.screen, c.section()), ("settings", "steam"))

    def test_settings_consent_link_refresh_and_valve_signout(self):
        c = self.c
        c.on_sup({"event": "steam_status", "steam_consent": False, "steam_account": None})
        c.open_settings("steam")
        self.assertEqual(c.settings_view()["groups"][0]["note"], STEAM_NOTICE)
        self.press("right", "confirm")
        self.assertEqual(self.sup.last("steam_bootstrap"), {"cmd": "steam_bootstrap", "consent": True})
        c.on_sup({"event": "steam_status", "steam_consent": True, "steam_bootstrap": "starting"})
        self.assertIn("Starting Steam", c.settings_view()["groups"][0]["note"])
        c.on_sup({"event": "steam_status", "steam_bootstrap": "ready"})
        self.press("confirm")
        self.assertEqual(self.sup.last("steam_link"), {"cmd": "steam_link"})
        c.on_sup({"event": "steam_linked", "steam_account": PERSONA})
        self.press("confirm", "down", "confirm")
        self.assertIsNotNone(self.sup.last("steam_refresh"))
        self.assertIn("Choose Sign out in Steam", c.dialog_view()["body"])
        self.press("left", "confirm")
        self.assertEqual(self.sup.last("steam_sign_out"), {"cmd": "steam_sign_out"})

    def test_partial_library_and_bootstrap_byte_progress_are_visible(self):
        c = self.c
        c.open_settings("steam")
        c.on_sup({"event": "steam_status", "steam_library_scope": "installed_only"})
        self.assertIn("only installed games", c.settings_view()["groups"][0]["note"])
        c.on_sup({"event": "steam_status", "steam_account": None, "steam_bootstrap": "downloading",
                  "steam_download_progress": 0.25})
        self.assertIn("25%", c.settings_view()["groups"][0]["note"])

    def test_home_cancels_a_link_waiting_for_the_client(self):
        c = self.c
        c.on_sup({"event": "steam_status", "steam_pending": "link", "steam_handoff": None})
        self.press("home")
        self.assertEqual(self.sup.last("steam_link_cancel"), {"cmd": "steam_link_cancel"})

    def test_offline_setup_skip_never_requests_a_download(self):
        c = self.c
        self.sys(net=network(in_use=None))
        c.on_sup({"event": "steam_status", "steam_consent": False, "steam_account": None})
        c.start_setup()
        c.setup_go("steam")
        self.assertEqual(c.setupsteam_view()["buttons"], ["Set up Wi-Fi", "Skip"])
        self.press("right", "confirm")
        self.assertEqual(c.screen, "profile")
        self.assertNotIn("steam_bootstrap", self.sup.cmds())

    def test_launch_progress_and_valve_prompt_clear_on_game_frame(self):
        c = self.c
        c.on_sup({"event": "state", "state": "launching", "game": PAD["id"]})
        self.assertEqual(c.look(), "launching")
        c.on_sup({"event": "loaded", "game": PAD["id"]})
        self.assertEqual(c.look(), "launching")
        self.advance(11)
        c.on_sup({"event": "steam_status", "steam_progress": 0.5})
        self.assertEqual(c.launch_view()["note"], "Updating · 50%")
        c.on_sup({"event": "steam_status", "steam_prompt": True, "steam_handoff": "launch_prompt"})
        self.assertEqual(c.launch_view()["note"], "Steam is asking something…")
        c.on_sup({"event": "state", "state": "running", "game": PAD["id"], "steam_prompt": False, "steam_handoff": None})
        self.assertEqual(c.launch_view(), {})


@unittest.skipIf(qt is None, "requires PySide6")
class SteamStoreScreen(QtBase, unittest.TestCase):
    def test_client_cannot_show_through_opaque_first_and_last_launcher_frames(self):
        c = self.start()
        with self.fake.lock:
            self.fake.games[PAD["id"]] = PAD.copy()
            self.fake.args.launch_seconds = 1.2
        self.fake.changed()
        self.assertTrue(self.pump(lambda: c.known(PAD["id"])))
        self.backend.wrap(c.choose)(("game", PAD["id"]))
        self.assertEqual(c.look(), "launching")
        self.assertTrue(self.pump(lambda: c.state == "running" and self.backend.frozen_))
        self.assertTrue(self.item("steamBackdrop").isVisible())
        self.assertEqual(self.draw().pixelColor(0, 0).alpha(), 255)
        self.fake_call({"cmd": "quit"})
        self.assertTrue(self.pump(lambda: c.state == "idle" and c.look() == "content"))

    def test_large_library_grid_bounds_delegates_and_keeps_last_tile_reachable(self):
        c = self.start()
        games = [game(f"steam:{20000 + n}", f"Ready {n:04d}", "not_installed") for n in range(1500)]
        self.backend.wrap(c.on_sup)({"reply_to": "library", "ok": True, "games": games})
        self.tap("a")  # Continue Playing contains the All games shortcut.
        self.assertEqual(c.screen, "all")
        c.all_key = ("game", games[-1]["id"])
        self.backend.refresh()
        self.assertTrue(self.pump(lambda: c.all_index() == len(games) - 1))
        self.assertLessEqual(len(self.under("allView", "allTile")), 30)
        self.assertEqual(c.all_view()["count"], len(games))
        selected = self.backend.all_.rows[c.all_index() - c.all_view()["firstItem"]]
        self.assertEqual(selected["name"], games[-1]["name"])

    def test_discovery_store_qr_renders_at_scannable_size(self):
        c = self.start()
        self.backend.wrap(c.on_sup)({"reply_to": "library", "ok": True, "games": [], "steam_free": [STORE]})
        self.tap("down")
        self.tap("a")
        self.assertEqual(c.screen, "game")
        self.assertTrue(self.pump(lambda: self.item("steamStoreQr").isVisible()))
        self.assertEqual(c.page_view()["storeQr"], store_qr(STORE["id"]))
        box = self.box(self.item("steamStoreQr"))
        self.assertGreaterEqual(box[2] - box[0], 200)
        self.assertEqual(self.item("pageState").property("text"), "Free on Steam")
        # This independently decoded matrix resolves to https://store.steampowered.com/app/104/.
        digest = hashlib.sha256(bytes(c.page_view()["storeQr"]["modules"])).hexdigest()
        self.assertEqual(digest, "de87987a4a398fe5e6b23b2e8a5110f0579cda66fafac0d1588c2b3c855b9a60")
