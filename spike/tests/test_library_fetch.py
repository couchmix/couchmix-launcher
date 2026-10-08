#!/usr/bin/env python3
"""The fetch worker against the fault server: every error kind, progress,
cancel, resume, the size cap, a full disk and a zip bomb; the caps it's
given, and how far verifying has got; a big cart checked from its server
before its body (the precheck), and verifying slowed while a game is in
front.

  python3 tests/test_library_fetch.py -v        (from spike/; stdlib only)

Some cases need the container that tests/run-library-tests.sh sets up and
are skipped without it:
  COUCHMIX_TEST_DNS=1       the fake DNS server answers for this machine
                            (host_not_found, offline lookups, a hung lookup)
  COUCHMIX_TEST_NONET=1     no network but loopback (offline by route)
  COUCHMIX_TEST_SMALLFS=DIR a small tmpfs, for a disk that really fills up
"""

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile

from test_library_kit import (DEFAULT_MANIFEST, SPIKE, MiB, big_zip, bomb_cart, cart, fixture,
                              patch_declared_size, thread_cart, wasm)

from fault_server import FaultServer
from library import fetch, urls, validate

WORKER = os.path.join(SPIKE, "library", "fetch.py")
DNS = os.environ.get("COUCHMIX_TEST_DNS") == "1"
NONET = os.environ.get("COUCHMIX_TEST_NONET") == "1"
SMALLFS = os.environ.get("COUCHMIX_TEST_SMALLFS")
FULL = DNS and NONET and bool(SMALLFS)

# The worker run with something swapped out first: python3 -c WRAPPER ARGS.
_RUN_WORKER = f"""
import sys, runpy
sys.argv = [{WORKER!r}] + sys.argv[1:]
runpy.run_path({WORKER!r}, run_name="__main__")
"""
# Validation that takes 5 s, so a SIGTERM lands in the middle of it.
SLOW_VALIDATE = f"""
import sys, time
sys.path.insert(0, {SPIKE!r})
from library import validate
real = validate._inflate_all
def slow(*a):
    time.sleep(5)
    return real(*a)
validate._inflate_all = slow
""" + _RUN_WORKER
# Counts fdatasync calls and says how many on stderr at exit.
COUNT_SYNCS = """
import atexit, os, sys
calls = []
real = getattr(os, "fdatasync", os.fsync)
def counted(fd):
    calls.append(fd)
    return real(fd)
os.fdatasync = counted
atexit.register(lambda: sys.stderr.write(f"syncs {len(calls)}\\n"))
""" + _RUN_WORKER
# Hashing at 2 MiB/s, as a big part read from the Pi's SD card goes
# against a short stall deadline.
SLOW_HASH = """
import hashlib, time
real = hashlib.sha256
class Slow:
    def __init__(self, *a):
        self.h = real(*a)
    def update(self, b):
        time.sleep(len(b) / (2 << 20))
        self.h.update(b)
    def hexdigest(self):
        return self.h.hexdigest()
hashlib.sha256 = Slow
""" + _RUN_WORKER
# The worker dies right after it renames the cart in, before it can say so.
DIES_AFTER_THE_RENAME = """
import os
real = os.rename
def rename(src, dst):
    real(src, dst)
    if dst.endswith("cart.wasc"):
        os._exit(9)
os.rename = rename
""" + _RUN_WORKER


def big_cart(size, seed=b"a"):
    """A valid cart about `size` bytes long: random bytes don't compress."""
    rnd = hashlib.sha256(seed).digest()
    blob = bytearray()
    while len(blob) < size:
        rnd = hashlib.sha256(rnd).digest()
        blob += rnd * 64
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        z.writestr("manifest.json", json.dumps({"name": f"Big {seed.decode()}", "abi": 4}))
        z.writestr("cart.wasm", wasm())
        z.writestr("assets/blob.bin", bytes(blob[:size]))
    return buf.getvalue()


class Result:
    def __init__(self, rc, lines, stderr, took):
        self.rc, self.lines, self.stderr, self.took = rc, lines, stderr, took
        self.last = lines[-1] if lines else {}
        self.state = self.last.get("state")
        self.error = self.last.get("error") or {}
        self.kind = self.error.get("kind")

    def states(self):
        return [ln["state"] for ln in self.lines]

    def __repr__(self):
        return f"rc={self.rc} last={self.last} stderr={self.stderr[-400:]!r}"


