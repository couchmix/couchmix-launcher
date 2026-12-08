"""Publish with a simulated GitHub release store; serve through the console's HTTP reader."""
import contextlib
import hashlib
import http.server
import io
import json
import os
import shutil
import subprocess
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.request
import zipfile

from test_tool import TOOL, load_tool, make_tree, png_bytes

sys.path.insert(0, str(Path(TOOL).parent))
import distribution


class GitHub:
    """Emulate the gh commands used by publish; never replace an uploaded asset."""
    def __init__(self):
        self.releases = {}
        self.refs = {}
        self.latest = None
        self.interrupt = False

    def gh(self, command, verb, *args, missing_ok=False):
        if (command, verb) == ("repo", "view"):
            return "example/game"
        if command == "api":
            if "/git/ref/" in verb:
                ref = "refs/" + verb.split("/git/ref/")[1]
                sha = self.refs.get(ref)
                return json.dumps({"object": {"type": "tag", "sha": sha}}) if sha else None
            if verb == "--method" and args[0] == "PATCH":
                release_id = int(args[1].rsplit("/", 1)[1])
                new_tag = args[3].split("=", 1)[1]
                assert args[4:] == ("-F", "draft=false", "-f", "make_latest=true")
                if new_tag in self.releases and not self.releases[new_tag]["isDraft"]:
                    raise ValueError("release tag already exists")
                record = next(r for r in self.releases.values() if r["databaseId"] == release_id)
                assert record["isDraft"]
                del self.releases[record["tagName"]]
                self.releases[new_tag] = record
                record.update(tagName=new_tag, isDraft=False)
                self.refs.setdefault("refs/tags/" + new_tag, "commit")
                self.latest = new_tag
                return ""
            raise AssertionError((verb, args))
        assert command == "release"
        repo_idx = args.index("-R")
        assert args[repo_idx + 1] == "example/game"
        tag = args[0] if repo_idx else self.latest
        if verb == "view":
            if tag not in self.releases:
                assert missing_ok
                return None
            record = self.releases[tag]
            assets = [{"name": name, "digest": "sha256:" + hashlib.sha256(body).hexdigest()}
                      for name, body in record["assets"].items()]
            return json.dumps({**record, "assets": assets})
        if verb == "create":
            assert "--draft" in args and tag not in self.releases
            self.releases[tag] = {"tagName": tag, "databaseId": len(self.releases) + 1, "name": args[args.index("--title") + 1], "isDraft": True, "body": args[args.index("--notes") + 1], "assets": {}}
        elif verb == "upload":
            record = self.releases[tag]
            assert record["isDraft"] and "--clobber" not in args
            for arg in args[repo_idx + 2:]:
                path = Path(arg)
                assert path.name not in record["assets"]
                record["assets"][path.name] = path.read_bytes()
                if self.interrupt:
                    self.interrupt = False
                    raise ValueError("upload interrupted")
        elif verb == "download":
            name = args[args.index("--pattern") + 1]
            (Path(args[args.index("--dir") + 1]) / name).write_bytes(self.releases[tag]["assets"][name])
        else:
            raise AssertionError(verb)
        return ""


