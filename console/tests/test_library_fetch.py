#!/usr/bin/env python3
"""The fetch worker against the fault server: every error kind, progress,
cancel, resume, the size cap, a full disk and a zip bomb; the caps it's
given, and how far verifying has got; the install, a tree unpacked beside
its installed.json, and a worker killed at each step of it; a big cart
checked from its server before its body (the precheck), and verifying
slowed while a game is in front.

  python3 tests/test_library_fetch.py -v        (from console/; stdlib only)

Some cases need the container that tests/run-library-tests.sh sets up and
are skipped without it:
  COUCHMIX_TEST_DNS=1       the fake DNS server answers for this machine
                            (host_not_found, offline lookups, a hung lookup)
  COUCHMIX_TEST_NONET=1     no network but loopback (offline by route)
  COUCHMIX_TEST_SMALLFS=DIR a small tmpfs, for a disk that really fills up
"""

import argparse
import errno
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
import stat
import time
import unittest
import zipfile

from test_library_kit import (DEFAULT_MANIFEST, PNG, CONSOLE, MiB, big_zip, bomb_cart, cart, elf)

from fault_server import FaultServer
from library import fetch, urls, validate

WORKER = os.path.join(CONSOLE, "library", "fetch.py")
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
sys.path.insert(0, {CONSOLE!r})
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
# The worker dies at each step of its install: part way through unpacking
# (its first batch of syncs), right after it renames root.part to root, and
# right after its installed.json lands.
DIES_UNPACKING = f"""
import os, sys
sys.path.insert(0, {CONSOLE!r})
from library import validate
validate._fsync_path = lambda path: os._exit(9)
""" + _RUN_WORKER
DIES_AFTER_THE_RENAME = """
import os
real = os.rename
def rename(src, dst):
    real(src, dst)
    if dst.endswith("/root"):
        os._exit(9)
os.rename = rename
""" + _RUN_WORKER
DIES_AFTER_INSTALLED_JSON = """
import os
real = os.replace
def replace(src, dst):
    real(src, dst)
    if dst.endswith("installed.json"):
        os._exit(9)
os.replace = replace
""" + _RUN_WORKER
# Unpacking that stops for 5 s at its first sync, so a SIGTERM lands in it.
SLOW_UNPACKING = f"""
import sys, time
sys.path.insert(0, {CONSOLE!r})
from library import validate
real = validate._fsync_path
def slow(path):
    time.sleep(5)
    return real(path)
validate._fsync_path = slow
""" + _RUN_WORKER


def blob(size, seed=b"a"):
    """size bytes that don't compress, the same for the same seed."""
    rnd = hashlib.sha256(seed).digest()
    out = bytearray()
    while len(out) < size:
        rnd = hashlib.sha256(rnd).digest()
        out += rnd * 64
    return bytes(out[:size])


def big_cart(size, seed=b"a", program=None):
    """A valid cart about `size` bytes long."""
    return cart(manifest={**DEFAULT_MANIFEST, "name": f"Big {seed.decode()}"}, program=program,
                files=[("payload/blob.bin", blob(size, seed))], compression=zipfile.ZIP_STORED)


def tree_cart():
    """A cart with a bit of everything a tree has."""
    return cart(manifest={**DEFAULT_MANIFEST, "name": "Tree", "cover": "cover.png"},
                files=[("cover.png", PNG), ("payload/", b""), ("payload/levels/1.dat", b"level one"),
                       ("payload/audio.wav", b"sample", 0o100755), ("empty/", b"")])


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
        cls.other = cart(manifest={**DEFAULT_MANIFEST, "name": "Other"})
        cls.srv.put("/game.cmx", cls.small)
        cls.srv.put("/big.cmx", cls.big)
        cls.srv.put("/other.cmx", cls.other)
        cls.srv.put("/bomb.cmx", bomb_cart(300 * MiB))
        cls.srv.put("/bare", b"\x7fELF" + bytes(64))
        cls.srv.put("/random.bin", os.urandom(5000))
        cls.srv.put("/tiny.bin", b"PK")


    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="m3lib-fetch-")
        self.lib = os.path.join(self.tmp, "library")
        self.dl = os.path.join(self.tmp, "downloads")
        os.makedirs(self.lib)
        self.srv.clear()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def game(self, url):
        url = urls.normalize(url)
        gid = urls.game_id(url)
        os.makedirs(os.path.join(self.lib, gid), exist_ok=True)
        return url, gid

    def run_worker(self, url, stall=2.0, reserve=0, extra=(), on_line=None, timeout=60, downloads=None,
                   wrapper=None, allow_private=True):
        url, gid = self.game(url)
        self.gid = gid
        start = [sys.executable, "-c", wrapper] if wrapper else [sys.executable, WORKER]
        cmd = [*start, "--url", url, "--id", gid, "--library", self.lib,
               "--downloads", downloads or self.dl, "--stall", str(stall), "--reserve", str(reserve),
               *(("--allow-private",) if allow_private else ()), *extra]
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

    def game_dir(self):
        return os.path.join(self.lib, self.gid)

    def root(self):
        return os.path.join(self.game_dir(), "root")

    def installed(self):
        with open(os.path.join(self.game_dir(), "installed.json")) as f:
            return json.load(f)

    def assertTree(self, data):
        """root/ holds the cart's tree, every file as it was."""
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for i in z.infolist():
                path = os.path.join(self.root(), *i.filename.rstrip("/").split("/"))
                if i.is_dir():
                    self.assertTrue(os.path.isdir(path), i.filename)
                    continue
                with open(path, "rb") as f:
                    self.assertEqual(f.read(), z.read(i), i.filename)

    def assertInstalled(self, r, data):
        self.assertEqual(r.state, "installed", r)
        self.assertEqual(r.rc, 0)
        sha = hashlib.sha256(data).hexdigest()
        self.assertEqual((r.last["sha256"], r.last["size"]), (sha, len(data)))
        self.assertTrue(r.last["validation"]["ok"])
        self.assertTree(data)
        # What the tree is: the archive's identity and its validation, for
        # a supervisor that adopts the install after a crash.
        inst = self.installed()
        self.assertEqual((inst["size"], inst["sha256"]), (len(data), sha))
        self.assertEqual(inst["validation"], r.last["validation"])
        self.assertEqual(inst["etag"], r.last["etag"])
        self.assertEqual(sorted(os.listdir(self.game_dir())), ["installed.json", "root"])
        # The archive and its sidecar go once installed.json is down.
        self.assertFalse(os.path.exists(self.part()))
        self.assertFalse(os.path.exists(self.sidecar()))

    def assertFailed(self, r, kind, state="failed"):
        self.assertEqual((r.state, r.kind), (state, kind), r)
        self.assertEqual(r.error["retryable"], fetch.RETRYABLE[kind])
        self.assertTrue(r.error["detail"])
        self.assertEqual(r.rc, fetch.EXIT[state])
        self.assertFalse(os.path.lexists(self.root()))
        self.assertFalse(os.path.lexists(self.root() + ".part"))

    def retry_ok(self, path, data):
        """Once the fault is gone, the same download succeeds."""
        self.srv.clear()
        r = self.run_worker(self.srv.url(path))
        self.assertInstalled(r, data)
        return r


