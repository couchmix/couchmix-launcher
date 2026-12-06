#!/usr/bin/env python3
"""Crash injection: SIGKILL the fetch worker at random byte offsets, the
supervisor in the middle of an install (again with its fsyncs slowed, so
kills land with records still queued on its writer thread), and a game in
its jail while it saves every frame, then check the invariants:

  - no tree in the library that isn't the served cart unpacked, file for
    file: an install (root/ with its installed.json) is whole and has the
    served cart's hash, a root/ waiting for its installed.json is whole,
    and a root.part/ holds only beginnings of the cart's files; at any
    moment, restart or not;
  - after a restart, no half install (root.part/, or root/ without
    installed.json), no record pointing at a missing tree, no tree the
    records don't account for, nothing left "downloading";
  - a partial download is always a prefix of the file;
  - no lost save: a save placed before the install is untouched, and the
    game's own save, renamed into place every frame, is always whole and
    at most a moment behind its last frame after a SIGKILL of its jail.

  python3 tests/test_library_crash.py -v             (from console/)
  CRASH_LOOPS=500 tests/run-library-tests.sh test_library_crash

CRASH_LOOPS sets every loop count; CRASH_WORKER_LOOPS, CRASH_SUPERVISOR_LOOPS
and CRASH_GAME_LOOPS override one each. The game part needs the real jail
(bwrap with user namespaces, the shim, cc with SDL2: the sim, as
run-library-tests.sh starts it).
"""

import hashlib
import io
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile

from test_library_kit import (DEFAULT_MANIFEST, CONSOLE, MiB, Supervisor, cart, cart_manifest_bytes,
                              countcart, countcart_count, jail_works)

from fault_server import FaultServer
from library import urls

WORKER = os.path.join(CONSOLE, "library", "fetch.py")


def loops(name, default):
    return int(os.environ.get(name) or os.environ.get("CRASH_LOOPS") or default)


def big(size):
    blob = bytearray()
    h = b"crash"
    while len(blob) < size:
        h = hashlib.sha256(h).digest()
        blob += h * 32
    return cart(files=[("payload/blob.bin", bytes(blob[:size])), ("payload/small.txt", b"a small file\n" * 40)],
                compression=zipfile.ZIP_STORED)


