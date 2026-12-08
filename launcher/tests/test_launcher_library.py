"""RoomGlass controller flow for installing public native releases."""

import unittest

from test_library_screens import Base, qt


@unittest.skipIf(qt is None, "requires PySide6")
class GitHubGame(Base, unittest.TestCase):
    def test_preview_install_and_updates(self):
        c = self.start(seed="design")
        gid = "github:studio/asteroids"
        c.start_search(repo=True)
        self.backend.wrap(c.type_text)("Studio/Asteroids", True)
        self.tap("start")
        self.assertTrue(self.pump(lambda: any(g["id"] == gid for g in c.search_results)))
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.page == gid and c.page_rec.get("latest_tag")))
        self.draw()
        self.assertTrue(self.item("repoQr").isVisible())
        self.assertEqual(self.item("pageSubtitle").property("text"), "studio/asteroids")
        self.assertEqual(c.page_actions(), [("Install", "download")])
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.page_rec.get("state") == "installed", timeout=10))
        self.tap_to("Check for update")
        self.tap("a")
        self.assertTrue(self.pump(lambda: ("Update", "update") in c.page_actions()))
        self.tap_to("Update")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.page_rec.get("tag") == "1.1", timeout=10))
        self.tap("b")
        self.assertEqual(c.screen, "search")
