"""Anonymous discovery and bounded release archives through the production interfaces."""

import hashlib
import io
import json
import stat
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from library import archives, github


class Response(io.BytesIO):
    headers = {}


class Network:
    def __init__(self):
        self.calls = []
        self.routes = {}

    def open(self, request, timeout):
        url = request.full_url
        self.calls.append(url)
        if request.get_header("Authorization"):
            raise AssertionError("unexpected login")
        result = self.routes.get(url, 404)
        if isinstance(result, int):
            raise HTTPError(url, result, "error", {}, None)
        if isinstance(result, (dict, list)):
            result = json.dumps(result).encode()
        return Response(result)


REPO = "sample/game"
GID = "github:" + REPO
META = {"full_name": REPO, "name": "Game", "description": "From GitHub", "default_branch": "main"}


def zip_game(body=b"#!/bin/sh\nexit 0\n", name="bin/game"):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as z:
        info = zipfile.ZipInfo(name)
        info.external_attr = 0o100755 << 16
        z.writestr(info, body)
    return out.getvalue()


def asset(data, name="game-linux-arm64.zip", tag="v1"):
    return {
        "id": 1,
        "name": name,
        "state": "uploaded",
        "size": len(data),
        "browser_download_url": f"https://github.com/{REPO}/releases/download/{tag}/{name}",
        "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
    }


class Discovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.network = Network()
        self.client = github.GitHub(self.tmp.name, self.network.open)
        self.network.routes[github.API + "/repos/" + REPO] = META

    def test_keyword_and_exact_search_share_persistent_cache(self):
        url = github.API + "/search/repositories?q=racer+topic%3Acouchmix-game+archived%3Afalse&per_page=24"
        self.network.routes[url] = {"items": [META]}
        self.assertEqual(self.client.search("racer")[0]["id"], GID)
        reopened = github.GitHub(self.tmp.name, self.network.open)
        self.assertEqual(reopened.search("racer")[0]["description"], META["description"])
        self.assertEqual(self.network.calls.count(url), 1)
        self.assertEqual(self.client.search("Sample/Game")[0]["repo"], REPO)
        self.assertEqual(self.client.search("sample/missing"), [])
        with self.assertRaises(ValueError):
            self.client.search("a/../../outside")

    def test_exhausted_search_does_not_block_core_and_old_search_remains_available(self):
        url = github.API + "/search/repositories?q=topic%3Acouchmix-game+archived%3Afalse&per_page=24"
        self.network.routes[url] = {"items": [META]}
        with patch.object(github.time, "time", return_value=1):
            self.client.search("")
        self.network.routes[url] = 429
        self.assertEqual(self.client.search("")[0]["id"], GID)
        self.assertEqual(self.client.search(REPO)[0]["id"], GID)
        with self.assertRaisesRegex(ValueError, "rate limited"):
            self.client.search("new")
        self.assertEqual(self.network.calls.count(url), 2)

    def test_preview_uses_release_tag_and_optional_raw_metadata(self):
        url = github.API + f"/repos/{REPO}/releases/latest"
        self.network.routes[url] = {"tag_name": "v2", "assets": [asset(b"fake")]}
        self.network.routes[github.RAW + f"/{REPO}/v2/couchmix.json"] = {"title": "Game Night", "players": 3}
        self.network.routes[github.RAW + f"/{REPO}/v2/cover.jpg"] = b"\xff\xd8\xffcover"
        result = self.client.preview(REPO)
        self.assertEqual((result["title"], result["players"], result["latest_tag"]), ("Game Night", 3, "v2"))
        self.assertTrue(result["installable"])
        self.assertEqual(Path(result["cover_file"]).read_bytes(), b"\xff\xd8\xffcover")
        self.assertEqual(self.client.preview(REPO), result)
        self.assertEqual(self.network.calls.count(url), 1)

    def test_unsupported_releases_still_preview(self):
        result = self.client.preview(REPO)
        self.assertFalse(result["installable"])
        self.assertIsNone(result["latest_tag"])
        assets = [asset(b"x", n) for n in ("game-aarch64-darwin.zip", "linux-amd64.zip", "game-arm64.exe")]
        self.assertIsNone(github.asset_for({"assets": assets}, REPO))


class Archives(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "tree"
        self.root.mkdir()

    def unpack(self, data, name):
        path = self.root.parent / "input"
        path.write_bytes(data)
        archives.unpack(path, self.root, name)

    def test_tar_directory_and_safe_internal_library_link(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            lib = tarfile.TarInfo("./lib/render.so.1")
            lib.size = 4
            tar.addfile(lib, io.BytesIO(b"lib\n"))
            link = tarfile.TarInfo("./lib/render.so")
            link.type = tarfile.SYMTYPE
            link.linkname = "render.so.1"
            tar.addfile(link)
        self.unpack(buf.getvalue(), "game.tar.gz")
        self.assertEqual((self.root / "lib/render.so").read_bytes(), b"lib\n")
        self.assertFalse((self.root / "lib/render.so").is_symlink())

    def test_zip_permissions_and_declared_budget(self):
        self.unpack(zip_game(), "game.zip")
        self.assertEqual(stat.S_IMODE((self.root / "bin/game").stat().st_mode), 0o755)
        with patch.object(archives, "MAX_UNPACKED", 4), self.assertRaisesRegex(ValueError, "size limit"):
            self.unpack(zip_game(name="other"), "game.zip")

    def test_windows_zip_without_unix_mode_preserves_launchability(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as archive:
            info = zipfile.ZipInfo("run")
            info.create_system = 0
            archive.writestr(info, b"#!/bin/sh\nexit 0\n")
        self.unpack(out.getvalue(), "game.zip")
        self.assertEqual(stat.S_IMODE((self.root / "run").stat().st_mode), 0o755)

    def test_duplicate_entry_is_refused_before_replacing_a_file(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as archive:
            archive.writestr("bin/game", b"first")
            archive.writestr("./bin/game", b"second")
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.unpack(out.getvalue(), "game.zip")

    def test_reject_outside_path_and_implicit_directory_explosion(self):
        with self.assertRaisesRegex(ValueError, "path"):
            self.unpack(zip_game(name="../outside"), "game.zip")
        self.assertFalse((self.root.parent / "outside").exists())
        with patch.object(archives, "MAX_FILES", 2), self.assertRaisesRegex(ValueError, "entries"):
            self.unpack(zip_game(name="a/b/c/game"), "game.zip")

    def test_symlink_to_an_ancestor_is_rejected(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            link = tarfile.TarInfo("wrapper/alias")
            link.type, link.linkname = tarfile.SYMTYPE, ".."
            tar.addfile(link)
        with self.assertRaisesRegex(ValueError, "inside the game"):
            self.unpack(buf.getvalue(), "game.tar.gz")
