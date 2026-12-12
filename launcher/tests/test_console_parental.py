"""Controller-level privacy, permissions, and release review."""
from test_console import Base, Sock, game

from couchmix_launcher.parental import DIGITS, KEYPAD


SAFE = game("github:studio/arcade/orbit", "Orbit", approved=True, child_internet=False,
            tag="v1", asset_id="orbit", default_internet=True,
            content_notes={"content": [], "interactive": ["Advertising — Moderate"], "status": ""})
HIDDEN = game("github:studio/arcade/towers", "Towers", approved=False, tag="v2",
              asset_id="towers", default_internet=True)
DEV = game("dev:experiment", "Experiment", source="dev")
LOCKED = {"enabled": True, "unlocked": False, "resume_locked": False, "retry_after": 0}
OPEN = dict(LOCKED, unlocked=True)


class Family(Base):
    def setUp(self):
        super().setUp()
        self.system = self.c.system = Sock()
        self.connect(games=[SAFE, HIDDEN, DEV])
        self.c.on_sup({"event": "profiles", "active": "sam",
                       "profiles": [{"id": "sam", "name": "Sam"}, {"id": "jo", "name": "Jo"}]})
        self.c.to_home()

    def locked(self):
        self.c.on_sup({"event": "parental", "parental": LOCKED})
        self.c.on_sup({"reply_to": "library", "ok": True, "games": [dict(SAFE)], "parental": LOCKED})
        return self.c

    def reply(self, cmd, ok=True, **values):
        self.c.on_sup(dict(reply_to=cmd, ok=ok, **values))

    def enter(self, value="0123"):
        for digit in value:
            if self.c.pin["keypad"]:
                row, col = divmod(self.c.pin["pos"], 3)
                to_row, to_col = divmod(KEYPAD.index(digit), 3)
                self.press(*(["down" if to_row > row else "up"] * abs(row - to_row)))
                self.press(*(["right" if to_col > col else "left"] * abs(col - to_col)))
                self.press("confirm")
            else:
                self.c.on_input({"event": "press", "action": DIGITS[int(digit)], "slot": 0})
        self.assertNotIn(value, str(self.c.parent_view()))
        self.press("start")

    def authenticate(self, scope, target=""):
        self.enter()
        self.assertEqual(self.sup.last("parental_verify"),
                         dict(cmd="parental_verify", action=scope, target=target, pin="0123"))
        self.reply("parental_verify", token="one-task")
        self.assertTrue(self.c.restricted)

    def test_setup_change_and_explicit_submit_for_all_lengths(self):
        c = self.c
        for keypad in (False, True):
            for length in range(4, 9):
                pin = "02789456"[:length]
                c.parent_action("setup")
                self.assertEqual(c.parent_view()["mask"], "○ " * 4)
                if keypad:
                    self.press("select")
                self.enter(pin)
                self.assertEqual(c.pin["step"], "confirm")
                self.enter(pin)
                self.assertEqual(self.sup.last("parental_setup")["pin"], pin)
                self.reply("parental_setup", token="setup")
                self.assertIn("Write down your PIN and keep it somewhere safe.", c.parent_view()["note"])
                self.press("back")
                c.parent_action("change")
                if keypad:
                    self.press("select")
                self.enter(pin)
                self.enter(pin[::-1])
                self.enter(pin[::-1])
                self.assertEqual(self.sup.last("parental_change"),
                                 dict(cmd="parental_change", pin=pin, new_pin=pin[::-1]))
                self.reply("parental_change")
                self.assertFalse(c.parent_view())
        self.assertFalse(self.kinds("pad_button"))
        self.assertNotIn("0278", repr([self.logged, c.place()]))
        self.assertEqual(self.inp.last("quiet"), {"cmd": "quiet", "on": False})

    def test_no_discreet_highlight_mismatch_and_cooldown(self):
        c = self.c
        c.parent_action("setup")
        self.press("up", "start")
        self.assertIn("4 to 8", c.parent_view()["message"])
        self.press("right", "left", "down")
        first = c.parent_view()
        self.assertEqual(first["focus"], -1)
        self.assertNotIn("parental_setup", self.sup.cmds())
        self.press("start")
        self.enter("4444")
        self.assertIn("didn’t match", c.parent_view()["message"])
        self.press("down", "up", "left", "confirm")
        second = c.parent_view()
        self.assertEqual(first, second)
        self.press("select", "back")
        self.locked()
        c.parent_action("unlock")
        self.enter()
        self.reply("parental_unlock", False, error="cooldown", parental=dict(LOCKED, retry_after=1800))
        self.assertIn("30:00", c.parent_view()["message"])
        self.advance(61)
        self.assertIn("28:59", c.parent_view()["message"])
        self.press("down", "confirm", "confirm", "up", "start", "back")
        self.assertEqual(self.sup.cmds().count("parental_unlock"), 1)
        self.assertFalse(c.pin)
        self.press("confirm")
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": SAFE["id"]})

    def test_restricted_views_and_profile_switch_never_reveal_a_hidden_title(self):
        c = self.c
        c.discover = [HIDDEN]
        c.on_sup({"event": "parental", "parental": OPEN})
        c.on_sup({"event": "state", "state": "paused", "game": HIDDEN["id"]})
        c.choose_profile("jo", "avatar")
        self.assertEqual(c.dialog_view()["title"], "Close the paused game and switch to Jo?")
        self.press("back")
        c.open_game(HIDDEN["id"])
        c.say("Towers updated")
        c.next_toast()
        c.go_dark("dim", 20)
        self.assertTrue(c.header_view()["unlocked"])
        c.go_dark("off", 60)
        self.assertFalse(c.unlocked)
        self.assertFalse(c.page_view() or c.discover or c.toast or c.toasts_said)
        self.reply("library", games=[HIDDEN], parental=OPEN)
        self.assertFalse(c.games)
        self.reply("parental_lock", parental=LOCKED)
        self.assertEqual(c.home_view()["browse"]["rows"][0]["status"], "Ask a parent to add games.")
        self.assertEqual(c.all_items(), [])
        c.wake("pad", "up")
        c.on_sup({"event": "state", "state": "paused", "game": "restricted",
                  "parental": dict(LOCKED, resume_locked=True)})
        c.choose_profile("jo", "avatar")
        self.assertNotIn("Towers", str(c.dialog_view()))
        self.press("back")
        self.assertFalse(c.unlocked)
        c.on_input({"event": "press", "action": "home", "sent": "resume", "slot": 0})
        self.assertFalse(c.resume_pending)
        self.locked()
        c.to_home()
        self.press("up", "right", "right")
        self.assertEqual(c.bar, "avatar")
        self.assertEqual([k for k, _ in c.pmenu_items()], ["profile", "profile"])
        self.assertFalse(c.profile_deletable())
        self.assertNotIn("Discover", str(c.home_view()))
        self.assertEqual(c.option_items(("game", SAFE["id"])), [("Game info", "info")])
        c.open_game(SAFE["id"])
        self.assertFalse(c.page_view()["qr"] or c.page_view()["subtitle"])
        self.assertEqual(c.page_view()["actions"], ["Play", "Content information"])
        c.game_action("content")
        self.assertIn("Advertising — Moderate", c.parent_view()["lines"])

    def test_approved_title_fresh_launch_after_permission_change(self):
        c = self.locked()
        c.on_sup({"event": "state", "state": "paused", "game": SAFE["id"],
                  "parental": dict(LOCKED, resume_locked=True)})
        c.choose_profile("jo", "avatar")
        self.assertEqual(c.dialog_view()["title"], "Close Orbit and switch to Jo?")
        self.press("back", "confirm")
        self.assertEqual(c.confirm["cmd"], "switch")
        self.press("confirm")
        self.assertEqual(self.sup.cmds()[-1], "quit")
        c.on_sup({"event": "state", "state": "idle", "parental": LOCKED})
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": SAFE["id"]})

    def test_bulk_stages_only_selected_releases_and_preserves_internet_on_cancel(self):
        c = self.locked()
        c.parent_action("approve")
        self.authenticate("manage")
        no_net = dict(SAFE, approved=False, default_internet=False)
        extra = dict(HIDDEN, id="github:studio/arcade/mars", title="Mars", asset_id="mars")
        self.reply("parental_games", games=[SAFE, HIDDEN, no_net, extra, DEV])
        self.assertEqual(len(c.parent_view()["rows"]), 3)
        self.assertIn("Content information unavailable", c.parent_view()["lines"])
        self.press("confirm", "x", "down", "confirm", "x", "down", "x", "start")
        self.assertIn("2 selected", c.parent_view()["title"])
        self.press("back", "back")
        self.assertNotIn("parental_approve", self.sup.cmds())
        self.assertEqual(self.sup.last("parental_end")["token"], "one-task")
        c.parent_action("approve")
        self.authenticate("manage")
        self.reply("parental_games", games=[HIDDEN, no_net, extra])
        self.press("confirm", "x", "down", "x", "confirm", "start", "confirm")
        self.assertEqual(self.sup.last("parental_approve")["games"], [
            dict(id=HIDDEN["id"], tag="v2", asset_id="towers", approved=True, internet=True),
            dict(id=SAFE["id"], tag="v1", asset_id="orbit", approved=True, internet=False)])
        self.reply("parental_approve", skipped=[SAFE["id"]])
        self.assertEqual(c.parent_view()["title"], "Skipped releases")
        self.assertEqual(len(c.parent_view()["rows"]), 1)
        self.press("back")
        c.parent_action("shared")
        self.authenticate("manage")
        self.reply("parental_games", games=[SAFE, HIDDEN])
        self.press("x", "back")
        self.assertFalse(c.review["online"])
        self.press("confirm", "confirm")
        self.assertFalse(self.sup.last("parental_approve")["games"][0]["approved"])

    def test_renewal_uses_installed_release_and_shows_prior_notes(self):
        c = self.c
        c.on_sup({"event": "parental", "parental": OPEN})
        c.on_sup({"event": "download", "id": SAFE["id"], "state": "installed",
                  "renew_approval": True, "previous_notes": SAFE["content_notes"]})
        self.reply("library", games=[dict(SAFE, approved=False, asset_id="new", content_notes=None)])
        view = c.parent_view()
        self.assertEqual(view["title"], "Renew approval")
        self.assertIn("Previously reported", view["lines"])
        self.assertIn("Advertising — Moderate", view["lines"])
        self.press("confirm")
        item = self.sup.last("parental_approve")["games"][0]
        self.assertEqual((item["asset_id"], item["internet"]), ("new", False))

    def test_keys_refresh_after_revocation_and_authorization_is_specific(self):
        c = self.locked()
        c.parent_action("keys")
        self.authenticate("keys")
        keys = [{"name": "Laptop", "fingerprint": "sha256:abc"}, {"comment": "Card", "fingerprint": "sha256:def"}]
        c.on_system({"reply_to": "devmode_keys", "ok": True, "keys": keys})
        self.assertEqual(c.parent_view()["rows"][1]["detail"], "sha256:def")
        self.press("down", "confirm", "confirm")
        self.assertEqual(self.system.last("devmode_revoke"),
                         dict(cmd="devmode_revoke", token="one-task", fingerprint="sha256:def"))
        c.on_system({"reply_to": "devmode_revoke", "ok": False, "error": "session_close_failed"})
        self.assertEqual(self.system.cmds().count("devmode_keys"), 2)
        c.on_system({"reply_to": "devmode_keys", "ok": True, "keys": keys[:1]})
        self.assertIn("active sessions", c.parent_view()["message"])
        self.assertEqual(len(c.parent_view()["rows"]), 1)
        c.keys_changed({"keys_revision": 42})
        self.assertTrue(c.review["busy"])
        self.press("home")
        c.on_system({"reply_to": "devmode_keys", "ok": True, "keys": keys})
        self.assertFalse(c.parent_view())

    def test_permissions_for_settings_beta_and_stable_updates(self):
        c = self.locked()
        c.choose_tz("Europe/Paris")
        self.authenticate("time_zone", "Europe/Paris")
        self.assertEqual(self.system.last("time_zone"), dict(cmd="time_zone", set="Europe/Paris", token="one-task"))
        c.ask_power("firmware_setup")
        self.press("left", "confirm")
        self.authenticate("power", "firmware_setup")
        self.assertEqual(self.system.last("power"), dict(cmd="power", action="firmware_setup", token="one-task"))
        c.powering = None
        c.system_update = dict(state="ready", eligible=True, channel="beta",
                               available=dict(version="2", channel="stable"), rollback_target=dict(version="1"))
        c.answer_confirm(dict(cmd="update_apply", id="2"), True)
        self.assertEqual(self.sup.last("update_apply"), dict(cmd="update_apply", version="2"))
        c.system_update["available"]["channel"] = "beta"
        c.answer_confirm(dict(cmd="update_apply", id="2"), True)
        self.authenticate("update_apply", "2")
        self.assertEqual(self.sup.last("update_apply")["token"], "one-task")
        c.answer_confirm(dict(cmd="update_rollback", id="1"), True)
        self.authenticate("update_rollback", "1")
        self.assertEqual(self.sup.last("update_rollback")["token"], "one-task")
        self.assertNotIn("one-task", repr(self.logged))

    def test_incoming_pairing_scopes_the_key_and_cancelled_requests_cannot_return(self):
        c = self.locked()
        pending = {"code": "123456", "fingerprint": "sha256:a"}
        c.on_dev_state({"pair": {"pending": pending}})
        c.dialog_focus()
        self.advance(1)
        self.press("left", "confirm")
        self.authenticate("devmode_pair", "sha256:a")
        self.assertEqual(self.system.last("devmode_pair"),
                         dict(cmd="devmode_pair", accept=True, fingerprint="sha256:a", token="one-task"))
        c.parent_action("once")
        self.authenticate("play_once")
        self.press("home")
        self.reply("parental_games", games=[HIDDEN])
        self.assertFalse(c.parent_view())
        c.parent_action("unlock")
        self.enter()
        self.press("home")
        self.assertEqual(self.sup.cmds()[-1], "parental_lock")
        self.reply("parental_unlock", parental=OPEN)
        self.assertFalse(c.unlocked)
        self.reply("parental_lock", parental=LOCKED)
        c.parent_action("unlock")
        self.enter()
        self.reply("parental_unlock", parental=OPEN)
        self.assertTrue(c.unlocked)
        self.assertFalse(c.pin)

    def test_pad_home_returns_to_library_instead_of_resuming_a_locked_game(self):
        c = self.locked()
        c.on_sup({"event": "state", "state": "paused", "game": "restricted",
                  "parental": dict(LOCKED, resume_locked=True)})
        c.open_game(SAFE["id"])
        home = dict(event="press", action="home", sent="resume", slot=0)
        c.on_input(home)
        self.assertEqual(c.screen, "home")
        self.assertFalse(c.resume_pending)
        self.assertIn("Lift restrictions", c.toasts_said[-1])
        c.on_sup({"event": "parental", "parental": dict(LOCKED, enabled=False, resume_locked=True)})
        c.on_input(home)
        self.assertIn("start it again", c.toasts_said[-1])
        self.assertNotIn("resume", self.sup.cmds())

    def test_profile_grid_only_shows_reachable_actions(self):
        c = self.locked()
        c.open_pmenu()
        self.assertEqual([r["kind"] for r in c.pmenu_view()["rows"]], ["profile", "profile"])
        self.assertEqual(len(c.pmenu_items()), len(c.pmenu_view()["rows"]))

    def test_cached_info_closes_on_expiry_denial_or_relock_during_launch(self):
        c = self.locked()
        for reason in ("exit", "library", "denied", "relock"):
            with self.subTest(reason=reason):
                self.reply("library", games=[SAFE, HIDDEN])
                c.on_sup(dict(event="state", state="paused", game=HIDDEN["id"]))
                c.open_game(HIDDEN["id"])
                self.assertTrue(c.page_rec)
                if reason == "exit":
                    c.on_sup(dict(event="state", state="idle"))
                elif reason == "library":
                    self.reply("library", games=[SAFE])
                elif reason == "denied":
                    self.reply("game", False, id=HIDDEN["id"], error="parent_required")
                else:
                    c.on_sup(dict(event="parental", parental=OPEN))
                    c.on_sup(dict(event="state", state="launching", game=HIDDEN["id"]))
                    c.on_sup(dict(event="parental", parental=LOCKED, reason="screen_off"))
                    c.on_sup(dict(event="state", state="idle"))
                self.assertEqual(c.screen, "home")
                self.assertIsNone(c.page_rec)
                self.assertIsNone(c.page)
                self.assertFalse(c.page_view())

    def test_failed_decision_restores_list_or_previous_permission(self):
        c = self.locked()
        c.parent_action("approve")
        self.authenticate("manage")
        self.reply("parental_games", games=[HIDDEN, dict(SAFE, approved=False)])
        self.assertNotIn("Review", c.parent_view()["help"])
        self.press("confirm", "start", "confirm")
        self.assertEqual(len(c.review["rows"]), 1)
        self.reply("parental_approve", False)
        self.assertEqual(len(c.review["rows"]), 2)
        self.assertNotIn("all", c.review)
        self.press("back")
        c.parent_action("shared")
        self.authenticate("manage")
        self.reply("parental_games", games=[SAFE])
        self.press("x", "confirm")
        self.reply("parental_approve", False)
        self.assertFalse(c.review["online"])
        self.assertFalse(c.review["confirming"])

    def test_setup_does_not_miss_key_changes_while_loading_or_submitting_games(self):
        c = self.locked()
        c.open_review("keys", token="setup", setup=True)
        def reply_keys(revision):
            c.on_system(dict(reply_to="devmode_keys", ok=True, keys=[], keys_revision=revision))
        reply_keys(4)
        self.press("start")
        c.keys_changed({"keys_revision": 4})
        self.assertEqual(c.review["mode"], "approve")
        c.keys_changed({"keys_revision": 5})
        self.reply("parental_games", games=[HIDDEN])
        self.assertEqual(c.review["mode"], "keys")
        reply_keys(5)
        self.press("start")
        self.reply("parental_games", games=[HIDDEN])
        self.press("confirm", "start", "confirm")
        c.keys_changed({"keys_revision": 6})
        self.reply("parental_approve", skipped=[])
        self.assertEqual(c.review["mode"], "keys")
        self.assertEqual(self.system.cmds().count("devmode_keys"), 3)

    def test_stale_update_and_expired_pairings_return_their_grants(self):
        c = self.locked()
        c.system_update = dict(state="ready", eligible=True, available=dict(version="2", channel="beta"))
        c.answer_confirm(dict(cmd="update_apply", id="2"), True)
        c.system_update["available"]["version"] = "3"
        self.authenticate("update_apply", "2")
        self.assertNotIn("update_apply", self.sup.cmds())
        self.assertEqual(self.sup.last("parental_end")["token"], "one-task")
        c.on_dev_state({"pair": {"pending": {"code": "123456", "fingerprint": "sha256:a"}}})
        c.dialog_focus()
        self.advance(1)
        self.press("left", "confirm")
        c.on_dev_state({"pair": {}})
        self.authenticate("devmode_pair", "sha256:a")
        self.assertNotIn("devmode_pair", self.system.cmds())
        self.assertEqual(self.sup.cmds().count("parental_end"), 2)
