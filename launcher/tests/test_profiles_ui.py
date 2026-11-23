#!/usr/bin/env python3
"""Milestone 017's screens in the launcher, headless (as test_system_ui):
the avatar, the profile menu, Add and Edit profile with the keyboard and
the avatar chooser, Delete's question, Who's playing, and the question before
a switch with a game suspended, in light and dark. Against the fake
library supervisor's design seed (the mockups' games) and its profiles.

With one profile home is milestone 016's, by its mockup. Needs PySide6: in
the sim, from the repo root,

  docker run --rm -v "$PWD":/repo -w /repo/launcher m5-sim python3 -m unittest -v tests.test_profiles_ui

With COUCHMIX_SCREENS=<dir> it saves what it renders there.
"""

import os
import sys
import tempfile
import threading
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from driver import Driver, CONSOLE, qt  # noqa: E402

sys.path.insert(0, os.path.join(CONSOLE, "tests"))

if qt:
    from couchmix_launcher import osk, profiles as prof, theme

MOCKS = os.path.join(os.path.dirname(CONSOLE), "docs", "design", "shots")
SAM = {"id": "p00000001", "name": "Sam", "avatar": 7}
KIM = {"id": "p00000002", "name": "Kim", "avatar": 22}
ONE = [{"id": "default", "name": "Player 1"}]


