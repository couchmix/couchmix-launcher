#!/usr/bin/env python3
"""Crash injection: SIGKILL the fetch worker at random byte offsets, the
supervisor in the middle of an install (again with its fsyncs slowed, so
kills land with records still queued on its writer thread), and the runner
while its save changes every frame, then check the invariants:

  - no cart in the library that isn't byte for byte what was served (so
    never a partial or unvalidated one), at any moment, restart or not;
  - after a restart, no record pointing at a missing cart, no cart the
    records don't account for, nothing left "downloading";
  - a partial download is always a prefix of the file;
  - no lost save: a save placed before the install is untouched, and the
    runner's save is always whole and at most one interval old.

  python3 tests/test_library_crash.py -v             (from spike/)
  CRASH_LOOPS=500 tests/run-library-tests.sh test_library_crash

CRASH_LOOPS sets every loop count; CRASH_WORKER_LOOPS, CRASH_SUPERVISOR_LOOPS
and CRASH_RUNNER_LOOPS override one each. The runner part needs
wasmcart-run (the couchmix-sim container).
"""

import hashlib
import io
import json
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile

from test_library_kit import SPIKE, MiB, Supervisor, fixture, wasm

from fault_server import FaultServer
from library import urls

WORKER = os.path.join(SPIKE, "library", "fetch.py")
RUNNER = shutil.which("wasmcart-run")
VERBOSE = os.environ.get("COUCHMIX_TEST_VERBOSE")


def loops(name, default):
    return int(os.environ.get(name) or os.environ.get("CRASH_LOOPS") or default)


def big(size):
    blob = bytearray()
    h = b"crash"
    while len(blob) < size:
        h = hashlib.sha256(h).digest()
        blob += h * 32
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        z.writestr("manifest.json", json.dumps({"name": "Crash Test", "abi": 4}))
        z.writestr("cart.wasm", wasm())
        z.writestr("assets/blob.bin", bytes(blob[:size]))
    return buf.getvalue()


def read_if_there(path, mode="rb"):
    """The file's contents, or None if it went between the listing and
    the open: the orphaned worker of a killed supervisor keeps going until
    the next one reaps it, and renames its part and unlinks its sidecar."""
    try:
        with open(path, mode) as f:
            return f.read()
    except FileNotFoundError:
        return None


