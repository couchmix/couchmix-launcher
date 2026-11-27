"""Headless Qt Quick UI tests for controller-native AI Create/Mix-It-Up wizard, Popular shelf, Publish, and AI Accounts."""

import os
import sys
import threading
import time
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from test_library_screens import Base, qt  # noqa: E402

if qt:
    from couchmix_launcher import osk, qr, studio_ui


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


POPULAR = {
    "id": "pop-1", "title": "Lava Sumo 3D", "creator_name": "Alex",
    "description": "4-player volcano arena.", "players": 4,
    "size_bytes": 420_000, "play_count": 18, "remix_count": 4,
    "cmx_url": "https://catalog.example/lava-sumo.cmx",
}


@unittest.skipIf(qt is None, "requires PySide6")
class PopularAndWizardEdgeTests(Base, unittest.TestCase):
    """The Popular page's buttons through the fake (whose catalog_install
    answers with the LOCAL library id, never the catalog's), the shelf on an
    empty console, and the wizard's edge cases."""

    def start_empty(self):
        import fake_library_supervisor as fls
        self.fake = fls.Fake(types.SimpleNamespace(socket=self.sock, carts=None, seed="empty", play_seconds=600,
                                                   launch_seconds=0.2))
        threading.Thread(target=self.fake.serve, daemon=True).start()
        for _ in range(100):
            if os.path.exists(self.sock):
                break
            time.sleep(0.02)
        la = self.launcher()
        self.input({"event": "pads", "pads": [dict(self.PAD, layout="nintendo")]})
        self.assertTrue(self.pump(lambda: la.has_library is not None and la.look() == "content"))
        return la

    def with_popular(self, la, *games):
        self.fake.handle({"cmd": "fake", "op": "catalog_games", "games": list(games) or [POPULAR]})
        la.refresh_catalog()
        self.assertTrue(self.pump(lambda: len(la.catalog_games) == (len(games) or 1)))

    def open_popular(self, la, index=0):
        """Home > Create & Popular > the Popular game at index."""
        la.to_home()
        rows = [r["title"] for r in la.home_view()["browse"]["rows"]]
        self.tap("down", rows.index("Create & Popular"))
        self.assertEqual(la.shelf, 3)
        self.tap("right", index + 1)
        self.tap("a")
        self.assertEqual(la.screen, "game")
        self.assertTrue(la.page.startswith("catalog:"))

    def local_id(self, url):
        import fake_library_supervisor as fls
        return fls.game_id(url)

    def test_make_a_game_and_popular_on_a_console_with_no_games(self):
        la = self.start_empty()
        self.assertEqual(la.games, [])
        self.with_popular(la)
        self.assertEqual([r["title"] for r in la.home_view()["browse"]["rows"]],
                         ["Continue Playing", "Create & Popular"])
        self.tap("down")
        self.assertEqual((la.screen, la.shelf), ("shelves", 3))
        row = la.home_view()["browse"]["rows"][1]
        self.assertEqual([c["name"] for c in row["cards"]], ["Make a game", "Lava Sumo 3D"])
        self.draw()
        self.tap("down")  # the last visible shelf: stays
        self.assertEqual(la.shelf, 3)
        self.tap("a")
        self.assertEqual((la.screen, la.studio_screen["mode"]), ("studio", "create"))
        self.assertTrue(self.pump(lambda: len(la.studio_wizard["options"]) == 6))
        self.tap("b")
        self.assertEqual(la.screen, "shelves")
        self.tap("up")
        self.assertEqual(la.screen, "home")

    def test_popular_download_and_play_plays_the_local_copy(self):
        la = self.start(seed="demo")
        self.with_popular(la)
        lid = self.local_id(POPULAR["cmx_url"])
        self.assertNotEqual(lid, POPULAR["id"])
        self.open_popular(la)
        self.assertEqual(la.page_actions()[0], ("Download & Play", "catalog_play"))
        self.tap("a")
        # The reply's local id opens its Game info, downloading...
        self.assertTrue(self.pump(lambda: la.screen == "game" and la.page == lid))
        self.assertEqual(self.fake.games[lid]["catalog_id"], POPULAR["id"])
        # ...and once it's in, the supervisor starts it, and the launcher shows it launching.
        self.assertTrue(self.pump(lambda: lid in self.fake.launches, timeout=20))
        self.assertTrue(self.pump(lambda: la.state in ("launching", "running")))
        self.assertNotIn(POPULAR["id"], self.fake.launches)

    def test_popular_download_and_play_when_already_installed(self):
        la = self.start(seed="demo")
        installed = next(g for g in la.games if g.get("state") == "installed")
        game = dict(POPULAR, id="pop-9", cmx_url=installed["url"])
        self.with_popular(la, game)
        self.open_popular(la)
        self.tap("a")
        self.assertTrue(self.pump(lambda: installed["id"] in self.fake.launches))
        self.assertTrue(self.pump(lambda: la.state in ("launching", "running")))

    def test_popular_mix_it_up_remixes_the_local_copy(self):
        la = self.start(seed="demo")
        self.with_popular(la)
        lid = self.local_id(POPULAR["cmx_url"])
        self.open_popular(la)
        self.tap("down")
        self.assertEqual(la.page_actions()[la.page_index()], ("Mix it up", "catalog_remix"))
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.screen == "studio" and la.studio_screen["game_id"] == lid
                                  and la.studio_wizard["step"] == "areas" and not la.studio_wizard["loading"]))
        self.assertEqual(la.studio_screen["catalog_id"], POPULAR["id"])
        self.assertEqual(la.studio_screen["game_name"], POPULAR["title"])
        # The download finishing doesn't pull the user out of the wizard;
        # the areas come again, from the installed game.
        self.assertTrue(self.pump(lambda: (lid, True) in self.fake.remix_option_requests
                                  and not la.studio_wizard["loading"], timeout=20))
        self.assertEqual(la.screen, "studio")
        self.assertNotIn(POPULAR["id"], [g for g, _ in self.fake.remix_option_requests])
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.studio_wizard["step"] == "changes" and not la.studio_wizard["loading"]))
        self.tap("a")
        self.tap("start")
        self.assertTrue(self.pump(lambda: self.fake.remixes))
        self.assertEqual(self.fake.remixes[-1]["game_id"], lid)
        self.assertTrue(self.pump(lambda: (la.studio_view().get("job") or {}).get("stage") == "coding"))
        self.assertFalse(la.studio_view()["job"]["failed"])

    def test_popular_mix_it_up_built_before_the_download_finishes(self):
        la = self.start(seed="demo")
        game = dict(POPULAR, id="pop-2", cmx_url="https://catalog.example/slow/lava-sumo.cmx")
        self.with_popular(la, game)
        lid = self.local_id(game["cmx_url"])
        self.open_popular(la)
        la.game_action("catalog_remix")
        self.assertTrue(self.pump(lambda: la.screen == "studio" and la.studio_screen["game_id"] == lid
                                  and not la.studio_wizard["loading"]))
        self.assertTrue(la.studio_screen["source_pending"])
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.studio_wizard["step"] == "changes" and not la.studio_wizard["loading"]))
        self.tap("a")
        self.tap("start")
        # Not installed yet: the supervisor installs it from the catalog first.
        self.assertTrue(self.pump(lambda: self.fake.remixes))
        self.assertEqual((self.fake.remixes[-1]["game_id"], self.fake.remixes[-1]["catalog_id"]), (lid, "pop-2"))
        self.assertFalse(la.studio_view()["job"]["failed"])

    def test_fake_rejects_remixing_an_id_that_isnt_a_local_installed_game(self):
        self.start(seed="demo")
        self.with_popular(self.la)
        r = self.fake.handle({"cmd": "studio_remix", "game_id": POPULAR["id"], "prompt": "x"})
        self.assertEqual(r["error"], "not_installed")

    def test_failed_option_fetch_leaves_no_stale_cards(self):
        la = self.start(seed="demo")
        la.open_studio("create", back_to="home")
        self.assertTrue(self.pump(lambda: len(la.studio_wizard["options"]) == 6))
        with mock.patch.object(la.sup, "send", return_value=False):
            self.tap("a")  # pick a style: the look request isn't sent
        wiz = la.studio_wizard
        self.assertEqual((wiz["step"], wiz["options"], wiz["allow_multi"]), ("look", [], False))
        view = la.studio_view()
        self.assertEqual(view["options"], [])
        self.assertEqual(view["error"], "The console isn't answering.")
        self.draw()
        self.assertTrue(self.item("studioLoading").isVisible())
        self.assertFalse(self.item("studioOptionsGrid").isVisible())
        self.assertNotIn("look", wiz["selections"])
        self.tap("a")  # retry
        self.assertTrue(self.pump(lambda: wiz["step"] == "look" and len(wiz["options"]) == 6))
        self.assertNotIn("look", wiz["selections"])

        # An error reply clears them too.
        self.tap("a")
        self.assertTrue(self.pump(lambda: wiz["step"] == "mechanics" and not wiz["loading"]))
        with mock.patch.object(la.sup, "send", return_value=True):
            self.tap("y")
        self.sup_msg({"reply_to": "studio_options", "ok": False, "error": "boom", "req_id": wiz["req_id"]})
        self.assertEqual((wiz["options"], wiz["error"]), ([], "boom"))

    def remix(self, la):
        installed = next(g for g in la.games if g.get("state") == "installed")
        la.open_studio("remix", back_to="home", game_id=installed["id"], game_name=installed["name"])
        self.assertTrue(self.pump(lambda: la.studio_wizard["step"] == "areas" and not la.studio_wizard["loading"]))
        return installed

    def enter_area(self, la, right=0):
        self.tap("right", right)
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.studio_wizard["step"] == "changes" and not la.studio_wizard["loading"]))
        return la.studio_wizard["options"]

    def test_stacked_changes_build_from_areas_and_add_no_unpicked_card(self):
        la = self.start(seed="demo")
        self.remix(la)
        picked = self.enter_area(la)[0]
        self.tap("a")
        self.tap("b")  # back to the areas, the pick stacked
        self.assertTrue(self.pump(lambda: la.studio_wizard["step"] == "areas" and not la.studio_wizard["loading"]))
        self.assertEqual([c["id"] for c in la.studio_wizard["stacked_changes"]], [picked["id"]])
        self.assertIn("Start Build Remix (1 picked)", la.studio_view()["hint"])

        # Another area, Start with nothing toggled: only the stacked pick.
        opts = self.enter_area(la, right=1)
        focused = opts[la.studio_wizard["focus"]]
        self.assertEqual(la.studio_view()["ctaLabel"], "Build Remix (1 picked)")
        self.tap("start")
        self.assertTrue(self.pump(lambda: self.fake.remixes))
        prompt = self.fake.remixes[-1]["prompt"]
        self.assertIn(picked["title"], prompt)
        if focused["id"] != picked["id"]:
            self.assertNotIn(focused["title"], prompt)

    def test_start_on_areas_builds_the_stacked_changes(self):
        la = self.start(seed="demo")
        self.remix(la)
        picked = self.enter_area(la)[0]
        self.tap("a")
        self.tap("b")
        self.assertTrue(self.pump(lambda: la.studio_wizard["step"] == "areas" and not la.studio_wizard["loading"]))
        self.tap("start")
        self.assertTrue(self.pump(lambda: self.fake.remixes))
        self.assertIn(picked["title"], self.fake.remixes[-1]["prompt"])
        self.assertEqual(la.studio_view()["viewKind"], "building")

    def test_remix_changes_cap_at_three_across_areas(self):
        la = self.start(seed="demo")
        self.remix(la)
        self.assertEqual(studio_ui.MAX_REMIX_CHANGES, 3)
        opts = self.enter_area(la)
        self.assertGreaterEqual(len(opts), 4)
        la.studio_wizard["max_select"] = 3
        self.tap("a")
        self.tap("right")
        self.tap("a")
        self.tap("b")
        self.assertTrue(self.pump(lambda: la.studio_wizard["step"] == "areas" and not la.studio_wizard["loading"]))
        self.enter_area(la, right=1)
        la.studio_wizard["max_select"] = 3
        self.tap("a")
        self.assertEqual(len(la.studio_wizard["selected_ids"]), 1)
        self.tap("right")
        self.tap("a")  # a fourth takes the third's place
        self.assertEqual(len(la.studio_wizard["selected_ids"]), 1)
        self.assertEqual(la.studio_view()["ctaLabel"], "Build Remix (3 picked)")
        self.tap("b")  # three stacked: no area takes another
        self.assertTrue(self.pump(lambda: la.studio_wizard["step"] == "areas" and not la.studio_wizard["loading"]))
        self.assertEqual(len(la.studio_wizard["stacked_changes"]), 3)
        self.enter_area(la, right=2)
        self.tap("right", 2)
        self.tap("a")
        self.assertEqual(la.studio_wizard["selected_ids"], [])
        self.tap("start")
        self.assertTrue(self.pump(lambda: self.fake.remixes))
        prompt = self.fake.remixes[-1]["prompt"]
        for c in la.studio_wizard["stacked_changes"]:
            self.assertIn(c["title"], prompt)

    def test_new_build_shows_itself_queued_not_the_last_job(self):
        la = self.start(seed="demo")
        old_gid = next(g for g in la.games if g.get("state") == "installed")["id"]
        old = {"job_id": "job-old", "stage": "ready", "title": "Old Game", "game_id": old_gid,
               "active": False, "progress": 1.0}
        la.studio_state.update(linked=True, active_job=dict(old))
        la.open_studio("create", back_to="home")
        self.assertTrue(self.pump(lambda: len(la.studio_wizard["options"]) == 6))
        la.studio_state["active_job"] = dict(old)  # studio_status said so
        with mock.patch.object(la.sup, "send", return_value=True):
            la._start_create_build({"title": "New Game", "prompt": "Make it."})
            view = la.studio_view()
            self.assertEqual(view["viewKind"], "building")
            self.assertEqual((view["job"]["stage"], view["job"]["ready"]), ("queued", False))
            self.assertTrue(all(s["state"] != "done" for s in view["steps"]))
            la.press_studio("confirm")  # nothing to play yet
            self.assertEqual(la.screen, "studio")
            self.sup_msg({"event": "studio_job", "job": dict(old)})
            self.sup_msg({"event": "studio", "active_job": dict(old)})
            self.assertEqual(la.studio_view()["job"]["stage"], "queued")
            self.sup_msg({"reply_to": "studio_create", "ok": True,
                          "job": {"job_id": "job-new", "stage": "designing", "title": "New Game", "active": True}})
            self.assertEqual(la.studio_view()["job"]["stage"], "designing")
            self.sup_msg({"event": "studio_job", "job": dict(old, stage="ready")})
            self.assertEqual(la.studio_view()["job"]["stage"], "designing")
            self.sup_msg({"event": "studio_job", "job": {"job_id": "job-new", "stage": "coding", "active": True}})
            self.assertEqual(la.studio_view()["job"]["stage"], "coding")
        self.assertNotIn(old_gid, self.fake.launches)


