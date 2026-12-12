"""Anonymous discovery and bounded release archives through the production interfaces."""

import errno
import gzip
import hashlib
import io
import json
import sqlite3
import stat
import sys
import tarfile
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import BaseHandler, build_opener
from urllib.response import addinfourl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from library import archives, catalog, github
from library.registry import tree_size
from runner.saves import DISK_RESERVE
from runner.architecture import host_arch


class Response(io.BytesIO):
    status = 200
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
GID = "github:" + REPO + "/game"
CATALOG = github.RAW + f"/{REPO}/main/couchmix.json"
ENTRY = {"exec": ["bin/game"]}
MANIFEST = {"games": {"game": ENTRY}}
META = {"full_name": REPO, "id": 123, "owner": {"id": 45}, "name": "Game", "description": "From GitHub", "default_branch": "main"}
RELEASES = github.API + f"/repos/{REPO}/releases?per_page={github.RELEASE_PAGE}"
LATEST = github.API + f"/repos/{REPO}/releases/latest"


def snapshot(games=None, stamp=None):
    return {"version": 1, "generated_at": stamp or int(time.time()) - 60,
            "repos": [{"repo": REPO, "repo_id": 123, "owner_id": 45, "ref": "a" * 40,
                       "funding": {"platform": "CUSTOM", "url": "https://alice.example/tip?g=game"},
                       "games": games or {"game": {**catalog.metadata("game", {"title": "Racer"}), "support": True}}}]}


def tar_files(files):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, body in files.items():
            item = tarfile.TarInfo(name)
            item.size = len(body)
            item.mode = 0o755
            tar.addfile(item, io.BytesIO(body))
    return out.getvalue()


def tar_game(body=b"#!/bin/sh\nexit 0\n", name="bin/game", manifest=MANIFEST):
    files = {name: body}
    if manifest is not None:
        files["couchmix.json"] = json.dumps(manifest).encode()
    return tar_files(files)


