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
from pathlib import Path
import shutil
import signal
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from test_library_kit import (ADDON_MANIFEST, DEFAULT_MANIFEST, CONSOLE, PNG, cart, with_manifest,
                              write_cart as kit_write_cart)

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
            download_stall=3.0, download_reserve=0)
        self.lock = threading.RLock()
        self.events = Events()
        self.sent = []
        self.failures = {}
        self.game = None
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
    if manifest != DEFAULT_MANIFEST:
        data = with_manifest(data, manifest)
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
        self.root = tempfile.mkdtemp(prefix="cmx-library-store-")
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
        gid = urls.game_id(urls.manifest_url(url))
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
                if not self.lib.dls:
                    return True
            time.sleep(0.02)
        return False


class GameSettings(StoreCase):
    def wait_counts(self):
        with self.sup.lock:
            worker = self.lib._data_indexer
        if worker:
            worker.join(5)
            self.assertFalse(worker.is_alive())

    def test_default_internet_for_old_records_and_toggle_survives_restart(self):
        gid = self.game("demo", "installed", cart=True)
        old = self.on_disk(gid)
        del old["internet"]
        Path(self.lib.record_path(gid)).write_text(json.dumps(old))
        self.lib = store.Library(self.sup)
        self.lib.reconcile()
        self.assertIs(self.cmd("game", id=gid)[0]["game"]["internet"], True)
        for invalid in ("false", 0, 1, None):
            self.assertFalse(self.cmd("set_internet", id=gid, enabled=invalid)[0]["ok"])
        self.assertTrue(self.cmd("set_internet", id=gid, enabled=False)[0]["ok"])
        self.assertIn({"event": "library_changed", "id": gid}, self.sup.sent)
        self.assertTrue(self.lib.writer.flush(5))
        self.lib = store.Library(self.sup)
        self.lib.reconcile()
        self.assertIs(self.cmd("game", id=gid)[0]["game"]["internet"], False)
        with mock.patch.object(self.sup, "running_game_id", return_value=gid):
            for cmd in ("set_internet", "clear_data"):
                self.assertEqual(self.cmd(cmd, id=gid, enabled=True)[0]["error"], "running")
        for cmd in ("set_internet", "clear_data"):
            self.assertEqual(self.cmd(cmd, id="absent", enabled=True)[0]["error"], "no_such_game")

    def test_shared_downloads_clear_and_delete(self):
        gid = self.game("demo", "installed", cart=True)
        data = Path(self.lib.data_dir(gid))
        locked = data / "assets"
        locked.mkdir(parents=True)
        (locked / "content").write_bytes(b"new levels")
        save = Path(self.lib.save_dir(gid), "progress")
        save.parent.mkdir(parents=True)
        save.write_bytes(b"progress")
        with self.sup.lock:
            self.assertTrue(self.lib.cmd_clear_save({"id": gid})["had_save"])
            other = self.lib.cmd_add_profile({"name": "Guest"})["id"]
            self.lib.cmd_set_profile({"id": other})
        other_save = Path(self.lib.save_dir(gid), "progress")
        other_save.parent.mkdir(parents=True)
        other_save.write_bytes(b"guest")
        self.cmd("game", id=gid)
        self.wait_counts()
        self.assertEqual(self.cmd("game", id=gid)[0]["game"]["data_bytes"], 10)
        self.assertEqual(self.cmd("storage")[0]["data_bytes"], 10)
        (locked / "save-link").symlink_to(other_save.parent)
        locked.chmod(0)
        self.assertTrue(self.cmd("clear_data", id=gid)[0]["ok"])
        self.assertFalse(self.cmd("game", id=gid)[0]["game"]["has_data"])
        self.assertFalse(data.exists())
        self.assertTrue(self.lib.writer.flush(5))
        self.assertEqual(list(Path(self.lib.root).glob(".trash-*")), [])
        self.assertEqual(other_save.read_bytes(), b"guest")
        locked.mkdir(parents=True)
        (locked / "new").touch()
        locked.chmod(0o500)
        self.assertTrue(self.cmd("remove", id=gid)[0]["ok"])
        self.assertTrue(self.lib.writer.flush(5))
        self.assertEqual(os.listdir(self.lib.root), [])
        self.assertEqual(other_save.read_bytes(), b"guest")

    def test_reconcile_keeps_present_dev_downloads_and_clears_locked_trash(self):
        self.sup.args.carts = os.path.join(self.root, "carts")
        os.makedirs(self.sup.args.carts)
        Path(self.sup.args.carts, "kept.cmx").touch()
        for name in ("kept", "gone"):
            path = Path(self.lib.dev_data_dir(name), "pack")
            path.mkdir(parents=True)
            (path / "file").write_bytes(b"dlc")
        Path(self.lib.dev_data_dir("gone"), "pack").chmod(0)
        trash = Path(self.lib.root, ".trash-removed", "locked")
        trash.mkdir(parents=True)
        (trash / "receipt").touch()
        trash.chmod(0)
        gid = self.game("demo", "installed", cart=True)
        cleared = Path(self.lib.dir(gid), ".trash-data-42")
        cleared.mkdir()
        (cleared / "receipt").touch()
        cleared.chmod(0)
        self.lib.reconcile()
        self.wait_counts()
        self.assertTrue(self.lib.writer.flush(5))
        self.assertFalse(trash.parent.exists())
        self.assertFalse(cleared.exists())
        self.assertFalse(os.path.exists(self.lib.dev_data_dir("gone")))
        self.assertEqual(self.cmd("storage")[0]["data_bytes"], 3)

    def test_clear_remains_available_for_empty_files_or_an_unreadable_root(self):
        gid = self.game("demo", "installed", cart=True)
        data = Path(self.lib.data_dir(gid))
        for lock_root in (False, True):
            data.mkdir()
            (data / "empty").touch()
            if lock_root:
                data.chmod(0)
            self.cmd("game", id=gid)
            self.wait_counts()
            row = self.cmd("game", id=gid)[0]["game"]
            self.assertTrue(row["has_data"])
            self.assertEqual(row["data_bytes"], 0)
            reply = self.cmd("clear_data", id=gid)[0]
            self.assertTrue(reply["ok"], reply)
            self.assertTrue(self.lib.writer.flush(5))
            self.assertEqual(list(data.parent.glob(".trash-*")), [])

    def test_startup_index_never_blocks_commands_or_restores_stale_counts(self):
        for action in ("clear_data", "remove", "poll"):
            with self.subTest(action=action):
                gid = self.game(action)
                path = self.lib.data_dir(gid)
                os.mkdir(path)
                item = Path(path, "pack")
                item.write_bytes(b"old")
                scanned, resume = threading.Event(), threading.Event()
                measure = store.data_usage

                def delayed(path_to_scan):
                    usage = measure(path_to_scan)
                    if path_to_scan == path:
                        scanned.set()
                        resume.wait(5)
                    return usage

                with mock.patch.object(store, "data_usage", delayed):
                    try:
                        with self.sup.lock:
                            self.lib.reconcile()
                        self.assertTrue(scanned.wait(2))
                        self.assertIsNone(self.cmd("game", id=gid)[0]["game"]["data_bytes"])
                        self.assertIsNone(self.cmd("storage")[0]["data_bytes"])
                        if action == "poll":
                            item.write_bytes(b"new content")
                            with self.sup.lock:
                                self.lib.publish_data(path, measure(path))
                        else:
                            self.assertTrue(self.cmd(action, id=gid)[0]["ok"])
                    finally:
                        resume.set()
                        self.wait_counts()
                if action == "poll":
                    self.assertEqual(self.cmd("game", id=gid)[0]["game"]["data_bytes"], 11)
                else:
                    self.assertNotIn(path, self.lib.data_sizes)