@unittest.skipIf(qt is None, "requires PySide6")
class CatalogAndStudioStatesTests(Base, unittest.TestCase):
    """Takedowns, parked and cancelling builds, and the catalog's address
    from Settings, through the fake (which mirrors store's shapes)."""

    def test_a_game_the_catalog_took_down_is_kept_but_not_played(self):
        la = self.start(seed="demo")
        gid = next(g for g in la.games if g.get("state") == "installed")["id"]
        self.fake.games[gid]["catalog_id"] = "cat-gone"
        self.fake.handle({"cmd": "fake", "op": "takedowns", "ids": ["cat-gone"]})
        la.refresh_library()
        self.assertTrue(self.pump(lambda: any(g.get("id") == gid and g.get("catalog_removed") for g in la.games)))
        rec = next(g for g in la.games if g["id"] == gid)
        tile = la.tile(("game", gid), rec)
        self.assertEqual((tile["badge"], tile["tone"]), ("Removed by the catalog", "coral"))
        la.open_game(gid)
        self.assertTrue(self.pump(lambda: (la.page_rec or {}).get("catalog_removed") is True))
        acts = [a[1] for a in la.page_actions()]
        for gone in ("play", "remix", "publish"):
            self.assertNotIn(gone, acts)
        self.assertIn("Removed by the catalog", la.page_view()["notes"][0])
        self.draw()
        # A launch anyway (a tile's A): the supervisor refuses it, and says why.
        la.start_play(gid)
        self.assertTrue(self.pump(lambda: any("removed by the catalog" in t for t in la.toasts_said)))
        self.assertNotIn(gid, self.fake.launches)
        self.assertEqual(la.state, "idle")

    def test_removed_by_catalog_on_remix_says_so(self):
        la = self.start(seed="demo")
        la.studio_state["linked"] = True
        la.open_studio("remix", back_to="home", game_id="g1", game_name="Gone")
        self.sup_msg({"reply_to": "studio_remix_options", "ok": False, "error": "removed_by_catalog",
                      "req_id": la.studio_wizard["req_id"]})
        self.assertEqual(la.studio_wizard["error"], studio_ui.REMOVED_BY_CATALOG)
        self.sup_msg({"reply_to": "studio_remix", "ok": False, "error": "studio_parked"})
        self.assertEqual(la.studio_view()["job"]["message"], studio_ui.PARKED_MESSAGE)

    def test_parked_and_cancelling_builds(self):
        la = self.start(seed="demo")
        self.fake.handle({"cmd": "studio_link_key", "provider": "claude", "api_key": "sk-ant-12345678"})
        self.assertTrue(self.pump(lambda: la.studio_state.get("linked") is True))
        la.open_studio("create", back_to="home")
        self.assertTrue(self.pump(lambda: len(la.studio_wizard["options"]) == 6))
        with mock.patch.object(la.sup, "send", return_value=True):
            la._start_create_build({"title": "New Game", "prompt": "Make it."})
        self.sup_msg({"reply_to": "studio_create", "ok": True,
                      "job": {"job_id": "job-p", "stage": "coding", "title": "New Game", "active": True}})
        self.sup_msg({"event": "studio_job", "job": {"job_id": "job-p", "stage": "cancelling", "active": True,
                                                      "message": "Cancelling..."}})
        v = la.studio_view()["job"]
        self.assertEqual((v["active"], v["failed"], v["message"]), (True, False, "Cancelling..."))
        parked = {"job_id": "job-p", "stage": "parked", "active": False, "message": studio_ui.PARKED_MESSAGE,
                  "error": studio_ui.PARKED_MESSAGE}
        self.sup_msg({"event": "studio_job", "job": parked})
        v = la.studio_view()["job"]
        self.assertEqual((v["active"], v["failed"], v["message"]), (False, True, studio_ui.PARKED_MESSAGE))
        self.assertIn(studio_ui.PARKED_MESSAGE, la.toasts_said)
        self.draw()
        la.press_studio("confirm")  # back to the wizard: Build again
        self.assertFalse(la.studio_wizard["building"])
        self.assertEqual(la.studio_view()["viewKind"], "wizard")

    def test_settings_sets_and_clears_the_catalog_address(self):
        la = self.start(seed="demo")
        self.assertTrue(self.pump(lambda: la.catalog_config.get("source") == "none"))
        rows = [r["label"] for g in la.ai_groups() for r in g["rows"]]
        self.assertIn("Set catalog address", rows)
        la.open_settings("ai")
        la.setting_do(("catalog_url",))
        self.assertEqual((la.screen, la.kb_target), ("add", "catalog"))
        self.assertEqual(la.kb_view()["heading"], "Catalog address")
        self.draw()
        la.type_text("catalog.example", paste=True)
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.screen == "settings"))
        self.assertEqual(self.fake.catalog_saved_url, "https://catalog.example")
        self.assertEqual(la.catalog_config["saved_url"], "https://catalog.example")
        self.assertTrue(la.studio_state["catalog_configured"])
        rows = [r["label"] for g in la.ai_groups() for r in g["rows"]]
        self.assertIn("Change catalog address", rows)
        self.assertIn("Stop using this catalog", rows)
        # B on the keyboard goes back to Settings and saves nothing.
        la.setting_do(("catalog_url",))
        self.tap("b")
        self.assertEqual(la.screen, "settings")
        self.assertEqual(self.fake.catalog_saved_url, "https://catalog.example")
        la.setting_do(("catalog_url_clear",))
        self.assertTrue(self.pump(lambda: not la.catalog_config.get("saved_url")))
        self.assertEqual(self.fake.catalog_saved_url, "")
        self.assertFalse(la.studio_state["catalog_configured"])
        # Add a game's own keyboard is still a game link's.
        la.open_all()
        la.open_add_link()
        self.assertEqual((la.kb_target, la.kb_view()["heading"]), ("game", "Enter a game link"))


