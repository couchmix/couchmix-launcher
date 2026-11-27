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
    from couchmix_launcher import studio_ui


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


if __name__ == "__main__":
    unittest.main()