def files_of(data):
    """The game payload visible under /app, keyed by archive path."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        obj = json.loads(z.read("manifest.json"))
        metadata = {"manifest.json", obj.get("cover")}
        return {i.filename: z.read(i) for i in z.infolist() if i.filename not in metadata and not i.is_dir()}


def read_if_there(path, mode="rb"):
    """The file's contents, or None if it went between the listing and
    the open: the orphaned worker of a killed supervisor keeps going until
    the next one reaps it, and renames its part and unlinks its sidecar."""
    try:
        with open(path, mode) as f:
            return f.read()
    except (FileNotFoundError, NotADirectoryError):
        return None


def tree_files(root):
    """{path: bytes} under root, or None if it went meanwhile."""
    out = {}
    if not os.path.isdir(root):
        return None
    for d, _, names in os.walk(root):
        for n in names:
            p = os.path.join(d, n)
            data = read_if_there(p)
            if data is None:
                return None
            out[os.path.relpath(p, root).replace(os.sep, "/")] = data
    return out


def check_disk(lib, dl, source, after_restart, files=None):
    """Violations of the invariants, as strings. source: the bytes served."""
    files = files or files_of(source)
    sha = hashlib.sha256(source).hexdigest()
    bad = []
    for name in os.listdir(lib):
        d = os.path.join(lib, name)
        if name.startswith(".trash-") or not os.path.isdir(d):
            continue
        root, part = os.path.join(d, "root"), os.path.join(d, "root.part")
        raw = read_if_there(os.path.join(d, "installed.json"), "r")
        inst = json.loads(raw) if raw is not None else None
        tree = tree_files(root)
        if tree is not None and tree != files:
            bad.append(f"{name}: a tree that isn't the cart unpacked")
        if inst is not None and tree is not None and inst["sha256"] != sha:
            bad.append(f"{name}: an install whose installed.json has another hash")
        partial = tree_files(part)
        if partial is not None:
            for p, data in partial.items():
                if p not in files or files[p][:len(data)] != data:
                    bad.append(f"{name}: root.part/{p} isn't the beginning of the cart's")
        if after_restart:
            raw = read_if_there(os.path.join(d, "game.json"), "r")
            if raw is None:
                bad.append(f"{name}: a directory with no record after reconcile")
                continue
            rec = json.loads(raw)
            installed = os.path.isdir(root) and inst is not None
            if os.path.lexists(part):
                bad.append(f"{name}: a root.part left after reconcile")
            if os.path.isdir(root) and inst is None:
                bad.append(f"{name}: a tree without its installed.json after reconcile")
            if rec["state"] == "downloading":
                bad.append(f"{name}: still 'downloading' with no worker")
            if rec["state"] == "installed" and not installed:
                bad.append(f"{name}: installed record, no install")
            if installed and rec["state"] != "installed":
                bad.append(f"{name}: an install the record calls {rec['state']}")
            if rec["state"] == "installed" and rec["sha256"] != sha:
                bad.append(f"{name}: record's sha256 doesn't match")
    if os.path.isdir(dl):
        for f in os.listdir(dl):
            p = os.path.join(dl, f)
            if f.endswith(".part"):
                part = read_if_there(p)
                if part is not None and source[:len(part)] != part:
                    bad.append(f"{f}: not a prefix of the file")
            elif f.endswith(".json"):
                raw = read_if_there(p, "r")
                try:
                    if raw is not None:
                        json.loads(raw)
                except ValueError:
                    bad.append(f"{f}: a torn sidecar")
    return bad


class Crash(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = FaultServer().start()
        cls.data = big(4 * MiB)
        cls.files = files_of(cls.data)
        cls.srv.put("/crash.cmx", cls.data)
        cls.srv.put("/crash.cmx.json", cart_manifest_bytes(
            cls.data, {**DEFAULT_MANIFEST, "name": "Crash Test"}, cart_url="crash.cmx"))

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="crash-")
        self.srv.clear()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def check(self, lib, dl, after_restart):
        return check_disk(lib, dl, self.data, after_restart, self.files)

    def test_kill_the_worker_at_random_offsets(self):
        n = loops("CRASH_WORKER_LOOPS", 30)
        rng = random.Random(os.environ.get("CRASH_SEED", "worker"))
        rate = 8 * MiB  # a whole download takes ~0.5 s
        self.srv.always("/crash.cmx", {"rate": rate})
        lib, dl = os.path.join(self.root, "library"), os.path.join(self.root, "downloads")
        offsets, outcomes = [], {}
        for i in range(n):
            url = self.srv.url(f"/crash.cmx{'.json' if i % 2 else ''}?loop={i}")
            gid = urls.game_id(urls.manifest_url(url))
            os.makedirs(os.path.join(lib, gid))
            installed = os.path.join(lib, gid, "installed.json")
            cmd = [sys.executable, "-B", WORKER, "--url", url, "--id", gid, "--library", lib, "--downloads", dl,
                   "--reserve", "0", "--stall", "5", "--allow-private"]
            for k in range(rng.randint(1, 3)):
                if os.path.exists(installed):
                    break  # installed: the supervisor wouldn't start another
                p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(rng.uniform(0, len(self.data) / rate * 1.3))
                p.kill()
                p.wait()
                part = os.path.join(dl, gid + ".part")
                at = os.path.getsize(part) if os.path.exists(part) else None
                offsets.append(len(self.data) if os.path.exists(installed) else at)
                bad = self.check(lib, dl, after_restart=False)
                self.assertEqual(bad, [], f"loop {i} kill {k} at {at}")
            # Then let it finish: it resumes, or clears a half install and
            # unpacks again, or finds the game installed.
            if not os.path.exists(installed):
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
                last = json.loads(r.stdout.splitlines()[-1])
                outcomes[last["state"]] = outcomes.get(last["state"], 0) + 1
                self.assertEqual(last["state"], "installed", last)
            else:
                outcomes["already"] = outcomes.get("already", 0) + 1
            # Installed: the download is gone, but for a worker killed
            # between its installed.json and deleting it, which reconcile
            # cleans up (there's no supervisor here).
            self.assertLessEqual(set(os.listdir(dl)), {gid + ".part", gid + ".json"})
            for f in os.listdir(dl):
                os.remove(os.path.join(dl, f))
            with open(installed) as f:
                self.assertEqual(json.load(f)["sha256"], hashlib.sha256(self.data).hexdigest())
            self.assertEqual(tree_files(os.path.join(lib, gid, "root")), self.files)
            self.assertFalse(os.path.exists(os.path.join(lib, gid, "root.part")))
        hit = [o for o in offsets if o is not None]
        mid = [o for o in hit if 0 < o < len(self.data)]
        print(f"\n  worker: {n} loops, {len(offsets)} kills; {len(mid)} mid-body, "
              f"{sum(1 for o in offsets if o is None)} before the body, "
              f"{sum(1 for o in hit if o == len(self.data))} after the install; outcomes {outcomes}",
              file=sys.stderr)
        self.assertGreater(len(mid), len(offsets) // 4, "too few kills landed mid-download")

    @unittest.skipUnless(os.path.exists("/proc/self/stat"),
                         "the supervisor finds an orphaned worker through /proc (Linux only)")
    def test_kill_the_supervisor_mid_install(self):
        self.kill_the_supervisor("supervisor")

    @unittest.skipUnless(os.path.exists("/proc/self/stat"),
                         "the supervisor finds an orphaned worker through /proc (Linux only)")
    def test_kill_the_supervisor_with_writes_queued(self):
        """The same, every fsync in the supervisor 0.1 s slower (on the
        store's writer thread), so kills land with records still queued."""
        self.kill_the_supervisor("supervisor, slow fsync", fsync_delay=0.1)

    def kill_the_supervisor(self, label, fsync_delay=0.0):
        n = loops("CRASH_SUPERVISOR_LOOPS", 15)
        rng = random.Random(os.environ.get("CRASH_SEED", label))
        rate = 8 * MiB
        self.srv.always("/crash.cmx", {"rate": rate})
        env = {"COUCHMIX_TEST_FSYNC_DELAY": str(fsync_delay)} if fsync_delay else None
        sup = Supervisor(self.root, runner="/bin/false", env=env)
        lib, dl = sup.dirs["library"], sup.dirs["downloads"]
        seen = {}
        queued = 0  # kills after the add was answered, before its record was on disk
        try:
            c = sup.start()
            for i in range(n):
                url = self.srv.url(f"/crash.cmx{'.json' if i % 2 else ''}?loop={i}")
                gid = urls.game_id(urls.manifest_url(url))
                save = os.path.join(sup.save_path(gid), "save.bin")
                os.makedirs(os.path.dirname(save), exist_ok=True)
                precious = os.urandom(64)
                with open(save, "wb") as f:
                    f.write(precious)
                m = c.mark()
                c.sock.sendall((json.dumps({"cmd": "add", "url": url}) + "\n").encode())
                # A slow writer starts the worker up to ~3 syncs later: kill over that too.
                time.sleep(rng.uniform(0, len(self.data) / rate * 1.4 + 4 * fsync_delay))
                answered = c.wait(lambda r: r.get("reply_to") == "add", m, 0)
                sup.kill()
                if answered and not os.path.exists(os.path.join(lib, gid, "game.json")):
                    queued += 1
                bad = self.check(lib, dl, after_restart=False)
                self.assertEqual(bad, [], f"loop {i}, before the restart")
                time.sleep(rng.uniform(0, 0.3))  # the orphaned worker carries on meanwhile
                c = sup.start()
                bad = self.check(lib, dl, after_restart=True)
                self.assertEqual(bad, [], f"loop {i}, after the restart\n{sup.output()}")
                g = c.call("game", id=gid)
                state = g["game"]["state"] if g["ok"] else "never_added"
                seen[state] = seen.get(state, 0) + 1
                with open(save, "rb") as f:
                    self.assertEqual(f.read(), precious, f"loop {i}: the save changed")
                if state == "never_added":
                    continue
                if state != "installed":
                    self.assertIn(state, ("failed", "not_installed"))
                    m = c.mark()
                    r = c.call("download", id=gid)
                    self.assertTrue(r["ok"], r)
                    ev = c.wait(lambda e: e.get("event") == "download" and e.get("id") == gid
                                and e.get("state") in ("installed", "failed", "interrupted"), m, 30)
                    self.assertEqual(ev and ev["state"], "installed", ev)
                self.assertEqual(tree_files(sup.cart_path(gid)), self.files)
                with open(save, "rb") as f:
                    self.assertEqual(f.read(), precious)
                # Remove half of them: the save stays through that too.
                if i % 2:
                    self.assertTrue(c.call("remove", id=gid)["ok"])
                    with open(save, "rb") as f:
                        self.assertEqual(f.read(), precious)
            adopted = sum(1 for e in sup.events() if e["kind"] == "reconcile" and e["what"] == "cart_adopted")
            interrupted = sum(1 for e in sup.events()
                              if e["kind"] == "reconcile" and e["what"] == "download_interrupted")
            halves = sum(1 for e in sup.events() if e["kind"] == "reconcile" and e["what"] == "half_install_removed")
        finally:
            sup.cleanup()
        print(f"\n  {label}: {n} kills; states found after restart: {seen}; reconcile adopted "
              f"{adopted} installs the record didn't know, cleared {halves} half installs and marked "
              f"{interrupted} downloads interrupted; {queued} kills with an answered add's record still queued",
              file=sys.stderr)

    @unittest.skipUnless(jail_works(), "needs the real jail (bwrap with user namespaces, the shim, cc with SDL2)")
    def test_kill_the_game_while_it_saves(self):
        """countcart with --save-every 1 writes its counter to a temp file
        and renames it into /save every frame. After any SIGKILL of its
        jail, the save is whole and at most a moment behind
        its last frame: the directory bound in is the game's own, written
        straight through, and nothing of the supervisor's is in the way."""
        n = loops("CRASH_GAME_LOOPS", 5)
        rng = random.Random(os.environ.get("CRASH_SEED", "game"))
        cc_data = countcart(manifest={**DEFAULT_MANIFEST, "exec": ["bin/game", "--save-every", "1"]})
        self.srv.put("/countcart.cmx", cc_data)
        self.srv.put("/countcart.cmx.json", cart_manifest_bytes(
            cc_data, {**DEFAULT_MANIFEST, "name": "Countcart", "exec": ["bin/game", "--save-every", "1"]},
            cart_url="countcart.cmx"))
        sup = Supervisor(self.root, runner="bwrap")
        lags = []
        try:
            c = sup.start()
            m = c.mark()
            gid = c.call("add", url=self.srv.url("/countcart.cmx"))["id"]
            ev = c.wait(lambda e: e.get("event") == "download" and e.get("state") in ("installed", "failed"), m, 30)
            self.assertEqual(ev and ev["state"], "installed", ev)
            save = sup.save_path(gid)
            prev = 0
            for i in range(n):
                c.call("reset_failures", game=gid)  # a kill counts as a failure
                m = c.mark()
                r = c.call("launch", game=gid)
                self.assertTrue(r["ok"], r)
                self.assertIsNotNone(c.wait_event("state", m, 20, state="running"), sup.output())
                time.sleep(rng.uniform(1.2, 4.0))
                os.kill(sup.pidfile()["jail"], signal.SIGKILL)  # the jail's first process, and with it the game
                self.assertEqual((c.wait_event("terminated", m, 15) or {}).get("reason"), "crashed")
                c.wait_event("state", m, 5, state="idle")
                counter = countcart_count(save)  # fails the test on a torn save
                self.assertIsNotNone(counter, f"loop {i}: no save")
                launch = [e for e in sup.events() if e["kind"] == "launch"][-1]
                with open(launch["frames"]) as f:
                    frames = [line.split() for line in f if line.strip()]
                last_frame = int(frames[-1][0])
                # The counter started at the loaded save and went up once a
                # frame, saved after each.
                expected = prev + last_frame
                fps = len(frames) / max(1e-3, (int(frames[-1][1]) - int(frames[0][1])) / 1e6)
                lag_s = (expected - counter) / fps
                lags.append(round(lag_s, 2))
                self.assertGreaterEqual(counter, prev, f"loop {i}: the save went backwards")
                self.assertLess(abs(lag_s), 0.5, f"loop {i}: save {counter}, expected ~{expected} at {fps:.0f} fps")
                prev = counter
        finally:
            sup.cleanup()
        print(f"\n  game: {n} kills; save lag behind the last frame (s): {lags}", file=sys.stderr)


if __name__ == "__main__":
    unittest.main()