class FetchBase(unittest.TestCase):
    kinds_seen = set()

    @classmethod
    def setUpClass(cls):
        cls.srv = FaultServer().start()
        cls.small = cart()
        cls.big = big_cart(4 * MiB)
        cls.big2 = big_cart(4 * MiB, seed=b"b")
        cls.srv.put("/game.wasc", cls.small)
        cls.srv.put("/big.wasc", cls.big)
        cls.srv.put("/v4.wasc", fixture("hello-v4.wasc"))
        cls.srv.put("/bomb.wasc", bomb_cart(300 * MiB))
        cls.srv.put("/bare.wasm", wasm())
        cls.srv.put("/random.bin", os.urandom(5000))
        cls.srv.put("/tiny.bin", b"PK")
        cls.srv.put("/v3.wasc", cart(manifest={**DEFAULT_MANIFEST, "abi": 3}))

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="m3lib-fetch-")
        self.lib = os.path.join(self.root, "library")
        self.dl = os.path.join(self.root, "downloads")
        os.makedirs(self.lib)
        self.srv.clear()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def game(self, url):
        url = urls.normalize(url)
        gid = urls.game_id(url)
        os.makedirs(os.path.join(self.lib, gid), exist_ok=True)
        return url, gid

    def run_worker(self, url, stall=2.0, reserve=0, extra=(), on_line=None, timeout=60, downloads=None,
                   wrapper=None):
        url, gid = self.game(url)
        self.gid = gid
        start = [sys.executable, "-c", wrapper] if wrapper else [sys.executable, WORKER]
        cmd = [*start, "--url", url, "--id", gid, "--library", self.lib,
               "--downloads", downloads or self.dl, "--stall", str(stall), "--reserve", str(reserve), *extra]
        t0 = time.monotonic()
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        killer = threading.Timer(timeout, p.kill)
        killer.start()
        lines = []
        try:
            for raw in p.stdout:
                msg = json.loads(raw)
                lines.append(msg)
                if on_line:
                    on_line(p, msg)
            rc = p.wait()
        finally:
            killer.cancel()
        r = Result(rc, lines, p.stderr.read(), time.monotonic() - t0)
        p.stderr.close()
        p.stdout.close()
        if r.kind:
            FetchBase.kinds_seen.add(r.kind)
        return r

    def part(self):
        return os.path.join(self.dl, self.gid + ".part")

    def sidecar(self):
        return os.path.join(self.dl, self.gid + ".json")

    def dest(self):
        return os.path.join(self.lib, self.gid, "cart.wasc")

    def assertInstalled(self, r, data):
        self.assertEqual(r.state, "installed", r)
        self.assertEqual(r.rc, 0)
        with open(self.dest(), "rb") as f:
            self.assertEqual(f.read(), data)
        self.assertEqual(r.last["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(r.last["size"], len(data))
        self.assertTrue(r.last["validation"]["ok"])
        self.assertEqual(os.stat(self.dest()).st_mode & 0o777, 0o444)
        self.assertFalse(os.path.exists(self.part()))
        # The sidecar stays, with the cart's hash, for the supervisor to
        # delete once its record of the install is down.
        with open(self.sidecar()) as f:
            sc = json.load(f)
        self.assertEqual((sc["size"], sc["sha256"]), (len(data), r.last["sha256"]))

    def assertFailed(self, r, kind, state="failed"):
        self.assertEqual((r.state, r.kind), (state, kind), r)
        self.assertEqual(r.error["retryable"], fetch.RETRYABLE[kind])
        self.assertTrue(r.error["detail"])
        self.assertEqual(r.rc, fetch.EXIT[state])
        self.assertFalse(os.path.exists(self.dest()))

    def retry_ok(self, path, data):
        """Once the fault is gone, the same download succeeds."""
        self.srv.clear()
        r = self.run_worker(self.srv.url(path))
        self.assertInstalled(r, data)
        return r


class Success(FetchBase):
    def test_installs(self):
        r = self.run_worker(self.srv.url("/game.wasc"))
        self.assertInstalled(r, self.small)
        self.assertEqual(r.states()[0], "connecting")
        self.assertIn("downloading", r.states())
        self.assertEqual(r.states()[-2:], ["verifying", "installed"])
        self.assertEqual(r.last["etag"], self.srv.files["/game.wasc"]["etag"])
        self.assertEqual(r.last["final_url"], urls.normalize(self.srv.url("/game.wasc")))
        req = self.srv.requests("/game.wasc")[0]
        self.assertIsNone(req["range"])

    def test_v4_cart(self):
        r = self.run_worker(self.srv.url("/v4.wasc"))
        self.assertInstalled(r, fixture("hello-v4.wasc"))
        self.assertEqual(r.last["validation"]["meta"]["abi"], 4)

    def test_progress_is_throttled(self):
        self.srv.always("/big.wasc", {"rate": 2 * MiB})
        r = self.run_worker(self.srv.url("/big.wasc"))
        self.assertInstalled(r, self.big)
        prog = [ln for ln in r.lines if ln["state"] == "downloading"]
        took = r.took
        self.assertGreater(took, 1.5)
        self.assertLessEqual(len(prog), 4 * took + 3, f"{len(prog)} lines in {took:.1f}s")
        self.assertGreater(len(prog), 3)
        gots = [ln["got"] for ln in prog]
        self.assertEqual(gots, sorted(gots))
        self.assertTrue(all(ln["total"] == len(self.big) for ln in prog))
        rates = [ln["rate"] for ln in prog[2:-1]]
        self.assertTrue(rates and all(0.5 * MiB < x < 4 * MiB for x in rates), rates)

    def test_chunked_without_length(self):
        self.srv.script("/game.wasc", {"kind": "chunked"})
        self.assertInstalled(self.run_worker(self.srv.url("/game.wasc")), self.small)

    def test_redirect_chain_of_5(self):
        self.srv.script("/game.wasc", {"kind": "redirect_chain", "hops": 5})
        r = self.run_worker(self.srv.url("/game.wasc"))
        self.assertInstalled(r, self.small)
        self.assertEqual(len(r.last["redirects"]), 5)

    def test_redirect_to_another_host_keeps_identity(self):
        # 127.0.0.1 -> localhost: the game is still the URL that was typed.
        self.srv.script("/game.wasc", {"kind": "redirect", "to": self.srv.url("/v4.wasc", host="localhost")})
        r = self.run_worker(self.srv.url("/game.wasc"))
        self.assertInstalled(r, fixture("hello-v4.wasc"))
        self.assertIn("localhost", r.last["final_url"])

    def test_redirect_with_an_endless_body(self):
        # urllib reads a redirect's body to its end before following it;
        # this one has none, so that would never finish (or fill memory).
        self.srv.script("/game.wasc", {"kind": "redirect_body", "to": "/v4.wasc"})
        r = self.run_worker(self.srv.url("/game.wasc"), stall=3)
        self.assertInstalled(r, fixture("hello-v4.wasc"))
        self.assertLess(r.took, 3)

    def test_insecure_when_any_hop_is_http(self):
        self.assertTrue(self.run_worker(self.srv.url("/game.wasc")).last["insecure"])
        a = argparse.Namespace(url="https://example.com/g.wasc", id="x", library="/l", downloads="/d")
        fx = fetch.Fetch(a)
        self.assertFalse(fx.insecure())
        fx.hops.append("https://cdn.example.com/g.wasc")
        self.assertFalse(fx.insecure())
        fx.hops.append("http://mirror.example.com/g.wasc")
        self.assertTrue(fx.insecure())

    def test_syncs_as_it_writes(self):
        # On the Pi's SD card, a save's fsync waits for every dirty page of
        # a download: the worker pushes its writes out every 4 MiB.
        data = big_cart(9 * MiB, seed=b"sync")
        self.srv.put("/sync.wasc", data)
        r = self.run_worker(self.srv.url("/sync.wasc"), wrapper=COUNT_SYNCS)
        self.assertInstalled(r, data)
        syncs = int(re.search(r"syncs (\d+)", r.stderr).group(1))
        self.assertGreaterEqual(syncs, len(data) // fetch.SYNC_EVERY)


class HttpErrors(FetchBase):
    def test_not_found(self):
        for code in (404, 410):
            self.srv.script("/game.wasc", {"kind": "status", "code": code})
            self.assertFailed(self.run_worker(self.srv.url("/game.wasc")), "not_found")
        self.assertFailed(self.run_worker(self.srv.url("/nothing-here.wasc")), "not_found")
        self.retry_ok("/game.wasc", self.small)

    def test_access_denied(self):
        for code in (401, 403):
            self.srv.script("/game.wasc", {"kind": "status", "code": code})
            self.assertFailed(self.run_worker(self.srv.url("/game.wasc")), "access_denied")
        self.retry_ok("/game.wasc", self.small)

    def test_server_errors(self):
        for code in (500, 502, 503):
            self.srv.script("/game.wasc", {"kind": "status", "code": code})
            self.assertFailed(self.run_worker(self.srv.url("/game.wasc")), "publisher_unavailable")
        self.retry_ok("/game.wasc", self.small)

    def test_rate_limited_with_retry_after(self):
        self.srv.script("/game.wasc", {"kind": "status", "code": 429, "retry_after": 30})
        r = self.run_worker(self.srv.url("/game.wasc"))
        self.assertFailed(r, "publisher_unavailable")
        self.assertEqual(r.error["retry_after"], 30)
        self.srv.script("/game.wasc", {"kind": "status", "code": 503, "retry_after": 5})
        self.assertEqual(self.run_worker(self.srv.url("/game.wasc")).error["retry_after"], 5)
        self.retry_ok("/game.wasc", self.small)

    def test_connection_dropped(self):
        self.srv.script("/game.wasc", {"kind": "drop"})
        self.assertFailed(self.run_worker(self.srv.url("/game.wasc")), "publisher_unavailable")
        self.retry_ok("/game.wasc", self.small)

    def test_connection_refused(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        self.assertFailed(self.run_worker(f"http://127.0.0.1:{port}/game.wasc"), "publisher_unavailable")

    def test_slow_to_answer(self):
        self.srv.script("/game.wasc", {"kind": "delay", "delay": 10})
        r = self.run_worker(self.srv.url("/game.wasc"), stall=1.5)
        self.assertFailed(r, "publisher_unavailable")
        self.assertLess(r.took, 6)
        self.retry_ok("/game.wasc", self.small)

    def test_a_delay_under_the_deadline_is_fine(self):
        self.srv.script("/game.wasc", {"kind": "delay", "delay": 1})
        self.assertInstalled(self.run_worker(self.srv.url("/game.wasc"), stall=3), self.small)


class Redirects(FetchBase):
    def test_too_many(self):
        self.srv.script("/game.wasc", {"kind": "redirect_chain", "hops": 6})
        r = self.run_worker(self.srv.url("/game.wasc"))
        self.assertFailed(r, "too_many_redirects")
        self.assertIn("more than 5", r.error["detail"])
        self.retry_ok("/game.wasc", self.small)

    def test_loop(self):
        self.srv.always("/game.wasc", {"kind": "redirect_loop"})
        self.assertFailed(self.run_worker(self.srv.url("/game.wasc")), "too_many_redirects")
        self.assertLessEqual(len(self.srv.requests("/game.wasc")), 6)

    def test_to_ftp_or_file(self):
        self.srv.script("/game.wasc", {"kind": "redirect_ftp"})
        r = self.run_worker(self.srv.url("/game.wasc"))
        self.assertFailed(r, "too_many_redirects")
        self.assertIn("ftp", r.error["detail"])
        self.srv.script("/game.wasc", {"kind": "redirect", "to": "file:///etc/passwd"})
        self.assertFailed(self.run_worker(self.srv.url("/game.wasc")), "too_many_redirects")
        self.srv.script("/game.wasc", {"kind": "redirect", "to": "data:text/plain,hi"})
        self.assertFailed(self.run_worker(self.srv.url("/game.wasc")), "too_many_redirects")

    def test_redirect_to_a_dead_host(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        self.srv.script("/game.wasc", {"kind": "redirect", "to": f"http://127.0.0.1:{port}/x.wasc"})
        self.assertFailed(self.run_worker(self.srv.url("/game.wasc")), "publisher_unavailable")


class NotACart(FetchBase):
    def test_web_page(self):
        self.srv.script("/game.wasc", {"kind": "html"})
        r = self.run_worker(self.srv.url("/game.wasc"))
        self.assertFailed(r, "not_a_cart")
        self.assertIn("web page", r.error["detail"])
        self.assertFalse(os.path.exists(self.part()))
        self.retry_ok("/game.wasc", self.small)

    def test_html_without_content_type(self):
        self.srv.script("/game.wasc", {"kind": "html"})
        self.srv.files["/page"] = {"data": b"\n  <html>hi</html>", "etag": None, "last_modified": None}
        r = self.run_worker(self.srv.url("/page"))
        self.assertFailed(r, "not_a_cart")
        self.assertIn("web page", r.error["detail"])

    def test_other_bytes(self):
        self.assertFailed(self.run_worker(self.srv.url("/random.bin")), "not_a_cart")
        r = self.run_worker(self.srv.url("/bare.wasm"))
        self.assertFailed(r, "not_a_cart")
        self.assertIn(".wasm", r.error["detail"])
        self.assertFailed(self.run_worker(self.srv.url("/tiny.bin")), "not_a_cart")

    def test_fails_fast(self):
        # A 4 MiB web page at 1 MiB/s: given up on at the first chunk.
        self.srv.put("/big.html", b"<html>" + b"x" * (4 * MiB))
        self.srv.always("/big.html", {"rate": MiB, "content_type": "text/html"})
        r = self.run_worker(self.srv.url("/big.html"))
        self.assertFailed(r, "not_a_cart")
        self.assertLess(r.took, 2)


class Invalid(FetchBase):
    def test_v3_cart(self):
        r = self.run_worker(self.srv.url("/v3.wasc"))
        self.assertFailed(r, "invalid_cart")
        self.assertEqual(r.error["reason"], "abi_unsupported")
        self.assertEqual(r.error["detail"], "built for wasmcart ABI 3; this console plays ABI 4")
        self.assertFalse(r.last["validation"]["ok"])
        self.assertFalse(os.path.exists(self.part()))
        self.assertFalse(os.path.exists(self.sidecar()))

    def test_zip_bomb(self):
        t = time.monotonic()
        r = self.run_worker(self.srv.url("/bomb.wasc"))
        self.assertFailed(r, "invalid_cart")
        self.assertEqual(r.error["reason"], "file_too_large")
        self.assertLess(time.monotonic() - t, 5)
        self.assertFalse(os.path.exists(self.part()))

    def test_damaged(self):
        self.srv.put("/broken.wasc", cart(wasm_bytes=b"not wasm at all"))
        r = self.run_worker(self.srv.url("/broken.wasc"))
        self.assertFailed(r, "invalid_cart")
        self.assertEqual(r.error["reason"], "wasm_damaged")

    def test_content_length_too_small(self):
        # The server says fewer bytes than it sends: we get a cut-off zip,
        # which validation refuses. Nothing at the HTTP level can tell.
        self.srv.script("/game.wasc", {"kind": "wrong_length", "delta": -100})
        r = self.run_worker(self.srv.url("/game.wasc"))
        self.assertFailed(r, "invalid_cart")
        self.retry_ok("/game.wasc", self.small)


class TooLarge(FetchBase):
    def test_content_length_over_cap(self):
        r = self.run_worker(self.srv.url("/big.wasc"), extra=["--max-bytes", str(MiB)])
        self.assertFailed(r, "too_large")
        self.assertEqual(r.last["got"], 0)
        self.assertFalse(os.path.exists(self.part()))

    def test_chunked_over_cap(self):
        self.srv.script("/big.wasc", {"kind": "chunked"})
        r = self.run_worker(self.srv.url("/big.wasc"), extra=["--max-bytes", str(MiB)])
        self.assertFailed(r, "too_large")
        self.assertLessEqual(r.last["got"], MiB)
        self.assertFalse(os.path.exists(self.part()))


class Caps(FetchBase):
    def test_the_caps_given_are_the_validators(self):
        # The supervisor's caps reach the check after the download: with
        # only the defaults there, a cart its --max-cart-bytes allowed was
        # downloaded whole and then refused.
        data = cart(files=[("assets/a.bin", os.urandom(4096))], compression=zipfile.ZIP_STORED)
        self.srv.put("/caps.wasc", data)
        r = self.run_worker(self.srv.url("/caps.wasc"), extra=["--caps", json.dumps({"entry_bytes": 1000})])
        self.assertFailed(r, "invalid_cart")
        self.assertEqual(r.error["reason"], "file_too_large")
        self.assertIn("the limit is 1000 bytes", r.error["detail"])
        self.assertFalse(os.path.exists(self.part()))
        caps = {"entry_bytes": 8192, "wasc_bytes": len(data)}
        r = self.run_worker(self.srv.url("/caps.wasc"), extra=["--caps", json.dumps(caps)])
        self.assertInstalled(r, data)
        self.assertEqual(r.last["validation"]["wasm"]["unpacked_total"], 4096 + 158)

    def test_max_bytes_is_the_downloads_and_the_validators(self):
        r = self.run_worker(self.srv.url("/big.wasc"), extra=["--caps", json.dumps({"wasc_bytes": MiB})])
        self.assertFailed(r, "too_large")
        self.assertEqual(r.error["detail"], f"the cartridge is {validate.mib(len(self.big))}; the limit is 1 MiB")
        r = self.run_worker(self.srv.url("/big.wasc"), extra=["--caps", json.dumps({"wasc_bytes": MiB}),
                                                              "--max-bytes", str(len(self.big))])
        self.assertInstalled(r, self.big)


class Verifying(FetchBase):
    def test_says_how_far_it_has_got(self):
        r = self.run_worker(self.srv.url("/big.wasc"), extra=["--progress-every", "0"])
        self.assertInstalled(r, self.big)
        lines = [ln for ln in r.lines if ln["state"] == "verifying"]
        self.assertGreater(len(lines), 3)
        self.assertEqual((lines[0]["checked"], lines[-1]["checked"]), (0, len(self.big)))
        self.assertTrue(all(ln["to_check"] == len(self.big) for ln in lines))
        self.assertEqual([ln["checked"] for ln in lines], sorted(ln["checked"] for ln in lines))
        self.assertTrue(all((ln["got"], ln["total"]) == (len(self.big),) * 2 for ln in lines))

    def test_a_resume_is_hashed_while_verifying(self):
        # Hashing the part before asking for the rest stalled the download
        # (no progress, "connecting"): past ~2.7 GiB on the Pi it outlasted
        # the deadline, and every retry did the same. Now the whole file is
        # hashed at verify, where the deadline doesn't apply, and said.
        self.srv.script("/big.wasc", {"kind": "short", "after": 3_000_000})
        r = self.run_worker(self.srv.url("/big.wasc"))
        self.assertEqual(r.kind, "interrupted")
        r = self.run_worker(self.srv.url("/big.wasc"), stall=1.0, wrapper=SLOW_HASH)
        self.assertInstalled(r, self.big)
        self.assertGreater(r.took, 2.0)
        self.assertEqual(self.srv.requests("/big.wasc")[-1]["range"], "bytes=3000000-")
        lines = [ln for ln in r.lines if ln["state"] == "verifying"]
        self.assertEqual(lines[-1]["checked"], lines[-1]["to_check"])
        self.assertEqual(lines[-1]["to_check"], 2 * len(self.big), "a pass to hash it, then the check")

    def test_the_hash_is_written_down_before_the_rename(self):
        # For a supervisor that has to adopt the cart: no need to read it.
        r = self.run_worker(self.srv.url("/big.wasc"), wrapper=DIES_AFTER_THE_RENAME)
        self.assertEqual(r.rc, 9)
        self.assertTrue(os.path.exists(self.dest()))
        with open(self.sidecar()) as f:
            sc = json.load(f)
        self.assertEqual((sc["size"], sc["sha256"]), (len(self.big), hashlib.sha256(self.big).hexdigest()))


    def test_paced_while_a_game_is_in_front(self):
        # At the card's full speed the check made a game's own small reads
        # ~6x slower on the Pi, enough for a level's assets to miss the
        # heartbeat. While the supervisor's flag is there, at --slow-rate.
        flag = os.path.join(self.root, "game-front")
        open(flag, "w").close()
        slow = ["--front-flag", flag, "--slow-rate", str(MiB)]
        t = {}

        def on_line(p, msg):
            if msg["state"] == "verifying":
                t.setdefault("start", time.monotonic())

        r = self.run_worker(self.srv.url("/big.wasc"), extra=slow, on_line=on_line)
        self.assertInstalled(r, self.big)
        took = time.monotonic() - t["start"]
        self.assertGreater(took, 3.0, "4 MiB at 1 MiB/s")
        # The game goes: full speed from the next look at the flag.
        shutil.rmtree(os.path.join(self.lib, self.gid))
        os.unlink(self.sidecar())
        t.clear()

        def gone(p, msg):
            if msg["state"] == "verifying" and "start" not in t:
                t["start"] = time.monotonic()
                threading.Timer(0.5, os.unlink, args=(flag,)).start()

        r = self.run_worker(self.srv.url("/big.wasc"), extra=["--front-flag", flag, "--slow-rate", str(MiB // 4)],
                            on_line=gone)
        self.assertInstalled(r, self.big)
        self.assertLess(time.monotonic() - t["start"], 2.5, "16 s at the slow rate")


class Precheck(FetchBase):
    """A big cart is checked from its server before its body comes: the
    directory, the manifest and the start of cart.wasm, a few Range
    requests. A refusal on the cart's own rules comes before hours of
    downloading (a 10 GB cart made for a newer ABI was refused after it
    had all come). --precheck-from 0 makes the test carts big enough."""

    PRE = ["--precheck-from", "0"]

    def newer(self, size=4 * MiB):
        return cart(manifest={**DEFAULT_MANIFEST, "abi": 5}, files=[("assets/blob.bin", os.urandom(size))],
                    compression=zipfile.ZIP_STORED)

    def ranges(self, path):
        return [q["range"] for q in self.srv.requests(path)]

    def test_refused_before_its_body(self):
        self.srv.put("/newer.wasc", self.newer())
        self.srv.always("/newer.wasc", {"rate": MiB})  # the whole of it: 4 s
        r = self.run_worker(self.srv.url("/newer.wasc"), extra=self.PRE)
        self.assertFailed(r, "invalid_cart")
        self.assertEqual((r.error["reason"], r.error["detail"]),
                         ("abi_too_new", "built for wasmcart ABI 5; this console plays ABI 4"))
        self.assertEqual(r.last["validation"]["meta"]["abi"], 5)
        self.assertLess(r.took, 2.0)
        self.assertNotIn("downloading", r.states())
        rs = self.ranges("/newer.wasc")
        self.assertIsNone(rs[0], "the first answer says the size and that ranges work")
        self.assertTrue(rs[1:] and all(re.fullmatch(r"bytes=\d+-\d+", x) for x in rs[1:]), rs)
        self.assertLess(len(rs), 8)
        etag = self.srv.files["/newer.wasc"]["etag"]
        self.assertTrue(all(q["if_range"] == etag for q in self.srv.requests("/newer.wasc")[1:]))
        self.assertEqual(os.listdir(self.dl) if os.path.isdir(self.dl) else [], [])
        self.assertIn("precheck: abi_too_new", r.stderr)

    def test_a_good_one_is_then_downloaded(self):
        r = self.run_worker(self.srv.url("/big.wasc"), extra=self.PRE)
        self.assertInstalled(r, self.big)
        rs = self.ranges("/big.wasc")
        self.assertIsNone(rs[0])
        self.assertIsNone(rs[-1], "then the body, asked for again")
        self.assertGreater(len(rs), 2)
        self.assertIn("precheck: ok", r.stderr)

    def test_python_zip64_offsets_pass_the_precheck(self):
        # Offsets only in their zip64 field, as Python's zipfile packs a
        # cart past 2 GiB: the precheck reads them as the runner does, and
        # the cart is downloaded and installed. A small one built that way.
        path = big_zip(os.path.join(self.root, "z.wasc"), [("assets/a.bin", 100)], zip64_limit=150, late=False)
        with open(path, "rb") as f:
            data = f.read()
        self.srv.put("/z64.wasc", data)
        r = self.run_worker(self.srv.url("/z64.wasc"), extra=self.PRE)
        self.assertInstalled(r, data)

    def test_damage_is_left_to_verify(self):
        # A server whose ranges and whole body differ is the one way to see
        # damage before the download: that's verify's, on the file itself.
        data = bytearray(self.big)
        cd = data.rfind(b"PK\x01\x02")
        data[cd:cd + 4] = b"PK\x09\x09"
        self.srv.put("/damaged.wasc", bytes(data))
        r = self.run_worker(self.srv.url("/damaged.wasc"), extra=self.PRE)
        self.assertEqual((r.kind, r.error["reason"]), ("invalid_cart", "zip_damaged"))
        self.assertIn("downloading", r.states())
        self.assertIn("precheck: zip_damaged", r.stderr)

    def test_without_ranges_its_all_downloaded(self):
        self.srv.put("/newer.wasc", self.newer(MiB))
        self.srv.always("/newer.wasc", {"no_range": True})
        r = self.run_worker(self.srv.url("/newer.wasc"), extra=self.PRE)
        self.assertEqual((r.kind, r.error["reason"]), ("invalid_cart", "abi_too_new"))
        self.assertIn("downloading", r.states())
        self.assertEqual(self.ranges("/newer.wasc"), [None])

    def test_a_range_answered_wrongly_skips_it(self):
        # The second request (the precheck's first range) is answered with
        # the whole file, as a server that ignores Range would: skipped,
        # and the cart downloaded and checked as before.
        self.srv.put("/newer.wasc", self.newer(MiB))
        self.srv.script("/newer.wasc", {}, {"no_range": True})
        r = self.run_worker(self.srv.url("/newer.wasc"), extra=self.PRE)
        self.assertEqual((r.kind, r.error["reason"]), ("invalid_cart", "abi_too_new"))
        self.assertIn("downloading", r.states())
        self.assertIn("precheck skipped", r.stderr)

    def test_the_one_file_cap(self):
        # 512 MiB since 2026-10-08. A file declared over it is refused
        # before the body comes; one at it passes the precheck and is
        # downloaded.
        data = cart(files=[("assets/big.bin", b"x")], compression=zipfile.ZIP_STORED)
        self.srv.put("/over.wasc", patch_declared_size(data, "assets/big.bin", 513 * MiB))
        r = self.run_worker(self.srv.url("/over.wasc"), extra=self.PRE)
        self.assertEqual((r.kind, r.error["reason"], r.error["detail"]),
                         ("invalid_cart", "file_too_large", "'assets/big.bin' unpacks to 513 MiB; the limit is 512 MiB"))
        self.assertNotIn("downloading", r.states())
        self.srv.put("/at.wasc", patch_declared_size(data, "assets/big.bin", 512 * MiB))
        r = self.run_worker(self.srv.url("/at.wasc"), extra=self.PRE)
        self.assertIn("precheck: ok", r.stderr)
        self.assertIn("downloading", r.states())

    def test_threaded_carts(self):
        # Taken since 2026-10-08: one installs. What the runner can't run
        # (a memory that isn't shared) and one whose memory can grow past
        # the budget are refused before the body.
        data = thread_cart()
        self.srv.put("/threads.wasc", data)
        r = self.run_worker(self.srv.url("/threads.wasc"), extra=self.PRE)
        self.assertInstalled(r, data)
        self.assertIn("precheck: ok", r.stderr)
        self.assertTrue(r.last["validation"]["wasm"]["threads"])
        for path, kw, reason in (("/unshared.wasc", dict(memory=(1, 16, 0)), "wasm_memory"),
                                 ("/4gib.wasc", dict(memory=(1, 65536, 0x02)), "memory_over_budget")):
            self.srv.put(path, thread_cart(**kw))
            r = self.run_worker(self.srv.url(path), extra=self.PRE)
            self.assertEqual((r.kind, r.error["reason"]), ("invalid_cart", reason))
            self.assertNotIn("downloading", r.states())
            self.assertIn(f"precheck: {reason}", r.stderr)

    def test_small_carts_arent_prechecked(self):
        self.assertEqual(fetch.PRECHECK_FROM, 32 * MiB)
        self.srv.put("/newer.wasc", self.newer(MiB))
        r = self.run_worker(self.srv.url("/newer.wasc"))
        self.assertEqual(r.error["reason"], "abi_too_new")
        self.assertEqual(self.ranges("/newer.wasc"), [None])


class Space(FetchBase):
    def quiet_disk(self):
        """The library and downloads on a disk nothing else writes to, when
        there's one (the container's small tmpfs): the checks below leave a
        margin of a MiB or two, and a busy disk's free space moves more than
        that between the test's look and the worker's."""
        if not SMALLFS:
            return self.dl
        d = tempfile.mkdtemp(dir=SMALLFS)
        self.addCleanup(shutil.rmtree, d, True)
        self.lib, self.dl = os.path.join(d, "library"), os.path.join(d, "downloads")
        os.makedirs(self.lib)
        os.makedirs(self.dl)
        return self.dl

    def test_reserve_checked_before_download(self):
        free = fetch.free_bytes(self.root)
        r = self.run_worker(self.srv.url("/game.wasc"), reserve=free + 100 * MiB)
        self.assertFailed(r, "no_space")
        self.assertEqual(r.last["got"], 0)
        self.assertEqual(self.srv.requests("/game.wasc"), [])

    def test_size_plus_reserve_checked_once_known(self):
        dl = self.quiet_disk()
        free = fetch.free_bytes(dl if os.path.isdir(dl) else self.root)
        # Room for the reserve but not the cart on top of it.
        r = self.run_worker(self.srv.url("/big.wasc"), reserve=free - 2 * MiB, downloads=dl)
        self.assertFailed(r, "no_space")
        self.assertEqual(r.last["got"], 0)
        self.assertEqual(len(self.srv.requests("/big.wasc")), 1)
        # What the launcher says: what it needs, and what's free.
        self.assertEqual(r.error["need"], len(self.big) + free - 2 * MiB)
        self.assertLess(abs(r.error["free"] - free), 64 * MiB)

    def test_a_resume_that_doesnt_fit_keeps_its_part(self):
        # Making room and resuming is cheaper than starting over.
        dl = self.quiet_disk()
        self.srv.script("/big.wasc", {"kind": "short", "after": 1_000_000})
        self.run_worker(self.srv.url("/big.wasc"), downloads=dl)
        free = fetch.free_bytes(dl)
        r = self.run_worker(self.srv.url("/big.wasc"), reserve=free - MiB, downloads=dl)
        self.assertFailed(r, "no_space")
        self.assertEqual(r.error["need"], len(self.big) - 1_000_000 + free - MiB)
        self.assertEqual(os.path.getsize(self.part()), 1_000_000)
        self.assertTrue(os.path.exists(self.sidecar()))
        r = self.run_worker(self.srv.url("/big.wasc"), downloads=dl)
        self.assertInstalled(r, self.big)
        self.assertEqual(self.srv.requests("/big.wasc")[-1]["range"], "bytes=1000000-")

    @unittest.skipUnless(SMALLFS, "needs a small tmpfs (COUCHMIX_TEST_SMALLFS)")
    def test_disk_fills_up(self):
        dl = tempfile.mkdtemp(dir=SMALLFS)
        try:
            free = fetch.free_bytes(dl)
            data = big_cart(free + 2 * MiB, seed=b"full")
            self.srv.put("/huge.wasc", data)
            # No Content-Length, no reserve: only the write can find out.
            self.srv.script("/huge.wasc", {"kind": "chunked"})
            r = self.run_worker(self.srv.url("/huge.wasc"), downloads=dl)
            self.assertFailed(r, "no_space")
            self.assertGreater(r.last["got"], 0)
            self.assertEqual(os.listdir(dl), [], "the part is removed to give the space back")
        finally:
            shutil.rmtree(dl, ignore_errors=True)


@unittest.skipUnless(DNS, "needs the fake DNS server (COUCHMIX_TEST_DNS=1)")
class Dns(FetchBase):
    def test_host_not_found(self):
        r = self.run_worker("https://no-such-host.invalid/game.wasc")
        self.assertFailed(r, "host_not_found")
        self.assertIn("no-such-host.invalid", r.error["detail"])

    def test_resolver_failing_is_offline(self):
        self.assertFailed(self.run_worker("https://example.com/game.wasc"), "offline")

    def test_hung_lookup_hits_the_deadline(self):
        r = self.run_worker("https://stall.example.test/game.wasc", stall=1.5)
        self.assertFailed(r, "offline")
        self.assertLess(r.took, 6)

    def test_host_by_name(self):
        r = self.run_worker(self.srv.url("/game.wasc", host="carts.test"))
        self.assertInstalled(r, self.small)


class Tls(FetchBase):
    def test_tls_to_a_plain_http_server(self):
        url = self.srv.url("/game.wasc").replace("http://", "https://")
        self.assertFailed(self.run_worker(url), "secure_connection_failed")

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl to make a certificate")
    def test_self_signed_certificate(self):
        key, crt = os.path.join(self.root, "k.pem"), os.path.join(self.root, "c.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key,
                        "-out", crt, "-days", "2", "-subj", "/CN=127.0.0.1"],
                       check=True, capture_output=True)
        tls = FaultServer(certfile=crt, keyfile=key).start()
        try:
            tls.put("/game.wasc", self.small)
            r = self.run_worker(tls.url("/game.wasc"))
            self.assertFailed(r, "secure_connection_failed")
            self.assertIn("certificate", r.error["detail"])
        finally:
            tls.stop()


@unittest.skipUnless(NONET, "needs a machine with no network route (COUCHMIX_TEST_NONET=1)")
class Offline(FetchBase):
    def test_no_route(self):
        self.assertFailed(self.run_worker("http://192.0.2.1/game.wasc"), "offline")


class Interrupted(FetchBase):
    def test_short_body_then_resume(self):
        self.srv.script("/big.wasc", {"kind": "short", "after": 1_000_000})
        r = self.run_worker(self.srv.url("/big.wasc"))
        self.assertFailed(r, "interrupted", state="interrupted")
        self.assertEqual(r.last["got"], 1_000_000)
        self.assertEqual(os.path.getsize(self.part()), 1_000_000)
        with open(self.sidecar()) as f:
            sc = json.load(f)
        self.assertEqual(sc["total"], len(self.big))
        r = self.retry_ok("/big.wasc", self.big)
        req = self.srv.requests("/big.wasc")[-1]
        self.assertEqual(req["range"], "bytes=1000000-")
        self.assertEqual(req["if_range"], self.srv.files["/big.wasc"]["etag"])
        first = [ln for ln in r.lines if ln["state"] == "downloading"][0]
        self.assertGreaterEqual(first["got"], 1_000_000)

    def test_stall_mid_body(self):
        self.srv.script("/big.wasc", {"kind": "stall", "after": 500_000, "seconds": 60})
        r = self.run_worker(self.srv.url("/big.wasc"), stall=1.5)
        self.assertFailed(r, "interrupted", state="interrupted")
        self.assertLess(r.took, 6)
        self.assertEqual(os.path.getsize(self.part()), 500_000)
        self.retry_ok("/big.wasc", self.big)

    def test_content_length_too_big(self):
        self.srv.script("/game.wasc", {"kind": "wrong_length", "delta": 100})
        r = self.run_worker(self.srv.url("/game.wasc"))
        self.assertFailed(r, "interrupted", state="interrupted")
        # The resume asks for bytes past the real end: 416, start over.
        self.retry_ok("/game.wasc", self.small)

    def test_resume_after_the_file_changed(self):
        self.srv.put("/v.wasc", self.big)
        self.srv.script("/v.wasc", {"kind": "short", "after": 1_000_000})
        r = self.run_worker(self.srv.url("/v.wasc"))
        self.assertEqual(r.kind, "interrupted")
        self.srv.put("/v.wasc", self.big2)  # a new release: a new ETag
        r = self.run_worker(self.srv.url("/v.wasc"))
        self.assertInstalled(r, self.big2)
        reqs = self.srv.requests("/v.wasc")
        self.assertEqual(reqs[1]["range"], "bytes=1000000-")
        self.assertEqual(len(reqs), 2, "If-Range made the server send the new file whole")

    def test_resume_against_a_server_that_ignores_if_range(self):
        self.srv.put("/v.wasc", self.big)
        self.srv.script("/v.wasc", {"kind": "short", "after": 1_000_000})
        self.run_worker(self.srv.url("/v.wasc"))
        self.srv.put("/v.wasc", self.big2)
        self.srv.script("/v.wasc", {"ignore_if_range": True})
        r = self.run_worker(self.srv.url("/v.wasc"))
        # It sent the tail of the new file as a 206 with the new ETag; the
        # worker noticed and started over rather than splice two files.
        self.assertInstalled(r, self.big2)
        reqs = self.srv.requests("/v.wasc")
        self.assertEqual([q["range"] for q in reqs], [None, "bytes=1000000-", None])

    def test_resume_answer_longer_than_its_range(self):
        # A chunked 206 that runs past the Content-Range total isn't the
        # file: start over rather than install the tail end of something.
        self.srv.script("/big.wasc", {"kind": "short", "after": 1_000_000})
        self.run_worker(self.srv.url("/big.wasc"))
        self.srv.script("/big.wasc", {"kind": "chunked", "extra": 5000})
        r = self.run_worker(self.srv.url("/big.wasc"))
        self.assertInstalled(r, self.big)
        reqs = self.srv.requests("/big.wasc")
        self.assertEqual([q["range"] for q in reqs], [None, "bytes=1000000-", None])

    def test_no_validator_means_no_resume(self):
        self.srv.put("/nv.wasc", self.big, etag=None, last_modified=None)
        self.srv.script("/nv.wasc", {"kind": "short", "after": 1_000_000})
        self.run_worker(self.srv.url("/nv.wasc"))
        r = self.run_worker(self.srv.url("/nv.wasc"))
        self.assertInstalled(r, self.big)
        self.assertIsNone(self.srv.requests("/nv.wasc")[-1]["range"])

    def test_weak_etag_falls_back_to_last_modified(self):
        self.srv.put("/w.wasc", self.big, etag='W/"weak"')
        self.srv.script("/w.wasc", {"kind": "short", "after": 1_000_000})
        self.run_worker(self.srv.url("/w.wasc"))
        r = self.run_worker(self.srv.url("/w.wasc"))
        self.assertInstalled(r, self.big)
        req = self.srv.requests("/w.wasc")[-1]
        self.assertEqual(req["range"], "bytes=1000000-")
        self.assertEqual(req["if_range"], self.srv.files["/w.wasc"]["last_modified"])

    def test_server_without_range_support(self):
        self.srv.always("/big.wasc", {"no_range": True})
        self.srv.script("/big.wasc", {"kind": "short", "after": 1_000_000, "no_range": True})
        self.run_worker(self.srv.url("/big.wasc"))
        r = self.run_worker(self.srv.url("/big.wasc"))
        self.assertInstalled(r, self.big)

    def test_complete_part_is_verified_without_downloading_again(self):
        # Killed after the last byte, before the install: the part is whole.
        url, gid = self.game(self.srv.url("/big.wasc"))
        self.gid = gid
        os.makedirs(self.dl)
        with open(self.part(), "wb") as f:
            f.write(self.big)
        with open(self.sidecar(), "w") as f:
            json.dump({"url": url, "etag": self.srv.files["/big.wasc"]["etag"], "last_modified": None,
                       "total": len(self.big)}, f)
        r = self.run_worker(url)
        self.assertInstalled(r, self.big)
        self.assertEqual(self.srv.requests("/big.wasc")[-1]["range"], f"bytes={len(self.big)}-")

    def test_part_for_another_url_is_discarded(self):
        url, gid = self.game(self.srv.url("/game.wasc"))
        self.gid = gid
        os.makedirs(self.dl)
        with open(self.part(), "wb") as f:
            f.write(b"PK\x03\x04garbage")
        with open(self.sidecar(), "w") as f:
            json.dump({"url": "https://elsewhere.example/x", "etag": '"x"', "total": 99}, f)
        self.assertInstalled(self.run_worker(url), self.small)
        self.assertIsNone(self.srv.requests("/game.wasc")[-1]["range"])

    def test_one_worker_per_game(self):
        # A second worker for the same game (an orphan the supervisor
        # didn't reap) is turned away rather than write the same part.
        self.srv.always("/big.wasc", {"rate": MiB})
        url, gid = self.game(self.srv.url("/big.wasc"))
        self.gid = gid
        cmd = [sys.executable, WORKER, "--url", url, "--id", gid, "--library", self.lib, "--downloads", self.dl,
               "--reserve", "0"]
        first = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        try:
            self.assertEqual(json.loads(first.stdout.readline())["state"], "connecting")
            r = self.run_worker(self.srv.url("/big.wasc"))
            self.assertEqual((r.state, r.kind), ("interrupted", "interrupted"), r)
            self.assertIn("another download", r.error["detail"])
        finally:
            first.kill()
            first.wait()
            first.stdout.close()
        self.srv.always("/big.wasc", None)
        self.retry_ok("/big.wasc", self.big)

    def test_game_removed_mid_download(self):
        url, gid = self.game(self.srv.url("/game.wasc"))
        os.rmdir(os.path.join(self.lib, gid))
        cmd = [sys.executable, WORKER, "--url", url, "--id", gid, "--library", self.lib, "--downloads", self.dl,
               "--reserve", "0"]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        last = json.loads(p.stdout.splitlines()[-1])
        self.assertEqual((last["state"], last["error"]["kind"]), ("interrupted", "interrupted"))


class Cancel(FetchBase):
    def test_cancel_mid_download_keeps_the_part(self):
        # The worker leaves the part as it is, to resume from: the
        # supervisor keeps it too (Discard download deletes it).
        self.srv.always("/big.wasc", {"rate": MiB})
        sent = []

        def on_line(p, msg):
            if msg["state"] == "downloading" and msg["got"] > 300_000 and not sent:
                p.send_signal(signal.SIGTERM)
                sent.append(time.monotonic())

        r = self.run_worker(self.srv.url("/big.wasc"), on_line=on_line)
        self.assertEqual((r.state, r.rc), ("cancelled", 3), r)
        self.assertLess(time.monotonic() - sent[0], 1.0)
        self.assertGreater(os.path.getsize(self.part()), 300_000)
        self.assertEqual(os.path.getsize(self.part()), r.last["got"])
        self.assertTrue(os.path.exists(self.sidecar()))
        self.assertFalse(os.path.exists(self.dest()))
        r = self.retry_ok("/big.wasc", self.big)
        self.assertTrue(self.srv.requests("/big.wasc")[-1]["range"])

    def test_cancel_while_verifying(self):
        # The validator catches Exception for a hostile archive; a cancel
        # raised in the middle of it used to be caught there and come out
        # as a damaged cart: the part thrown away, the game unplayable.
        def on_line(p, msg):
            if msg["state"] == "verifying":
                threading.Timer(0.3, p.send_signal, args=(signal.SIGTERM,)).start()

        r = self.run_worker(self.srv.url("/game.wasc"), on_line=on_line, wrapper=SLOW_VALIDATE)
        self.assertEqual((r.state, r.rc), ("cancelled", 3), r)
        self.assertLess(r.took, 4)
        self.assertTrue(os.path.exists(self.part()))
        self.assertFalse(os.path.exists(self.dest()))
        self.retry_ok("/game.wasc", self.small)

    def test_cancel_while_connecting(self):
        self.srv.script("/game.wasc", {"kind": "delay", "delay": 20})

        def on_line(p, msg):
            if msg["state"] == "connecting":
                threading.Timer(0.5, p.send_signal, args=(signal.SIGTERM,)).start()

        r = self.run_worker(self.srv.url("/game.wasc"), stall=30, on_line=on_line)
        self.assertEqual(r.state, "cancelled", r)
        self.assertLess(r.took, 3)


class ZzCoverage(FetchBase):
    @unittest.skipUnless(FULL, "only in the full test container")
    def test_zz_every_error_kind_was_produced(self):
        # The loader sorts classes by name, so this runs after the others.
        missing = set(fetch.RETRYABLE) - FetchBase.kinds_seen
        self.assertFalse(missing, f"kinds no test produced: {sorted(missing)}")


if __name__ == "__main__":
    unittest.main()