def check_disk(lib, dl, source, after_restart, records=None):
    """Violations of the invariants, as strings. source: the bytes served."""
    bad = []
    for name in os.listdir(lib):
        d = os.path.join(lib, name)
        if name.startswith(".trash-") or not os.path.isdir(d):
            continue
        cart = os.path.join(d, "cart.wasc")
        data = read_if_there(cart)
        if data is not None and data != source:
            bad.append(f"{name}: a cart that isn't what was served")
        rec_path = os.path.join(d, "game.json")
        if after_restart:
            raw = read_if_there(rec_path, "r")
            if raw is None:
                bad.append(f"{name}: a directory with no record after reconcile")
                continue
            rec = json.loads(raw)
            if rec["state"] == "downloading":
                bad.append(f"{name}: still 'downloading' with no worker")
            if rec["state"] == "installed" and not os.path.exists(cart):
                bad.append(f"{name}: installed record, no cart")
            if os.path.exists(cart) and rec["state"] != "installed":
                bad.append(f"{name}: a cart the record calls {rec['state']}")
            if rec["state"] == "installed" and rec["sha256"] != hashlib.sha256(source).hexdigest():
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
        cls.srv.put("/crash.wasc", cls.data)
        cls.srv.put("/savecart.wasc", fixture("savecart.wasc"))

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="m3lib-crash-")
        self.srv.clear()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_kill_the_worker_at_random_offsets(self):
        n = loops("CRASH_WORKER_LOOPS", 30)
        rng = random.Random(os.environ.get("CRASH_SEED", "worker"))
        rate = 8 * MiB  # a whole download takes ~0.5 s
        self.srv.always("/crash.wasc", {"rate": rate})
        lib, dl = os.path.join(self.root, "library"), os.path.join(self.root, "downloads")
        offsets, outcomes = [], {}
        for i in range(n):
            url = urls.normalize(self.srv.url(f"/crash.wasc?loop={i}"))
            gid = urls.game_id(url)
            os.makedirs(os.path.join(lib, gid))
            cmd = [sys.executable, "-B", WORKER, "--url", url, "--id", gid, "--library", lib, "--downloads", dl,
                   "--reserve", "0", "--stall", "5"]
            for k in range(rng.randint(1, 3)):
                if os.path.exists(os.path.join(lib, gid, "cart.wasc")):
                    break  # installed: the supervisor wouldn't start another
                p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(rng.uniform(0, len(self.data) / rate * 1.3))
                p.kill()
                p.wait()
                part = os.path.join(dl, gid + ".part")
                at = os.path.getsize(part) if os.path.exists(part) else None
                done = os.path.exists(os.path.join(lib, gid, "cart.wasc"))
                offsets.append(len(self.data) if done else at)
                bad = check_disk(lib, dl, self.data, after_restart=False)
                self.assertEqual(bad, [], f"loop {i} kill {k} at {at}")
            # Then let it finish: it resumes, or finds the cart installed.
            if not os.path.exists(os.path.join(lib, gid, "cart.wasc")):
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
                last = json.loads(r.stdout.splitlines()[-1])
                outcomes[last["state"]] = outcomes.get(last["state"], 0) + 1
                self.assertEqual(last["state"], "installed", last)
            else:
                outcomes["already"] = outcomes.get("already", 0) + 1
            # Installed: the sidecar is what's left, with the cart's hash.
            # The supervisor deletes it once its record says installed (or
            # reconcile does, after a crash); there's none here.
            left = os.listdir(dl)
            self.assertEqual(left, [gid + ".json"])
            with open(os.path.join(dl, left[0])) as f:
                self.assertEqual(json.load(f)["sha256"], hashlib.sha256(self.data).hexdigest())
            os.remove(os.path.join(dl, left[0]))
            with open(os.path.join(lib, gid, "cart.wasc"), "rb") as f:
                self.assertEqual(f.read(), self.data)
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
        self.srv.always("/crash.wasc", {"rate": rate})
        env = {"COUCHMIX_TEST_FSYNC_DELAY": str(fsync_delay)} if fsync_delay else None
        sup = Supervisor(self.root, runner="/bin/false", env=env)
        lib, dl = sup.dirs["library"], sup.dirs["downloads"]
        seen = {}
        queued = 0  # kills after the add was answered, before its record was on disk
        try:
            c = sup.start()
            for i in range(n):
                url = urls.normalize(self.srv.url(f"/crash.wasc?loop={i}"))
                gid = urls.game_id(url)
                save = sup.save_path(gid)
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
                bad = check_disk(lib, dl, self.data, after_restart=False)
                self.assertEqual(bad, [], f"loop {i}, before the restart")
                time.sleep(rng.uniform(0, 0.3))  # the orphaned worker carries on meanwhile
                c = sup.start()
                bad = check_disk(lib, dl, self.data, after_restart=True)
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
                with open(sup.cart_path(gid), "rb") as f:
                    self.assertEqual(f.read(), self.data)
                with open(save, "rb") as f:
                    self.assertEqual(f.read(), precious)
                # Uninstall half of them: the save stays through that too.
                if i % 2:
                    self.assertTrue(c.call("uninstall", id=gid)["ok"])
                    with open(save, "rb") as f:
                        self.assertEqual(f.read(), precious)
            adopted = sum(1 for e in sup.events() if e["kind"] == "reconcile" and e["what"] == "cart_adopted")
            interrupted = sum(1 for e in sup.events()
                              if e["kind"] == "reconcile" and e["what"] == "download_interrupted")
        finally:
            sup.cleanup()
        print(f"\n  {label}: {n} kills; states found after restart: {seen}; reconcile adopted "
              f"{adopted} carts the record didn't know and marked {interrupted} downloads interrupted; "
              f"{queued} kills with an answered add's record still queued", file=sys.stderr)

    @unittest.skipUnless(RUNNER, "needs wasmcart-run (the couchmix-sim container)")
    def test_kill_the_runner_while_it_saves(self):
        """savecart bumps the counter in its save every frame. With
        --save-every 1, after any SIGKILL the save is whole (8 bytes, the
        magic) and at most about a second of frames behind. Needs
        m009-carts' v4 savecart.wasc and a v4 runner."""
        n = loops("CRASH_RUNNER_LOOPS", 5)
        rng = random.Random(os.environ.get("CRASH_SEED", "runner"))
        sup = Supervisor(self.root, runner=RUNNER, save_every=1)
        lags = []
        try:
            c = sup.start()
            m = c.mark()
            gid = c.call("add", url=self.srv.url("/savecart.wasc"))["id"]
            ev = c.wait(lambda e: e.get("event") == "download" and e.get("state") == "installed", m, 30)
            self.assertIsNotNone(ev)
            save = sup.save_path(gid)
            prev = 0
            for i in range(n):
                c.call("reset_failures", game=gid)  # a force quit counts as a failure
                m = c.mark()
                r = c.call("launch", game=gid)
                self.assertTrue(r["ok"], r)
                self.assertIsNotNone(c.wait_event("state", m, 20, state="running"), sup.output())
                time.sleep(rng.uniform(1.2, 4.0))
                c.call("force_quit")  # SIGKILL
                c.wait_event("terminated", m, 15)
                c.wait_event("state", m, 5, state="idle")
                with open(save, "rb") as f:
                    data = f.read()
                self.assertEqual(len(data), 8, f"loop {i}: a torn save")
                magic, counter = struct.unpack("<II", data)
                self.assertEqual(magic, 0x5A5EDA7A)
                launch = [e for e in sup.events() if e["kind"] == "launch"][-1]
                with open(launch["frames"]) as f:
                    frames = [line.split() for line in f if line.strip()]
                last_frame = int(frames[-1][0])
                # The counter started at the loaded save and went up once a
                # frame; what's on disk may be behind by one interval.
                expected = prev + last_frame
                fps = len(frames) / max(1e-3, (int(frames[-1][1]) - int(frames[0][1])) / 1e6)
                lag_s = (expected - counter) / fps
                lags.append(round(lag_s, 2))
                self.assertGreaterEqual(counter, prev, f"loop {i}: the save went backwards")
                self.assertLess(lag_s, 2.0, f"loop {i}: save {counter}, expected ~{expected} at {fps:.0f} fps")
                prev = counter
        finally:
            sup.cleanup()
        print(f"\n  runner: {n} kills; save lag behind the last frame (s): {lags}", file=sys.stderr)


if __name__ == "__main__":
    unittest.main()