class CatalogSnapshotRace(StoreCase):
    def test_catalog_evaluates_cached_requirements_against_current_profile(self):
        catalogs = self.lib.catalogs
        source = catalogs._source("https://example.test/catalog.json")
        source["checked_at"] = source["attempt"] = time.time()
        cid = source["id"]
        catalogs.sources[cid] = source
        entry_url = self.url("browse")
        catalogs.entries[cid] = [{"manifest": entry_url}]
        record = {"name": "Browse", "hardware": {"graphics": {"gles": "3.1"}}}
        catalogs.metadata._cache(entry_url, record, 30)
        for version, expected in [("2.0", "refuse"), ("3.2", "ok")]:
            self.sup.hardware_profile = {"graphics": {"gles": version}}
            row = catalogs.cmd_catalog({"id": cid})["games"][0]
            self.assertEqual(row["hardware_compat"]["status"], expected)
        self.assertNotIn("hardware_compat", catalogs.metadata.get(entry_url))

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
        self.assertIsNone(self.lib.dls[b].proc)
        dup_dl = self.cmd("download", id=b)[0]
        self.assertEqual((dup_dl["ok"], dup_dl.get("already")), (True, True))
        already = self.cmd("download", id=a)[0]
        self.assertEqual((already["ok"], already["error"]), (False, "already_installed"))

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
            self.assertEqual(self.lib.dls, {})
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
                dl = self.lib.dls.get(gid)
                if dl and dl.state == "downloading":
                    return gid, dl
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
        gid = urls.game_id(urls.manifest_url(url))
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
        self.assertEqual(r1["id"], urls.game_id("http://127.0.0.1:9/same.cmx.json"))
        self.assertEqual(self.lib.games[r1["id"]]["normalized_url"], "http://127.0.0.1:9/same.cmx")
        self.cmd("cancel_download", id=r1["id"])
        self.wait_download_end()
        self.assertTrue(self.lib.writer.flush(10))
        reloaded = store.Library(self.sup)
        reloaded.reconcile()
        self.assertEqual(reloaded.games[r1["id"]]["normalized_url"], "http://127.0.0.1:9/same.cmx")

    def test_recovery_publishes_staged_cover_with_updated_tree(self):
        gid = self.installed("interrupted", cover=("cover.jpg", JPEG))
        directory = self.lib.dir(gid)
        os.mkdir(os.path.join(directory, ".root-old-123"))
        with open(self.lib.installed_path(gid)) as f:
            updated = {**json.load(f), "cover": "cover.png"}
        with open(self.lib.installed_path(gid) + ".new", "w") as f:
            json.dump(updated, f)
        with open(os.path.join(directory, "cover.new.png"), "wb") as f:
            f.write(PNG)
        self.assertTrue(self.lib.clear_half_install(gid))
        with open(os.path.join(directory, "cover.png"), "rb") as f:
            self.assertEqual(f.read(), PNG)
        self.assertEqual(self.lib.installed_info(gid)["cover"], "cover.png")
        self.assertFalse(os.path.exists(os.path.join(directory, "cover.jpg")))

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


# Stands in for fetch.py to say what --context it was given, as an
# "offline" failure's detail.
CONTEXT_WORKER = """#!/usr/bin/env python3
import json, sys
a = sys.argv
ctx = json.load(open(a[a.index("--context") + 1])) if "--context" in a else None
print(json.dumps({"state": "failed", "error": {"kind": "offline", "retryable": True, "detail": json.dumps(ctx)}}))
"""

LEVELS = cart(program=False, files=[("levels/1.dat", b"ice")])


