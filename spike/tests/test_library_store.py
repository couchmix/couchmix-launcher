#!/usr/bin/env python3
"""The store's writer thread, in process, with os.fsync made slow: the
supervisor's lock and the library commands don't wait for the disk, the
newest version of a record wins, directory syncs are coalesced and ordered,
and a fetch worker starts only once its record is on disk. A download
stopped part way keeps what it got, however it was stopped, until Discard
download, and verifying is slowed while a game is in front. And the
installed tree (milestone 021): a launch checks it without reading it, an
install the record doesn't know is adopted from its installed.json, half
of one is taken away, a tree that changed is taken out, refusals for the
format and runtime are judged again at a start, and a wasm cart from
before is deleted.

  python3 tests/test_library_store.py -v     (from spike/; stdlib only)
"""

import argparse
import json
import os
import shutil
import signal
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from test_library_kit import DEFAULT_MANIFEST, SPIKE, MiB, cart

from library import store, urls, validate
from runner import network_policy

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

# Stands in for fetch.py for what a download that runs a while does
# (FAKE_MODE): "hold" keeps a part and its sidecar and runs until SIGTERM
# ("cancelled", as the real one says for any SIGTERM); "install" waits for
# <id>.go in downloads/, then installs a cart as the real one does (the
# tree, installed.json, the download deleted); "install_quiet" does the
# same and dies before it says so. FAKE_LOG gets its --front-flag.
HOLD_WORKER = """#!/usr/bin/env python3
import hashlib, json, os, signal, sys, time
sys.path.insert(0, os.environ["FAKE_SPIKE"])
from library import validate
a = sys.argv
lib, dl, gid = (a[a.index(k) + 1] for k in ("--library", "--downloads", "--id"))
mode, log = os.environ["FAKE_MODE"], os.environ["FAKE_LOG"]
def note(what):
    with open(log, "a") as f:
        f.write(what + "\\n")
note(a[a.index("--front-flag") + 1] if "--front-flag" in a else "none")
def term(*_):
    print(json.dumps({"state": "cancelled", "got": 1000, "total": 5000}), flush=True)
    sys.exit(3)
signal.signal(signal.SIGTERM, term)
part, side = os.path.join(dl, gid + ".part"), os.path.join(dl, gid + ".json")
with open(part, "wb") as f:
    f.write(b"x" * 1000)
with open(side, "w") as f:
    json.dump({"url": "u", "etag": '"e"', "total": 5000}, f)
print(json.dumps({"state": "downloading", "got": 1000, "total": 5000}), flush=True)
if mode.startswith("install"):
    while not os.path.exists(os.path.join(dl, gid + ".go")):
        time.sleep(0.02)
    with open(os.environ["FAKE_CART"], "rb") as f:
        data = f.read()
    with open(part, "wb") as f:
        f.write(data)
    sha = hashlib.sha256(data).hexdigest()
    res = validate.validate(part)
    validate.extract(part, os.path.join(lib, gid, "root.part"))
    os.rename(os.path.join(lib, gid, "root.part"), os.path.join(lib, gid, "root"))
    with open(os.path.join(lib, gid, "installed.json"), "w") as f:
        json.dump({"size": len(data), "sha256": sha, "etag": '"e"', "validation": res}, f)
    os.unlink(part)
    os.unlink(side)
    os.unlink(os.path.join(dl, gid + ".go"))
    if mode == "install_quiet":
        os._exit(9)
    print(json.dumps({"state": "installed", "size": len(data), "sha256": sha, "etag": '"e"',
                      "validation": res}), flush=True)
    sys.exit(0)
while True:
    time.sleep(0.05)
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
        self.caps = dict(validate.CAPS)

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


def install(lib, gid, data, **fields):
    """data installed as the fetch worker installs it: the tree, and its
    installed.json. Returns (the validation, the archive's sha256)."""
    path = os.path.join(lib.downloads, gid + ".cmx")
    with open(path, "wb") as f:
        f.write(data)
    res = validate.validate(path)
    assert res["ok"], res
    validate.extract(path, lib.cart(gid))
    sha = validate.sha256_file(path)
    os.unlink(path)
    with open(lib.installed_path(gid), "w") as f:
        json.dump({"size": len(data), "sha256": sha, "etag": '"e"', "last_modified": None,
                   "installed_at": 1700000000.0, "validation": res, **fields}, f)
    return res, sha


class StoreCase(unittest.TestCase):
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
        return f"http://127.0.0.1:9/{name}.cmx"

    def game(self, name, state="not_installed", cart=False):
        """A game put straight into the library, on disk and flushed; with
        cart, installed as the fetch worker would."""
        url = urls.normalize(self.url(name))
        gid = urls.game_id(url)
        os.makedirs(self.lib.dir(gid))
        rec = self.lib.new_record(url, url, gid)
        rec["state"] = state
        if cart:
            data = globals()["cart"]()
            res, sha = install(self.lib, gid, data)
            self.lib.apply_validation(rec, res)
            rec.update(size=len(data), sha256=sha)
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



class NetworkGrants(StoreCase):
    def tearDown(self):
        self.disk.gate.set()
        self.lib.writer.flush(10)
        super().tearDown()

    def network_game(self):
        gid = self.game("network")
        rec = self.lib.games[gid]
        rec["endpoints"] = [{"host": "scores.example.com", "port": 443, "proto": "tcp"}]
        self.lib.normalize_network(rec)
        self.lib.write(rec)
        self.assertTrue(self.lib.writer.flush(10))
        return gid, rec

    def request(self, gid, allow, **fields):
        results, done = [], threading.Event()
        def reply(result):
            results.append(result)
            done.set()
        msg = {"id": gid, "allow": allow,
               "expected_policy_hash": self.lib.games[gid]["network_policy_hash"], **fields}
        with self.sup.lock:
            immediate = self.lib.cmd_set_network(msg, reply)
        return immediate, results, done

    def test_receipt_follows_file_and_directory_sync_and_preserves_other_edits(self):
        gid, rec = self.network_game()
        self.hold_the_writer(gid)
        immediate, results, done = self.request(gid, True)
        self.assertIsNone(immediate)
        self.assertFalse(done.is_set())
        self.assertIsNone(rec["network"])
        self.assertIsNone(rec["network_grant_hash"])
        self.assertFalse(network_policy.grant_matches(rec, rec["network_policy_hash"]))
        rec["name"] = "changed during sync"
        self.lib.write(rec)
        self.assertEqual(self.request(gid, False)[0]["error"], "busy")
        self.assertEqual(self.cmd("remove", id=gid)[0]["error"], "busy")
        self.disk.gate.set()
        self.assertTrue(done.wait(10))
        self.assertTrue(results[0]["ok"])
        self.assertEqual(results[0]["network_grant_hash"], rec["network_policy_hash"])
        self.assertTrue(self.lib.writer.flush(10))
        self.assertEqual(self.on_disk(gid)["name"], "changed during sync")
        self.assertEqual(self.on_disk(gid)["network"], "allow")
        replaces = self.disk.replaces(self.lib.record_path(gid))
        self.assertTrue(any(i > replaces[-2] for i in self.disk.dir_syncs(self.lib.dir(gid))))

    def test_directory_sync_failure_is_not_a_successful_grant(self):
        gid, rec = self.network_game()
        with mock.patch.object(store, "fsync_dir_strict", side_effect=OSError("disk failed")):
            _, results, done = self.request(gid, True)
            self.assertTrue(done.wait(10))
        self.assertEqual(results[0]["error"], "storage_error")
        self.assertIsNone(rec["network"])
        self.assertIsNone(rec["network_grant_hash"])

    def test_stale_hash_never_queues_a_choice(self):
        gid, rec = self.network_game()
        immediate, results, done = self.request(gid, True, expected_policy_hash="sha256:old")
        self.assertEqual((immediate["error"], immediate["id"]), ("policy_changed", gid))
        self.assertFalse(done.is_set())
        self.assertNotIn(gid, self.lib.network_pending)

    def test_policy_change_during_sync_cannot_commit_old_approval(self):
        gid, rec = self.network_game()
        self.hold_the_writer(gid)
        _, results, done = self.request(gid, True)
        rec["endpoints"][0]["port"] = 444
        self.lib.normalize_network(rec)
        self.lib.write(rec)
        self.disk.gate.set()
        self.assertTrue(done.wait(10))
        self.assertEqual(results[0]["error"], "policy_changed")
        self.assertIsNone(rec["network"])
        self.assertTrue(self.lib.writer.flush(10))
        self.assertEqual(self.on_disk(gid)["endpoints"][0]["port"], 444)
        self.assertIsNone(self.on_disk(gid)["network"])

    def test_live_denial_revokes_before_write_and_ack(self):
        gid, rec = self.network_game()
        _, _, allowed = self.request(gid, True)
        self.assertTrue(allowed.wait(10))
        callbacks = []
        self.sup.running_game_id = lambda: gid
        self.sup.revoke_game_network = lambda game, callback: callbacks.append(callback)
        _, results, done = self.request(gid, False)
        self.assertEqual(len(callbacks), 1)
        self.assertFalse(done.is_set())
        self.assertEqual(rec["network"], "allow")
        callbacks[0]()
        self.assertTrue(done.wait(10))
        self.assertEqual((results[0]["ok"], rec["network"]), (True, "deny"))

    def test_reordering_keeps_bound_grant_and_legacy_approval_is_reset(self):
        gid, rec = self.network_game()
        _, _, done = self.request(gid, True)
        self.assertTrue(done.wait(10))
        rec["endpoints"] *= 2
        rec["endpoints"][0] = {**rec["endpoints"][0], "host": "SCORES.example.com."}
        self.lib.normalize_network(rec)
        self.assertEqual(rec["network"], "allow")
        self.assertEqual(len(rec["endpoints"]), 1)
        rec.pop("network_grant_hash")
        self.lib.normalize_network(rec)
        self.assertIsNone(rec["network"])


class WriterTest(StoreCase):
    def test_the_lock_and_commands_dont_wait_for_a_10s_fsync_stall(self):
        a = self.game("a", "installed", cart=True)
        save = self.lib.save_path(a)  # a directory, the game's /save
        os.makedirs(save)
        with open(os.path.join(save, "progress.sav"), "wb") as f:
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
        self.assertFalse(os.path.exists(self.lib.installed_path(a)))
        self.assertEqual(sorted(os.listdir(self.lib.root)), sorted([a, b]), "the tree's trash emptied")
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

    def test_a_trees_removal_is_durable_before_the_record_says_so(self):
        a = self.game("a", "installed", cart=True)
        self.disk.log.clear()
        self.assertTrue(self.cmd("uninstall", id=a)[0]["ok"])
        # Out of the game's directory at once, deleted on the writer's
        # thread: a big tree is tens of thousands of unlinks.
        self.assertEqual(os.listdir(self.lib.dir(a)), ["game.json"])
        self.assertTrue(self.lib.writer.flush(10))
        synced = self.disk.dir_syncs(self.lib.dir(a))
        renamed = self.disk.replaces(self.lib.record_path(a))
        self.assertTrue(synced and renamed, self.disk.log)
        self.assertLess(synced[0], renamed[0], "the record landed before the tree's removal was synced")
        self.assertEqual(self.on_disk(a)["state"], "not_installed")
        self.assertEqual(self.sup.events.kinds("uninstalled")[0]["removed_cart"], True)
        self.assertEqual(sorted(os.listdir(self.lib.root)), [a])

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

    def test_a_cancel_before_the_worker_starts_keeps_an_earlier_part(self):
        # A part from an earlier try is there: Cancel is a pause, and
        # Resume picks it up. Discard download is what deletes it.
        self.disk.gate.clear()
        r, _ = self.cmd("add", url=self.url("c"))
        c = r["id"]
        with open(self.lib.part(c), "w") as f:
            f.write("x" * 100)
        with open(self.lib.sidecar(c), "w") as f:
            json.dump({"url": "u", "etag": '"e"', "total": 400}, f)
        r, _ = self.cmd("cancel_download", id=c)
        self.assertTrue(r["ok"])
        with self.sup.lock:
            self.assertEqual(self.lib.games[c]["partial"], {"got": 100, "total": 400})
        self.assertEqual(sorted(os.listdir(self.lib.downloads)), sorted([c + ".part", c + ".json"]))
        self.disk.gate.set()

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



class KeptDownloads(StoreCase):
    """A download stopped part way keeps what it got, whoever stopped it:
    the player's Cancel is the console's pause, and a shutdown stops the
    worker's scope alongside the supervisor. Discard download, after a
    question, is what deletes it. The worker's sidecar outlives the
    install until the record says so, and verifying is slowed while a
    game is in front."""

    def setUp(self):
        super().setUp()
        worker = os.path.join(self.root, "hold-fetch")
        with open(worker, "w") as f:
            f.write(HOLD_WORKER)
        os.chmod(worker, 0o755)
        self.sup.args.fetch_python = worker
        self.log = os.path.join(self.root, "worker.log")
        self.env = dict(FAKE_MODE="hold", FAKE_LOG=self.log, FAKE_SPIKE=SPIKE)
        self.old_env = {k: os.environ.get(k) for k in ("FAKE_MODE", "FAKE_LOG", "FAKE_CART", "FAKE_SPIKE")}

    def tearDown(self):
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        super().tearDown()

    def start(self, name, mode="hold"):
        os.environ.update(self.env, FAKE_MODE=mode)
        r, _ = self.cmd("add", url=self.url(name))
        gid = r["id"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with self.sup.lock:
                if self.lib.dl and self.lib.dl.state == "downloading":
                    return gid, self.lib.dl
            time.sleep(0.02)
        self.fail("the worker didn't start")

    def worker_log(self):
        try:
            with open(self.log) as f:
                return f.read().split()
        except FileNotFoundError:
            return []

    def test_cancel_keeps_the_part_to_resume(self):
        c, _ = self.start("c")
        r, _ = self.cmd("cancel_download", id=c)
        self.assertTrue(r["ok"])
        self.assertTrue(self.wait_download_end())
        with self.sup.lock:
            rec = self.lib.games[c]
            self.assertEqual((rec["state"], rec["error"], rec["partial"]),
                             ("not_installed", None, {"got": 1000, "total": 5000}))
        self.assertTrue(os.path.exists(self.lib.part(c)))

    def test_a_worker_stopped_by_anything_else_keeps_its_part_too(self):
        # A shutdown or a reboot: the user manager stops the worker's scope
        # and the supervisor in parallel, and the worker says "cancelled"
        # for any SIGTERM. The power menu promises Resume picks it up.
        c, dl = self.start("c")
        os.kill(dl.proc.pid, signal.SIGTERM)
        self.assertTrue(self.wait_download_end())
        with self.sup.lock:
            self.assertFalse(dl.cancelled)
            self.assertEqual(self.lib.games[c]["partial"], {"got": 1000, "total": 5000})
        self.assertTrue(os.path.exists(self.lib.part(c)))
        self.assertTrue(os.path.exists(self.lib.sidecar(c)))

    def test_discard_download(self):
        c, _ = self.start("c")
        r, _ = self.cmd("discard_download", id=c)
        self.assertEqual(r["error"], "downloading", "not while it downloads")
        self.cmd("cancel_download", id=c)
        self.assertTrue(self.wait_download_end())
        r, _ = self.cmd("discard_download", id=c)
        self.assertEqual(r, {"ok": True, "freed": 1000})
        self.assertEqual(os.listdir(self.lib.downloads), [])
        with self.sup.lock:
            rec = self.lib.games[c]
            self.assertEqual((rec["state"], rec["partial"]), ("not_installed", None))
        self.assertEqual(self.sup.events.kinds("download_discarded")[0]["freed"], 1000)
        self.assertTrue(self.lib.writer.flush(10))
        self.assertIsNone(self.on_disk(c)["partial"])
        # An interrupted one's: then it's a game to download, not a
        # download that was cut off.
        d = self.game("d", state="failed")
        with open(self.lib.part(d), "w") as f:
            f.write("x" * 10)
        with self.sup.lock:
            self.lib.games[d].update(partial={"got": 10, "total": None}, error={
                "kind": "interrupted", "retryable": True, "detail": "the console restarted"})
        r, _ = self.cmd("discard_download", id=d)
        self.assertTrue(r["ok"])
        with self.sup.lock:
            self.assertEqual((self.lib.games[d]["state"], self.lib.games[d]["error"]), ("not_installed", None))
        e = self.game("e", state="installed", cart=True)
        self.assertEqual(self.cmd("discard_download", id=e)[0]["error"], "installed")
        self.assertEqual(self.cmd("discard_download", id="nope")[0]["error"], "no_such_game")

    def test_an_install(self):
        self.env["FAKE_CART"] = os.path.join(self.root, "c.cmx")
        data = cart(manifest={**DEFAULT_MANIFEST, "name": "Installed"})
        with open(self.env["FAKE_CART"], "wb") as f:
            f.write(data)
        c, _ = self.start("c", mode="install")
        open(os.path.join(self.lib.downloads, c + ".go"), "w").close()
        self.assertTrue(self.wait_download_end())
        with self.sup.lock:
            rec = self.lib.games[c]
            self.assertEqual((rec["state"], rec["name"], rec["runtime"], rec["size"]),
                             ("installed", "Installed", "couchmix-1", len(data)))
            self.assertEqual(rec["validation"]["program"]["path"], "bin/game")
            self.assertIsNone(self.lib.check_installed(c))
        self.assertTrue(self.lib.writer.flush(10))
        self.assertEqual(self.on_disk(c)["state"], "installed")
        self.assertEqual(os.listdir(self.lib.downloads), [])
        self.assertEqual(self.cmd("download", id=c)[0]["error"], "already_installed")

    def test_a_worker_that_died_after_its_install(self):
        # Killed between its installed.json and its last line: the disk
        # decides, as after a restart.
        self.env["FAKE_CART"] = os.path.join(self.root, "c.cmx")
        with open(self.env["FAKE_CART"], "wb") as f:
            f.write(cart())
        c, _ = self.start("c", mode="install_quiet")
        open(os.path.join(self.lib.downloads, c + ".go"), "w").close()
        self.assertTrue(self.wait_download_end())
        with self.sup.lock:
            rec = self.lib.games[c]
            self.assertEqual((rec["state"], rec["etag"], rec["error"]), ("installed", '"e"', None))
        self.assertEqual([m["state"] for m in self.sup.sent if m.get("event") == "download"][-1], "installed")

    def test_a_worker_that_died_part_way_leaves_nothing_behind(self):
        # A root.part from a worker killed while it unpacked, and a root
        # without its installed.json from one killed after its rename.
        c, dl = self.start("c")
        os.makedirs(os.path.join(self.lib.root_part(c), "bin"))
        os.makedirs(os.path.join(self.lib.cart(c), "bin"))
        os.kill(dl.proc.pid, signal.SIGKILL)
        self.assertTrue(self.wait_download_end())
        with self.sup.lock:
            rec = self.lib.games[c]
            self.assertEqual((rec["state"], rec["partial"]["got"]), ("failed", 1000))
        self.assertEqual(os.listdir(self.lib.dir(c)), ["game.json"])
        self.assertTrue(self.lib.writer.flush(10))
        self.assertEqual(sorted(os.listdir(self.lib.root)), [c])

    def test_reconcile_drops_an_installed_games_download(self):
        c = self.game("c", state="installed", cart=True)
        with open(self.lib.sidecar(c), "w") as f:
            json.dump({"url": "u"}, f)
        with open(self.lib.part(c), "w") as f:
            f.write("x")
        notes = self.lib.reconcile()
        self.assertIn(("sidecar_removed", c + ".json"), notes)
        self.assertIn(("download_removed", c + ".part"), notes)
        self.assertEqual(os.listdir(self.lib.downloads), [])
        with self.sup.lock:
            self.assertEqual(self.lib.games[c]["state"], "installed")

    def test_verifying_is_slowed_while_a_game_is_in_front(self):
        # The worker is given a flag file in the runtime directory, there
        # while a game launches or plays (the supervisor's set_state); it
        # paces its reads while it is (test_library_fetch.Verifying).
        flag = self.lib.front_flag()
        self.assertEqual(os.path.dirname(flag), self.sup.args.runtime_dir, "a tmpfs on the Pi")
        c, _ = self.start("c")
        self.assertEqual(self.worker_log(), [flag])
        with self.sup.lock:
            self.lib.set_front(True)
        self.assertTrue(os.path.exists(flag))
        with self.sup.lock:
            self.lib.set_front(False)
        self.assertFalse(os.path.exists(flag))
        with self.sup.lock:
            self.lib.set_front(True)
        # One left by a supervisor that died with a game in front.
        store.Library(self.sup)
        self.assertFalse(os.path.exists(flag))
        self.cmd("cancel_download", id=c)
        self.assertTrue(self.wait_download_end())


class Trees(unittest.TestCase):
    """The installed tree. Nothing reads one whole under the lock, where a
    big one (tens of thousands of files, gigabytes) would hold the
    supervisor for minutes: a launch looks for the manifest and the
    program, and an install the record doesn't know is taken from its
    installed.json."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="m21lib-tree-")
        self.sup = FakeSupervisor(self.root, sys.executable)
        self.lib = store.Library(self.sup)
        self.hashed = []
        self.real_sha = validate.sha256_file

        def counted(path, *a, **kw):
            self.hashed.append(path)
            return self.real_sha(path, *a, **kw)
        validate.sha256_file = counted

    def tearDown(self):
        validate.sha256_file = self.real_sha
        self.lib.writer.flush(10)
        shutil.rmtree(self.root, ignore_errors=True)

    def put(self, name, data=None, state="installed", record=True, **fields):
        """A game whose cart is data, installed as the fetch worker would;
        the record says so too unless record is False."""
        url = urls.normalize(f"http://127.0.0.1:9/{name}.cmx")
        gid = urls.game_id(url)
        os.makedirs(self.lib.dir(gid))
        data = cart() if data is None else data
        res, sha = install(self.lib, gid, data)
        rec = self.lib.new_record(url, url, gid)
        rec["state"] = state
        if record:
            self.lib.apply_validation(rec, res)
            rec.update(size=len(data), sha256=sha)
        rec.update(fields)
        self.lib.games[gid] = rec
        self.hashed.clear()
        return gid, rec

    def test_a_launch_reads_nothing_whole(self):
        gid, rec = self.put("a", cart(files=[(f"assets/{i}.bin", b"x" * 1000) for i in range(50)]))
        opened = []
        real_open = open

        def counting_open(path, *a, **kw):
            opened.append(path)
            return real_open(path, *a, **kw)
        import builtins
        builtins.open = counting_open
        try:
            self.assertIsNone(self.lib.check_installed(gid))
        finally:
            builtins.open = real_open
        self.assertEqual(opened, [self.lib.installed_path(gid)])
        self.assertEqual(self.hashed, [])
        self.assertEqual(rec["state"], "installed")

    def test_a_missing_tree(self):
        gid, rec = self.put("b")
        shutil.rmtree(self.lib.cart(gid))
        self.assertEqual(self.lib.check_installed(gid)[0], "not_installed")
        self.assertEqual(rec["state"], "not_installed")

    def test_a_changed_tree_is_taken_out(self):
        def broken(how):
            gid, rec = self.put(how)
            root = self.lib.cart(gid)
            if how == "no_program":
                os.unlink(os.path.join(root, "bin", "game"))
            elif how == "program_a_dir":
                os.unlink(os.path.join(root, "bin", "game"))
                os.mkdir(os.path.join(root, "bin", "game"))
            elif how == "program_a_link":
                os.unlink(os.path.join(root, "bin", "game"))
                os.symlink("/bin/true", os.path.join(root, "bin", "game"))
            elif how == "no_manifest":
                os.unlink(os.path.join(root, "manifest.json"))
            elif how == "no_installed_json":
                os.unlink(self.lib.installed_path(gid))
            elif how == "installed_json_damaged":
                with open(self.lib.installed_path(gid), "w") as f:
                    f.write("{")
            elif how == "another_install":
                rec["sha256"] = "0" * 64
            elif how == "a_record_with_a_bad_path":
                rec["validation"] = {**rec["validation"], "program": {"path": "../../bin/sh"}}
            return gid, rec

        for how in ("no_program", "program_a_dir", "program_a_link", "no_manifest", "no_installed_json",
                    "installed_json_damaged", "another_install", "a_record_with_a_bad_path"):
            gid, rec = broken(how)
            self.assertEqual(self.lib.check_installed(gid), ("cart_changed", store.CART_CHANGED), how)
            self.assertEqual((rec["state"], rec["error"]["reason"]), ("failed", "cart_changed"))
            left = set(os.listdir(self.lib.dir(gid))) & {"root", "root.part", "installed.json"}
            self.assertEqual(left, set(), how)
        self.assertTrue(self.lib.writer.flush(10))
        self.assertEqual([n for n in os.listdir(self.lib.root) if n.startswith(".trash-")], [])

    def test_an_install_the_record_doesnt_know_is_adopted(self):
        # The worker installed it and died before its last line: its
        # installed.json says what the tree is. Nothing is hashed.
        gid, rec = self.put("d", state="downloading", record=False)
        with open(self.lib.part(gid), "w") as f:
            f.write("left behind")
        with open(self.lib.sidecar(gid), "w") as f:
            json.dump({"url": rec["normalized_url"]}, f)
        notes = []
        self.lib.reconcile_one(rec, notes)
        with open(self.lib.installed_path(gid)) as f:
            inst = json.load(f)
        self.assertEqual((rec["state"], rec["size"], rec["sha256"], rec["etag"]),
                         ("installed", inst["size"], inst["sha256"], '"e"'))
        self.assertEqual((rec["name"], rec["runtime"], rec["installed_at"]), ("Test Cart", "couchmix-1", 1700000000.0))
        self.assertIn(("cart_adopted", gid), notes)
        self.assertEqual(os.listdir(self.lib.downloads), [])
        self.assertEqual(self.hashed, [])
        self.assertIsNone(self.lib.check_installed(gid))

    def test_half_an_install_goes(self):
        gid, rec = self.put("e", state="downloading", record=False)
        os.unlink(self.lib.installed_path(gid))
        os.makedirs(self.lib.root_part(gid))
        notes = []
        self.lib.reconcile_one(rec, notes)
        self.assertIn(("half_install_removed", gid), notes)
        self.assertEqual((rec["state"], rec["error"]["kind"]), ("failed", "interrupted"))
        self.assertEqual(os.listdir(self.lib.dir(gid)), [])
        # An installed record whose installed.json is gone: not installed.
        gid, rec = self.put("f")
        os.unlink(self.lib.installed_path(gid))
        notes = []
        self.lib.reconcile_one(rec, notes)
        self.assertEqual(rec["state"], "not_installed")
        self.assertEqual([w for w, _ in notes], ["half_install_removed", "cart_missing"])

    def test_the_runtime_judged_again(self):
        # Refused for a runtime this console doesn't have: judged again at
        # each start, so a console that gains it takes the cart.
        gid, rec = self.put("g", record=False, state="unplayable")
        shutil.rmtree(self.lib.cart(gid))
        os.unlink(self.lib.installed_path(gid))
        res = validate.validate(write_cart(self.root, cart(manifest={**DEFAULT_MANIFEST, "runtime": "couchmix-2"})))
        self.assertEqual(res["reason"], "runtime_unsupported")
        self.lib.apply_validation(rec, res)
        self.lib.set_unplayable(rec, res["reason"], res["detail"], "validation")
        notes = []
        self.lib.reconcile_one(rec, notes)
        self.assertEqual((rec["state"], notes), ("unplayable", []))
        old = validate.mf.RUNTIME
        validate.mf.RUNTIME = "couchmix-2"
        try:
            self.lib.reconcile_one(rec, notes)
        finally:
            validate.mf.RUNTIME = old
        self.assertEqual((rec["state"], rec["unplayable"]), ("not_installed", None))
        self.assertIn(("runtime_now_playable", gid), notes)

    def test_an_install_for_a_runtime_this_console_lost(self):
        gid, rec = self.put("h")
        old = validate.mf.RUNTIME
        validate.mf.RUNTIME = "couchmix-2"
        notes = []
        try:
            self.lib.reconcile_one(rec, notes)
        finally:
            validate.mf.RUNTIME = old
        self.assertEqual((rec["state"], rec["unplayable"]["reason"], rec["unplayable"]["source"]),
                         ("unplayable", "runtime_unsupported", "validation"))
        self.assertIn(("runtime_now_refused", gid), notes)
        self.assertEqual(os.listdir(self.lib.dir(gid)), [])

    def test_a_runner_refusal_stays_with_its_tree(self):
        gid, rec = self.put("i")
        self.lib.record_run(gid, 0, 1.0, "missing_library", "libfoo.so.1: not found", 127, None)
        self.assertEqual((rec["state"], rec["unplayable"]["source"]), ("unplayable", "runner"))
        self.lib.reconcile_one(rec, [])
        self.assertEqual(rec["state"], "unplayable")
        self.assertTrue(os.path.isdir(self.lib.cart(gid)))
        # Refused by the runner for its runtime, which this console has:
        # adopted, and judged again on Play.
        self.lib.set_unplayable(rec, "runtime_unsupported", "built for runtime x", "runner")
        self.lib.reconcile_one(rec, [])
        self.assertEqual((rec["state"], rec["unplayable"]), ("installed", None))
        # Its tree gone, a runner's refusal is gone with it.
        self.lib.set_unplayable(rec, "missing_library", "x", "runner")
        shutil.rmtree(self.lib.cart(gid))
        self.lib.reconcile_one(rec, [])
        self.assertEqual(rec["state"], "not_installed")

    def test_what_the_runner_refuses_for(self):
        gid, rec = self.put("j")
        for reason in ("jail_failed", "save_too_large", "crashed", "oom"):
            self.lib.record_run(gid, 0, 1.0, reason, "x", 1, None)
            self.assertEqual(rec["state"], "installed", reason)
        for reason in ("missing_library", "runtime_unsupported", "static_binary", "bad_elf"):
            rec["state"] = "installed"
            self.lib.record_run(gid, 0, 1.0, reason, "x", 1, None)
            self.assertEqual(rec["state"], "unplayable", reason)
        self.lib.record_info(gid, 1 << 20)
        self.assertEqual(rec["save_size"], 1 << 20)

    def test_a_wasm_cart_from_before(self):
        # Installed, or refused, by a console that played wasm carts: the
        # .wasc goes, and Download judges what the URL serves today.
        gids = []
        for name, state, u in (("w1", "installed", None),
                               ("w2", "unplayable", {"reason": "abi_unsupported", "detail": "built for wasmcart ABI 3",
                                                     "source": "validation"}),
                               ("w3", "unplayable", {"reason": "abi_too_new", "detail": "x", "source": "runner"})):
            url = urls.normalize(f"http://127.0.0.1:9/{name}.wasc")
            gid = urls.game_id(url)
            os.makedirs(self.lib.dir(gid))
            with open(os.path.join(self.lib.dir(gid), "cart.wasc"), "wb") as f:
                f.write(b"PK\x03\x04 a wasm cart")
            open(os.path.join(self.lib.dir(gid), "cart.wasc.tmp-12"), "w").close()
            rec = {**self.lib.new_record(url, url, gid), "state": state, "unplayable": u, "abi": 4,
                   "gl": True, "stubbed_gl": [], "cart_id": [1, 2, 3, 4], "size": 21}
            with open(self.lib.record_path(gid), "w") as f:
                json.dump(rec, f)
            gids.append(gid)
        notes = self.lib.reconcile()
        self.assertTrue(self.lib.writer.flush(10))
        for gid in gids:
            self.assertIn(("wasm_cart_removed", gid), notes)
            self.assertEqual(self.lib.games[gid]["state"], "not_installed", gid)
            self.assertEqual(os.listdir(self.lib.dir(gid)), ["game.json"])
        self.assertIn(("refusal_lifted", f"{gids[1]}: abi_unsupported"), notes)

    def test_storage_counts_the_trees_without_walking_them(self):
        gid, rec = self.put("k", cart(files=[("assets/a.bin", b"x" * 10_000)]))
        r = self.lib.cmd_storage({})
        self.assertEqual(r["carts_bytes"], rec["validation"]["unpacked_total"])
        self.assertGreater(r["carts_bytes"], 10_000)

    def test_storage_leaves_out_roots_blocks(self):
        st = os.statvfs(self.lib.root)
        r = self.lib.cmd_storage({})
        self.assertEqual(r["total"], (st.f_blocks - st.f_bfree + st.f_bavail) * st.f_frsize)
        self.assertLessEqual(r["free"], r["total"])

    def test_the_network_answer_follows_the_endpoints(self):
        gid, rec = self.put("l")
        rec["network"] = "deny"
        rec["network_grant_hash"] = rec["network_policy_hash"]
        res = validate.validate(write_cart(self.root, cart()))
        self.lib.apply_validation(rec, res)
        self.assertEqual(rec["network"], "deny", "the same list")
        eps = [{"host": "scores.example.com", "port": 443, "proto": "tcp"}]
        res = validate.validate(write_cart(self.root, cart(manifest={**DEFAULT_MANIFEST, "net": {"endpoints": eps}})))
        self.lib.apply_validation(rec, res)
        self.assertEqual((rec["endpoints"], rec["domains"], rec["network"]), (eps, [], None))

    def test_a_record_has_no_wasm_fields(self):
        rec = self.lib.new_record("http://x/a.cmx", "http://x/a.cmx", "a")
        for k in ("abi", "runner_abi", "gl", "stubbed_gl", "cart_id"):
            self.assertNotIn(k, rec)
        self.assertEqual((rec["runtime"], rec["endpoints"], rec["domains"]), (None, [], []))


def write_cart(d, data):
    path = os.path.join(d, "c.cmx")
    with open(path, "wb") as f:
        f.write(data)
    return path


if __name__ == "__main__":
    unittest.main()
