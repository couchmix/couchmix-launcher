"""Product cache records generated from scratch. No user or client files are fixtures."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import io
import sqlite3
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from library import steam, steam_binary
from library.store import Store


# Fixed synthetic success responses containing only the indicated package IDs.
# Each nonempty 42 fixture also lists the anonymous package (0).
CACHE_42_77 = bytes.fromhex("495645714d7a4a4c2f20bdfb85b1")
CACHE_42_77_99 = bytes.fromhex("495645714d7a4a4c2f207154333df194e4d9")
CACHE_43_88 = bytes.fromhex("5149702a2a6ff4ced1b5")
CACHE_42_EMPTY = bytes.fromhex("495689defb95")
# Package 77 expired, package 88 active; flags precede each package ID.
CACHE_42_EXPIRED_77_ACTIVE_88 = bytes.fromhex("495645777d72500335695b56330654455354")


def u32(value):
    return struct.pack("<I", value)


def tree(obj, keys=None):
    data = bytearray()
    for name, value in obj.items():
        data.append(0 if isinstance(value, dict) else 2 if isinstance(value, int) else 1)
        if keys is None:
            data.extend(name.encode() + b"\0")
        else:
            if name not in keys:
                keys.append(name)
            data.extend(u32(keys.index(name)))
        if isinstance(value, dict):
            data.extend(tree(value, keys))
        elif isinstance(value, int):
            data.extend(u32(value))
        else:
            data.extend(value.encode() + b"\0")
    data.append(8)
    return bytes(data)


def apps(version, rows):
    head = u32(version) + u32(1)
    keys = [] if version != 0x07564428 else None
    records, index = bytearray(), bytearray()
    for appid, meta in rows.items():
        obj = tree({"appinfo": {"common": meta}}, keys)
        if version == 0x0756442A:
            entry = bytes(20) + obj
            index.extend(struct.pack("<4I", appid, len(records), len(entry), 37) + bytes(37))
        else:
            entry = bytes(60) + obj
            records.extend(u32(appid) + u32(len(entry)))
        records.extend(entry)
    strings = b"".join(k.encode() + b"\0" for k in (keys or []))
    if version == 0x0756442A:
        header = struct.pack("<8I", 0, 256, len(rows), len(index), len(keys), len(strings),
                             len(records), zlib.crc32(index + strings))
        return head + header + u32(zlib.crc32(head + header)) + index + strings + records
    records.extend(u32(0))
    if keys is None:
        return head + records
    return head + struct.pack("<Q", 16 + len(records)) + records + u32(len(keys)) + strings


def packages(version, rows):
    data = bytearray(u32(version) + u32(1))
    for subid, ids in rows.items():
        data.extend(u32(subid) + bytes(32 if version == 0x06565528 else 24))
        data.extend(tree({str(subid): {"packageid": subid, "appids": {str(i): v for i, v in enumerate(ids)}}}))
    return data + u32(0xffffffff)


class SteamLibrary(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.steam = self.root / "Steam"
        self.data = self.root / "data"
        self.store = Store(self.data, self.root / "builtin", steam_root=self.steam)
        self.addCleanup(self.store.db.close)
        self.scanner = steam.Scanner()
        self.cache = self.steam / "appcache"
        self.cache.mkdir(parents=True)
        self.login = self.steam / "config/loginusers.vdf"
        self.login.parent.mkdir()
        self.login.write_text('"users" { "76561197960265770" { "MostRecent" "1" "PersonaName" "Test Player" } }')
        self.config = self.steam / "userdata/42/config/localconfig.vdf"
        self.config.parent.mkdir(parents=True)
        self.config.write_text('''
            "UserLocalConfigStore" {
              "Licenses" { "0" {} "77" {} }
              "Software" { "Valve" { "Steam" { "Apps" {
                "510" { "Playtime" "15" "LastPlayed" "345" }
                "511" { "Playtime" "60" "LastPlayed" "123" }
              } } } }
            }''')
        self.appfields = {
            510: {"name": "Two Pilots", "type": "Game", "category": {"category_39": "1"},
                  "controller_support": "full", "steam_deck_compatibility": {"category": "3"}, "oslist": "linux"},
            511: {"name": "Puzzle", "type": "GAME", "steam_deck_compatibility": {"category": 2}},
            512: {"name": "Audio", "type": "Music"},
            513: {"name": "Tool", "type": "Tool"},
            514: {"name": "Only Another User Owns Me", "type": "Game"},
            515: {"name": "Anonymous License", "type": "Game"},
            516: {"name": "Proton Experimental", "type": "Game"},
        }
        self.pkg = self.cache / "packageinfo.vdf"
        self.pkg.write_bytes(packages(0x06565528, {0: [515], 77: [510, 511, 512, 513, 516], 88: [514]}))
        self.appinfo = self.cache / "appinfo.vdf"
        self.appinfo.write_bytes(apps(0x07564429, self.appfields))

    def scan(self):
        user, records, history, scope = self.scanner.snapshot(
            self.steam, steam.scan_inputs(self.steam), self.data / "steam-covers",
            last_owned_account=self.store.last_owned_steam_account())
        account = user["steamid64"] if user and user["signed_in"] else None
        self.store.sync_steam(records, history, account=account, scope=scope)
        return user, records

    def test_ownership_metadata_versions_and_history(self):
        for version in (0x07564428, 0x07564429, 0x0756442A):
            for pversion in (0x06565527, 0x06565528):
                with self.subTest(version=version, pversion=pversion):
                    if version == 0x0756442A:
                        self.appinfo.unlink(missing_ok=True)
                        self.appinfo = self.cache / "appinfo/appinfo_00.vdf"
                        self.appinfo.parent.mkdir(exist_ok=True)
                    self.appinfo.write_bytes(apps(version, self.appfields))
                    self.pkg.write_bytes(packages(pversion, {0: [515], 77: [510, 511, 512, 513, 516], 88: [514]}))
                    user, records = self.scan()
                    self.assertEqual(user["persona_name"], "Test Player")
                    self.assertEqual(set(records), {"steam:510", "steam:511"})
                    first, second = self.store.games()
                    self.assertEqual((first["state"], first["last_played"], first["playtime_s"]),
                                     ("not_installed", 345, 900))
                    self.assertEqual((first["controller_support"], first["deck_rating"], first["players"], first["oslist"]),
                                     ("full", "verified", 2, "linux"))
                    self.assertEqual((second["playtime_s"], second["deck_rating"], second["controller_support"]),
                                     (3600, "playable", None))

    def test_controller_metadata_preserves_unknown_and_explicit_requirements(self):
        for fields, expected in (
                ({}, None),
                ({"controller_support": "unrecognized"}, None),
                ({"steam_deck_compatibility": {"category": "1"}}, None),
                ({"controllertagwizard": "1", "category": {"category_75": "1", "category_76": "1"}}, None),
                ({"controller_support": "none"}, "none"),
                ({"controller_support": "partial"}, "partial"),
                ({"category": {"category_28": "1"}}, "full"),
                ({"controller_support": "none", "category": {"category_18": "1"}}, "partial"),
                ({"controller_support": "none", "category": {"category_55": "1"}}, None),
                ({"controller_support": "none", "steam_deck_compatibility": {"category": "3"}}, None)):
            with self.subTest(fields=fields):
                self.appfields[511] = {"name": "Puzzle", "type": "Game", **fields}
                self.appinfo.write_bytes(apps(0x07564429, self.appfields))
                self.scan()
                self.assertEqual(self.store.game("steam:511")["controller_support"], expected)

    def test_legacy_unknown_controller_values_are_cleared_once_before_rescan(self):
        self.scan()
        with self.store.db:
            self.store.db.execute("UPDATE games SET controller_support='none' WHERE id='steam:511'")
            self.store.db.execute("PRAGMA user_version=1")
        migrated = Store(self.data, self.root / "builtin", steam_root=self.steam)
        self.addCleanup(migrated.db.close)
        self.assertIsNone(migrated.game("steam:511")["controller_support"])
        self.assertEqual(migrated.game("steam:510")["controller_support"], "full")
        self.appfields[511]["controller_support"] = "none"
        self.appinfo.write_bytes(apps(0x07564429, self.appfields))
        self.scan()
        reopened = Store(self.data, self.root / "builtin", steam_root=self.steam)
        self.addCleanup(reopened.db.close)
        self.assertEqual(reopened.game("steam:511")["controller_support"], "none")

    def test_user_switch_never_claims_global_packages(self):
        self.scan()
        self.login.write_text('"users" { "76561197960265771" { "MostRecent" "1" } }')
        other = self.steam / "userdata/43/config/localconfig.vdf"
        other.parent.mkdir(parents=True)
        other.write_text('"UserLocalConfigStore" {"Licenses" {"88" {}}}')
        self.assertEqual(set(self.scan()[1]), {"steam:514"})
        other.write_text('"UserLocalConfigStore" {}')
        self.assertEqual(self.scan()[1], {})
        self.assertEqual(self.store.steam_library_scope("76561197960265771"), "installed_only")
        reopened = Store(self.data, self.root / "builtin")
        self.addCleanup(reopened.db.close)
        self.assertEqual(reopened.steam_library_scope("76561197960265771"), "installed_only")
        self.assertEqual(reopened.steam_library_scope("76561197960265770"), "pending")

    def test_modern_cache_discovers_unplayed_games_and_refreshes_new_licenses(self):
        self.config.write_text('"UserLocalConfigStore" {}')
        self.appfields[517] = {"name": "New Test Game", "type": "Game"}
        self.appinfo.write_bytes(apps(0x07564429, self.appfields))
        self.pkg.write_bytes(packages(0x06565528, {0: [515], 77: [510, 511, 512, 513, 516],
                                                   88: [514], 99: [517]}))
        cache = self.config.with_name("licensecache")
        other = self.steam / "userdata/43/config/licensecache"
        other.parent.mkdir(parents=True)
        other.write_bytes(CACHE_43_88)
        cache.write_bytes(CACHE_42_77)
        inputs = steam.scan_inputs(self.steam)
        paths = {path for path, _, _ in inputs}
        self.assertIn(cache, paths)
        self.assertNotIn(other, paths)
        before = cache.stat().st_mtime_ns
        user, records = self.scan()
        self.assertEqual(self.store.steam_library_scope(user["steamid64"]), "owned")
        self.assertEqual(set(records), {"steam:510", "steam:511"})
        self.assertEqual({r["state"] for r in self.store.games()}, {"not_installed"})
        self.assertTrue(all(r["playtime_s"] == 0 and r["last_played"] is None for r in self.store.games()))
        self.assertEqual(cache.read_bytes(), CACHE_42_77)
        self.assertEqual(cache.stat().st_mtime_ns, before)

        cache.write_bytes(CACHE_42_77_99)
        changed = {path for path, _, _ in set(steam.scan_inputs(self.steam)) - set(inputs)}
        self.assertEqual(changed, {cache})
        self.assertEqual(set(self.scan()[1]), {"steam:510", "steam:511", "steam:517"})
        new = self.store.summary(self.store.game("steam:517"))
        self.assertEqual((new["state"], new["playtime_s"], new["last_played"]), ("not_installed", 0, None))

    def test_fresh_signin_waits_for_account_files(self):
        self.config.unlink()
        self.manifest(4)
        user, records = self.scan()
        self.assertEqual(set(records), {"steam:510"})
        self.assertEqual(self.store.steam_library_scope(user["steamid64"]), "pending")
        self.config.write_text('"UserLocalConfigStore" {}')
        self.scan()
        self.assertEqual(self.store.steam_library_scope(user["steamid64"]), "installed_only")
        self.config.with_name("licensecache").write_bytes(CACHE_42_77)
        self.assertEqual(set(self.scan()[1]), {"steam:510", "steam:511"})
        self.assertEqual(self.store.steam_library_scope(user["steamid64"]), "owned")

    def test_fresh_licensed_account_shows_manifest_while_product_files_arrive(self):
        self.config.unlink()
        self.config.with_name("licensecache").write_bytes(CACHE_42_77)
        self.manifest(1024, '"BytesDownloaded" "41" "BytesToDownload" "100"')
        originals = {path: path.read_bytes() for path in (self.appinfo, self.pkg)}
        for absent in ((self.appinfo,), (self.pkg,), (self.pkg, self.appinfo)):
            with self.subTest(absent=[p.name for p in absent]):
                for path in absent:
                    path.unlink()
                user, records = self.scan()
                self.assertEqual(set(records), {"steam:510"})
                self.assertEqual(self.store.steam_library_scope(user["steamid64"]), "pending")
                game = self.store.game("steam:510")
                title = "Pilots" if self.appinfo in absent else "Two Pilots"
                self.assertEqual((game["title"], game["state"], game["progress"]), (title, "downloading", .41))
                for path in absent:
                    path.write_bytes(originals[path])
        self.assertEqual(set(self.scan()[1]), {"steam:510", "steam:511"})
        self.assertEqual(self.store.steam_library_scope(user["steamid64"]), "owned")

    def test_missing_product_files_preserve_committed_library_even_after_restart(self):
        self.manifest(4)
        user, _ = self.scan()
        saved = self.store.games()
        for path in (self.appinfo, self.pkg):
            with self.subTest(absent=path.name):
                original = path.read_bytes()
                path.unlink()
                with self.assertRaisesRegex(ValueError, "product cache"):
                    self.scan()
                self.scanner = steam.Scanner()
                self.store = Store(self.data, self.root / "builtin", steam_root=self.steam)
                self.addCleanup(self.store.db.close)
                with self.assertRaisesRegex(ValueError, "product cache"):
                    self.scan()
                self.assertEqual(self.store.games(), saved)
                self.assertEqual(self.store.steam_library_scope(user["steamid64"]), "owned")
                path.write_bytes(original)
                self.scan()

    def test_account_switch_with_missing_product_file_keeps_only_installed_games(self):
        self.manifest(4)
        self.scan()
        self.assertEqual({r["id"] for r in self.store.games()}, {"steam:510", "steam:511"})
        self.login.write_text('"users" {"76561197960265771" {"MostRecent" "1"}}')
        other = self.steam / "userdata/43/config/licensecache"
        other.parent.mkdir(parents=True)
        other.write_bytes(CACHE_43_88)
        saved = self.pkg.read_bytes()
        self.pkg.unlink()
        user, records = self.scan()
        self.assertEqual(set(records), {"steam:510"})
        self.assertEqual(self.store.steam_library_scope(user["steamid64"]), "pending")
        self.assertEqual(self.store.steam_history(), [])
        self.pkg.write_bytes(saved)
        self.assertEqual(set(self.scan()[1]), {"steam:510", "steam:514"})
        self.assertEqual(self.store.steam_library_scope(user["steamid64"]), "owned")

    def test_expired_grant_loses_installable_games_but_keeps_installed_game_and_history(self):
        cache = self.config.with_name("licensecache")
        cache.write_bytes(CACHE_42_77)
        self.manifest(4)
        self.scan()
        self.assertEqual({row["id"] for row in self.store.games()}, {"steam:510", "steam:511"})
        cache.write_bytes(CACHE_42_EXPIRED_77_ACTIVE_88)
        self.scan()
        self.assertEqual({r["id"]: r["state"] for r in self.store.games()},
                         {"steam:510": "installed", "steam:514": "not_installed"})
        self.assertEqual([row["id"] for row in self.store.steam_history()], ["steam:511"])
        # A legacy list with flags for the same grants gives the same result.
        cache.unlink()
        self.config.write_text(self.config.read_text().replace('"77" {}', '"77" {"Flags" "8"} "88" {}'))
        self.scan()
        self.assertEqual({row["id"] for row in self.store.games()}, {"steam:510", "steam:514"})
        self.config.write_text(self.config.read_text().replace('"Flags" "8"', '"Flags" "truncated"'))
        with self.assertRaisesRegex(ValueError, "license flags"):
            self.scan()
        self.assertEqual({row["id"] for row in self.store.games()}, {"steam:510", "steam:514"})
        cache.write_bytes(CACHE_42_77)
        self.scan()
        self.assertEqual({row["id"] for row in self.store.games()}, {"steam:510", "steam:511"})

    def test_modern_cache_precedes_legacy_even_when_empty(self):
        self.config.write_text('"UserLocalConfigStore" {"Licenses" {"88" {}}}')
        cache = self.config.with_name("licensecache")
        cache.write_bytes(CACHE_42_77)
        self.assertEqual(set(self.scan()[1]), {"steam:510", "steam:511"})
        cache.write_bytes(CACHE_42_EMPTY)
        user, records = self.scan()
        self.assertEqual(records, {})
        self.assertEqual(self.store.steam_library_scope(user["steamid64"]), "owned")
        cache.unlink()
        self.assertEqual(set(self.scan()[1]), {"steam:514"})
        self.config.write_text('"UserLocalConfigStore" {}')
        self.assertEqual(self.scan()[1], {})
        self.assertEqual(self.store.steam_library_scope(user["steamid64"]), "installed_only")

    def test_switch_and_sign_out_never_read_another_account_cache(self):
        self.config.with_name("licensecache").write_bytes(CACHE_42_77)
        other = self.steam / "userdata/43/config/licensecache"
        other.parent.mkdir(parents=True)
        other.write_bytes(CACHE_43_88)
        self.assertEqual(set(self.scan()[1]), {"steam:510", "steam:511"})

        self.login.write_text('"users" {"76561197960265771" {"MostRecent" "1"}}')
        # Account 43 has a valid license cache but hasn't played a game yet.
        user, records = self.scan()
        self.assertEqual(set(records), {"steam:514"})
        self.assertEqual(self.store.steam_library_scope(user["steamid64"]), "owned")
        self.manifest(4)
        self.login.write_text('"users" {}')
        with patch.object(steam_binary, "licensed_packages", side_effect=AssertionError("signed-out cache read")):
            self.assertNotIn("licensecache", [p.name for p, _, _ in steam.scan_inputs(self.steam)])
            self.assertEqual(set(self.scan()[1]), {"steam:510"})
        self.assertEqual(self.store.game("steam:510")["state"], "installed")
        self.assertEqual(self.store.steam_library_scope(user["steamid64"]), "pending")

    def test_invalid_modern_cache_keeps_snapshot_until_valid_replacement(self):
        self.config.write_text('"UserLocalConfigStore" {"Licenses" {"88" {}}}')
        cache = self.config.with_name("licensecache")
        cache.write_bytes(CACHE_42_77)
        user, _ = self.scan()
        old_state = self.store.games()
        for invalid in (CACHE_42_77[:-1], b'not a license cache', CACHE_43_88):
            with self.subTest(size=len(invalid)):
                cache.write_bytes(invalid)
                with self.assertRaises(ValueError):
                    self.scan()
                self.assertEqual(self.store.games(), old_state)
                self.assertEqual(self.store.steam_library_scope(user["steamid64"]), "owned")
        # A new connection still sees the same committed account snapshot.
        reopened = Store(self.data, self.root / "builtin", steam_root=self.steam)
        self.addCleanup(reopened.db.close)
        self.assertEqual(reopened.games(), old_state)
        cache.write_bytes(CACHE_42_EMPTY)
        self.assertEqual(self.scan()[1], {})
        self.assertEqual(reopened.games(), [])

    def test_snapshot_survives_partial_files(self):
        manifest = self.manifest(4)
        self.scan()
        for file in (self.appinfo, self.pkg, self.config, self.login, manifest, self.steam / "steamapps/libraryfolders.vdf"):
            original = file.read_bytes()
            with self.subTest(file=file.name):
                file.write_bytes(original[:len(original) // 2])
                with self.assertRaises(ValueError):
                    self.scan()
                self.assertEqual({r["id"] for r in self.store.games()}, {"steam:510", "steam:511"})
                self.assertEqual(self.store.game("steam:510")["state"], "installed")
                file.write_bytes(original)
                self.scan()
        # Even validly closed structures must carry their required fields.
        manifest.write_text('"AppState" {"appid" "510" "StateFlags" "garbled"}')
        with self.assertRaises(ValueError):
            self.scan()
        self.assertEqual(self.store.game("steam:510")["state"], "installed")

    def test_malformed_table_index_and_oversize_rejected(self):
        raw = apps(0x07564429, {510: self.appfields[510]})
        self.appinfo.write_bytes(raw[:85] + u32(0xfffffff0) + raw[89:])
        with self.assertRaises(ValueError):
            dict(steam_binary.apps(self.appinfo, {510}))
        self.appinfo.write_bytes(u32(0x07564428) + u32(1) + u32(510) + u32(0xffffffff) + bytes(70))
        with self.assertRaises(ValueError):
            dict(steam_binary.apps(self.appinfo, {510}))

    def test_history_does_not_double_count_or_replace_newer_local_play(self):
        self.scan()
        self.scan()
        self.store.played("steam:510", seconds=30, started=True)
        self.config.write_text(self.config.read_text().replace('"15"', '"500"'))
        self.scan()
        first = self.store.games()[0]
        self.assertEqual(first["playtime_s"], 930)
        self.assertGreater(first["last_played"], 345)
        profile = self.store.profile_command("add_profile", {"name": "Second"}, False)["id"]
        self.store.profile_command("set_profile", {"id": profile}, False)
        self.scan()
        self.assertEqual(self.store.games()[0]["playtime_s"], 30_000)

    def test_modern_play_history_is_separate_from_library_and_promotes_once(self):
        self.config.write_text(self.config.read_text().replace('"Licenses" { "0" {} "77" {} }', '').replace(
            '"510" {', '"512" {"Playtime" "80"} "513" {"Playtime" "70"} "514" {"LastPlayed" "123"} '
            '"516" {"Playtime" "20"} "888" {"Playtime" "99"} "510" {'))
        self.scan()
        self.assertEqual(self.store.games(), [])
        self.assertEqual(self.store.storage()["games"], 0)
        self.assertEqual([(row["id"], row["state"], row["playtime_s"]) for row in self.store.steam_history()],
                         [("steam:511", "history_only", 3600), ("steam:510", "history_only", 900)])
        self.assertFalse(self.store.game("steam:510")["pinned"])
        self.assertEqual(list(self.store.missing_steam_covers()), ["steam:510", "steam:511"])
        reopened = Store(self.data, self.root / "builtin", steam_root=self.steam)
        self.addCleanup(reopened.db.close)
        self.assertEqual(len(reopened.steam_history()), 2)
        manifest = self.manifest(4)
        self.scan()
        self.assertEqual([(r["id"], r["playtime_s"]) for r in self.store.games()], [("steam:510", 900)])
        self.assertEqual([r["id"] for r in self.store.steam_history()], ["steam:511"])
        self.assertEqual(list(self.store.missing_steam_covers()), ["steam:510", "steam:511"])
        manifest.unlink()
        self.config.write_text(self.config.read_text().replace('"Software"', '"Licenses" {"77" {}} "Software"'))
        self.scan()
        self.assertEqual([r["state"] for r in self.store.games()], ["not_installed", "not_installed"])
        self.assertEqual(self.store.steam_history(), [])

    def test_modern_history_scoped_to_profile_and_account_including_shared_title(self):
        self.config.write_text(self.config.read_text().replace('"Licenses" { "0" {} "77" {} }', ''))
        self.scan()
        profile = self.store.profile_command("add_profile", {"name": "Other"}, False)["id"]
        self.store.profile_command("set_profile", {"id": profile}, False)
        self.assertEqual(self.store.steam_history(), [])
        with self.assertRaises(ValueError):
            self.store.game("steam:511")
        self.scan()
        self.assertEqual(self.store.steam_history()[0]["playtime_s"], 3600)
        self.login.write_text('"users" { "76561197960265771" { "MostRecent" "1" } }')
        other = self.steam / "userdata/43/config/localconfig.vdf"
        other.parent.mkdir(parents=True)
        other.write_text('"UserLocalConfigStore" {"Software" {"Valve" {"Steam" {"Apps" {'
                         '"511" {"Playtime" "1" "LastPlayed" "55"} }}}}}')
        self.assertTrue(self.store.forget_other_steam_account("76561197960265771"))
        self.assertEqual(self.store.steam_history(), [])
        self.scan()
        self.assertEqual([(r["id"], r["playtime_s"], r["last_played"]) for r in self.store.steam_history()],
                         [("steam:511", 60, 55)])
        self.store.clear_steam_owned()
        self.assertEqual(self.store.steam_history(), [])
        self.assertEqual(self.store.games(), [])

    def test_concurrent_history_migration_preserves_unattributed_and_native_records(self):
        self.store.db.close()
        with closing(sqlite3.connect(self.data / "meta/library.sqlite3")) as db:
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute("DROP TABLE history")
            db.execute("""
                CREATE TABLE history(profile TEXT REFERENCES profiles ON DELETE CASCADE, game TEXT NOT NULL,
                    last_played REAL, playtime_s REAL DEFAULT 0, play_count INTEGER DEFAULT 0,
                    save_cleared_at REAL, PRIMARY KEY(profile,game))
            """)
            db.executemany("INSERT INTO history VALUES ('default',?,555,9000,2,12)", [("steam:510",), ("dev:test",)])
            db.commit()
        start = threading.Barrier(2)

        def reopen():
            start.wait(timeout=4)
            reopened = Store(self.data, self.root / "builtin", steam_root=self.steam)
            try:
                return [tuple(r) for r in reopened.db.execute(
                    "SELECT game,account,playtime_s,save_cleared_at FROM history ORDER BY game")]
            finally:
                reopened.db.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            readers = [pool.submit(reopen) for _ in range(2)]
            for reader in readers:
                self.assertEqual(reader.result(timeout=6), [
                    ("dev:test", "", 9000, 12), ("steam:510", "unattributed", 9000, 12)])
        # An account that links after migration gets only its own Steam seed.
        self.store = Store(self.data, self.root / "builtin", steam_root=self.steam)
        self.addCleanup(self.store.db.close)
        self.scan()
        self.assertEqual(self.store.games()[0]["playtime_s"], 900)
        self.assertEqual(self.store.db.execute(
            "SELECT playtime_s FROM history WHERE account='unattributed'").fetchone()[0], 9000)

    def test_clear_save_while_linked_is_profile_local(self):
        self.scan()
        (self.store.dev / "test").mkdir()
        gid = self.store.register("test", "Test", True)
        save = self.store.save_dir(gid)
        save.mkdir(parents=True)
        (save / "checkpoint").write_text("1")
        self.assertTrue(self.store.clear_save(gid)["had_save"])
        row = self.store.db.execute("SELECT account,save_cleared_at FROM history WHERE game=?", (gid,)).fetchone()
        self.assertEqual(row["account"], "")
        self.assertGreater(row["save_cleared_at"], 0)
        with self.assertRaisesRegex(ValueError, "Steam"):
            self.store.clear_save("steam:510")
        self.assertEqual(self.store.summary(self.store.game("steam:510"))["playtime_s"], 900)

    def manifest(self, flags, counters=''):
        other = self.root / "drive two"
        apps_dir = other / "steamapps"
        apps_dir.mkdir(parents=True, exist_ok=True)
        folders = self.steam / "steamapps/libraryfolders.vdf"
        folders.parent.mkdir(exist_ok=True)
        folders.write_text(f'"libraryfolders" {{ "1" {{ "path" "{other}" }} }}')
        path = apps_dir / "appmanifest_510.acf"
        path.write_text(f'"AppState" {{ "appid" "510" "installdir" "Pilots" "name" "Pilots" '
                        f'"StateFlags" "{flags}" "SizeOnDisk" "12345" {counters} }}')
        return path

    def test_transfers_across_volumes_tools_and_uninstall(self):
        for flags, state in ((4, "installed"), (6, "installed"), (2, "queued"), (256, "downloading"),
                             (1024, "downloading"), (1048576, "downloading"), (2097152, "downloading"),
                             (4194304 | 4, "updating"), (256 | 4, "updating"), (512 | 1024 | 2, "paused"),
                             (512 | 1024 | 4, "paused"), (2048 | 4, "uninstalling")):
            with self.subTest(flags=flags):
                manifest = self.manifest(flags, '"BytesDownloaded" "27" "BytesToDownload" "100"')
                self.scan()
                row = self.store.games()[0]
                self.assertEqual((row["state"], row["download_bytes"], row["download_total"], row["size"]),
                                 (state, 27, 100, 12345))
                self.assertEqual(steam.manifest_state(self.steam, "510")["progress"], .27)
                self.assertEqual(row["update_needed"], bool(flags & 2))
                self.assertIs(row["fully_installed"], bool(flags & 4))
                self.assertIs(self.store.summary(self.store.game("steam:510"))["fully_installed"], bool(flags & 4))
                self.assertEqual(steam.background_work(self.steam), state not in ("installed", "paused") or flags == 6)
        self.manifest(2097152 | 4, '"BytesDownloaded" "0" "BytesToDownload" "0" "BytesStaged" "350" "BytesToStage" "400"')
        self.assertEqual(self.scan()[1]["steam:510"].progress, .875)
        manifest.unlink()
        self.assertIsNone(steam.manifest_state(self.steam, "510"))
        self.assertEqual(self.scan()[1]["steam:510"].state, "not_installed")
        self.manifest(4)
        self.scan()
        self.store.clear_steam_owned()
        self.assertEqual([r["id"] for r in self.store.games()], ["steam:510"])

    def test_manifest_precedes_its_product_metadata(self):
        self.appinfo.write_bytes(apps(0x07564429, {511: self.appfields[511]}))
        for flags, state in ((1024, "downloading"), (4, "installed")):
            manifest = self.manifest(flags, '"BytesDownloaded" "27" "BytesToDownload" "100"')
            rec = self.scan()[1]["steam:510"]
            self.assertEqual((rec.title, rec.state, rec.size, rec.progress), ("Pilots", state, 12345, .27))
            self.assertEqual(Path(rec.install_dir), manifest.parent / "common/Pilots")
            self.assertIsNone(rec.controller_support)
        manifest.write_text(manifest.read_text().replace('"name" "Pilots"', '"name" "Proton Experimental"'))
        self.assertNotIn("steam:510", self.scan()[1])
        self.manifest(4)
        self.appinfo.write_bytes(apps(0x07564429, self.appfields))
        self.assertEqual(self.scan()[1]["steam:510"].title, "Two Pilots")
        self.appinfo.write_bytes(apps(0x07564429, {510: {"name": "Pilots Tools", "type": "Tool"}}))
        self.assertNotIn("steam:510", self.scan()[1])

    def test_local_cover_precedes_downloaded_cover_and_discovery_promotes(self):
        art = self.cache / "librarycache/510/library_600x900.jpg"
        art.parent.mkdir(parents=True)
        art.touch()
        fallback = self.data / "steam-covers/510.jpg"
        fallback.parent.mkdir()
        fallback.touch()
        with patch("urllib.request.urlopen", side_effect=AssertionError):
            self.assertEqual(self.scan()[1]["steam:510"].cover, str(art))
        self.assertEqual(self.store.game("steam:291550")["state"], "store")
        self.appfields[291550] = {"name": "Brawlhalla", "type": "game", "controller_support": "partial"}
        self.pkg.write_bytes(packages(0x06565528, {77: [291550]}))
        self.appinfo.write_bytes(apps(0x07564429, self.appfields))
        self.scan()
        self.assertEqual(self.store.game("steam:291550")["state"], "not_installed")
        self.assertTrue(any(row["id"] == "steam:291550" for row in self.store.steam_free()))

    def test_cover_fallback_bounded_download_and_local_first_discovery(self):
        covers = self.data / "steam-covers"
        with patch("urllib.request.urlopen", side_effect=[io.BytesIO(b"x" * ((4 << 20) + 2)),
                                                        io.BytesIO(b"\xff\xd8\xffillustration")]) as fetch:
            cover = steam.cache_cover("312990", covers)
            self.assertEqual(fetch.call_count, 2)
            self.assertTrue(fetch.call_args.args[0].endswith("/header.jpg"))
            self.assertEqual(cover.read_bytes(), b"\xff\xd8\xffillustration")
        art = self.cache / "librarycache/312990_header.jpg"
        art.parent.mkdir()
        art.touch()
        self.assertEqual(self.store.game("steam:312990")["cover_file"], str(art))

    def test_v1_database_migrates_in_place(self):
        old = self.root / "old"
        meta = old / "meta"
        meta.mkdir(parents=True)
        with sqlite3.connect(meta / "library.sqlite3") as db:
            db.executescript("""
                CREATE TABLE games(id TEXT PRIMARY KEY, source TEXT, title TEXT, install_dir TEXT,
                                   cover TEXT, pinned INTEGER, size INTEGER);
                INSERT INTO games VALUES ('steam:510','steam','Cached','/old',null,1,200);
                PRAGMA user_version=1;
            """)
        migrated = Store(old, self.root / "builtin")
        self.addCleanup(migrated.db.close)
        self.assertEqual((migrated.games()[0]["title"], migrated.games()[0]["state"]), ("Cached", "installed"))
        self.assertIs(migrated.games()[0]["fully_installed"], True)
