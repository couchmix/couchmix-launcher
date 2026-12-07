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