class Addons(StoreCase):
    """Add-ons in the library: what the worker is told to pick a game
    from, a record attached to its game (or a failed tile of its own), the
    grid and the game page, removing a game with its add-ons (and
    reconcile finishing that after a crash), and an add-on left alone
    while its game is running."""

    def setUp(self):
        super().setUp()
        self.base = self.game("blocks", state="installed", cart=True)

    def record(self, name, parent=None, state="not_installed"):
        url = urls.normalize(self.url(name))
        gid = urls.game_id(urls.manifest_url(url))
        os.makedirs(self.lib.dir(gid))
        rec = self.lib.new_record(url, url, gid)
        rec.update(state=state, parent=parent)
        with self.sup.lock:
            self.lib.games[gid] = rec
            self.lib.write(rec)
        return gid

    def run_download(self, gid, lines, final, updating=False):
        """A worker's lines and outcome, as read_worker hands them on."""
        with self.sup.lock:
            dl = store.Download(gid, updating=updating)
            self.lib.dls[gid] = dl
            for m in lines:
                self.lib.on_line(dl, m)
            dl.final = final
            self.lib.on_exit(dl, 0)
        return self.lib.games.get(gid)

    def metadata(self, parent, kind="addon", name="Winter Levels"):
        return {"state": "metadata", "meta": {"name": name, "name_source": "manifest", "version": "1.0.0",
                                              "players": None, "notes": []},
                "manifest": ADDON_MANIFEST, "size": len(LEVELS), "release": 1, "cover": None, "kind": kind,
                "manifest_id": ADDON_MANIFEST["id"] if kind == "addon" else DEFAULT_MANIFEST["id"],
                "addon_for": DEFAULT_MANIFEST["id"] if kind == "addon" else None, "parent": parent}

    def installed_addon(self, name="winter", parent=None, manifest=ADDON_MANIFEST):
        """An add-on downloaded and attached to the base game, as the worker
        does it."""
        gid = self.record(name)
        parent = parent or self.base
        res, sha = install(self.lib, gid, LEVELS, manifest)
        rec = self.run_download(gid, [self.metadata(parent)], {
            "state": "installed", "size": len(LEVELS), "sha256": sha, "validation": res, "parent": parent})
        self.assertEqual(rec["state"], "installed", rec)
        return gid

    def test_hardware_blocked_game_keeps_installed_addons(self):
        gid = self.installed_addon()
        game = self.lib.games[self.base]
        game["validation"]["manifest"]["hardware"] = {"memory_mb": 4096}
        self.sup.hardware_profile = {"memory_max_mb": 1024}
        self.lib.reconcile_one(game, [])
        self.lib.reconcile_addons([])
        self.assertEqual(game["unplayable"]["reason"], "hardware_memory")
        self.assertEqual(self.lib.games[gid]["parent"], self.base)
        self.assertEqual(self.lib.games[gid]["state"], "installed")
        self.assertTrue(os.path.isdir(self.lib.cart(gid)))

    def test_downloaded_data_and_internet_are_owned_by_game(self):
        gid = self.installed_addon()
        game = self.cmd("game", id=gid)[0]["game"]
        for field in ("internet", "data_bytes", "has_data"):
            self.assertNotIn(field, game)
        self.assertFalse(self.cmd("set_internet", id=gid, enabled=False)[0]["ok"])
        self.assertFalse(self.cmd("clear_data", id=gid)[0]["ok"])
        self.assertFalse(os.path.exists(self.lib.data_dir(gid)))

    def test_what_the_worker_picks_from(self):
        self.sup.args.fetch_python = os.path.join(self.root, "context-fetch")
        with open(self.sup.args.fetch_python, "w") as f:
            f.write(CONTEXT_WORKER)
        os.chmod(self.sup.args.fetch_python, 0o755)
        attached = self.installed_addon()
        self.game("not-yet", state="failed")
        r, _ = self.cmd("add", url=self.url("spring"), parent=self.base)
        self.assertTrue(r["ok"], r)
        self.assertTrue(self.wait_download_end())
        with self.sup.lock:
            rec = self.lib.games[r["id"]]
            ctx = json.loads(rec["error"]["detail"])
        self.assertEqual(ctx, {
            "games": [{"gid": self.base, "manifest_id": DEFAULT_MANIFEST["id"], "name": "Test Cart"}],
            "attached": {self.base: [{"gid": attached, "manifest_id": ADDON_MANIFEST["id"],
                                      "name": "Winter Levels"}]},
            "parent": self.base})
        self.assertFalse(os.path.exists(self.lib.context_path(r["id"])), "gone with its worker")
        # A pin must be a game that's there.
        self.assertEqual(self.cmd("add", url=self.url("x"), parent="nope")[0]["error"], "no_such_game")
        self.assertEqual(self.cmd("add", url=self.url("x"), parent=attached)[0]["error"], "no_such_game")

    def test_attached_to_its_game(self):
        gid = self.installed_addon()
        with self.sup.lock:
            rec = self.lib.games[gid]
            self.assertEqual((rec["kind"], rec["manifest_id"], rec["parent"]),
                             ("addon", ADDON_MANIFEST["id"], self.base))
            self.assertEqual(self.lib.games[self.base]["kind"], "game")
        lib = self.cmd("library")[0]
        self.assertEqual([g["id"] for g in lib["games"]], [self.base], "on its game's page, not a tile")
        self.assertEqual(lib["games"][0]["kind"], "game")
        game = self.cmd("game", id=self.base)[0]["game"]
        self.assertEqual((game["kind"], game["manifest_id"], game["parent"]),
                         ("game", DEFAULT_MANIFEST["id"], None))
        [a] = game["addons"]
        self.assertEqual({k: a[k] for k in ("id", "manifest_id", "name", "version", "state", "size", "download")},
                         {"id": gid, "manifest_id": ADDON_MANIFEST["id"], "name": "Winter Levels",
                          "version": "1.0.0", "state": "installed", "size": len(LEVELS), "download": None})
        addon = self.cmd("game", id=gid)[0]["game"]
        self.assertEqual((addon["kind"], addon["parent"], addon["parent_name"], addon["addons"],
                          addon["addon_for"]), ("addon", self.base, "Test Cart", [], DEFAULT_MANIFEST["id"]))
        self.assertIsNone(self.lib.check_installed(gid), "an add-on has no program to look for")
        st = self.cmd("storage")[0]
        self.assertEqual(st["games"], 1)
        self.assertEqual(st["carts_bytes"], sum(self.lib.tree_bytes(r) for r in self.lib.games.values()))

    def test_one_that_couldnt_attach_is_a_tile_of_its_own(self):
        gid = self.record("lost")
        err = {"kind": "addon_needs_game", "retryable": True, "detail": "install com.example.game first"}
        rec = self.run_download(gid, [self.metadata(None)], {"state": "failed", "error": err})
        self.assertEqual((rec["kind"], rec["parent"], rec["state"], rec["error"]), ("addon", None, "failed", err))
        lib = self.cmd("library")[0]["games"]
        self.assertEqual({g["id"]: (g["kind"], g["state"]) for g in lib},
                         {self.base: ("game", "installed"), gid: ("addon", "failed")})
        self.assertEqual(self.cmd("game", id=self.base)[0]["game"]["addons"], [])

    def test_a_pinned_one_waits_on_its_games_page(self):
        r, _ = self.cmd("add", url=self.url("pinned"), parent=self.base)
        self.assertTrue(self.wait_download_end())
        gid = r["id"]
        self.assertEqual(self.lib.games[gid]["parent"], self.base)
        self.assertNotIn(gid, [g["id"] for g in self.cmd("library")[0]["games"]])
        self.assertEqual([a["id"] for a in self.cmd("game", id=self.base)[0]["game"]["addons"]], [gid])
        # It was a game's link: a tile of its own, saying so.
        err = {"kind": "addon_wrong_game", "retryable": False, "detail": "this is a game, not an add-on"}
        rec = self.run_download(gid, [self.metadata(None, kind="game")], {"state": "failed", "error": err})
        self.assertEqual((rec["kind"], rec["parent"]), ("game", None))
        self.assertIn(gid, [g["id"] for g in self.cmd("library")[0]["games"]])

    def test_a_refusal_keeps_the_pin(self):
        """Pinned to a game that isn't ready: refused, and still on that
        game's page for a Retry there, never re-pointed."""
        gid = self.record("pinned", parent=self.base)
        err = {"kind": "addon_needs_game", "retryable": True, "detail": "this add-on is for com.example.game"}
        rec = self.run_download(gid, [self.metadata(None)], {"state": "failed", "error": err})
        self.assertEqual((rec["kind"], rec["parent"], rec["state"]), ("addon", self.base, "failed"))
        self.assertNotIn(gid, [g["id"] for g in self.cmd("library")[0]["games"]])
        self.assertEqual([a["id"] for a in self.cmd("game", id=self.base)[0]["game"]["addons"]], [gid])
        with self.sup.lock:
            self.assertEqual(self.lib.fetch_context(rec)["parent"], self.base)

    def test_added_again_from_its_game_its_pinned_there(self):
        """One that couldn't pick a game (two copies of it): added again
        with a parent, it's pinned to that one and downloads again."""
        gid = self.record("loose", state="failed")
        with self.sup.lock:
            self.lib.games[gid].update(kind="addon", error={"kind": "addon_ambiguous", "retryable": False})
        r, _ = self.cmd("add", url=self.url("loose"), parent=self.base)
        self.assertEqual((r["ok"], r["id"], r["duplicate"], r["started"]), (True, gid, False, True), r)
        self.assertTrue(self.wait_download_end())
        with self.sup.lock:
            self.assertEqual(self.lib.games[gid]["parent"], self.base)
        self.assertEqual(self.sup.events.kinds("addon_pinned")[-1]["parent"], self.base)
        # Pinned already: a duplicate, as any link that's here.
        other = self.game("other", state="installed", cart=True)
        r, _ = self.cmd("add", url=self.url("loose"), parent=other)
        self.assertTrue(r["duplicate"])
        with self.sup.lock:
            self.assertEqual(self.lib.games[gid]["parent"], self.base)
        # A game's link is never pinned.
        r, _ = self.cmd("add", url=self.url("other"), parent=self.base)
        self.assertTrue(r["duplicate"])
        self.assertIsNone(self.lib.games[other]["parent"])

    def test_an_add_on_not_attached_yet_holds_up_its_game(self):
        """An add-on downloading again, not attached yet: its game, known
        by id from the try before, waits for it; another game doesn't."""
        gid = self.record("retrying", state="downloading")
        other = self.game("other", state="installed", cart=True)
        with self.sup.lock:
            self.lib.games[other]["manifest_id"] = "com.example.other"
            self.lib.dls[gid] = store.Download(gid)
            self.assertIsNone(self.lib.busy_addon(self.base), "its kind isn't known yet")
            self.lib.games[gid].update(kind="addon", addon_for=DEFAULT_MANIFEST["id"])
            self.assertEqual(self.lib.busy_addon(self.base)["id"], gid)
            self.assertIsNone(self.lib.busy_addon(other))
            self.lib.dls.pop(gid, None)

    def test_a_game_from_before_ids_is_one_to_pin_to(self):
        """In the worker's context with no id, so a pin to it can say an
        update is what it needs."""
        gid = self.record("pin-old", parent=self.base)
        with self.sup.lock:
            self.lib.games[self.base]["manifest_id"] = None
            ctx = self.lib.fetch_context(self.lib.games[gid])
        self.assertEqual(ctx["games"], [{"gid": self.base, "manifest_id": None, "name": "Test Cart"}])

    def test_its_game_gone_by_the_time_its_installed(self):
        gid = self.record("late")
        res, sha = install(self.lib, gid, LEVELS, ADDON_MANIFEST)
        with self.sup.lock:
            self.lib.games[self.base]["manifest_id"] = "com.example.another"
        rec = self.run_download(gid, [self.metadata(self.base)], {
            "state": "installed", "size": len(LEVELS), "sha256": sha, "validation": res, "parent": self.base})
        self.assertEqual((rec["state"], rec["parent"], rec["error"]["kind"]), ("failed", None, "addon_needs_game"))
        self.assertIsNone(self.lib.installed_info(gid), "its tree went")

    def test_removing_a_game_removes_its_add_ons(self):
        a1 = self.installed_addon("a1")
        a2 = self.installed_addon("a2", manifest={**ADDON_MANIFEST, "id": "com.example.spring"})
        other = self.game("other", state="installed", cart=True)
        with self.sup.lock:
            self.lib.dls[a2] = store.Download(a2)  # its update under way
        r, _ = self.cmd("remove", id=self.base)
        self.assertEqual((r["ok"], sorted(r["addons_removed"])), (True, sorted([a1, a2])))
        self.assertEqual(set(self.lib.games), {other})
        self.assertEqual(self.lib.dls, {})
        self.assertTrue(self.lib.writer.flush(10))
        self.assertEqual(sorted(n for n in os.listdir(self.lib.root) if not n.startswith(".")), [other])
        removed = {e["id"]: e["parent"] for e in self.sup.events.kinds("removed")}
        self.assertEqual(removed, {a1: self.base, a2: self.base, self.base: None})

    def test_removing_an_add_on_is_only_it(self):
        gid = self.installed_addon()
        before = len(self.sup.events.kinds("library_changed"))
        r, _ = self.cmd("remove", id=gid)
        self.assertTrue(r["ok"])
        self.assertEqual(set(self.lib.games), {self.base})
        self.assertEqual(self.cmd("game", id=self.base)[0]["game"]["addons"], [])
        changed = [e["id"] for e in self.sup.events.kinds("library_changed")[before:]]
        self.assertIn(self.base, changed)

    def test_reconcile_adopts_add_on_parent_from_installed_json(self):
        """A crash after installed.json lands but before game.json records
        the parent: reconcile adopts the install and keeps its parent."""
        gid = self.record("adopted", state="downloading")
        install(self.lib, gid, LEVELS, ADDON_MANIFEST, parent=self.base)
        self.assertTrue(self.lib.writer.flush(10))
        lib = self.lib = store.Library(self.sup)
        notes = lib.reconcile()
        self.assertIn(("cart_adopted", gid), notes)
        self.assertNotIn(("addon_detached", gid), notes)
        self.assertEqual((lib.games[gid]["state"], lib.games[gid]["parent"]), ("installed", self.base))
        self.assertIsNotNone(lib.installed_info(gid))

    def test_reconcile_finishes_a_removal(self):
        """The game's directory went and the console with it before its
        add-ons': they go at the start; and an installed add-on whose
        game isn't there to attach to is detached."""
        gone = self.installed_addon("gone", manifest={**ADDON_MANIFEST, "id": "com.example.gone"})
        kept = self.installed_addon("kept", manifest={**ADDON_MANIFEST, "id": "com.example.kept"})
        other = self.game("other", state="installed", cart=True)
        stray = self.installed_addon("stray", manifest={**ADDON_MANIFEST, "id": "com.example.stray"})
        with self.sup.lock:
            self.lib.games[stray]["parent"] = None
            self.lib.write(self.lib.games[stray])
            self.lib.games[gone]["parent"] = "0" * 16  # a game whose directory has gone
            self.lib.write(self.lib.games[gone])
        self.assertTrue(self.lib.writer.flush(10))
        lib = self.lib = store.Library(self.sup)
        notes = lib.reconcile()
        self.assertIn(("addon_orphan_removed", gone), notes)
        self.assertIn(("addon_detached", stray), notes)
        self.assertEqual(set(lib.games), {self.base, kept, other, stray})
        self.assertEqual((lib.games[stray]["state"], lib.games[stray]["error"]["kind"]),
                         ("failed", "addon_needs_game"))
        self.assertEqual(lib.games[kept]["state"], "installed")
        self.assertTrue(lib.writer.flush(10))
        self.assertFalse(os.path.exists(lib.dir(gone)))
        # And a record from before add-ons is a game's.
        with open(lib.record_path(other)) as f:
            old = json.load(f)
        for k in ("kind", "manifest_id", "parent"):
            old.pop(k)
        self.assertEqual(lib.summary(old)["kind"], "game")

    def test_reconcile_leaves_an_unreadable_games_add_ons(self):
        """A game whose game.json can't be read is an orphan, left for a
        person, cart and all: its add-ons are left with it."""
        gid = self.installed_addon()
        self.assertTrue(self.lib.writer.flush(10))
        with open(self.lib.record_path(self.base), "w") as f:
            f.write("{cut short")
        lib = self.lib = store.Library(self.sup)
        notes = lib.reconcile()
        self.assertIn(("addon_parent_orphan", f"{gid}: {self.base}"), notes)
        self.assertNotIn(("addon_detached", gid), notes)
        self.assertEqual((lib.games[gid]["state"], lib.games[gid]["parent"]), ("installed", self.base))
        self.assertIsNotNone(lib.installed_info(gid))

    def test_left_alone_while_its_game_runs(self):
        gid = self.installed_addon()
        with self.sup.lock:
            self.lib.games[gid]["update"] = {"state": "paused", "partial": {"got": 1, "total": 2}}
        self.sup.running_game_id = lambda: self.base
        for cmd in ("update", "remove", "discard_download"):
            r, _ = self.cmd(cmd, id=gid)
            self.assertEqual((r["ok"], r["error"]), (False, "running"), cmd)
        pinned = self.record("pending", parent=self.base, state="not_installed")
        r, _ = self.cmd("download", id=pinned)
        self.assertEqual((r["ok"], r["error"]), (False, "running"), "download")
        self.assertEqual(self.cmd("remove", id=self.base)[0]["error"], "running")
        self.sup.running_game_id = lambda: None
        self.assertTrue(self.cmd("remove", id=gid)[0]["ok"])

    def test_an_update_gives_a_game_its_id(self):
        with self.sup.lock:
            self.lib.games[self.base]["manifest_id"] = None
            res = dict(self.lib.games[self.base]["validation"])
        self.lib.apply_validation(self.lib.games[self.base], res)
        self.assertEqual(self.lib.games[self.base]["manifest_id"], DEFAULT_MANIFEST["id"])


