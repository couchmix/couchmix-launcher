#!/usr/bin/env python3
"""The store's writer thread, in process, with os.fsync made slow: the
supervisor's lock and the library commands don't wait for the disk, the
newest version of a record wins, directory syncs are coalesced and ordered,
and a fetch worker starts only once its record is on disk.

  python3 tests/test_library_store.py -v     (from spike/; stdlib only)
"""

import argparse
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest

from test_library_kit import MiB

from library import store, urls

STALL = 10.0

# Stands in for fetch.py: says what record it found on disk when it
# started, as an "offline" failure, which the store keeps on the record.
FAKE_WORKER = """#!/usr/bin/env python3
import json, os, sys
a = sys.argv
lib, gid = a[a.index("--library") + 1], a[a.index("--id") + 1]
try:
    with open(os.path.join(lib, gid, "game.json")) as f:
        seen = json.load(f)["state"]
except OSError:
    seen = "missing"
print(json.dumps({"state": "failed", "error": {"kind": "offline", "retryable": True, "detail": seen}}))
"""


class Events:
    def __init__(self):
        self.lock = threading.Lock()
        self.got = []

    def write(self, kind, /, **fields):
        with self.lock:
            self.got.append({"kind": kind, **fields})

    def kinds(self, kind):
        with self.lock:
            return [e for e in self.got if e["kind"] == kind]


class FakeSupervisor:
    """What Library uses of the supervisor."""

    def __init__(self, root, worker):
        d = {k: os.path.join(root, k) for k in ("library", "downloads", "saves", "results", "run")}
        for p in d.values():
            os.makedirs(p)
        self.args = argparse.Namespace(
            library=d["library"], downloads=d["downloads"], saves=d["saves"], results=d["results"],
            runtime_dir=d["run"], profile="default", fetch_python=worker, scope=False,
            download_stall=3.0, download_reserve=0, fetch_cpu_weight=20, fetch_memory_max="512M")
        self.lock = threading.RLock()
        self.events = Events()
        self.sent = []
        self.failures = {}
        self.max_cart = 256 * MiB
        self.mem_budget = 1024 * MiB

    def broadcast(self, msg, droppable=False):
        self.sent.append(msg)

    def running_game_id(self):
        return None

    def keepalive(self):
        pass


class SlowDisk:
    """os.fsync and os.replace, logged in order; fsync waits while stalled
    (until a time, or while the gate is closed)."""

    def __init__(self):
        self.log = []
        self.until = 0.0
        self.gate = threading.Event()
        self.gate.set()
        self.real_fsync, self.real_replace = os.fsync, os.replace

    def install(self):
        os.fsync, os.replace = self.fsync, self.replace

    def uninstall(self):
        os.fsync, os.replace = self.real_fsync, self.real_replace

    def fsync(self, fd):
        st = os.fstat(fd)
        while time.monotonic() < self.until:
            time.sleep(0.01)
        self.gate.wait()
        self.real_fsync(fd)
        self.log.append(("fsync", "dir" if stat.S_ISDIR(st.st_mode) else "file", st.st_ino))

    def replace(self, src, dst, **kw):
        self.real_replace(src, dst, **kw)
        self.log.append(("replace", dst))

    def dir_syncs(self, path):
        ino = os.stat(path).st_ino
        return [i for i, e in enumerate(self.log) if e == ("fsync", "dir", ino)]

    def replaces(self, path):
        return [i for i, e in enumerate(self.log) if e == ("replace", path)]


class WriterTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="m3lib-store-")
        worker = os.path.join(self.root, "fake-fetch")
        with open(worker, "w") as f:
            f.write(FAKE_WORKER)
        os.chmod(worker, 0o755)
        self.sup = FakeSupervisor(self.root, worker)
        self.lib = store.Library(self.sup)
        self.disk = SlowDisk()
        self.disk.install()

    def tearDown(self):
        self.disk.uninstall()
        self.disk.gate.set()
        shutil.rmtree(self.root, ignore_errors=True)

    def url(self, name):
        return f"http://127.0.0.1:9/{name}.wasc"

    def game(self, name, state="not_installed", cart=False):
        """A game put straight into the library, on disk and flushed."""
        url = urls.normalize(self.url(name))
        gid = urls.game_id(url)
        os.makedirs(self.lib.dir(gid))
        rec = self.lib.new_record(url, url, gid)
        rec["state"] = state
        if cart:
            with open(self.lib.cart(gid), "wb") as f:
                f.write(b"cart")
            rec["size"] = 4
        with self.sup.lock:
            self.lib.games[gid] = rec
            self.lib.write(rec)
        self.assertTrue(self.lib.writer.flush(10))
        return gid

    def on_disk(self, gid):
        try:
            with open(self.lib.record_path(gid)) as f:
                return json.load(f)
        except FileNotFoundError:
            return None

    def cmd(self, name, **msg):
        """A command as the supervisor runs it, under its lock; and how long
        it took."""
        t = time.monotonic()
        with self.sup.lock:
            r = getattr(self.lib, "cmd_" + name)(msg)
        return r, time.monotonic() - t

    def hold_the_writer(self, gid):
        """Close the gate and give the writer a write of gid to be stuck
        in, so what's queued next waits behind it."""
        self.disk.gate.clear()
        with self.sup.lock:
            self.lib.write(self.lib.games[gid])
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with self.lib.writer.cond:
                if not self.lib.writer.queue:
                    return
            time.sleep(0.01)
        self.fail("the writer didn't take the write")

    def wait_download_end(self, timeout=15):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.sup.lock:
                if self.lib.dl is None:
                    return True
            time.sleep(0.02)
        return False

    def test_the_lock_and_commands_dont_wait_for_a_10s_fsync_stall(self):
        a = self.game("a", "installed", cart=True)
        save = self.lib.save_path(a)
        os.makedirs(os.path.dirname(save))
        with open(save, "wb") as f:
            f.write(b"progress")
        # A thread doing what the supervisor's watchdog does: take the lock
        # every 50 ms. It would wait out the stall if anyone held the lock
        # across an fsync.
        waits, stop = [], threading.Event()

        def watchdog():
            while not stop.is_set():
                t = time.monotonic()
                with self.sup.lock:
                    waits.append(time.monotonic() - t)
                time.sleep(0.05)
        threading.Thread(target=watchdog, daemon=True).start()

        t0 = time.monotonic()
        self.disk.until = t0 + STALL
        took = []
        r, dt = self.cmd("add", url=self.url("b"))
        took.append(dt)
        self.assertEqual((r["ok"], r["started"]), (True, True))
        b = r["id"]
        for name, msg in (("clear_save", {"id": a}), ("uninstall", {"id": a}), ("download", {"id": a})):
            r, dt = self.cmd(name, **msg)
            took.append(dt)
            self.assertNotEqual(r.get("error"), "disk_error", r)
        while time.monotonic() - t0 < STALL - 1:
            for name, msg in (("library", {}), ("game", {"id": b}), ("game", {"id": a}), ("storage", {})):
                r, dt = self.cmd(name, **msg)
                took.append(dt)
                self.assertTrue(r["ok"], (name, r))
            time.sleep(0.05)
        # Memory answers; the disk hasn't caught up, and the worker for b
        # hasn't started without its record there.
        g = self.cmd("game", id=b)[0]["game"]
        self.assertEqual(g["state"], "downloading")
        self.assertEqual(self.cmd("game", id=a)[0]["game"]["state"], "not_installed")
        self.assertEqual(self.cmd("game", id=a)[0]["game"]["save"]["state"], "cleared")
        self.assertIsNone(self.on_disk(b))
        self.assertEqual(self.on_disk(a)["state"], "installed")  # the old version, whole
        self.assertIsNone(self.lib.dl.proc)
        busy = self.cmd("download", id=a)[0]
        self.assertEqual((busy["ok"], busy["error"], busy["busy"]), (False, "busy", b))

        self.assertTrue(self.lib.writer.flush(30))
        self.assertGreaterEqual(time.monotonic() - t0, STALL - 0.5, "the stall didn't happen")
        self.assertTrue(self.wait_download_end())
        stop.set()
        self.assertLess(max(took), 0.25, f"a command waited: {max(took):.2f} s")
        self.assertLess(max(waits), 0.25, f"the lock was held {max(waits):.2f} s")
        # The worker found b's record on disk, saying downloading.
        with self.sup.lock:
            self.assertEqual(self.lib.games[b]["error"]["detail"], "downloading")
        self.lib.writer.flush(10)
        self.assertEqual(self.on_disk(b)["error"]["detail"], "downloading")
        self.assertEqual(self.on_disk(a)["state"], "not_installed")
        self.assertFalse(os.path.exists(self.lib.cart(a)))
        print(f"\n  {STALL:.0f} s stall: {len(took)} commands, slowest {max(took) * 1000:.1f} ms; "
              f"lock waits up to {max(waits) * 1000:.2f} ms", file=sys.stderr)

    def test_newest_version_wins_and_directory_syncs_coalesce(self):
        a = self.game("a")
        saves = os.path.dirname(self.lib.save_path(a))
        os.makedirs(saves)
        self.disk.log.clear()
        self.hold_the_writer(a)  # the first version, under way
        with self.sup.lock:
            rec = self.lib.games[a]
            for i in range(1, 21):
                rec["play_count"] = i
                self.lib.write(rec)
                self.lib.writer.dirty(saves)  # as clear_save does
        self.disk.gate.set()
        self.assertTrue(self.lib.writer.flush(10))
        self.assertEqual(self.on_disk(a)["play_count"], 20)
        path = self.lib.record_path(a)
        # One version under way when the gate closed, then the 20 queued
        # as one write, the newest.
        self.assertEqual(len(self.disk.replaces(path)), 2, self.disk.log)
        self.assertEqual(sum(1 for e in self.disk.log if e[:2] == ("fsync", "file")), 2)
        self.assertLessEqual(len(self.disk.dir_syncs(self.lib.dir(a))), 2)
        self.assertEqual(len(self.disk.dir_syncs(saves)), 1)
        self.assertEqual(os.listdir(self.lib.dir(a)), ["game.json"])

    def test_a_cart_unlink_is_durable_before_the_record_says_so(self):
        a = self.game("a", "installed", cart=True)
        self.disk.log.clear()
        self.assertTrue(self.cmd("uninstall", id=a)[0]["ok"])
        self.assertTrue(self.lib.writer.flush(10))
        synced = self.disk.dir_syncs(self.lib.dir(a))
        renamed = self.disk.replaces(self.lib.record_path(a))
        self.assertTrue(synced and renamed, self.disk.log)
        self.assertLess(synced[0], renamed[0], "the record landed before the cart's unlink was synced")
        self.assertEqual(self.on_disk(a)["state"], "not_installed")

    def test_a_write_doesnt_move_ahead_of_a_barrier(self):
        a, b = self.game("a"), self.game("b")
        seen = []
        self.hold_the_writer(b)
        with self.sup.lock:
            rec = self.lib.games[a]
            rec["play_count"] = 1
            self.lib.write(rec)
            self.lib.writer.after(lambda: seen.append(self.on_disk(a)["play_count"]))
            rec["play_count"] = 2
            self.lib.write(rec)
        self.disk.gate.set()
        self.assertTrue(self.lib.writer.flush(10))
        self.assertEqual(seen, [1])
        self.assertEqual(self.on_disk(a)["play_count"], 2)

    def test_remove_drops_a_queued_write(self):
        # The old record's write, queued behind a barrier so nothing can
        # replace it, would otherwise land in the directory of the same
        # game added again.
        a, b = self.game("a"), self.game("b")
        self.disk.log.clear()
        self.hold_the_writer(b)
        with self.sup.lock:
            old = self.lib.games[a]
            old["play_count"] = 5
            self.lib.write(old)
            self.lib.writer.after(lambda: None)
            self.assertTrue(self.lib.cmd_remove({"id": a})["ok"])
            os.makedirs(self.lib.dir(a))
            new = self.lib.new_record(old["url"], old["normalized_url"], a)
            self.lib.games[a] = new
            self.lib.write(new)
        self.disk.gate.set()
        self.assertTrue(self.lib.writer.flush(10))
        self.assertEqual(len(self.disk.replaces(self.lib.record_path(a))), 1, self.disk.log)
        self.assertNotIn("play_count", self.on_disk(a), "the old record's")
        self.assertEqual(sorted(os.listdir(self.lib.root)), sorted([a, b]))  # the trash emptied
        self.assertEqual(self.sup.events.kinds("record_write_failed"), [])

    def test_cancel_before_the_worker_starts(self):
        self.disk.gate.clear()
        r, _ = self.cmd("add", url=self.url("b"))
        b = r["id"]
        r, dt = self.cmd("cancel_download", id=b)
        self.assertTrue(r["ok"])
        self.assertLess(dt, 0.25)
        with self.sup.lock:
            self.assertIsNone(self.lib.dl)
            self.assertEqual(self.lib.games[b]["state"], "not_installed")
        self.assertEqual([m["state"] for m in self.sup.sent if m.get("event") == "download"],
                         ["connecting", "cancelled"])
        self.disk.gate.set()
        self.assertTrue(self.lib.writer.flush(10))
        self.assertEqual(self.sup.events.kinds("download_start"), [])
        self.assertEqual(self.on_disk(b)["state"], "not_installed")

    def test_a_failed_write_is_logged_and_the_writer_goes_on(self):
        a, b = self.game("a"), self.game("b")
        os.chmod(self.lib.dir(a), 0o500)
        try:
            if os.access(self.lib.dir(a), os.W_OK):
                self.skipTest("running as root: permissions don't stop a write")
            with self.sup.lock:
                self.lib.write(self.lib.games[a])
                self.lib.games[b]["play_count"] = 7
                self.lib.write(self.lib.games[b])
            self.assertTrue(self.lib.writer.flush(10))
        finally:
            os.chmod(self.lib.dir(a), 0o755)
        self.assertEqual([e["id"] for e in self.sup.events.kinds("record_write_failed")], [a])
        self.assertEqual(self.on_disk(b)["play_count"], 7)


if __name__ == "__main__":
    unittest.main()