DOWNLOADING_12 = "Downloading Google Antigravity 1.4.2… 12 MB"


@unittest.skipIf(qt is None, "requires PySide6")
class AntigravityAccountTests(Base, unittest.TestCase):
    """Settings > AI Accounts with Google Antigravity, driven with the pad
    through the fake, whose rows, sessions, events and errors are the
    real store's and studio.auth's: the TV's sign-in (agy's download, then
    Google's link as a QR and the code on the keyboard), Use for builds,
    Unlink (slow: through T3), cancel, and the studio busy either way."""

    def fls(self):
        import fake_library_supervisor as fls
        return fls

    def ag(self, **op):
        self.fake.handle({"cmd": "fake", "op": "antigravity", **op})

    def sent(self, cmd, **fields):
        """The studio commands the fake was sent, cmd's with these fields."""
        return [r for r in self.fake.studio_requests
                if r.get("cmd") == cmd and all(r.get(k) == v for k, v in fields.items())]

    def rows(self, la):
        return [(r["label"], r["detail"]) for r in la.ai_groups()[0]["rows"]]

    def row(self, la, label):
        return next(d for lbl, d in self.rows(la) if lbl == label)

    def focused(self, la):
        v = la.settings_view()
        return next((r["label"] for g in v["groups"] for r in g["rows"] if r.get("focused")), None)

    def to_row(self, la, label):
        """Settings > AI Accounts, the pad on label."""
        if la.screen != "settings" or la.section() != "ai":
            la.open_settings("ai")
            self.pump(timeout=0.05)
        if not la.pane:
            self.tap("a")
        rows = [r for g in la.ai_groups() for r in g["rows"] if r["act"]]
        d = [r["label"] for r in rows].index(label) - la.setting_index([r["act"] for r in rows])
        self.tap("down" if d > 0 else "up", abs(d))
        self.assertEqual(self.focused(la), label)

    def signin_view(self, la):
        return la.studio_view() if la.screen == "studio" else {}

    def test_sign_in_on_the_tv_with_the_pad_then_unlink(self):
        la = self.start(seed="demo")
        fls = self.fls()
        self.assertTrue(self.pump(lambda: any(p.get("id") == "antigravity"
                                              for p in la.studio_state.get("providers") or [])))
        self.assertIn(("Sign in to Google Antigravity", "Not linked"), self.rows(la))
        # The empty-code ask for the link answers 20 s on, as the real one
        # (test_todays_console_* keeps that): 1 s here.
        self.ag(hold=True, wait_s=1.0)
        self.to_row(la, "Sign in to Google Antigravity")
        self.draw()
        self.tap("a")
        self.assertEqual((la.screen, la.studio_screen["mode"]), ("studio", "ai_signin"))

        # agy's download first: how much has come, and no total.
        self.assertTrue(self.pump(lambda: self.signin_view(la).get("status") == DOWNLOADING_12, timeout=10))
        v = la.studio_view()
        self.assertEqual((v["viewKind"], v["heading"], v["hint"]), ("signin", "Sign in to Google Antigravity", "B Cancel"))
        self.assertTrue(v["busy"])
        self.assertEqual(la.setup_text(), DOWNLOADING_12)  # Settings' row says the same
        self.draw()
        self.assertTrue(self.item("studioSignin").isVisible())
        self.assertTrue(self.item("studioSigninWait").isVisible())
        self.assertFalse(self.item("studioSigninQr").isVisible())
        self.on_screen("studioSignin")

        # Then Google's link, as a QR: the setup in "studio" events leaves
        # it out, so the TV asks for the session (an empty code).
        self.ag(hold=False)
        self.assertTrue(self.pump(lambda: self.signin_view(la).get("qr", {}).get("size"), timeout=10))
        v = la.studio_view()
        self.assertEqual(v["qr"], qr.encode(fls.AG_AUTH_URL))
        self.assertGreater(v["qr"]["size"], qr.encode("x" * 458)["size"])  # past the old version 14
        self.assertEqual(v["shortUrl"], "accounts.google.com/o/oauth2/v2/auth…")
        self.assertEqual(v["hint"], "A Enter the code  ·  B Cancel")
        self.assertTrue(self.sent("studio_link_complete", session_id=la.ai_login["session_id"], code=""))
        self.draw()
        self.assertTrue(self.item("studioSigninQr").isVisible())
        self.assertTrue(self.item("studioSigninUrl").isVisible())
        self.assertFalse(self.item("studioSigninWait").isVisible())
        self.on_screen("studioSignin")

        # A wrong code, typed with the pad: said under the field, and the
        # sign-in waits for another.
        self.tap("a")
        self.assertEqual((la.screen, la.kb_target), ("add", "ai_code"))
        kv = la.kb_view()
        self.assertEqual((kv["layout"], kv["heading"]), ("code", "Google sign-in code"))
        self.draw()
        self.assertEqual(len(self.under("keys", "key")), sum(len(r) for r in osk.CODE))
        for name in osk.plan_code("bad1"):
            self.tap(name)
        wrong = "That code didn't work. Check it and try again."
        self.assertTrue(self.pump(lambda: la.add_error == wrong, timeout=10))
        self.assertEqual((la.kb_view()["note"], la.kb_view()["tone"]), (wrong, "bad"))
        self.assertEqual((la.screen, la.ai_login["state"]), ("add", "pending"))
        self.draw()
        self.assertTrue(self.item("addNote").isVisible())

        # B: back to the QR, the error with it; A: a fresh keyboard.
        self.tap("b")
        self.assertEqual((la.screen, la.studio_screen["mode"]), ("studio", "ai_signin"))
        self.assertEqual(la.studio_view()["codeError"], wrong)
        self.draw()
        self.assertTrue(self.item("studioSigninCodeError").isVisible())
        self.tap("a")
        self.assertEqual((la.screen, la.kb.text), ("add", ""))
        for name in osk.plan_code(fls.AG_GOOD_CODE):
            self.tap(name)
        self.assertTrue(self.pump(lambda: (la.ai_login or {}).get("state") == "linked" and la.screen == "studio",
                                  timeout=10))
        v = la.studio_view()
        self.assertEqual((v["status"], v["detail"]), ("Signed in to Google Antigravity",
                                                      "Signed in with Google (player@example.com)"))
        self.assertIn("Signed in to Google Antigravity.", la.toasts_said)
        self.assertEqual(la.studio_state["active_provider"], "antigravity")
        self.draw()
        self.assertTrue(self.item("studioSigninWait").isVisible())  # the tick where the QR was
        self.tap("a")
        self.assertEqual(la.screen, "settings")
        self.assertEqual(la.settings_view()["sections"][la.set_sel]["detail"], "Antigravity linked")
        self.assertEqual(self.rows(la)[-1], ("Unlink Google Antigravity", "Signed in with Google (player@example.com)"))
        self.assertNotIn("Sign in to Google Antigravity", [r for r, _ in self.rows(la)])
        self.draw()

        # Unlink signs out through T3, slowly: the row says so, and the
        # screen goes on meanwhile.
        self.ag(unlink_s=1.5)
        self.to_row(la, "Unlink Google Antigravity")
        self.tap("a")
        self.assertEqual(self.focused(la), "Unlinking Google Antigravity…")
        self.assertEqual(self.row(la, "Unlinking Google Antigravity…"), "Up to 2 minutes")
        self.assertIn("Signing out of Google Antigravity. It can take up to 2 minutes.", la.toasts_said)
        self.tap("a")  # again: nothing more is sent
        self.assertIn("Still unlinking Google Antigravity…", la.toasts_said)
        self.assertEqual(len(self.sent("studio_unlink")), 1)
        self.tap("up")
        self.assertNotEqual(self.focused(la), "Unlinking Google Antigravity…")
        self.draw()
        self.assertTrue(self.pump(lambda: "Google Antigravity unlinked." in la.toasts_said, timeout=10))
        self.assertIn(("Sign in to Google Antigravity", "Not linked"), self.rows(la))
        self.assertEqual(la.settings_view()["sections"][la.set_sel]["detail"], "Not linked")

    def test_a_gemini_key_then_use_for_builds_installs_it(self):
        la = self.start(seed="demo")
        self.ag(commands=[])  # an older console first: no studio_set_active_provider
        self.fake.handle({"cmd": "studio_link_key", "provider": "claude", "api_key": "sk-ant-api03-0123456789wxyz"})
        r = self.fake.handle({"cmd": "studio_link_key", "provider": "antigravity",
                              "api_key": "AIzaSyFakeGeminiKey0000abcd"})
        self.assertEqual(r["active_provider"], "claude")  # a Gemini key leaves builds where they are
        self.assertNotIn("setup_session", r)
        self.assertTrue(self.pump(lambda: ("Unlink Google Antigravity", "Gemini API key (…abcd)") in self.rows(la)))
        self.assertEqual([r for r, _ in self.rows(la)], [
            "Connect AI account with phone", "Unlink Claude", "OpenAI Codex", "OpenRouter",
            "Sign in to Google Antigravity", "Use Google Antigravity for builds", "Unlink Google Antigravity"])
        self.assertEqual(self.row(la, "Sign in to Google Antigravity"), "Not signed in")
        self.assertEqual(self.row(la, "Unlink Claude"), "API key (…wxyz)")
        self.to_row(la, "Use Google Antigravity for builds")
        self.on_screen("setPane")

        # An older store without studio_set_active_provider: the TV says how
        # else, and the row with it.
        self.tap("a")
        self.assertTrue(self.pump(lambda: "This console can't switch AI accounts yet. Unlink Claude to build "
                                          "with Google Antigravity." in la.toasts_said))
        self.assertIsNone(la.ai_switching)
        self.assertEqual(self.row(la, "Use Google Antigravity for builds"), "Unlink Claude to use it")
        self.assertEqual(la.studio_state["active_provider"], "claude")
        self.assertNotIn(studio_ui.UNSUPPORTED, la.toasts_said)
        self.draw()

        # With it: builds on it, T3 downloads agy now, and the row says how far.
        self.ag(hold=True, commands=["studio_set_active_provider"])
        self.tap("a")
        self.assertTrue(self.pump(lambda: "Builds now use Google Antigravity." in la.toasts_said))
        self.assertEqual(la.studio_state["active_provider"], "antigravity")
        self.assertFalse(la.ai_switch_unsupported)
        self.assertTrue(self.pump(lambda: self.row(la, "Sign in to Google Antigravity") == DOWNLOADING_12, timeout=10))
        self.assertIn("Use Claude for builds", [r for r, _ in self.rows(la)])
        self.assertNotIn("Use Google Antigravity for builds", [r for r, _ in self.rows(la)])
        self.assertEqual(la.settings_view()["sections"][la.set_sel]["detail"], "Antigravity linked")
        self.on_screen("setPane")

        # A build meanwhile is refused (studio_busy), and the build screen says why.
        la.open_studio("create", back_to="settings")
        self.assertTrue(self.pump(lambda: len(la.studio_wizard["options"]) == 6))
        self.assertIn("Builds with Google Antigravity", la.studio_view()["aiLine"])
        self.draw()
        self.assertTrue(self.item("studioAiLine").isVisible())
        la._start_create_build({"title": "Lava Run", "prompt": "Make it."})
        busy = "An AI account is still being set up (Google Antigravity). Wait for it to finish."
        self.assertTrue(self.pump(lambda: la.studio_view().get("job", {}).get("message") == busy))
        self.assertTrue(la.studio_view()["job"]["failed"])
        self.draw()
        self.tap("b")
        self.tap("b")
        self.assertEqual(la.screen, "settings")

        self.ag(hold=False)
        self.assertTrue(self.pump(lambda: self.row(la, "Sign in to Google Antigravity") == "Not signed in", timeout=10))
        self.assertTrue(la.ai_setup()["installed"])
        # And back to Claude.
        self.to_row(la, "Use Claude for builds")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.studio_state["active_provider"] == "claude"))
        self.assertIn("Builds now use Claude.", la.toasts_said)

    def test_b_cancels_a_sign_in_and_one_is_refused_while_a_game_builds(self):
        la = self.start(seed="demo")
        self.ag(hold=True, commands=["studio_link_cancel"])
        self.assertTrue(self.pump(lambda: la.ai_setup() is not None))
        self.to_row(la, "Sign in to Google Antigravity")
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.signin_view(la).get("status") == DOWNLOADING_12, timeout=10))
        sid = la.ai_login["session_id"]
        self.tap("b")
        self.assertEqual(la.screen, "settings")
        self.assertTrue(self.pump(lambda: self.sent("studio_link_cancel", session_id=sid)))
        sess = self.fake.ag["sessions"][sid]
        self.assertTrue(self.pump(lambda: sess["state"] == "failed"))
        self.assertEqual(sess["error"], "Sign-in was cancelled.")
        self.assertTrue(self.pump(lambda: self.row(la, "Sign in to Google Antigravity") == "Not linked"))
        self.ag(hold=False)

        # B before studio_link_start answers: the sign-in stops once it does.
        with mock.patch.object(la.sup, "send", return_value=True):
            la.open_ai_signin("antigravity", back_to="settings")
        self.tap("b")
        self.assertEqual(la.screen, "settings")
        r = self.fake.handle({"cmd": "studio_link_start", "provider": "antigravity"})
        self.sup_msg({**r, "reply_to": "studio_link_start"})
        self.assertTrue(self.pump(lambda: self.sent("studio_link_cancel", session_id=r["session_id"])))
        # Ended (on the fake's own thread) before a build is asked for.
        self.assertTrue(self.pump(lambda: self.fake.ag["sessions"][r["session_id"]]["state"] == "failed"))
        self.assertFalse(self.sent("studio_unlink"))

        # A game building: the sign-in is refused, and says why.
        self.fake.handle({"cmd": "studio_create", "title": "Busy Game", "prompt": "x"})
        self.to_row(la, "Sign in to Google Antigravity")
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.signin_view(la).get("state") == "failed"))
        v = la.studio_view()
        self.assertEqual((v["detail"], v["hint"]), (self.fls().AG_BUSY_BUILD, "A Try again  ·  B Back"))
        self.draw()
        self.assertTrue(self.item("studioSigninDetail").isVisible())
        self.on_screen("studioSignin")
        self.tap("b")
        self.assertEqual(la.screen, "settings")

    def test_the_link_comes_with_the_studio_event_and_b_cancels(self):
        """The setup in a "studio" event carries the running session's link,
        so the QR shows at the phase change; B sends studio_link_cancel."""
        la = self.start(seed="demo")
        self.assertTrue(self.pump(lambda: la.ai_setup() is not None))
        self.to_row(la, "Sign in to Google Antigravity")
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.signin_view(la).get("qr", {}).get("size"), timeout=10))
        sid = la.ai_login["session_id"]
        self.assertEqual(la.ai_login["auth_url"], self.fls().AG_AUTH_URL)
        self.assertEqual(self.fake.ag_setup()["auth_url"], self.fls().AG_AUTH_URL)
        self.draw()
        self.on_screen("studioSignin")

        self.tap("b")
        self.assertEqual(la.screen, "settings")
        self.assertTrue(self.pump(lambda: self.sent("studio_link_cancel", session_id=sid)))
        self.assertTrue(self.pump(lambda: self.fake.ag["sessions"][sid]["state"] == "failed"))
        self.assertFalse(self.sent("studio_unlink"))
        self.assertEqual(la.ai_login["state"], "cancelled")
        self.assertTrue(self.pump(lambda: not self.fake.setup_active()))
        self.pump(timeout=0.3)
        self.assertFalse([t for t in la.toasts_said if "unlinked" in t or "Couldn't" in t])
        # The studio is free again: a build goes.
        self.fake.handle({"cmd": "studio_link_key", "provider": "claude", "api_key": "sk-ant-api03-0123456789wxyz"})
        self.assertTrue(self.fake.handle({"cmd": "studio_create", "title": "Free", "prompt": "x"})["ok"])

    def test_an_older_console_without_cancel_leaves_the_sign_in_to_end(self):
        la = self.start(seed="demo")
        self.ag(commands=[])  # no studio_link_cancel
        self.ag(installed=True)
        self.fake.handle({"cmd": "studio_link_key", "provider": "antigravity", "api_key": "AIzaSyFakeGeminiKey0000abcd"})
        self.assertTrue(self.pump(lambda: ("Unlink Google Antigravity", "Gemini API key (…abcd)") in self.rows(la)))
        self.to_row(la, "Sign in to Google Antigravity")
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.signin_view(la).get("qr", {}).get("size"), timeout=10))
        sid = la.ai_login["session_id"]
        self.tap("b")
        self.assertTrue(self.pump(lambda: "The sign-in stops on its own in a few minutes." in la.toasts_said))
        self.assertFalse(self.sent("studio_unlink"))  # never as a cancel: it would drop the Gemini key
        self.assertEqual(self.fake.ag["sessions"][sid]["state"], "pending")
        self.assertEqual(self.fake.ag["key"], "AIzaSyFakeGeminiKey0000abcd")

    def test_a_slow_sign_out_refuses_builds_and_switching_times_out(self):
        la = self.start(seed="demo")
        self.fake.ag.update(signed_in=True, email="player@example.com", installed_version="1.4.2")
        self.fake.handle({"cmd": "studio_link_key", "provider": "claude", "api_key": "sk-ant-api03-0123456789wxyz"})
        self.ag(unlink_s=1.0)
        self.assertTrue(self.pump(lambda: "Unlink Google Antigravity" in [r for r, _ in self.rows(la)]))
        self.to_row(la, "Unlink Google Antigravity")
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.fake.setup_active()))
        busy = self.fake.handle({"cmd": "studio_create", "title": "Busy", "prompt": "x"})
        self.assertEqual(busy["error"], "studio_busy")
        self.assertTrue(self.pump(lambda: "Google Antigravity unlinked." in la.toasts_said, timeout=10))
        self.assertFalse(self.fake.setup_active())

        # A switch the console never answers: the row lets go after a while.
        with mock.patch.object(la.sup, "send", return_value=True):
            la.use_provider("claude")
        self.assertEqual(la.ai_switching, "claude")
        la.switch_timeout(la._switch_seq)
        self.assertIsNone(la.ai_switching)
        self.assertIn("The console didn't answer. Try again in a moment.", la.toasts_said)

        # No T3: the sign-in row says so before it's pressed.
        rows = la.ai_account_rows({"id": "antigravity", "label": "Google Antigravity", "linked": False,
                                   "supports_cli_login": True, "t3_managed": True, "signed_in": False,
                                   "cli_available": False, "detail": "Not linked"}, "claude")
        self.assertEqual([(r["label"], r["detail"]) for r in rows],
                         [("Sign in to Google Antigravity", "Needs T3 on this console")])

    def test_a_build_on_antigravity_waits_for_its_download(self):
        la = self.start(seed="demo")
        # A Gemini key, builds on it, agy not in (no install was started).
        self.fake.ag["key"] = "AIzaSyFakeGeminiKey0000abcd"
        self.fake.handle({"cmd": "fake", "op": "studio_state", "state": {"active_provider": "antigravity"}})
        self.assertTrue(self.pump(lambda: la.studio_state.get("active_provider") == "antigravity"))
        self.ag(hold=True)
        la.open_studio("create", back_to="home")
        self.assertTrue(self.pump(lambda: len(la.studio_wizard["options"]) == 6))
        la._start_create_build({"title": "Lava Run", "prompt": "Make it."})
        self.assertTrue(self.pump(lambda: la.studio_view().get("job", {}).get("message") == DOWNLOADING_12,
                                  timeout=10))
        v = la.studio_view()
        self.assertEqual((v["viewKind"], v["job"]["stage"], v["job"]["failed"]), ("building", "queued", False))
        self.assertEqual(v["aiLine"], "Builds with Google Antigravity")
        self.assertEqual([s["state"] for s in v["steps"]], ["active", "pending", "pending", "pending"])
        self.draw()
        self.assertTrue(self.item("studioBuildAi").isVisible())
        self.on_screen("studioBuilding")
        self.ag(hold=False)
        self.assertTrue(self.pump(lambda: la.studio_view().get("job", {}).get("stage") == "coding", timeout=10))


