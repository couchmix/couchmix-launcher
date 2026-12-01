#!/usr/bin/env python3
"""Opaque packs, the verified read-only view, session leases and storage policy."""

import email.utils
import errno
import hashlib
import json
import os
import socket
import ssl
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from fault_server import FaultServer
from test_library_store import FakeSupervisor
from library import packs, store


class Packs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sup = FakeSupervisor(self.tmp.name, sys.executable)
        self.sup.args.allow_private = True
        self.lib = store.Library(self.sup)
        self.pm = self.lib.packs
        self.events = []
        self.sup.pack_event = lambda gid, msg: self.events.append((gid, msg))
        self.http = FaultServer().start()
        self.addCleanup(self.http.stop)
        self.addCleanup(self.finish)
        self.gid = self.add_game("game1")

    def add_game(self, gid, release=1):
        self.lib.games[gid] = {"id": gid, "state": "installed", "release": release}
        os.makedirs(self.lib.dir(gid))
        return gid

    def finish(self):
        with self.sup.lock:
            self.pm.shutdown()
        self.wait(lambda: self.pm.transfer is None and self.pm.retiring is None)
        self.lib.writer.flush(5)

    @staticmethod
    def wait(pred):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            if pred():
                return
            time.sleep(0.01)
        raise AssertionError("pack worker did not reach expected state")

    def item(self, pid, body, delivery="on_demand", **attrs):
        path = "/" + pid
        self.http.put(path, body)
        return {"id": pid, "name": pid, "url": self.http.url(path),
                "sha256": hashlib.sha256(body).hexdigest(), "size": len(body),
                "delivery": delivery, "min_release": None, "order": 0, **attrs}

    def catalog(self, items, gid=None, limit=None, initial=False):
        with self.sup.lock:
            self.pm.reconcile_catalog(self.lib.games[gid or self.gid], {"items": items, "soft_max_bytes": limit}, initial)

    def cmd(self, cmd, gid=None, profile="default", **msg):
        with self.sup.lock:
            return self.pm.command(gid or self.gid, profile, cmd, msg)

    def work(self):
        with self.sup.lock:
            self.pm.next_tick = 0
            self.pm.tick()
        self.wait(lambda: self.pm.transfer is None)

    def row(self, pid, gid=None):
        return next(p for p in self.cmd("list", gid=gid)["packs"] if p["id"] == pid)

    def path(self, pid, gid=None):
        return Path(self.lib.dir(gid or self.gid), "packs", pid)

    def test_essential_then_urgent_then_prefetch(self):
        pre = self.item("later.zip", b"later", "prefetch")
        first = self.item("start", b"start", "essential")
        extra = self.item("extra", b"extra")
        future = self.item("future", b"future", "essential", min_release=2)
        self.catalog([pre, first, extra, future], initial=True)
        self.assertFalse(self.pm.can_launch(self.gid))
        self.assertFalse(self.pm.has_new(self.gid, "default"))
        self.assertFalse(self.cmd("cancel", id="start")["ok"])
        self.assertEqual("requires_update", self.cmd("request", ids=["future"])["error"])
        self.cmd("request", ids=["extra"], urgent=True)
        self.work()
        self.assertTrue(self.pm.can_launch(self.gid))
        self.assertEqual(b"start", self.path("start").read_bytes())
        self.work()
        self.work()
        self.assertEqual(["/start", "/extra", "/later.zip"], [r["path"] for r in self.http.requests()])
        self.assertFalse(self.path("future").exists())
        self.lib.games[self.gid]["release"] = 2
        self.assertFalse(self.pm.can_launch(self.gid))

    def test_cancel_then_resume_never_exposes_partial(self):
        body = b"world" * 100000
        item = self.item("level", body, "prefetch")
        self.http.script("/level", {"kind": "stall", "after": 64000, "seconds": 0.2})
        self.catalog([item], initial=True)
        with self.sup.lock:
            self.pm.tick()
        part = Path(self.pm._partial(self.gid, item))
        self.wait(lambda: part.exists() and part.stat().st_size >= 64000)
        self.assertFalse(self.path("level").exists())
        self.cmd("cancel", id="level")
        self.wait(lambda: self.pm.transfer is None)
        self.assertEqual("not_installed", self.row("level")["state"])
        self.assertEqual(64000, part.stat().st_size)
        self.cmd("request", ids=["level"])
        self.work()
        self.assertEqual("bytes=64000-", self.http.requests("/level")[-1]["range"])
        self.assertEqual(body, self.path("level").read_bytes())
        self.assertFalse(part.exists())
        self.assertTrue(any(m.get("event") == "pack_ready" for _, m in self.events))
        self.cmd("remove", id="level")
        self.work()
        self.assertFalse(self.path("level").exists())

    def test_urgent_request_interrupts_background_transfer(self):
        body = b"later" * 100000
        background = self.item("later", body, "prefetch")
        urgent = self.item("now", b"now")
        self.sup.args.download_stall = 20
        self.http.script("/later", {"kind": "stall", "after": 2048, "seconds": 15})
        self.catalog([background, urgent])
        with self.sup.lock:
            self.pm.tick()
        part = Path(self.pm._partial(self.gid, background))
        self.wait(lambda: part.exists() and part.stat().st_size == 2048)
        self.cmd("request", ids=["now"], urgent=True)
        self.wait(lambda: self.pm.transfer is None)
        self.work()
        self.assertEqual(b"now", self.path("now").read_bytes())
        self.assertFalse(self.path("later").exists())
        self.work()
        self.assertEqual("bytes=2048-", self.http.requests("/later")[-1]["range"])
        self.assertEqual(body, self.path("later").read_bytes())

    def test_urgent_request_interrupts_header_wait(self):
        self.sup.args.download_stall = 20
        self.catalog([self.item("later", b"later", "prefetch"), self.item("now", b"now")])
        self.http.script("/later", {"delay": 15})
        with self.sup.lock:
            self.pm.tick()
        self.wait(lambda: self.http.requests("/later"))
        self.cmd("request", ids=["now"], urgent=True)
        self.wait(lambda: self.pm.transfer is None)
        self.work()
        self.assertEqual(b"now", self.path("now").read_bytes())

    def test_urgent_request_bypasses_stalled_lookup_without_reusing_partial(self):
        old = self.item("old", b"old", "prefetch", url=self.http.url("/old", host="old.test"))
        now = self.item("now", b"now")
        following = self.item("following", b"next", url=self.http.url("/following", host="next.test"))
        self.catalog([old, now, following])
        gates = {host: (threading.Event(), threading.Event()) for host in ("old.test", "next.test")}
        resolve = socket.getaddrinfo

        def gated(host, *args):
            if host in gates:
                started, released = gates[host]
                started.set()
                if not released.wait(5):
                    raise TimeoutError("resolver gate was never released")
                host = "127.0.0.1"
            return resolve(host, *args)

        with patch.object(socket, "getaddrinfo", side_effect=gated):
            try:
                with self.sup.lock:
                    self.pm.tick()
                self.assertTrue(gates["old.test"][0].wait(2))
                self.cmd("request", ids=["now"], urgent=True)
                self.work()
                self.assertEqual(b"now", self.path("now").read_bytes())
                self.assertIsNotNone(self.pm.retiring)
                self.cmd("request", ids=["old", "following"], urgent=True)
                with self.sup.lock:
                    self.pm.tick()
                    active = self.pm.transfer
                self.assertTrue(gates["next.test"][0].wait(2))
                self.assertFalse(self.path("old").exists())
                gates["old.test"][1].set()
                self.wait(lambda: self.pm.retiring is None)
                self.assertIs(self.pm.transfer, active)
                self.assertFalse(self.http.requests("/old"))
                gates["next.test"][1].set()
                self.wait(lambda: self.pm.transfer is None)
                self.work()
                self.assertEqual(["/now", "/following", "/old"], [r["path"] for r in self.http.requests()])
                self.assertEqual(b"old", self.path("old").read_bytes())
            finally:
                for _, release in gates.values():
                    release.set()

    def test_urgent_batch_keeps_matching_inflight_prefetch(self):
        self.catalog([self.item("later", b"later", "prefetch"), self.item("extra", b"extra")])
        self.http.script("/later", {"delay": 0.2})
        with self.sup.lock:
            self.pm.tick()
        self.wait(lambda: self.http.requests("/later"))
        self.cmd("request", ids=["extra", "later"], urgent=True)
        self.wait(lambda: self.pm.transfer is None)
        self.assertEqual(b"later", self.path("later").read_bytes())
        self.work()
        self.assertEqual(["/later", "/extra"], [r["path"] for r in self.http.requests()])

    def test_catalog_switches_active_prefetch_to_on_demand(self):
        pack = self.item("later", bytes(8192), "prefetch")
        self.catalog([pack])
        self.http.script("/later", {"kind": "stall", "after": 2048, "seconds": 15})
        with self.sup.lock:
            self.pm.tick()
        partial = Path(self.pm._partial(self.gid, pack))
        self.wait(lambda: partial.exists() and partial.stat().st_size == 2048)
        self.catalog([{**pack, "delivery": "on_demand"}])
        self.wait(lambda: self.pm.transfer is None)
        self.work()
        self.assertEqual("not_installed", self.row("later")["state"])
        self.cmd("request", ids=["later"])
        self.work()
        self.assertEqual("bytes=2048-", self.http.requests("/later")[-1]["range"])
        self.assertEqual("installed", self.row("later")["state"])

    def test_prefetch_retries_after_backoff_across_restart(self):
        self.catalog([self.item("a", b"a", "prefetch"), self.item("b", b"b", "prefetch")])
        self.http.script("/a", {"kind": "status", "code": 503, "retry_after": 60},
                         {"kind": "short", "after": 0})
        before = time.time()
        self.work()
        row = self.row("a")
        self.assertEqual("publisher_unavailable", row["error_kind"])
        self.assertGreaterEqual(row["retry_at"], before + 60)
        self.assertTrue(self.lib.writer.flush(5))
        self.lib.games[self.gid] = json.loads(Path(self.lib.record_path(self.gid)).read_text())
        self.pm = packs.PackManager(self.lib)
        self.pm.recover()
        self.work()
        self.assertEqual(["/a", "/b"], [r["path"] for r in self.http.requests()])

        entry = self.lib.games[self.gid]["pack_cache"]["a"]
        entry["retry_at"] = time.time() - 1
        before = time.time()
        self.work()
        self.assertEqual("interrupted", self.row("a")["error_kind"])
        self.assertGreaterEqual(self.row("a")["retry_at"], before + 2 * packs.RETRY_INITIAL)
        entry["retry_at"] = time.time() - 1
        self.work()
        self.assertEqual("installed", self.row("a")["state"])
        self.assertIsNone(self.row("a")["retry_at"])
        self.assertFalse(entry.get("retry_delay"))

    def test_cancel_clears_retry_and_explicit_request_resumes(self):
        self.catalog([self.item("later", b"later", "prefetch")])
        back_online = int(time.time()) + 60
        self.http.script("/later", {"kind": "status", "code": 429,
                                    "retry_after": email.utils.formatdate(back_online, usegmt=True)})
        self.work()
        self.assertGreaterEqual(self.row("later")["retry_at"], back_online)
        self.cmd("cancel", id="later")
        self.work()
        self.assertIsNone(self.row("later")["retry_at"])
        self.assertEqual(1, len(self.http.requests("/later")))
        self.cmd("request", ids=["later"])
        self.work()
        self.assertEqual("installed", self.row("later")["state"])

    def test_legacy_unclassified_errors_recover_only_eligible_automatic_deliveries(self):
        items = [self.item("retry", b"r", "prefetch"), self.item("keep", b"k", "essential"),
                 self.item("hidden", b"h", "prefetch"), self.item("future", b"f", "essential", min_release=2),
                 self.item("manual", b"m")]
        self.catalog(items)
        rec = self.lib.games[self.gid]
        for item in items:
            rec["pack_cache"][item["id"]]["error"] = "connection interrupted"
        rec["pack_cache"]["keep"]["error_kind"] = "invalid_pack"
        rec["pack_cache"]["hidden"]["suppressed"] = True
        self.pm.recover()
        self.work()
        self.work()
        self.assertEqual(["/retry"], [r["path"] for r in self.http.requests()])
        self.assertEqual("failed", self.row("keep")["state"])
        self.assertEqual("failed", self.row("manual")["state"])
        self.assertEqual("not_installed", self.row("hidden")["state"])
        self.assertEqual("requires_update", self.row("future")["state"])
        self.lib.writer.flush(5)
        saved = json.loads(Path(self.lib.record_path(self.gid)).read_text())
        self.assertNotIn("error", saved["pack_cache"]["future"])

    def test_dns_and_tls_failures_and_essential_retry(self):
        self.catalog([self.item("base", b"base", "essential")])
        with patch.object(socket, "getaddrinfo", side_effect=socket.gaierror(socket.EAI_AGAIN, "offline")):
            self.work()
        self.assertEqual("offline", self.row("base")["error_kind"])
        self.assertGreater(self.row("base")["retry_at"], time.time())
        self.pm.retry_essential(self.gid)
        cert_error = ssl.SSLCertVerificationError("bad certificate")
        cert_error.verify_code, cert_error.verify_message = 10, "expired certificate"
        with patch.object(packs.fetch, "build_opener") as opener:
            opener.return_value.open.side_effect = urllib.error.URLError(cert_error)
            self.work()
        self.assertEqual("secure_connection_failed", self.row("base")["error_kind"])
        self.assertIsNone(self.row("base")["retry_at"])
        self.work()
        self.assertFalse(self.http.requests("/base"))
        self.pm.retry_essential(self.gid)
        self.work()
        self.assertTrue(self.pm.can_launch(self.gid))

    def test_periodic_writeback_before_download_completes(self):
        body = bytes(4 * packs.fetch.CHUNK)
        self.catalog([self.item("first", body, "essential")])
        sizes = []
        with (patch.object(packs.fetch, "SYNC_EVERY", packs.fetch.CHUNK),
              patch.object(packs.fetch, "fdatasync", side_effect=lambda fd: sizes.append(os.fstat(fd).st_size))):
            self.work()
        self.assertGreaterEqual(len(sizes), 2)
        self.assertLess(sizes[0], len(body))
        self.assertEqual(body, self.path("first").read_bytes())

    def test_writeback_enospc_does_not_block_other_packs(self):
        self.catalog([self.item("a", bytes(2048), "essential"), self.item("b", b"b", "prefetch")])
        with (patch.object(packs.fetch, "SYNC_EVERY", 1024),
              patch.object(packs.fetch, "fdatasync", side_effect=OSError(errno.ENOSPC, "out of space"))):
            self.work()
        self.assertEqual("no_space", self.row("a")["error_kind"])
        self.assertIsNone(self.row("a")["retry_at"])
        self.work()
        self.assertEqual(["/a", "/b"], [r["path"] for r in self.http.requests()])
        self.assertEqual(b"b", self.path("b").read_bytes())

    def test_impossible_size_preserves_existing_cache(self):
        small = self.item("small", b"keep", "prefetch")
        self.catalog([small])
        self.work()
        large = self.item("big", b"data", "prefetch", size=1 << 62)
        self.catalog([small, large])
        self.work()
        self.assertEqual("failed", self.row("big")["state"])
        self.assertIn("too large", self.row("big")["error"])
        self.assertFalse(self.http.requests("/big"))
        self.assertEqual(b"keep", self.path("small").read_bytes())

    def test_bad_replacement_keeps_verified_version(self):
        old = self.item("chapter", b"old", "prefetch")
        self.catalog([old], initial=True)
        self.work()
        revised = self.item("chapter", b"new", "prefetch")
        self.http.put("/chapter", b"bad")
        self.catalog([revised])
        self.work()
        self.assertEqual(b"old", self.path("chapter").read_bytes())
        self.assertEqual("failed", self.row("chapter")["state"])
        self.assertEqual(old["sha256"], self.row("chapter")["installed_sha256"])
        self.assertIn("SHA-256", self.row("chapter")["error"])
        self.assertFalse(Path(self.pm._partial(self.gid, revised)).exists())
        self.http.put("/chapter", b"new")
        self.cmd("request", ids=["chapter"])
        self.cmd("pin", id="chapter")
        self.work()
        self.assertEqual(b"old", self.path("chapter").read_bytes())
        self.pm.release_session(self.gid)
        self.work()
        self.assertEqual(b"new", self.path("chapter").read_bytes())
        self.cmd("pin", id="chapter")
        self.catalog([])
        self.assertTrue(self.path("chapter").exists())
        self.cmd("unpin", id="chapter")
        self.assertFalse(self.path("chapter").exists())

    def test_declared_size_and_network_policy(self):
        item = self.item("chapter", b"level", "essential")
        self.http.script("/chapter", {"kind": "chunked", "extra": 1})
        self.catalog([item], initial=True)
        self.work()
        self.assertEqual("failed", self.row("chapter")["state"])
        self.assertIsNone(self.row("chapter")["installed_sha256"])
        self.assertFalse(self.path("chapter").exists())
        self.sup.args.allow_private = False
        self.pm.retry_essential(self.gid)
        self.work()
        self.assertIn("non-public", self.row("chapter")["error"])
        self.sup.args.allow_private = True
        self.pm.retry_essential(self.gid)
        self.work()
        self.assertTrue(self.pm.can_launch(self.gid))

    def test_recovery_and_profile_badges(self):
        first = self.item("first", b"hello", "essential")
        second = self.item("second", b"world")
        third = self.item("third", b"new")
        self.catalog([first], initial=True)
        self.work()
        self.catalog([first, second])
        self.assertTrue(self.pm.has_new(self.gid, "default"))
        self.catalog([first, second, third])
        self.pm.mark_seen(self.gid, "default", ["second"])
        self.assertTrue(self.row("third")["new"])
        self.pm.mark_seen(self.gid, "default")
        self.assertFalse(self.pm.has_new(self.gid, "default"))
        self.assertTrue(self.pm.has_new(self.gid, "player2"))
        self.lib.writer.flush(5)
        self.lib.games[self.gid] = json.loads(Path(self.lib.record_path(self.gid)).read_text())
        self.pm = packs.PackManager(self.lib)
        self.pm.recover()
        self.assertTrue(self.pm.can_launch(self.gid))
        self.assertFalse(self.pm.has_new(self.gid, "default"))
        replaced = self.path("replacement")
        replaced.write_bytes(b"other")
        replaced.replace(self.path("first"))
        self.pm.recover()
        self.assertFalse(self.path("first").exists())
        self.assertFalse(self.pm.can_launch(self.gid))
        self.pm.delete_profile("default")
        self.assertTrue(self.pm.has_new(self.gid, "default"))

    def test_in_game_view_and_pin_acknowledge_only_that_chapter_and_player(self):
        self.catalog([], initial=True)
        self.catalog([self.item("opening", b"open"), self.item("ending", b"end")])
        self.assertFalse(self.cmd("mark_seen")["ok"])
        self.assertFalse(self.cmd("pin", id="opening")["ok"])
        self.cmd("request", ids=["opening"])
        self.work()
        self.assertTrue(self.row("opening")["new"])
        self.assertTrue(self.cmd("pin", id="opening")["ok"])
        self.assertFalse(self.row("opening")["new"])
        self.assertTrue(self.row("ending")["new"])
        self.assertTrue(self.cmd("mark_seen", ids=["ending"])["ok"])
        self.assertFalse(self.pm.has_new(self.gid, "default"))
        self.assertTrue(all(p["new"] for p in self.cmd("list", profile="player2")["packs"]))

    def test_pressure_grace_soft_limits_pins_and_profile_priorities(self):
        other = self.add_game("game2")
        body = b"s" * 1024
        ids = ["current", "finished", "shared", "base"]
        first = [self.item(pid, body, "essential" if pid == "base" else "prefetch") for pid in ids]
        self.catalog(first, limit=2048)
        self.catalog([self.item("other", body, "prefetch")], gid=other)
        for _ in range(5):
            self.work()
        self.cmd("pin", id="current")
        self.cmd("set_priority", id="finished", priority=0.4)
        self.cmd("set_priority", id="shared", priority=0.1)
        self.cmd("set_priority", profile="player2", id="shared", priority=1)
        self.cmd("set_priority", gid=other, id="other", priority=0)
        self.assertFalse(self.cmd("remove", id="current")["ok"])
        self.sup.running_game_id = lambda: self.gid

        all_paths = [self.path(i) for i in ids] + [self.path("other", other)]
        blocks = {p: p.stat().st_blocks * 512 for p in all_paths}

        def free(_):
            return sum(size for p, size in blocks.items() if not p.exists())
        with patch.object(packs.fetch, "free_bytes", side_effect=free):
            self.assertIsNone(self.pm.request_space(1024))
            self.assertEqual("storage_pressure", self.events[-1][1]["event"])
            self.assertTrue(self.path("finished").exists())
            self.pm.pressure_deadline = time.monotonic() - 1
            self.assertTrue(self.pm.request_space(1024))
            self.assertFalse(self.path("finished").exists())
            self.assertTrue(self.path("shared").exists())
            self.assertTrue(self.path("other", other).exists())
            need_pinned_too = sum(blocks[self.path(i)] for i in ("current", "finished", "shared"))
            need_pinned_too += blocks[self.path("other", other)]
            self.assertIsNone(self.pm.request_space(need_pinned_too))
            self.pm.pressure_deadline = 0
            self.assertIs(self.pm.request_space(need_pinned_too), False)
            self.assertTrue(all(self.path(i).exists() for i in ("current", "shared", "base")))
            self.assertTrue(self.path("other", other).exists())

    def test_unattainable_request_preserves_cache_and_allows_smaller_download(self):
        keep = self.item("keep", b"offline chapter", "prefetch")
        partial = self.item("paused", b"p", size=8 << 20)
        self.catalog([keep, partial])
        self.work()
        part = Path(self.pm._partial(self.gid, partial))
        # A sparse resumable file looks much larger than the space it owns.
        with part.open("wb") as f:
            f.write(b"saved")
            f.truncate(4 << 20)
        initial_free = 1024
        allocated = (self.path("keep").stat().st_blocks + part.stat().st_blocks) * 512
        big = self.item("big", b"b", "essential", size=initial_free + allocated + 1)
        small = self.item("small", b"s", "prefetch")
        self.catalog([keep, partial, big, small])
        with patch.object(packs.fetch, "free_bytes", return_value=initial_free):
            self.work()
            self.assertEqual("failed", self.row("big")["state"])
            self.assertIn("free space", self.row("big")["error"])
            self.assertTrue(any(e.get("event") == "pack_failed" and e["id"] == "big" for _, e in self.events))
            self.work()
        self.assertFalse(self.http.requests("/big"))
        self.assertEqual(b"s", self.path("small").read_bytes())
        self.assertEqual(b"offline chapter", self.path("keep").read_bytes())
        self.assertEqual(4 << 20, part.stat().st_size)

    def test_new_session_gets_grace_and_global_eviction_spares_running_game_first(self):
        other = self.add_game("game2")
        self.catalog([self.item("one", b"a", "prefetch")])
        self.catalog([self.item("two", b"b", "prefetch")], gid=other)
        self.work()
        self.work()
        self.cmd("set_priority", id="one", priority=1)
        self.cmd("set_priority", id="two", gid=other, priority=0)
        with patch.object(packs.fetch, "free_bytes", side_effect=lambda _: int(not self.path("one").exists())):
            self.sup.running_game_id = lambda: self.gid
            self.assertIsNone(self.pm.request_space(1))
            self.pm.pressure_deadline = 0
            self.pm.release_session(self.gid)
            self.sup.running_game_id = lambda: other
            self.assertIsNone(self.pm.request_space(1))
            self.assertEqual([self.gid, other], [gid for gid, e in self.events if e["event"] == "storage_pressure"])
            self.pm.pressure_deadline = 0
            self.assertTrue(self.pm.request_space(1))
        self.assertFalse(self.path("one").exists())
        self.assertTrue(self.path("two", other).exists())

    def test_idle_pressure_can_partially_replenish_reserve(self):
        keep = self.item("essential", b"x", "essential")
        drop = self.item("optional", b"x", "prefetch")
        self.catalog([keep, drop])
        self.work()
        self.work()
        allocated = self.path("optional").stat().st_blocks * 512
        self.sup.args.download_reserve = allocated * 2
        self.pm.next_space_check = 0
        with patch.object(packs.fetch, "free_bytes", side_effect=lambda _: 0 if self.path("optional").exists() else allocated):
            self.work()
        self.assertTrue(self.path("essential").exists())
        self.assertFalse(self.path("optional").exists())

    def test_cross_catalog_cancellation_and_game_removal(self):
        item = self.item("obsolete", b"a" * 2048, "essential")
        self.http.script("/obsolete", {"delay": 0.2})
        self.catalog([item])
        with self.sup.lock:
            self.pm.tick()
        self.wait(lambda: self.http.requests("/obsolete"))
        self.pm.remove_game(self.gid)
        old = Path(self.lib.dir(self.gid))
        old.rename(old.with_name("removed"))
        self.add_game(self.gid)
        self.wait(lambda: self.pm.transfer is None)
        self.assertFalse(self.path("obsolete").exists())
        self.assertFalse(self.lib.games[self.gid].get("pack_cache"))


if __name__ == "__main__":
    unittest.main()