@unittest.skipIf(qt is None, "needs PySide6 (run it in the m5-sim image)")
class Profiles(Driver, unittest.TestCase):
    CLOCK = (1480, 60, 1650, 116)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="m17ui-")
        self.sock = os.path.join(self.tmp, "sup.sock")

    def tearDown(self):
        self.assertEqual(self.qml_warnings(), [])

    def ready(self, people=None, active="default"):
        """The launcher on home (or Who's playing), the mockups' library in,
        and the profiles the fake was given before it started."""
        import fake_library_supervisor as fls
        self.fake = fls.Fake(types.SimpleNamespace(socket=self.sock, carts=None, seed="design", play_seconds=600,
                                                   launch_seconds=0.2))
        if people:
            self.fake.handle({"cmd": "fake", "op": "profiles", "profiles": people, "active": active})
        threading.Thread(target=self.fake.serve, daemon=True).start()
        for _ in range(100):
            if os.path.exists(self.sock):
                break
            time.sleep(0.02)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.has_profiles and la.look() == "content",
                                  timeout=10))
        self.backend.wrap(self.no_toasts)()
        return la

    def no_toasts(self):
        self.la.toast_queue.clear()
        self.la.toast = None

    def both(self, name, then=None):
        self.backend.wrap(self.no_toasts)()
        for mode in ("light", "dark"):
            self.look(mode)
            self.shot(f"{name}-{mode}")
            if then:
                then(mode)
        self.look("light")

    def on_screen(self, name):
        self.draw()
        w, h = self.view.width(), self.view.height()
        for it, (left, top, right, bottom) in self.drawn(self.item(name)):
            self.assertTrue(left >= 0 and top >= 0 and right <= w and bottom <= h,
                            f"{name}: {it.objectName() or type(it).__name__} at {(left, top, right, bottom)}")

    def clear_of_hints(self, name):
        self.on_screen(name)
        hints = self.box(self.item("hints"))
        for it, (left, top, right, bottom) in self.drawn(self.item(name)):
            self.assertFalse(left < hints[2] and right > hints[0] and top < hints[3] and bottom > hints[1],
                             f"{name}: {it.objectName() or type(it).__name__} is under the hints")

    def readable(self, name, fill_of):
        """Every word in item name holds 4.5:1 against what's under it
        (fill_of(item, fill above) says, or the ground)."""
        t = self.backend.views["theme"]
        seen = []

        def walk(it, fill):
            fill = fill_of(it, fill)
            if not it.isVisible():
                return
            if it.inherits("QQuickText") and it.property("text"):
                c = it.property("color").name()
                seen.append(it.property("text"))
                self.assertGreaterEqual(theme.contrast(c, fill or t["ground"]), 4.5,
                                        f"{it.property('text')!r}: {c} on {fill or t['ground']}")
            for child in it.childItems():
                walk(child, fill)
        walk(self.item(name), None)
        self.assertTrue(seen, name)

    def type_name(self, name):
        """On the pad, key by key, as test_console_profiles does."""
        f = self.la.pform
        for ch in name:
            want = ch.lower()
            target = next(k for row in osk.NAMES for k in row if not k.action and k.label == want)
            if ch.isalpha() and ch.isupper() != f.kb.shift:
                self.tap("y")
            for _ in range(12):
                if f.area == "keys" and f.kb.focused() is target:
                    break
                r = next(i for i, row in enumerate(osk.NAMES) if target in row)
                if f.area != "keys" or f.kb.row < r:
                    self.tap("down")
                elif f.kb.row > r:
                    self.tap("up")
                else:
                    self.tap("right" if f.kb.focused().col < target.col else "left")
            self.tap("a")

    # ── one profile: milestone 016's home ──
    def test_one_profile_is_home_as_before(self):
        la = self.ready()
        self.assertEqual((la.screen, la.whos, la.profile), ("home", None, "default"))
        self.assertEqual(self.item("headerAvatar").property("art"), prof.AVATARS[self.fake.profiles[0]["avatar"]])
        img = self.draw()
        share = self.differs(img, os.path.join(MOCKS, "G-Home-light.png"), skip=(self.CLOCK, (1630, 50, 1730, 126)))
        self.assertLess(share, 0.01, f"{share:.2%} of home differs from its mockup, the avatar aside")
        self.assertEqual(self.backend.views["hints"], [["≡", "Options"], ["A", "Start"]])

    # ── the menu, Add, Edit, Delete ──
    def test_menu_add_edit_and_delete(self):
        la = self.ready()
        self.tap("up")
        self.tap("a")
        self.assertEqual([r["label"] for r in self.backend.views["pmenu"]["rows"]],
                         ["Player 1", "Add profile", "Edit profile"])

        def menu_fill(it, fill):
            t = self.backend.views["theme"]
            if it.objectName() == "profileMenu":
                return t["ground"]
            if it.objectName() == "profileRow" and it.property("focused"):
                return t["raised2"]
            return fill
        self.both("profile-menu", lambda m: (self.on_screen("profileMenu"),
                                             self.readable("profileMenu", menu_fill)))
        self.tap("down")
        self.tap("a")  # Add profile
        self.assertEqual(la.screen, "profile")
        self.assertEqual(self.backend.views["pform"]["title"], "Add profile")
        self.both("profile-add", lambda m: self.clear_of_hints("profileKeys"))
        original_art = self.item("headerAvatar").property("art")
        self.type_name("Sam")
        while la.pform.area != "avatar":
            self.tap("up")
        self.tap("a")
        self.assertEqual(la.pform.area, "avatars")
        self.tap("left", 7)
        self.tap("up", 3)
        self.tap("down", 2)
        self.tap("right", 3)
        self.both("avatar-picker", lambda _: self.clear_of_hints("avatarGrid"))
        self.assertFalse(any(it.inherits("QQuickText") for it, _ in self.drawn(self.item("avatarGrid"))))
        self.tap("a")
        self.assertEqual(self.item("profilePreview").property("art"), "Robot")
        self.tap("a")
        self.tap("right")
        self.tap("b")
        self.assertEqual(self.item("profilePreview").property("art"), "Robot")
        self.both("profile-add-typed", lambda m: (self.clear_of_hints("profileKeys"),
                                                  self.on_screen("profileActions")))
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.profile and la.profile != "default" and la.screen == "home"))
        self.assertEqual((self.fake.active, self.item("headerAvatar").property("art")), (la.profile, "Robot"))
        self.assertNotIn("fill", self.backend.views["header"])
        self.assertIsNone(la.whos, "nobody asked who's playing")
        # Sam's home: nothing played yet, so not Player 1's order.
        self.assertTrue(self.pump(lambda: not any(g.get("last_played") for g in la.games)))
        self.tap("up")
        self.tap("a")
        self.both("profile-menu-two")
        self.tap("down", 3)
        self.tap("a")  # Edit profile: Sam's
        v = self.backend.views["pform"]
        self.assertEqual((v["title"], v["text"], v["deletable"]), ("Edit profile", "Sam", True))
        while la.pform.area != "avatar":
            self.tap("up")
        self.tap("right")
        self.assertEqual(la.pform.area, "delete")
        self.both("profile-edit", lambda m: (self.on_screen("profileActions"), self.clear_of_hints("profileKeys")))
        self.tap("a")
        d = self.backend.views["dialog"]
        self.assertEqual((d["title"], d["focus"]), ("Delete Sam and Sam's saves?", "no"))
        self.both("dialog-delete-profile")
        self.tap("a")  # Cancel
        self.assertEqual((la.screen, len(self.fake.profiles)), ("profile", 2))
        self.tap("a")
        self.tap("left")
        self.tap("a")  # Delete
        self.assertTrue(self.pump(lambda: len(self.fake.profiles) == 1 and la.screen == "home"))
        self.assertEqual((la.profile, self.item("headerAvatar").property("art")), ("default", original_art))

    # ── Who's playing ──
    def test_whos_playing_at_boot(self):
        la = self.ready(ONE + [SAM, KIM], active=SAM["id"])
        self.assertEqual(la.screen, "whos")
        v = self.backend.views["whos"]
        self.assertEqual(([p["name"] for p in v["profiles"]], v["focus"]), (["Player 1", "Sam", "Kim"], 1))
        self.assertEqual(self.backend.views["hints"], [["A", "Select"]])
        self.assertFalse(self.item("avatar").isVisible(), "no avatar in the top bar: nobody's playing yet")
        self.both("whos-playing", lambda m: (self.clear_of_hints("whosRow"),
                                             self.readable("whosRow", lambda it, fill: fill)))
        self.tap("b")
        self.assertEqual(la.screen, "whos")
        self.tap("right")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.profile == KIM["id"] and la.screen == "home"))
        self.assertEqual(self.item("headerAvatar").property("art"), "Wizard")

    def test_focus_outline_follows_the_avatar_art(self):
        from PySide6.QtGui import QColor, QImage

        self.ready(ONE + [SAM], active=SAM["id"])
        self.look("light")
        frame = self.draw()
        art = next(it for it, _ in self.drawn(self.item("whosRow"))
                   if it.objectName() == "avatarArt" and it.parentItem().property("highlighted"))
        source = QImage(os.path.join(HERE, "../assets/avatars/otter.png"))
        left, top, right, bottom = self.box(art)
        ring = QColor(self.backend.views["theme"]["ring"]).getRgb()[:3]

        # The otter narrows below its whiskers and widens at its shoulder.
        # At both heights the accent should sit immediately outside the painted edge.
        for fraction in (0.58, 0.72):
            source_y = int(fraction * source.height())
            edge = max(x for x in range(source.width()) if source.pixelColor(x, source_y).alpha() > 128)
            x = round(left + (edge + 1) * (right - left) / source.width())
            y = round(top + fraction * (bottom - top))
            samples = [frame.pixelColor(x + dx, y).getRgb()[:3] for dx in range(7)]
            self.assertTrue(any(max(abs(a - b) for a, b in zip(rgb, ring)) <= 10 for rgb in samples),
                            f"Missing focus outline at the avatar edge near {(x, y)}")

        # Only the whisker tips occupy this part of the otter's 192px artwork.
        # Stroking each hair turns the gaps between them into a solid accent.
        for sy in range(30, 60):
            for sx in range(176, 190):
                x = round(left + sx * (right - left) / source.width())
                y = round(top + sy * (bottom - top) / source.height())
                rgb = frame.pixelColor(x, y).getRgb()[:3]
                self.assertGreater(max(abs(a - b) for a, b in zip(rgb, ring)), 10,
                                   f"Focus outline on the whisker tips at {(x, y)}")

    def test_focus_stroke_is_solid_for_every_avatar(self):
        from PySide6.QtCore import QSize
        from PySide6.QtGui import QImage
        from couchmix_launcher.avatar_outline import AvatarOutlines

        provider = AvatarOutlines()
        for avatar in prof.AVATARS:
            with self.subTest(avatar=avatar):
                image = provider.requestImage(f"{avatar}/5/f06216", QSize(), QSize())
                rgba = image.convertToFormat(QImage.Format_RGBA8888)
                self.assertEqual(set(bytes(rgba.constBits())[3::4]), {0, 255})

    def test_eight_fit(self):
        people = ONE + [{"id": f"p{i}", "name": n}
                        for i, n in enumerate(["Sam", "Kim", "Alexandra-Maria", "Jo", "Ravi", "Ana", "Lee"], 1)]
        la = self.ready(people)
        self.assertEqual(la.screen, "whos")
        self.both("whos-playing-eight", lambda m: self.on_screen("whosRow"))
        self.tap("a")
        self.tap("up")
        self.tap("a")
        menu = self.item("profileMenu")
        self.assertTrue(menu.isVisible())
        self.assertEqual(len(la.pmenu_view()["rows"]), 9)
        self.assertLess(self.box(menu)[3], self.box(self.item("hints"))[1])
        self.clear_of_hints("profileMenu")

    def test_a_switch_with_a_game_suspended_asks(self):
        la = self.ready(ONE + [SAM])
        self.tap("a")  # Who's playing: Player 1
        self.assertEqual(la.screen, "home")
        self.tap("a")  # the first game starts
        self.assertTrue(self.pump(lambda: la.state == "running", timeout=5))
        self.tap("home")
        self.assertTrue(self.pump(lambda: la.state == "paused" and la.look() == "content"))
        self.tap("up")
        self.tap("a")
        self.tap("down")
        self.tap("a")  # Sam
        d = self.backend.views["dialog"]
        self.assertEqual((d["title"], d["yes"], d["focus"]), ("Close Breakout and switch to Sam?", "Close and switch",
                                                              "yes"))
        self.both("dialog-profile-switch")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.profile == SAM["id"] and la.state == "idle" and la.screen == "home",
                                  timeout=5))


if __name__ == "__main__":
    unittest.main()
