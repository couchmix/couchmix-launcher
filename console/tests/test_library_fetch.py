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

from test_library_kit import (ADDON_MANIFEST, DEFAULT_MANIFEST, PNG, CONSOLE, MiB, big_zip, bomb_cart, cart,
                              cart_manifest_bytes, elf, with_manifest)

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


def big_cart(size, seed=b"a", program=None, manifest=DEFAULT_MANIFEST):
    """A valid cart about `size` bytes long."""
    return cart(program=program, manifest=manifest,
                files=[("payload/blob.bin", blob(size, seed))], compression=zipfile.ZIP_STORED)


def tree_cart():
    """A cart with a bit of everything a tree has."""
    return cart(files=[("payload/", b""), ("payload/levels/1.dat", b"level one"),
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
    def put_cart(cls, path, data, manifest=DEFAULT_MANIFEST, *, cart_url=None, release=None,
                 sha256=None, size="auto", etag=None, last_modified=None, manifest_etag=None,
                 manifest_path=None):
        """Serve `data` at `path` and its `.cmx.json` sidecar at `manifest_path` (default `path + '.json'`)."""
        if manifest_path is None:
            manifest_path = path + ".json"
        kw = {}
        if etag is not None:
            kw["etag"] = etag
        if last_modified is not None:
            kw["last_modified"] = last_modified
        cls.srv.put(path, data, **kw)
        m_bytes = cart_manifest_bytes(
            data, manifest,
            cart_url=os.path.basename(path) if cart_url is None else cart_url,
            release=release, sha256=sha256, size=size,
        )
        mkw = {}
        if manifest_etag is not None:
            mkw["etag"] = manifest_etag
        cls.srv.put(manifest_path, m_bytes, **mkw)
        return m_bytes

    @classmethod
    def setUpClass(cls):
        cls.srv = FaultServer().start()
        cls.small = cart()
        cls.big = big_cart(4 * MiB)
        cls.big2 = big_cart(4 * MiB, seed=b"b")
        cls.other = cart(files=[("payload/other.txt", b"other")])
        cls.put_cart("/game.cmx", cls.small)
        cls.put_cart("/big.cmx", cls.big, {**DEFAULT_MANIFEST, "name": "Big a"})
        cls.put_cart("/other.cmx", cls.other, {**DEFAULT_MANIFEST, "name": "Other"})
        cls.put_cart("/bomb.cmx", bomb_cart(300 * MiB))
        cls.srv.put("/bare", b"\x7fELF" + bytes(64))
        cls.srv.put("/random.bin", os.urandom(5000))
        cls.srv.put("/tiny.bin", b"PK")


    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cmx-library-fetch-")
        self.lib = os.path.join(self.tmp, "library")
        self.dl = os.path.join(self.tmp, "downloads")
        os.makedirs(self.lib)
        self.srv.clear()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def game(self, url):
        url = urls.normalize(url)
        gid = urls.game_id(urls.manifest_url(url))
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
            manifest = json.loads(z.read("manifest.json"))
            for i in z.infolist():
                if i.filename in ("manifest.json", manifest.get("cover")):
                    self.assertFalse(os.path.exists(os.path.join(self.root(), i.filename)))
                    continue
                path = os.path.join(self.root(), *i.filename.rstrip("/").split("/"))
                if i.is_dir():
                    self.assertTrue(os.path.isdir(path), i.filename)
                    continue
                with open(path, "rb") as f:
                    self.assertEqual(f.read(), z.read(i), i.filename)

    def assertInstalled(self, r, data, *, cover=None):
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
        expected_files = ["installed.json", "manifest.json", "root"]
        if cover is not None:
            expected_files.append(cover)
            expected_files.sort()
        self.assertEqual(sorted(os.listdir(self.game_dir())), expected_files)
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
        r = self.run_worker(self.srv.url("/game.cmx.json"))
        self.assertInstalled(r, self.small)
        self.assertEqual(r.states()[0], "connecting")
        self.assertIn("metadata", r.states())
        self.assertIn("downloading", r.states())
        self.assertEqual(r.states()[-2:], ["verifying", "installed"])
        self.assertEqual(r.last["etag"], self.srv.files["/game.cmx.json"]["etag"])
        self.assertEqual(r.last["final_url"], urls.normalize(self.srv.url("/game.cmx.json")))
        self.assertEqual(r.last["cart_url"], urls.normalize(self.srv.url("/game.cmx")))
        req = self.srv.requests("/game.cmx")[0]
        self.assertIsNone(req["range"])
        self.assertEqual(self.installed()["url"], urls.normalize(self.srv.url("/game.cmx.json")))

    def test_a_tree_and_external_cover(self):
        data = tree_cart()
        self.srv.put("/art/cover.png", PNG)
        self.put_cart("/tree.cmx", data, {**DEFAULT_MANIFEST, "name": "Tree", "cover": "art/cover.png"})
        r = self.run_worker(self.srv.url("/tree.cmx.json"))
        self.assertInstalled(r, data, cover="cover.png")
        v = r.last["validation"]
        self.assertEqual((v["meta"]["name"], v["meta"]["cover"], v["program"]["path"]),
                         ("Tree", "cover.png", "bin/game"))
        self.assertEqual(r.last["cover"], "cover.png")
        with open(os.path.join(self.game_dir(), "cover.png"), "rb") as f:
            self.assertEqual(f.read(), PNG)
        meta_lines = [ln for ln in r.lines if ln["state"] == "metadata"]
        self.assertTrue(meta_lines and meta_lines[0]["cover"] == "cover.png")
        modes = {rel: stat.S_IMODE(os.stat(os.path.join(self.root(), rel)).st_mode)
                 for rel in ("bin/game", "payload/audio.wav", "payload", "empty", ".")}
        self.assertEqual(modes, {"bin/game": 0o755, "payload/audio.wav": 0o755,
                                 "payload": 0o755, "empty": 0o755, ".": 0o755})

    def test_external_cdn_cover_and_non_fatal_cover_failures(self):
        jpeg = b"\xff\xd8\xff\xe0" + bytes(24)
        self.srv.put("/cdn/hero.jpg", jpeg)
        abs_cover = self.srv.url("/cdn/hero.jpg")
        self.put_cart("/cdn-game.cmx", self.small, {**DEFAULT_MANIFEST, "name": "CDN", "cover": abs_cover})
        r = self.run_worker(self.srv.url("/cdn-game.cmx.json"))
        self.assertInstalled(r, self.small, cover="cover.jpg")
        with open(os.path.join(self.game_dir(), "cover.jpg"), "rb") as f:
            self.assertEqual(f.read(), jpeg)

        # Missing cover (404) is non-fatal and records a note.
        self.put_cart("/no-cov.cmx", self.small, {**DEFAULT_MANIFEST, "cover": "missing.png"})
        r_404 = self.run_worker(self.srv.url("/no-cov.cmx.json"))
        self.assertInstalled(r_404, self.small)
        self.assertIsNone(r_404.last["cover"])
        self.assertTrue(any("cover" in n for n in r_404.last["validation"]["meta"]["notes"]))

        # Invalid image magic (GIF) is non-fatal and records a note.
        self.srv.put("/bad.gif", b"GIF89a" + bytes(20))
        self.put_cart("/gif-cov.cmx", self.small, {**DEFAULT_MANIFEST, "cover": "bad.gif"})
        r_gif = self.run_worker(self.srv.url("/gif-cov.cmx.json"))
        self.assertInstalled(r_gif, self.small)
        self.assertIsNone(r_gif.last["cover"])
        self.assertTrue(any("PNG or JPEG" in n for n in r_gif.last["validation"]["meta"]["notes"]))

    def test_redirect_to_cmx_derives_cmx_json(self):
        self.srv.always("/latest-game", {"kind": "redirect", "to": "/game.cmx"})
        r = self.run_worker(self.srv.url("/latest-game"))
        self.assertInstalled(r, self.small)

    def test_progress_is_throttled(self):
        self.srv.always("/big.cmx", {"rate": 2 * MiB})
        r = self.run_worker(self.srv.url("/big.cmx.json"))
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
        self.assertInstalled(self.run_worker(self.srv.url("/game.cmx.json")), self.small)

    def test_redirect_chain_of_5(self):
        self.srv.script("/game.cmx", {"kind": "redirect_chain", "hops": 5})
        r = self.run_worker(self.srv.url("/game.cmx.json"))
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
        self.srv.script("/game.cmx.json", {"kind": "redirect", "to": self.srv.url("/other.cmx.json", host="cdn.example.com")})
        r = self.run_worker(self.srv.url("/game.cmx.json"), wrapper=cdn_wrapper)
        self.assertInstalled(r, self.other)
        self.assertIn("cdn.example.com", r.last["final_url"])

    def test_redirect_with_an_endless_body(self):
        # urllib reads a redirect's body to its end before following it;
        # this one has none, so that would never finish (or fill memory).
        self.srv.script("/game.cmx.json", {"kind": "redirect_body", "to": "/other.cmx.json"})
        r = self.run_worker(self.srv.url("/game.cmx.json"), stall=3)
        self.assertInstalled(r, self.other)
        self.assertLess(r.took, 3)

    def test_insecure_when_any_hop_is_http(self):
        self.assertTrue(self.run_worker(self.srv.url("/game.cmx.json")).last["insecure"])
        a = argparse.Namespace(url="https://example.com/g.cmx.json", id="x", library="/l", downloads="/d")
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
        self.put_cart("/sync.cmx", data)
        r = self.run_worker(self.srv.url("/sync.cmx.json"), wrapper=COUNT_SYNCS)
        self.assertInstalled(r, data)
        syncs = int(re.search(r"syncs (\d+)", r.stderr).group(1))
        self.assertGreaterEqual(syncs, len(data) // fetch.SYNC_EVERY)


class Standalone(FetchBase):
    def test_bare_install_and_later_sidecar_use_the_same_record(self):
        data = cart(cover=PNG)
        self.srv.put("/solo.cmx", data)
        url = self.srv.url("/solo.cmx")
        installed = self.run_worker(url)
        self.assertInstalled(installed, data, cover="cover.png")
        self.assertEqual(self.installed()["url"], url)
        self.assertEqual([r["path"] for r in self.srv.requests()],
                         ["/solo.cmx.json", "/solo.cmx"])
        current = ("--current-sha256", installed.last["sha256"], "--current-manifest-sha256",
                   installed.last["manifest_sha256"], "--current-etag", installed.last["etag"],
                   "--current-final-url", installed.last["final_url"])
        self.srv.clear()
        checked = self.run_worker(url, extra=("--check-update", *current))
        self.assertEqual(checked.last["status"], "up_to_date")
        self.assertIsNone(self.srv.requests("/solo.cmx.json")[0]["if_none_match"])
        self.assertEqual(self.srv.requests("/solo.cmx")[0]["if_none_match"], installed.last["etag"])

        self.srv.clear()
        sidecar = {**DEFAULT_MANIFEST, "name": "New title", "cover": "unavailable.jpg"}
        self.put_cart("/solo.cmx", data, sidecar)
        checked = self.run_worker(url, extra=("--check-update", *current))
        self.assertEqual(checked.last["status"], "update_available")
        self.assertEqual([r["path"] for r in self.srv.requests()], ["/solo.cmx.json"])
        updated = self.run_worker(url, extra=("--replace", *current))
        self.assertInstalled(updated, data, cover="cover.png")
        self.assertEqual(updated.last["validation"]["meta"]["name"], "New title")

    def test_bare_hardware_refusal_reads_only_metadata(self):
        requirements = {"graphics": {"gles": "3.1"}}
        obj = {**DEFAULT_MANIFEST, "hardware": requirements}
        data = cart(manifest=obj, cover=PNG)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            payload_start = z.infolist()[2].header_offset
        self.srv.put("/hardware.cmx", data)
        # The server withholds everything after the manifest and cover.
        self.srv.script("/hardware.cmx", {"kind": "short", "after": payload_start})
        result = self.run_worker(self.srv.url("/hardware.cmx"), extra=(
            "--hardware-profile", '{"graphics":{"gles":"2.0"}}'))
        self.assertFailed(result, "invalid_cart")
        self.assertEqual(result.error["reason"], "hardware_graphics")
        self.assertEqual(result.last["validation"]["manifest"]["hardware"], requirements)
        self.assertEqual(result.last["validation"]["meta"]["cover"], "cover.png")
        self.assertNotIn("downloading", result.states())
        self.assertFalse(os.path.exists(self.part()))

    def test_probe_fallback_and_failures(self):
        data = cart()
        self.srv.put("/probe.cmx", data)
        url = self.srv.url("/probe.cmx")
        for response in ({"kind": "status", "code": 403}, {"kind": "status", "code": 410},
                         {"kind": "html"}, {}, {"content_type": "application/json"}):
            with self.subTest(response=response):
                self.srv.put("/probe.cmx.json", b'{"error":"missing"}' if not response else b"Not Found")
                self.srv.script("/probe.cmx.json", response)
                checked = self.run_worker(url, extra=("--check-update",))
                self.assertEqual(checked.state, "checked", checked)
                self.assertIsNone(checked.last["sha256"])
                self.assertIsNone(self.srv.requests("/probe.cmx")[-1]["range"])
        for data, fault, kind in ((b'{"couchmix":1}', {}, "invalid_cart"),
                                  (b"{bad", {}, "invalid_cart"),
                                  (b"", {"kind": "status", "code": 500}, "publisher_unavailable")):
            self.srv.clear()
            self.srv.put("/probe.cmx.json", data)
            self.srv.script("/probe.cmx.json", fault)
            self.assertFailed(self.run_worker(url), kind)
            self.assertFalse(self.srv.requests("/probe.cmx"))

    def test_signed_url_checks_only_the_manifest_prefix(self):
        data = cart(cover=PNG, files=[("payload/blob", bytes(MiB))], compression=zipfile.ZIP_STORED)
        self.srv.put("/signed.cmx", data)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            cover_start = z.getinfo("cover.png").header_offset
        self.srv.always("/signed.cmx", {"kind": "stall", "after": cover_start, "seconds": 5})
        r = self.run_worker(self.srv.url("/signed.cmx?token=1"), extra=("--check-update",), stall=1)
        self.assertEqual(r.state, "checked", r)
        self.assertEqual([(req["path"], req["method"], req["range"]) for req in self.srv.requests()],
                         [("/signed.cmx", "GET", None)])

    def test_opaque_one_shot_install(self):
        data = cart(cover=PNG)
        self.srv.put("/download", data)
        self.srv.script("/download", {}, {"kind": "status", "code": 403})
        r = self.run_worker(self.srv.url("/download?ticket=abc"))
        self.assertInstalled(r, data, cover="cover.png")
        self.assertEqual(len(self.srv.requests()), 1)

    def test_bare_resume_validates_the_resource_and_reuses_the_partial(self):
        data = cart(cover=PNG, files=[("payload/blob", bytes(MiB))], compression=zipfile.ZIP_STORED)
        self.srv.put("/resume.cmx", data)
        url = self.srv.url("/resume.cmx")
        self.srv.script("/resume.cmx", {"kind": "short", "after": 100_000})
        self.assertFailed(self.run_worker(url), "interrupted", state="interrupted")
        self.srv.clear()
        self.srv.script("/resume.cmx", {}, {"kind": "short", "after": 50_000})
        interrupted = self.run_worker(url)
        self.assertFailed(interrupted, "interrupted", state="interrupted")
        metadata = next(line for line in interrupted.lines if line["state"] == "metadata")
        self.assertEqual((metadata["cover"], metadata["meta"]["cover"]), ("cover.png", "cover.png"))
        with open(os.path.join(self.game_dir(), "cover.png"), "rb") as saved:
            self.assertEqual(saved.read(), PNG)
        self.assertEqual([req["range"] for req in self.srv.requests("/resume.cmx")], [None, "bytes=100000-"])
        self.srv.clear()
        resumed = self.run_worker(url)
        self.assertInstalled(resumed, data, cover="cover.png")
        self.assertEqual([req["range"] for req in self.srv.requests("/resume.cmx")], [None, "bytes=150000-"])
        self.assertEqual(resumed.last["etag"], self.srv.files["/resume.cmx"]["etag"])

    def test_bare_restart_reads_current_release_and_payload_together(self):
        for extra in (0, 100):
            with self.subTest(extra=extra):
                path = f"/moving-{extra}.cmx"
                url = self.srv.url(path)
                first = big_cart(MiB, manifest={**DEFAULT_MANIFEST, "release": 1})
                second = big_cart(MiB + extra, manifest={**DEFAULT_MANIFEST, "release": 2})
                self.assertEqual(len(second) - len(first), extra)
                self.srv.put(path, first)
                self.srv.script(path, {"kind": "short", "after": 100_000})
                self.assertFailed(self.run_worker(url), "interrupted", state="interrupted")
                # The metadata request still sees release 1. The range request
                # and all subsequent requests are redirected to release 2.
                self.srv.clear()
                self.srv.put("/current.cmx", second)
                self.srv.script(path, {})
                self.srv.always(path, {"kind": "redirect", "to": "/current.cmx"})
                result = self.run_worker(url)
                self.assertInstalled(result, second)
                self.assertEqual(result.last["release"], 2)
                self.assertEqual(result.last["etag"], self.srv.files["/current.cmx"]["etag"])
                self.assertEqual([req["range"] for req in self.srv.requests(path)], [None, "bytes=100000-", None])

    def test_changed_contract_rejected_before_payload(self):
        data = cart(files=[("payload/blob", bytes(MiB))], compression=zipfile.ZIP_STORED)
        self.put_cart("/disagree.cmx", data, {**DEFAULT_MANIFEST, "id": "com.example.other"})
        self.srv.always("/disagree.cmx", {"kind": "stall", "after": 4096, "seconds": 5})
        r = self.run_worker(self.srv.url("/disagree.cmx"), stall=1)
        self.assertFailed(r, "invalid_cart")
        self.assertEqual(r.error["reason"], "manifest_mismatch")
        self.assertFalse(os.path.exists(self.part()))

    def test_bare_update_tracks_manifest_changes(self):
        url = self.srv.url("/updates.cmx")
        first = cart(manifest={**DEFAULT_MANIFEST, "release": 2})
        self.srv.put("/updates.cmx", first)
        installed = self.run_worker(url)
        self.assertInstalled(installed, first)
        args = ("--check-update", "--current-release", "2", "--current-sha256", installed.last["sha256"],
                "--current-manifest-sha256", installed.last["manifest_sha256"])
        for release, name, expected in ((2, DEFAULT_MANIFEST["name"], "up_to_date"),
                                        (2, "Renamed", "update_available"),
                                        (1, "Older", "up_to_date"),
                                        (3, "New", "update_available")):
            with self.subTest(release=release, name=name):
                self.srv.put("/updates.cmx", cart(manifest={**DEFAULT_MANIFEST, "release": release, "name": name},
                                                  files=[("extra", b"also changed")]))
                checked = self.run_worker(url, extra=args)
                self.assertEqual(checked.last["status"], expected)
                self.assertEqual(bool(checked.last.get("rollback_ignored")), release < 2)


class HttpErrors(FetchBase):
    def test_not_found(self):
        for code in (404, 410):
            self.srv.script("/game.cmx.json", {"kind": "status", "code": code})
            self.assertFailed(self.run_worker(self.srv.url("/game.cmx.json")), "not_found")
        self.assertFailed(self.run_worker(self.srv.url("/nothing-here.cmx.json")), "not_found")
        self.retry_ok("/game.cmx.json", self.small)

    def test_access_denied(self):
        self.assertFailed(self.run_worker(self.srv.url("/game.cmx.json"), allow_private=False), "access_denied")
        for code in (401, 403):
            self.srv.script("/game.cmx.json", {"kind": "status", "code": code})
            self.assertFailed(self.run_worker(self.srv.url("/game.cmx.json")), "access_denied")
        self.retry_ok("/game.cmx.json", self.small)

    def test_server_errors(self):
        for code in (500, 502, 503):
            self.srv.script("/game.cmx.json", {"kind": "status", "code": code})
            self.assertFailed(self.run_worker(self.srv.url("/game.cmx.json")), "publisher_unavailable")
        self.retry_ok("/game.cmx.json", self.small)

    def test_rate_limited_with_retry_after(self):
        self.srv.script("/game.cmx.json", {"kind": "status", "code": 429, "retry_after": 30})
        r = self.run_worker(self.srv.url("/game.cmx.json"))
        self.assertFailed(r, "publisher_unavailable")
        self.assertEqual(r.error["retry_after"], 30)
        self.srv.script("/game.cmx.json", {"kind": "status", "code": 503, "retry_after": 5})
        self.assertEqual(self.run_worker(self.srv.url("/game.cmx.json")).error["retry_after"], 5)
        self.retry_ok("/game.cmx.json", self.small)

    def test_connection_dropped(self):
        self.srv.script("/game.cmx.json", {"kind": "drop"})
        self.assertFailed(self.run_worker(self.srv.url("/game.cmx.json")), "publisher_unavailable")
        self.retry_ok("/game.cmx.json", self.small)

    def test_connection_refused(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        self.assertFailed(self.run_worker(f"http://127.0.0.1:{port}/game.cmx.json"), "publisher_unavailable")

    def test_slow_to_answer(self):
        self.srv.script("/game.cmx.json", {"kind": "delay", "delay": 10})
        r = self.run_worker(self.srv.url("/game.cmx.json"), stall=1.5)
        self.assertFailed(r, "publisher_unavailable")
        self.assertLess(r.took, 6)
        self.retry_ok("/game.cmx.json", self.small)

    def test_a_delay_under_the_deadline_is_fine(self):
        self.srv.script("/game.cmx.json", {"kind": "delay", "delay": 1})
        self.assertInstalled(self.run_worker(self.srv.url("/game.cmx.json"), stall=3), self.small)


class Redirects(FetchBase):
    def test_too_many(self):
        self.srv.script("/game.cmx.json", {"kind": "redirect_chain", "hops": 6})
        r = self.run_worker(self.srv.url("/game.cmx.json"))
        self.assertFailed(r, "too_many_redirects")
        self.assertIn("more than 5", r.error["detail"])
        self.retry_ok("/game.cmx.json", self.small)

    def test_loop(self):
        self.srv.always("/game.cmx.json", {"kind": "redirect_loop"})
        self.assertFailed(self.run_worker(self.srv.url("/game.cmx.json")), "too_many_redirects")
        self.assertLessEqual(len(self.srv.requests("/game.cmx.json")), 6)

    def test_to_ftp_or_file(self):
        self.srv.script("/game.cmx.json", {"kind": "redirect_ftp"})
        r = self.run_worker(self.srv.url("/game.cmx.json"))
        self.assertFailed(r, "too_many_redirects")
        self.assertIn("ftp", r.error["detail"])
        self.srv.script("/game.cmx.json", {"kind": "redirect", "to": "file:///etc/passwd"})
        self.assertFailed(self.run_worker(self.srv.url("/game.cmx.json")), "too_many_redirects")
        self.srv.script("/game.cmx.json", {"kind": "redirect", "to": "data:text/plain,hi"})
        self.assertFailed(self.run_worker(self.srv.url("/game.cmx.json")), "too_many_redirects")

    def test_redirect_to_a_dead_host(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        self.srv.script("/game.cmx.json", {"kind": "redirect", "to": f"http://127.0.0.1:{port}/x.cmx.json"})
        self.assertFailed(self.run_worker(self.srv.url("/game.cmx.json")), "publisher_unavailable")


class NotACart(FetchBase):
    def test_web_page(self):
        self.srv.script("/game.cmx.json", {"kind": "html"})
        r = self.run_worker(self.srv.url("/game.cmx.json"))
        self.assertFailed(r, "not_a_cart")
        self.assertIn("web page", r.error["detail"])
        self.assertFalse(os.path.exists(self.part()))
        self.retry_ok("/game.cmx.json", self.small)

    def test_html_without_content_type(self):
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

    def test_refused_bare_manifest_supplies_game_details(self):
        obj = {**DEFAULT_MANIFEST, "runtime": "couchmix-2", "creator": "A Studio"}
        self.srv.put("/standalone.cmx", cart(manifest=obj))
        r = self.run_worker(self.srv.url("/standalone.cmx"))
        self.assertFailed(r, "invalid_cart")
        validation = r.last["validation"]
        self.assertEqual(validation["reason"], "runtime_unsupported")
        self.assertEqual(validation["manifest"], obj)
        self.assertEqual(validation["meta"]["name"], obj["name"])
        self.assertEqual(validation["meta"]["creator"], obj["creator"])

    def test_the_cart_rules(self):
        # Runtime unsupported caught upfront from .cmx.json without downloading .cmx.
        self.put_cart("/rt2.cmx", self.small, {**DEFAULT_MANIFEST, "runtime": "couchmix-2"})
        r = self.run_worker(self.srv.url("/rt2.cmx.json"))
        self.assertFailed(r, "invalid_cart")
        self.assertEqual(r.error["reason"], "runtime_unsupported")
        self.assertEqual(self.srv.requests("/rt2.cmx"), [])
        self.assertEqual(os.listdir(self.game_dir()), [])

        # Symlink inside .cmx caught at validate time.
        self.put_cart("/sym.cmx", cart(files=[("payload/l", b"/etc/passwd", stat.S_IFLNK | 0o777)]))
        r2 = self.run_worker(self.srv.url("/sym.cmx.json"))
        self.assertFailed(r2, "invalid_cart")
        self.assertEqual(r2.error["reason"], "bad_tree")
        self.assertEqual(os.listdir(self.game_dir()), [])

        # Missing required cart.sha256 refused upfront.
        bad_m = dict(DEFAULT_MANIFEST)
        bad_m["cart"] = {"url": "game.cmx"}
        self.srv.put("/nosha.cmx.json", json.dumps(bad_m).encode("utf-8"))
        r3 = self.run_worker(self.srv.url("/nosha.cmx.json"))
        self.assertFailed(r3, "invalid_cart")
        self.assertEqual(r3.error["reason"], "manifest_damaged")

    def test_content_length_too_small(self):
        # The server says fewer bytes than it sends: truncated .cmx triggers hash_mismatch / invalid_cart.
        self.put_cart("/trunc.cmx", self.small, size=None)
        self.srv.script("/trunc.cmx", {"kind": "wrong_length", "delta": -100})
        r = self.run_worker(self.srv.url("/trunc.cmx.json"))
        self.assertFailed(r, "invalid_cart")
        self.retry_ok("/trunc.cmx.json", self.small)


class TooLarge(FetchBase):
    def test_declared_size_over_cap(self):
        r = self.run_worker(self.srv.url("/big.cmx.json"), extra=["--caps", json.dumps({"cart_bytes": MiB})])
        self.assertFailed(r, "too_large")
        self.assertEqual(self.srv.requests("/big.cmx"), [])
        self.assertFalse(os.path.exists(self.part()))

    def test_content_length_over_cap(self):
        self.put_cart("/big-nosize.cmx", self.big, size=None)
        r = self.run_worker(self.srv.url("/big-nosize.cmx.json"), extra=["--caps", json.dumps({"cart_bytes": MiB})])
        self.assertFailed(r, "too_large")
        self.assertEqual(r.last["got"], 0)
        self.assertFalse(os.path.exists(self.part()))

    def test_chunked_over_cap(self):
        self.put_cart("/big-chunked.cmx", self.big, size=None)
        self.srv.script("/big-chunked.cmx", {"kind": "chunked"})
        r = self.run_worker(self.srv.url("/big-chunked.cmx.json"), extra=["--caps", json.dumps({"cart_bytes": MiB})])
        self.assertFailed(r, "too_large")
        self.assertLessEqual(r.last["got"], MiB)
        self.assertFalse(os.path.exists(self.part()))


class Caps(FetchBase):
    def test_the_caps_given_are_the_validators(self):
        data = cart(files=[("payload/a.bin", os.urandom(4096))], compression=zipfile.ZIP_STORED)
        self.put_cart("/caps.cmx", data)
        r = self.run_worker(self.srv.url("/caps.cmx.json"), extra=["--caps", json.dumps({"entry_bytes": 1000})])
        self.assertFailed(r, "invalid_cart")
        self.assertEqual(r.error["reason"], "file_too_large")
        self.assertIn("the limit is 1000 bytes", r.error["detail"])
        self.assertFalse(os.path.exists(self.part()))
        caps = {"entry_bytes": 8192, "cart_bytes": len(data)}
        r = self.run_worker(self.srv.url("/caps.cmx.json"), extra=["--caps", json.dumps(caps)])
        self.assertInstalled(r, data)
        self.assertEqual(r.last["validation"]["unpacked_total"], 4096 + len(elf()))

    def test_max_bytes_is_the_downloads_and_the_validators(self):
        r = self.run_worker(self.srv.url("/big.cmx.json"), extra=["--caps", json.dumps({"cart_bytes": MiB})])
        self.assertFailed(r, "too_large")
        self.assertEqual(r.error["detail"], f"the cartridge is {validate.mib(len(self.big))}; the limit is 1 MiB")
        r = self.run_worker(self.srv.url("/big.cmx.json"), extra=["--caps", json.dumps({"cart_bytes": len(self.big)})])
        self.assertInstalled(r, self.big)


class Verifying(FetchBase):
    def test_says_how_far_it_has_got(self):
        r = self.run_worker(self.srv.url("/big.cmx.json"), extra=["--progress-every", "0"])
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
        self.srv.script("/big.cmx", {"kind": "short", "after": 3_000_000})
        r = self.run_worker(self.srv.url("/big.cmx.json"))
        self.assertEqual(r.kind, "interrupted")
        r = self.run_worker(self.srv.url("/big.cmx.json"), stall=1.0, wrapper=SLOW_HASH)
        self.assertInstalled(r, self.big)
        self.assertGreater(r.took, 2.0)
        self.assertEqual(self.srv.requests("/big.cmx")[-1]["range"], "bytes=3000000-")
        lines = [ln for ln in r.lines if ln["state"] == "verifying"]
        self.assertEqual(lines[-1]["checked"], lines[-1]["to_check"])
        self.assertEqual(lines[-1]["to_check"], 3 * len(self.big), "a pass to hash it, the check, the unpacking")

    def test_paced_while_a_game_is_in_front(self):
        flag = os.path.join(self.tmp, "game-front")
        open(flag, "w").close()
        slow = ["--front-flag", flag, "--slow-rate", str(MiB)]
        t = {}

        def on_line(p, msg):
            if msg["state"] == "verifying":
                t.setdefault("start", time.monotonic())

        r = self.run_worker(self.srv.url("/big.cmx.json"), extra=slow, on_line=on_line)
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

        r = self.run_worker(self.srv.url("/big.cmx.json"), extra=["--front-flag", flag, "--slow-rate", str(MiB // 4)],
                            on_line=gone)
        self.assertInstalled(r, self.big)
        self.assertLess(time.monotonic() - t["start"], 2.5, "16 s at the slow rate")


class Install(FetchBase):
    """The install's steps, each durable before the next: unpack to
    root.part, rename it to root, write manifest.json and installed.json,
    delete the archive. A worker killed at any of them leaves what the next
    one, or the supervisor (test_library_store), puts right."""

    def test_killed_while_unpacking(self):
        r = self.run_worker(self.srv.url("/big.cmx.json"), wrapper=DIES_UNPACKING)
        self.assertEqual(r.rc, 9)
        self.assertTrue(os.path.isdir(self.root() + ".part"))
        self.assertFalse(os.path.lexists(self.root()))
        self.assertEqual(os.path.getsize(self.part()), len(self.big), "the whole part, kept")
        # The next worker takes the half tree away and installs from the
        # part it has, without downloading it again.
        r = self.run_worker(self.srv.url("/big.cmx.json"))
        self.assertInstalled(r, self.big)
        self.assertEqual(self.srv.requests("/big.cmx")[-1]["range"], f"bytes={len(self.big)}-")

    def test_killed_after_the_rename(self):
        # root, but no installed.json: half an install, not an install.
        r = self.run_worker(self.srv.url("/big.cmx.json"), wrapper=DIES_AFTER_THE_RENAME)
        self.assertEqual(r.rc, 9)
        self.assertTrue(os.path.isdir(self.root()))
        self.assertFalse(os.path.exists(os.path.join(self.game_dir(), "installed.json")))
        r = self.run_worker(self.srv.url("/big.cmx.json"))
        self.assertInstalled(r, self.big)

    def test_killed_after_installed_json(self):
        # An install: the supervisor adopts it from installed.json, and
        # deletes the archive the worker didn't get to.
        r = self.run_worker(self.srv.url("/big.cmx.json"), wrapper=DIES_AFTER_INSTALLED_JSON)
        self.assertEqual(r.rc, 9)
        self.assertTree(self.big)
        inst = self.installed()
        self.assertEqual((inst["size"], inst["sha256"]), (len(self.big), hashlib.sha256(self.big).hexdigest()))
        self.assertTrue(inst["validation"]["ok"])
        self.assertTrue(os.path.exists(self.part()))
        # A worker started anyway is turned away rather than unpack over it.
        r = self.run_worker(self.srv.url("/big.cmx.json"))
        self.assertEqual((r.state, r.kind), ("interrupted", "interrupted"), r)
        self.assertIn("installed already", r.error["detail"])
        self.assertTree(self.big)

    def test_temp_files_from_a_killed_worker(self):
        url, gid = self.game(self.srv.url("/game.cmx.json"))
        self.gid = gid
        os.makedirs(os.path.join(self.root() + ".part", "payload"))
        with open(os.path.join(self.game_dir(), "installed.json.tmp-99"), "w") as f:
            f.write("{")
        self.assertInstalled(self.run_worker(url), self.small)

    @unittest.skipUnless(SMALLFS, "needs a small tmpfs (COUCHMIX_TEST_SMALLFS)")
    def test_no_room_to_unpack(self):
        d = tempfile.mkdtemp(dir=SMALLFS)
        self.addCleanup(shutil.rmtree, d, True)
        self.lib, self.dl = os.path.join(d, "library"), os.path.join(d, "downloads")
        os.makedirs(self.lib)
        data = cart(files=[("payload/a.bin", bytes(10 * MiB)), ("payload/b.bin", bytes(10 * MiB))])
        self.assertLess(len(data), 100_000)
        self.put_cart("/zeros.cmx", data)
        r = self.run_worker(self.srv.url("/zeros.cmx.json"))
        self.assertFailed(r, "no_space")
        unpacked = 20 * MiB + len(elf()) + 3 * 4096
        self.assertEqual(r.error["need"], unpacked)
        self.assertIn("unpacks to 20 MiB", r.error["detail"])
        self.assertEqual(os.path.getsize(self.part()), len(data))
        self.assertTrue(os.path.exists(self.sidecar()))
        self.assertEqual(os.listdir(self.game_dir()), [])

    @unittest.skipUnless(SMALLFS, "needs a small tmpfs (COUCHMIX_TEST_SMALLFS)")
    def test_no_room_for_many_small_files(self):
        d = tempfile.mkdtemp(dir=SMALLFS)
        self.addCleanup(shutil.rmtree, d, True)
        self.lib, self.dl = os.path.join(d, "library"), os.path.join(d, "downloads")
        os.makedirs(self.lib)
        data = cart(files=[(f"payload/{i}", b"x") for i in range(5000)], compression=zipfile.ZIP_STORED)
        self.put_cart("/many.cmx", data)
        r = self.run_worker(self.srv.url("/many.cmx.json"))
        self.assertFailed(r, "no_space")
        unpacked = 5000 + len(elf())
        self.assertEqual(r.error["need"], unpacked + 5001 * 4096)
        self.assertIn("the game unpacks to", r.error["detail"])
        self.assertEqual(os.path.getsize(self.part()), len(data))
        self.assertEqual(os.listdir(self.game_dir()), [])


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
        r = self.run_worker(self.srv.url("/game.cmx.json"), reserve=free + 100 * MiB)
        self.assertFailed(r, "no_space")
        self.assertEqual(r.last["got"], 0)
        self.assertEqual(self.srv.requests("/game.cmx.json"), [])

    def test_size_plus_reserve_checked_once_known(self):
        dl = self.quiet_disk()
        free = fetch.free_bytes(dl if os.path.isdir(dl) else self.tmp)
        # Room for the reserve but not the cart on top of it.
        r = self.run_worker(self.srv.url("/big.cmx.json"), reserve=free - 2 * MiB, downloads=dl)
        self.assertFailed(r, "no_space")
        self.assertEqual(r.last["got"], 0)
        self.assertEqual(len(self.srv.requests("/big.cmx")), 0)
        # What the launcher says: what it needs, and what's free.
        self.assertEqual(r.error["need"], len(self.big) + free - 2 * MiB)
        self.assertLess(abs(r.error["free"] - free), 64 * MiB)

    def test_a_resume_that_doesnt_fit_keeps_its_part(self):
        # Making room and resuming is cheaper than starting over.
        dl = self.quiet_disk()
        self.srv.script("/big.cmx", {"kind": "short", "after": 1_000_000})
        self.run_worker(self.srv.url("/big.cmx.json"), downloads=dl)
        free = fetch.free_bytes(dl)
        r = self.run_worker(self.srv.url("/big.cmx.json"), reserve=free - MiB, downloads=dl)
        self.assertFailed(r, "no_space")
        self.assertEqual(r.error["need"], len(self.big) - 1_000_000 + free - MiB)
        self.assertEqual(os.path.getsize(self.part()), 1_000_000)
        self.assertTrue(os.path.exists(self.sidecar()))
        r = self.run_worker(self.srv.url("/big.cmx.json"), downloads=dl)
        self.assertInstalled(r, self.big)
        self.assertEqual(self.srv.requests("/big.cmx")[-1]["range"], "bytes=1000000-")

    @unittest.skipUnless(SMALLFS, "needs a small tmpfs (COUCHMIX_TEST_SMALLFS)")
    def test_disk_fills_up(self):
        dl = tempfile.mkdtemp(dir=SMALLFS)
        try:
            free = fetch.free_bytes(dl)
            data = big_cart(free + 2 * MiB, seed=b"full")
            self.put_cart("/huge.cmx", data, size=None)
            # No Content-Length, no declared size, no reserve: only the write can find out.
            self.srv.script("/huge.cmx", {"kind": "chunked"})
            r = self.run_worker(self.srv.url("/huge.cmx.json"), downloads=dl)
            self.assertFailed(r, "no_space")
            self.assertGreater(r.last["got"], 0)
            self.assertEqual(os.listdir(dl), [], "the part is removed to give the space back")
        finally:
            shutil.rmtree(dl, ignore_errors=True)


@unittest.skipUnless(DNS, "needs the fake DNS server (COUCHMIX_TEST_DNS=1)")
class Dns(FetchBase):
    def test_host_not_found(self):
        r = self.run_worker("https://no-such-host.invalid/game.cmx.json")
        self.assertFailed(r, "host_not_found")
        self.assertIn("no-such-host.invalid", r.error["detail"])

    def test_resolver_failing_is_offline(self):
        self.assertFailed(self.run_worker("https://example.com/game.cmx.json"), "offline")

    def test_hung_lookup_hits_the_deadline(self):
        r = self.run_worker("https://stall.example.test/game.cmx.json", stall=1.5)
        self.assertFailed(r, "offline")
        self.assertLess(r.took, 6)

    def test_host_by_name(self):
        r = self.run_worker(self.srv.url("/game.cmx.json", host="carts.test"))
        self.assertInstalled(r, self.small)


class Tls(FetchBase):
    def test_tls_to_a_plain_http_server(self):
        url = self.srv.url("/game.cmx.json").replace("http://", "https://")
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
            tls.put("/game.cmx.json", cart_manifest_bytes(self.small, cart_url="game.cmx"))
            r = self.run_worker(tls.url("/game.cmx.json"))
            self.assertFailed(r, "secure_connection_failed")
            self.assertIn("certificate", r.error["detail"])
        finally:
            tls.stop()


@unittest.skipUnless(NONET, "needs a machine with no network route (COUCHMIX_TEST_NONET=1)")
class Offline(FetchBase):
    def test_no_route(self):
        self.assertFailed(self.run_worker("http://192.0.2.1/game.cmx.json"), "offline")


class Interrupted(FetchBase):
    def test_short_body_then_resume(self):
        self.srv.script("/big.cmx", {"kind": "short", "after": 1_000_000})
        r = self.run_worker(self.srv.url("/big.cmx.json"))
        self.assertFailed(r, "interrupted", state="interrupted")
        self.assertEqual(r.last["got"], 1_000_000)
        self.assertEqual(os.path.getsize(self.part()), 1_000_000)
        with open(self.sidecar()) as f:
            sc = json.load(f)
        self.assertEqual(sc["total"], len(self.big))
        r = self.retry_ok("/big.cmx.json", self.big)
        req = self.srv.requests("/big.cmx")[-1]
        self.assertEqual(req["range"], "bytes=1000000-")
        self.assertEqual(req["if_range"], self.srv.files["/big.cmx"]["etag"])
        first = [ln for ln in r.lines if ln["state"] == "downloading"][0]
        self.assertGreaterEqual(first["got"], 1_000_000)

    def test_stall_mid_body(self):
        self.srv.script("/big.cmx", {"kind": "stall", "after": 500_000, "seconds": 60})
        r = self.run_worker(self.srv.url("/big.cmx.json"), stall=1.5)
        self.assertFailed(r, "interrupted", state="interrupted")
        self.assertLess(r.took, 6)
        self.assertEqual(os.path.getsize(self.part()), 500_000)
        self.retry_ok("/big.cmx.json", self.big)

    def test_content_length_too_big(self):
        self.put_cart("/clbig.cmx", self.small, size=None)
        self.srv.script("/clbig.cmx", {"kind": "wrong_length", "delta": 100})
        r = self.run_worker(self.srv.url("/clbig.cmx.json"))
        self.assertFailed(r, "interrupted", state="interrupted")
        # The resume asks for bytes past the real end: 416, start over.
        self.retry_ok("/clbig.cmx.json", self.small)

    def test_resume_after_the_file_changed(self):
        self.put_cart("/v.cmx", self.big)
        self.srv.script("/v.cmx", {"kind": "short", "after": 1_000_000})
        r = self.run_worker(self.srv.url("/v.cmx.json"))
        self.assertEqual(r.kind, "interrupted")
        self.put_cart("/v.cmx", self.big2)  # a new release: new sha256 in .cmx.json
        r = self.run_worker(self.srv.url("/v.cmx.json"))
        self.assertInstalled(r, self.big2)

    def test_resume_against_a_server_that_ignores_if_range(self):
        self.put_cart("/v.cmx", self.big)
        self.srv.script("/v.cmx", {"kind": "short", "after": 1_000_000})
        self.run_worker(self.srv.url("/v.cmx.json"))
        # Same cart bytes, but server rotates ETag and ignores If-Range.
        self.srv.put("/v.cmx", self.big, etag='"new-etag"')
        self.srv.script("/v.cmx", {"ignore_if_range": True})
        r = self.run_worker(self.srv.url("/v.cmx.json"))
        self.assertInstalled(r, self.big)
        reqs = self.srv.requests("/v.cmx")
        self.assertEqual([q["range"] for q in reqs], [None, "bytes=1000000-", None])

    def test_resume_answer_longer_than_its_range(self):
        self.srv.script("/big.cmx", {"kind": "short", "after": 1_000_000})
        self.run_worker(self.srv.url("/big.cmx.json"))
        self.srv.script("/big.cmx", {"kind": "chunked", "extra": 5000})
        r = self.run_worker(self.srv.url("/big.cmx.json"))
        self.assertInstalled(r, self.big)
        reqs = self.srv.requests("/big.cmx")
        self.assertEqual([q["range"] for q in reqs], [None, "bytes=1000000-", None])

    def test_no_validator_means_no_resume(self):
        self.put_cart("/nv.cmx", self.big)
        self.srv.put("/nv.cmx", self.big, etag=None, last_modified=None)
        self.srv.script("/nv.cmx", {"kind": "short", "after": 1_000_000})
        self.run_worker(self.srv.url("/nv.cmx.json"))
        r = self.run_worker(self.srv.url("/nv.cmx.json"))
        self.assertInstalled(r, self.big)
        self.assertIsNone(self.srv.requests("/nv.cmx")[-1]["range"])

    def test_weak_etag_falls_back_to_last_modified(self):
        self.put_cart("/w.cmx", self.big, etag='W/"weak"')
        self.srv.script("/w.cmx", {"kind": "short", "after": 1_000_000})
        self.run_worker(self.srv.url("/w.cmx.json"))
        r = self.run_worker(self.srv.url("/w.cmx.json"))
        self.assertInstalled(r, self.big)
        req = self.srv.requests("/w.cmx")[-1]
        self.assertEqual(req["range"], "bytes=1000000-")
        self.assertEqual(req["if_range"], self.srv.files["/w.cmx"]["last_modified"])

    def test_server_without_range_support(self):
        self.srv.always("/big.cmx", {"no_range": True})
        self.srv.script("/big.cmx", {"kind": "short", "after": 1_000_000, "no_range": True})
        self.run_worker(self.srv.url("/big.cmx.json"))
        r = self.run_worker(self.srv.url("/big.cmx.json"))
        self.assertInstalled(r, self.big)

    def test_complete_part_is_verified_without_downloading_again(self):
        # Killed after the last byte, before the install: the part is whole.
        url, gid = self.game(self.srv.url("/big.cmx.json"))
        self.gid = gid
        os.makedirs(self.dl)
        with open(self.part(), "wb") as f:
            f.write(self.big)
        with open(self.sidecar(), "w") as f:
            json.dump({
                "url": url,
                "cart_url": self.srv.url("/big.cmx"),
                "expected_sha256": hashlib.sha256(self.big).hexdigest(),
                "cart_etag": self.srv.files["/big.cmx"]["etag"],
                "cart_last_modified": None,
                "total": len(self.big),
            }, f)
        r = self.run_worker(url)
        self.assertInstalled(r, self.big)
        self.assertEqual(self.srv.requests("/big.cmx")[-1]["range"], f"bytes={len(self.big)}-")

    def test_part_for_another_url_is_discarded(self):
        url, gid = self.game(self.srv.url("/game.cmx.json"))
        self.gid = gid
        os.makedirs(self.dl)
        with open(self.part(), "wb") as f:
            f.write(b"PK\x03\x04garbage")
        with open(self.sidecar(), "w") as f:
            json.dump({"url": "https://elsewhere.example/x.cmx.json", "cart_etag": '"x"', "total": 99}, f)
        self.assertInstalled(self.run_worker(url), self.small)
        self.assertIsNone(self.srv.requests("/game.cmx")[-1]["range"])

    def test_one_worker_per_game(self):
        self.srv.always("/big.cmx", {"rate": MiB})
        url, gid = self.game(self.srv.url("/big.cmx.json"))
        self.gid = gid
        cmd = [sys.executable, WORKER, "--url", url, "--id", gid, "--library", self.lib, "--downloads", self.dl,
               "--reserve", "0", "--allow-private"]
        first = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        try:
            self.assertEqual(json.loads(first.stdout.readline())["state"], "connecting")
            r = self.run_worker(self.srv.url("/big.cmx.json"))
            self.assertEqual((r.state, r.kind), ("interrupted", "interrupted"), r)
            self.assertIn("another download", r.error["detail"])
        finally:
            first.kill()
            first.wait()
            first.stdout.close()
        self.srv.always("/big.cmx", None)
        self.retry_ok("/big.cmx.json", self.big)

    def test_game_removed_mid_download(self):
        url, gid = self.game(self.srv.url("/game.cmx.json"))
        os.rmdir(os.path.join(self.lib, gid))
        cmd = [sys.executable, WORKER, "--url", url, "--id", gid, "--library", self.lib, "--downloads", self.dl,
               "--reserve", "0", "--allow-private"]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        last = json.loads(p.stdout.splitlines()[-1])
        self.assertEqual((last["state"], last["error"]["kind"]), ("interrupted", "interrupted"))


class Cancel(FetchBase):
    def test_cancel_mid_download_keeps_the_part(self):
        self.srv.always("/big.cmx", {"rate": MiB})
        sent = []

        def on_line(p, msg):
            if msg["state"] == "downloading" and msg["got"] > 300_000 and not sent:
                p.send_signal(signal.SIGTERM)
                sent.append(time.monotonic())

        r = self.run_worker(self.srv.url("/big.cmx.json"), on_line=on_line)
        self.assertEqual((r.state, r.rc), ("cancelled", 3), r)
        self.assertLess(time.monotonic() - sent[0], 1.0)
        self.assertGreater(os.path.getsize(self.part()), 300_000)
        self.assertEqual(os.path.getsize(self.part()), r.last["got"])
        self.assertTrue(os.path.exists(self.sidecar()))
        self.assertFalse(os.path.exists(self.root()))
        r = self.retry_ok("/big.cmx.json", self.big)
        self.assertTrue(self.srv.requests("/big.cmx")[-1]["range"])

    def test_cancel_while_verifying(self):
        def on_line(p, msg):
            if msg["state"] == "verifying":
                threading.Timer(0.3, p.send_signal, args=(signal.SIGTERM,)).start()

        r = self.run_worker(self.srv.url("/game.cmx.json"), on_line=on_line, wrapper=SLOW_VALIDATE)
        self.assertEqual((r.state, r.rc), ("cancelled", 3), r)
        self.assertLess(r.took, 4)
        self.assertTrue(os.path.exists(self.part()))
        self.assertFalse(os.path.exists(self.root()))
        self.retry_ok("/game.cmx.json", self.small)

    def test_cancel_while_unpacking(self):
        def on_line(p, msg):
            if msg["state"] == "verifying" and msg["checked"] >= len(self.big):
                threading.Timer(0.5, p.send_signal, args=(signal.SIGTERM,)).start()

        r = self.run_worker(self.srv.url("/big.cmx.json"), on_line=on_line, wrapper=SLOW_UNPACKING)
        self.assertEqual((r.state, r.rc), ("cancelled", 3), r)
        self.assertLess(r.took, 4)
        self.assertEqual(os.path.getsize(self.part()), len(self.big))
        self.assertEqual(os.listdir(self.game_dir()), [])
        self.retry_ok("/big.cmx.json", self.big)

    def test_cancel_while_connecting(self):
        self.srv.script("/game.cmx.json", {"kind": "delay", "delay": 20})

        def on_line(p, msg):
            if msg["state"] == "connecting":
                threading.Timer(0.5, p.send_signal, args=(signal.SIGTERM,)).start()

        r = self.run_worker(self.srv.url("/game.cmx.json"), stall=30, on_line=on_line)
        self.assertEqual(r.state, "cancelled", r)
        self.assertLess(r.took, 3)


class ManifestsAndUpdates(FetchBase):
    def make_manifest(self, cart_rel, cart_bytes, *, release=1, version="1.0.0", name="Manifest Game",
                      sha=None, size=True, cover=None):
        m = {
            **DEFAULT_MANIFEST,
            "name": name,
            "version": version,
            "creator": "Studio",
            "description": "Manifest game.",
        }
        if cover is not None:
            m["cover"] = cover
        return cart_manifest_bytes(
            cart_bytes, m,
            cart_url=cart_rel,
            release=release,
            sha256=sha,
            size="auto" if size is True else size,
        )

    def test_hardware_refusal_keeps_page_and_never_fetches_the_archive(self):
        requirements = {"graphics": {"gles": "3.1"}}
        obj = {**DEFAULT_MANIFEST, "hardware": requirements}
        self.put_cart("/new.cmx", cart(manifest=obj), {**obj, "cover": "page.png"})
        self.srv.put("/page.png", PNG)
        profile = json.dumps({"graphics": {"gles": "2.0"}, "memory_max_mb": 2048})
        result = self.run_worker(self.srv.url("/new.cmx.json"), extra=("--hardware-profile", profile))
        self.assertFailed(result, "invalid_cart")
        self.assertEqual(result.error["reason"], "hardware_graphics")
        validation = result.last["validation"]
        self.assertEqual(validation["manifest"]["hardware"], requirements)
        self.assertEqual(validation["meta"]["cover"], "cover.png")
        self.assertEqual(validation["meta"]["name"], DEFAULT_MANIFEST["name"])
        self.assertEqual(self.srv.requests("/new.cmx"), [])

    def test_resumed_download_checks_cached_manifest_on_this_console(self):
        url = self.srv.url("/resume.cmx.json")
        obj = {**DEFAULT_MANIFEST, "hardware": {"memory_mb": 2048}}
        self.put_cart("/resume.cmx", big_cart(MiB, manifest=obj), obj,
                      etag='"cart"', manifest_etag='"manifest"')
        self.srv.script("/resume.cmx", {"kind": "short", "after": 400_000})
        self.assertFailed(self.run_worker(url), "interrupted", state="interrupted")
        profile = json.dumps({"graphics": {}, "memory_max_mb": 1024})
        result = self.run_worker(url, extra=("--hardware-profile", profile))
        self.assertFailed(result, "invalid_cart")
        self.assertEqual(result.error["reason"], "hardware_memory")
        self.assertEqual(self.srv.requests("/resume.cmx.json")[-1]["if_none_match"], '"manifest"')
        self.assertEqual(len(self.srv.requests("/resume.cmx")), 1)

    def test_incompatible_update_is_hidden_and_installed_release_survives(self):
        original = {**DEFAULT_MANIFEST, "release": 1}
        installed = cart(manifest=original)
        self.put_cart("/original.cmx", installed, original, manifest_path="/stable.cmx.json")
        url = self.srv.url("/stable.cmx.json")
        first = self.run_worker(url)
        self.assertInstalled(first, installed)
        before = self.installed()
        new = {**DEFAULT_MANIFEST, "release": 2, "hardware": {"memory_mb": 4096}}
        self.put_cart("/new.cmx", cart(manifest=new), new, manifest_path="/stable.cmx.json")
        args = ("--hardware-profile", json.dumps({"memory_max_mb": 1024, "graphics": {}}),
                "--current-sha256", before["sha256"], "--current-manifest-sha256", before["manifest_sha256"],
                "--current-release", "1")
        checked = self.run_worker(url, extra=("--check-update", *args))
        self.assertEqual((checked.state, checked.last["status"]), ("checked", "up_to_date"))
        self.assertNotIn("etag", checked.last)
        updated = self.run_worker(url, extra=("--replace", *args))
        self.assertEqual(updated.state, "up_to_date")
        self.assertEqual(self.installed(), before)
        self.assertTree(installed)
        self.assertEqual(self.srv.requests("/new.cmx"), [])

    def test_recovered_probe_blocks_update_before_replacing_playable_release(self):
        original = {**DEFAULT_MANIFEST, "release": 1}
        installed = cart(manifest=original)
        self.put_cart("/original.cmx", installed, original, manifest_path="/stable.cmx.json")
        url = self.srv.url("/stable.cmx.json")
        self.assertInstalled(self.run_worker(url), installed)
        before = self.installed()
        new = {**DEFAULT_MANIFEST, "release": 2, "hardware": {"graphics": {"vulkan": "1.2"}}}
        self.put_cart("/later.cmx", big_cart(MiB, manifest=new), {**new, "cover": "new-art.png"},
                      manifest_path="/stable.cmx.json")
        self.srv.put("/new-art.png", PNG)
        context = os.path.join(self.tmp, "context.json")

        def reprobe(proc, line):
            if line["state"] == "downloading":
                fetch.write_json_atomic(context, {"hardware_profile": {"graphics": {"gles": "3.1"}}})

        result = self.run_worker(url, on_line=reprobe, extra=(
            "--replace", "--context", context, "--hardware-profile", '{"graphics":null}',
            "--current-sha256", before["sha256"], "--current-release", "1"))
        self.assertEqual(result.state, "up_to_date", result)
        self.assertEqual(self.installed(), before)
        self.assertTree(installed)
        self.assertFalse(os.path.exists(self.root() + ".part"))
        self.assertFalse(os.path.exists(os.path.join(self.game_dir(), "cover.new.png")))

    def test_manifest_download_and_relative_url(self):
        v1 = cart(files=[("payload/v1.txt", b"v1")], manifest={**DEFAULT_MANIFEST, "release": 1})
        self.srv.put("/sub/v1.cmx", v1)
        m_raw = self.make_manifest("v1.cmx", v1, release=1, version="1.0.0", name="Bundled")
        self.srv.put("/sub/v1.cmx.json", m_raw)

        r = self.run_worker(self.srv.url("/sub/v1.cmx.json"))
        self.assertInstalled(r, v1)
        inst = self.installed()
        self.assertEqual(inst["cart_url"], self.srv.url("/sub/v1.cmx"))
        self.assertEqual(inst["release"], 1)
        self.assertEqual(inst["sha256"], hashlib.sha256(v1).hexdigest())

    def test_manifest_omitted_cart_url_derives_sibling_cmx(self):
        v1 = cart(files=[("payload/derived.txt", b"d")], manifest={**DEFAULT_MANIFEST, "release": 1})
        self.srv.put("/rel/alpha.cmx", v1)
        self.srv.put("/rel/alpha.cmx.json", self.make_manifest(None, v1, release=1, name="Derived"))
        r = self.run_worker(self.srv.url("/rel/alpha.cmx.json"))
        self.assertInstalled(r, v1)
        self.assertEqual(self.installed()["cart_url"], self.srv.url("/rel/alpha.cmx"))

    def test_manifest_resume_and_restart_when_cart_changes(self):
        v1 = big_cart(2 * MiB, seed=b"bun1", manifest={**DEFAULT_MANIFEST, "release": 1})
        v2 = big_cart(2 * MiB, seed=b"bun2", manifest={**DEFAULT_MANIFEST, "release": 2})
        self.srv.put("/b1.cmx", v1)
        self.srv.put("/b2.cmx", v2)
        self.srv.put("/rel.cmx.json", self.make_manifest("b1.cmx", v1, release=1))
        self.srv.script("/b1.cmx", {"kind": "short", "after": 500_000})

        r = self.run_worker(self.srv.url("/rel.cmx.json"))
        self.assertFailed(r, "interrupted", state="interrupted")
        self.assertEqual(os.path.getsize(self.part()), 500_000)
        with open(self.sidecar()) as f:
            sc = json.load(f)
        self.assertEqual(sc["cart_url"], self.srv.url("/b1.cmx"))
        self.assertEqual(sc["expected_sha256"], hashlib.sha256(v1).hexdigest())

        # Normal resume finishes v1 from offset 500_000.
        r2 = self.run_worker(self.srv.url("/rel.cmx.json"))
        self.assertInstalled(r2, v1)
        self.assertEqual(self.srv.requests("/b1.cmx")[-1]["range"], "bytes=500000-")

        # Paused download where server updates manifest to b2.cmx -> discards old partial and installs v2.
        shutil.rmtree(self.game_dir())
        self.srv.clear()
        self.srv.put("/rel2.cmx.json", self.make_manifest("b1.cmx", v1, release=1))
        self.srv.script("/b1.cmx", {"kind": "short", "after": 400_000})
        r3 = self.run_worker(self.srv.url("/rel2.cmx.json"))
        self.assertFailed(r3, "interrupted", state="interrupted")

        self.srv.put("/rel2.cmx.json", self.make_manifest("b2.cmx", v2, release=2))
        r4 = self.run_worker(self.srv.url("/rel2.cmx.json"))
        self.assertInstalled(r4, v2)

    def test_hash_and_size_mismatch_refused(self):
        v1 = cart(manifest={**DEFAULT_MANIFEST, "release": 1})
        self.srv.put("/m.cmx", v1)
        self.srv.put("/badsha.cmx.json", self.make_manifest("m.cmx", v1, sha="0" * 64))
        r = self.run_worker(self.srv.url("/badsha.cmx.json"))
        self.assertFailed(r, "invalid_cart")
        self.assertEqual(r.error["reason"], "hash_mismatch")

        self.srv.put("/badsize.cmx.json", self.make_manifest("m.cmx", v1, size=len(v1) + 50))
        r2 = self.run_worker(self.srv.url("/badsize.cmx.json"))
        self.assertFailed(r2, "invalid_cart")
        self.assertEqual(r2.error["reason"], "hash_mismatch")

    def test_cart_url_ssrf_blocked_without_allow_private(self):
        v1 = cart(manifest={**DEFAULT_MANIFEST, "release": 1})
        self.srv.put("/ssrf.cmx", v1)
        self.srv.put("/public.cmx.json", self.make_manifest(self.srv.url("/ssrf.cmx"), v1))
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
            self.srv.url("/public.cmx.json", host="bundle.example"),
            allow_private=False,
            wrapper=ssrf_wrapper,
        )
        self.assertFailed(r, "access_denied")
        self.assertIn("non-public address", r.error["detail"])

    def test_replace_in_place_and_cover_swap(self):
        v1 = cart(files=[("payload/v.txt", b"1")], manifest={**DEFAULT_MANIFEST, "release": 1})
        v2 = cart(files=[("payload/v.txt", b"2")], manifest={**DEFAULT_MANIFEST, "release": 2})
        jpeg = b"\xff\xd8\xff\xe0" + bytes(20)
        self.srv.put("/c1.png", PNG)
        self.srv.put("/c2.jpg", jpeg)
        self.srv.put("/b1.cmx", v1)
        self.srv.put("/b2.cmx", v2)
        self.srv.put("/u.cmx.json", self.make_manifest("b1.cmx", v1, release=1, version="1.0", cover="c1.png"))
        rb1 = self.run_worker(self.srv.url("/u.cmx.json"))
        self.assertInstalled(rb1, v1, cover="cover.png")

        # Without --replace, installing again refuses.
        self.srv.put("/u.cmx.json", self.make_manifest("b2.cmx", v2, release=2, version="2.0", cover="c2.jpg"))
        ref = self.run_worker(self.srv.url("/u.cmx.json"))
        self.assertEqual((ref.state, ref.kind), ("interrupted", "interrupted"))
        self.assertIn("installed already", ref.error["detail"])

        # With --replace, swaps root, manifest.json, installed.json, and cover atomically.
        rb2 = self.run_worker(
            self.srv.url("/u.cmx.json"),
            extra=(
                "--replace",
                "--current-sha256", rb1.last["sha256"],
                "--current-release", "1",
            ),
        )
        self.assertInstalled(rb2, v2, cover="cover.jpg")
        self.assertEqual(self.installed()["release"], 2)
        self.assertEqual(self.installed()["validation"]["meta"]["version"], "2.0")

    def test_replace_crash_recovery_scenarios(self):
        v1 = cart(files=[("payload/v.txt", b"1")])
        v2 = cart(files=[("payload/v.txt", b"2")])
        self.put_cart("/c.cmx", v1, {**DEFAULT_MANIFEST, "name": "Crash", "version": "1.0"})
        r1 = self.run_worker(self.srv.url("/c.cmx.json"))
        self.assertInstalled(r1, v1)
        self.put_cart("/c.cmx", v2, {**DEFAULT_MANIFEST, "name": "Crash", "version": "2.0"})

        # (a) root.part + installed.json.new while old root still exists -> discards half unpack & installs v2
        os.makedirs(os.path.join(self.game_dir(), "root.part"), exist_ok=True)
        with open(os.path.join(self.game_dir(), "installed.json.new"), "w") as f:
            json.dump({"stale": True}, f)
        r2 = self.run_worker(self.srv.url("/c.cmx.json"), extra=("--replace",))
        self.assertInstalled(r2, v2)

        # (b) .root-old-* + root.part with no root -> restores old root, removes root.part, then updates
        old_backup = os.path.join(self.game_dir(), ".root-old-123")
        os.rename(self.root(), old_backup)
        os.makedirs(os.path.join(self.game_dir(), "root.part"), exist_ok=True)
        v3 = cart(files=[("payload/v.txt", b"3")])
        self.put_cart("/c.cmx", v3, {**DEFAULT_MANIFEST, "name": "Crash", "version": "3.0"})
        r3 = self.run_worker(self.srv.url("/c.cmx.json"), extra=("--replace",))
        self.assertInstalled(r3, v3)
        self.assertEqual(self.installed()["validation"]["meta"]["version"], "3.0")

        # (c) .root-old-* + new root + installed.json.new without root.part -> completes receipt swap in _recover_dir
        os.makedirs(os.path.join(self.game_dir(), ".root-old-456"), exist_ok=True)
        new_inst = {**self.installed(), "etag": '"recovered-etag"'}
        with open(os.path.join(self.game_dir(), "installed.json.new"), "w") as f:
            json.dump(new_inst, f)
        r_same = self.run_worker(
            self.srv.url("/c.cmx.json"),
            extra=("--replace", "--current-sha256", r3.last["sha256"]),
        )
        self.assertEqual(r_same.state, "up_to_date")
        self.assertEqual(self.installed()["etag"], '"recovered-etag"')
        self.assertFalse(any(n.startswith(".root-old-") for n in os.listdir(self.game_dir())))

    def test_replace_up_to_date_short_circuit_and_rollback_refusal(self):
        v1 = cart(files=[("payload/v.txt", b"1")], manifest={**DEFAULT_MANIFEST, "release": 5})
        v2 = cart(files=[("payload/v.txt", b"2")], manifest={**DEFAULT_MANIFEST, "release": 4})
        self.srv.put("/v1.cmx", v1)
        self.srv.put("/v2.cmx", v2)
        self.srv.put("/idx.cmx.json", self.make_manifest("v1.cmx", v1, release=5))
        r1 = self.run_worker(self.srv.url("/idx.cmx.json"))
        self.assertInstalled(r1, v1)

        # Matching sha256 short-circuits without fetching v1.cmx again.
        before_reqs = len(self.srv.requests("/v1.cmx"))
        r_utd = self.run_worker(
            self.srv.url("/idx.cmx.json"),
            extra=("--replace", "--current-sha256", r1.last["sha256"], "--current-release", "5"),
        )
        self.assertEqual((r_utd.rc, r_utd.state), (0, "up_to_date"))
        self.assertEqual(len(self.srv.requests("/v1.cmx")), before_reqs)

        # Rollback (release 4 < 5) is refused before touching installed root.
        self.srv.put("/idx.cmx.json", self.make_manifest("v2.cmx", v2, release=4))
        r_rb = self.run_worker(
            self.srv.url("/idx.cmx.json"),
            extra=("--replace", "--current-sha256", r1.last["sha256"], "--current-release", "5"),
        )
        self.assertEqual((r_rb.state, r_rb.kind, r_rb.error["reason"]), ("failed", "invalid_cart", "rollback"))
        self.assertTree(v1)

    def test_check_update_modes(self):
        v1 = cart(files=[("payload/v.txt", b"1")], manifest={**DEFAULT_MANIFEST, "release": 2})
        v2 = cart(files=[("payload/v.txt", b"2")], manifest={**DEFAULT_MANIFEST, "release": 3})
        sha1 = hashlib.sha256(v1).hexdigest()
        self.srv.put("/v1.cmx", v1)
        self.srv.put("/v2.cmx", v2)
        self.srv.put("/b.cmx.json", self.make_manifest("v1.cmx", v1, release=2, version="1.0"), etag='"b-e1"')

        # 304 -> up_to_date
        r = self.run_worker(
            self.srv.url("/b.cmx.json"),
            extra=("--check-update",
                   "--current-sha256", sha1, "--current-etag", '"b-e1"', "--current-release", "2"),
        )
        self.assertEqual((r.rc, r.state, r.last["status"]), (0, "checked", "up_to_date"))

        # 200 with newer release/hash -> update_available
        self.srv.put("/b.cmx.json", self.make_manifest("v2.cmx", v2, release=3, version="2.0"), etag='"b-e2"')
        r = self.run_worker(
            self.srv.url("/b.cmx.json"),
            extra=("--check-update",
                   "--current-sha256", sha1, "--current-etag", '"b-e1"', "--current-release", "2"),
        )
        self.assertEqual((r.rc, r.last["status"], r.last["version"], r.last["release"], r.last["size"]),
                         (0, "update_available", "2.0", 3, len(v2)))

        # 200 with same sha256 -> up_to_date
        self.srv.put("/b.cmx.json", self.make_manifest("v1.cmx", v1, release=3, version="1.0"), etag='"b-e3"')
        r = self.run_worker(
            self.srv.url("/b.cmx.json"),
            extra=("--check-update",
                   "--current-sha256", sha1, "--current-etag", '"b-e1"', "--current-release", "2"),
        )
        self.assertEqual((r.rc, r.last["status"]), (0, "up_to_date"))

        # 200 with older release -> up_to_date + rollback_ignored=True
        self.srv.put("/b.cmx.json", self.make_manifest("v2.cmx", v2, release=1, version="0.9"), etag='"b-e4"')
        r = self.run_worker(
            self.srv.url("/b.cmx.json"),
            extra=("--check-update",
                   "--current-sha256", sha1, "--current-etag", '"b-e1"', "--current-release", "2"),
        )
        self.assertEqual((r.rc, r.last["status"], r.last.get("rollback_ignored")),
                         (0, "up_to_date", True))

        # 200 with omitted release when installed has release=2 -> rollback_ignored=True
        self.srv.put("/b.cmx.json", self.make_manifest("v2.cmx", v2, release=None, version="2.0"), etag='"b-e5"')
        r = self.run_worker(
            self.srv.url("/b.cmx.json"),
            extra=("--check-update",
                   "--current-sha256", sha1, "--current-etag", '"b-e1"', "--current-release", "2"),
        )
        self.assertEqual((r.rc, r.last["status"], r.last.get("rollback_ignored")),
                         (0, "up_to_date", True))

        # HTTP 500 -> failed
        self.srv.script("/b.cmx.json", {"kind": "status", "code": 500})
        r = self.run_worker(
            self.srv.url("/b.cmx.json"),
            extra=("--check-update",),
        )
        self.assertEqual((r.state, r.kind), ("failed", "publisher_unavailable"))

    def test_manifest_only_update_detected_and_applied(self):
        v1 = cart(files=[("payload/v.txt", b"same-cart")], manifest={**DEFAULT_MANIFEST, "release": 1})
        self.srv.put("/mo/game.cmx", v1)
        self.srv.put("/mo/game.cmx.json", self.make_manifest("game.cmx", v1, release=1, version="1.0"))
        r1 = self.run_worker(self.srv.url("/mo/game.cmx.json"))
        self.assertInstalled(r1, v1)
        man_sha1 = r1.last["manifest_sha256"]
        self.assertTrue(man_sha1)

        # Edit ONLY .cmx.json (same .cmx bytes, new version & cover).
        self.srv.put("/mo/art.png", PNG)
        self.srv.put("/mo/game.cmx.json", self.make_manifest(
            "game.cmx", v1, release=1, version="1.1", cover="art.png",
        ))
        rc = self.run_worker(
            self.srv.url("/mo/game.cmx.json"),
            extra=(
                "--check-update",
                "--current-sha256", r1.last["sha256"],
                "--current-manifest-sha256", man_sha1,
                "--current-release", "1",
            ),
        )
        self.assertEqual((rc.rc, rc.last["status"], rc.last["version"]), (0, "update_available", "1.1"))

        ru = self.run_worker(
            self.srv.url("/mo/game.cmx.json"),
            extra=(
                "--replace",
                "--current-sha256", r1.last["sha256"],
                "--current-manifest-sha256", man_sha1,
                "--current-release", "1",
            ),
        )
        self.assertInstalled(ru, v1, cover="cover.png")
        self.assertEqual(self.installed()["validation"]["meta"]["version"], "1.1")
        self.assertNotEqual(ru.last["manifest_sha256"], man_sha1)

        # Dropping release on a subsequent replace is refused as a rollback.
        self.srv.put("/mo/game.cmx.json", self.make_manifest("game.cmx", v1, release=None, version="1.2"))
        rb = self.run_worker(
            self.srv.url("/mo/game.cmx.json"),
            extra=(
                "--replace",
                "--current-sha256", ru.last["sha256"],
                "--current-manifest-sha256", ru.last["manifest_sha256"],
                "--current-release", "1",
            ),
        )
        self.assertEqual((rb.state, rb.kind, rb.error["reason"]), ("failed", "invalid_cart", "rollback"))

    def test_failed_check_update_preserves_paused_partial(self):
        v1 = big_cart(512 * 1024, seed=b"keep-part", manifest={**DEFAULT_MANIFEST, "release": 1})
        self.srv.put("/kp/v1.cmx", v1)
        self.srv.put("/kp/v1.cmx.json", self.make_manifest("v1.cmx", v1, release=1))
        self.srv.script("/kp/v1.cmx", {"kind": "short", "after": 120_000})
        r = self.run_worker(self.srv.url("/kp/v1.cmx.json"))
        self.assertFailed(r, "interrupted", state="interrupted")
        self.assertEqual(os.path.getsize(self.part()), 120_000)

        # Malformed manifest during --check-update must NOT delete .part or .json.
        self.srv.put("/kp/v1.cmx.json", b"{not valid json")
        rc = self.run_worker(
            self.srv.url("/kp/v1.cmx.json"),
            extra=("--check-update",),
        )
        self.assertEqual((rc.state, rc.kind), ("failed", "invalid_cart"))
        self.assertEqual(os.path.getsize(self.part()), 120_000)
        self.assertTrue(os.path.exists(self.sidecar()))

    def test_recover_dir_preserves_receipt_and_backup_on_replace_failure(self):
        v1 = cart(files=[("payload/v.txt", b"1")])
        self.put_cart("/rec.cmx", v1, {**DEFAULT_MANIFEST, "name": "Rec", "version": "1.0"})
        r = self.run_worker(self.srv.url("/rec.cmx.json"))
        self.assertInstalled(r, v1)

        backup = os.path.join(self.game_dir(), ".root-old-100")
        os.makedirs(backup, exist_ok=True)
        inst_new = os.path.join(self.game_dir(), "installed.json.new")
        with open(inst_new, "w") as f:
            json.dump({"staged": True}, f)

        a = argparse.Namespace(
            url=urls.normalize(self.srv.url("/rec.cmx.json")),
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

    def test_manifest_resume_follows_newer_release_even_when_old_cart_is_404(self):
        v2 = big_cart(520_000, seed=b"rel2", manifest={**DEFAULT_MANIFEST, "release": 2})
        v3 = big_cart(515_000, seed=b"rel3", manifest={**DEFAULT_MANIFEST, "release": 3})
        self.srv.put("/ep/v2.cmx", v2)
        self.srv.put("/ep/v3.cmx", v3)
        self.srv.put("/ep/game.cmx.json", self.make_manifest("v2.cmx", v2, release=2, version="2.0"))
        self.srv.script("/ep/v2.cmx", {"kind": "short", "after": 80_000})

        r1 = self.run_worker(self.srv.url("/ep/game.cmx.json"))
        self.assertFailed(r1, "interrupted", state="interrupted")
        self.assertEqual(os.path.getsize(self.part()), 80_000)

        # Publish release 3 and remove release 2 (404).
        self.srv.put("/ep/game.cmx.json", self.make_manifest("v3.cmx", v3, release=3, version="3.0"))
        self.srv.always("/ep/v2.cmx", {"kind": "status", "code": 404})
        r2 = self.run_worker(self.srv.url("/ep/game.cmx.json"))
        self.assertInstalled(r2, v3)
        self.assertEqual(self.installed()["release"], 3)

    def test_https_to_http_redirect_refused(self):
        redir = fetch.Redirects([])
        req = fetch.urllib.request.Request("https://games.example.com/game.cmx.json")
        with self.assertRaises(fetch.Fail) as ctx:
            redir.redirect_request(req, io.BytesIO(), 302, "Found", {}, "http://cdn.example.com/game.cmx.json")
        self.assertEqual(ctx.exception.kind, "secure_connection_failed")

    def test_chunked_download_aborts_when_exceeding_declared_size(self):
        big_data = big_cart(512 * 1024, seed=b"chunk-over", manifest={**DEFAULT_MANIFEST, "release": 1})
        self.srv.put("/over.cmx", big_data)
        self.srv.always("/over.cmx", {"kind": "chunked"})
        self.srv.put("/over.cmx.json", self.make_manifest("over.cmx", big_data, size=10_000))
        r = self.run_worker(self.srv.url("/over.cmx.json"))
        self.assertFailed(r, "invalid_cart")
        self.assertEqual(r.error["reason"], "hash_mismatch")
        self.assertLessEqual(r.last["got"], 10_000)

    def test_check_update_rejects_large_html_page_and_respects_caps(self):
        html_page = b"<html><body>" + b"Maintenance " * 6000 + b"</body></html>"
        self.assertGreater(len(html_page), 64 * 1024)
        self.srv.put("/maint.cmx.json", html_page)
        self.srv.always("/maint.cmx.json", {"content_type": "text/html"})
        r_html = self.run_worker(
            self.srv.url("/maint.cmx.json"),
            extra=("--check-update",),
        )
        self.assertEqual((r_html.state, r_html.kind), ("failed", "not_a_cart"))

        # Check worker enforces --caps cart_bytes.
        big_data = big_cart(200_000, seed=b"cap-check", manifest={**DEFAULT_MANIFEST, "release": 1})
        self.srv.put("/cap.cmx", big_data)
        self.srv.put("/cap.cmx.json", self.make_manifest("cap.cmx", big_data, release=2))
        caps_arg = json.dumps({"cart_bytes": 50_000})
        r_cap = self.run_worker(
            self.srv.url("/cap.cmx.json"),
            extra=("--check-update", "--caps", caps_arg),
        )
        self.assertEqual((r_cap.state, r_cap.kind), ("failed", "too_large"))

    def test_relative_url_github_two_hop_install_resume_and_check_update(self):
        v1 = big_cart(600_000, seed=b"gh-v1", manifest={**DEFAULT_MANIFEST, "release": 1})
        v2 = cart(files=[("payload/v2.txt", b"v2")], manifest={**DEFAULT_MANIFEST, "release": 2})
        sha1 = hashlib.sha256(v1).hexdigest()

        # 2-hop GitHub Releases pattern: latest -> tag -> signed query blob URL.
        # Relative cart.url must resolve against the tag hop, never /blob/.
        self.srv.put("/blob/idx-1", self.make_manifest("blocks-1.0.cmx", v1, release=1, version="1.0.0", name="GHGame"))
        self.srv.put("/blob/cart-1", v1)
        self.srv.always("/blob/blocks-1.0.cmx", {"kind": "status", "code": 403})
        self.srv.always("/releases/latest/download/game.cmx.json", {
            "kind": "redirect", "to": "/releases/download/v1.0/game.cmx.json",
        })
        self.srv.always("/releases/download/v1.0/game.cmx.json", {
            "kind": "redirect", "to": "/blob/idx-1?sp=r&sig=token1",
        })
        self.srv.always("/releases/download/v1.0/blocks-1.0.cmx", {
            "kind": "redirect", "to": "/blob/cart-1?sp=r&sig=cart1",
        })
        self.srv.script("/blob/cart-1", {"kind": "short", "after": 200_000})

        # First attempt interrupts midway; sidecar stores tag-pinned cart_url and signed final_url.
        r1 = self.run_worker(self.srv.url("/releases/latest/download/game.cmx.json"))
        self.assertFailed(r1, "interrupted", state="interrupted")
        self.assertEqual(os.path.getsize(self.part()), 200_000)
        self.assertEqual(self.srv.requests("/blob/blocks-1.0.cmx"), [])
        with open(self.sidecar()) as f:
            sc = json.load(f)
        expected_v1_url = self.srv.url("/releases/download/v1.0/blocks-1.0.cmx")
        self.assertEqual(sc["cart_url"], expected_v1_url)
        self.assertEqual(sc["manifest_final_url"], self.srv.url("/blob/idx-1?sp=r&sig=token1"))

        # Resume with rotated signed blob URLs: revalidation resolves the same tag-pinned cart_url
        # and resumes from byte 200_000 without restarting.
        self.srv.always("/releases/download/v1.0/game.cmx.json", {
            "kind": "redirect", "to": "/blob/idx-1?sp=r&sig=token2",
        })
        self.srv.always("/releases/download/v1.0/blocks-1.0.cmx", {
            "kind": "redirect", "to": "/blob/cart-1?sp=r&sig=cart2",
        })
        r2 = self.run_worker(self.srv.url("/releases/latest/download/game.cmx.json"))
        self.assertInstalled(r2, v1)
        self.assertEqual(self.srv.requests("/blob/blocks-1.0.cmx"), [])
        self.assertEqual(self.srv.requests("/blob/cart-1")[-1]["range"], "bytes=200000-")
        inst = self.installed()
        self.assertEqual(inst["cart_url"], expected_v1_url)
        self.assertEqual(inst["final_url"], self.srv.url("/blob/idx-1?sp=r&sig=token2"))

        # check_update after v2.0 ships: resolves relative cart.url against v2.0 tag hop
        # and keeps final_url as the actual signed blob URL.
        self.srv.put("/blob/idx-2", self.make_manifest("blocks-2.0.cmx", v2, release=2, version="2.0.0", name="GHGame"))
        self.srv.always("/releases/latest/download/game.cmx.json", {
            "kind": "redirect", "to": "/releases/download/v2.0/game.cmx.json",
        })
        self.srv.always("/releases/download/v2.0/game.cmx.json", {
            "kind": "redirect", "to": "/blob/idx-2?sp=r&sig=token3",
        })
        rc = self.run_worker(
            self.srv.url("/releases/latest/download/game.cmx.json"),
            extra=(
                "--check-update",
                "--current-sha256", sha1,
                "--current-release", "1",
                "--current-final-url", inst["final_url"],
            ),
        )
        self.assertEqual((rc.rc, rc.state, rc.last["status"]), (0, "checked", "update_available"))
        self.assertEqual(rc.last["cart_url"], self.srv.url("/releases/download/v2.0/blocks-2.0.cmx"))
        self.assertEqual(rc.last["final_url"], self.srv.url("/blob/idx-2?sp=r&sig=token3"))

    def test_relative_url_one_hop_direct_tag_redirect(self):
        v1 = cart(files=[("payload/v1.txt", b"1")], manifest={**DEFAULT_MANIFEST, "release": 1})
        self.srv.put("/blob/direct-idx", self.make_manifest("game-1.0.cmx", v1, release=1, version="1.0.0"))
        self.srv.put("/releases/download/v1.0/game-1.0.cmx", v1)
        self.srv.always("/releases/download/v1.0/game.cmx.json", {
            "kind": "redirect", "to": "/blob/direct-idx?sig=xyz",
        })

        r = self.run_worker(self.srv.url("/releases/download/v1.0/game.cmx.json"))
        self.assertInstalled(r, v1)
        inst = self.installed()
        self.assertEqual(inst["cart_url"], self.srv.url("/releases/download/v1.0/game-1.0.cmx"))
        self.assertEqual(inst["final_url"], self.srv.url("/blob/direct-idx?sig=xyz"))

    def test_resume_when_redirect_base_changes_but_manifest_is_unchanged(self):
        data = big_cart(600_000, seed=b"same-index", manifest={**DEFAULT_MANIFEST, "release": 1})
        index = "/blob/index?key=1"
        url = self.srv.url("/entry/game.cmx.json")
        self.srv.put("/blob/index", self.make_manifest("release.cmx", data), etag='"same-index"')
        self.srv.always("/entry/game.cmx.json", {"kind": "redirect", "to": "/v1/game.cmx.json"})
        self.srv.always("/v1/game.cmx.json", {"kind": "redirect", "to": index})
        self.srv.put("/v1/release.cmx", data)
        self.srv.script("/v1/release.cmx", {"kind": "short", "after": 200_000})
        self.assertFailed(self.run_worker(url), "interrupted", state="interrupted")

        # The blob returns 304, but removing the tag hop moves the relative cartridge.
        self.srv.always("/entry/game.cmx.json", {"kind": "redirect", "to": index})
        self.srv.always("/v1/release.cmx", {"kind": "status", "code": 404})
        self.srv.put("/entry/release.cmx", data)
        self.assertInstalled(self.run_worker(url), data)
        self.assertEqual(self.installed()["cart_url"], self.srv.url("/entry/release.cmx"))
        self.assertEqual(len(self.srv.requests("/v1/release.cmx")), 1)
        self.assertEqual([r["if_none_match"] for r in self.srv.requests("/blob/index")],
                         [None, '"same-index"', None])

    def test_relative_url_vanity_and_combined_redirects(self):
        # Plain vanity redirect without query strings resolves against final_url.
        v1 = cart(files=[("payload/v1.txt", b"v1")], manifest={**DEFAULT_MANIFEST, "release": 1})
        self.srv.put("/cdn/v2/game.cmx.json", self.make_manifest("vanity.cmx", v1, release=1))
        self.srv.put("/cdn/v2/vanity.cmx", v1)
        self.srv.always("/short/vanity", {"kind": "redirect", "to": "/cdn/v2/game.cmx.json"})

        r1 = self.run_worker(self.srv.url("/short/vanity"))
        self.assertInstalled(r1, v1)
        inst1 = self.installed()
        self.assertEqual(inst1["cart_url"], self.srv.url("/cdn/v2/vanity.cmx"))
        self.assertEqual(inst1["final_url"], self.srv.url("/cdn/v2/game.cmx.json"))

        # Combined vanity -> GitHub latest -> tag -> signed query URL resolves against tag hop.
        shutil.rmtree(self.game_dir())
        os.makedirs(self.game_dir(), exist_ok=True)
        v2 = cart(files=[("payload/v2.txt", b"v2")], manifest={**DEFAULT_MANIFEST, "release": 2})
        self.srv.put("/blob/combo-idx", self.make_manifest("combo.cmx", v2, release=2))
        self.srv.put("/gh/download/v2.0/combo.cmx", v2)
        self.srv.always("/vanity/combo.cmx.json", {
            "kind": "redirect", "to": "/gh/latest/download/game.cmx.json",
        })
        self.srv.always("/gh/latest/download/game.cmx.json", {
            "kind": "redirect", "to": "/gh/download/v2.0/game.cmx.json",
        })
        self.srv.always("/gh/download/v2.0/game.cmx.json", {
            "kind": "redirect", "to": "/blob/combo-idx?sp=r&sig=combo",
        })

        r2 = self.run_worker(self.srv.url("/vanity/combo.cmx.json"))
        self.assertInstalled(r2, v2)
        inst2 = self.installed()
        self.assertEqual(inst2["cart_url"], self.srv.url("/gh/download/v2.0/combo.cmx"))
        self.assertEqual(inst2["final_url"], self.srv.url("/blob/combo-idx?sp=r&sig=combo"))

    def test_relative_url_all_query_chain_and_absolute_url(self):
        # Non-redirecting URL with query string falls back to final_url.
        v1 = cart(files=[("payload/q1.txt", b"1")], manifest={**DEFAULT_MANIFEST, "release": 1})
        self.srv.put("/qsub/game.cmx.json", self.make_manifest("q1.cmx", v1, release=1))
        self.srv.put("/qsub/q1.cmx", v1)

        r1 = self.run_worker(self.srv.url("/qsub/game.cmx.json?v=1"))
        self.assertInstalled(r1, v1)
        inst1 = self.installed()
        self.assertEqual(inst1["cart_url"], self.srv.url("/qsub/q1.cmx"))
        self.assertEqual(inst1["final_url"], self.srv.url("/qsub/game.cmx.json?v=1"))

        # Multi-hop all-query chain falls back to final_url.
        shutil.rmtree(self.game_dir())
        os.makedirs(self.game_dir(), exist_ok=True)
        v2 = cart(files=[("payload/q2.txt", b"2")], manifest={**DEFAULT_MANIFEST, "release": 2})
        self.srv.put("/qb/v2/game.cmx.json", self.make_manifest("q2.cmx", v2, release=2))
        self.srv.put("/qb/v2/q2.cmx", v2)
        self.srv.always("/qa/game.cmx.json", {"kind": "redirect", "to": "/qb/v2/game.cmx.json?sig=2"})

        r2 = self.run_worker(self.srv.url("/qa/game.cmx.json?ref=1"))
        self.assertInstalled(r2, v2)
        inst2 = self.installed()
        self.assertEqual(inst2["cart_url"], self.srv.url("/qb/v2/q2.cmx"))
        self.assertEqual(inst2["final_url"], self.srv.url("/qb/v2/game.cmx.json?sig=2"))

        # Absolute cart.url stays unchanged under redirects while final_url is preserved.
        shutil.rmtree(self.game_dir())
        os.makedirs(self.game_dir(), exist_ok=True)
        v3 = cart(files=[("payload/q3.txt", b"3")], manifest={**DEFAULT_MANIFEST, "release": 3})
        abs_cart_url = self.srv.url("/explicit/abs.cmx")
        self.srv.put("/explicit/abs.cmx", v3)
        self.srv.put("/blob/abs-idx", self.make_manifest(abs_cart_url, v3, release=3))
        self.srv.always("/abs/latest/game.cmx.json", {
            "kind": "redirect", "to": "/abs/v3/game.cmx.json",
        })
        self.srv.always("/abs/v3/game.cmx.json", {
            "kind": "redirect", "to": "/blob/abs-idx?sig=abs",
        })

        r3 = self.run_worker(self.srv.url("/abs/latest/game.cmx.json"))
        self.assertInstalled(r3, v3)
        inst3 = self.installed()
        self.assertEqual(inst3["cart_url"], abs_cart_url)
        self.assertEqual(inst3["final_url"], self.srv.url("/blob/abs-idx?sig=abs"))


class Addons(FetchBase):
    """An add-on's game, picked from the store's --context once the
    manifest is in and before the cart is fetched; its files unpacked as
    data; and an update that would make a game or add-on something else
    refused (identity_changed), with the installed one kept."""

    GAME_ID = DEFAULT_MANIFEST["id"]

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.levels = cart(program=False, manifest=ADDON_MANIFEST,
                          files=[("levels/", b""), ("levels/1.dat", b"ice", 0o100755),
                                 ("readme.txt", b"twenty levels")])
        cls.put_cart("/winter.cmx", cls.levels, ADDON_MANIFEST)

    def setUp(self):
        super().setUp()
        self.put_cart("/winter.cmx", self.levels, ADDON_MANIFEST)
        self.put_cart("/game.cmx", self.small)

    def context(self, games=(), attached=None, parent=None):
        path = os.path.join(self.tmp, "context.json")
        with open(path, "w") as f:
            json.dump({"games": [{"gid": g, "manifest_id": i, "name": n} for g, i, n in games],
                       "attached": attached or {}, "parent": parent}, f)
        return ("--context", path)

    def run_addon(self, *ctx, path="/winter.cmx.json"):
        return self.run_worker(self.srv.url(path), extra=self.context(*ctx) if ctx else ())

    def metadata(self, r):
        [m] = [ln for ln in r.lines if ln["state"] == "metadata"]
        return m

    def assertRefused(self, r, kind):
        self.assertFailed(r, kind)
        self.assertEqual(self.srv.requests("/winter.cmx"), [], "decided before the cart's download")

    def test_attaches_to_its_installed_game(self):
        r = self.run_addon([("g1", self.GAME_ID, "Blocks"), ("g2", "com.example.other", "Other")])
        self.assertInstalled(r, self.levels)
        m = self.metadata(r)
        self.assertEqual((m["kind"], m["manifest_id"], m["addon_for"], m["parent"]),
                         ("addon", ADDON_MANIFEST["id"], self.GAME_ID, "g1"))
        self.assertEqual(r.last["parent"], "g1")
        self.assertEqual(self.installed()["parent"], "g1")
        v = self.installed()["validation"]
        self.assertEqual((v["kind"], v["id"], v["addon_for"], v["program"]),
                         ("addon", ADDON_MANIFEST["id"], self.GAME_ID, None))
        # Data: nothing in it can be run, whatever its zip said.
        for rel, want in (("levels/1.dat", 0o644), ("readme.txt", 0o644), ("levels", 0o755)):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.root(), rel)).st_mode), want, rel)

    def test_needs_its_game(self):
        for ctx in ((), ([("g2", "com.example.other", "Other")],)):
            self.srv.clear()
            self.put_cart("/winter.cmx", self.levels, ADDON_MANIFEST)
            r = self.run_addon(*ctx)
            self.assertRefused(r, "addon_needs_game")
            self.assertTrue(r.error["retryable"], "Retry, once the game is installed")
            self.assertIn(self.GAME_ID, r.error["detail"])
            m = self.metadata(r)
            self.assertEqual((m["kind"], m["parent"], m["meta"]["name"]), ("addon", None, "Winter Levels"))

    def test_more_than_one_copy_of_its_game(self):
        games = [("g1", self.GAME_ID, "Blocks"), ("g2", self.GAME_ID, "Blocks")]
        r = self.run_addon(games)
        self.assertRefused(r, "addon_ambiguous")
        self.assertIn("more than one copy of Blocks", r.error["detail"])
        # Added from one of them: that one.
        r = self.run_addon(games, None, "g2")
        self.assertInstalled(r, self.levels)
        self.assertEqual(self.metadata(r)["parent"], "g2")

    def test_its_id_taken_on_that_game(self):
        games = [("g1", self.GAME_ID, "Blocks")]
        taken = {"g1": [{"gid": "w0", "manifest_id": ADDON_MANIFEST["id"], "name": "Old Winter"}]}
        r = self.run_addon(games, taken)
        self.assertRefused(r, "addon_id_taken")
        self.assertIn("Old Winter", r.error["detail"])
        # Another game's, or another id, is no matter.
        r = self.run_addon(games, {"g9": taken["g1"], "g1": [{"gid": "w1", "manifest_id": "com.example.x"}]})
        self.assertInstalled(r, self.levels)

    def test_pinned_to_the_wrong_game(self):
        r = self.run_addon([("g1", "com.example.other", "Other")], None, "g1")
        self.assertRefused(r, "addon_wrong_game")
        self.assertIn("not for Other", r.error["detail"])
        # A game's link given as an add-on: a game, not added as one.
        r = self.run_addon([("g1", self.GAME_ID, "Blocks")], None, "g1", path="/game.cmx.json")
        self.assertFailed(r, "addon_wrong_game")
        self.assertEqual(self.srv.requests("/game.cmx"), [])
        self.assertEqual(self.metadata(r)["kind"], "game")
        # Its pinned game gone: needs it.
        r = self.run_addon([], None, "g1")
        self.assertRefused(r, "addon_needs_game")
        # Pinned to a game from before ids: it's there, and an update is
        # what it needs.
        r = self.run_addon([("g1", None, "Blocks")], None, "g1")
        self.assertRefused(r, "addon_needs_game")
        self.assertIn("Blocks doesn't say which game it is yet: update it", r.error["detail"])
        r = self.run_addon([("g1", None, "Blocks")])
        self.assertRefused(r, "addon_needs_game")
        self.assertIn("needs an update", r.error["detail"])

    def test_a_game_needs_no_context(self):
        r = self.run_worker(self.srv.url("/game.cmx.json"))
        self.assertInstalled(r, self.small)
        m = self.metadata(r)
        self.assertEqual((m["kind"], m["manifest_id"], m["addon_for"], m["parent"]),
                         ("game", self.GAME_ID, None, None))
        self.assertIsNone(r.last["parent"])

    def updates(self, first, then, first_manifest=DEFAULT_MANIFEST):
        """Install first (cart bytes) from /id.cmx.json, serve then
        (a manifest) there, and run a --check-update and a --replace."""
        first = with_manifest(first, {**first_manifest, "release": 1})
        self.put_cart("/id.cmx", first, first_manifest, release=1)
        ctx = self.context([("g1", self.GAME_ID, "Blocks")])
        r = self.run_worker(self.srv.url("/id.cmx.json"), extra=ctx)
        self.assertInstalled(r, first)
        v2 = cart(program=False if then.get("addon") else None, manifest={**then, "release": 2},
                  files=[("levels/2.dat", b"v2")])
        self.put_cart("/id.cmx", v2, then, release=2)
        cur = ("--current-sha256", r.last["sha256"], "--current-manifest-sha256", r.last["manifest_sha256"],
               "--current-release", "1")
        check = self.run_worker(self.srv.url("/id.cmx.json"), extra=("--check-update", *cur))
        update = self.run_worker(self.srv.url("/id.cmx.json"), extra=("--replace", *cur, *ctx))
        return r, check, update

    def assertKept(self, r, first, *results):
        for x in results:
            self.assertEqual((x.state, x.kind, x.error["retryable"]), ("failed", "identity_changed", False), x)
        self.assertEqual(self.installed()["sha256"], r.last["sha256"])
        self.assertTree(first)

    def test_an_update_keeps_what_it_is(self):
        def again():
            shutil.rmtree(self.tmp, ignore_errors=True)
            self.setUp()

        for then in ({**DEFAULT_MANIFEST, "id": "com.example.another"},
                     {**ADDON_MANIFEST, "id": self.GAME_ID}):
            with self.subTest(then=then):
                again()
                r, check, update = self.updates(self.small, then)
                self.assertKept(r, self.small, check, update)
                self.assertTrue(check.error["detail"].startswith("the update"), check.error)
        # An add-on can't move to another game.
        again()
        r, check, update = self.updates(self.levels, {**ADDON_MANIFEST, "addon": {"for": "com.example.other"}},
                                        ADDON_MANIFEST)
        self.assertKept(r, self.levels, check, update)
        self.assertIn("com.example.other", update.error["detail"])

    def test_an_unreadable_installed_manifest_cant_vouch_for_an_update(self):
        r, check, update = self.updates(self.small, {**DEFAULT_MANIFEST, "name": "v2"})
        self.assertEqual(update.state, "installed", update)
        with open(os.path.join(self.game_dir(), "manifest.json"), "w") as f:
            f.write('{"couchmix": 1, "exe')  # cut short
        last = update.last
        self.put_cart("/id.cmx", cart(program=False, files=[("levels/3.dat", b"v3")]), ADDON_MANIFEST, release=3)
        cur = ("--current-sha256", last["sha256"], "--current-manifest-sha256", last["manifest_sha256"],
               "--current-release", "2")
        for extra in (("--check-update", *cur), ("--replace", *cur)):
            x = self.run_worker(self.srv.url("/id.cmx.json"), extra=extra)
            self.assertEqual((x.state, x.kind), ("failed", "identity_changed"), x)
            self.assertIn("can't be read", x.error["detail"])
        self.assertEqual(self.installed()["sha256"], last["sha256"])

    def test_an_id_may_come_with_an_update(self):
        # Installed before "id" was required: the update may give it one.
        r, check, update = self.updates(self.small, {**DEFAULT_MANIFEST, "name": "v2"})
        self.assertEqual(update.state, "installed", update)
        old = {k: v for k, v in DEFAULT_MANIFEST.items() if k != "id"}
        with open(os.path.join(self.game_dir(), "manifest.json"), "w") as f:
            json.dump(old, f)
        third = cart(manifest={**DEFAULT_MANIFEST, "release": 3}, files=[("payload/v3.txt", b"v3")])
        self.put_cart("/id.cmx", third, {**DEFAULT_MANIFEST, "name": "v3"}, release=3)
        last = update.last
        u3 = self.run_worker(self.srv.url("/id.cmx.json"), extra=(
            "--replace", "--current-sha256", last["sha256"], "--current-manifest-sha256", last["manifest_sha256"],
            "--current-release", "2"))
        self.assertEqual(u3.state, "installed", u3)

    def test_addon_update_preserves_parent_in_installed_json_and_refuses_symlink_manifest(self):
        first = with_manifest(self.levels, {**ADDON_MANIFEST, "release": 1})
        self.put_cart("/id.cmx", first, ADDON_MANIFEST, release=1)
        ctx = self.context([("g1", self.GAME_ID, "Blocks")], parent="g1")
        r = self.run_worker(self.srv.url("/id.cmx.json"), extra=ctx)
        self.assertInstalled(r, first)
        self.assertEqual(self.installed()["parent"], "g1")
        v2 = cart(program=False, manifest={**ADDON_MANIFEST, "release": 2}, files=[("levels/2.dat", b"v2")])
        self.put_cart("/id.cmx", v2, {**ADDON_MANIFEST, "version": "2.0.0"}, release=2)
        cur = ("--current-sha256", r.last["sha256"], "--current-manifest-sha256", r.last["manifest_sha256"],
               "--current-release", "1")
        u = self.run_worker(self.srv.url("/id.cmx.json"), extra=("--replace", *cur, *ctx))
        self.assertInstalled(u, v2)
        self.assertEqual(self.installed()["parent"], "g1")
        # Replacing installed manifest.json with a symlink must not be followed.
        target = os.path.join(self.tmp, "other.json")
        with open(target, "w") as f:
            json.dump(ADDON_MANIFEST, f)
        man_path = os.path.join(self.game_dir(), "manifest.json")
        os.unlink(man_path)
        os.symlink(target, man_path)
        self.put_cart("/id.cmx", cart(program=False, files=[("levels/3.dat", b"v3")]),
                      {**ADDON_MANIFEST, "version": "3.0.0"}, release=3)
        x = self.run_worker(self.srv.url("/id.cmx.json"), extra=(
            "--check-update", "--current-sha256", u.last["sha256"],
            "--current-manifest-sha256", u.last["manifest_sha256"], "--current-release", "2"))
        self.assertEqual((x.state, x.kind), ("failed", "identity_changed"), x)


class LocalCartInstall(FetchBase):
    """Installing and replacing a locally staged .cmx via --local-cart (LAN Wi-Fi upload)."""

    def run_local(self, manifest_id, data, extra=(), *, sha256=None):
        os.makedirs(self.dl, exist_ok=True)
        url = urls.local_url(manifest_id)
        gid = urls.game_id(url)
        self.gid = gid
        os.makedirs(os.path.join(self.lib, gid), exist_ok=True)
        staged = os.path.join(self.dl, f".upload-test-{time.time_ns()}.cmx.part")
        with open(staged, "wb") as f:
            f.write(data)
        cmd = [
            sys.executable, WORKER, "--url", url, "--id", gid,
            "--library", self.lib, "--downloads", self.dl,
            "--local-cart", staged,
            *(("--local-sha256", sha256) if sha256 is not None else ()),
            *extra,
        ]
        t0 = time.monotonic()
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        lines = [json.loads(raw) for raw in p.stdout]
        rc = p.wait()
        r = Result(rc, lines, p.stderr.read(), time.monotonic() - t0)
        p.stderr.close()
        p.stdout.close()
        if r.kind:
            FetchBase.kinds_seen.add(r.kind)
        return r, staged

    def test_fresh_install_with_embedded_cover_and_cleanup(self):
        m = {**DEFAULT_MANIFEST, "id": "com.example.lan-game", "name": "LAN Game",
             "version": "1.0.0", "release": 2}
        blob = cart(manifest=m, cover=PNG, files=[("assets/hello.txt", b"hi")])
        sha = hashlib.sha256(blob).hexdigest()
        r, staged = self.run_local("com.example.lan-game", blob, sha256=sha)
        self.assertInstalled(r, blob, cover="cover.png")
        self.assertFalse(os.path.exists(staged), "staged upload file must be removed after install")
        inst = self.installed()
        self.assertEqual(inst["release"], 2)
        self.assertEqual(inst["cover"], "cover.png")
        self.assertEqual(inst["sha256"], sha)
        with open(os.path.join(self.game_dir(), "cover.png"), "rb") as f:
            self.assertEqual(f.read(), PNG)

    def test_hardware_refused_local_upload_preserves_page_and_installed_release(self):
        mid = DEFAULT_MANIFEST["id"]
        candidate = cart(manifest={**DEFAULT_MANIFEST, "hardware": {"memory_mb": 2048}}, cover=PNG)
        profile = ("--hardware-profile", '{"memory_max_mb":1024}')
        refused, staged = self.run_local(mid, candidate, extra=profile)
        self.assertFailed(refused, "invalid_cart")
        self.assertEqual(refused.error["reason"], "hardware_memory")
        self.assertEqual(refused.last["validation"]["meta"]["cover"], "cover.png")
        self.assertNotIn("verifying", refused.states())
        self.assertFalse(os.path.exists(staged))

        self.assertInstalled(self.run_local(mid, self.small, extra=profile)[0], self.small)
        before = self.installed()
        skipped, staged = self.run_local(mid, candidate, extra=("--replace", *profile))
        self.assertEqual((skipped.rc, skipped.state), (0, "up_to_date"), skipped)
        self.assertFalse(os.path.exists(staged))
        self.assertEqual(self.installed(), before)
        self.assertTree(self.small)

    def test_replace_allows_higher_same_and_omitted_release_and_dedups_identical(self):
        mid = "com.example.lan-replace"
        v1 = cart(manifest={**DEFAULT_MANIFEST, "id": mid, "name": "LanGame", "version": "1.0", "release": 2},
                  files=[("assets/ver.txt", b"v1")])
        r1, s1 = self.run_local(mid, v1, sha256=hashlib.sha256(v1).hexdigest())
        self.assertInstalled(r1, v1)
        self.assertFalse(os.path.exists(s1))

        # Identical bytes + manifest -> up_to_date and staged file removed.
        cur = ("--replace", "--current-sha256", r1.last["sha256"],
               "--current-manifest-sha256", r1.last["manifest_sha256"], "--current-release", "2")
        same, s_same = self.run_local(mid, v1, extra=cur, sha256=hashlib.sha256(v1).hexdigest())
        self.assertEqual((same.rc, same.state), (0, "up_to_date"), same)
        self.assertFalse(os.path.exists(s_same))

        # Same release (2) with different bytes (hotfix) -> allowed to replace in place!
        hotfix = cart(manifest={**DEFAULT_MANIFEST, "id": mid, "name": "LanGame", "version": "1.0.1", "release": 2},
                      files=[("assets/ver.txt", b"hotfix")])
        r_hot, s_hot = self.run_local(mid, hotfix, extra=cur, sha256=hashlib.sha256(hotfix).hexdigest())
        self.assertInstalled(r_hot, hotfix)
        self.assertFalse(os.path.exists(s_hot))
        self.assertTree(hotfix)

        # Omitted release with different bytes -> allowed to replace in place!
        no_rel_m = {k: v for k, v in DEFAULT_MANIFEST.items() if k != "release"}
        no_rel_m.update(id=mid, name="LanGame", version="dev")
        dev = cart(manifest=no_rel_m, files=[("assets/ver.txt", b"dev")])
        cur_hot = ("--replace", "--current-sha256", r_hot.last["sha256"],
                   "--current-manifest-sha256", r_hot.last["manifest_sha256"], "--current-release", "2")
        r_dev, s_dev = self.run_local(mid, dev, extra=cur_hot)
        self.assertInstalled(r_dev, dev)
        self.assertFalse(os.path.exists(s_dev))
        self.assertTree(dev)

        # Higher release -> allowed!
        v3 = cart(manifest={**DEFAULT_MANIFEST, "id": mid, "name": "LanGame", "version": "3.0", "release": 3},
                  files=[("assets/ver.txt", b"v3")])
        cur_dev = ("--replace", "--current-sha256", r_dev.last["sha256"],
                   "--current-manifest-sha256", r_dev.last["manifest_sha256"])
        r_v3, s_v3 = self.run_local(mid, v3, extra=cur_dev)
        self.assertInstalled(r_v3, v3)
        self.assertFalse(os.path.exists(s_v3))
        self.assertEqual(self.installed()["release"], 3)

    def test_replace_blocks_rollback_and_identity_change_and_cleans_staged(self):
        mid = "com.example.lan-guard"
        v3 = cart(manifest={**DEFAULT_MANIFEST, "id": mid, "release": 3}, files=[("assets/v.txt", b"v3")])
        r3, _ = self.run_local(mid, v3)
        self.assertInstalled(r3, v3)

        cur = ("--replace", "--current-sha256", r3.last["sha256"],
               "--current-manifest-sha256", r3.last["manifest_sha256"], "--current-release", "3")

        # Lower release -> rollback refused, v3 intact, staged file deleted.
        v2 = cart(manifest={**DEFAULT_MANIFEST, "id": mid, "release": 2}, files=[("assets/v.txt", b"v2")])
        r_old, s_old = self.run_local(mid, v2, extra=cur)
        self.assertEqual((r_old.state, r_old.kind, r_old.error.get("reason")), ("failed", "invalid_cart", "rollback"), r_old)
        self.assertFalse(os.path.exists(s_old))
        self.assertTree(v3)

        # Same id but changed kind (game -> addon) -> identity_changed refused, v3 intact.
        as_addon = cart(program=False, manifest={**ADDON_MANIFEST, "id": mid, "release": 4},
                        files=[("levels/1.dat", b"x")])
        r_kind, s_kind = self.run_local(mid, as_addon, extra=cur)
        self.assertEqual((r_kind.state, r_kind.kind), ("failed", "identity_changed"), r_kind)
        self.assertFalse(os.path.exists(s_kind))
        self.assertTree(v3)

        # Bad SHA-256 hint -> hash_mismatch, staged file deleted.
        v4 = cart(manifest={**DEFAULT_MANIFEST, "id": mid, "release": 4}, files=[("assets/v.txt", b"v4")])
        r_sha, s_sha = self.run_local(mid, v4, extra=cur, sha256="0" * 64)
        self.assertEqual((r_sha.state, r_sha.kind, r_sha.error.get("reason")),
                         ("failed", "invalid_cart", "hash_mismatch"), r_sha)
        self.assertFalse(os.path.exists(s_sha))
        self.assertTree(v3)

    def test_local_addon_needs_parent_then_attaches(self):
        addon_id = "com.example.lan-addon"
        levels = cart(program=False, manifest={**ADDON_MANIFEST, "id": addon_id}, files=[("levels/1.dat", b"abc")])
        ctx_path = os.path.join(self.tmp, "ctx.json")
        with open(ctx_path, "w") as f:
            json.dump({"games": [], "attached": {}, "parent": None}, f)
        r_miss, s_miss = self.run_local(addon_id, levels, extra=("--context", ctx_path))
        self.assertEqual((r_miss.state, r_miss.kind), ("failed", "addon_needs_game"), r_miss)
        self.assertFalse(os.path.exists(s_miss))

        with open(ctx_path, "w") as f:
            json.dump({"games": [{"gid": "g1", "manifest_id": DEFAULT_MANIFEST["id"], "name": "Blocks"}],
                       "attached": {}, "parent": None}, f)
        r_ok, s_ok = self.run_local(addon_id, levels, extra=("--context", ctx_path))
        self.assertInstalled(r_ok, levels)
        self.assertEqual(self.installed()["parent"], "g1")
        self.assertFalse(os.path.exists(s_ok))


class CatalogDetection(FetchBase):
    def test_allow_catalog_detects_small_and_large_catalogs_and_refuses_without_flag(self):
        small_doc = {
            "couchmix_catalog": 1,
            "name": "Studio Picks",
            "description": "Curated games",
            "games": [{"manifest": "https://example.org/blocks.cmx.json", "note": "Great"}],
        }
        small_raw = json.dumps(small_doc).encode("utf-8")
        self.srv.put("/picks", small_raw)

        # Without --allow-catalog (e.g. kind="game" or update), catalog JSON is refused as invalid_cart.
        r_off = self.run_worker(self.srv.url("/picks"))
        self.assertFailed(r_off, "invalid_cart")

        # With --allow-catalog, valid catalog JSON exits 0 with state="catalog" and stages snapshot bytes.
        r_ok = self.run_worker(self.srv.url("/picks"), extra=("--allow-catalog",))
        self.assertEqual((r_ok.rc, r_ok.state), (0, "catalog"), r_ok)
        self.assertEqual(r_ok.last["name"], "Studio Picks")
        self.assertEqual(r_ok.last["count"], 1)
        snap = r_ok.last["snapshot"]
        self.assertTrue(os.path.isfile(snap))
        with open(snap, "rb") as f:
            self.assertEqual(f.read(), small_raw)

        # Large (> 64 KiB, <= 4 MiB) catalog JSON at an arbitrary URL also succeeds.
        big_games = [{"manifest": f"https://example.org/g{i}.cmx.json", "note": "x" * 120} for i in range(600)]
        big_raw = json.dumps({"couchmix_catalog": 1, "name": "Mega Catalog", "games": big_games}).encode("utf-8")
        self.assertGreater(len(big_raw), 64 * 1024)
        self.srv.put("/big-picks", big_raw)
        r_big = self.run_worker(self.srv.url("/big-picks"), extra=("--allow-catalog",))
        self.assertEqual((r_big.rc, r_big.state), (0, "catalog"), r_big)
        self.assertEqual(r_big.last["name"], "Mega Catalog")
        self.assertEqual(r_big.last["count"], 600)

        # Malformed catalog JSON fails cleanly with invalid_catalog.
        bad_cat = json.dumps({"couchmix_catalog": 1, "name": ""}).encode("utf-8")
        self.srv.put("/broken-picks", bad_cat)
        r_bad = self.run_worker(self.srv.url("/broken-picks"), extra=("--allow-catalog",))
        self.assertFailed(r_bad, "invalid_catalog")

        # Oversized non-catalog JSON (> 64 KiB without couchmix_catalog) still refuses as manifest_damaged.
        junk_big = json.dumps({"pad": "a" * (80 * 1024)}).encode("utf-8")
        self.srv.put("/junk-big", junk_big)
        r_junk = self.run_worker(self.srv.url("/junk-big"), extra=("--allow-catalog",))
        self.assertFailed(r_junk, "invalid_cart")
        self.assertEqual(r_junk.error.get("reason"), "manifest_damaged")


class ZzCoverage(FetchBase):
    @unittest.skipUnless(FULL, "only in the full test container")
    def test_zz_every_error_kind_was_produced(self):
        # The loader sorts classes by name, so this runs after the others.
        missing = set(fetch.RETRYABLE) - FetchBase.kinds_seen
        self.assertFalse(missing, f"kinds no test produced: {sorted(missing)}")


if __name__ == "__main__":
    unittest.main()