def asset(data, name=None, tag="v1"):
    if name is None:
        name = f"game-linux-{host_arch()}.tar.gz"
    return {
        "id": int(hashlib.sha256(f"{tag}/{name}".encode()).hexdigest()[:8], 16),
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
        self.network.routes[CATALOG] = MANIFEST

    def test_local_search_persists_offline_and_direct_search_is_independent(self):
        self.network.routes[catalog.URL] = snapshot()
        self.assertEqual(self.client.search("racer")[0]["id"], GID)
        reopened = github.GitHub(self.tmp.name, self.network.open)
        self.assertEqual(reopened.search("racer")[0]["description"], "")
        self.assertEqual(self.network.calls, [catalog.URL])
        self.assertEqual(self.client.search("Sample/Game")[0]["repo"], REPO)
        self.assertEqual(self.client.search("sample/missing"), [])
        with self.assertRaises(ValueError):
            self.client.search("a/../../outside")

    def test_cold_failure_preserves_direct_install_and_an_empty_catalog_is_valid(self):
        self.network.routes[catalog.URL] = 429
        with self.assertRaisesRegex(github.ReleaseError, "Catalog unavailable"):
            self.client.search("")
        self.assertEqual(self.client.search(REPO)[0]["id"], GID)
        self.assertEqual(self.client.search(REPO + "/game")[0]["id"], GID)
        self.network.routes[catalog.URL] = {**snapshot(), "repos": []}
        self.client.directory.refresh(force=True)
        self.assertEqual(self.client.search(""), [])

    def test_unsynchronized_restart_preserves_browsing(self):
        self.network.routes[catalog.URL] = snapshot()
        self.client.search("")
        with patch("time.time", return_value=1):
            client = github.GitHub(self.tmp.name, self.network.open)
            client.directory.clock.marker = Path(self.tmp.name) / "synced"
            self.assertEqual(client.search("")[0]["id"], GID)
            observed = {"repo_id": 123, "owner_id": 45}
            self.assertIsNone(client.directory.support(GID, observed, None)[1])
            client.directory.refresh()
            self.assertEqual(self.network.calls, [catalog.URL])
        client.directory.clock.marker.touch()
        self.assertIsNotNone(client.directory.support(GID, observed, None)[1])

    def test_pre_sync_download_is_browse_only_and_rechecked_immediately_on_sync(self):
        raw = self.network.routes[catalog.URL] = snapshot()
        directory = self.client.directory
        directory.clock.marker = Path(self.tmp.name) / "synced"
        observed = {"repo_id": 123, "owner_id": 45}
        with patch("time.time", return_value=1):
            self.assertEqual(self.client.search("")[0]["id"], GID)
            self.assertIsNone(directory.fetched_at)
            self.assertIsNone(directory.support(GID, observed, None)[1])
        directory.clock.marker.touch()
        directory.refresh()
        self.assertEqual(self.network.calls, [catalog.URL, catalog.URL])
        self.assertIsNotNone(directory.support(GID, observed, None)[1])
        self.network.routes[catalog.URL] = snapshot(stamp=int(time.time()) + 3600)
        with self.assertRaisesRegex(ValueError, "generation time"):
            directory.refresh(force=True)
        self.assertEqual(directory.state.generation, raw["generated_at"])

    def test_rollback_between_samples_requires_new_sync(self):
        clock = self.client.directory.clock
        clock.marker = Path(self.tmp.name) / "synced"
        clock.marker.touch()
        with patch("time.time", side_effect=[100, 103]), patch("time.monotonic", side_effect=[20, 25]):
            self.assertTrue(clock.sample()[1])
            self.assertFalse(clock.sample()[1])

    def test_direct_lookup_retires_missing_slugs_or_a_replaced_repository(self):
        self.network.routes[catalog.URL] = snapshot(games={
            slug: {**catalog.metadata(slug, ENTRY), "support": True} for slug in ("game", "other")})
        self.assertEqual(len(self.client.search("")), 2)
        self.assertEqual(self.client.search(REPO + "/other"), [])
        self.assertEqual([g["id"] for g in self.client.search("")], [GID])
        self.network.routes[github.API + "/repos/" + REPO] = {**META, "id": 567}
        with patch("time.time", return_value=time.time() + github.CACHE_TTL + 1):
            self.assertEqual(self.client.search(REPO)[0]["id"], GID)
        self.assertEqual(github.GitHub(self.tmp.name, self.network.open).search(""), [])

    def test_install_rechecks_even_a_just_previewed_identity(self):
        self.network.routes[catalog.URL] = snapshot()
        expected = self.client.search("")[0]["catalog_identity"]
        self.client.default_game(GID, expected=expected)
        self.network.routes[github.API + "/repos/" + REPO] = {**META, "owner": {"id": 76}}
        with self.assertRaises(github.ReleaseError) as error:
            self.client.default_game(GID, expected=expected, installing=True)
        self.assertEqual(error.exception.kind, "catalog_mismatch")

    def test_reject_bad_refreshes_and_keep_original_deadline(self):
        source = self.network.routes[catalog.URL] = snapshot()
        directory = self.client.directory
        directory.refresh()
        stamp, fetched = directory.state.generation, directory.fetched_at
        for error in (429, 403, TimeoutError(), b"broken", b"x" * (catalog.MAX_BYTES + 1),
                      {**source, "version": 2}, {**source, "repos": []}, snapshot(stamp=stamp - 60)):
            self.network.routes[catalog.URL] = error
            with self.assertRaises(ValueError):
                directory.refresh(force=True)
            self.assertEqual(directory.fetched_at, fetched)
            self.assertEqual(self.client.search("")[0]["id"], GID)
        directory.clock.marker = Path(self.tmp.name) / "synced"
        observed = {"repo_id": 123, "owner_id": 45}
        self.assertIsNone(directory.support(GID, observed, None)[1])
        directory.clock.marker.touch()
        self.network.routes[catalog.URL] = source
        with patch("time.time", return_value=stamp + 604799) as now:
            directory.refresh(force=True)
            link = directory.support(GID, observed, None)[1]
            self.assertEqual(link["expires_at"], stamp + 604800)
            now.return_value += 1
            directory.refresh(force=True)
            self.assertIsNone(directory.support(GID, observed, None)[1])
            now.return_value -= 120
            self.assertIsNone(directory.support(GID, observed, None)[1])
            directory.clock.marker.unlink()
            directory.clock.marker.touch()
            import os
            os.utime(directory.clock.marker, (stamp, stamp))
            self.assertIsNotNone(directory.support(GID, observed, None)[1])

    def test_preview_uses_release_tag_and_raw_metadata(self):
        url = RELEASES
        self.network.routes[url] = [{"tag_name": "v2", "assets": [asset(b"fake")]}]
        self.network.routes[github.RAW + f"/{REPO}/v2/couchmix.json"] = {"games": {"game": {**ENTRY, "title": "Game Night", "players": 3}}}
        self.network.routes[github.RAW + f"/{REPO}/v2/cover.jpg"] = b"\xff\xd8\xffcover"
        result = self.client.preview(GID)
        self.assertEqual((result["title"], result["players"], result["latest_tag"]), ("Game Night", 3, "v2"))
        self.assertTrue(result["installable"])
        self.assertEqual(Path(result["cover_file"]).read_bytes(), b"\xff\xd8\xffcover")
        self.assertEqual(self.client.preview(GID), result)
        self.assertEqual(self.network.calls.count(url), 1)

    def test_refresh_rechecks_missing_repo_and_default_branch_after_debounce(self):
        url = github.API + "/repos/" + REPO
        self.network.routes[url] = 404
        with patch.object(github.time, "time", return_value=100) as now:
            self.assertEqual(self.client.search(REPO), [])
            self.network.routes[url] = META
            with self.assertRaises(github.ReleaseError):
                self.client.default_game(GID, refresh=True)
            now.return_value += 11
            self.assertEqual(self.client.default_game(GID, refresh=True), ("main", ENTRY, {"repo_id": 123, "owner_id": 45}))
            self.network.routes[url] = {**META, "default_branch": "trunk"}
            self.network.routes[github.RAW + f"/{REPO}/trunk/couchmix.json"] = MANIFEST
            now.return_value += 11
            self.assertEqual(self.client.default_game(GID, refresh=True), ("trunk", ENTRY, {"repo_id": 123, "owner_id": 45}))
        self.assertEqual(self.network.calls.count(url), 3)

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
        base = github.RAW + "/" + REPO + "/feature/console"
        self.network.routes[base + "/couchmix.json"] = MANIFEST
        tile = self.client.search(REPO)[0]
        self.assertEqual(self.network.calls, [github.API + "/repos/" + REPO, base + "/couchmix.json"])
        self.network.routes[base + "/cover.jpeg"] = b"\xff\xd8\xffjpeg"
        cover = self.client.tile_cover(tile["id"], tile["cover_ref"])
        self.assertEqual(Path(cover).read_bytes(), b"\xff\xd8\xffjpeg")
        self.assertEqual(self.client.tile_cover(GID, tile["cover_ref"]), cover)
        self.assertEqual(
            self.network.calls[2:], [base + "/" + n for n in ("cover.png", "cover.jpg", "cover.jpeg")]
        )
        with closing(sqlite3.connect(self.client.database)) as db:
            self.assertFalse(db.execute("SELECT url FROM responses WHERE url LIKE '%/cover.%'").fetchall())
        with self.assertRaises(ValueError):
            self.client.tile_cover(GID, "../../another")
        self.network.routes[base + "/cover.png"] = ConnectionResetError("offline")
        with patch.object(github.time, "time", return_value=10_000_000_000):
            self.assertEqual(self.client.tile_cover(GID, tile["cover_ref"]), cover)

    def test_flat_discovery_and_search_select_matching_games_and_lazy_nested_covers(self):
        games = {"Pong": {**ENTRY, "path": "arcade/Bat & Ball", "title": "Serve", "players": 2},
                 "frog": {**ENTRY, "description": "Leap over the river"}}
        self.network.routes[CATALOG] = {"games": games}
        self.network.routes[catalog.URL] = snapshot({k.lower(): catalog.metadata(k.lower(), v)
                                                      for k, v in games.items()})
        frog, pong = self.client.search("")
        self.assertEqual([frog["id"], pong["id"]], ["github:sample/game/frog", "github:sample/game/pong"])
        self.assertEqual((pong["name"], pong["players"], pong["cover_ref"]), ("Serve", 2, "a" * 40))
        self.assertEqual(self.client.search("studio"), [])
        self.assertEqual(self.client.search("sample PoNg serve"), [pong])
        self.assertEqual(self.client.search("river"), [frog])
        self.assertEqual(self.network.calls, [catalog.URL])
        url = github.RAW + f"/{REPO}/{'a' * 40}/arcade/Bat%20%26%20Ball/cover.png"
        self.network.routes[url] = b"\x89PNG\r\n\x1a\nart"
        self.assertIsNotNone(self.client.tile_cover(pong["id"], pong["cover_ref"]))
        self.assertEqual(self.network.calls, [catalog.URL, url])
        direct = self.client.search(REPO)
        self.assertEqual([r["id"] for r in direct], [pong["id"], frog["id"]])
        self.assertNotIn("catalog_identity", direct[0])
        self.assertEqual(self.client.search(REPO + "/PONG"), direct[:1])
        self.assertEqual(self.client.search(REPO + "/absent"), [])
        self.assertEqual(self.network.calls.count(CATALOG), 1)

    def test_direct_lookup_and_preview_require_a_valid_game(self):
        self.network.routes[RELEASES] = [release("v1")]
        self.network.routes[CATALOG] = {"games": {"game": {**ENTRY, "players": 9}}}
        for query in (REPO, REPO + "/game"):
            with self.assertRaisesRegex(github.ReleaseError, "Invalid couchmix.json.*players"):
                self.client.search(query)
        with self.assertRaises(github.ReleaseError) as exc:
            self.client.preview(GID)
        self.assertEqual(exc.exception.kind, "not_found")

    def test_direct_lookup_reports_missing_or_unreachable_manifest(self):
        for index, (response, kind, message) in enumerate((
            (404, "not_found", "couchmix.json"),
            (TimeoutError(), "offline", "network"),
            (429, "rate_limited", "rate limited"),
        )):
            with self.subTest(kind=kind):
                repo = f"sample/project-{index}"
                self.network.routes[github.API + "/repos/" + repo] = {**META, "full_name": repo}
                self.network.routes[github.RAW + f"/{repo}/main/couchmix.json"] = response
                with self.assertRaisesRegex(github.ReleaseError, message) as exc:
                    self.client.search(repo + "/game")
                self.assertEqual(exc.exception.kind, kind)

    def test_strict_assets_reject_third_party_names_and_sibling_prefixes(self):
        native = asset(b"x", "game-linux-arm64.tar.gz")
        invalid = ["game-linux-arm64.zip", "game-linux-aarch64.tar.gz", "linux-amd64.tar.gz",
                   "game-arm64.tar.gz", "game-2-linux-arm64.tar.gz", "game-linux-x86_64.tar.gz",
                   "game-aarch64-darwin.tar.gz", "game-v1-linux-amd64.tar.gz", "game-aarch64.tar.gz",
                   "game-web.zip", "game-html5.zip", "game-windows-web.tar.gz", "game-2-html5.tar.gz",
                   "other-web.tar.gz", "game-Web.tar.gz", "game-web-amd64.tar.gz", "web.tar.gz"]
        candidates = [asset(b"x", name) for name in invalid]
        for tag in ("v1", "game/v1"):
            self.assertEqual(github.assets_by_arch(release(tag, assets=candidates), GID), {})
            self.assertEqual(github.assets_by_arch(release(tag, assets=candidates + [native]), GID),
                             {"arm64": native})

    def test_native_precedes_web_on_each_release_including_cached_and_older_tags(self):
        arm = asset(b"arm", "game-linux-arm64.tar.gz", "v2")
        web = asset(b"web", "game-web.tar.gz", "v2")
        html = asset(b"html", "game-html5.tar.gz", "game/v1")
        self.network.routes[RELEASES] = [
            release("other/v3", assets=[web]),
            release("v2", assets=[web, arm]),
            release("game/v1", assets=[html, asset(b"x", "other-web.tar.gz")]),
        ]
        for arch, target, chosen in (("arm64", "arm64", arm), ("amd64", "web", web)):
            client = github.GitHub(self.tmp.name, self.network.open, arch=arch)
            latest = client.release(GID)
            self.assertEqual((latest["tag"], latest["target"], latest["asset"]), ("v2", target, chosen))
            older = client.releases(GID, tag="game/v1")
            self.assertEqual((older["selected"]["target"], older["selected"]["asset"]), ("web", html))
            self.assertFalse(older["unsupported_arch"])
        self.assertEqual(self.network.calls.count(RELEASES), 1)

    def test_shared_tag_prefers_web_name_over_html5_alias_for_the_requested_game(self):
        pong = asset(b"web", "pong-web.tar.gz")
        html = asset(b"alias", "pong-html5.tar.gz")
        frog = asset(b"frog", "frog-web.tar.gz")
        for candidates in ([html, pong, frog], [frog, pong, html]):
            shared = release("v1", assets=candidates)
            self.assertEqual(github.asset_for(shared, f"github:{REPO}/pong"), pong)
            self.assertEqual(github.asset_for(shared, f"github:{REPO}/frog"), frog)
            self.assertIsNone(github.release_entry(shared, GID))

    def test_web_prerelease_does_not_report_a_missing_native_build_on_stable(self):
        self.network.routes[RELEASES] = [
            release("v2", prerelease=True, assets=[asset(b"x", "game-web.tar.gz", "v2")]),
        ]
        found = self.client.releases(GID)
        self.assertIsNone(found["selected"])
        self.assertTrue(found["has_prereleases"])
        self.assertFalse(found["unsupported_arch"])

    def test_large_release_keeps_its_published_download_size(self):
        artifact = {**asset(b"x"), "size": (1 << 30) + 1}
        self.network.routes[RELEASES] = [{"tag_name": "v1", "assets": [artifact]}]
        game = self.client.preview(GID)
        self.assertTrue(game["installable"])
        self.assertEqual(game["download_total"], artifact["size"])
        for invalid in (0, -1, True, "123"):
            self.assertIsNone(github.asset_for(release("v1", assets=[{**artifact, "size": invalid}]), GID))

    def test_one_cached_release_page_serves_both_architectures(self):
        arm = asset(b"arm", "game-linux-arm64.tar.gz")
        x86 = asset(b"x86", "game-linux-amd64.tar.gz")
        newer_arm = asset(b"new", "game-linux-arm64.tar.gz", "v2")
        self.network.routes[RELEASES] = [
            {"tag_name": "v2", "assets": [newer_arm]},
            {"tag_name": "v1", "assets": [arm, x86, asset(b"x", "game-linux-x64.zip")]},
        ]
        for arch, expected in (("arm64", newer_arm), ("amd64", x86)):
            client = github.GitHub(self.tmp.name, self.network.open, arch=arch)
            self.assertEqual(client.release(GID)["asset"], expected)
        self.assertEqual(self.network.calls.count(RELEASES), 1)

        wrong_tag = client.releases(GID, tag="v2")
        self.assertEqual((wrong_tag["selected"], wrong_tag["unsupported_arch"], wrong_tag["available_arches"]),
                         (None, True, ["arm64"]))
        older_api = github.API + f"/repos/{REPO}/releases/tags/v0"
        self.network.routes[older_api] = {"tag_name": "v0", "assets": [arm]}
        self.assertEqual(client.releases(GID, tag="v0")["available_arches"], ["arm64"])

    def test_unusable_assets_do_not_advertise_another_architecture(self):
        other = asset(b"x", "game-linux-amd64.tar.gz")
        self.network.routes[RELEASES] = [
            {"tag_name": "draft", "draft": True, "assets": [other]},
            {"tag_name": "v1", "assets": [
                {**other, "state": "open"}, {**other, "size": 0},
                {**other, "browser_download_url": "https://example.com/file"},
                asset(b"x", "game-x86_64-darwin.zip"), asset(b"x", "game-linux-x86_64-arm64.zip"),
            ]},
        ]
        game = github.GitHub(self.tmp.name, self.network.open, arch="arm64").preview(GID)
        self.assertEqual((game["installable"], game["available_arches"], game["release_status"]), (False, [], None))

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


def release(tag, *, prerelease=False, draft=False, published="2026-01-01T00:00:00Z", assets=None, data=b"game"):
    """A GitHub release as the API lists it, with a native build unless assets says otherwise."""
    return {
        "tag_name": tag,
        "prerelease": prerelease,
        "draft": draft,
        "published_at": published,
        "body": "notes " * 50,
        "assets": [asset(data, tag=tag)] if assets is None else assets,
    }


class Channels(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.network = Network()
        self.client = github.GitHub(self.tmp.name, self.network.open)
        self.network.routes[github.API + "/repos/" + REPO] = META
        self.network.routes[CATALOG] = MANIFEST

    def tags(self, found):
        return [e["tag"] for e in found["entries"]]

    def forget(self):
        """What a later visit sees: refresh reuses answers under ten seconds old."""
        with closing(sqlite3.connect(self.client.database)) as db, db:
            db.execute("DELETE FROM responses")

    def test_semver_precedence(self):
        ordered = ["v0.1.1", "v0.2.0-beta.1", "1.0.0-alpha", "v1.0.0-alpha.1", "v1.0.0-alpha.beta",
                   "v1.0.0-beta", "v1.0.0-beta.2", "v1.0.0-beta.11", "v1.0.0-rc.1", "V1.0.0+build.7", "v1.0.1"]
        self.assertEqual(sorted(reversed(ordered), key=github.semver_key), ordered)
        self.assertTrue(github.newer("v1.0.0", "v1.0.0-beta.2"))
        self.assertTrue(github.newer("v0.2.0-beta.1", "v0.1.1"))
        self.assertFalse(github.newer("v1.0.0+a", "v1.0.0+b"))
        for tag in ("nightly", "v1.2", "v01.2.3", "1.2.3-", "1.2.3-beta..1", "1.2.3-01", None, 3):
            self.assertIsNone(github.semver_key(tag), tag)
        self.assertIsNone(github.newer("nightly", "v1.0.0"))

    def test_one_cached_request_serves_both_channels_and_the_page(self):
        self.network.routes[RELEASES] = [
            release("v0.2.0-beta.1", prerelease=True, published="2026-03-01T00:00:00Z"),
            release("v0.1.0", published="2026-02-01T00:00:00Z"),
            release("v0.3.0", draft=True, published="2026-04-01T00:00:00Z"),
            release("v0.0.9", published="2026-01-01T00:00:00Z", assets=[asset(b"x", "game-windows-x64.zip")]),
        ]
        stable = self.client.preview(GID)
        self.assertEqual((stable["latest_tag"], stable["latest_prerelease"]), ("v0.1.0", False))
        self.assertEqual((stable["latest_prerelease_tag"], stable["has_prereleases"]), ("v0.2.0-beta.1", True))
        self.assertEqual([r["tag"] for r in stable["releases"]], ["v0.2.0-beta.1", "v0.1.0"])
        self.assertEqual(stable["releases"][0], {"tag": "v0.2.0-beta.1", "prerelease": True, "size": 4,
                                                 "published_at": "2026-03-01T00:00:00Z"})
        beta = self.client.preview(GID, channel="prerelease")
        self.assertEqual((beta["latest_tag"], beta["latest_prerelease"], beta["latest_prerelease_tag"]),
                         ("v0.2.0-beta.1", True, None))
        self.assertEqual(self.client.release(GID, channel="prerelease")["tag"], "v0.2.0-beta.1")
        self.assertEqual(self.network.calls.count(RELEASES), 1)
        self.assertNotIn(LATEST, self.network.calls)
        with closing(sqlite3.connect(self.client.database)) as db:
            cached = json.loads(db.execute("SELECT body FROM responses WHERE url=?", (RELEASES,)).fetchone()[0])
        self.assertNotIn("body", cached[0])
        with self.assertRaises(ValueError):
            self.client.preview(GID, channel="nightly")

    def test_graduation_and_hotfix_order_by_semver(self):
        self.network.routes[RELEASES] = [
            release("v0.1.1", published="2026-05-01T00:00:00Z"),  # a backported hotfix, published last
            release("v1.0.0", published="2026-04-01T00:00:00Z"),
            release("v1.0.0-beta.2", prerelease=True, published="2026-04-02T00:00:00Z"),
            release("v0.2.0-beta.1", prerelease=True, published="2026-03-01T00:00:00Z"),
        ]
        found = self.client.releases(GID, channel="prerelease")
        self.assertEqual(self.tags(found), ["v1.0.0", "v1.0.0-beta.2", "v0.2.0-beta.1", "v0.1.1"])
        self.assertEqual(found["selected"]["tag"], "v1.0.0")
        stable = self.client.releases(GID)
        self.assertEqual(stable["selected"]["tag"], "v1.0.0")
        self.assertIsNone(stable["latest_prerelease_tag"])  # v1.0.0-beta.2 is older than v1.0.0
        self.network.routes[RELEASES] = [
            release("v0.1.1", published="2026-05-01T00:00:00Z"),
            release("v0.2.0-beta.1", prerelease=True, published="2026-03-01T00:00:00Z"),
            release("v0.1.0", published="2026-02-01T00:00:00Z"),
        ]
        self.forget()
        found = self.client.releases(GID, channel="prerelease")
        self.assertEqual(found["selected"]["tag"], "v0.2.0-beta.1")
        stable = self.client.releases(GID)
        self.assertEqual((stable["selected"]["tag"], stable["latest_prerelease_tag"]), ("v0.1.1", "v0.2.0-beta.1"))

    def test_other_tags_fall_back_to_publication_order(self):
        self.network.routes[RELEASES] = [
            release("vbuild-41", published="2026-01-03T00:00:00Z"),
            release("vnightly-7", prerelease=True, published="2026-01-05T00:00:00Z"),
            release("v2.0.0", published="2026-01-01T00:00:00Z"),
            release("vbuild-40", published="2026-01-03T00:00:00Z"),
        ]
        found = self.client.releases(GID, channel="prerelease")
        self.assertEqual(self.tags(found), ["vnightly-7", "vbuild-41", "vbuild-40", "v2.0.0"])
        stable = self.client.releases(GID)
        self.assertEqual((stable["selected"]["tag"], stable["latest_prerelease_tag"]), ("vbuild-41", "vnightly-7"))

    def test_mixed_tags_pick_the_same_stable_release_on_either_channel(self):
        self.network.routes[RELEASES] = [
            release("v1.5.0", published="2026-03-01T00:00:00Z"),  # a backport, published last
            release("vnightly-2", prerelease=True, published="2025-12-01T00:00:00Z"),
            release("v2.0.0", published="2026-01-01T00:00:00Z"),
        ]
        self.assertEqual(self.client.releases(GID)["selected"]["tag"], "v2.0.0")
        found = self.client.releases(GID, channel="prerelease")
        self.assertEqual(found["selected"]["tag"], "v2.0.0")  # not v1.5.0, the newest by date
        self.network.routes[RELEASES][1] = release("vnightly-3", prerelease=True, published="2026-02-01T00:00:00Z")
        self.forget()
        self.assertEqual(self.client.releases(GID, channel="prerelease")["selected"]["tag"], "vnightly-3")
        stable = self.client.releases(GID)
        self.assertEqual((stable["selected"]["tag"], stable["latest_prerelease_tag"]), ("v2.0.0", "vnightly-3"))

    def test_scoped_and_shared_tags_sort_by_version_and_retain_exact_tags(self):
        self.network.routes[RELEASES] = [
            release("game-2/v9.0.0"), release("game-v7.0.0"), release("other/v4.0.0"),
            release("game/v1.1.0-beta.1", prerelease=True), release("game/v1.0.0"),
            release("v1.0.1"), release("v8.0.0", assets=[asset(b"x", "game-2-linux-arm64.tar.gz")]),
        ]
        stable = self.client.releases(GID)
        self.assertEqual(self.tags(stable), ["game/v1.1.0-beta.1", "v1.0.1", "game/v1.0.0"])
        self.assertEqual(stable["selected"]["tag"], "v1.0.1")
        self.assertTrue(github.newer("v2.0.0", "game/v1.0.0"))
        base = github.RAW + f"/{REPO}/game/v1.1.0-beta.1"
        self.network.routes[base + "/couchmix.json"] = {
            "games": {"game": {**ENTRY, "path": "games/g", "title": "Scoped game"}}
        }
        self.network.routes[base + "/games/g/cover.png"] = b"\x89PNG\r\n\x1a\nart"
        preview = self.client.preview(GID, channel="prerelease")
        self.assertEqual(preview["latest_tag"], "game/v1.1.0-beta.1")
        self.assertEqual(preview["title"], "Scoped game")
        self.assertTrue(Path(preview["cover_file"]).is_file())
        self.assertEqual(self.network.calls.count(RELEASES), 1)
        with self.assertRaises(github.ReleaseError):
            self.client.release(GID, tag="other/v4.0.0")

    def test_version_picker_shows_twenty_of_one_hundred_releases(self):
        self.network.routes[RELEASES] = [release(f"v1.0.{n}") for n in range(100)]
        self.assertTrue(RELEASES.endswith("?per_page=100"))
        preview = self.client.preview(GID)
        self.assertEqual(len(preview["releases"]), 20)
        self.assertEqual(preview["latest_tag"], "v1.0.99")
        self.assertEqual(self.client.release(GID, tag="v1.0.0")["tag"], "v1.0.0")
        self.assertEqual(self.network.calls.count(RELEASES), 1)

    def test_full_page_of_prereleases_falls_back_to_the_latest_stable(self):
        page = [release(f"v2.0.0-rc.{n}", prerelease=True) for n in range(github.RELEASE_PAGE, 0, -1)]
        self.network.routes[RELEASES] = page
        self.network.routes[LATEST] = release("v1.4.0")
        with patch.object(github.time, "time", return_value=1000) as clock:
            def next_slot():
                self.assertEqual(self.network.calls, [RELEASES])
                clock.return_value += 600

            stable = self.client.releases(GID, before_next_request=next_slot)
            self.assertEqual(clock.return_value, 1600)
            self.assertEqual(stable["checked_at"], 1000)
        self.assertEqual(stable["selected"]["tag"], "v1.4.0")
        self.assertEqual(stable["latest_prerelease_tag"], f"v2.0.0-rc.{github.RELEASE_PAGE}")
        self.assertEqual(self.client.releases(GID, channel="prerelease")["selected"]["tag"],
                         f"v2.0.0-rc.{github.RELEASE_PAGE}")
        self.assertEqual(self.network.calls.count(LATEST), 1)
        # A short page has no older stable release to look for.
        self.network.routes[RELEASES] = page[:5]
        self.forget()
        self.client.releases(GID)
        self.assertEqual(self.network.calls.count(LATEST), 1)

    def test_poll_paces_redirects_without_blocking_the_interactive_client(self):
        redirected = github.API + "/repositories/123/releases"
        calls = []

        class Routes(BaseHandler):
            handler_order = 100

            def https_open(self, req):
                calls.append(req.full_url)
                if req.full_url == RELEASES:
                    reply = addinfourl(io.BytesIO(), {"location": redirected}, RELEASES, 301)
                else:
                    reply = addinfourl(io.BytesIO(json.dumps([release("v1")]).encode()), {}, req.full_url, 200)
                reply.msg = "fixture"
                return reply

        self.client.open = build_opener(Routes(), github.GitHubRedirect()).open

        def next_slot():
            calls.append("next slot")
            self.assertFalse(self.client.network_lock.locked())

        found = self.client.releases(GID, before_next_request=next_slot)
        self.assertEqual(found["selected"]["tag"], "v1")
        self.assertEqual(calls, [RELEASES, "next slot", redirected])
        calls.clear()
        self.client.releases(GID)
        self.assertEqual(calls, [RELEASES, redirected])

    def test_offline_preview_keeps_the_release_observation_time(self):
        self.network.routes[RELEASES] = [release("v1")]
        with patch.object(github.time, "time", return_value=1000) as clock:
            self.assertEqual(self.client.preview(GID)["release_checked_at"], 1000)
            clock.return_value += 9 * 3600
            self.network.routes[RELEASES] = ConnectionResetError("offline")
            self.assertEqual(self.client.preview(GID)["release_checked_at"], 1000)
            with self.assertRaises(github.ReleaseError):
                self.client.releases(GID, refresh=True)
            clock.return_value += github.MAX_BACKOFF
            self.network.routes[RELEASES] = 429
            with self.assertRaises(github.ReleaseError):
                self.client.releases(GID, refresh=True)
            # The clock is corrected after a future-dated response and backoff.
            clock.return_value = 500
            self.network.routes[RELEASES] = [release("v2")]
            found = self.client.releases(GID, refresh=True)
            self.assertEqual((found["selected"]["tag"], found["checked_at"]), ("v2", 500))

    def test_prerelease_only_repository_still_previews(self):
        self.network.routes[RELEASES] = [release("v0.1.0-alpha.1", prerelease=True)]
        base = github.RAW + f"/{REPO}/v0.1.0-alpha.1"
        self.network.routes[base + "/couchmix.json"] = {
            "games": {"game": {**ENTRY, "title": "Early Bird", "description": "Alpha", "players": 2}}
        }
        self.network.routes[base + "/cover.png"] = b"\x89PNG\r\n\x1a\nart"
        stable = self.client.preview(GID)
        self.assertEqual((stable["installable"], stable["latest_tag"], stable["latest_prerelease_tag"]),
                         (False, None, "v0.1.0-alpha.1"))
        self.assertEqual((stable["title"], stable["description"], stable["players"]), ("Early Bird", "Alpha", 2))
        self.assertTrue(Path(stable["cover_file"]).is_file())
        beta = self.client.preview(GID, channel="prerelease")
        self.assertEqual((beta["installable"], beta["latest_tag"], beta["latest_prerelease"]),
                         (True, "v0.1.0-alpha.1", True))
        self.assertEqual(beta["download_total"], 4)

    def test_explicit_tags_from_the_page_or_their_own_request(self):
        self.network.routes[RELEASES] = [release("v0.3.0"), release("v0.2.0", assets=[])]
        self.assertEqual(self.client.release(GID, tag="v0.3.0")["tag"], "v0.3.0")
        self.assertIsNone(self.client.release(GID, tag="v0.2.0"))  # listed, without a native build
        old = github.API + f"/repos/{REPO}/releases/tags/v0.1.0"
        self.network.routes[old] = release("v0.1.0-beta.1", prerelease=True)
        self.assertIsNone(self.client.release(GID, tag="v0.1.0"))  # a different tag answered
        self.network.routes[old] = release("v0.1.0")
        self.forget()
        self.assertEqual(self.client.release(GID, tag="v0.1.0")["tag"], "v0.1.0")
        slashed = github.API + f"/repos/{REPO}/releases/tags/game%2Fv0"
        self.network.routes[slashed] = release("game/v0", draft=True)
        self.assertIsNone(self.client.release(GID, tag="game/v0"))
        self.assertIn(slashed, self.network.calls)
        self.assertEqual(sum(u.startswith(github.API + f"/repos/{REPO}/releases/tags/") for u in self.network.calls), 3)

    def test_drafts_and_unpublished_assets_are_never_installable(self):
        self.assertIsNone(github.asset_for(release("v1", draft=True), GID, allow_prerelease=True))
        self.assertIsNone(github.asset_for(release("v1", prerelease=True), GID))
        for malformed in (None, [None], [{**asset(b"x"), "browser_download_url": 123}]):
            self.assertIsNone(github.release_entry({"tag_name": "v1", "assets": malformed}, GID))
        self.assertIsNotNone(github.asset_for(release("v1", prerelease=True), GID, allow_prerelease=True))
        self.network.routes[RELEASES] = [release("v2.0.0", draft=True), release("v1.0.0")]
        found = self.client.releases(GID, channel="prerelease")
        self.assertEqual(self.tags(found), ["v1.0.0"])
        self.assertFalse(found["has_prereleases"])

    def test_no_releases_at_all(self):
        found = self.client.releases(GID)
        self.assertEqual((found["selected"], found["entries"], found["latest_prerelease_tag"]), (None, [], None))
        preview = self.client.preview(GID)
        self.assertEqual((preview["installable"], preview["releases"], preview["has_prereleases"]), (False, [], False))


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

        self.assertEqual(tree_size(self.root), 4)

    def test_zip_releases_are_refused(self):
        with self.assertRaisesRegex(ValueError, "tar.gz"):
            self.unpack(b"PK", "game.zip")

    def test_tar_permissions_and_free_space_reserve(self):
        self.unpack(tar_game(), "game.tar.gz")
        self.assertEqual(stat.S_IMODE((self.root / "bin/game").stat().st_mode), 0o755)
        with patch("runner.saves._free_bytes", return_value=DISK_RESERVE + 4):
            with self.assertRaises(OSError) as exc:
                self.unpack(tar_game(body=b"12345", name="other"), "game.tar.gz")
        self.assertEqual(exc.exception.errno, errno.ENOSPC)
        self.assertFalse((self.root / "other").exists())

    def test_unpack_rechecks_space_during_a_file(self):
        chunk = 1 << 20
        size = chunk + 1
        path = self.root / "asset"

        def space(_):
            return 0 if path.exists() and path.stat().st_size else size

        with patch.object(archives, "available_space", space), self.assertRaises(OSError) as exc:
            self.unpack(tar_game(body=bytes(size), name="asset"), "game.tar.gz")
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

    def test_duplicate_entry_is_refused_before_replacing_a_file(self):
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.unpack(tar_files({"bin/game": b"first", "./bin/game": b"second"}), "game.tar.gz")
        self.assertEqual((self.root / "bin/game").read_bytes(), b"first")

    def test_reject_outside_path_and_implicit_directory_explosion(self):
        with self.assertRaisesRegex(ValueError, "path"):
            self.unpack(tar_game(name="../outside"), "game.tar.gz")
        self.assertFalse((self.root.parent / "outside").exists())
        with patch.object(archives, "MAX_FILES", 2), self.assertRaisesRegex(ValueError, "entries"):
            self.unpack(tar_game(name="a/b/c/game"), "game.tar.gz")

    def test_symlink_to_an_ancestor_is_rejected(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            link = tarfile.TarInfo("wrapper/alias")
            link.type, link.linkname = tarfile.SYMTYPE, ".."
            tar.addfile(link)
        with self.assertRaisesRegex(ValueError, "inside the game"):
            self.unpack(buf.getvalue(), "game.tar.gz")
