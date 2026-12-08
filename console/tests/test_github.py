"""Anonymous discovery and bounded release archives through the production interfaces."""

import errno
import gzip
import hashlib
import io
import json
import sqlite3
import stat
import struct
import sys
import tarfile
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from library import archives, github
from library.registry import tree_size
from runner.saves import DISK_RESERVE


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
        if isinstance(result, Exception):
            raise result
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

    def test_access_denied_does_not_poison_rate_limit_bucket(self):
        path = github.API + "/repos/private/thing"
        self.network.routes[path] = 403
        with self.assertRaises(github.ReleaseError) as exc:
            self.client.search("private/thing")
        self.assertEqual(exc.exception.kind, "forbidden")
        self.assertEqual(self.client.search(REPO)[0]["id"], GID)

    def test_secondary_403_honors_server_retry_and_blocks_next_request(self):
        url = github.API + "/repos/" + REPO
        self.network.routes[url] = HTTPError(url, 403, "limit", {"Retry-After": "120"}, io.BytesIO(b"limit"))
        with self.assertRaises(github.ReleaseError) as exc:
            self.client.search(REPO)
        self.assertEqual(exc.exception.kind, "rate_limited")
        with self.assertRaises(github.ReleaseError) as exc:
            self.client.search("other/repo")
        self.assertEqual(exc.exception.kind, "rate_limited")
        self.assertEqual(self.network.calls, [url])

    def test_lazy_tile_art_uses_bound_cache_and_preserves_nested_refs(self):
        self.network.routes[github.API + "/repos/" + REPO] = {**META, "default_branch": "feature/console"}
        tile = self.client.search(REPO)[0]
        self.assertEqual(self.network.calls, [github.API + "/repos/" + REPO])
        base = github.RAW + "/" + REPO + "/feature/console"
        self.network.routes[base + "/cover.jpeg"] = b"\xff\xd8\xffjpeg"
        cover = self.client.tile_cover(tile["repo"], tile["cover_ref"])
        self.assertEqual(Path(cover).read_bytes(), b"\xff\xd8\xffjpeg")
        self.assertEqual(self.client.tile_cover(REPO, tile["cover_ref"]), cover)
        self.assertEqual(
            self.network.calls[1:], [base + "/" + n for n in ("cover.png", "cover.jpg", "cover.jpeg")]
        )
        with closing(sqlite3.connect(self.client.database)) as db:
            self.assertFalse(db.execute("SELECT url FROM responses WHERE url LIKE '%/cover.%'").fetchall())
        with self.assertRaises(ValueError):
            self.client.tile_cover(REPO, "../../another")
        self.network.routes[base + "/cover.png"] = ConnectionResetError("offline")
        with patch.object(github.time, "time", return_value=10_000_000_000):
            self.assertEqual(self.client.tile_cover(REPO, tile["cover_ref"]), cover)

    def test_preview_uses_slash_tags_and_only_supported_players(self):
        base = github.RAW + "/" + REPO + "/releases/v2"
        self.network.routes[github.API + "/repos/" + REPO + "/releases/latest"] = {"tag_name": "releases/v2"}
        self.network.routes[base + "/couchmix.json"] = {"players": 9, "title": "Night"}
        game = self.client.preview(REPO)
        self.assertEqual(game["title"], "Night")
        self.assertIsNone(game["players"])

    def test_unsupported_releases_still_preview(self):
        result = self.client.preview(REPO)
        self.assertFalse(result["installable"])
        self.assertIsNone(result["latest_tag"])
        assets = [
            asset(b"x", n)
            for n in (
                "game-aarch64-darwin.zip",
                "linux-amd64.zip",
                "game-arm64.exe",
                "game-win64-aarch64.zip",
                "game-aarch64-msvc.zip",
                "game-aarch64-netbsd.tar.gz",
                "game-aarch64-openbsd.tar.gz",
            )
        ]
        self.assertIsNone(github.asset_for({"assets": assets}, REPO))

    def test_large_release_keeps_its_published_download_size(self):
        artifact = {**asset(b"x"), "size": (1 << 30) + 1}
        self.network.routes[github.API + f"/repos/{REPO}/releases/latest"] = {"tag_name": "v1", "assets": [artifact]}
        game = self.client.preview(REPO)
        self.assertTrue(game["installable"])
        self.assertEqual(game["download_total"], artifact["size"])
        for invalid in (0, -1, True, "123"):
            self.assertIsNone(github.asset_for({"assets": [{**artifact, "size": invalid}]}, REPO))

    def test_download_rechecks_space_after_the_first_chunk(self):
        chunk = 1 << 20
        data = bytes(chunk + 1)
        artifact = asset(data)
        self.network.routes[artifact["browser_download_url"]] = data
        path = Path(self.tmp.name) / "download"

        def space(_):
            return 0 if path.exists() and path.stat().st_size else len(data)

        with patch.object(github, "available_space", space), self.assertRaises(github.ReleaseError) as exc:
            self.client.download(artifact, path)
        self.assertEqual(exc.exception.kind, "no_space")
        self.assertEqual(path.stat().st_size, chunk)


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

    def test_zip_symlink_target_read_is_bounded(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            z.writestr("asset", b"text")
            link = zipfile.ZipInfo("alias")
            link.external_attr = 0o120777 << 16
            z.writestr(link, b"asset")
        reads = []
        read = zipfile.ZipExtFile.read

        def observe(source, n=-1):
            if source.name == "alias":
                reads.append(n)
            return read(source, n)

        # The hard-linked alias occupies no extra payload bytes.
        with (
            patch.object(zipfile.ZipExtFile, "read", observe),
            patch.object(archives, "available_space", return_value=4),
        ):
            self.unpack(out.getvalue(), "release.zip")
        self.assertEqual(reads, [4097])
        self.assertTrue((self.root / "alias").samefile(self.root / "asset"))
        self.assertEqual(tree_size(self.root), 4)

    def test_zip_permissions_and_free_space_reserve(self):
        self.unpack(zip_game(), "game.zip")
        self.assertEqual(stat.S_IMODE((self.root / "bin/game").stat().st_mode), 0o755)
        with patch("runner.saves._free_bytes", return_value=DISK_RESERVE + 4):
            with self.assertRaises(OSError) as exc:
                self.unpack(zip_game(body=b"12345", name="other"), "game.zip")
        self.assertEqual(exc.exception.errno, errno.ENOSPC)
        self.assertFalse((self.root / "other").exists())

    def test_zip_checks_total_space_before_extracting_the_first_file(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("levels/one", bytes(4096))
            archive.writestr("levels/two", bytes(4096))
        with patch.object(archives, "available_space", return_value=8191), self.assertRaises(OSError) as exc:
            self.unpack(buf.getvalue(), "game.zip")
        self.assertEqual(exc.exception.errno, errno.ENOSPC)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_unpack_rechecks_space_during_a_file(self):
        chunk = 1 << 20
        size = chunk + 1
        path = self.root / "asset"

        def space(_):
            return 0 if path.exists() and path.stat().st_size else size

        with patch.object(archives, "available_space", space), self.assertRaises(OSError) as exc:
            self.unpack(zip_game(body=bytes(size), name="asset"), "game.zip")
        self.assertEqual(exc.exception.errno, errno.ENOSPC)
        self.assertEqual(path.stat().st_size, chunk)

    def test_large_tar_member_is_read_when_disk_space_allows(self):
        # Omit the body to exercise admission of a multi-GiB file without writing it.
        member = tarfile.TarInfo("large")
        member.size = 3 << 30
        with patch.object(archives, "available_space", return_value=member.size):
            with self.assertRaisesRegex(tarfile.ReadError, "unexpected end of data"):
                self.unpack(gzip.compress(member.tobuf()), "game.tar.gz")

    def test_tar_can_use_space_freed_between_members(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for name, size in (("first", 8), ("second", 8192)):
                item = tarfile.TarInfo(name)
                item.size = size
                tar.addfile(item, io.BytesIO(bytes(size)))

        def space(_):
            return 8192 if (self.root / "first").exists() else 8

        with patch.object(archives, "MAX_FILES", 2), patch.object(archives, "available_space", space):
            self.unpack(buf.getvalue(), "game.tar.gz")
        self.assertEqual((self.root / "second").stat().st_size, 8192)

    def test_tar_metadata_and_padding_are_bounded_separately_from_payload(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            item = tarfile.TarInfo("empty")
            item.pax_headers = {"comment": "a" * 4096}
            tar.addfile(item)
        with patch.object(archives, "MAX_FILES", 1), self.assertRaisesRegex(ValueError, "headers or padding"):
            self.unpack(buf.getvalue(), "game.tar.gz")
        self.assertFalse((self.root / "empty").exists())
        self.unpack(buf.getvalue(), "game.tar.gz")
        self.assertTrue((self.root / "empty").is_file())

    def test_zip64_is_subject_to_the_same_directory_bounds(self):
        buf = io.BytesIO()
        # Force the real ZIP64 footer on a small, otherwise ordinary archive.
        with patch.object(zipfile, "ZIP64_LIMIT", 16), zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("a", bytes(32))
            archive.writestr("b", bytes(32))
            archive.comment = b"release notes"
        # Writers may use sentinel values for the fields supplied by ZIP64.
        data = bytearray(buf.getvalue())
        struct.pack_into("<HHII", data, data.rindex(b"PK\x05\x06") + 8, 0xffff, 0xffff, 0xffffffff, 0xffffffff)
        with patch.object(archives, "MAX_FILES", 1), self.assertRaisesRegex(ValueError, "ZIP directory"):
            self.unpack(data, "game.zip")
        self.unpack(data, "game.zip")
        self.assertEqual((self.root / "b").read_bytes(), bytes(32))

    def test_zip64_directory_with_long_comment_prefix_or_extensible_data(self):
        buf = io.BytesIO()
        with patch.object(zipfile, "ZIP64_LIMIT", 16), zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("level", bytes(32))
            archive.comment = b"x" * 65535
        original = buf.getvalue()
        self.unpack(b"prefix" + original, "game.zip")
        self.assertEqual((self.root / "level").stat().st_size, 32)
        # ZIP64 permits extra fields between the fixed end record and locator.
        extended = bytearray(original)
        end = extended.index(b"PK\x06\x06")
        locator = extended.index(b"PK\x06\x07")
        extra = struct.pack("<HI", 1, 0)
        struct.pack_into("<Q", extended, end + 4, 44 + len(extra))
        extended[locator:locator] = extra
        source = self.root.parent / "extended.zip"
        source.write_bytes(extended)
        archives.check_directory_size(source)

    def test_split_zip_and_truncated_comment_are_rejected_at_preflight(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("level", b"")
            archive.comment = b"release notes"
        original = buf.getvalue()
        split = bytearray(original)
        struct.pack_into("<H", split, split.rindex(b"PK\x05\x06") + 4, 1)
        for invalid in (split, original[:-1]):
            with self.assertRaises(ValueError):
                self.unpack(invalid, "game.zip")
        self.assertEqual(list(self.root.iterdir()), [])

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