class Trees(unittest.TestCase):
    """The installed tree. Nothing reads one whole under the lock, where a
    big one (tens of thousands of files, gigabytes) would hold the
    supervisor for minutes: a launch looks for the manifest and the
    program, and an install the record doesn't know is taken from its
    installed.json."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="cmx-library-tree-")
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
        gid = urls.game_id(urls.manifest_url(url))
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

    def test_hardware_refusal_survives_reboot_and_reprobe_restores_the_install(self):
        gid, rec = self.put("hardware")
        rec["validation"]["manifest"]["hardware"] = {"graphics": {"vulkan": "1.2"}}
        self.sup.hardware_profile = {"graphics": {"gles": "3.0"}, "memory_max_mb": 2048}
        self.lib.reconcile_one(rec, [])
        self.assertEqual(rec["unplayable"]["reason"], "hardware_graphics")
        self.assertTrue(os.path.isdir(self.lib.cart(gid)))
        # Reboot after moving the card to a machine whose first probe fails.
        self.sup.hardware_profile["graphics"] = None
        self.lib.reconcile_one(rec, [])
        self.assertEqual(rec["state"], "installed")
        # The retry now identifies the actual hardware.
        self.sup.hardware_profile["graphics"] = {"vulkan": "1.1"}
        self.lib.recheck_hardware()
        self.assertEqual(rec["state"], "unplayable")
        self.sup.hardware_profile["graphics"] = {"vulkan": "1.2"}
        self.lib.recheck_hardware()
        self.assertEqual(rec["state"], "installed")
        self.assertIsNone(self.lib.check_installed(gid))

    def test_probe_recovery_during_update_preserves_refusal_and_cleans_partial_on_exit(self):
        self.sup.hardware_profile = {"graphics": {"gles": "3.0"}}
        for outcome in ("up_to_date", "cancelled", "failed"):
            with self.subTest(outcome):
                gid, rec = self.put(outcome)
                rec["validation"]["manifest"]["hardware"] = {"graphics": {"vulkan": "1.2"}}
                self.lib.dls[gid] = dl = store.Download(gid, updating=True)
                rec["update"] = {"state": "downloading"}
                files = (self.lib.part(gid), self.lib.sidecar(gid))
                for path in files:
                    with open(path, "wb") as stream:
                        stream.write(b"{}")
                self.lib.recheck_hardware()
                self.assertEqual(rec["state"], "unplayable")
                self.assertTrue(all(os.path.exists(path) for path in files))
                dl.final = {"state": outcome}
                self.lib.on_exit(dl, 0)
                self.assertEqual((rec["state"], rec["unplayable"]["reason"]), ("unplayable", "hardware_graphics"))
                self.assertIsNone(rec["update"])
                self.assertFalse(any(os.path.exists(path) for path in files))
                self.assertTrue(os.path.isdir(self.lib.cart(gid)))

    def test_reboot_repairs_stale_installed_state_and_removes_paused_update(self):
        gid, rec = self.put("blocked-on-boot")
        req = {"graphics": {"vulkan": "1.2"}}
        rec["validation"]["manifest"]["hardware"] = req
        self.sup.hardware_profile = {"graphics": {"gles": "2.0"}}
        self.lib.reconcile_one(rec, [])
        # A stale installed record already contains the correct refusal reason.
        rec.update(state="installed", update={"state": "paused", "partial": {"got": 7}})
        for path in (self.lib.part(gid), self.lib.sidecar(gid)):
            with open(path, "wb") as stream:
                stream.write(b"partial")
        self.lib.reconcile_one(rec, [])
        self.assertEqual((rec["state"], rec["unplayable"]["reason"]), ("unplayable", "hardware_graphics"))
        self.assertIsNone(rec["update"])
        self.assertFalse(os.path.exists(self.lib.part(gid)))
        self.assertFalse(os.path.exists(self.lib.sidecar(gid)))

    def test_reprobe_frees_a_paused_download_when_the_console_cannot_run_it(self):
        gid, rec = self.put("paused-cart", state="not_installed", record=False)
        shutil.rmtree(self.lib.cart(gid))
        os.unlink(self.lib.installed_path(gid))
        rec.update(hardware={"graphics": {"vulkan": "1.2"}}, partial={"got": 7})
        for path in (self.lib.part(gid), self.lib.sidecar(gid)):
            with open(path, "wb") as stream:
                stream.write(b"partial")
        self.sup.hardware_profile = {"graphics": {}}
        self.lib.recheck_hardware()
        self.assertEqual(rec["state"], "unplayable")
        self.assertIsNone(rec["partial"])
        self.assertFalse(os.path.exists(self.lib.part(gid)))
        self.assertFalse(os.path.exists(self.lib.sidecar(gid)))

    def test_install_finishing_after_probe_recovery_reports_hardware_failure(self):
        gid, rec = self.put("late-install", state="downloading")
        res = rec["validation"]
        res["manifest"]["hardware"] = {"graphics": {"vulkan": "1.2"}}
        self.lib.dls[gid] = dl = store.Download(gid)
        self.sup.hardware_profile = {"graphics": {}}
        self.lib.recheck_hardware()
        dl.final = {"state": "installed", "validation": res, "sha256": rec["sha256"], "size": rec["size"]}
        self.lib.on_exit(dl, 0)
        event = self.sup.events.kinds("download")[-1]
        self.assertEqual(rec["state"], "unplayable")
        self.assertEqual((dl.state, event["state"], event["error"]["kind"]), ("failed", "failed", "invalid_cart"))
        self.assertEqual(event["error"]["reason"], rec["unplayable"]["reason"])
        self.assertEqual(event["error"]["detail"], rec["unplayable"]["detail"])

    def test_reprobe_refreshes_every_active_update_context(self):
        self.sup.hardware_profile = {"graphics": {"gles": "3.0"}}
        for name in ("one", "two"):
            gid, _ = self.put(name)
            self.lib.dls[gid] = dl = store.Download(gid, updating=True)
            dl.proc = object()
        self.lib.recheck_hardware()
        for gid in self.lib.dls:
            with open(self.lib.context_path(gid)) as f:
                self.assertEqual(json.load(f)["hardware_profile"], self.sup.hardware_profile)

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
        self.lib.record_run(gid, 0, 1.0, "missing_library", "x", 1, None)
        self.assertEqual(rec["state"], "unplayable")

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
    def test_up_to_date_check_refreshes_validators_only_from_a_full_reply(self):
        gid = self.game("validators", state="installed", cart=True)
        rec = self.lib.games[gid]
        old = {"etag": '"a"', "weak_etag": 'W/"a"', "last_modified": "Mon, 01 Jan 2026 00:00:00 GMT",
               "final_url": rec["normalized_url"]}
        new = {"etag": '"b"', "last_modified": "Tue, 02 Jan 2026 00:00:00 GMT",
               "final_url": rec["normalized_url"] + "?v=2"}
        replies = (
            ("not_modified", {"state": "checked", "status": "up_to_date", "final_url": new["final_url"]}, old),
            ("rollback_ignored", {"state": "checked", "status": "up_to_date", "rollback_ignored": True,
                                  "etag": '"c"', "weak_etag": None}, old),
            # A full reply carries the manifest hash, and a validator it omits has expired.
            ("http_200", {"state": "checked", "status": "up_to_date", "manifest_sha256": "0" * 64, **new},
             dict(new, weak_etag=None)),
        )
        for name, msg, want in replies:
            with self.subTest(name), self.sup.lock:
                rec.update(old)
                self.lib._on_update_check_done(gid, {"cancelled": False}, msg, 0, None)
                self.assertEqual({k: rec.get(k) for k in old}, want)
                self.assertEqual(rec["update"]["state"], "up_to_date")
        self.assertTrue(self.lib.writer.flush(5))

    def test_stale_offers_and_unplayable_partial_never_displace_installed_game(self):
        gid = self.game("offers", state="installed", cart=True)
        rec = self.lib.games[gid]
        self.sup.hardware_profile = {"graphics": {"gles": "2.0"}}
        hardware = {"graphics": {"gles": "3.1"}}
        # A reply from a worker started before the supervisor probe recovered.
        msg = {"state": "checked", "status": "update_available", "hardware": hardware}
        self.lib._on_update_check_done(gid, {"cancelled": False}, msg, 0, None)
        self.assertEqual(rec["update"]["state"], "up_to_date")
        for offer in ({"state": "available", "hardware": hardware}, {"state": "available"}):
            rec["update"] = offer
            self.lib.reconcile_one(rec, [])
            self.assertIsNone(rec["update"])
        # A pre-profile paused update can still be identified from its sidecar.
        rec["update"] = {"state": "paused", "partial": {"got": 7, "total": 42}}
        with open(self.lib.sidecar(gid), "w") as f:
            json.dump({"updating": True, "manifest": {**DEFAULT_MANIFEST, "hardware": hardware}}, f)
        with open(self.lib.part(gid), "wb") as f:
            f.write(b"partial")
        self.lib.reconcile_one(rec, [])
        self.assertIsNone(rec["update"])
        self.assertFalse(os.path.exists(self.lib.part(gid)))
        self.assertEqual(rec["state"], "installed")
        self.assertTrue(os.path.isdir(self.lib.cart(gid)))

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
                "cart_url": "https://studio.example/latest.cmx",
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
        self.assertEqual(self.lib.games[gid]["normalized_url"], "http://127.0.0.1:9/fromphone.cmx")
        self.cmd("cancel_download", id=gid)
        self.wait_download_end()

        stopped = self.cmd("link_drop_stop")[0]
        self.assertTrue(stopped["ok"] and not stopped["active"], stopped)

    def test_link_drop_upload_end_to_end_replace_rollback_addon_and_saves(self):
        import urllib.error
        import urllib.request

        # Use the real fetch.py worker so staged uploads are genuinely validated & unpacked.
        self.sup.args.fetch_python = sys.executable

        r = self.cmd("link_drop_start")[0]
        self.assertTrue(r["ok"] and r["active"], r)
        self.addCleanup(lambda: self.cmd("link_drop_stop"))
        upload_url = f"http://127.0.0.1:{r['port']}/{r['url'].rsplit('/', 1)[-1]}/upload"

        def upload(blob, name="game.cmx"):
            req = urllib.request.Request(
                upload_url,
                data=blob,
                headers={"Content-Type": "application/octet-stream", "X-Couchmix-Filename": name},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                body = json.loads(e.read().decode("utf-8"))
                e.close()
                return e.code, body

        # 1. Fresh upload with embedded cover.png
        mid = "com.example.lan-drop"
        self.sup.hardware_profile = {"graphics": {"vulkan": "1.2"}}
        v1 = globals()["cart"](
            manifest={**DEFAULT_MANIFEST, "id": mid, "name": "Lan Drop", "version": "1.0", "release": 1,
                      "hardware": {"graphics": {"vulkan": "1.2"}}},
            cover=PNG,
            files=[("assets/v.txt", b"v1")],
        )
        code, res = upload(v1, "lan-drop.cmx")
        self.assertEqual(code, 200, res)
        self.assertTrue(res["ok"])
        gid = res["id"]
        self.assertEqual(gid, urls.game_id(f"local:{mid}"))
        self.assertTrue(self.wait_download_end())
        self.assertTrue(self.lib.writer.flush(10))

        game = self.cmd("game", id=gid)[0]["game"]
        self.assertEqual(game["state"], "installed")
        self.assertEqual(game["normalized_url"], f"local:{mid}")
        self.assertEqual(game["release"], 1)
        self.assertTrue(game["cover_file"] and os.path.isfile(game["cover_file"]))
        # Local uploads cannot be checked for updates via HTTP.
        chk = self.cmd("check_update", id=gid)[0]
        self.assertEqual((chk["ok"], chk["error"]), (False, "not_downloadable"))

        # Create a save file + shader cache to verify saves survive updates while cache clears.
        save_dir = self.lib.save_dir(gid)
        os.makedirs(save_dir, exist_ok=True)
        save_file = os.path.join(save_dir, "slot1.sav")
        with open(save_file, "wb") as f:
            f.write(b"important-save")
        content = Path(self.lib.data_dir(gid), "purchased-content")
        content.parent.mkdir()
        content.write_bytes(b"levels")
        self.assertTrue(self.cmd("set_internet", id=gid, enabled=False)[0]["ok"])
        os.makedirs(self.lib.cache_dir(gid), exist_ok=True)
        with open(os.path.join(self.lib.cache_dir(gid), "shader.bin"), "wb") as f:
            f.write(b"old-cache")

        # 2. Re-uploading identical bytes short-circuits as duplicate / Already installed.
        code_dup, res_dup = upload(v1, "lan-drop.cmx")
        self.assertEqual(code_dup, 200, res_dup)
        self.assertTrue(res_dup["ok"] and res_dup["duplicate"])
        self.assertEqual(res_dup["status"], "Already installed")

        # 3. Same release (1) with different bytes replaces in place and keeps /save.
        with self.sup.lock:
            self.sup.hardware_profile = {"graphics": {"gles": "2.0"}}
            self.lib.recheck_hardware()
        self.assertEqual(self.cmd("game", id=gid)[0]["game"]["state"], "unplayable")
        hotfix = globals()["cart"](
            manifest={**DEFAULT_MANIFEST, "id": mid, "name": "Lan Drop", "version": "1.0.1", "release": 1},
            files=[("assets/v.txt", b"hotfix")],
        )
        code_hot, res_hot = upload(hotfix, "lan-drop-hotfix.cmx")
        self.assertEqual(code_hot, 200, res_hot)
        self.assertTrue(res_hot["ok"] and res_hot["updating"])
        self.assertTrue(self.wait_download_end())
        self.assertTrue(self.lib.writer.flush(10))
        with open(os.path.join(self.lib.cart(gid), "assets", "v.txt"), "rb") as f:
            self.assertEqual(f.read(), b"hotfix")
        with open(save_file, "rb") as f:
            self.assertEqual(f.read(), b"important-save")
        self.assertFalse(os.path.exists(self.lib.cache_dir(gid)), "shader cache cleared on replace")
        self.assertEqual(content.read_bytes(), b"levels")
        self.assertIs(self.cmd("game", id=gid)[0]["game"]["internet"], False)

        # 4. Higher release (2) updates cleanly.
        v2 = globals()["cart"](
            manifest={**DEFAULT_MANIFEST, "id": mid, "name": "Lan Drop", "version": "2.0", "release": 2},
            files=[("assets/v.txt", b"v2")],
        )
        code_v2, res_v2 = upload(v2, "lan-drop-v2.cmx")
        self.assertEqual(code_v2, 200, res_v2)
        self.assertTrue(self.wait_download_end())
        self.assertEqual(self.cmd("game", id=gid)[0]["game"]["release"], 2)

        # 5. Explicit lower release (1 < 2) rejected with 409 rollback at pre-flight!
        self.sup.hardware_profile = {"graphics": {"vulkan": "1.2"}}
        code_old, res_old = upload(v1, "lan-drop-old.cmx")
        self.assertEqual(code_old, 409, res_old)
        self.assertEqual(res_old["error"], "rollback")
        with open(os.path.join(self.lib.cart(gid), "assets", "v.txt"), "rb") as f:
            self.assertEqual(f.read(), b"v2")

        # 6. Running game cannot be replaced (409 running).
        with mock.patch.object(self.sup, "running_game_id", return_value=gid):
            v3 = globals()["cart"](
                manifest={**DEFAULT_MANIFEST, "id": mid, "name": "Lan Drop", "release": 3},
                files=[("assets/v.txt", b"v3")],
            )
            code_run, res_run = upload(v3, "lan-drop-v3.cmx")
            self.assertEqual(code_run, 409, res_run)
            self.assertEqual(res_run["error"], "running")

        # 7. Add-on for missing game fails fast (400 addon_needs_game); add-on for installed game attaches!
        missing_addon = globals()["cart"](
            program=False,
            manifest={**ADDON_MANIFEST, "id": "com.example.missing-dlc", "addon": {"for": "com.example.nobody"}},
            files=[("levels/1.dat", b"1")],
        )
        code_miss, res_miss = upload(missing_addon, "missing-dlc.cmx")
        self.assertEqual(code_miss, 400, res_miss)
        self.assertEqual(res_miss["error"], "addon_needs_game")

        valid_addon = globals()["cart"](
            program=False,
            manifest={**ADDON_MANIFEST, "id": "com.example.lan-dlc", "name": "LAN DLC", "addon": {"for": mid}},
            files=[("levels/1.dat", b"dlc")],
        )
        code_ad, res_ad = upload(valid_addon, "lan-dlc.cmx")
        self.assertEqual(code_ad, 200, res_ad)
        self.assertTrue(self.wait_download_end())
        self.assertTrue(self.lib.writer.flush(10))
        parent_game = self.cmd("game", id=gid)[0]["game"]
        self.assertEqual([a["manifest_id"] for a in parent_game["addons"]], ["com.example.lan-dlc"])
        # No leftover staged upload files in downloads/.
        self.assertEqual(os.listdir(self.lib.downloads), [])

    def test_upload_checks_hardware_before_receiving_file_and_before_queueing_worker(self):
        manifest = {**DEFAULT_MANIFEST, "hardware": {"graphics": {"vulkan": "1.2"}}}
        self.sup.hardware_profile = {"graphics": {}}
        rejected = self.lib._on_link_drop_upload_preflight(manifest, 1024)
        self.assertEqual(rejected["error"], "hardware_graphics")
        self.sup.hardware_profile["graphics"] = None
        accepted = self.lib._on_link_drop_upload_preflight(manifest, 1024)
        self.assertTrue(accepted["ok"], accepted)
        self.sup.hardware_profile["graphics"] = {}
        path = os.path.join(self.lib.downloads, "staged-upload")
        with open(path, "wb") as f:
            f.write(b"staged")
        result = self.lib._on_link_drop_upload_complete(accepted["id"], path, manifest, "0" * 64, 1024, 1)
        self.assertEqual(result["error"], "hardware_graphics")
        self.assertFalse(os.path.exists(path))
        self.assertFalse(self.lib.dls)

    def test_reconcile_local_records_and_orphaned_upload_staging(self):
        # 1. Installed local game whose update was interrupted by restart -> stays installed, update cleared.
        mid_ok = "com.example.local-ok"
        url_ok = urls.local_url(mid_ok)
        gid_ok = urls.game_id(url_ok)
        os.makedirs(self.lib.dir(gid_ok), exist_ok=True)
        rec_ok = self.lib.new_record(url_ok, url_ok, gid_ok)
        res, sha = install(self.lib, gid_ok, globals()["cart"](manifest={**DEFAULT_MANIFEST, "id": mid_ok}),
                           manifest={**DEFAULT_MANIFEST, "id": mid_ok})
        self.lib.apply_validation(rec_ok, res)
        rec_ok.update(state="installed", sha256=sha, installed_at=1.0,
                      update={"state": "downloading", "phase": "download", "error": None})

        # 2. Fresh local upload interrupted mid-install -> failed, retryable=False, partial=None.
        mid_cut = "com.example.local-cut"
        url_cut = urls.local_url(mid_cut)
        gid_cut = urls.game_id(url_cut)
        os.makedirs(self.lib.dir(gid_cut), exist_ok=True)
        rec_cut = self.lib.new_record(url_cut, url_cut, gid_cut)
        rec_cut.update(state="downloading")

        with self.sup.lock:
            self.lib.games[gid_ok] = rec_ok
            self.lib.games[gid_cut] = rec_cut
            self.lib.write(rec_ok)
            self.lib.write(rec_cut)
        self.assertTrue(self.lib.writer.flush(10))

        # 3. Orphaned staged upload file in downloads/ -> removed automatically.
        orphan = os.path.join(self.lib.downloads, ".upload-deadbeef12345678.cmx.part")
        with open(orphan, "wb") as f:
            f.write(b"partial upload bytes")

        reconciled = store.Library(self.sup)
        self.addCleanup(reconciled.writer.flush, 10)
        notes = reconciled.reconcile()

        self.assertIn(gid_ok, reconciled.games)
        self.assertEqual(reconciled.games[gid_ok]["state"], "installed")
        self.assertIsNone(reconciled.games[gid_ok]["update"])

        self.assertIn(gid_cut, reconciled.games)
        self.assertEqual(reconciled.games[gid_cut]["state"], "failed")
        self.assertIsNone(reconciled.games[gid_cut]["partial"])
        self.assertFalse(reconciled.games[gid_cut]["error"]["retryable"])
        self.assertIn("upload", reconciled.games[gid_cut]["error"]["detail"])

        self.assertFalse(os.path.exists(orphan))
        self.assertIn(("download_removed", ".upload-deadbeef12345678.cmx.part"), notes)

    def test_arbitrary_catalog_url_auto_detected_and_promoted_via_link_drop_and_add(self):
        import urllib.request
        from fault_server import FaultServer

        self.sup.args.fetch_python = sys.executable
        self.sup.args.allow_private = True

        srv = FaultServer().start()
        self.addCleanup(srv.stop)
        cat_doc = {
            "couchmix_catalog": 1,
            "name": "Studio Picks",
            "description": "Arbitrary path catalog",
            "games": [{"manifest": srv.url("/blocks.cmx.json"), "note": "Fun"}],
        }
        srv.put("/picks", json.dumps(cat_doc).encode("utf-8"))
        picks_url = srv.url("/picks")

        # 1. Start LAN drop server and submit non-/catalog.json URL with NO kind="catalog" flag.
        r = self.cmd("link_drop_start")[0]
        self.assertTrue(r["ok"] and r["active"], r)
        self.addCleanup(lambda: self.cmd("link_drop_stop"))
        submit_url = f"http://127.0.0.1:{r['port']}/{r['url'].rsplit('/', 1)[-1]}/submit"
        req = urllib.request.Request(
            submit_url,
            data=json.dumps({"url": picks_url}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(body["ok"], body)
        temp_gid = body["id"]

        # Wait for real fetch.py worker to detect "couchmix_catalog": 1 and promote it.
        self.assertTrue(self.wait_download_end())
        self.assertTrue(self.lib.writer.flush(10))

        # Temporary game record is removed; catalog is followed with real name and count.
        self.assertNotIn(temp_gid, self.lib.games)
        cid = urls.game_id(urls.normalize(picks_url))
        self.assertIn(cid, self.lib.catalogs.sources)
        source = self.lib.catalogs.sources[cid]
        self.assertEqual(source["name"], "Studio Picks")
        self.assertEqual(source["count"], 1)

        # Broadcast included catalog_promoted, and LAN drop session entry updated to Following catalog.
        promoted = [e for e in self.sup.sent if e.get("event") == "catalog_promoted"]
        self.assertEqual(len(promoted), 1)
        self.assertEqual((promoted[0]["from_id"], promoted[0]["id"]), (temp_gid, cid))
        ld_links = self.cmd("link_drop_status")[0]["links"]
        self.assertEqual(ld_links[-1]["title"], "Studio Picks")
        self.assertEqual(ld_links[-1]["status"], "Following catalog")
        self.assertEqual(ld_links[-1]["id"], cid)

        # 2. Re-submitting the same arbitrary catalog URL immediately returns duplicate catalog (no temp game).
        dup = self.cmd("add", url=picks_url)[0]
        self.assertTrue(dup["ok"] and dup["duplicate"] and dup.get("catalog"), dup)
        self.assertEqual(dup["id"], cid)
        self.assertNotIn(temp_gid, self.lib.games)

        # 3. Explicit kind="game" (e.g. an entry inside a catalog) must NEVER auto-promote to a catalog.
        srv.put("/sneaky", json.dumps(cat_doc).encode("utf-8"))
        sneaky_url = srv.url("/sneaky")
        add_game = self.cmd("add", url=sneaky_url, kind="game")[0]
        self.assertTrue(add_game["ok"], add_game)
        self.assertTrue(self.wait_download_end())
        self.assertTrue(self.lib.writer.flush(10))
        self.assertNotIn(urls.game_id(urls.normalize(sneaky_url)), self.lib.catalogs.sources)
        self.assertIn(add_game["id"], self.lib.games)
        self.assertEqual(self.lib.games[add_game["id"]]["state"], "unplayable")


if __name__ == "__main__":
    unittest.main()
