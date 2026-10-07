#!/usr/bin/env python3
"""The store's writer thread, in process, with os.fsync made slow: the
supervisor's lock and the library commands don't wait for the disk, the
newest version of a record wins, directory syncs are coalesced and ordered,
and a fetch worker starts only once its record is on disk. And what a big
cart needs of the store: no read of the whole file at launch (a copy with
its times included) or when a cart is adopted, the supervisor's caps; a
download stopped part way that keeps what it got, however it was stopped,
until Discard download; the worker's sidecar kept until the record of
its install is down; and verifying slowed while a game is in front.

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

from test_library_kit import MiB, cart

from library import store, urls, validate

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
# <id>.go in downloads/, then installs a cart as the real one does,
# sidecar left. FAKE_LOG gets its --front-flag.
HOLD_WORKER = """#!/usr/bin/env python3
import hashlib, json, os, signal, sys, time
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
if mode == "install":
    while not os.path.exists(os.path.join(dl, gid + ".go")):
        time.sleep(0.02)
    with open(os.environ["FAKE_CART"], "rb") as f:
        data = f.read()
    with open(part, "wb") as f:
        f.write(data)
    sha = hashlib.sha256(data).hexdigest()
    with open(side, "w") as f:
        json.dump({"url": "u", "etag": '"e"', "total": len(data), "size": len(data), "sha256": sha}, f)
    os.rename(part, os.path.join(lib, gid, "cart.wasc"))
    os.unlink(os.path.join(dl, gid + ".go"))
    print(json.dumps({"state": "installed", "size": len(data), "sha256": sha, "etag": '"e"',
                      "validation": {"ok": True, "meta": {}, "wasm": {}}}), flush=True)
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
        self.max_cart = self.caps["wasc_bytes"]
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



class WriterTest(StoreCase):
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
        self.env = dict(FAKE_MODE="hold", FAKE_LOG=self.log)
        self.old_env = {k: os.environ.get(k) for k in ("FAKE_MODE", "FAKE_LOG", "FAKE_CART")}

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

    def test_the_sidecar_stays_until_the_record_of_the_install_is_down(self):
        # The worker's sidecar has the cart's hash. Deleted before the
        # record that says "installed" is on disk, a crash in between left
        # a restart to read the whole cart (minutes for a big one).
        self.env["FAKE_CART"] = os.path.join(self.root, "cart.wasc")
        with open(self.env["FAKE_CART"], "wb") as f:
            f.write(cart())
        c, _ = self.start("c", mode="install")
        self.disk.gate.clear()  # the record's write waits on the card
        open(os.path.join(self.lib.downloads, c + ".go"), "w").close()
        self.assertTrue(self.wait_download_end())
        with self.sup.lock:
            self.assertEqual(self.lib.games[c]["state"], "installed")
        time.sleep(0.2)
        self.assertEqual(self.on_disk(c)["state"], "downloading")
        self.assertTrue(os.path.exists(self.lib.sidecar(c)), "deleted with the record not yet down")
        self.disk.gate.set()
        self.assertTrue(self.lib.writer.flush(10))
        self.assertEqual(self.on_disk(c)["state"], "installed")
        self.assertFalse(os.path.exists(self.lib.sidecar(c)))

    def test_reconcile_drops_an_installed_games_sidecar(self):
        c = self.game("c", state="installed", cart=True)
        with open(self.lib.sidecar(c), "w") as f:
            json.dump({"size": 4, "sha256": "0" * 64}, f)
        notes = self.lib.reconcile()
        self.assertIn(("sidecar_removed", c + ".json"), notes)
        self.assertTrue(self.lib.writer.flush(10))
        self.assertEqual(os.listdir(self.lib.downloads), [])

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