class AntigravityTextTests(unittest.TestCase):
    """What the TV says of an agy install and a sign-in link, and the code
    keyboard (no Qt needed)."""

    def test_install_text(self):
        from couchmix_launcher import studio_ui as su
        inst = {"phase": "downloading", "downloaded_bytes": 45 << 20, "total_bytes": None, "version": "1.4.2"}
        self.assertEqual(su.install_text(inst), "Downloading Google Antigravity 1.4.2… 45 MB")
        self.assertEqual(su.install_text(dict(inst, version=None, downloaded_bytes=0)),
                         "Downloading Google Antigravity… 0 MB")
        self.assertEqual(su.install_text(dict(inst, phase="extracting")), "Unpacking Google Antigravity 1.4.2…")
        self.assertEqual(su.install_text(None), "Getting Google Antigravity ready…")

    def test_short_url(self):
        from couchmix_launcher import studio_ui as su
        self.assertEqual(su.short_url("https://accounts.google.com/o/oauth2/v2/auth?client_id=x"),
                         "accounts.google.com/o/oauth2/v2/auth…")
        self.assertEqual(su.short_url("https://example.com/a"), "example.com/a")
        self.assertEqual(su.short_url(""), "")

    def test_unknown_command_reads_as_an_old_console(self):
        from couchmix_launcher import studio_ui as su
        self.assertEqual(su.studio_error({"ok": False, "error": "unknown command 'studio_link_cancel'"}, "x"),
                         su.UNSUPPORTED)

    def test_code_keyboard(self):
        from couchmix_launcher import osk as k
        kb = k.Keyboard("", code=True)
        self.assertEqual((kb.text, kb.prefill, kb.ready()), ("", "", False))
        self.assertEqual(kb.layout[-1][-1].label, "Sign in")
        kb.type_text("https://antigravity.google/auth?code=4/0Ab")
        self.assertEqual(kb.text, "https://antigravity.google/auth?code=4/0Ab")  # no prefill games
        kb.clear()
        self.assertEqual(kb.text, "")
        code = "4/0AfakeGoodCode"
        presses = k.plan_code(code)
        self.assertEqual(presses[-1], "start")


if __name__ == "__main__":
    unittest.main()
