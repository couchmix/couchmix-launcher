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

    def test_multi_executable_github_release_opens_picker_in_qml(self):
        import io
        import json
        import threading
        import zipfile
        from pathlib import Path
        from urllib.parse import parse_qs, urlsplit
        from supervisor import couchmix_supervisor
        from game_fixture import Client

        repo = "studio/multi-bin"
        gid = "github:" + repo
        api_repo = "https://api.github.com/repos/" + repo
        from runner.architecture import host_arch

        asset_name = f"multi-bin-linux-{host_arch()}.zip"
        asset_url = f"https://github.com/{repo}/releases/download/v1/{asset_name}"
        bundle = io.BytesIO()
        with zipfile.ZipFile(bundle, "w") as archive:
            for rel in ("bin/editor", "bin/game"):
                info = zipfile.ZipInfo(rel)
                info.external_attr = 0o100755 << 16
                archive.writestr(info, "#!/bin/sh\nexit 0\n")
        payload = bundle.getvalue()
        responses = {
            api_repo: {"full_name": repo, "name": "multi-bin"},
            api_repo + "/releases?per_page=20": [{
                "tag_name": "v1",
                "assets": [{"id": "v1", "name": asset_name,
                            "browser_download_url": asset_url, "size": len(payload)}],
            }],
            asset_url: payload,
        }
        other = "arm64" if host_arch() == "amd64" else "amd64"
        foreign_repo = "studio/single-arch"
        foreign_api = "https://api.github.com/repos/" + foreign_repo
        foreign_name = f"game-linux-{other}.zip"
        responses[foreign_api] = {"full_name": foreign_repo, "name": "single-arch"}
        responses[foreign_api + "/releases?per_page=20"] = [{
            "tag_name": "v1", "assets": [{"name": foreign_name, "size": 12,
                "browser_download_url": f"https://github.com/{foreign_repo}/releases/download/v1/{foreign_name}"}],
        }]

        def fake_open(request, timeout):
            url = request.full_url
            if url.startswith("https://api.github.com/search/repositories?"):
                term = parse_qs(urlsplit(url).query)["q"][0]
                data = {"items": [responses[api_repo]] if "couchmix-game" in term else []}
            else:
                if url not in responses:
                    from urllib.error import HTTPError
                    raise HTTPError(url, 404, "Not Found", {}, io.BytesIO())
                data = responses[url]
            stream = io.BytesIO(data if isinstance(data, bytes) else json.dumps(data).encode())
            stream.headers = {}
            return stream

        root = Path(self.tmp)
        args = couchmix_supervisor.arg_parser().parse_args([
            "--home", self.tmp, "--socket", str(root / "real.sock"), "--runtime-dir", self.tmp,
            "--no-scope", "--focus", "none", "--drm", "", "--hardware-profile", '{"graphics":{}}',
        ])
        sup = couchmix_supervisor.Supervisor(args)
        sup.library.store.client.open = fake_open
        self.addCleanup(sup.events.close)
        self.addCleanup(sup.library.close)

        def serve():
            try:
                sup.serve()
            finally:
                sup.library.store.close()

        thread = threading.Thread(target=serve)
        thread.start()

        def stop():
            import os
            sup.stopping = True
            sup.wake_serve()
            thread.join(5)
            os.close(sup.wake_r)
            os.close(sup.wake_w)

        self.addCleanup(stop)
        client = Client(args.socket)
        self.addCleanup(client.close)
        self.assertTrue(client.call("status")["ok"])
        self.sock = args.socket

        c = self.launcher()
        self.assertTrue(self.pump(lambda: c.has_library))
        c.open_game("github:" + foreign_repo)
        self.assertTrue(self.pump(lambda: c.page_rec.get("release_status") == "unsupported_arch"))
        self.draw()
        label = "ARM64" if other == "arm64" else "x86_64"
        self.assertEqual(self.item("pageState").property("text"), f"Available for {label} consoles only.")
        self.assertNotIn(("Install", "download"), c.page_actions())
        c.open_game(gid)
        self.assertTrue(self.pump(lambda: c.page == gid and c.page_rec.get("latest_tag") == "v1"))
        self.assertEqual(c.page_actions(), [("Install", "download")])

        # Install triggers the QML picker with subtitle and Cancel option.
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.picker_view().get("title") == "Choose launch program", timeout=10))
        self.on_screen("picker")
        self.assertEqual(self.item("pickerTitle").property("text"), "Choose launch program")
        self.assertIn("Couldn't detect", self.item("pickerSubtitle").property("text"))
        self.assertEqual([r["label"] for r in c.picker_view()["rows"]], ["bin/editor", "bin/game", "Cancel"])

        # Backing out cancels cleanly and leaves nothing installed.
        self.tap("b")
        self.assertTrue(self.pump(lambda: c.picker_view() == {} and c.page_actions() == [("Install", "download")],
                                  timeout=10))

        # Re-install and pick bin/game.
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.picker_view().get("title") == "Choose launch program", timeout=10))
        self.tap("down")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.page_rec.get("state") == "installed"
                                  and c.page_rec.get("program") == "bin/game", timeout=10))
        self.assertIn(("Change launch program", "change_program"), c.page_actions())

        # Change launch program from Game info via the QML picker.
        self.tap_to("Change launch program")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.picker_view().get("title") == "Launch program"))
        self.on_screen("picker")
        self.tap("up")
        self.tap("a")
        self.assertTrue(self.pump(lambda: c.page_rec.get("program") == "bin/editor", timeout=10))