class BigCarts(unittest.TestCase):
    """Nothing reads a whole installed cart under the lock, where a big
    one would hold the supervisor for minutes (~90 MiB/s on the Pi's card):
    launch checks the file's identity, and a cart adopted after a crash
    takes the hash its worker wrote down."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="m3lib-big-")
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
        shutil.rmtree(self.root, ignore_errors=True)

    def put(self, gid, data, state="installed", **fields):
        """A game whose cart is data, installed as the fetch worker would."""
        url = f"http://127.0.0.1:9/{gid}.wasc"
        gid = urls.game_id(urls.normalize(url))
        os.makedirs(self.lib.dir(gid))
        path = self.lib.cart(gid)
        with open(path, "wb") as f:
            f.write(data)
        os.chmod(path, 0o444)
        rec = self.lib.new_record(url, urls.normalize(url), gid)
        rec.update(state=state, size=len(data), sha256=validate.sha256_file(path), **fields)
        self.lib.games[gid] = rec
        self.hashed.clear()
        return gid, rec

    def test_launch_checks_the_files_identity_not_its_bytes(self):
        gid, rec = self.put("a", cart())
        rec["cart_id"] = validate.cart_id(os.stat(self.lib.cart(gid)))
        self.assertIsNone(self.lib.check_installed(gid))
        self.assertEqual(self.hashed, [])

    def test_a_cart_from_before_identities_is_hashed_once(self):
        gid, rec = self.put("b", cart())
        self.assertIsNone(rec["cart_id"])
        self.assertIsNone(self.lib.check_installed(gid))
        self.assertEqual(len(self.hashed), 1)
        self.assertEqual(rec["cart_id"], validate.cart_id(os.stat(self.lib.cart(gid))))
        self.assertIsNone(self.lib.check_installed(gid))
        self.assertEqual(len(self.hashed), 1)

    def test_a_touched_cart_is_hashed_and_a_changed_one_taken_out(self):
        gid, rec = self.put("c", cart())
        path = self.lib.cart(gid)
        rec["cart_id"] = validate.cart_id(os.stat(path))
        # The same bytes, another file (a new inode, or the old one's number
        # with new times): read, and kept. A file's times move by the
        # kernel's tick, so the test waits one out before each change.
        with open(path, "rb") as f:
            data = f.read()
        time.sleep(0.05)
        os.unlink(path)
        with open(path, "wb") as f:
            f.write(data)
        self.assertIsNone(self.lib.check_installed(gid))
        self.assertEqual(len(self.hashed), 1)
        # Other bytes, the same size: taken out.
        time.sleep(0.05)
        os.chmod(path, 0o644)
        with open(path, "r+b") as f:
            f.seek(len(data) - 30)
            f.write(b"\xff")
        self.assertEqual(self.lib.check_installed(gid)[0], "cart_changed")
        self.assertFalse(os.path.exists(path))
        self.assertEqual((rec["state"], rec["cart_id"]), ("failed", None))

    def test_a_cart_copied_with_its_times_isnt_read(self):
        # The home copied to a bigger card (rsync -a, cp -a) or put back
        # from a backup: a new inode and ctime, the same size and mtime.
        # It was hashed under the lock, about 3 minutes for 16 GiB.
        gid, rec = self.put("h", cart())
        path = self.lib.cart(gid)
        rec["cart_id"] = validate.cart_id(os.stat(path))
        time.sleep(0.05)
        shutil.copy2(path, path + ".copy")
        os.replace(path + ".copy", path)
        st = os.stat(path)
        self.assertNotEqual(validate.cart_id(st), rec["cart_id"])
        self.assertIsNone(self.lib.check_installed(gid))
        self.assertEqual(self.hashed, [])
        self.assertEqual(rec["cart_id"], validate.cart_id(st), "the new identity kept")
        self.assertEqual(self.sup.events.kinds("cart_moved")[0]["id"], gid)

    def test_an_adopted_cart_takes_its_workers_hash(self):
        # The worker renamed it in and died before its last line: its
        # sidecar has the hash it computed as it downloaded.
        gid, rec = self.put("d", cart(), state="downloading")
        with open(self.lib.sidecar(gid), "w") as f:
            json.dump({"url": rec["normalized_url"], "etag": '"e"', "size": rec["size"],
                       "sha256": rec["sha256"]}, f)
        sha, rec["sha256"] = rec["sha256"], None
        self.lib.reconcile_one(rec, [])
        self.assertEqual((rec["state"], rec["sha256"], rec["etag"]), ("installed", sha, '"e"'))
        self.assertEqual(rec["cart_id"], validate.cart_id(os.stat(self.lib.cart(gid))))
        self.assertEqual(self.hashed, [])
        # Kept until the record that has its hash is down: reconcile
        # writes it, and drops the sidecar after.
        self.assertTrue(os.path.exists(self.lib.sidecar(gid)))
        rec["state"] = "downloading"
        with open(self.lib.record_path(gid), "w") as f:
            json.dump(rec, f)
        self.lib.games.clear()
        notes = self.lib.reconcile()
        self.assertIn(("cart_adopted", gid), notes)
        self.assertTrue(self.lib.writer.flush(10))
        with open(self.lib.record_path(gid)) as f:
            self.assertEqual(json.load(f)["sha256"], sha)
        self.assertFalse(os.path.exists(self.lib.sidecar(gid)))
        self.assertEqual(self.hashed, [])

    def test_without_the_workers_hash_an_adopted_cart_is_read(self):
        gid, rec = self.put("e", cart(), state="downloading")
        with open(self.lib.sidecar(gid), "w") as f:
            json.dump({"url": rec["normalized_url"], "size": rec["size"] + 1, "sha256": "0" * 64}, f)
        sha, rec["sha256"] = rec["sha256"], None
        self.lib.reconcile_one(rec, [])
        self.assertEqual((rec["state"], rec["sha256"]), ("installed", sha))
        self.assertEqual(self.hashed, [self.lib.cart(gid)])

    def test_an_adopted_cart_is_judged_by_the_supervisors_caps(self):
        # A worker installed it under the supervisor's caps; the record
        # wasn't written. Judged by the defaults instead, it was deleted.
        files = [("assets/a.bin", os.urandom(4096))]
        gid, rec = self.put("f", cart(files=files), state="downloading")
        self.sup.caps = {**validate.CAPS, "entry_bytes": 1000}
        self.lib.reconcile_one(rec, [])
        self.assertEqual((rec["state"], rec["unplayable"]["reason"]), ("unplayable", "file_too_large"))
        gid, rec = self.put("g", cart(files=files), state="downloading")
        self.sup.caps = {**validate.CAPS, "entry_bytes": 8192}
        self.lib.reconcile_one(rec, [])
        self.assertEqual(rec["state"], "installed")
        self.assertTrue(os.path.exists(self.lib.cart(gid)))

    def test_storage_leaves_out_roots_blocks(self):
        st = os.statvfs(self.lib.root)
        r = self.lib.cmd_storage({})
        self.assertEqual(r["total"], (st.f_blocks - st.f_bfree + st.f_bavail) * st.f_frsize)
        self.assertLessEqual(r["free"], r["total"])


if __name__ == "__main__":
    unittest.main()
