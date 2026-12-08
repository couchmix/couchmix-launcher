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


@unittest.skipIf(qt is None, "requires PySide6")
class NativeLibrary(Base, unittest.TestCase):
    def test_registered_folder_appears_in_local_dev_and_plays_from_library(self):
        from game_fixture import Supervisor, fake_runner, stage_game

        proxy = "http://127.0.0.1:1"
        sup = Supervisor(self.tmp, runner=fake_runner(self.tmp), env={
            "https_proxy": proxy, "HTTPS_PROXY": proxy, "no_proxy": "", "NO_PROXY": "",
        })
        self.addCleanup(sup.cleanup)
        client = sup.start()
        self.sock = sup.sock
        c = self.launcher()
        self.assertTrue(self.pump(lambda: c.has_library and c.empty_library()))
        stage_game(sup.dirs["dev"], "orbit")
        result = client.call("dev_register", slug="orbit", title="Orbit")
        self.assertTrue(result["ok"], result)
        self.assertTrue(self.pump(lambda: c.known("dev:orbit")))
        rows = c.home_view()["browse"]["rows"]
        self.assertEqual(rows[-1]["title"], "Local Dev")
        self.assertEqual(rows[-1]["cards"][0]["name"], "Orbit")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.state == "running"), sup.output())
        client.call("home")
        self.assertTrue(self.pump(lambda: c.state == "paused"))
        self.assertEqual(c.paused_key(), ("game", "dev:orbit"))
        client.call("quit")
        self.assertTrue(self.pump(lambda: c.state == "idle"))