class Success(FetchBase):
    def test_installs(self):
        r = self.run_worker(self.srv.url("/game.cmx"))
        self.assertInstalled(r, self.small)
        self.assertEqual(r.states()[0], "connecting")
        self.assertIn("downloading", r.states())
        self.assertEqual(r.states()[-2:], ["verifying", "installed"])
        self.assertEqual(r.last["etag"], self.srv.files["/game.cmx"]["etag"])
        self.assertEqual(r.last["final_url"], urls.normalize(self.srv.url("/game.cmx")))
        req = self.srv.requests("/game.cmx")[0]
        self.assertIsNone(req["range"])
        self.assertEqual(self.installed()["url"], urls.normalize(self.srv.url("/game.cmx")))

    def test_a_tree(self):
        data = tree_cart()
        self.srv.put("/tree.cmx", data)
        r = self.run_worker(self.srv.url("/tree.cmx"))
        self.assertInstalled(r, data)
        v = r.last["validation"]
        self.assertEqual((v["meta"]["name"], v["meta"]["cover"], v["program"]["path"]),
                         ("Tree", "cover.png", "bin/game"))
        modes = {rel: stat.S_IMODE(os.stat(os.path.join(self.root(), rel)).st_mode)
                 for rel in ("bin/game", "payload/audio.wav", "cover.png", "payload", "empty", ".")}
        self.assertEqual(modes, {"bin/game": 0o755, "payload/audio.wav": 0o755, "cover.png": 0o644,
                                 "payload": 0o755, "empty": 0o755, ".": 0o755})

    def test_progress_is_throttled(self):
        self.srv.always("/big.cmx", {"rate": 2 * MiB})
        r = self.run_worker(self.srv.url("/big.cmx"))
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
        self.srv.script("/game.cmx", {"kind": "chunked"})
        self.assertInstalled(self.run_worker(self.srv.url("/game.cmx")), self.small)

    def test_redirect_chain_of_5(self):
        self.srv.script("/game.cmx", {"kind": "redirect_chain", "hops": 5})
        r = self.run_worker(self.srv.url("/game.cmx"))
        self.assertInstalled(r, self.small)
        self.assertEqual(len(r.last["redirects"]), 5)

    def test_redirect_to_another_host_keeps_identity(self):
        # 127.0.0.1 -> cdn.example.com: the game is still the URL that was typed.
        cdn_wrapper = """
import socket
real = socket.getaddrinfo
def fake(host, port, *a, **kw):
    if host == "cdn.example.com":
        return real("127.0.0.1", port, *a, **kw)
    return real(host, port, *a, **kw)
socket.getaddrinfo = fake
""" + _RUN_WORKER
        self.srv.script("/game.cmx", {"kind": "redirect", "to": self.srv.url("/other.cmx", host="cdn.example.com")})
        r = self.run_worker(self.srv.url("/game.cmx"), wrapper=cdn_wrapper)
        self.assertInstalled(r, self.other)
        self.assertIn("cdn.example.com", r.last["final_url"])

    def test_redirect_with_an_endless_body(self):
        # urllib reads a redirect's body to its end before following it;
        # this one has none, so that would never finish (or fill memory).
        self.srv.script("/game.cmx", {"kind": "redirect_body", "to": "/other.cmx"})
        r = self.run_worker(self.srv.url("/game.cmx"), stall=3)
        self.assertInstalled(r, self.other)
        self.assertLess(r.took, 3)

    def test_insecure_when_any_hop_is_http(self):
        self.assertTrue(self.run_worker(self.srv.url("/game.cmx")).last["insecure"])
        a = argparse.Namespace(url="https://example.com/g.cmx", id="x", library="/l", downloads="/d")
        fx = fetch.Fetch(a)
        self.assertFalse(fx.insecure())
        fx.hops.append("https://cdn.example.com/g.cmx")
        self.assertFalse(fx.insecure())
        fx.hops.append("http://mirror.example.com/g.cmx")
        self.assertTrue(fx.insecure())

    def test_syncs_as_it_writes(self):
        # On the Pi's SD card, a save's fsync waits for every dirty page of
        # a download: the worker pushes its writes out every 4 MiB.
        data = big_cart(9 * MiB, seed=b"sync")
        self.srv.put("/sync.cmx", data)
        r = self.run_worker(self.srv.url("/sync.cmx"), wrapper=COUNT_SYNCS)
        self.assertInstalled(r, data)
        syncs = int(re.search(r"syncs (\d+)", r.stderr).group(1))
        self.assertGreaterEqual(syncs, len(data) // fetch.SYNC_EVERY)


class HttpErrors(FetchBase):
    def test_not_found(self):
        for code in (404, 410):
            self.srv.script("/game.cmx", {"kind": "status", "code": code})
            self.assertFailed(self.run_worker(self.srv.url("/game.cmx")), "not_found")
        self.assertFailed(self.run_worker(self.srv.url("/nothing-here.cmx")), "not_found")
        self.retry_ok("/game.cmx", self.small)

    def test_access_denied(self):
        self.assertFailed(self.run_worker(self.srv.url("/game.cmx"), allow_private=False), "access_denied")
        for code in (401, 403):
            self.srv.script("/game.cmx", {"kind": "status", "code": code})
            self.assertFailed(self.run_worker(self.srv.url("/game.cmx")), "access_denied")
        self.retry_ok("/game.cmx", self.small)

    def test_server_errors(self):
        for code in (500, 502, 503):
            self.srv.script("/game.cmx", {"kind": "status", "code": code})
            self.assertFailed(self.run_worker(self.srv.url("/game.cmx")), "publisher_unavailable")
        self.retry_ok("/game.cmx", self.small)

    def test_rate_limited_with_retry_after(self):
        self.srv.script("/game.cmx", {"kind": "status", "code": 429, "retry_after": 30})
        r = self.run_worker(self.srv.url("/game.cmx"))
        self.assertFailed(r, "publisher_unavailable")
        self.assertEqual(r.error["retry_after"], 30)
        self.srv.script("/game.cmx", {"kind": "status", "code": 503, "retry_after": 5})
        self.assertEqual(self.run_worker(self.srv.url("/game.cmx")).error["retry_after"], 5)
        self.retry_ok("/game.cmx", self.small)

    def test_connection_dropped(self):
        self.srv.script("/game.cmx", {"kind": "drop"})
        self.assertFailed(self.run_worker(self.srv.url("/game.cmx")), "publisher_unavailable")
        self.retry_ok("/game.cmx", self.small)

    def test_connection_refused(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        self.assertFailed(self.run_worker(f"http://127.0.0.1:{port}/game.cmx"), "publisher_unavailable")

    def test_slow_to_answer(self):
        self.srv.script("/game.cmx", {"kind": "delay", "delay": 10})
        r = self.run_worker(self.srv.url("/game.cmx"), stall=1.5)
        self.assertFailed(r, "publisher_unavailable")
        self.assertLess(r.took, 6)
        self.retry_ok("/game.cmx", self.small)

    def test_a_delay_under_the_deadline_is_fine(self):
        self.srv.script("/game.cmx", {"kind": "delay", "delay": 1})
        self.assertInstalled(self.run_worker(self.srv.url("/game.cmx"), stall=3), self.small)


class Redirects(FetchBase):
    def test_too_many(self):
        self.srv.script("/game.cmx", {"kind": "redirect_chain", "hops": 6})
        r = self.run_worker(self.srv.url("/game.cmx"))
        self.assertFailed(r, "too_many_redirects")
        self.assertIn("more than 5", r.error["detail"])
        self.retry_ok("/game.cmx", self.small)

    def test_loop(self):
        self.srv.always("/game.cmx", {"kind": "redirect_loop"})
        self.assertFailed(self.run_worker(self.srv.url("/game.cmx")), "too_many_redirects")
        self.assertLessEqual(len(self.srv.requests("/game.cmx")), 6)

    def test_to_ftp_or_file(self):
        self.srv.script("/game.cmx", {"kind": "redirect_ftp"})
        r = self.run_worker(self.srv.url("/game.cmx"))
        self.assertFailed(r, "too_many_redirects")
        self.assertIn("ftp", r.error["detail"])
        self.srv.script("/game.cmx", {"kind": "redirect", "to": "file:///etc/passwd"})
        self.assertFailed(self.run_worker(self.srv.url("/game.cmx")), "too_many_redirects")
        self.srv.script("/game.cmx", {"kind": "redirect", "to": "data:text/plain,hi"})
        self.assertFailed(self.run_worker(self.srv.url("/game.cmx")), "too_many_redirects")

    def test_redirect_to_a_dead_host(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        self.srv.script("/game.cmx", {"kind": "redirect", "to": f"http://127.0.0.1:{port}/x.cmx"})
        self.assertFailed(self.run_worker(self.srv.url("/game.cmx")), "publisher_unavailable")


class NotACart(FetchBase):
    def test_web_page(self):
        self.srv.script("/game.cmx", {"kind": "html"})
        r = self.run_worker(self.srv.url("/game.cmx"))
        self.assertFailed(r, "not_a_cart")
        self.assertIn("web page", r.error["detail"])
        self.assertFalse(os.path.exists(self.part()))
        self.retry_ok("/game.cmx", self.small)

    def test_html_without_content_type(self):
        self.srv.script("/game.cmx", {"kind": "html"})
        self.srv.files["/page"] = {"data": b"\n  <html>hi</html>", "etag": None, "last_modified": None}
        r = self.run_worker(self.srv.url("/page"))
        self.assertFailed(r, "not_a_cart")
        self.assertIn("web page", r.error["detail"])

    def test_other_bytes(self):
        self.assertFailed(self.run_worker(self.srv.url("/random.bin")), "not_a_cart")
        r = self.run_worker(self.srv.url("/bare"))
        self.assertFailed(r, "not_a_cart")
        self.assertIn("a program on its own", r.error["detail"])
        self.assertFailed(self.run_worker(self.srv.url("/tiny.bin")), "not_a_cart")

    def test_fails_fast(self):
        # A 4 MiB web page at 1 MiB/s: given up on at the first chunk.
        self.srv.put("/big.html", b"<html>" + b"x" * (4 * MiB))
        self.srv.always("/big.html", {"rate": MiB, "content_type": "text/html"})
        r = self.run_worker(self.srv.url("/big.html"))
        self.assertFailed(r, "not_a_cart")
        self.assertLess(r.took, 2)


class Invalid(FetchBase):

    def test_the_cart_rules(self):
        for data, reason in (
                             (cart(manifest={**DEFAULT_MANIFEST, "runtime": "couchmix-2"}), "runtime_unsupported"),
                             (cart(files=[("payload/l", b"/etc/passwd", stat.S_IFLNK | 0o777)]), "bad_tree")):
            self.srv.put("/rule.cmx", data)
            r = self.run_worker(self.srv.url("/rule.cmx"))
            self.assertFailed(r, "invalid_cart")
            self.assertEqual(r.error["reason"], reason)
            self.assertEqual(os.listdir(self.game_dir()), [])


    def test_content_length_too_small(self):
        # The server says fewer bytes than it sends: we get a cut-off zip,
        # which validation refuses. Nothing at the HTTP level can tell.
        self.srv.script("/game.cmx", {"kind": "wrong_length", "delta": -100})
        r = self.run_worker(self.srv.url("/game.cmx"))
        self.assertFailed(r, "invalid_cart")
        self.retry_ok("/game.cmx", self.small)


class TooLarge(FetchBase):
    def test_content_length_over_cap(self):
        r = self.run_worker(self.srv.url("/big.cmx"), extra=["--max-bytes", str(MiB)])
        self.assertFailed(r, "too_large")
        self.assertEqual(r.last["got"], 0)
        self.assertFalse(os.path.exists(self.part()))

    def test_chunked_over_cap(self):
        self.srv.script("/big.cmx", {"kind": "chunked"})
        r = self.run_worker(self.srv.url("/big.cmx"), extra=["--max-bytes", str(MiB)])
        self.assertFailed(r, "too_large")
        self.assertLessEqual(r.last["got"], MiB)
        self.assertFalse(os.path.exists(self.part()))


class Caps(FetchBase):
    def test_the_caps_given_are_the_validators(self):
        # The supervisor's caps reach the check after the download: with
        # only the defaults there, a cart its --max-cart-bytes allowed was
        # downloaded whole and then refused.
        data = cart(files=[("payload/a.bin", os.urandom(4096))], compression=zipfile.ZIP_STORED)
        self.srv.put("/caps.cmx", data)
        r = self.run_worker(self.srv.url("/caps.cmx"), extra=["--caps", json.dumps({"entry_bytes": 1000})])
        self.assertFailed(r, "invalid_cart")
        self.assertEqual(r.error["reason"], "file_too_large")
        self.assertIn("the limit is 1000 bytes", r.error["detail"])
        self.assertFalse(os.path.exists(self.part()))
        caps = {"entry_bytes": 8192, "cart_bytes": len(data)}
        r = self.run_worker(self.srv.url("/caps.cmx"), extra=["--caps", json.dumps(caps)])
        self.assertInstalled(r, data)
        self.assertEqual(r.last["validation"]["unpacked_total"],
                         4096 + len(elf()) + len(json.dumps(DEFAULT_MANIFEST)))

    def test_max_bytes_is_the_downloads_and_the_validators(self):
        r = self.run_worker(self.srv.url("/big.cmx"), extra=["--caps", json.dumps({"cart_bytes": MiB})])
        self.assertFailed(r, "too_large")
        self.assertEqual(r.error["detail"], f"the cartridge is {validate.mib(len(self.big))}; the limit is 1 MiB")
        r = self.run_worker(self.srv.url("/big.cmx"), extra=["--caps", json.dumps({"cart_bytes": MiB}),
                                                              "--max-bytes", str(len(self.big))])
        self.assertInstalled(r, self.big)


class Verifying(FetchBase):
    def test_says_how_far_it_has_got(self):
        r = self.run_worker(self.srv.url("/big.cmx"), extra=["--progress-every", "0"])
        self.assertInstalled(r, self.big)
        lines = [ln for ln in r.lines if ln["state"] == "verifying"]
        self.assertGreater(len(lines), 3)
        # The check, then the unpacking, as a second pass of the archive.
        self.assertEqual((lines[0]["checked"], lines[-1]["checked"]), (0, 2 * len(self.big)))
        self.assertTrue(all(ln["to_check"] == 2 * len(self.big) for ln in lines))
        self.assertTrue(any(len(self.big) < ln["checked"] < 2 * len(self.big) for ln in lines), "unpacking")
        self.assertEqual([ln["checked"] for ln in lines], sorted(ln["checked"] for ln in lines))
        self.assertTrue(all((ln["got"], ln["total"]) == (len(self.big),) * 2 for ln in lines))

    def test_a_resume_is_hashed_while_verifying(self):
        # Hashing the part before asking for the rest stalled the download
        # (no progress, "connecting"): past ~2.7 GiB on the Pi it outlasted
        # the deadline, and every retry did the same. Now the whole file is
        # hashed at verify, where the deadline doesn't apply, and said.
        self.srv.script("/big.cmx", {"kind": "short", "after": 3_000_000})
        r = self.run_worker(self.srv.url("/big.cmx"))
        self.assertEqual(r.kind, "interrupted")
        r = self.run_worker(self.srv.url("/big.cmx"), stall=1.0, wrapper=SLOW_HASH)
        self.assertInstalled(r, self.big)
        self.assertGreater(r.took, 2.0)
        self.assertEqual(self.srv.requests("/big.cmx")[-1]["range"], "bytes=3000000-")
        lines = [ln for ln in r.lines if ln["state"] == "verifying"]
        self.assertEqual(lines[-1]["checked"], lines[-1]["to_check"])
        self.assertEqual(lines[-1]["to_check"], 3 * len(self.big), "a pass to hash it, the check, the unpacking")

    def test_paced_while_a_game_is_in_front(self):
        # At the card's full speed the check made a game's own small reads
        # ~6x slower on the Pi, enough for a level's assets to miss the
        # heartbeat. While the supervisor's flag is there, at --slow-rate.
        flag = os.path.join(self.tmp, "game-front")
        open(flag, "w").close()
        slow = ["--front-flag", flag, "--slow-rate", str(MiB)]
        t = {}

        def on_line(p, msg):
            if msg["state"] == "verifying":
                t.setdefault("start", time.monotonic())

        r = self.run_worker(self.srv.url("/big.cmx"), extra=slow, on_line=on_line)
        self.assertInstalled(r, self.big)
        took = time.monotonic() - t["start"]
        self.assertGreater(took, 6.0, "4 MiB checked and 4 MiB unpacked at 1 MiB/s")
        # The game goes: full speed from the next look at the flag.
        shutil.rmtree(os.path.join(self.lib, self.gid))
        t.clear()

        def gone(p, msg):
            if msg["state"] == "verifying" and "start" not in t:
                t["start"] = time.monotonic()
                threading.Timer(0.5, os.unlink, args=(flag,)).start()

        r = self.run_worker(self.srv.url("/big.cmx"), extra=["--front-flag", flag, "--slow-rate", str(MiB // 4)],
                            on_line=gone)
        self.assertInstalled(r, self.big)
        self.assertLess(time.monotonic() - t["start"], 2.5, "16 s at the slow rate")


class Install(FetchBase):
    """The install's steps, each durable before the next: unpack to
    root.part, rename it to root, write installed.json, delete the archive.
    A worker killed at any of them leaves what the next one, or the
    supervisor (test_library_store), puts right."""

    def test_killed_while_unpacking(self):
        r = self.run_worker(self.srv.url("/big.cmx"), wrapper=DIES_UNPACKING)
        self.assertEqual(r.rc, 9)
        self.assertTrue(os.path.isdir(self.root() + ".part"))
        self.assertFalse(os.path.lexists(self.root()))
        self.assertEqual(os.path.getsize(self.part()), len(self.big), "the whole part, kept")
        # The next worker takes the half tree away and installs from the
        # part it has, without downloading it again.
        r = self.run_worker(self.srv.url("/big.cmx"))
        self.assertInstalled(r, self.big)
        self.assertEqual(self.srv.requests("/big.cmx")[-1]["range"], f"bytes={len(self.big)}-")

    def test_killed_after_the_rename(self):
        # root, but no installed.json: half an install, not an install.
        r = self.run_worker(self.srv.url("/big.cmx"), wrapper=DIES_AFTER_THE_RENAME)
        self.assertEqual(r.rc, 9)
        self.assertTrue(os.path.isdir(self.root()))
        self.assertFalse(os.path.exists(os.path.join(self.game_dir(), "installed.json")))
        r = self.run_worker(self.srv.url("/big.cmx"))
        self.assertInstalled(r, self.big)

    def test_killed_after_installed_json(self):
        # An install: the supervisor adopts it from installed.json, and
        # deletes the archive the worker didn't get to.
        r = self.run_worker(self.srv.url("/big.cmx"), wrapper=DIES_AFTER_INSTALLED_JSON)
        self.assertEqual(r.rc, 9)
        self.assertTree(self.big)
        inst = self.installed()
        self.assertEqual((inst["size"], inst["sha256"]), (len(self.big), hashlib.sha256(self.big).hexdigest()))
        self.assertTrue(inst["validation"]["ok"])
        self.assertTrue(os.path.exists(self.part()))
        # A worker started anyway is turned away rather than unpack over it.
        r = self.run_worker(self.srv.url("/big.cmx"))
        self.assertEqual((r.state, r.kind), ("interrupted", "interrupted"), r)
        self.assertIn("installed already", r.error["detail"])
        self.assertTree(self.big)

    def test_temp_files_from_a_killed_worker(self):
        url, gid = self.game(self.srv.url("/game.cmx"))
        self.gid = gid
        os.makedirs(os.path.join(self.root() + ".part", "payload"))
        with open(os.path.join(self.game_dir(), "installed.json.tmp-99"), "w") as f:
            f.write("{")
        self.assertInstalled(self.run_worker(url), self.small)

    @unittest.skipUnless(SMALLFS, "needs a small tmpfs (COUCHMIX_TEST_SMALLFS)")
    def test_no_room_to_unpack(self):
        # 20 MiB of zeros in a cart of a few KB: the download fits and the
        # tree doesn't. The part is kept, to install from once there's room.
        d = tempfile.mkdtemp(dir=SMALLFS)
        self.addCleanup(shutil.rmtree, d, True)
        self.lib, self.dl = os.path.join(d, "library"), os.path.join(d, "downloads")
        os.makedirs(self.lib)
        data = cart(files=[("payload/a.bin", bytes(10 * MiB)), ("payload/b.bin", bytes(10 * MiB))])
        self.assertLess(len(data), 100_000)
        self.srv.put("/zeros.cmx", data)
        r = self.run_worker(self.srv.url("/zeros.cmx"))
        self.assertFailed(r, "no_space")
        # Its bytes, and a block for each of its 4 files.
        unpacked = 20 * MiB + len(elf()) + len(json.dumps(DEFAULT_MANIFEST)) + 4 * 4096
        self.assertEqual(r.error["need"], unpacked)
        self.assertIn("unpacks to 20 MiB", r.error["detail"])
        self.assertEqual(os.path.getsize(self.part()), len(data))
        self.assertTrue(os.path.exists(self.sidecar()))
        self.assertEqual(os.listdir(self.game_dir()), [])

    @unittest.skipUnless(SMALLFS, "needs a small tmpfs (COUCHMIX_TEST_SMALLFS)")
    def test_no_room_for_many_small_files(self):
        # 5,000 files of a byte: 5 KB of data, and 20 MiB of the disk's
        # blocks. Refused before it unpacks, not once the disk is full.
        d = tempfile.mkdtemp(dir=SMALLFS)
        self.addCleanup(shutil.rmtree, d, True)
        self.lib, self.dl = os.path.join(d, "library"), os.path.join(d, "downloads")
        os.makedirs(self.lib)
        data = cart(files=[(f"payload/{i}", b"x") for i in range(5000)], compression=zipfile.ZIP_STORED)
        self.srv.put("/many.cmx", data)
        r = self.run_worker(self.srv.url("/many.cmx"))
        self.assertFailed(r, "no_space")
        unpacked = 5000 + len(elf()) + len(json.dumps(DEFAULT_MANIFEST))
        self.assertEqual(r.error["need"], unpacked + 5002 * 4096)
        self.assertIn("the game unpacks to", r.error["detail"])
        self.assertEqual(os.path.getsize(self.part()), len(data))
        self.assertEqual(os.listdir(self.game_dir()), [])


class Precheck(FetchBase):
    """A big cart is checked from its server before its body comes: the
    directory, the manifest and the program's ELF header, program headers
    and dynamic section, a few Range requests. A refusal on the cart's own
    rules comes before hours of downloading (an x86 build, a static one).
    --precheck-from 0 makes the test carts big enough."""

    PRE = ["--precheck-from", "0"]

    def newer(self, size=4 * MiB, program=None):
        return cart(manifest={**DEFAULT_MANIFEST, "runtime": "old"} if program is None else DEFAULT_MANIFEST, program=program,
                    files=[("payload/blob.bin", os.urandom(size))], compression=zipfile.ZIP_STORED)

    def ranges(self, path):
        return [q["range"] for q in self.srv.requests(path)]

    def test_refused_before_its_body(self):
        self.srv.put("/newer.cmx", self.newer())
        self.srv.always("/newer.cmx", {"rate": MiB})  # the whole of it: 4 s
        r = self.run_worker(self.srv.url("/newer.cmx"), extra=self.PRE)
        self.assertFailed(r, "invalid_cart")
        self.assertEqual(r.error["reason"], "runtime_unsupported")
        self.assertIn("built for runtime", r.error["detail"])
        self.assertEqual(r.last["validation"]["meta"]["name"], "Test Cart")
        self.assertLess(r.took, 2.0)
        self.assertNotIn("downloading", r.states())
        rs = self.ranges("/newer.cmx")
        self.assertIsNone(rs[0], "the first answer says the size and that ranges work")
        self.assertTrue(rs[1:] and all(re.fullmatch(r"bytes=\d+-\d+", x) for x in rs[1:]), rs)
        self.assertLess(len(rs), 8)
        etag = self.srv.files["/newer.cmx"]["etag"]
        self.assertTrue(all(q["if_range"] == etag for q in self.srv.requests("/newer.cmx")[1:]))
        self.assertEqual(os.listdir(self.dl) if os.path.isdir(self.dl) else [], [])
        self.assertIn("precheck: runtime_unsupported", r.stderr)

    def test_the_rules_it_refuses_for(self):
        for program, files, m, reason in (
                (None, [], {"runtime": "couchmix-2"}, "runtime_unsupported"),
                (None, [], {"exec": ["bin/other"]}, "bad_exec"),
                (None, [("../escape", b"")], {}, "bad_tree")):
            data = cart(manifest={**DEFAULT_MANIFEST, **m}, program=program,
                        files=files + [("payload/blob.bin", os.urandom(2 * MiB))], compression=zipfile.ZIP_STORED)
            self.srv.put("/rule.cmx", data)
            r = self.run_worker(self.srv.url("/rule.cmx"), extra=self.PRE)
            self.assertEqual((r.kind, r.error["reason"]), ("invalid_cart", reason))
            self.assertNotIn("downloading", r.states())
            self.assertIn(f"precheck: {reason}", r.stderr)


    def test_a_good_one_is_then_downloaded(self):
        r = self.run_worker(self.srv.url("/big.cmx"), extra=self.PRE)
        self.assertInstalled(r, self.big)
        rs = self.ranges("/big.cmx")
        self.assertIsNone(rs[0])
        self.assertIsNone(rs[-1], "then the body, asked for again")
        self.assertGreater(len(rs), 2)
        self.assertIn("precheck: ok", r.stderr)

    def test_python_zip64_offsets_pass_the_precheck(self):
        # Offsets only in their zip64 field, as Python's zipfile packs a
        # cart past 2 GiB: the precheck reads them as the runner does, and
        # the cart is downloaded and installed. A small one built that way.
        path = big_zip(os.path.join(self.tmp, "z.cmx"), [("payload/a.bin", 100)], zip64_limit=150, late=False)
        with open(path, "rb") as f:
            data = f.read()
        self.srv.put("/z64.cmx", data)
        r = self.run_worker(self.srv.url("/z64.cmx"), extra=self.PRE)
        self.assertInstalled(r, data)

    def test_damage_is_left_to_verify(self):
        # A server whose ranges and whole body differ is the one way to see
        # damage before the download: that's verify's, on the file itself.
        data = bytearray(self.big)
        cd = data.rfind(b"PK\x01\x02")
        data[cd:cd + 4] = b"PK\x09\x09"
        self.srv.put("/damaged.cmx", bytes(data))
        r = self.run_worker(self.srv.url("/damaged.cmx"), extra=self.PRE)
        self.assertEqual((r.kind, r.error["reason"]), ("invalid_cart", "zip_damaged"))
        self.assertIn("downloading", r.states())
        self.assertIn("precheck: zip_damaged", r.stderr)

    def test_without_ranges_its_all_downloaded(self):
        self.srv.put("/newer.cmx", self.newer(MiB))
        self.srv.always("/newer.cmx", {"no_range": True})
        r = self.run_worker(self.srv.url("/newer.cmx"), extra=self.PRE)
        self.assertEqual((r.kind, r.error["reason"]), ("invalid_cart", "runtime_unsupported"))
        self.assertIn("downloading", r.states())
        self.assertEqual(self.ranges("/newer.cmx"), [None])

    def test_a_range_answered_wrongly_skips_it(self):
        # The second request (the precheck's first range) is answered with
        # the whole file, as a server that ignores Range would: skipped,
        # and the cart downloaded and checked as before.
        self.srv.put("/newer.cmx", self.newer(MiB))
        self.srv.script("/newer.cmx", {}, {"no_range": True})
        r = self.run_worker(self.srv.url("/newer.cmx"), extra=self.PRE)
        self.assertEqual((r.kind, r.error["reason"]), ("invalid_cart", "runtime_unsupported"))
        self.assertIn("downloading", r.states())
        self.assertIn("precheck skipped", r.stderr)


    def test_small_carts_arent_prechecked(self):
        self.assertEqual(fetch.PRECHECK_FROM, 32 * MiB)
        self.srv.put("/newer.cmx", self.newer(MiB))
        r = self.run_worker(self.srv.url("/newer.cmx"))
        self.assertEqual(r.error["reason"], "runtime_unsupported")
        self.assertEqual(self.ranges("/newer.cmx"), [None])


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
        free = fetch.free_bytes(self.tmp)
        r = self.run_worker(self.srv.url("/game.cmx"), reserve=free + 100 * MiB)
        self.assertFailed(r, "no_space")
        self.assertEqual(r.last["got"], 0)
        self.assertEqual(self.srv.requests("/game.cmx"), [])

    def test_size_plus_reserve_checked_once_known(self):
        dl = self.quiet_disk()
        free = fetch.free_bytes(dl if os.path.isdir(dl) else self.tmp)
        # Room for the reserve but not the cart on top of it.
        r = self.run_worker(self.srv.url("/big.cmx"), reserve=free - 2 * MiB, downloads=dl)
        self.assertFailed(r, "no_space")
        self.assertEqual(r.last["got"], 0)
        self.assertEqual(len(self.srv.requests("/big.cmx")), 1)
        # What the launcher says: what it needs, and what's free.
        self.assertEqual(r.error["need"], len(self.big) + free - 2 * MiB)
        self.assertLess(abs(r.error["free"] - free), 64 * MiB)

    def test_a_resume_that_doesnt_fit_keeps_its_part(self):
        # Making room and resuming is cheaper than starting over.
        dl = self.quiet_disk()
        self.srv.script("/big.cmx", {"kind": "short", "after": 1_000_000})
        self.run_worker(self.srv.url("/big.cmx"), downloads=dl)
        free = fetch.free_bytes(dl)
        r = self.run_worker(self.srv.url("/big.cmx"), reserve=free - MiB, downloads=dl)
        self.assertFailed(r, "no_space")
        self.assertEqual(r.error["need"], len(self.big) - 1_000_000 + free - MiB)
        self.assertEqual(os.path.getsize(self.part()), 1_000_000)
        self.assertTrue(os.path.exists(self.sidecar()))
        r = self.run_worker(self.srv.url("/big.cmx"), downloads=dl)
        self.assertInstalled(r, self.big)
        self.assertEqual(self.srv.requests("/big.cmx")[-1]["range"], "bytes=1000000-")

    @unittest.skipUnless(SMALLFS, "needs a small tmpfs (COUCHMIX_TEST_SMALLFS)")
    def test_disk_fills_up(self):
        dl = tempfile.mkdtemp(dir=SMALLFS)
        try:
            free = fetch.free_bytes(dl)
            data = big_cart(free + 2 * MiB, seed=b"full")
            self.srv.put("/huge.cmx", data)
            # No Content-Length, no reserve: only the write can find out.
            self.srv.script("/huge.cmx", {"kind": "chunked"})
            r = self.run_worker(self.srv.url("/huge.cmx"), downloads=dl)
            self.assertFailed(r, "no_space")
            self.assertGreater(r.last["got"], 0)
            self.assertEqual(os.listdir(dl), [], "the part is removed to give the space back")
        finally:
            shutil.rmtree(dl, ignore_errors=True)


@unittest.skipUnless(DNS, "needs the fake DNS server (COUCHMIX_TEST_DNS=1)")
class Dns(FetchBase):
    def test_host_not_found(self):
        r = self.run_worker("https://no-such-host.invalid/game.cmx")
        self.assertFailed(r, "host_not_found")
        self.assertIn("no-such-host.invalid", r.error["detail"])

    def test_resolver_failing_is_offline(self):
        self.assertFailed(self.run_worker("https://example.com/game.cmx"), "offline")

    def test_hung_lookup_hits_the_deadline(self):
        r = self.run_worker("https://stall.example.test/game.cmx", stall=1.5)
        self.assertFailed(r, "offline")
        self.assertLess(r.took, 6)

    def test_host_by_name(self):
        r = self.run_worker(self.srv.url("/game.cmx", host="carts.test"))
        self.assertInstalled(r, self.small)


class Tls(FetchBase):
    def test_tls_to_a_plain_http_server(self):
        url = self.srv.url("/game.cmx").replace("http://", "https://")
        self.assertFailed(self.run_worker(url), "secure_connection_failed")

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl to make a certificate")
    def test_self_signed_certificate(self):
        key, crt = os.path.join(self.tmp, "k.pem"), os.path.join(self.tmp, "c.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key,
                        "-out", crt, "-days", "2", "-subj", "/CN=127.0.0.1"],
                       check=True, capture_output=True)
        tls = FaultServer(certfile=crt, keyfile=key).start()
        try:
            tls.put("/game.cmx", self.small)
            r = self.run_worker(tls.url("/game.cmx"))
            self.assertFailed(r, "secure_connection_failed")
            self.assertIn("certificate", r.error["detail"])
        finally:
            tls.stop()


@unittest.skipUnless(NONET, "needs a machine with no network route (COUCHMIX_TEST_NONET=1)")
class Offline(FetchBase):
    def test_no_route(self):
        self.assertFailed(self.run_worker("http://192.0.2.1/game.cmx"), "offline")


class Interrupted(FetchBase):
    def test_short_body_then_resume(self):
        self.srv.script("/big.cmx", {"kind": "short", "after": 1_000_000})
        r = self.run_worker(self.srv.url("/big.cmx"))
        self.assertFailed(r, "interrupted", state="interrupted")
        self.assertEqual(r.last["got"], 1_000_000)
        self.assertEqual(os.path.getsize(self.part()), 1_000_000)
        with open(self.sidecar()) as f:
            sc = json.load(f)
        self.assertEqual(sc["total"], len(self.big))
        r = self.retry_ok("/big.cmx", self.big)
        req = self.srv.requests("/big.cmx")[-1]
        self.assertEqual(req["range"], "bytes=1000000-")
        self.assertEqual(req["if_range"], self.srv.files["/big.cmx"]["etag"])
        first = [ln for ln in r.lines if ln["state"] == "downloading"][0]
        self.assertGreaterEqual(first["got"], 1_000_000)

    def test_stall_mid_body(self):
        self.srv.script("/big.cmx", {"kind": "stall", "after": 500_000, "seconds": 60})
        r = self.run_worker(self.srv.url("/big.cmx"), stall=1.5)
        self.assertFailed(r, "interrupted", state="interrupted")
        self.assertLess(r.took, 6)
        self.assertEqual(os.path.getsize(self.part()), 500_000)
        self.retry_ok("/big.cmx", self.big)

    def test_content_length_too_big(self):
        self.srv.script("/game.cmx", {"kind": "wrong_length", "delta": 100})
        r = self.run_worker(self.srv.url("/game.cmx"))
        self.assertFailed(r, "interrupted", state="interrupted")
        # The resume asks for bytes past the real end: 416, start over.
        self.retry_ok("/game.cmx", self.small)

    def test_resume_after_the_file_changed(self):
        self.srv.put("/v.cmx", self.big)
        self.srv.script("/v.cmx", {"kind": "short", "after": 1_000_000})
        r = self.run_worker(self.srv.url("/v.cmx"))
        self.assertEqual(r.kind, "interrupted")
        self.srv.put("/v.cmx", self.big2)  # a new release: a new ETag
        r = self.run_worker(self.srv.url("/v.cmx"))
        self.assertInstalled(r, self.big2)
        reqs = self.srv.requests("/v.cmx")
        self.assertEqual(reqs[1]["range"], "bytes=1000000-")
        self.assertEqual(len(reqs), 2, "If-Range made the server send the new file whole")

    def test_resume_against_a_server_that_ignores_if_range(self):
        self.srv.put("/v.cmx", self.big)
        self.srv.script("/v.cmx", {"kind": "short", "after": 1_000_000})
        self.run_worker(self.srv.url("/v.cmx"))
        self.srv.put("/v.cmx", self.big2)
        self.srv.script("/v.cmx", {"ignore_if_range": True})
        r = self.run_worker(self.srv.url("/v.cmx"))
        # It sent the tail of the new file as a 206 with the new ETag; the
        # worker noticed and started over rather than splice two files.
        self.assertInstalled(r, self.big2)
        reqs = self.srv.requests("/v.cmx")
        self.assertEqual([q["range"] for q in reqs], [None, "bytes=1000000-", None])

    def test_resume_answer_longer_than_its_range(self):
        # A chunked 206 that runs past the Content-Range total isn't the
        # file: start over rather than install the tail end of something.
        self.srv.script("/big.cmx", {"kind": "short", "after": 1_000_000})
        self.run_worker(self.srv.url("/big.cmx"))
        self.srv.script("/big.cmx", {"kind": "chunked", "extra": 5000})
        r = self.run_worker(self.srv.url("/big.cmx"))
        self.assertInstalled(r, self.big)
        reqs = self.srv.requests("/big.cmx")
        self.assertEqual([q["range"] for q in reqs], [None, "bytes=1000000-", None])

    def test_no_validator_means_no_resume(self):
        self.srv.put("/nv.cmx", self.big, etag=None, last_modified=None)
        self.srv.script("/nv.cmx", {"kind": "short", "after": 1_000_000})
        self.run_worker(self.srv.url("/nv.cmx"))
        r = self.run_worker(self.srv.url("/nv.cmx"))
        self.assertInstalled(r, self.big)
        self.assertIsNone(self.srv.requests("/nv.cmx")[-1]["range"])

    def test_weak_etag_falls_back_to_last_modified(self):
        self.srv.put("/w.cmx", self.big, etag='W/"weak"')
        self.srv.script("/w.cmx", {"kind": "short", "after": 1_000_000})
        self.run_worker(self.srv.url("/w.cmx"))
        r = self.run_worker(self.srv.url("/w.cmx"))
        self.assertInstalled(r, self.big)
        req = self.srv.requests("/w.cmx")[-1]
        self.assertEqual(req["range"], "bytes=1000000-")
        self.assertEqual(req["if_range"], self.srv.files["/w.cmx"]["last_modified"])

    def test_server_without_range_support(self):
        self.srv.always("/big.cmx", {"no_range": True})
        self.srv.script("/big.cmx", {"kind": "short", "after": 1_000_000, "no_range": True})
        self.run_worker(self.srv.url("/big.cmx"))
        r = self.run_worker(self.srv.url("/big.cmx"))
        self.assertInstalled(r, self.big)

    def test_complete_part_is_verified_without_downloading_again(self):
        # Killed after the last byte, before the install: the part is whole.
        url, gid = self.game(self.srv.url("/big.cmx"))
        self.gid = gid
        os.makedirs(self.dl)
        with open(self.part(), "wb") as f:
            f.write(self.big)
        with open(self.sidecar(), "w") as f:
            json.dump({"url": url, "etag": self.srv.files["/big.cmx"]["etag"], "last_modified": None,
                       "total": len(self.big)}, f)
        r = self.run_worker(url)
        self.assertInstalled(r, self.big)
        self.assertEqual(self.srv.requests("/big.cmx")[-1]["range"], f"bytes={len(self.big)}-")

    def test_part_for_another_url_is_discarded(self):
        url, gid = self.game(self.srv.url("/game.cmx"))
        self.gid = gid
        os.makedirs(self.dl)
        with open(self.part(), "wb") as f:
            f.write(b"PK\x03\x04garbage")
        with open(self.sidecar(), "w") as f:
            json.dump({"url": "https://elsewhere.example/x", "etag": '"x"', "total": 99}, f)
        self.assertInstalled(self.run_worker(url), self.small)
        self.assertIsNone(self.srv.requests("/game.cmx")[-1]["range"])

    def test_one_worker_per_game(self):
        # A second worker for the same game (an orphan the supervisor
        # didn't reap) is turned away rather than write the same part.
        self.srv.always("/big.cmx", {"rate": MiB})
        url, gid = self.game(self.srv.url("/big.cmx"))
        self.gid = gid
        cmd = [sys.executable, WORKER, "--url", url, "--id", gid, "--library", self.lib, "--downloads", self.dl,
               "--reserve", "0", "--allow-private"]
        first = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        try:
            self.assertEqual(json.loads(first.stdout.readline())["state"], "connecting")
            r = self.run_worker(self.srv.url("/big.cmx"))
            self.assertEqual((r.state, r.kind), ("interrupted", "interrupted"), r)
            self.assertIn("another download", r.error["detail"])
        finally:
            first.kill()
            first.wait()
            first.stdout.close()
        self.srv.always("/big.cmx", None)
        self.retry_ok("/big.cmx", self.big)

    def test_game_removed_mid_download(self):
        url, gid = self.game(self.srv.url("/game.cmx"))
        os.rmdir(os.path.join(self.lib, gid))
        cmd = [sys.executable, WORKER, "--url", url, "--id", gid, "--library", self.lib, "--downloads", self.dl,
               "--reserve", "0", "--allow-private"]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        last = json.loads(p.stdout.splitlines()[-1])
        self.assertEqual((last["state"], last["error"]["kind"]), ("interrupted", "interrupted"))


class Cancel(FetchBase):
    def test_cancel_mid_download_keeps_the_part(self):
        # The worker leaves the part as it is, to resume from: the
        # supervisor keeps it too (Discard download deletes it).
        self.srv.always("/big.cmx", {"rate": MiB})
        sent = []

        def on_line(p, msg):
            if msg["state"] == "downloading" and msg["got"] > 300_000 and not sent:
                p.send_signal(signal.SIGTERM)
                sent.append(time.monotonic())

        r = self.run_worker(self.srv.url("/big.cmx"), on_line=on_line)
        self.assertEqual((r.state, r.rc), ("cancelled", 3), r)
        self.assertLess(time.monotonic() - sent[0], 1.0)
        self.assertGreater(os.path.getsize(self.part()), 300_000)
        self.assertEqual(os.path.getsize(self.part()), r.last["got"])
        self.assertTrue(os.path.exists(self.sidecar()))
        self.assertFalse(os.path.exists(self.root()))
        r = self.retry_ok("/big.cmx", self.big)
        self.assertTrue(self.srv.requests("/big.cmx")[-1]["range"])

    def test_cancel_while_verifying(self):
        # The validator catches Exception for a hostile archive; a cancel
        # raised in the middle of it used to be caught there and come out
        # as a damaged cart: the part thrown away, the game unplayable.
        def on_line(p, msg):
            if msg["state"] == "verifying":
                threading.Timer(0.3, p.send_signal, args=(signal.SIGTERM,)).start()

        r = self.run_worker(self.srv.url("/game.cmx"), on_line=on_line, wrapper=SLOW_VALIDATE)
        self.assertEqual((r.state, r.rc), ("cancelled", 3), r)
        self.assertLess(r.took, 4)
        self.assertTrue(os.path.exists(self.part()))
        self.assertFalse(os.path.exists(self.root()))
        self.retry_ok("/game.cmx", self.small)

    def test_cancel_while_unpacking(self):
        # Before the rename, a cancel is a cancel: the half tree goes and
        # the whole part stays, to install from.
        def on_line(p, msg):
            if msg["state"] == "verifying" and msg["checked"] >= len(self.big):
                threading.Timer(0.5, p.send_signal, args=(signal.SIGTERM,)).start()

        r = self.run_worker(self.srv.url("/big.cmx"), on_line=on_line, wrapper=SLOW_UNPACKING)
        self.assertEqual((r.state, r.rc), ("cancelled", 3), r)
        self.assertLess(r.took, 4)
        self.assertEqual(os.path.getsize(self.part()), len(self.big))
        self.assertEqual(os.listdir(self.game_dir()), [])
        self.retry_ok("/big.cmx", self.big)

    def test_cancel_while_connecting(self):
        self.srv.script("/game.cmx", {"kind": "delay", "delay": 20})

        def on_line(p, msg):
            if msg["state"] == "connecting":
                threading.Timer(0.5, p.send_signal, args=(signal.SIGTERM,)).start()

        r = self.run_worker(self.srv.url("/game.cmx"), stall=30, on_line=on_line)
        self.assertEqual(r.state, "cancelled", r)
        self.assertLess(r.took, 3)


class BundlesAndUpdates(FetchBase):
    def make_bundle(self, cart_rel, cart_bytes, *, release=1, version="1.0.0", name="Bundle Game",
                    sha=None, size=True):
        obj = {
            "couchmix_bundle": 1,
            "name": name,
            "version": version,
            "creator": "Studio",
            "description": "Bundled game.",
            "cart": {
                "url": cart_rel,
                "sha256": sha if sha is not None else hashlib.sha256(cart_bytes).hexdigest(),
            },
        }
        if release is not None:
            obj["release"] = release
        if size is True:
            obj["cart"]["size"] = len(cart_bytes)
        elif size is not None:
            obj["cart"]["size"] = size
        return json.dumps(obj).encode("utf-8")

    def test_bundle_download_and_relative_url(self):
        v1 = cart(manifest={**DEFAULT_MANIFEST, "name": "Bundled", "version": "1.0.0"})
        self.srv.put("/sub/v1.cmx", v1)
        b_raw = self.make_bundle("v1.cmx", v1, release=1, version="1.0.0")
        self.srv.put("/sub/game.json", b_raw)
        self.srv.always("/sub/game.json", {"content_type": "application/json"})

        r = self.run_worker(self.srv.url("/sub/game.json"))
        self.assertInstalled(r, v1)
        inst = self.installed()
        self.assertEqual(inst["source"], {"kind": "bundle"})
        self.assertEqual(inst["cart_url"], self.srv.url("/sub/v1.cmx"))
        self.assertEqual(inst["bundle"]["release"], 1)
        self.assertEqual(inst["bundle"]["cart_sha256"], hashlib.sha256(v1).hexdigest())

    def test_bundle_resume_and_restart_when_cart_changes(self):
        v1 = big_cart(2 * MiB, seed=b"bun1")
        v2 = big_cart(2 * MiB, seed=b"bun2")
        self.srv.put("/b1.cmx", v1)
        self.srv.put("/b2.cmx", v2)
        self.srv.put("/rel.json", self.make_bundle("b1.cmx", v1, release=1))
        self.srv.always("/rel.json", {"content_type": "application/json"})
        self.srv.script("/b1.cmx", {"kind": "short", "after": 500_000})

        r = self.run_worker(self.srv.url("/rel.json"))
        self.assertFailed(r, "interrupted", state="interrupted")
        self.assertEqual(os.path.getsize(self.part()), 500_000)
        with open(self.sidecar()) as f:
            sc = json.load(f)
        self.assertEqual(sc["cart_url"], self.srv.url("/b1.cmx"))
        self.assertEqual(sc["expected_sha256"], hashlib.sha256(v1).hexdigest())

        # Normal resume finishes v1 from offset 500_000.
        r2 = self.run_worker(self.srv.url("/rel.json"))
        self.assertInstalled(r2, v1)
        self.assertEqual(self.srv.requests("/b1.cmx")[-1]["range"], "bytes=500000-")

        # Now test paused bundle where server swaps cart -> If-Range triggers 200 & Restart re-fetches game.json.
        shutil.rmtree(self.game_dir())
        self.srv.clear()
        self.srv.put("/rel2.json", self.make_bundle("b1.cmx", v1, release=1))
        self.srv.always("/rel2.json", {"content_type": "application/json"})
        self.srv.script("/b1.cmx", {"kind": "short", "after": 400_000})
        r3 = self.run_worker(self.srv.url("/rel2.json"))
        self.assertFailed(r3, "interrupted", state="interrupted")

        # Update rel2.json -> b2.cmx and make /b1.cmx change ETag so If-Range returns 200.
        self.srv.put("/rel2.json", self.make_bundle("b2.cmx", v2, release=2))
        self.srv.put("/b1.cmx", v1 + b"", etag='"changed-etag"')
        r4 = self.run_worker(self.srv.url("/rel2.json"))
        self.assertInstalled(r4, v2)

    def test_bundle_hash_and_size_mismatch_refused(self):
        v1 = cart()
        self.srv.put("/m.cmx", v1)
        self.srv.put("/badsha.json", self.make_bundle("m.cmx", v1, sha="0" * 64))
        r = self.run_worker(self.srv.url("/badsha.json"))
        self.assertFailed(r, "invalid_cart")
        self.assertEqual(r.error["reason"], "hash_mismatch")

        self.srv.put("/badsize.json", self.make_bundle("m.cmx", v1, size=len(v1) + 50))
        r2 = self.run_worker(self.srv.url("/badsize.json"))
        self.assertFailed(r2, "invalid_cart")
        self.assertEqual(r2.error["reason"], "hash_mismatch")

    def test_bundle_cart_url_ssrf_blocked_without_allow_private(self):
        v1 = cart()
        self.srv.put("/ssrf.cmx", v1)
        self.srv.put("/public.json", self.make_bundle(self.srv.url("/ssrf.cmx"), v1))
        self.srv.always("/public.json", {"content_type": "application/json"})
        ssrf_wrapper = """
import socket
real_gai = socket.getaddrinfo
real_connect = socket.socket.connect
def fake_gai(host, port, *a, **kw):
    if host == "bundle.example":
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
    return real_gai(host, port, *a, **kw)
def fake_connect(self, addr):
    if isinstance(addr, tuple) and addr[0] == "93.184.216.34":
        addr = ("127.0.0.1", addr[1])
    return real_connect(self, addr)
socket.getaddrinfo = fake_gai
socket.socket.connect = fake_connect
""" + _RUN_WORKER
        r = self.run_worker(
            self.srv.url("/public.json", host="bundle.example"),
            allow_private=False,
            wrapper=ssrf_wrapper,
        )
        self.assertFailed(r, "access_denied")
        self.assertIn("non-public address", r.error["detail"])

    def test_replace_in_place_for_direct_cmx_and_bundle(self):
        v1 = cart(manifest={**DEFAULT_MANIFEST, "name": "Direct", "version": "1.0"})
        v2 = cart(manifest={**DEFAULT_MANIFEST, "name": "Direct", "version": "2.0"})
        self.srv.put("/d.cmx", v1)
        r1 = self.run_worker(self.srv.url("/d.cmx"))
        self.assertInstalled(r1, v1)

        # Without --replace, installing again refuses.
        self.srv.put("/d.cmx", v2)
        ref = self.run_worker(self.srv.url("/d.cmx"))
        self.assertEqual((ref.state, ref.kind), ("interrupted", "interrupted"))
        self.assertIn("installed already", ref.error["detail"])

        # With --replace, swaps root atomically and matches v2.
        r2 = self.run_worker(
            self.srv.url("/d.cmx"),
            extra=("--replace", "--current-sha256", r1.last["sha256"]),
        )
        self.assertInstalled(r2, v2)
        self.assertEqual(self.installed()["validation"]["meta"]["version"], "2.0")

        # Bundle --replace
        self.srv.put("/b1.cmx", v1)
        self.srv.put("/b2.cmx", v2)
        self.srv.put("/u.json", self.make_bundle("b1.cmx", v1, release=1, version="1.0"))
        rb1 = self.run_worker(self.srv.url("/u.json"))
        self.assertInstalled(rb1, v1)

        self.srv.put("/u.json", self.make_bundle("b2.cmx", v2, release=2, version="2.0"))
        rb2 = self.run_worker(
            self.srv.url("/u.json"),
            extra=(
                "--replace",
                "--current-sha256", rb1.last["sha256"],
                "--current-release", "1",
            ),
        )
        self.assertInstalled(rb2, v2)
        self.assertEqual(self.installed()["bundle"]["release"], 2)

    def test_replace_crash_recovery_scenarios(self):
        v1 = cart(manifest={**DEFAULT_MANIFEST, "name": "Crash", "version": "1.0"})
        v2 = cart(manifest={**DEFAULT_MANIFEST, "name": "Crash", "version": "2.0"})
        self.srv.put("/c.cmx", v1)
        r1 = self.run_worker(self.srv.url("/c.cmx"))
        self.assertInstalled(r1, v1)
        self.srv.put("/c.cmx", v2)

        # (a) root.part + installed.json.new while old root still exists -> discards half unpack & installs v2
        os.makedirs(os.path.join(self.game_dir(), "root.part"), exist_ok=True)
        with open(os.path.join(self.game_dir(), "installed.json.new"), "w") as f:
            json.dump({"stale": True}, f)
        r2 = self.run_worker(self.srv.url("/c.cmx"), extra=("--replace",))
        self.assertInstalled(r2, v2)

        # (b) .root-old-* + root.part with no root -> restores old root, removes root.part, then updates
        old_backup = os.path.join(self.game_dir(), ".root-old-123")
        os.rename(self.root(), old_backup)
        os.makedirs(os.path.join(self.game_dir(), "root.part"), exist_ok=True)
        v3 = cart(manifest={**DEFAULT_MANIFEST, "name": "Crash", "version": "3.0"})
        self.srv.put("/c.cmx", v3)
        r3 = self.run_worker(self.srv.url("/c.cmx"), extra=("--replace",))
        self.assertInstalled(r3, v3)
        self.assertEqual(self.installed()["validation"]["meta"]["version"], "3.0")

        # (c) .root-old-* + new root + installed.json.new without root.part -> completes receipt swap in _recover_dir
        os.makedirs(os.path.join(self.game_dir(), ".root-old-456"), exist_ok=True)
        new_inst = {**self.installed(), "etag": '"recovered-etag"'}
        with open(os.path.join(self.game_dir(), "installed.json.new"), "w") as f:
            json.dump(new_inst, f)
        r_same = self.run_worker(
            self.srv.url("/c.cmx"),
            extra=("--replace", "--current-sha256", r3.last["sha256"]),
        )
        self.assertEqual(r_same.state, "up_to_date")
        self.assertEqual(self.installed()["etag"], '"recovered-etag"')
        self.assertFalse(any(n.startswith(".root-old-") for n in os.listdir(self.game_dir())))

    def test_replace_up_to_date_short_circuit_and_rollback_refusal(self):
        v1 = cart(manifest={**DEFAULT_MANIFEST, "name": "Same", "version": "1.0"})
        v2 = cart(manifest={**DEFAULT_MANIFEST, "name": "Same", "version": "2.0"})
        self.srv.put("/v1.cmx", v1)
        self.srv.put("/v2.cmx", v2)
        self.srv.put("/idx.json", self.make_bundle("v1.cmx", v1, release=5))
        r1 = self.run_worker(self.srv.url("/idx.json"))
        self.assertInstalled(r1, v1)

        # Bundle with matching sha256 short-circuits without fetching v1.cmx again.
        before_reqs = len(self.srv.requests("/v1.cmx"))
        r_utd = self.run_worker(
            self.srv.url("/idx.json"),
            extra=("--replace", "--current-sha256", r1.last["sha256"], "--current-release", "5"),
        )
        self.assertEqual((r_utd.rc, r_utd.state), (0, "up_to_date"))
        self.assertEqual(len(self.srv.requests("/v1.cmx")), before_reqs)

        # Rollback bundle (release 4 < 5) is refused before touching installed root.
        self.srv.put("/idx.json", self.make_bundle("v2.cmx", v2, release=4))
        r_rb = self.run_worker(
            self.srv.url("/idx.json"),
            extra=("--replace", "--current-sha256", r1.last["sha256"], "--current-release", "5"),
        )
        self.assertEqual((r_rb.state, r_rb.kind, r_rb.error["reason"]), ("failed", "invalid_cart", "rollback"))
        self.assertTree(v1)

        # Direct .cmx whose bytes hash to current_sha256 also finishes up_to_date without swapping.
        r_direct = self.run_worker(
            self.srv.url("/v1.cmx"),
            extra=("--replace", "--current-sha256", hashlib.sha256(v1).hexdigest()),
        )
        self.assertEqual((r_direct.rc, r_direct.state), (0, "up_to_date"))

    def test_check_update_bundle_and_direct_modes(self):
        v1 = cart(manifest={**DEFAULT_MANIFEST, "name": "Upd", "version": "1.0"})
        v2 = cart(manifest={**DEFAULT_MANIFEST, "name": "Upd", "version": "2.0"})
        sha1 = hashlib.sha256(v1).hexdigest()
        self.srv.put("/v1.cmx", v1)
        self.srv.put("/v2.cmx", v2)
        self.srv.put("/b.json", self.make_bundle("v1.cmx", v1, release=2, version="1.0"), etag='"b-e1"')

        # Bundle 304 -> up_to_date
        r = self.run_worker(
            self.srv.url("/b.json"),
            extra=("--check-update", "--source-kind", "bundle",
                   "--current-sha256", sha1, "--current-etag", '"b-e1"', "--current-release", "2"),
        )
        self.assertEqual((r.rc, r.state, r.last["status"]), (0, "checked", "up_to_date"))

        # Bundle 200 with newer release/hash -> update_available
        self.srv.put("/b.json", self.make_bundle("v2.cmx", v2, release=3, version="2.0"), etag='"b-e2"')
        r = self.run_worker(
            self.srv.url("/b.json"),
            extra=("--check-update", "--source-kind", "bundle",
                   "--current-sha256", sha1, "--current-etag", '"b-e1"', "--current-release", "2"),
        )
        self.assertEqual((r.rc, r.last["status"], r.last["version"], r.last["release"], r.last["size"]),
                         (0, "update_available", "2.0", 3, len(v2)))

        # Bundle 200 with same sha256 -> up_to_date
        self.srv.put("/b.json", self.make_bundle("v1.cmx", v1, release=3, version="1.0"), etag='"b-e3"')
        r = self.run_worker(
            self.srv.url("/b.json"),
            extra=("--check-update", "--source-kind", "bundle",
                   "--current-sha256", sha1, "--current-etag", '"b-e1"', "--current-release", "2"),
        )
        self.assertEqual((r.rc, r.last["status"]), (0, "up_to_date"))

        # Bundle 200 with older release -> up_to_date + rollback_ignored=True
        self.srv.put("/b.json", self.make_bundle("v2.cmx", v2, release=1, version="0.9"), etag='"b-e4"')
        r = self.run_worker(
            self.srv.url("/b.json"),
            extra=("--check-update", "--source-kind", "bundle",
                   "--current-sha256", sha1, "--current-etag", '"b-e1"', "--current-release", "2"),
        )
        self.assertEqual((r.rc, r.last["status"], r.last.get("rollback_ignored")),
                         (0, "up_to_date", True))

        # Direct .cmx HEAD 304 -> up_to_date
        etag1 = self.srv.files["/v1.cmx"]["etag"]
        r = self.run_worker(
            self.srv.url("/v1.cmx"),
            extra=("--check-update", "--source-kind", "url",
                   "--current-etag", etag1, "--current-size", str(len(v1))),
        )
        self.assertEqual((r.rc, r.last["status"]), (0, "up_to_date"))

        # Direct .cmx HEAD new ETag -> update_available
        self.srv.put("/v1.cmx", v2, etag='"new-etag"')
        r = self.run_worker(
            self.srv.url("/v1.cmx"),
            extra=("--check-update", "--source-kind", "url",
                   "--current-etag", etag1, "--current-size", str(len(v1))),
        )
        self.assertEqual((r.rc, r.last["status"], r.last["etag"]), (0, "update_available", '"new-etag"'))

        # Direct .cmx HEAD 405 -> falls back to GET Range: bytes=0-0 and detects update
        self.srv.script("/v1.cmx", {"kind": "status", "code": 405})
        r = self.run_worker(
            self.srv.url("/v1.cmx"),
            extra=("--check-update", "--source-kind", "url",
                   "--current-etag", etag1, "--current-size", str(len(v1))),
        )
        self.assertEqual((r.rc, r.last["status"]), (0, "update_available"))
        reqs = self.srv.requests("/v1.cmx")
        self.assertEqual([q["method"] for q in reqs[-2:]], ["HEAD", "GET"])
        self.assertEqual(reqs[-1]["range"], "bytes=0-0")

        # Direct .cmx with no validators (and no matching saved validator) -> unknown
        self.srv.put("/noval.cmx", v1, etag=None, last_modified=None)
        r = self.run_worker(
            self.srv.url("/noval.cmx"),
            extra=("--check-update", "--source-kind", "url", "--current-size", str(len(v1))),
        )
        self.assertEqual((r.rc, r.last["status"]), (0, "unknown"))
        self.srv.put("/hasval.cmx", v1)
        r = self.run_worker(
            self.srv.url("/hasval.cmx"),
            extra=("--check-update", "--source-kind", "url", "--current-size", str(len(v1))),
        )
        self.assertEqual((r.rc, r.last["status"]), (0, "unknown"))

        # HTTP 500 -> failed
        self.srv.script("/b.json", {"kind": "status", "code": 500})
        r = self.run_worker(
            self.srv.url("/b.json"),
            extra=("--check-update", "--source-kind", "bundle"),
        )
        self.assertEqual((r.state, r.kind), ("failed", "publisher_unavailable"))

    def test_failed_check_update_preserves_paused_partial(self):
        v1 = big_cart(512 * 1024, seed=b"keep-part")
        self.srv.put("/kp/v1.cmx", v1)
        self.srv.put("/kp/game.json", self.make_bundle("v1.cmx", v1, release=1))
        self.srv.script("/kp/v1.cmx", {"kind": "short", "after": 120_000})
        r = self.run_worker(self.srv.url("/kp/game.json"))
        self.assertFailed(r, "interrupted", state="interrupted")
        self.assertEqual(os.path.getsize(self.part()), 120_000)

        # Malformed bundle during --check-update must NOT delete .part or .json.
        self.srv.put("/kp/game.json", b"{not valid json")
        rc = self.run_worker(
            self.srv.url("/kp/game.json"),
            extra=("--check-update", "--source-kind", "bundle"),
        )
        self.assertEqual((rc.state, rc.kind), ("failed", "invalid_cart"))
        self.assertEqual(os.path.getsize(self.part()), 120_000)
        self.assertTrue(os.path.exists(self.sidecar()))

    def test_recover_dir_preserves_receipt_and_backup_on_replace_failure(self):
        v1 = cart(manifest={**DEFAULT_MANIFEST, "name": "Rec", "version": "1.0"})
        self.srv.put("/rec.cmx", v1)
        r = self.run_worker(self.srv.url("/rec.cmx"))
        self.assertInstalled(r, v1)

        backup = os.path.join(self.game_dir(), ".root-old-100")
        os.makedirs(backup, exist_ok=True)
        inst_new = os.path.join(self.game_dir(), "installed.json.new")
        with open(inst_new, "w") as f:
            json.dump({"staged": True}, f)

        a = argparse.Namespace(
            url=urls.normalize(self.srv.url("/rec.cmx")),
            id=self.gid,
            library=self.lib,
            downloads=self.dl,
            replace=True,
        )
        fx = fetch.Fetch(a)
        real_replace = os.replace
        try:
            def boom(src, dst):
                raise OSError(errno.EIO, "injected failure")
            os.replace = boom
            with self.assertRaises(fetch.Fail) as ctx:
                fx._recover_dir()
            self.assertEqual(ctx.exception.kind, "interrupted")
        finally:
            os.replace = real_replace
        self.assertTrue(os.path.isfile(inst_new))
        self.assertTrue(os.path.isdir(backup))

    def test_bundle_resume_follows_newer_release_even_when_old_cart_is_404(self):
        v2 = big_cart(520_000, seed=b"rel2")
        v3 = big_cart(515_000, seed=b"rel3")
        self.srv.put("/ep/v2.cmx", v2)
        self.srv.put("/ep/v3.cmx", v3)
        self.srv.put("/ep/game.json", self.make_bundle("v2.cmx", v2, release=2, version="2.0"))
        self.srv.script("/ep/v2.cmx", {"kind": "short", "after": 80_000})

        r1 = self.run_worker(self.srv.url("/ep/game.json"))
        self.assertFailed(r1, "interrupted", state="interrupted")
        self.assertEqual(os.path.getsize(self.part()), 80_000)

        # Publish release 3 and remove release 2 (404).
        self.srv.put("/ep/game.json", self.make_bundle("v3.cmx", v3, release=3, version="3.0"))
        self.srv.always("/ep/v2.cmx", {"kind": "status", "code": 404})
        r2 = self.run_worker(self.srv.url("/ep/game.json"))
        self.assertInstalled(r2, v3)
        self.assertEqual(self.installed()["bundle"]["release"], 3)

    def test_https_to_http_redirect_refused(self):
        redir = fetch.Redirects([])
        req = fetch.urllib.request.Request("https://games.example.com/game.json")
        with self.assertRaises(fetch.Fail) as ctx:
            redir.redirect_request(req, io.BytesIO(), 302, "Found", {}, "http://cdn.example.com/game.json")
        self.assertEqual(ctx.exception.kind, "secure_connection_failed")

    def test_redirect_target_change_with_same_etag_detects_update(self):
        v1 = cart(manifest={**DEFAULT_MANIFEST, "name": "Redir", "version": "1.0"})
        v2 = cart(manifest={**DEFAULT_MANIFEST, "name": "Redir", "version": "2.0"})
        self.srv.put("/dest1.cmx", v1, etag='"same-etag"')
        self.srv.put("/dest2.cmx", v2, etag='"same-etag"')
        self.srv.always("/latest.cmx", {"kind": "redirect", "to": "/dest1.cmx"})
        r1 = self.run_worker(self.srv.url("/latest.cmx"))
        self.assertInstalled(r1, v1)
        self.assertEqual(r1.last["final_url"], self.srv.url("/dest1.cmx"))

        # Same redirect target still gets 304 -> up_to_date.
        rc1 = self.run_worker(
            self.srv.url("/latest.cmx"),
            extra=(
                "--check-update", "--source-kind", "url",
                "--current-etag", '"same-etag"',
                "--current-final-url", r1.last["final_url"],
                "--current-size", str(len(v1)),
            ),
        )
        self.assertEqual((rc1.rc, rc1.last["status"]), (0, "up_to_date"))

        # Redirect target switches to /dest2.cmx with identical ETag -> detects update_available.
        self.srv.always("/latest.cmx", {"kind": "redirect", "to": "/dest2.cmx"})
        rc2 = self.run_worker(
            self.srv.url("/latest.cmx"),
            extra=(
                "--check-update", "--source-kind", "url",
                "--current-etag", '"same-etag"',
                "--current-final-url", r1.last["final_url"],
                "--current-size", str(len(v1)),
            ),
        )
        self.assertEqual((rc2.rc, rc2.last["status"]), (0, "update_available"))

    def test_weak_etag_change_on_same_size_direct_cmx_detects_update(self):
        v1 = cart(manifest={**DEFAULT_MANIFEST, "name": "WeakA", "version": "1.0"})
        v2 = cart(manifest={**DEFAULT_MANIFEST, "name": "WeakB", "version": "1.0"})
        self.assertEqual(len(v1), len(v2))
        self.srv.put("/weak.cmx", v1, etag='W/"1"', last_modified=None)
        r1 = self.run_worker(self.srv.url("/weak.cmx"))
        self.assertInstalled(r1, v1)
        self.assertEqual(r1.last["weak_etag"], 'W/"1"')

        self.srv.put("/weak.cmx", v2, etag='W/"2"', last_modified=None)
        rc = self.run_worker(
            self.srv.url("/weak.cmx"),
            extra=(
                "--check-update", "--source-kind", "url",
                "--current-etag", 'W/"1"',
                "--current-size", str(len(v1)),
            ),
        )
        self.assertEqual((rc.rc, rc.last["status"]), (0, "update_available"))

    def test_chunked_bundle_download_aborts_when_exceeding_declared_size(self):
        big_data = big_cart(512 * 1024, seed=b"chunk-over")
        self.srv.put("/over.cmx", big_data)
        self.srv.always("/over.cmx", {"kind": "chunked"})
        self.srv.put("/over.json", self.make_bundle("over.cmx", big_data, size=10_000))
        r = self.run_worker(self.srv.url("/over.json"))
        self.assertFailed(r, "invalid_cart")
        self.assertEqual(r.error["reason"], "hash_mismatch")
        self.assertLessEqual(r.last["got"], 10_000)

    def test_check_update_rejects_large_html_page_and_respects_caps(self):
        html_page = b"<html><body>" + b"Maintenance " * 6000 + b"</body></html>"
        self.assertGreater(len(html_page), 64 * 1024)
        self.srv.put("/maint.json", html_page)
        self.srv.always("/maint.json", {"content_type": "text/html"})
        r_html = self.run_worker(
            self.srv.url("/maint.json"),
            extra=("--check-update", "--source-kind", "bundle"),
        )
        self.assertEqual((r_html.state, r_html.kind), ("failed", "not_a_cart"))

        # Check worker enforces --caps cart_bytes for both bundle and direct checks.
        big_data = big_cart(200_000, seed=b"cap-check")
        self.srv.put("/cap.cmx", big_data)
        self.srv.put("/cap.json", self.make_bundle("cap.cmx", big_data, release=2))
        caps_arg = json.dumps({"cart_bytes": 50_000})
        r_cap_b = self.run_worker(
            self.srv.url("/cap.json"),
            extra=("--check-update", "--source-kind", "bundle", "--caps", caps_arg),
        )
        self.assertEqual((r_cap_b.state, r_cap_b.kind), ("failed", "too_large"))
        r_cap_d = self.run_worker(
            self.srv.url("/cap.cmx"),
            extra=("--check-update", "--source-kind", "url", "--caps", caps_arg),
        )
        self.assertEqual((r_cap_d.state, r_cap_d.kind), ("failed", "too_large"))

    def test_bundle_relative_url_github_two_hop_install_resume_and_check_update(self):
        v1 = big_cart(600_000, seed=b"gh-v1")
        v2 = cart(manifest={**DEFAULT_MANIFEST, "name": "GHGame", "version": "2.0.0"})
        sha1 = hashlib.sha256(v1).hexdigest()

        # 2-hop GitHub Releases pattern: latest -> tag -> signed query blob URL.
        # Relative cart.url must resolve against the tag hop, never /blob/.
        self.srv.put("/blob/idx-1", self.make_bundle("blocks-1.0.cmx", v1, release=1, version="1.0.0"))
        self.srv.always("/blob/idx-1", {"content_type": "application/json"})
        self.srv.put("/blob/cart-1", v1)
        self.srv.always("/blob/blocks-1.0.cmx", {"kind": "status", "code": 403})
        self.srv.always("/releases/latest/download/game.json", {
            "kind": "redirect", "to": "/releases/download/v1.0/game.json",
        })
        self.srv.always("/releases/download/v1.0/game.json", {
            "kind": "redirect", "to": "/blob/idx-1?sp=r&sig=token1",
        })
        self.srv.always("/releases/download/v1.0/blocks-1.0.cmx", {
            "kind": "redirect", "to": "/blob/cart-1?sp=r&sig=cart1",
        })
        self.srv.script("/blob/cart-1", {"kind": "short", "after": 200_000})

        # First attempt interrupts midway; sidecar stores tag-pinned cart_url and signed final_url.
        r1 = self.run_worker(self.srv.url("/releases/latest/download/game.json"))
        self.assertFailed(r1, "interrupted", state="interrupted")
        self.assertEqual(os.path.getsize(self.part()), 200_000)
        self.assertEqual(self.srv.requests("/blob/blocks-1.0.cmx"), [])
        with open(self.sidecar()) as f:
            sc = json.load(f)
        expected_v1_url = self.srv.url("/releases/download/v1.0/blocks-1.0.cmx")
        self.assertEqual(sc["cart_url"], expected_v1_url)
        self.assertEqual(sc["bundle"]["final_url"], self.srv.url("/blob/idx-1?sp=r&sig=token1"))

        # Resume with rotated signed blob URLs: revalidation resolves the same tag-pinned cart_url
        # and resumes from byte 200_000 without restarting.
        self.srv.always("/releases/download/v1.0/game.json", {
            "kind": "redirect", "to": "/blob/idx-1?sp=r&sig=token2",
        })
        self.srv.always("/releases/download/v1.0/blocks-1.0.cmx", {
            "kind": "redirect", "to": "/blob/cart-1?sp=r&sig=cart2",
        })
        r2 = self.run_worker(self.srv.url("/releases/latest/download/game.json"))
        self.assertInstalled(r2, v1)
        self.assertEqual(self.srv.requests("/blob/blocks-1.0.cmx"), [])
        self.assertEqual(self.srv.requests("/blob/cart-1")[-1]["range"], "bytes=200000-")
        inst = self.installed()
        self.assertEqual(inst["cart_url"], expected_v1_url)
        self.assertEqual(inst["bundle"]["cart_url"], expected_v1_url)
        self.assertEqual(inst["bundle"]["final_url"], self.srv.url("/blob/idx-1?sp=r&sig=token2"))

        # check_update after v2.0 ships: resolves relative cart.url against v2.0 tag hop
        # and keeps final_url as the actual signed blob URL.
        self.srv.put("/blob/idx-2", self.make_bundle("blocks-2.0.cmx", v2, release=2, version="2.0.0"))
        self.srv.always("/blob/idx-2", {"content_type": "application/json"})
        self.srv.always("/releases/latest/download/game.json", {
            "kind": "redirect", "to": "/releases/download/v2.0/game.json",
        })
        self.srv.always("/releases/download/v2.0/game.json", {
            "kind": "redirect", "to": "/blob/idx-2?sp=r&sig=token3",
        })
        rc = self.run_worker(
            self.srv.url("/releases/latest/download/game.json"),
            extra=(
                "--check-update", "--source-kind", "bundle",
                "--current-sha256", sha1,
                "--current-release", "1",
                "--current-final-url", inst["bundle"]["final_url"],
            ),
        )
        self.assertEqual((rc.rc, rc.state, rc.last["status"]), (0, "checked", "update_available"))
        self.assertEqual(rc.last["cart_url"], self.srv.url("/releases/download/v2.0/blocks-2.0.cmx"))
        self.assertEqual(rc.last["final_url"], self.srv.url("/blob/idx-2?sp=r&sig=token3"))

    def test_bundle_relative_url_one_hop_direct_tag_redirect(self):
        v1 = cart(manifest={**DEFAULT_MANIFEST, "name": "DirectTag", "version": "1.0.0"})
        self.srv.put("/blob/direct-idx", self.make_bundle("game-1.0.cmx", v1, release=1, version="1.0.0"))
        self.srv.always("/blob/direct-idx", {"content_type": "application/json"})
        self.srv.put("/releases/download/v1.0/game-1.0.cmx", v1)
        self.srv.always("/releases/download/v1.0/game.json", {
            "kind": "redirect", "to": "/blob/direct-idx?sig=xyz",
        })

        r = self.run_worker(self.srv.url("/releases/download/v1.0/game.json"))
        self.assertInstalled(r, v1)
        inst = self.installed()
        self.assertEqual(inst["cart_url"], self.srv.url("/releases/download/v1.0/game-1.0.cmx"))
        self.assertEqual(inst["bundle"]["final_url"], self.srv.url("/blob/direct-idx?sig=xyz"))

    def test_bundle_resume_when_redirect_base_changes_but_index_is_unchanged(self):
        data = big_cart(600_000, seed=b"same-index")
        index = "/blob/index?key=1"
        url = self.srv.url("/entry/game.json")
        self.srv.put("/blob/index", self.make_bundle("release.cmx", data), etag='"same-index"')
        self.srv.always("/entry/game.json", {"kind": "redirect", "to": "/v1/game.json"})
        self.srv.always("/v1/game.json", {"kind": "redirect", "to": index})
        self.srv.put("/v1/release.cmx", data)
        self.srv.script("/v1/release.cmx", {"kind": "short", "after": 200_000})
        self.assertFailed(self.run_worker(url), "interrupted", state="interrupted")

        # The blob returns 304, but removing the tag hop moves the relative cartridge.
        self.srv.always("/entry/game.json", {"kind": "redirect", "to": index})
        self.srv.always("/v1/release.cmx", {"kind": "status", "code": 404})
        self.srv.put("/entry/release.cmx", data)
        self.assertInstalled(self.run_worker(url), data)
        self.assertEqual(self.installed()["cart_url"], self.srv.url("/entry/release.cmx"))
        self.assertEqual(len(self.srv.requests("/v1/release.cmx")), 1)
        self.assertEqual([r["if_none_match"] for r in self.srv.requests("/blob/index")],
                         [None, '"same-index"', None])

    def test_bundle_resume_from_sidecar_without_resolution_base(self):
        data = big_cart(600_000, seed=b"legacy-index")
        url = self.srv.url("/tag/game.json")
        self.srv.always("/tag/game.json", {"kind": "redirect", "to": "/blob/index?key=1"})
        self.srv.put("/blob/index", self.make_bundle("release.cmx", data))
        self.srv.put("/tag/release.cmx", data)
        self.srv.script("/tag/release.cmx", {"kind": "short", "after": 200_000})
        self.assertFailed(self.run_worker(url), "interrupted", state="interrupted")

        # Older launchers resolved the cart against the final blob URL.
        with open(self.sidecar()) as f:
            sc = json.load(f)
        del sc["bundle"]["base_url"]
        old_url = self.srv.url("/blob/release.cmx")
        sc["cart_url"] = sc["final_url"] = sc["bundle"]["cart_url"] = old_url
        with open(self.sidecar(), "w") as f:
            json.dump(sc, f)

        self.assertInstalled(self.run_worker(url), data)
        self.assertEqual(self.installed()["cart_url"], self.srv.url("/tag/release.cmx"))
        self.assertIsNone(self.srv.requests("/blob/index")[-1]["if_none_match"])
        self.assertEqual(self.srv.requests("/blob/release.cmx"), [])

    def test_bundle_relative_url_vanity_and_combined_redirects(self):
        # Plain vanity redirect without query strings resolves against final_url.
        v1 = cart(manifest={**DEFAULT_MANIFEST, "name": "Vanity", "version": "1.0.0"})
        self.srv.put("/cdn/v2/game.json", self.make_bundle("vanity.cmx", v1, release=1))
        self.srv.always("/cdn/v2/game.json", {"content_type": "application/json"})
        self.srv.put("/cdn/v2/vanity.cmx", v1)
        self.srv.always("/short/vanity", {"kind": "redirect", "to": "/cdn/v2/game.json"})

        r1 = self.run_worker(self.srv.url("/short/vanity"))
        self.assertInstalled(r1, v1)
        inst1 = self.installed()
        self.assertEqual(inst1["cart_url"], self.srv.url("/cdn/v2/vanity.cmx"))
        self.assertEqual(inst1["bundle"]["final_url"], self.srv.url("/cdn/v2/game.json"))

        # Combined vanity -> GitHub latest -> tag -> signed query URL resolves against tag hop.
        shutil.rmtree(self.game_dir())
        os.makedirs(self.game_dir(), exist_ok=True)
        v2 = cart(manifest={**DEFAULT_MANIFEST, "name": "Combo", "version": "2.0.0"})
        self.srv.put("/blob/combo-idx", self.make_bundle("combo.cmx", v2, release=2))
        self.srv.always("/blob/combo-idx", {"content_type": "application/json"})
        self.srv.put("/gh/download/v2.0/combo.cmx", v2)
        self.srv.always("/vanity/combo.json", {
            "kind": "redirect", "to": "/gh/latest/download/game.json",
        })
        self.srv.always("/gh/latest/download/game.json", {
            "kind": "redirect", "to": "/gh/download/v2.0/game.json",
        })
        self.srv.always("/gh/download/v2.0/game.json", {
            "kind": "redirect", "to": "/blob/combo-idx?sp=r&sig=combo",
        })

        r2 = self.run_worker(self.srv.url("/vanity/combo.json"))
        self.assertInstalled(r2, v2)
        inst2 = self.installed()
        self.assertEqual(inst2["cart_url"], self.srv.url("/gh/download/v2.0/combo.cmx"))
        self.assertEqual(inst2["bundle"]["final_url"], self.srv.url("/blob/combo-idx?sp=r&sig=combo"))

    def test_bundle_relative_url_all_query_chain_and_absolute_url(self):
        # Non-redirecting URL with query string falls back to final_url.
        v1 = cart(manifest={**DEFAULT_MANIFEST, "name": "Query1", "version": "1.0.0"})
        self.srv.put("/qsub/game.json", self.make_bundle("q1.cmx", v1, release=1))
        self.srv.always("/qsub/game.json", {"content_type": "application/json"})
        self.srv.put("/qsub/q1.cmx", v1)

        r1 = self.run_worker(self.srv.url("/qsub/game.json?v=1"))
        self.assertInstalled(r1, v1)
        inst1 = self.installed()
        self.assertEqual(inst1["cart_url"], self.srv.url("/qsub/q1.cmx"))
        self.assertEqual(inst1["bundle"]["final_url"], self.srv.url("/qsub/game.json?v=1"))

        # Multi-hop all-query chain falls back to final_url.
        shutil.rmtree(self.game_dir())
        os.makedirs(self.game_dir(), exist_ok=True)
        v2 = cart(manifest={**DEFAULT_MANIFEST, "name": "Query2", "version": "2.0.0"})
        self.srv.put("/qb/v2/game.json", self.make_bundle("q2.cmx", v2, release=2))
        self.srv.always("/qb/v2/game.json", {"content_type": "application/json"})
        self.srv.put("/qb/v2/q2.cmx", v2)
        self.srv.always("/qa/game.json", {"kind": "redirect", "to": "/qb/v2/game.json?sig=2"})

        r2 = self.run_worker(self.srv.url("/qa/game.json?ref=1"))
        self.assertInstalled(r2, v2)
        inst2 = self.installed()
        self.assertEqual(inst2["cart_url"], self.srv.url("/qb/v2/q2.cmx"))
        self.assertEqual(inst2["bundle"]["final_url"], self.srv.url("/qb/v2/game.json?sig=2"))

        # Absolute cart.url stays unchanged under redirects while final_url is preserved.
        shutil.rmtree(self.game_dir())
        os.makedirs(self.game_dir(), exist_ok=True)
        v3 = cart(manifest={**DEFAULT_MANIFEST, "name": "Abs", "version": "3.0.0"})
        abs_cart_url = self.srv.url("/explicit/abs.cmx")
        self.srv.put("/explicit/abs.cmx", v3)
        self.srv.put("/blob/abs-idx", self.make_bundle(abs_cart_url, v3, release=3))
        self.srv.always("/blob/abs-idx", {"content_type": "application/json"})
        self.srv.always("/abs/latest/game.json", {
            "kind": "redirect", "to": "/abs/v3/game.json",
        })
        self.srv.always("/abs/v3/game.json", {
            "kind": "redirect", "to": "/blob/abs-idx?sig=abs",
        })

        r3 = self.run_worker(self.srv.url("/abs/latest/game.json"))
        self.assertInstalled(r3, v3)
        inst3 = self.installed()
        self.assertEqual(inst3["cart_url"], abs_cart_url)
        self.assertEqual(inst3["bundle"]["final_url"], self.srv.url("/blob/abs-idx?sig=abs"))


class ZzCoverage(FetchBase):
    @unittest.skipUnless(FULL, "only in the full test container")
    def test_zz_every_error_kind_was_produced(self):
        # The loader sorts classes by name, so this runs after the others.
        missing = set(fetch.RETRYABLE) - FetchBase.kinds_seen
        self.assertFalse(missing, f"kinds no test produced: {sorted(missing)}")


if __name__ == "__main__":
    unittest.main()
