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
HISTORY = game("steam:105", "Coastline", "history_only", playtime_s=5400, last_played=NOW - 2, controller_support="full")
STORE = game("steam:104", "Test Rally", "store", description="Race together on the couch.")


class Steam(NetBase):
    def library(self, *games, free=(STORE,), history=()):
        self.c.on_sup({"reply_to": "library", "ok": True, "games": list(games), "steam_history": list(history),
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
        self.assertEqual(rows["Most Played"], ["Rocket Room"])
        self.assertEqual(rows["Couch Co-op"], ["Rocket Room"])
        self.assertCountEqual(rows["Great with a Controller"], ["Rocket Room", "Planet Race"])
        self.assertEqual(rows["Free on Steam"], ["Rocket Room", "Test Rally"])
        self.assertEqual(len(c.all_items()), 2)
        c.open_all()
        self.press("x")
        self.assertEqual([g["id"] for _, g in c.all_items()], [PAD["id"]])
        self.press("x")
        self.assertCountEqual([g["id"] for _, g in c.all_items()], [PAD["id"], OTHER["id"]])
        c.start_search()
        self.assertEqual(c.home_view()["browse"]["count"], 3)
        c.type_text("rally")
        self.press("down", "confirm")
        self.assertEqual(c.page_view()["name"], "Test Rally")
        self.assertFalse(c.page_actions())
        self.assertIsNone(self.sup.last("game"))
        self.library(PAD, MOUSE, OTHER, dict(STORE, state="not_installed"))
        self.assertEqual(c.page_actions()[0], ("Install now", "steam_install"))

    def test_mouse_and_keyboard_visibility_includes_discovery_and_play_history(self):
        c = self.c
        # The store and history can also mention an owned title, with less complete metadata.
        self.library(PAD, MOUSE,
                     free=(dict(STORE, controller_support="none"), dict(MOUSE, state="store", controller_support=None)),
                     history=(dict(HISTORY, controller_support="none"),
                              dict(MOUSE, state="history_only", controller_support=None)))
        rows = dict(c.collections())
        self.assertNotIn("Free on Steam", rows)
        self.assertEqual([r["id"] for _, r in rows["Most Played"]], [PAD["id"]])
        c.start_search()
        self.assertEqual([r["id"] for _, r in c.entries(0)], [PAD["id"]])
        c.type_text("Point")
        self.assertEqual(c.home_view()["browse"]["count"], 0)

        c.open_settings("steam")
        self.press("right", "down", "down", "confirm")
        c.start_search()
        c.type_text("Point")
        self.assertEqual([r["id"] for _, r in c.entries(0)], [MOUSE["id"]])
        rows = dict(c.collections())
        self.assertCountEqual([r["id"] for _, r in rows["Free on Steam"]], [STORE["id"], MOUSE["id"]])
        self.assertEqual([r["id"] for _, r in rows["Most Played"]], [HISTORY["id"], MOUSE["id"], PAD["id"]])
        c.open_all()
        self.assertCountEqual([r["id"] for _, r in c.all_items()], [PAD["id"], MOUSE["id"]])
        self.press("x", "x")
        self.assertEqual([r["id"] for _, r in c.all_items()], [PAD["id"]])

    def test_installed_keyboard_game_remains_accessible_and_a_suspended_one_can_resume(self):
        c = self.c
        self.library(free=())
        c.open_all()
        self.assertFalse(c.all_view()["keyboardGamesHidden"])

        installed = dict(MOUSE, state="installed", players=2, pinned=True)
        self.library(installed, free=())
        self.assertNotIn(("game", MOUSE["id"]), [key for _, items in c.collections() for key, _ in items])
        c.start_search()
        self.assertEqual(c.home_view()["browse"]["count"], 0)
        c.open_all()
        self.assertFalse(c.all_items())
        self.assertTrue(c.all_view()["keyboardGamesHidden"])
        self.press("x")
        self.assertEqual([r["id"] for _, r in c.all_items()], [MOUSE["id"]])
        self.assertFalse(c.all_view()["keyboardGamesHidden"])
        self.press("confirm")
        c.send_launch()
        self.assertEqual(self.sup.last("launch"), {"cmd": "launch", "game": MOUSE["id"]})
        c.on_sup({"event": "state", "state": "running", "game": MOUSE["id"]})
        c.on_sup({"event": "state", "state": "paused", "game": MOUSE["id"]})
        self.assertEqual(c.row_items()[0][0], ("game", MOUSE["id"]))
        self.press("confirm")
        self.assertIsNotNone(self.sup.last("resume"))

    def test_partial_and_unknown_controller_games_can_be_found_and_installed(self):
        c = self.c
        partial = dict(OTHER, controller_support="partial", deck_rating="unsupported")
        unknown = game("steam:206", "Mystery", "not_installed", deck_rating="unsupported")
        self.library(partial, unknown, free=())
        for game_id, rating in [(partial["id"], "Partial support"), (unknown["id"], "Unknown")]:
            with self.subTest(game_id=game_id):
                c.to_home()
                self.assertIn(game_id, [r["id"] for _, r in dict(c.collections())["Library"]])
                c.start_search()
                self.assertIn(game_id, [r["id"] for _, r in c.entries(0)])
                c.open_all()
                self.assertIn(game_id, [r["id"] for _, r in c.all_items()])
                c.open_game(game_id)
                self.assertIn({"label": "Controller", "value": rating}, c.page_view()["facts"])
                self.press("confirm")
                self.assertIsNone(c.confirm)
                self.assertEqual(self.sup.last("install"), {"cmd": "install", "id": game_id})

    def test_installed_filter_keeps_keyboard_games_during_updates(self):
        c = self.c
        self.library(dict(MOUSE, state="installed"), free=())
        c.open_all()
        self.press("x")
        for update in ({"state": "updating"}, {"state": "paused", "fully_installed": True}):
            with self.subTest(update=update):
                first_download = dict(MOUSE, id="steam:210", state="paused", fully_installed=False)
                self.library(dict(MOUSE, **update), first_download, free=())
                self.assertEqual([r["id"] for _, r in c.all_items()], [MOUSE["id"]])

    def test_back_from_game_info_when_metadata_hides_the_last_game(self):
        c = self.c
        self.library(dict(MOUSE, controller_support=None), free=())
        self.press("down", "confirm")
        self.assertEqual((c.page, c.page_from), (MOUSE["id"], "shelves"))
        self.library(MOUSE, free=())
        self.press("back")
        row = c.home_view()["browse"]["rows"][0]
        self.assertEqual(row["cards"][row["index"]]["name"], "All games")
        self.press("confirm")
        self.assertEqual(c.screen, "all")

    def test_most_played_keeps_history_out_of_owned_games_and_tracks_verified_changes(self):
        c = self.c
        c.show_mouse_keyboard_games = True
        self.library(PAD, MOUSE, history=(HISTORY, dict(PAD, state="history_only")))
        played = dict(c.collections())["Most Played"]
        self.assertEqual([r["id"] for _, r in played], [HISTORY["id"], MOUSE["id"], PAD["id"]])
        self.assertEqual(played[-1][1]["state"], "installed")
        for name, items in c.collections():
            if name != "Most Played":
                self.assertNotIn(("game", HISTORY["id"]), [k for k, _ in items])
        c.open_all()
        for _ in range(3):
            self.assertNotIn(HISTORY["id"], [r["id"] for _, r in c.all_items()])
            self.press("x")
        c.open_game(MOUSE["id"])
        c.steam_game_action("steam_queue")
        self.press("back")
        c.open_game(HISTORY["id"])
        self.assertEqual(c.page_status_view()["status"], "Steam play history")
        self.assertEqual(c.page_view()["storeQr"], store_qr(HISTORY["id"]))
        self.assertIn({"label": "Played", "value": "1 h 30 min"}, c.page_view()["facts"])
        self.assertFalse(c.page_actions())
        c.steam_game_action("steam_queue")
        self.assertEqual(c.install_queue, [MOUSE["id"]])
        # Ownership can change while the player is reading the page.
        self.library(dict(HISTORY, state="not_installed"), history=(HISTORY,))
        self.assertIn(("Install now", "steam_install"), c.page_actions())
        self.library(dict(HISTORY, state="installed"), history=(HISTORY,))
        self.assertEqual(c.page_actions()[0], ("Play", "play"))
        self.library(history=(HISTORY,))
        # An older detail reply cannot turn a historical entry into a playable one.
        c.on_sup({"reply_to": "game", "ok": True, "game": dict(HISTORY, state="installed")})
        self.assertFalse(c.page_actions())
        self.assertFalse(c.all_items())
        self.assertEqual(dict(c.collections())["Most Played"][0][0], ("game", HISTORY["id"]))

    def test_switching_accounts_and_signout_clear_history_immediately(self):
        c = self.c
        self.library(PAD, MOUSE, history=(HISTORY,))
        c.open_game(PAD["id"])
        self.press("back")
        c.open_game(HISTORY["id"])
        c.on_sup({"event": "steam_status", "steam_account": {**PERSONA, "steamid64": "76561197960265771"}})
        self.assertIsNone(c.page)
        self.assertNotIn("Most Played", dict(c.collections()))
        self.assertEqual([r["id"] for _, r in c.all_items()], [PAD["id"]])
        c.open_game(PAD["id"])
        c.on_sup({"reply_to": "game", "ok": True, "game": PAD})  # former account's detail request
        self.assertEqual(c.page_rec["playtime_s"], 0)
        self.press("back")
        self.library(free=(dict(HISTORY, state="store", playtime_s=0),), history=(HISTORY,))
        c.open_game(HISTORY["id"])
        c.on_sup({"event": "steam_status", "steam_account": None})
        self.assertEqual(c.page_rec["state"], "store")
        self.assertFalse(c.steam_history)
        c.on_sup({"reply_to": "library", "ok": True, "games": [], "steam_account": None, "steam_history": [HISTORY]})
        self.assertFalse(c.steam_history)
        self.assertNotIn("Most Played", dict(c.collections()))

    def test_cover_updates_patch_visible_rows_and_open_page_without_requests(self):
        c = self.c
        self.library(dict(PAD), free=(dict(STORE),), history=(dict(HISTORY),))
        c.open_game(PAD["id"])
        before = list(self.sup.cmds())
        covers = {row["id"]: f"/covers/{row['id'][6:]}.jpg" for row in (PAD, STORE, HISTORY, OTHER)}
        c.on_sup({"event": "library_changed", "covers": covers})
        for row in (c.games[0], c.steam_free[STORE["id"]], c.steam_history[HISTORY["id"]], c.page_rec):
            self.assertEqual((row["cover"], row["cover_file"]), (covers[row["id"]],) * 2)
        self.assertIsNone(c.library_record(OTHER["id"]))
        self.assertEqual(self.sup.cmds(), before)

    def test_cover_updates_survive_older_chunks_and_reset_on_disconnect(self):
        c = self.c
        self.library(dict(PAD))
        c.refresh_library()
        c.on_sup({"event": "library_chunk", "index": 0, "section": "games", "rows": [dict(PAD)]})
        c.on_sup({"event": "library_changed", "covers": {PAD["id"]: "/covers/101.jpg"}})
        requests = self.sup.cmds().count("library")
        c.on_sup({"reply_to": "library", "ok": True, "chunk_count": 1, "steam_account": PERSONA})
        self.assertEqual(c.games[0]["cover_file"], "/covers/101.jpg")
        self.assertEqual(self.sup.cmds().count("library"), requests)
        c.refresh_library()
        c.on_sup({"event": "library_changed", "covers": {OTHER["id"]: "/covers/103.jpg"}})
        c.on_sup_down()
        c.on_sup_up()
        self.library(dict(OTHER))
        self.assertIsNone(c.games[0].get("cover_file"))

    def test_chunked_snapshots_publish_atomically_and_retry_after_a_switch(self):
        c = self.c
        c.refresh_library()
        self.assertEqual(self.sup.last("library"), {"cmd": "library", "chunks": True})
        requests = self.sup.cmds().count("library")
        c.on_sup({"event": "library_chunk", "index": 0, "section": "games", "rows": [OTHER]})
        c.on_sup({"event": "library_changed"})
        c.on_sup({"event": "library_chunk", "index": 1, "section": "steam_history", "rows": [HISTORY]})
        self.assertEqual(len(c.games), 3)
        self.assertFalse(c.steam_history)
        self.assertEqual(self.sup.cmds().count("library"), requests)
        c.on_sup({"reply_to": "library", "ok": True, "chunk_count": 2, "steam_account": PERSONA})
        self.assertEqual([g["id"] for g in c.games], [OTHER["id"]])
        self.assertIn(HISTORY["id"], c.steam_history)
        self.assertEqual(self.sup.cmds().count("library"), requests + 1)
        c.on_sup({"event": "library_chunk", "index": 0, "section": "games", "rows": [MOUSE]})
        c.on_sup({"reply_to": "library", "ok": False, "reason": "snapshot_changed"})
        self.assertEqual(self.sup.cmds().count("library"), requests + 2)
        self.assertEqual(c.games[0]["id"], OTHER["id"])
        self.assertIsNone(c.library_parts)

    def test_disconnected_and_malformed_chunks_keep_the_previous_library(self):
        c = self.c
        original = list(c.games)
        c.refresh_library()
        c.on_sup({"event": "library_chunk", "index": 0, "section": "games", "rows": [HISTORY]})
        c.on_sup_down()
        self.assertFalse(c.library_inflight)
        self.assertIsNone(c.library_parts)
        c.on_sup({"event": "library_chunk", "index": 1, "section": "steam_history", "rows": [HISTORY]})
        c.on_sup({"reply_to": "library", "ok": True, "chunk_count": 2})
        self.assertEqual(c.games, original)
        self.assertEqual(c.steam_history, {})
        c.on_sup_up()
        self.library(PAD, history=(HISTORY,))
        self.assertEqual([g["id"] for g in c.games], [PAD["id"]])
        self.assertIn(HISTORY["id"], c.steam_history)

    def test_batch_warns_before_install_and_updates_queue_on_confirmation(self):
        c = self.c
        c.show_mouse_keyboard_games = True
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
        c.show_mouse_keyboard_games = True
        c.choose(("game", MOUSE["id"]))
        self.press("confirm")
        self.assertIn("Install anyway?", c.dialog_view()["title"])
        self.press("left", "confirm")
        self.assertEqual(self.sup.last("install"), {"cmd": "install", "id": MOUSE["id"]})
        c.on_sup({"reply_to": "install", "ok": False, "reason": "steam_auth_required"})
        self.press("confirm")
        self.assertEqual((c.screen, c.section()), ("settings", "steam"))

    def test_manage_steam_transfers_from_game_info_and_options(self):
        c = self.c
        gid = PAD["id"]
        for state, installed, status, actions in (
                ("queued", False, "Download queued", ["Uninstall"]),
                ("downloading", False, "Downloading", ["Uninstall"]),
                ("updating", True, "Updating", ["Uninstall"]),
                ("paused", False, "Download paused", ["Resume download", "Uninstall"]),
                ("paused", True, "Update paused", ["Resume update", "Uninstall"])):
            with self.subTest(state=state, fully_installed=installed):
                self.library(dict(PAD, state=state, fully_installed=installed, update_needed=True))
                c.open_all()
                self.press("confirm")
                self.assertEqual(c.page_view()["actions"], actions)
                self.assertEqual(c.page_status_view()["status"], status)
                self.assertEqual(c.all_tiles()[0]["badge"], status)
                if state == "paused":
                    self.sup.sent.clear()
                    self.press("confirm")
                    self.assertEqual(self.sup.last("install"), {"cmd": "install", "id": gid})
                    self.press("down")
                self.press("confirm")
                self.assertEqual(c.dialog_view()["title"], "Uninstall Rocket Room?")
                self.assertIn("remove this game's local files", c.dialog_view()["body"])
                self.sup.sent.clear()
                self.press("confirm")
                self.assertIsNone(self.sup.last("remove"))
                self.press("confirm", "left", "confirm")
                self.assertEqual(self.sup.last("remove"), {"cmd": "remove", "id": gid})
                self.press("back", "start")
                self.assertEqual(c.options_view()["items"], ["Game info", *actions])
                if state == "paused":
                    self.sup.sent.clear()
                    self.press("down", "confirm")
                    self.assertEqual(self.sup.last("install"), {"cmd": "install", "id": gid})
                    self.press("start", "down")
                self.sup.sent.clear()
                self.press("down", "confirm", "left", "confirm")
                self.assertEqual(self.sup.last("remove"), {"cmd": "remove", "id": gid})
        self.library(dict(PAD, state="uninstalling"))
        self.press("confirm")
        self.assertFalse(c.page_actions())
        self.assertEqual(c.option_items(("game", gid)), [("Game info", "info")])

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

    def test_settings_reports_owned_titles_separately_from_history_and_pending_data(self):
        c = self.c
        self.library(PAD, OTHER, history=(HISTORY,))
        c.open_settings("steam")
        self.assertIn("Waiting for Steam", c.settings_view()["groups"][0]["note"])
        c.on_sup({"event": "steam_status", "steam_library_scope": "owned"})
        self.assertEqual(c.settings_view()["groups"][0]["note"], "1 game ready · 1 game available to install")
        c.on_sup({"event": "steam_status", "steam_library_scope": "installed_only"})
        note = c.settings_view()["groups"][0]["note"]
        self.assertIn("only installed games", note)
        self.assertIn("account’s licenses", note)
        self.assertNotIn("available to install", note)

    def test_partial_library_and_bootstrap_byte_progress_are_visible(self):
        c = self.c
        self.library(PAD, history=(HISTORY,))
        c.open_settings("steam")
        c.on_sup({"event": "steam_status", "steam_library_scope": "installed_only"})
        self.assertIn("Most Played", c.settings_view()["groups"][0]["note"])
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
