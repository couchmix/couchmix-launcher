"""Exercise the actual supervisor socket with a large synthetic library."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from library.registry import Record
from supervisor import library_protocol
from supervisor.couchmix_supervisor import Supervisor, arg_parser


class LibraryProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.s = Supervisor(arg_parser().parse_args(["--data", str(root / "data"), "--steam-root", str(root / "Steam"),
                                                     "--builtins", str(root / "games"), "--no-scope", "--focus", "none"]))
        self.addCleanup(self.s.store.db.close)
        self.account = "76561197960266003"
        self.login = self.s.args.steam_root / "config/loginusers.vdf"
        self.login.parent.mkdir(parents=True)
        self.login.write_text(f'"users" {{"{self.account}" {{"MostRecent" "1" "PersonaName" "Sample Player"}}}}')
        self.s.refresh_account()
        self.path = root / "test.sock"
        self.server = await asyncio.start_unix_server(self.s.client, path=self.path)
        self.addAsyncCleanup(self.server.wait_closed)
        self.addCleanup(self.server.close)

    async def connect(self):
        reader, writer = await asyncio.open_unix_connection(self.path, limit=library_protocol.FRAME_BYTES)
        self.addAsyncCleanup(writer.wait_closed)
        self.addCleanup(writer.close)
        return reader, writer

    def seed(self, count):
        records, history = {}, {}
        for i in range(count):
            app = i + 330000
            gid = f"steam:{app}"
            state = "history_only" if i % 2 else "not_installed"
            records[gid] = Record(gid, "steam", f"Synthetic couch game {i}", "",
                                  f"/home/couchmix/couchmix/steam-covers/{app}.jpg", False, 0,
                                  state=state, controller_support="full", deck_rating="playable")
            history[gid] = (123, 360)
        self.s.store.sync_steam(records, history, account=self.account, scope="owned")

    async def test_large_library_arrives_atomically_in_bounded_frames(self):
        self.seed(16000)
        reader, writer = await self.connect()
        writer.write(b'{"cmd":"library","chunks":true}\n')
        sections = {section: [] for section in library_protocol.SECTIONS}
        total = index = 0
        async with asyncio.timeout(30):
            while line := await reader.readline():
                self.assertLessEqual(len(line), library_protocol.FRAME_BYTES)
                total += len(line)
                msg = json.loads(line)
                if msg.get("event") == "library_chunk":
                    self.assertEqual(msg["index"], index)
                    index += 1
                    sections[msg["section"]].extend(msg["rows"])
                elif msg.get("reply_to") == "library":
                    self.assertTrue(msg["ok"])
                    self.assertEqual(msg["chunk_count"], index)
                    self.assertFalse(set(sections).intersection(msg))
                    break
        self.assertGreater(total, 8 << 20)
        self.assertEqual((len(sections["games"]), len(sections["steam_history"])), (8000, 8000))
        self.assertEqual(len({r["id"] for r in sections["games"] + sections["steam_history"]}), 16000)

    async def test_same_socket_controls_and_account_or_profile_invalidation(self):
        self.seed(2200)
        original = library_protocol.frames
        second = (await self.s.command("add_profile", {"name": "Second"}))["id"]
        for changed in ("profile", "account"):
            reader, writer = await self.connect()
            release = threading.Event()

            def delay_final(*args):
                for final, payload in original(*args):
                    if final:
                        if not release.wait(10):
                            raise ValueError("test timed out")
                    yield final, payload

            with self.subTest(changed=changed), patch.object(library_protocol, "frames", delay_final):
                try:
                    writer.write(b'{"cmd":"library","chunks":true}\n')
                    first = json.loads(await asyncio.wait_for(reader.readline(), 5))
                    self.assertEqual(first["event"], "library_chunk")
                    # The remaining frames may be draining. Control actions still
                    # execute immediately on this connection.
                    command = {"cmd": "set_profile", "id": second} if changed == "profile" else {"cmd": "status"}
                    writer.write(library_protocol.encode(command))
                    async with asyncio.timeout(5):
                        while (reply := json.loads(await reader.readline())).get("reply_to") != command["cmd"]:
                            self.assertNotEqual(reply.get("reply_to"), "library")
                    self.assertTrue(reply["ok"])
                    if changed == "account":
                        self.login.write_text('"users" {}')
                finally:
                    release.set()
                async with asyncio.timeout(5):
                    while (reply := json.loads(await reader.readline())).get("reply_to") != "library":
                        continue
                self.assertEqual(reply["reason"], "snapshot_changed")
            writer.close()
            await writer.wait_closed()

    async def test_final_reply_contains_current_handoff_after_home(self):
        self.seed(2200)
        reader, writer = await self.connect()
        original = library_protocol.frames
        release = threading.Event()
        self.s.steam.operation = self.s.steam.visible = "link"

        def delay_final(*args):
            for final, payload in original(*args):
                if final and not release.wait(10):
                    raise ValueError("test timed out")
                yield final, payload

        with patch.object(library_protocol, "frames", delay_final):
            try:
                writer.write(b'{"cmd":"library","chunks":true}\n')
                first = json.loads(await asyncio.wait_for(reader.readline(), 5))
                self.assertEqual(first["event"], "library_chunk")
                writer.write(b'{"cmd":"home"}\n')
                async with asyncio.timeout(5):
                    while json.loads(await reader.readline()).get("reply_to") != "home":
                        continue
            finally:
                release.set()
            async with asyncio.timeout(5):
                while (final := json.loads(await reader.readline())).get("reply_to") != "library":
                    continue
            self.assertTrue(final["ok"])
            self.assertIsNone(final["steam_pending"])
            self.assertIsNone(final["steam_handoff"])

    async def test_existing_peers_receive_their_original_library_reply(self):
        self.seed(4)
        reader, writer = await self.connect()
        writer.write(b'{"cmd":"library"}\n{"cmd":"status"}\n')
        response = json.loads(await asyncio.wait_for(reader.readline(), 5))
        self.assertEqual(response["reply_to"], "library")
        self.assertEqual((len(response["games"]), len(response["steam_history"])), (2, 2))
        self.assertNotIn("chunk_count", response)
        self.assertEqual(json.loads(await reader.readline())["reply_to"], "status")

    async def test_art_backfill_batches_updates_and_preserves_legacy_notifications(self):
        store = self.s.store
        self.s.steam.marker.touch()
        acf = self.s.args.steam_root / "steamapps/appmanifest_510.acf"
        acf.parent.mkdir(parents=True, exist_ok=True)
        acf.write_text('"AppState" {"appid" "510" "StateFlags" "4" "name" "Test Game" "installdir" "TestGame"}')
        expected = {row["id"] for row in store.steam_free()} | {"steam:510"}
        modern, modern_writer = await self.connect()
        legacy, legacy_writer = await self.connect()
        for reader, writer, chunks in ((modern, modern_writer, True), (legacy, legacy_writer, False)):
            writer.write(library_protocol.encode({"cmd": "library", "chunks": chunks}))
            async with asyncio.timeout(5):
                while json.loads(await reader.readline()).get("reply_to") != "library":
                    continue

        def synthetic_cover(appid, folder):
            folder.mkdir(exist_ok=True)
            path = folder / f"{appid}.jpg"
            path.write_bytes(b"synthetic cover")
            return path

        with (patch("supervisor.couchmix_supervisor.STEAM_SCAN_INTERVAL", .01),
              patch("library.steam.cache_cover", synthetic_cover)):
            scanner = asyncio.create_task(self.s.scan())
            try:
                async with asyncio.timeout(5):
                    for reader in (modern, legacy):
                        first = json.loads(await reader.readline())
                        self.assertEqual(first["event"], "library_changed")
                        self.assertNotIn("covers", first)
                    updated = json.loads(await modern.readline())
                    self.assertEqual(set(updated["covers"]), expected)
                    old = json.loads(await legacy.readline())
                    self.assertEqual(old["event"], "library_changed")
                    self.assertNotIn("covers", old)
            finally:
                self.s.stop.set()
                self.s.rescan.set()
                await scanner
        # A reconnect can recover every cover from the committed library.
        snapshot = store.read_library(self.account)
        all_art = {row["id"]: row["cover_file"] for row in snapshot["games"] + snapshot["steam_free"]}
        self.assertEqual({gid: all_art[gid] for gid in expected}, updated["covers"])

    async def test_completed_covers_respect_current_art_account_and_profile(self):
        self.seed(2)
        store = self.s.store
        owned, history = "steam:330000", "steam:330001"
        self.assertEqual(store.set_cached_steam_cover(owned, "/new/cover.jpg"), store.game(owned)["cover"])
        with store.db:
            store.db.execute("UPDATE games SET cover=NULL WHERE id=?", (owned,))
        art = self.s.args.steam_root / "appcache/librarycache"
        art.mkdir(parents=True)
        official_owned = art / "330000_library_600x900.jpg"
        official_owned.touch()
        self.assertEqual(store.set_cached_steam_cover(owned, "/new/cover.jpg"), str(official_owned))
        self.assertEqual(store.game(owned)["cover"], str(official_owned))
        second = (await self.s.command("add_profile", {"name": "Second"}))["id"]
        await self.s.command("set_profile", {"id": second})
        self.assertIsNone(store.set_cached_steam_cover(history, "/new/history.jpg"))
        self.login.write_text('"users" {}')
        self.s.refresh_account()
        self.assertIsNone(store.set_cached_steam_cover(owned, "/new/cover.jpg"))
        # Curated discoveries are public across profiles. Keep Steam's own art
        # if it landed while the CDN request was in flight.
        free = store.steam_free()[0]["id"]
        appid = free.partition(":")[2]
        official = art / f"{appid}_library_600x900.jpg"
        official.touch()
        self.assertEqual(store.set_cached_steam_cover(free, "/new/store.jpg"), str(official))

    async def test_storage_walk_leaves_same_socket_controls_responsive(self):
        reader, writer = await self.connect()
        writer.write(b'{"cmd":"library","chunks":true}\n')
        async with asyncio.timeout(5):
            while json.loads(await reader.readline()).get("reply_to") != "library":
                continue
        started, release = threading.Event(), threading.Event()
        original = self.s.store._save_sizes

        def delay_sizes(*args, **kwargs):
            started.set()
            if not release.wait(5):
                raise ValueError("test timed out")
            return original(*args, **kwargs)

        with patch.object(self.s.store, "_save_sizes", delay_sizes):
            try:
                writer.write(b'{"cmd":"storage"}\n')
                self.assertTrue(await asyncio.to_thread(started.wait, 3))
                writer.write(b'{"cmd":"home"}\n')
                reply = json.loads(await asyncio.wait_for(reader.readline(), 2))
                self.assertEqual(reply["reply_to"], "home")
                self.assertTrue(reply["ok"])
            finally:
                release.set()
            reply = json.loads(await asyncio.wait_for(reader.readline(), 2))
            self.assertEqual(reply["reply_to"], "storage")
            self.assertTrue(reply["ok"])
            self.assertIsInstance(reply["caches_bytes"], int)