class Distribution(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        state = patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")})
        state.start()
        self.addCleanup(state.stop)
        self.cli = load_tool()
        self.cli.runner_modules()
        self.tree = self.root / "build/cart"
        self.cover = png_bytes()
        self.obj = {
            "couchmix": 1, "id": "com.example.game", "name": "Game", "exec": ["bin/game"], "release": 1,
            "cover": "cover.png",
        }
        make_tree(self.tree, manifest=self.obj, files=[("cover.png", self.cover)])
        (self.root / "manifest.json").write_text(json.dumps(self.obj))
        (self.root / "couchmix-dev.json").write_text(json.dumps({"cart": "build/cart", "name": "game"}))
        self.project = self.cli.find_project(self.root)
        self.publishing = SimpleNamespace(command="publish", repo=None)

    def test_publish_freezes_release_while_dev_waits_for_the_same_cart(self):
        remote = GitHub()
        dev_project = self.cli.find_project(self.root)
        profile = self.tree / "profile"
        blocked = threading.Event()
        staged = distribution._stage
        thread = threading.Thread(target=lambda: dev_project.build(profile="dev", tick=blocked.set))
        def build(project, bundle_from, tick, build_profile):
            profile.write_text(build_profile)
            return True, "", 0
        def stage(*args):
            thread.start()
            self.assertTrue(blocked.wait(2), "concurrent dev build bypassed release staging")
            staged(*args)
        with patch.object(self.cli.Project, "_build", build), patch.object(distribution, "_stage", stage), \
                patch.object(distribution, "_gh", remote.gh):
            self.assertEqual(self.publish(), 0)
            thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(profile.read_text(), "dev")
        candidate = remote.releases[remote.latest]["assets"]["game-r2.cmx"]
        with zipfile.ZipFile(io.BytesIO(candidate)) as archive:
            self.assertEqual(archive.read("profile"), b"release")
            self.assertEqual(json.loads(archive.read("manifest.json"))["release"], 2)

    def test_live_http_catalog_cart_cover_and_private_address_policy(self):
        from library import catalog, fetch
        from runner import manifest
        self.obj["cover"] = "./%63over.png?revision=2"
        (self.tree / "manifest.json").write_text(json.dumps(self.obj))
        captured = io.StringIO()
        ready = threading.Event()
        servers = []
        class Server(http.server.ThreadingHTTPServer):
            def serve_forever(self):
                servers.append(self)
                ready.set()
                super().serve_forever(poll_interval=0.02)

        args = SimpleNamespace(command="serve", bind="127.0.0.1", port=0)
        with patch.object(distribution.http.server, "ThreadingHTTPServer", Server), contextlib.redirect_stdout(captured):
            thread = threading.Thread(target=distribution.run, args=(args, self.project), daemon=True)
            thread.start()
            self.assertTrue(ready.wait(10))
            server = servers[0]
            try:
                base = f"http://127.0.0.1:{server.server_port}/"
                self.assertIn(base + "catalog.json", captured.getvalue())
                self.assertIn(distribution._qr(base + "catalog.json"), captured.getvalue())
                with self.assertRaises(fetch.Fail):
                    catalog.fetch_catalog(base + "catalog.json")
                listing, _ = catalog.fetch_catalog(base + "catalog.json", allow_private=True)
                self.assertEqual(listing["games"][0]["manifest"], base + "game.cmx.json")
                def get(url):
                    with urllib.request.urlopen(url, timeout=2) as response:
                        return response.read()
                raw = get(base + "game.cmx.json")
                body = json.loads(raw)
                manifest.parse_remote(raw, base + "game.cmx.json", allow_http=True)
                self.assertEqual(get(base + body["cover"]), self.cover)
                payload = get(base + body["cart"]["url"])
                self.assertEqual(hashlib.sha256(payload).hexdigest(), body["cart"]["sha256"])
                with zipfile.ZipFile(io.BytesIO(payload)) as z:
                    self.assertEqual(z.namelist(), ["manifest.json", "cover.png", "bin/game"])
                    self.assertEqual(z.getinfo("bin/game").compress_type, zipfile.ZIP_DEFLATED)
                with self.assertRaises(urllib.error.HTTPError):
                    get(base + "couchmix-dev.json")
            finally:
                server.shutdown()
                thread.join(2)
        self.assertFalse(thread.is_alive())

    def test_publish_relative_asset_urls_and_prepacked_cover(self):
        from runner import pack
        artwork = self.tree / "Front Cover.png"
        (self.tree / "cover.png").rename(artwork)
        self.obj["cover"] = "./Front%20Cover.png?revision=2"
        (self.tree / "manifest.json").write_text(json.dumps(self.obj))
        archive = self.root / "previous.cmx"
        pack.pack(str(self.tree), str(archive))
        self.assertEqual((self.root / artwork.name).read_bytes(), self.cover)
        ext, upload = self.cli._local_cover_for_cart(str(archive), str(archive) + ".json")
        self.assertEqual(ext, ".png")
        self.assertTrue(Path(upload).samefile(self.root / artwork.name))
        with zipfile.ZipFile(archive) as packed:
            self.assertEqual(packed.namelist(), ["manifest.json", "cover.png", "bin/game"])
        (self.root / "couchmix-dev.json").write_text(json.dumps({"cart": archive.name, "name": "game"}))
        remote = GitHub()
        with patch.object(distribution, "_gh", remote.gh):
            self.assertEqual(self.publish(self.cli.find_project(self.root)), 0)
        assets = remote.releases[remote.latest]["assets"]
        self.assertEqual(assets["game-r2-cover.png"], self.cover)

    def test_publish_from_a_standalone_cart(self):
        from runner import pack
        path = self.root / "input.cmx"
        pack.pack(str(self.tree), str(path))
        Path(str(path) + ".json").unlink()
        (self.root / "cover.png").unlink()
        (self.root / "couchmix-dev.json").write_text(json.dumps({"cart": path.name, "name": "game"}))
        remote = GitHub()
        with patch.object(distribution, "_gh", remote.gh):
            self.assertEqual(self.publish(self.cli.find_project(self.root)), 0)
        assets = remote.releases[remote.latest]["assets"]
        self.assertEqual(assets["game-r2-cover.png"], self.cover)
        with zipfile.ZipFile(io.BytesIO(assets["game-r2.cmx"])) as archive:
            self.assertEqual(json.loads(archive.read("manifest.json"))["release"], 2)

    def test_publish_advances_past_previous_standalone_release(self):
        from runner import pack
        path = self.tree / "manifest.json"
        path.write_text(json.dumps({**self.obj, "release": 5}))
        standalone = self.root / "game.cmx"
        pack.pack(str(self.tree), str(standalone))
        del self.obj["release"]
        path.write_text(json.dumps(self.obj))
        remote = GitHub()
        remote.latest = "first"
        remote.releases["first"] = {
            "tagName": "first", "databaseId": 17, "isDraft": False, "body": "",
            "assets": {"game.cmx": standalone.read_bytes()},
        }
        with patch.object(distribution, "_gh", remote.gh):
            self.assertEqual(self.publish(), 0)
        assets = remote.releases[remote.latest]["assets"]
        self.assertEqual(json.loads(assets["game.cmx.json"])["release"], 6)
        self.assertIn("game-r6.cmx", assets)

    def test_local_asset_urls_stay_inside_the_project(self):
        for ref in ("./%2e%2e/other.png", "./art/%5Cother.png", "./D%3A/cover.png",
                    "art/%2F/cover.png", "/cover.png", "//host/cover.png"):
            with self.subTest(ref=ref), self.assertRaisesRegex(ValueError, "local asset path"):
                distribution._asset(ref, [self.tree])

    def test_partial_upload_resumes_and_keeps_stable_identity(self):
        remote = GitHub()
        remote.interrupt = True
        with patch.object(distribution, "_gh", remote.gh):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(distribution.run(self.publishing, self.project), 1)
            self.assertIsNone(remote.latest)
            self.assertEqual(json.loads((self.root / "manifest.json").read_bytes()), self.obj)
            with contextlib.redirect_stdout(io.StringIO()) as printed:
                self.assertEqual(distribution.run(self.publishing, self.project), 0)
            self.assertEqual(printed.getvalue().strip(), "example/game")
            first_tag = remote.latest
            self.assertEqual(remote.releases[first_tag]["name"], "game-r2")
            assets = remote.releases[remote.latest]["assets"]
            stable = "game.cmx.json"
            old = json.loads(assets[stable])
            self.assertEqual(old["release"], 2)
            for url in [old["cart"]["url"], old["cover"]]:
                self.assertTrue(url.startswith(f"https://github.com/example/game/releases/download/{first_tag}/"))
                self.assertIn(url.rsplit("/", 1)[1], assets)
            self.assertEqual(json.loads(assets["catalog.json"])["games"], [{"manifest": stable}])
            snapshot = dict(assets)
            for m in (self.root / "manifest.json", self.tree / "manifest.json"):
                self.assertEqual(json.loads(m.read_bytes())["release"], 2)
            self.assertEqual(distribution.run(self.publishing, self.project), 0)
            self.assertEqual(remote.releases[remote.latest]["name"], "game-r3")
            self.assertEqual(remote.releases[first_tag]["assets"], snapshot)
            self.assertIn(stable, remote.releases[remote.latest]["assets"])

    def test_retry_after_github_reserves_an_empty_asset_on_upload_failure(self):
        remote = GitHub()
        failed = False
        deleted = []
        api = "repos/example/game/releases/assets/79"
        name = "game-r2.cmx"

        def interrupted(command, verb, *args, **kwargs):
            nonlocal failed
            if command == "release" and verb == "upload" and not failed:
                failed = True
                files = remote.releases[args[0]]["assets"]
                files["catalog.json"] = Path(args[args.index("-R") + 2]).read_bytes()
                files[name] = b""
                raise ValueError("HTTP 502: upload failed")
            if command == "api" and verb == "--method" and args[0] == "DELETE":
                self.assertEqual(args, ("DELETE", api))
                draft, = remote.releases.values()
                self.assertTrue(draft["isDraft"])
                self.assertEqual(draft["assets"].pop(name), b"")
                deleted.append(name)
                return ""
            result = remote.gh(command, verb, *args, **kwargs)
            if command == "release" and verb == "view" and result:
                record = json.loads(result)
                for item in record["assets"]:
                    if item["name"] == name and not deleted:
                        item.update(state="starter", size=0, apiUrl="https://api.github.com/" + api,
                                    digest=None)
                return json.dumps(record)
            return result

        with patch.object(distribution, "_gh", interrupted):
            self.assertEqual(self.publish(), 1)
            self.assertIsNone(remote.latest)
            self.assertEqual(self.publish(), 0)
        self.assertEqual(deleted, [name])
        files = remote.releases[remote.latest]["assets"]
        sidecar = json.loads(files["game.cmx.json"])
        self.assertEqual(hashlib.sha256(files[name]).hexdigest(), sidecar["cart"]["sha256"])

    def test_placeholder_recovery_requires_the_owned_draft_and_exact_asset(self):
        name = "game.cmx"
        hashes = {name: "sha256:" + "a" * 64}
        asset = {"name": name, "state": "starter", "size": 0,
                 "apiUrl": "https://api.github.com/repos/example/game/releases/assets/42"}
        for draft, recovery, changes in [
                (False, True, {}), (True, False, {}), (True, True, {"size": 42}),
                (True, True, {"name": "unexpected.cmx"}),
                (True, True, {"apiUrl": asset["apiUrl"].replace("/game/", "/elsewhere/")}),
                (True, True, {"state": "uploaded", "digest": "sha256:" + "b" * 64})]:
            with self.subTest(changes=changes, draft=draft, recovery=recovery), patch.object(distribution, "_gh") as gh:
                with self.assertRaises(ValueError):
                    distribution._verified_assets("example/game", {"isDraft": draft, "assets": [dict(asset, **changes)]},
                                                  hashes, recover=recovery)
                gh.assert_not_called()

    def second_project(self):
        root = self.root / "other"
        shutil.copytree(self.tree, root / "cart")
        (root / "couchmix-dev.json").write_text(json.dumps({"cart": "cart", "name": "other"}))
        (root / "manifest.json").write_text(json.dumps(self.obj))
        return self.cli.find_project(root)

    def publish(self, project=None):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return distribution.run(self.publishing, project or self.project)

    def test_independent_checkouts_merge_remote_catalog_and_stable_manifests(self):
        second = self.second_project()
        remote = GitHub()
        absolute = "https://github.com/Example/Game/releases/latest/download/game.cmx.json"
        catalog = self.root / "catalog.json"
        catalog.write_text(json.dumps({"couchmix_catalog": 1, "name": "Arcade", "games": [
            {"manifest": absolute, "note": "original"}, {"manifest": "https://external.test/a.cmx.json"}]}))
        with patch.object(distribution, "_gh", remote.gh):
            self.assertEqual(self.publish(), 0)
            self.assertEqual(self.publish(second), 0)
            middle = remote.releases[remote.latest]["assets"]
            prior_other = json.loads(middle["other.cmx.json"])
            self.assertIn("game.cmx.json", middle)
            # Game's stale catalog has a different spelling for the same entry.
            local = json.loads(catalog.read_bytes())
            local["games"][0] = {"manifest": "./game.cmx", "note": "stale"}
            catalog.write_text(json.dumps(local))
            self.assertEqual(self.publish(), 0)
            final = remote.releases[remote.latest]["assets"]
            current = json.loads(final["catalog.json"])
            self.assertEqual(current["games"], [{"manifest": absolute, "note": "original"},
                {"manifest": "https://external.test/a.cmx.json"}, {"manifest": "other.cmx.json"}])
            self.assertEqual(json.loads(catalog.read_bytes()), current)
            self.assertEqual(json.loads(final["other.cmx.json"]), prior_other)
            self.assertEqual(json.loads(final["game.cmx.json"])["release"], 3)
            self.assertEqual(json.loads(final["other.cmx.json"])["release"], 2)

    def test_next_catalog_keeps_a_standalone_cart_link_working(self):
        from runner import pack
        standalone = self.root / "solo.cmx"
        pack.pack(str(self.tree), str(standalone))
        entry = {"manifest": "solo.cmx"}
        remote = GitHub()
        remote.latest = "first"
        remote.releases["first"] = {
            "tagName": "first", "databaseId": 17, "isDraft": False, "body": "",
            "assets": {"solo.cmx": standalone.read_bytes(), "catalog.json": json.dumps(
                {"couchmix_catalog": 1, "name": "Shelf", "games": [entry]}).encode()},
        }
        with patch.object(distribution, "_gh", remote.gh):
            self.assertEqual(self.publish(), 0)
        assets = remote.releases[remote.latest]["assets"]
        self.assertIn(entry, json.loads(assets["catalog.json"])["games"])
        self.assertEqual(assets["solo.cmx"], standalone.read_bytes())

    def test_invalid_catalog_cannot_become_the_repository_latest_release(self):
        remote = GitHub()
        local = self.root / "catalog.json"
        with patch.object(distribution, "_gh", remote.gh):
            self.assertEqual(self.publish(), 0)
            first = remote.latest
            original = json.loads(local.read_bytes())
            for kind, entry in [
                    ("overlong URL", {"manifest": "https://games.example/" + "a" * 4096 + ".cmx.json"}),
                    ("oversize catalog", {"manifest": "https://example.com/extra.cmx.json", "note": "x" * (4 << 20)})]:
                with self.subTest(kind=kind):
                    local.write_text(json.dumps(dict(original, games=[entry])), encoding="utf-8")
                    self.assertEqual(self.publish(), 1)
                    self.assertEqual(remote.latest, first)
                    self.assertEqual(len(remote.refs), 1)
            local.write_text(json.dumps(original), encoding="utf-8")
            (self.tree / "new-level").write_bytes(b"updated after failed catalog validation")
            self.assertEqual(self.publish(), 0)
            self.assertNotEqual(remote.latest, first)
            assets = remote.releases[remote.latest]["assets"]
            with zipfile.ZipFile(io.BytesIO(assets["game-r3.cmx"])) as cart:
                self.assertEqual(cart.read("new-level"), b"updated after failed catalog validation")

    def test_retry_rebuilds_changed_sources_and_finalizes_after_later_publish(self):
        remote = GitHub()
        second = self.second_project()
        remote.interrupt = True
        with patch.object(distribution, "_gh", remote.gh):
            self.assertEqual(self.publish(), 1)
            (self.tree / "new-generated-by-build").write_bytes(b"different file")
            with patch.object(distribution, "_save_bytes", side_effect=OSError("interrupted before local commit")):
                self.assertEqual(self.publish(), 1)
            first = remote.latest
            self.assertEqual(self.publish(second), 0)
            second_tag = remote.latest
            with patch.object(self.project, "build", side_effect=AssertionError("rebuilt a completed publish")):
                self.assertEqual(self.publish(), 0)
            self.assertEqual(remote.latest, second_tag)
            self.assertEqual(sum(not r["isDraft"] for r in remote.releases.values()), 2)
            assets = remote.releases[first]["assets"]
            with zipfile.ZipFile(io.BytesIO(assets["game-r2.cmx"])) as cart:
                self.assertIn("new-generated-by-build", cart.namelist())
            self.assertEqual(json.loads((self.root / "catalog.json").read_bytes()),
                             json.loads(remote.releases[second_tag]["assets"]["catalog.json"]))
            # Fresh stale checkouts always advance beyond the current release.
            for path in (self.tree / "manifest.json", self.root / "manifest.json"):
                path.write_text(json.dumps(self.obj))
            self.assertEqual(self.publish(), 0)
            self.assertEqual(remote.releases[remote.latest]["name"], "game-r3")

    def test_abandoned_partial_draft_does_not_block_other_checkouts(self):
        remote = GitHub()
        second = self.second_project()
        remote.interrupt = True
        with patch.object(distribution, "_gh", remote.gh):
            self.assertEqual(self.publish(), 1)
            abandoned, = remote.releases
            partial = dict(remote.releases[abandoned]["assets"])
            self.assertEqual(self.publish(second), 0)
            self.assertEqual(remote.releases[abandoned]["assets"], partial)
            self.assertTrue(remote.releases[abandoned]["isDraft"])
            self.assertEqual(self.publish(), 0)
            final = remote.releases[remote.latest]["assets"]
            self.assertEqual([e["manifest"] for e in json.loads(final["catalog.json"])["games"]],
                             ["other.cmx.json", "game.cmx.json"])
            self.assertIn("other.cmx.json", final)

    def test_existing_generation_ref_prevents_publication(self):
        remote = GitHub()
        remote.refs["refs/tags/couchmix-catalog-initial"] = "unrelated tag"
        with patch.object(distribution, "_gh", remote.gh):
            self.assertEqual(self.publish(), 1)
            self.assertIsNone(remote.latest)

    def test_atomic_release_race_retries_against_winner(self):
        remote = GitHub()
        second = self.second_project()
        competing = [True]
        def race(command, verb, *args, **kwargs):
            if command == "api" and verb == "--method" and args[0] == "PATCH" and competing:
                competing.pop()
                self.assertEqual(self.publish(second), 0)
            return remote.gh(command, verb, *args, **kwargs)
        with patch.object(distribution, "_gh", race):
            self.assertEqual(self.publish(), 1)
            self.assertEqual(remote.releases[remote.latest]["name"], "other-r2")
            self.assertEqual(self.publish(), 0)
            assets = remote.releases[remote.latest]["assets"]
            self.assertIn("game.cmx.json", assets)
            self.assertIn("other.cmx.json", assets)
            self.assertEqual(len(remote.refs), 2)

    def test_change_to_latest_during_upload_aborts_before_promotion(self):
        remote = GitHub()
        def race(command, verb, *args, **kwargs):
            result = remote.gh(command, verb, *args, **kwargs)
            if verb == "upload" and remote.latest is None:
                remote.releases["external"] = {"tagName": "external", "databaseId": 37, "isDraft": False,
                    "body": "external publish", "assets": {"catalog.json": json.dumps({
                        "couchmix_catalog": 1, "name": "Games", "games": [
                        {"manifest": "https://independent.test/game.cmx.json"}]}).encode()}}
                remote.latest = "external"
            return result
        with patch.object(distribution, "_gh", race):
            self.assertEqual(self.publish(), 1)
            self.assertEqual(remote.latest, "external")
            self.assertEqual(json.loads((self.root / "manifest.json").read_bytes()), self.obj)
            self.assertEqual(self.publish(), 0)
            latest = remote.releases[remote.latest]["assets"]
            self.assertEqual(json.loads(latest["catalog.json"])["games"][0]["manifest"],
                             "https://independent.test/game.cmx.json")

    def test_windows_local_exec_and_cover_paths(self):
        obj = json.loads(json.dumps(self.obj))
        obj["exec"][0] = r"bin\game"
        obj["cover"] = r"art\cover.png"
        (self.tree / "art").mkdir()
        (self.tree / "cover.png").rename(self.tree / "art/cover.png")
        for path in (self.root / "manifest.json", self.tree / "manifest.json"):
            path.write_text(json.dumps(obj))
        app = self.root / "couchmix.pyz"
        subprocess.run([sys.executable, Path(TOOL).parent / "build-zipapp.py", "-o", app], check=True)
        cart = self.root / "dist/game.cmx"
        cart.parent.mkdir()
        subprocess.run([sys.executable, "-I", app, "pack", self.tree, "-o", cart], cwd=self.root,
                       check=True, capture_output=True)
        packed = json.loads((cart.parent / (cart.name + ".json")).read_bytes())
        self.assertEqual(packed["exec"], ["bin/game"])
        remote = GitHub()
        with patch.object(distribution, "_gh", remote.gh):
            self.assertEqual(self.publish(), 0)
        published = remote.releases[remote.latest]["assets"]
        self.assertEqual(json.loads(published["game.cmx.json"])["exec"], ["bin/game"])
        self.assertIn("game-r2-cover.png", published)
        current = json.loads((self.root / "manifest.json").read_bytes())
        self.assertEqual(current["exec"], obj["exec"])
        self.assertEqual(current["release"], 2)

    def test_paired_grant_scopes_files_and_closes_when_server_exits(self):
        token = "abc12345" * 4
        events = []

        @contextlib.contextmanager
        def grant(url):
            events.append(("enter", url))
            try:
                yield
            finally:
                events.append(("exit", url))

        test = self
        class Server(http.server.ThreadingHTTPServer):
            def serve_forever(self):
                origin = f"http://127.0.0.1:{self.server_port}"
                test.assertEqual(events, [("enter", origin + "/cmx/" + token + "/catalog.json")])
                root = Path(self.RequestHandlerClass.keywords["directory"])
                test.assertTrue((root / "cmx" / token / "catalog.json").is_file())
                test.assertFalse((root / "catalog.json").exists())
                raise KeyboardInterrupt()

        args = SimpleNamespace(command="serve", bind="127.0.0.1", port=0)
        with patch.object(distribution.http.server, "ThreadingHTTPServer", Server), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                distribution.run(args, self.project, lan_grant=grant, lan_token=token)
        self.assertEqual(events[1], ("exit", events[0][1]))

    def test_an_addon_publishes_like_a_game(self):
        # Just another cart and .cmx.json: its files lose their exec bits,
        # and what only a game means is said, and left as it is.
        from runner import manifest
        self.obj = {"couchmix": 1, "id": "com.example.winter", "name": "Winter", "release": 1,
                    "cover": "cover.png", "players": 2, "addon": {"for": "com.example.game"}}
        for m in (self.tree / "manifest.json", self.root / "manifest.json"):
            m.write_text(json.dumps(self.obj))
        remote = GitHub()
        with patch.object(distribution, "_gh", remote.gh), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(distribution.run(self.publishing, self.project), 0)
        self.assertIn('warning: "players" is only for a game; the console ignores it on an add-on',
                      said.getvalue())
        assets = remote.releases[remote.latest]["assets"]
        raw = assets["game.cmx.json"]
        parsed = manifest.parse_remote(raw, "https://github.com/example/game/releases/latest/download/game.cmx.json")
        self.assertEqual((parsed["kind"], parsed["id"], parsed["addon_for"]),
                         ("addon", "com.example.winter", "com.example.game"))
        self.assertEqual(json.loads(raw)["release"], 2)
        cart = assets[parsed["cart"]["url"].rsplit("/", 1)[1]]
        with zipfile.ZipFile(io.BytesIO(cart)) as z:
            self.assertEqual(z.getinfo("bin/game").external_attr >> 16 & 0o777, 0o644)
        self.assertEqual(json.loads(assets["catalog.json"])["games"], [{"manifest": "game.cmx.json"}])
        # Packed already: staged again through the console's validator.
        from runner import pack
        prepacked = str(self.root / "winter.cmx")
        with contextlib.redirect_stderr(io.StringIO()):
            pack.pack(str(self.tree), prepacked)
        project = SimpleNamespace(name="winter", dir=str(self.root), cart=prepacked, tree=False)
        staged = self.root / "staged"
        staged.mkdir()
        with contextlib.redirect_stderr(io.StringIO()):
            distribution._stage(project, staged, json.loads(Path(prepacked + ".json").read_bytes()), 3)
        self.assertEqual(manifest.read_file(staged / "winter.cmx.json")["addon"], {"for": "com.example.game"})

    def test_prepacked_cart_is_restaged_deflated(self):
        from runner import pack
        cart = str(self.root / "previous.cmx")
        pack.pack(str(self.tree), cart, compress=False)
        project = SimpleNamespace(name="game", dir=str(self.root), cart=cart, tree=False)
        staged = self.root / "staged"
        staged.mkdir()
        manifest = json.loads(Path(cart + ".json").read_bytes())
        distribution._stage(project, staged, manifest, 2)
        with zipfile.ZipFile(staged / "game-r2.cmx") as archive:
            self.assertEqual(archive.getinfo("bin/game").compress_type, zipfile.ZIP_DEFLATED)
            self.assertEqual(json.loads(archive.read("manifest.json"))["release"], 2)
