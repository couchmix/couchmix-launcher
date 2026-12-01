#!/usr/bin/env python3
"""The store's writer thread, in process, with os.fsync made slow: the
supervisor's lock and the library commands don't wait for the disk, the
newest version of a record wins, directory syncs are coalesced and ordered,
and a fetch worker starts only once its record is on disk. A download
stopped part way keeps what it got, however it was stopped, until Discard
download, and verifying is slowed while a game is in front. And the
installed tree: a launch checks it without reading it, an
install the record doesn't know is adopted from its installed.json, half
of one is taken away, a tree that changed is taken out, and refusals for
the format and runtime are judged again at a start.

  python3 tests/test_library_store.py -v     (from console/; stdlib only)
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

from test_library_kit import DEFAULT_MANIFEST, CONSOLE, PNG, cart, write_cart as kit_write_cart

from library import catalog, store, urls, validate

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
sys.path.insert(0, os.environ["FAKE_CONSOLE"])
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
    with open(os.environ["FAKE_CART"] + ".json", "rb") as f:
        man_raw = f.read()
    with open(part, "wb") as f:
        f.write(data)
    with open(part + ".json", "wb") as f:
        f.write(man_raw)
    sha = hashlib.sha256(data).hexdigest()
    res = validate.validate(part)
    validate.extract(part, os.path.join(lib, gid, "root.part"))
    os.rename(os.path.join(lib, gid, "root.part"), os.path.join(lib, gid, "root"))
    with open(os.path.join(lib, gid, "manifest.json"), "wb") as f:
        f.write(man_raw)
    with open(os.path.join(lib, gid, "installed.json"), "w") as f:
        json.dump({"size": len(data), "sha256": sha, "etag": '"e"', "validation": res}, f)
    os.unlink(part)
    os.unlink(part + ".json")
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
            runtime_dir=d["run"], fetch_python=worker, scope=False,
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


def install(lib, gid, data, manifest=DEFAULT_MANIFEST, cover=None, **fields):
    """data installed as the fetch worker installs it: the tree, manifest.json
    beside it, optional cover file, and installed.json. Returns (validation, sha256)."""
    path = os.path.join(lib.downloads, gid + ".cmx")
    kit_write_cart(path, data, manifest)
    res = validate.validate(path)
    assert res["ok"], res
    validate.extract(path, lib.cart(gid))
    shutil.copyfile(path + ".json", lib.manifest_path(gid))
    sha = validate.sha256_file(path)
    os.unlink(path)
    os.unlink(path + ".json")
    cover_name = None
    if cover is not None:
        cover_name, cover_bytes = cover
        with open(os.path.join(lib.dir(gid), cover_name), "wb") as f:
            f.write(cover_bytes)
        res["meta"]["cover"] = cover_name
    else:
        res["meta"]["cover"] = None
    with open(lib.installed_path(gid), "w") as f:
        json.dump({"size": len(data), "sha256": sha, "etag": '"e"', "last_modified": None,
                   "cover": cover_name,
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
        return f"http://127.0.0.1:9/{name}.cmx.json"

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


class CatalogSnapshotRace(StoreCase):
    def test_late_snapshot_read_cannot_replace_a_completed_refresh(self):
        catalogs = self.lib.catalogs
        url = "https://studio.example/catalog.json"

        def edition(name):
            raw = json.dumps({"couchmix_catalog": 1, "name": name, "games": []}).encode()
            return catalog.parse_catalog(raw, url), raw

        def wait_for(name, loading):
            until = time.monotonic() + 5
            while time.monotonic() < until:
                with self.sup.lock:
                    summary = catalogs.cmd_catalogs({})["catalogs"][0]
                    if (summary["name"], summary["loading"]) == (name, loading):
                        return
                time.sleep(0.01)
            self.fail(summary)

        read, resume = threading.Event(), threading.Event()
        original = catalogs._read_snapshot

        def pause_before_adopting(cid, url):
            doc = original(cid, url)
            read.set()
            resume.wait(5)
            return doc

        with (mock.patch.object(catalog, "fetch_catalog", side_effect=[edition("First"), edition("Second")]),
              mock.patch.object(catalogs, "_read_snapshot", side_effect=pause_before_adopting)):
            with self.sup.lock:
                cid = catalogs.cmd_follow_catalog({"url": url})["id"]
            wait_for("First", False)
            with self.sup.lock:
                catalogs.entries.pop(cid)  # prior edition evicted from the LRU
                catalogs.cmd_catalog({"id": cid})
            try:
                self.assertTrue(read.wait(2))
                with self.sup.lock:
                    catalogs.cmd_refresh_catalog({"id": cid})
                wait_for("Second", True)
            finally:
                resume.set()
            wait_for("Second", False)
        self.assertTrue(self.lib.writer.flush(5))


class WriterTest(StoreCase):
    def test_the_lock_and_commands_dont_wait_for_a_10s_fsync_stall(self):
        a = self.game("a", "installed", cart=True)
        c = self.game("c", "installed", cart=True)
        save = self.lib.save_dir(a)  # a directory, the game's /save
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
        for name, msg in (("clear_save", {"id": a}), ("remove", {"id": c}), ("download", {"id": a})):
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
        self.assertEqual(self.cmd("game", id=a)[0]["game"]["save"]["state"], "cleared")
        self.assertIsNone(self.on_disk(b))
        self.assertEqual(self.on_disk(a)["played"], {})  # the old version, whole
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
        self.assertIn("save_cleared_at", self.on_disk(a)["played"][self.lib.active])
        self.assertIsNone(self.on_disk(c))
        self.assertEqual(sorted(os.listdir(self.lib.root)), sorted([a, b]), "the tree's trash emptied")
        print(f"\n  {STALL:.0f} s stall: {len(took)} commands, slowest {max(took) * 1000:.1f} ms; "
              f"lock waits up to {max(waits) * 1000:.2f} ms", file=sys.stderr)

    def test_newest_version_wins_and_directory_syncs_coalesce(self):
        a = self.game("a")
        saves = os.path.dirname(self.lib.save_dir(a))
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
        # A tree that changed on disk is taken out at its launch.
        os.unlink(self.lib.manifest_path(a))
        with self.sup.lock:
            self.assertEqual(self.lib.check_installed(a), ("cart_changed", store.CART_CHANGED))
        # Out of the game's directory at once, deleted on the writer's
        # thread: a big tree is tens of thousands of unlinks.
        self.assertEqual(os.listdir(self.lib.dir(a)), ["game.json"])
        self.assertTrue(self.lib.writer.flush(10))
        synced = self.disk.dir_syncs(self.lib.dir(a))
        renamed = self.disk.replaces(self.lib.record_path(a))
        self.assertTrue(synced and renamed, self.disk.log)
        self.assertLess(synced[0], renamed[0], "the record landed before the tree's removal was synced")
        self.assertEqual(self.on_disk(a)["state"], "failed")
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

    def cache_pack(self, delivery="on_demand"):
        cached = self.game("cached", state="installed")
        item = {"id": "chapter", "delivery": delivery, "size": 1024, "sha256": "0" * 64}
        rec = self.lib.games[cached]
        rec["packs"] = {"items": [item]}
        rec["pack_cache"] = {"chapter": {"installed": {"size": item["size"], "sha256": item["sha256"]}}}
        path = os.path.join(self.lib.packs.directory(cached), item["id"])
        with open(path, "wb") as f:
            f.write(b"x" * item["size"])
        return cached, item, path

    def failed_for_space(self, need, area="library"):
        gid = self.game("next", state="downloading")
        dl = self.lib.dl = store.Download(gid)
        dl.final = {"state": "failed", "error": {"kind": "no_space", "need": need, "space_area": area}}
        return dl

    def test_base_download_reclaims_optional_pack_then_retries(self):
        cached, item, path = self.cache_pack()
        dl = self.failed_for_space(1024)
        with (
            mock.patch("library.fetch.free_bytes", side_effect=lambda _: 0 if os.path.exists(path) else 1024),
            mock.patch.object(self.lib, "spawn") as spawn,
        ):
            with self.sup.lock:
                self.lib.on_exit(dl, 1)
            self.assertTrue(self.lib.writer.flush(5))
            spawn.assert_called_once_with(dl)
        self.assertFalse(os.path.exists(path))
        self.assertEqual(dl.state, "connecting")
        self.assertIsNone(dl.final)
        self.assertTrue(self.lib.games[cached]["pack_cache"][item["id"]]["suppressed"])

    def test_unattainable_base_shortage_fails_without_deleting_partial_or_waiting(self):
        cached, item, path = self.cache_pack("essential")
        part = self.lib.packs._partial(cached, item)
        os.makedirs(os.path.dirname(part))
        with open(part, "wb") as f:
            f.write(b"partial")
        dl = self.failed_for_space(os.stat(part).st_blocks * 512 + 1)
        self.sup.running_game_id = lambda: cached
        with mock.patch("library.fetch.free_bytes", return_value=0), self.sup.lock:
            self.lib.on_exit(dl, 1)
        self.assertIsNone(self.lib.dl)
        self.assertEqual(self.lib.games[dl.gid]["error"]["kind"], "no_space")
        self.assertTrue(os.path.exists(part))
        self.assertTrue(os.path.exists(path))

    def test_base_wait_ends_when_running_game_keeps_lease(self):
        cached, item, path = self.cache_pack()
        self.sup.running_game_id = lambda: cached
        self.lib.packs.pins.add((cached, item["id"]))
        dl = self.failed_for_space(1024)
        with mock.patch("library.fetch.free_bytes", return_value=0), self.sup.lock:
            self.lib.on_exit(dl, 1)
            self.assertEqual("waiting_for_space", dl.state)
            self.lib.packs.pressure_deadline = 0
            self.lib.maintenance()
        self.assertIsNone(self.lib.dl)
        self.assertEqual("no_space", self.lib.games[dl.gid]["error"]["kind"])
        self.assertTrue(os.path.exists(path))

    def test_full_download_volume_preserves_packs_on_other_device(self):
        _, _, path = self.cache_pack()
        dl = self.failed_for_space(1024, area="downloads")
        real_stat = os.stat

        def separate_download_device(p, *args, **kwargs):
            st = real_stat(p, *args, **kwargs)
            if p == self.lib.downloads:
                fields = list(st)
                fields[stat.ST_DEV] += 1
                return os.stat_result(fields)
            return st

        with (
            mock.patch("library.fetch.free_bytes", return_value=0),
            mock.patch("os.stat", side_effect=separate_download_device),
            self.sup.lock,
        ):
            self.lib.on_exit(dl, 1)
        self.assertIsNone(self.lib.dl)
        self.assertTrue(os.path.exists(path))
        self.assertEqual("no_space", self.lib.games[dl.gid]["error"]["kind"])

    def test_base_retries_new_shortage_once_per_area(self):
        dl = self.failed_for_space(4096, area="downloads")
        unpack_failure = {"state": "failed", "error": {"kind": "no_space", "need": 1024, "space_area": "library"}}
        with mock.patch.object(self.lib, "spawn") as spawn:
            with self.sup.lock:
                self.lib.on_exit(dl, 1)
                dl.final = unpack_failure
                self.lib.on_exit(dl, 1)
                self.assertIsNone(dl.final)
                dl.final = unpack_failure
                self.lib.on_exit(dl, 1)
                self.assertIsNone(self.lib.dl)
            self.assertTrue(self.lib.writer.flush(5))
            self.assertEqual([mock.call(dl), mock.call(dl)], spawn.call_args_list)

    def setUp(self):
        super().setUp()
        worker = os.path.join(self.root, "hold-fetch")
        with open(worker, "w") as f:
            f.write(HOLD_WORKER)
        os.chmod(worker, 0o755)
        self.sup.args.fetch_python = worker
        self.log = os.path.join(self.root, "worker.log")
        self.env = dict(FAKE_MODE="hold", FAKE_LOG=self.log, FAKE_CONSOLE=CONSOLE)
        self.old_env = {k: os.environ.get(k) for k in ("FAKE_MODE", "FAKE_LOG", "FAKE_CART", "FAKE_CONSOLE")}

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
        data = cart()
        kit_write_cart(self.env["FAKE_CART"], data, manifest={**DEFAULT_MANIFEST, "name": "Installed"})
        c, _ = self.start("c", mode="install")
        open(os.path.join(self.lib.downloads, c + ".go"), "w").close()
        self.assertTrue(self.wait_download_end())
        with self.sup.lock:
            rec = self.lib.games[c]
            self.assertEqual((rec["state"], rec["name"], rec["size"]),
                             ("installed", "Installed", len(data)))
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
        kit_write_cart(self.env["FAKE_CART"], cart())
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
        os.makedirs(os.path.join(self.lib.root_part(c), "payload"))
        os.makedirs(os.path.join(self.lib.cart(c), "payload"))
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


JPEG = b"\xff\xd8\xff\xe0" + bytes(20)


class Covers(StoreCase):
    """A cart's cover, for the launcher's tile and page: cover_file in the
    library's list and in the game's reply, the absolute path of the image
    downloaded into library/<id>/ (cover.png or cover.jpg) while that's a
    regular file inside the game directory (no symlink on the way); else None.
    Worked out for each reply, never kept in the record."""

    def installed(self, name, data=None, cover=None):
        """A game installed as the fetch worker installs one, and its
        record as the worker's last line leaves it."""
        data = cart() if data is None else data
        url = urls.normalize(self.url(name))
        gid = urls.game_id(url)
        os.makedirs(self.lib.dir(gid))
        rec = self.lib.new_record(url, url, gid)
        res, sha = install(self.lib, gid, data, cover=cover)
        self.lib.apply_validation(rec, res)
        rec.update(state="installed", size=len(data), sha256=sha, cover=cover[0] if cover else None)
        with self.sup.lock:
            self.lib.games[gid] = rec
            self.lib.write(rec)
        self.assertTrue(self.lib.writer.flush(10))
        return gid

    def cover_file(self, gid):
        """cover_file as the game's reply says it; the library's list says
        the same."""
        with self.sup.lock:
            listed = [g["cover_file"] for g in self.lib.cmd_library({})["games"] if g["id"] == gid]
            r = self.lib.cmd_game({"id": gid})
        self.assertTrue(r["ok"], r)
        self.assertEqual(listed, [r["game"]["cover_file"]])
        return r["game"]["cover_file"]

    def test_the_covers_path_in_game_dir(self):
        for name, data in (("cover.png", PNG), ("cover.jpg", JPEG)):
            with self.subTest(cover=name):
                gid = self.installed(name.replace(".", "-"), cover=(name, data))
                path = self.cover_file(gid)
                self.assertEqual(path, os.path.join(self.lib.dir(gid), name))
                self.assertTrue(os.path.isabs(path))
                with open(path, "rb") as f:
                    self.assertEqual(f.read(), data)
                self.assertTrue(self.lib.writer.flush(10))
                self.assertEqual(self.on_disk(gid)["cover"], name)
                self.assertNotIn("cover_file", self.on_disk(gid))

    def test_none_without_a_good_one(self):
        self.assertIsNone(self.cover_file(self.installed("none")))
        outside = os.path.join(self.root, "outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "cover.png"), "wb") as f:
            f.write(PNG)
        # Disallowed filename in record (path traversal or non-png/jpg).
        bad_name = self.installed("bad-name", cover=("cover.png", PNG))
        with self.sup.lock:
            self.lib.games[bad_name]["cover"] = "../outside/cover.png"
        self.assertIsNone(self.cover_file(bad_name))
        with self.sup.lock:
            self.lib.games[bad_name]["cover"] = "cover.gif"
        self.assertIsNone(self.cover_file(bad_name))
        # Gone since, or put back as a symlink.
        gone = self.installed("gone", cover=("cover.png", PNG))
        os.unlink(os.path.join(self.lib.dir(gone), "cover.png"))
        self.assertIsNone(self.cover_file(gone))
        link = self.installed("link", cover=("cover.png", PNG))
        os.unlink(os.path.join(self.lib.dir(link), "cover.png"))
        os.symlink(os.path.join(outside, "cover.png"), os.path.join(self.lib.dir(link), "cover.png"))
        self.assertIsNone(self.cover_file(link))
        # No tree at all: its install taken out.
        taken = self.installed("taken", cover=("cover.png", PNG))
        with self.sup.lock:
            self.lib.remove_tree(taken)
        self.assertIsNone(self.cover_file(taken))

    def test_add_deduplicates_cmx_and_cmx_json_urls(self):
        r1, _ = self.cmd("add", url="http://127.0.0.1:9/same.cmx")
        self.assertTrue(r1["ok"] and not r1["duplicate"], r1)
        r2, _ = self.cmd("add", url="http://127.0.0.1:9/same.cmx.json")
        self.assertTrue(r2["ok"] and r2["duplicate"], r2)
        self.assertEqual(r1["id"], r2["id"])
        self.assertEqual(self.lib.games[r1["id"]]["normalized_url"], "http://127.0.0.1:9/same.cmx.json")
        self.cmd("cancel_download", id=r1["id"])
        self.wait_download_end()

    def test_an_install_adopted_at_a_start(self):
        """reconcile takes an install the record doesn't know from its
        installed.json, its cover with it; and keeps a known one's."""
        known = self.installed("known", cover=("cover.png", PNG))
        url = urls.normalize(self.url("adopted"))
        adopted = urls.game_id(url)
        os.makedirs(self.lib.dir(adopted))
        with self.sup.lock:
            self.lib.games[adopted] = self.lib.new_record(url, url, adopted)
            self.lib.write(self.lib.games[adopted])
        self.assertTrue(self.lib.writer.flush(10))
        install(self.lib, adopted, cart(), cover=("cover.jpg", JPEG))
        lib = self.lib = store.Library(self.sup)
        notes = lib.reconcile()
        self.assertIn(("cart_adopted", adopted), notes)
        self.assertEqual(self.cover_file(adopted), os.path.join(lib.dir(adopted), "cover.jpg"))
        self.assertEqual(self.cover_file(known), os.path.join(lib.dir(known), "cover.png"))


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
        gid, rec = self.put("a", cart(files=[(f"payload/{i}.bin", b"x" * 1000) for i in range(50)]))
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
                os.unlink(self.lib.manifest_path(gid))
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
        self.assertEqual((rec["name"], rec["installed_at"]), ("Test Cart", 1700000000.0))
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
        res = validate.validate(kit_write_cart(os.path.join(self.root, "c.cmx"), cart(),
                                               manifest={**DEFAULT_MANIFEST, "runtime": "couchmix-2"}))
        self.assertEqual(res["reason"], "runtime_unsupported")
        self.lib.apply_validation(rec, res)
        self.lib.set_unplayable(rec, res["reason"], res["detail"], "validation")
        notes = []
        self.lib.reconcile_one(rec, notes)
        self.assertEqual((rec["state"], notes), ("unplayable", []))
        old = validate.mf.RUNTIMES
        validate.mf.RUNTIMES = (*old, "couchmix-2")
        try:
            self.lib.reconcile_one(rec, notes)
        finally:
            validate.mf.RUNTIMES = old
        self.assertEqual((rec["state"], rec["unplayable"]), ("not_installed", None))
        self.assertIn(("runtime_now_playable", gid), notes)

    def test_an_install_for_a_runtime_this_console_lost(self):
        gid, rec = self.put("h")
        old = validate.mf.RUNTIMES
        validate.mf.RUNTIMES = tuple(r for r in old if r != DEFAULT_MANIFEST["runtime"])
        notes = []
        try:
            self.lib.reconcile_one(rec, notes)
        finally:
            validate.mf.RUNTIMES = old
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

    def test_storage_counts_the_trees_without_walking_them(self):
        gid, rec = self.put("k", cart(files=[("payload/a.bin", b"x" * 10_000)]))
        r = self.lib.cmd_storage({})
        self.assertEqual(r["carts_bytes"], rec["validation"]["unpacked_total"])
        self.assertGreater(r["carts_bytes"], 10_000)

    def test_storage_leaves_out_roots_blocks(self):
        st = os.statvfs(self.lib.root)
        r = self.lib.cmd_storage({})
        self.assertEqual(r["total"], (st.f_blocks - st.f_bfree + st.f_bavail) * st.f_frsize)
        self.assertLessEqual(r["free"], r["total"])


class Updates(StoreCase):
    def test_offline_manifest_poll_preserves_update_state_and_waits_for_next_interval(self):
        gid = self.game("poll", state="installed", cart=True)
        rec = self.lib.games[gid]
        error = {"kind": "offline", "detail": "no network"}
        self.sup.args.pack_poll_interval = 3600
        for existing in (None, {"state": "available", "version": "2.0"}):
            with self.subTest(existing=existing), self.sup.lock:
                rec["update"] = existing
                chk = {"background": True, "cancelled": False}
                self.lib._on_update_check_done(gid, chk, {"state": "failed", "error": error}, 1, None)
                self.assertEqual(rec["update"], existing)
                self.assertGreater(rec["last_poll_attempt"], 0)
                self.lib.next_poll = 0
                with mock.patch.object(self.lib, "cmd_check_update") as poll:
                    self.lib.maintenance()
                    poll.assert_not_called()
        self.assertTrue(self.lib.writer.flush(5))

    def test_explicit_check_joining_a_poll_reports_its_error(self):
        gid = self.game("joining", state="installed", cart=True)
        chk = self.lib._update_checks[gid] = {"background": True, "cancelled": False}
        self.assertTrue(self.cmd("check_update", id=gid)[0]["already"])
        self.assertEqual(self.lib.games[gid]["update"]["state"], "checking")
        error = {"kind": "offline", "detail": "no network"}
        with self.sup.lock:
            self.lib._on_update_check_done(gid, chk, {"state": "failed", "error": error}, 1, None)
        self.assertEqual(self.lib.games[gid]["update"]["error"], error)
        self.assertEqual(self.lib.games[gid]["update"]["state"], "failed")
        self.assertTrue(self.lib.writer.flush(5))

    def test_startup_recovers_false_unknown_from_an_older_background_poll(self):
        gid = self.game("older-poll", state="installed", cart=True)
        rec = self.lib.games[gid]
        failure = {"state": "unknown", "last_check_error": {"kind": "offline"}, "checked_at": time.time()}
        rec["update"] = dict(failure)
        self.lib.reconcile_one(rec, [])
        self.assertIsNone(rec["update"])
        self.assertEqual(rec["last_poll_attempt"], failure["checked_at"])
        genuine = {**failure, "error": None, "partial": None}
        rec["update"] = genuine
        self.lib.reconcile_one(rec, [])
        self.assertEqual(rec["update"], genuine)

    def test_tile_and_game_detail_surface_the_same_required_failure(self):
        gid = self.game("chapters", state="installed", cart=True)
        rec = self.lib.games[gid]
        item = {"delivery": "essential", "size": 25, "sha256": "0" * 64, "id": "opening"}
        rec["packs"] = {"items": [item, {**item, "id": "finale"}, {**item, "id": "later", "min_release": 3}]}
        rec["pack_cache"] = {"finale": {"error": "wrong digest"}, "later": {"error": "requires a new base"}}
        for view in (self.lib.summary(rec), self.cmd("game", id=gid)[0]["game"]):
            self.assertFalse(view["packs_ready"])
            self.assertEqual(view["required_pack"]["id"], "finale")
            self.assertEqual(view["required_pack"]["error"], "wrong digest")

    def test_check_and_update_command_guards(self):
        self.assertEqual(self.cmd("check_update", id="missing")[0]["error"], "no_such_game")
        self.assertEqual(self.cmd("update", id="missing")[0]["error"], "no_such_game")

        not_inst = self.game("ni", state="not_installed", cart=False)
        self.assertEqual(self.cmd("check_update", id=not_inst)[0]["error"], "not_installed")
        self.assertEqual(self.cmd("update", id=not_inst)[0]["error"], "not_installed")

        gid = self.game("g1", state="installed", cart=True)
        orig_running = self.sup.running_game_id
        self.sup.running_game_id = lambda: gid
        try:
            self.assertEqual(self.cmd("update", id=gid)[0]["error"], "running")
        finally:
            self.sup.running_game_id = orig_running

        with self.sup.lock:
            self.lib.games[gid]["normalized_url"] = "file:///local/game.cmx"
        self.assertEqual(self.cmd("check_update", id=gid)[0]["error"], "not_downloadable")
        self.assertEqual(self.cmd("update", id=gid)[0]["error"], "not_downloadable")

    def test_discard_paused_update_keeps_installed(self):
        gid = self.game("upd", state="installed", cart=True)
        with open(self.lib.part(gid), "wb") as f:
            f.write(b"p" * 2048)
        with open(self.lib.sidecar(gid), "w") as f:
            json.dump({"url": self.lib.games[gid]["normalized_url"], "updating": True, "total": 4096}, f)
        with self.sup.lock:
            self.lib.games[gid]["update"] = {
                "state": "paused",
                "phase": "download",
                "version": "2.0.0",
                "release": 2,
                "partial": {"got": 2048, "total": 4096},
                "error": None,
            }
            self.lib.write(self.lib.games[gid])
        self.assertTrue(self.lib.writer.flush(10))

        r, _ = self.cmd("discard_download", id=gid)
        self.assertEqual(r, {"ok": True, "freed": 2048})
        self.assertFalse(os.path.exists(self.lib.part(gid)))
        self.assertFalse(os.path.exists(self.lib.sidecar(gid)))
        with self.sup.lock:
            rec = self.lib.games[gid]
            self.assertEqual(rec["state"], "installed")
            self.assertEqual(rec["update"]["state"], "available")
            self.assertIsNone(rec["update"]["partial"])

        # Without a partial, discard_download still refuses installed.
        self.assertEqual(self.cmd("discard_download", id=gid)[0]["error"], "installed")

    def test_reconcile_update_pause_crash_and_adopt(self):
        # 1. Paused update keeps .part and .json sidecar across reconcile.
        g_paused = self.game("paused", state="installed", cart=True)
        with open(self.lib.part(g_paused), "wb") as f:
            f.write(b"u" * 512)
        with open(self.lib.sidecar(g_paused), "w") as f:
            json.dump({"url": self.lib.games[g_paused]["normalized_url"], "updating": True}, f)
        with self.sup.lock:
            self.lib.games[g_paused]["update"] = {
                "state": "paused",
                "partial": {"got": 512, "total": 1024},
            }
            self.lib.write(self.lib.games[g_paused])
        self.assertTrue(self.lib.writer.flush(10))

        # 2. Crash mid-update (update.state == "downloading") turns into interrupted update failure while installed.
        g_crash = self.game("crashed", state="installed", cart=True)
        with open(self.lib.part(g_crash), "wb") as f:
            f.write(b"v" * 256)
        with open(self.lib.sidecar(g_crash), "w") as f:
            json.dump({"url": self.lib.games[g_crash]["normalized_url"], "updating": True}, f)
        with self.sup.lock:
            self.lib.games[g_crash]["update"] = {
                "state": "downloading",
                "phase": "download",
                "partial": None,
            }
            self.lib.write(self.lib.games[g_crash])

        # 3. Crash after installed.json swap to v2 -> adopts v2 metadata, clears update, drops cache.
        g_swap = self.game("swap", state="installed", cart=True)
        os.makedirs(self.lib.cache_dir(g_swap), exist_ok=True)
        with open(os.path.join(self.lib.cache_dir(g_swap), "shader.bin"), "wb") as f:
            f.write(b"stale")
        self.sup.failures[g_swap] = 2
        v2_data = globals()["cart"](files=[("payload/v2.txt", b"v2")])
        shutil.rmtree(self.lib.cart(g_swap))
        install(
            self.lib,
            g_swap,
            v2_data,
            manifest={**DEFAULT_MANIFEST, "name": "SwapV2", "version": "2.0.0"},
            release=2,
        )
        with self.sup.lock:
            self.lib.games[g_swap]["update"] = {"state": "downloading", "phase": "download"}
            self.lib.write(self.lib.games[g_swap])

        # 4. clear_half_install recovery on installed game with .root-old-* + root.part
        g_half = self.game("half", state="installed", cart=True)
        orig_sha = self.lib.games[g_half]["sha256"]
        os.rename(self.lib.cart(g_half), os.path.join(self.lib.dir(g_half), ".root-old-99"))
        os.makedirs(self.lib.root_part(g_half), exist_ok=True)
        self.assertTrue(self.lib.writer.flush(10))

        reconciled = store.Library(self.sup)
        self.addCleanup(reconciled.writer.flush, 10)
        notes = reconciled.reconcile()

        self.assertTrue(os.path.exists(reconciled.part(g_paused)))
        self.assertEqual(reconciled.games[g_paused]["state"], "installed")

        self.assertEqual(reconciled.games[g_crash]["state"], "installed")
        self.assertEqual(reconciled.games[g_crash]["update"]["state"], "failed")
        self.assertEqual(reconciled.games[g_crash]["update"]["error"]["kind"], "interrupted")
        self.assertEqual(reconciled.games[g_crash]["update"]["partial"]["got"], 256)
        self.assertIn(("update_interrupted", g_crash), notes)

        self.assertEqual(reconciled.games[g_swap]["state"], "installed")
        self.assertEqual(reconciled.games[g_swap]["version"], "2.0.0")
        self.assertEqual(reconciled.games[g_swap]["release"], 2)
        self.assertIsNone(reconciled.games[g_swap]["update"])
        self.assertNotIn(g_swap, self.sup.failures)
        self.assertFalse(os.path.exists(reconciled.cache_dir(g_swap)))

        self.assertEqual(reconciled.games[g_half]["state"], "installed")
        self.assertEqual(reconciled.games[g_half]["sha256"], orig_sha)
        self.assertTrue(os.path.isdir(reconciled.cart(g_half)))
        self.assertFalse(os.path.exists(reconciled.root_part(g_half)))

    def test_link_drop_start_submit_and_stop(self):
        import urllib.request
        r = self.cmd("link_drop_start", host="127.0.0.1", port=0)[0]
        self.assertTrue(r["ok"] and r["active"], r)
        self.addCleanup(lambda: self.cmd("link_drop_stop"))
        st = self.cmd("link_drop_status")[0]
        self.assertTrue(st["ok"] and st["active"], st)
        self.assertEqual(st["url"], r["url"])

        # Submit a .cmx URL through the mobile web page endpoint -> triggers cmd_add.
        submit_url = r["url"].rstrip("/") + "/submit"
        req = urllib.request.Request(
            submit_url,
            data=json.dumps({"url": "http://127.0.0.1:9/fromphone.cmx"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(body["ok"], body)
        gid = body["id"]
        self.assertIn(gid, self.lib.games)
        self.assertEqual(self.lib.games[gid]["normalized_url"], "http://127.0.0.1:9/fromphone.cmx.json")
        self.cmd("cancel_download", id=gid)
        self.wait_download_end()

        stopped = self.cmd("link_drop_stop")[0]
        self.assertTrue(stopped["ok"] and not stopped["active"], stopped)


if __name__ == "__main__":
    unittest.main()
