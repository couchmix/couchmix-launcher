"""Exercise release selection, range resumption and supervisor update guards."""
import contextlib
import fcntl
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from library.store import Store
from updater import releases
from updater.service import UpdateService


class Updates(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root / "games")
        self.addCleanup(self.store.close)
        self.sup = Mock(lock=threading.RLock(), game=None)
        self.sup.library.store = self.store
        self.sup.library.installing = {}
        self.service = UpdateService(self.sup, system=self.root)
        self.service.release = {"BOARD": "pi5", "SLOT": "A", "LAYOUT": "ab", "VERSION": "1.1.0-beta.4"}
        labels = self.root / "dev/disk/by-partlabel"
        labels.mkdir(parents=True)
        for name in ("ROOT_A", "ROOT_B", "DATA", "COUCHMIX"):
            (labels / name).touch()

    def test_command_policy_and_independent_channel(self):
        cmd = self.service.command
        self.assertTrue(cmd("update_status", {})["update"]["eligible"])
        self.assertTrue(cmd("update_set_channel", {"channel": "beta"})["ok"])
        self.assertEqual(self.service.setting("update_channel"), "beta")
        self.assertEqual(self.store.default_channel(), "stable")
        self.service.state = "ready"
        self.sup.library.installing["game"] = {}
        self.assertEqual(cmd("update_apply", {})["error"], "install_in_progress")
        self.sup.library.installing.clear()
        with (self.store.locks / "demo.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(cmd("update_apply", {})["error"], "install_in_progress")
        with (self.store.meta / "update-install.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)
            self.assertEqual(cmd("update_apply", {})["error"], "install_in_progress")
        (self.root / "run").mkdir()
        (self.root / "run/couchmix-dev-override").touch()
        self.assertEqual(cmd("update_check", {})["error"], "dev_override")
        self.service.release.pop("LAYOUT")
        self.assertEqual(cmd("update_check", {})["error"], "dev_console")

    def test_fallback_and_verification_block(self):
        s = self.service
        s.root = {"state": "pending_boot", "target_slot": "A"}
        self.assertTrue(s.blocked())
        self.assertEqual(s.status()["state"], "verifying")
        s.root.update(state="rolled_back", failed_version="1.2.0", attempt="first")
        self.assertFalse(s.blocked())
        self.assertFalse(s.status()["rollback"]["seen"])
        self.assertTrue(s.command("update_ack_rollback", {})["ok"])
        self.assertTrue(s.status()["rollback"]["seen"])
        s.root["attempt"] = "second"
        self.assertFalse(s.status()["rollback"]["seen"])

    def test_selection_compares_signed_versions_and_skips_incompatible_releases(self):
        docs = {}
        rows = [{"tag_name": "images-111", "assets": []}]
        for tag in ["v1.0.0", "v1.2.0", "v1.3.0", "v1.2.1-rc.2"]:
            version = tag[1:]
            base = "couchmix-ota-pi5-" + tag
            doc = {"version": version, "tag": tag, "board": "pi5", "asset": base + ".tar.zst",
                   "min_from_version": "1.2.0" if tag == "v1.3.0" else None}
            name = base + "-manifest.json"
            rows.append({"tag_name": tag, "assets": [{"name": n} for n in (name, name + ".sig", doc["asset"])]})
            docs[name] = json.dumps(doc).encode()
            docs[name + ".sig"] = b"signature"
        client = Mock()
        client.api.return_value = rows
        client.fetch.side_effect = lambda url, **kwargs: docs[url.rsplit("/", 1)[1]]
        with patch.object(releases, "verify_manifest", side_effect=lambda raw, *_: json.loads(raw)):
            def choose(channel, installed="1.1.0-beta.4", failed=None):
                result = releases.candidate(client, "pi5", installed, channel, None, failed)
                return result[0]["version"] if result else None
            self.assertEqual(choose("stable"), "1.2.0")
            self.assertEqual(choose("beta"), "1.2.1-rc.2")
            self.assertEqual(choose("beta", failed="1.2.1-rc.2"), "1.2.0")
            self.assertIsNone(choose("stable", installed="2.0.0-beta.1"))
            self.assertEqual(choose("stable", installed="1.2.0-dev.2"), "1.2.0")

    def test_resume_partial_and_reject_bad_ranges_and_digests(self):
        data = b"updating a small test image"
        digest = hashlib.sha256(data).hexdigest()
        doc = {"sha256": digest, "size": len(data)}
        path = self.root / (digest + ".part")
        path.write_bytes(data[:4])
        client = Mock()
        @contextlib.contextmanager
        def request(url, range_start, timeout):
            self.assertEqual(url, "canonical")
            self.assertEqual(range_start, 4)
            stream = io.BytesIO(data[4:])
            stream.status = 206
            stream.headers = headers
            yield stream
        client.request = request
        headers = {"Content-Range": "bytes 3-7/8"}
        with self.assertRaisesRegex(ValueError, "resume position"):
            releases.download(client, "canonical", self.root, doc, lambda: False, lambda _: None)
        headers["Content-Range"] = f"bytes 4-{len(data)-1}/{len(data)}"
        self.assertEqual(releases.download(client, "canonical", self.root, doc, lambda: False,
                                           lambda _: None).read_bytes(), data)
        path.write_bytes(b"X" * len(data))
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            releases.download(client, "canonical", self.root, doc, lambda: False, lambda _: None)
        self.assertFalse(path.exists())
