#!/usr/bin/env python3
"""Unit tests for supervisor and library security & reliability hardening."""

import argparse
import hashlib
import io
import json
import os
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import test_library_kit  # noqa: F401 -- puts console/ on sys.path
from test_library_kit import CONSOLE, DEFAULT_MANIFEST, cart, elf, x86_program
from test_library_supervisor import load_supervisor

from library import dev_install, dev_retirement, fetch, store, urls, validate
from runner import manifest as cartmanifest

sup_mod = load_supervisor()


def shared_lib_elf(*, machine=cartmanifest.MACHINE, align=0x4000):
    """Minimal 64-bit little-endian ET_DYN ELF with two PT_LOAD segments."""
    ehdr_size = 64
    phentsize = 56
    phnum = 2
    ehdr = struct.pack(
        "<4sBBBBB7sHHIQQQIHHHHHH",
        b"\x7fELF",
        2,  # ELFCLASS64
        1,  # ELFDATA2LSB
        1,  # EV_CURRENT
        0,
        0,
        b"\x00" * 7,
        3,  # ET_DYN
        machine,
        1,
        0,
        ehdr_size,
        0,
        0,
        ehdr_size,
        phentsize,
        phnum,
        0,
        0,
        0,
    )
    ph0 = struct.pack(
        "<IIQQQQQQ",
        1,  # PT_LOAD
        5,  # PF_R | PF_X
        0,
        0,
        0,
        0x200,
        0x200,
        align,
    )
    ph1 = struct.pack(
        "<IIQQQQQQ",
        1,  # PT_LOAD
        6,  # PF_R | PF_W
        align,
        align,
        align,
        0x100,
        0x100,
        align,
    )
    blob = bytearray(ehdr + ph0 + ph1)
    if len(blob) < align + 0x100:
        blob.extend(b"\x00" * (align + 0x100 - len(blob)))
    return bytes(blob)


class FakeHTTPResponse(io.BytesIO):
    def __init__(self, body, status=200, headers=None, url="https://example.com/game.cmx"):
        super().__init__(body)
        self.status = status
        self.headers = headers or {}
        self.url = url

    def getcode(self):
        return self.status

    def geturl(self):
        return self.url

    def read1(self, n=-1):
        return self.read(n)


class SSRFAndURLHardeningTests(unittest.TestCase):
    def test_check_peer_ip_blocks_all_non_public_ranges_by_default(self):
        blocked = [
            "127.0.0.1",
            "127.0.1.1",
            "::1",
            "::ffff:127.0.0.1",
            "10.0.0.1",
            "172.16.0.1",
            "172.31.255.254",
            "192.168.1.1",
            "::ffff:192.168.1.1",
            "169.254.169.254",
            "::ffff:169.254.169.254",
            "fe80::1",
            "fe80::1%eth0",
            "fc00::1",
            "fd12:3456::1",
            "100.64.0.1",
            "0.0.0.0",
            "::",
            "224.0.0.1",
            "ff02::1",
            "240.0.0.1",
        ]
        for addr in blocked:
            with self.subTest(addr=addr):
                with self.assertRaises(fetch.Fail) as cm:
                    fetch.check_peer_ip(addr, "example.com", allow_private=False)
                self.assertEqual(cm.exception.kind, "access_denied")
                # Opt-in allow_private permits local test fixtures.
                fetch.check_peer_ip(addr, "example.com", allow_private=True)

        # Public global addresses are allowed by default.
        fetch.check_peer_ip("93.184.216.34", "example.com", allow_private=False)
        fetch.check_peer_ip("::ffff:93.184.216.34", "example.com", allow_private=False)
        fetch.check_peer_ip("2606:2800:220:1:248:1893:25c8:1946", "example.com", allow_private=False)

    def test_dns_rebinding_blocked_at_connect_time(self):
        # First lookup (resolve()) returns a public IP; second lookup (connect())
        # rebinds to 127.0.0.1 or includes a private fallback address.
        url = "http://rebind.example.com/game.cmx"
        a = argparse.Namespace(
            url=url,
            id=urls.game_id(url),
            library="/tmp/lib",
            downloads="/tmp/dl",
            stall=2.0,
            reserve=0,
            progress_every=0.25,
            precheck_from=fetch.PRECHECK_FROM,
            slow_rate=fetch.SLOW_RATE,
            allow_private=False,
        )
        fx = fetch.Fetch(a)
        public_info = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80))]
        rebound_info = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))]

        with mock.patch("socket.getaddrinfo", side_effect=[public_info, rebound_info]), \
                mock.patch("socket.socket") as sock_cls:
            fx.resolve()  # passes on public IP
            with self.assertRaises(fetch.Fail) as cm:
                fx.request(0, None)
            self.assertEqual(cm.exception.kind, "access_denied")
            sock_cls.assert_not_called()

        # Multi-record response mixing public + link-local metadata IP is also refused before socket().
        mixed_info = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 80)),
        ]
        with mock.patch("socket.getaddrinfo", return_value=mixed_info), \
                mock.patch("socket.socket") as sock_cls:
            with self.assertRaises(fetch.Fail) as cm:
                 fetch._connect_checked("rebind.example.com", 80, 2.0, allow_private=False)
            self.assertEqual(cm.exception.kind, "access_denied")
            sock_cls.assert_not_called()

    def test_public_to_private_or_shorthand_redirects_blocked_by_default(self):
        hops = []
        handler = fetch.Redirects(hops)
        req = fetch.urllib.request.Request("https://games.example.com/game.cmx")
        for bad_target in (
            "http://localhost/secret.cmx",
            "http://sub.localhost/secret.cmx",
            "http://2130706433/secret.cmx",
            "http://0x7f000001/secret.cmx",
            "http://0177.0.0.1/secret.cmx",
        ):
            with self.subTest(target=bad_target):
                fp = io.BytesIO(b"")
                with self.assertRaises(fetch.Fail) as cm:
                    handler.redirect_request(req, fp, 302, "Found", {}, bad_target)
                self.assertEqual(cm.exception.kind, "access_denied")

        # Redirect from public host to literal private/loopback/metadata IP is blocked at connect time.
        for internal_target, target_ip in (
            ("http://127.0.0.1:8080/internal.cmx", "127.0.0.1"),
            ("http://192.168.1.1/internal.cmx", "192.168.1.1"),
            ("http://169.254.169.254/latest/meta-data/", "169.254.169.254"),
        ):
            with self.subTest(target=internal_target):
                def fake_getaddrinfo(host, port, *args, **kwargs):
                    ip = "93.184.216.34" if host == "games.example.com" else target_ip
                    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 80))]

                class FakeRedirectSock:
                    def __init__(self, location):
                        raw = (
                            f"HTTP/1.1 302 Found\r\nLocation: {location}\r\nContent-Length: 0\r\n\r\n"
                        ).encode("ascii")
                        self._buf = io.BytesIO(raw)

                    def settimeout(self, t):
                        pass

                    def connect(self, addr):
                        pass

                    def sendall(self, data):
                        pass

                    def makefile(self, mode):
                        return self._buf

                    def close(self):
                        pass

                created = []

                def make_sock(*a, **kw):
                    # Only the initial public connection may create a socket.
                    if created:
                        raise AssertionError("socket created for private redirect target!")
                    s = FakeRedirectSock(internal_target)
                    created.append(s)
                    return s

                opener = fetch.build_opener([], allow_private=False)
                with mock.patch("socket.getaddrinfo", side_effect=fake_getaddrinfo), \
                        mock.patch("socket.socket", side_effect=make_sock):
                    with self.assertRaises(fetch.Fail) as cm:
                        opener.open(
                            fetch.urllib.request.Request("http://games.example.com/game.cmx"),
                            timeout=2.0,
                        )
                self.assertEqual(cm.exception.kind, "access_denied")

    def test_supervisor_and_store_do_not_pass_allow_private_by_default(self):
        parsed = sup_mod.arg_parser().parse_args([])
        self.assertFalse(parsed.allow_private)


class ResumeAndReconcileMetadataTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sup-lib-resume-")
        self.lib_dir = os.path.join(self.tmp, "library")
        self.dl_dir = os.path.join(self.tmp, "downloads")
        self.saves_dir = os.path.join(self.tmp, "saves")
        self.results_dir = os.path.join(self.tmp, "results")
        for d in (self.lib_dir, self.dl_dir, self.saves_dir, self.results_dir):
            os.makedirs(d, exist_ok=True)
        self.cart_bytes = cart()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_fetch(self, url):
        gid = urls.game_id(url)
        os.makedirs(os.path.join(self.lib_dir, gid), exist_ok=True)
        a = argparse.Namespace(
            url=url,
            id=gid,
            library=self.lib_dir,
            downloads=self.dl_dir,
            stall=5.0,
            max_bytes=None,
            caps={},
            reserve=0,
            progress_every=0.25,
            precheck_from=fetch.PRECHECK_FROM,
            front_flag=None,
            slow_rate=fetch.SLOW_RATE,
            allow_private=False,
        )
        return fetch.Fetch(a), gid

    def test_resume_206_and_416_preserve_insecure_and_redirects(self):
        url = "https://games.example.com/game.cmx"
        http_hop = "http://cdn.example.com/game.cmx"

        # 1) Initial download redirects https -> http and stops halfway.
        fx1, gid = self._make_fetch(url)
        half = len(self.cart_bytes) // 2

        def req_initial(have, sc):
            self.assertEqual(have, 0)
            fx1.hops[:] = [http_hop]
            return FakeHTTPResponse(
                self.cart_bytes[:half],
                status=200,
                headers={
                    "ETag": '"v1"',
                    "Content-Length": str(len(self.cart_bytes)),
                    "Content-Type": "application/octet-stream",
                },
                url=http_hop,
            )

        fx1.resolve = lambda: None
        fx1.request = req_initial
        with self.assertRaises(fetch.Fail) as cm:
            fx1.run()
        self.assertEqual(cm.exception.kind, "interrupted")

        sc = fx1.load_sidecar()
        self.assertTrue(sc["insecure"])
        self.assertEqual(sc["redirects"], [http_hop])

        # 2) Resume via 206 over direct https (no new hops) still preserves insecure=True & redirects!
        fx2, _ = self._make_fetch(url)
        fx2.resolve = lambda: None

        def req_resume_206(have, sidecar):
            self.assertEqual(have, half)
            fx2.hops[:] = []
            return FakeHTTPResponse(
                self.cart_bytes[half:],
                status=206,
                headers={
                    "ETag": '"v1"',
                    "Content-Range": f"bytes {half}-{len(self.cart_bytes) - 1}/{len(self.cart_bytes)}",
                    "Content-Type": "application/octet-stream",
                },
                url=url,
            )

        fx2.request = req_resume_206
        outcomes = []
        with mock.patch.object(fetch, "finish", side_effect=lambda state, **msg: outcomes.append((state, msg))):
            rc = fx2.run()
        self.assertEqual(rc, 0)
        self.assertEqual(outcomes[-1][0], "installed")
        self.assertTrue(outcomes[-1][1]["insecure"])
        self.assertEqual(outcomes[-1][1]["redirects"], [http_hop])
        self.assertEqual(outcomes[-1][1]["final_url"], http_hop)

        with open(os.path.join(self.lib_dir, gid, "installed.json")) as f:
            inst = json.load(f)
        self.assertTrue(inst["insecure"])
        self.assertEqual(inst["redirects"], [http_hop])

        # 3) HTTP 416 already-complete resume path also preserves sidecar insecure & redirects.
        url416 = "https://games.example.com/already.cmx"
        fx416, gid416 = self._make_fetch(url416)
        with open(fx416.part, "wb") as f:
            f.write(self.cart_bytes)
        fetch.write_json_atomic(fx416.side, {
            "url": url416,
            "etag": '"v2"',
            "last_modified": None,
            "total": len(self.cart_bytes),
            "final_url": "http://mirror.example.com/already.cmx",
            "redirects": ["http://mirror.example.com/already.cmx"],
            "insecure": True,
            "started": time.time(),
        })
        fx416.resolve = lambda: None
        fx416.request = lambda have, sidecar: FakeHTTPResponse(b"", status=416, headers={}, url=url416)
        outcomes_416 = []
        with mock.patch.object(fetch, "finish", side_effect=lambda state, **msg: outcomes_416.append((state, msg))):
            rc = fx416.run()
        self.assertEqual(rc, 0)
        self.assertTrue(outcomes_416[-1][1]["insecure"])
        self.assertEqual(outcomes_416[-1][1]["redirects"], ["http://mirror.example.com/already.cmx"])
        self.assertEqual(outcomes_416[-1][1]["final_url"], "http://mirror.example.com/already.cmx")

        # 4) store.py reconcile_one adopts insecure & redirects from installed.json into game record.
        sup_stub = types.SimpleNamespace(
            args=types.SimpleNamespace(
                library=self.lib_dir,
                downloads=self.dl_dir,
                saves=self.saves_dir,
                profiles=os.path.join(self.tmp, "profiles.json"),
                profile="default",
                results=self.results_dir,
                runtime_dir=self.tmp,
                fetch_python=sys.executable,
                download_stall=5.0,
                download_reserve=0,
                scope=False,
                allow_private=False,
            ),
            caps=dict(validate.CAPS),
            lock=threading.RLock(),
            events=mock.Mock(),
            broadcast=mock.Mock(),
            running_game_id=lambda: None,
            game=None,
            revoke_game_network=lambda gid, cb: cb(None),
        )
        lib = store.Library(sup_stub)
        try:
            rec = lib.new_record(url416, url416, gid416)
            rec["state"] = "downloading"
            notes = []
            lib.reconcile_one(rec, notes)
            self.assertEqual(rec["state"], "installed")
            self.assertTrue(rec["insecure"])
            self.assertEqual(rec["redirects"], ["http://mirror.example.com/already.cmx"])
            self.assertEqual(rec["final_url"], "http://mirror.example.com/already.cmx")
        finally:
            lib.writer.flush()


class SupervisorHardeningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sup-hardening-")
        self.carts = os.path.join(self.tmp, "carts")
        self.results = os.path.join(self.tmp, "results")
        self.library = os.path.join(self.tmp, "library")
        self.downloads = os.path.join(self.tmp, "downloads")
        self.saves = os.path.join(self.tmp, "saves")
        self.run_dir = os.path.join(self.tmp, "run")
        for d in (self.carts, self.results, self.library, self.downloads, self.saves, self.run_dir):
            os.makedirs(d, exist_ok=True)
        self.args = sup_mod.arg_parser().parse_args([
            "--no-scope",
            "--focus", "none",
            "--socket", os.path.join(self.run_dir, "couchmix.sock"),
            "--runtime-dir", self.run_dir,
            "--carts", self.carts,
            "--results", self.results,
            "--library", self.library,
            "--downloads", self.downloads,
            "--saves", self.saves,
            "--drm", "",
            "--gpu-mem-poll", "0",
        ])
        self.sup = sup_mod.Supervisor(self.args)

    def tearDown(self):
        try:
            os.close(self.sup.wake_r)
            os.close(self.sup.wake_w)
        except OSError:
            pass
        self.sup.library.writer.flush()
        self.sup.events.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_transient_stop_game_scope_timeout_recovers_via_watchdog_backoff(self):
        self.sup.args.scope = True
        g = self.sup.new_game(
            "probe.cmx", None, "default", "probe",
            os.path.join(self.saves, "default", "dev-probe"),
            os.path.join(self.library, "caches", "dev-probe"),
            {"cart": "probe.cmx", "extra_args": [], "game": None, "profile": "default", "network_grant": None},
        )
        g.proc = types.SimpleNamespace(pid=5001, returncode=0, poll=lambda: 0)
        g.pid = 5001
        g.unit = "couchmix-game-5001-1"
        g.exited.set()
        self.sup.game = g
        self.sup.state = "running"

        attempts = []

        def flaky_stop(game):
            attempts.append(len(attempts) + 1)
            if len(attempts) == 1:
                with self.sup.lock:
                    game.scope_cleanup_error = "Transient timeout stopping scope"
                return False
            with self.sup.lock:
                game.scope_cleanup_error = None
            return True

        with mock.patch.object(self.sup, "stop_game_scope", side_effect=flaky_stop):
            self.sup.finish_game_scope(g, 0)
            # First attempt failed: still running, scheduled for retry.
            self.assertFalse(g.reaped)
            self.assertIs(self.sup.game, g)
            self.assertEqual(self.sup.state, "running")
            self.assertEqual(g.scope_retry_delay, 1.0)

            # Before retry_at, watchdog_tick does not spawn a retry.
            self.sup.watchdog_tick(now=g.scope_retry_at - 0.1)
            self.assertEqual(len(attempts), 1)

            # At/after retry_at, watchdog_tick retries and completes game_ended() exactly once.
            self.sup.watchdog_tick(now=g.scope_retry_at + 0.01)
            deadline = time.monotonic() + 3.0
            while not g.reaped and time.monotonic() < deadline:
                time.sleep(0.02)

        self.assertEqual(len(attempts), 2)
        self.assertTrue(g.reaped)
        self.assertIsNone(self.sup.game)
        self.assertEqual(self.sup.state, "idle")

    def _write_fake_proc_stat(self, proc_root, pid, ppid, start_ticks):
        pdir = os.path.join(proc_root, str(pid))
        os.makedirs(pdir, exist_ok=True)
        fields = ["0"] * 22
        fields[0] = "R"
        fields[1] = str(ppid)
        fields[19] = str(start_ticks)
        with open(os.path.join(pdir, "stat"), "w") as f:
            f.write(f"{pid} (proc) " + " ".join(fields) + "\n")

    def test_reap_stale_skips_reused_pids_and_cleans_jail_pid_after_game_exit(self):
        proc_root = os.path.join(self.tmp, "proc")
        os.makedirs(proc_root, exist_ok=True)
        self.sup.proc_root = proc_root

        # Case 1: All three PIDs were reused by unrelated processes (different start_ticks).
        self._write_fake_proc_stat(proc_root, 1111, 1, 999)
        self._write_fake_proc_stat(proc_root, 2222, 1, 999)
        self._write_fake_proc_stat(proc_root, 3333, 1, 999)
        with open(self.sup.pidfile(), "w") as f:
            f.write("1111 - 2222 3333 100 200 300\n")

        with mock.patch("os.kill") as kill_mock, mock.patch("os.killpg") as killpg_mock:
            self.sup.reap_stale()
        kill_mock.assert_not_called()
        killpg_mock.assert_not_called()
        self.assertFalse(os.path.exists(self.sup.pidfile()))

        # Case 2: Matching start_ticks; game_pid exits immediately after SIGTERM (raising
        # ProcessLookupError on to_game(0)), and jail_pid + wrapper pid MUST still get SIGKILL!
        self._write_fake_proc_stat(proc_root, 4100, 1, 100)
        self._write_fake_proc_stat(proc_root, 4200, 4300, 200)
        self._write_fake_proc_stat(proc_root, 4300, 4100, 300)
        with open(self.sup.pidfile(), "w") as f:
            f.write("4100 - 4200 4300 100 200 300\n")

        signals_sent = []

        def fake_kill(pid, sig):
            if sig == 0 and pid == 4200 and (4200, signal.SIGTERM) in signals_sent:
                raise ProcessLookupError
            if sig != 0:
                signals_sent.append((pid, sig))

        with mock.patch("os.kill", side_effect=fake_kill), \
                mock.patch("os.killpg"), \
                mock.patch("time.sleep"):
            self.sup.reap_stale()

        self.assertIn((4200, signal.SIGTERM), signals_sent)
        self.assertIn((4300, signal.SIGKILL), signals_sent)
        self.assertIn((4100, signal.SIGKILL), signals_sent)
        self.assertFalse(os.path.exists(self.sup.pidfile()))

    def test_rapid_exit_over_save_max_enforces_quota_and_preserves_settled_saves(self):
        save_dir = os.path.join(self.saves, "default", "dev-rapid")
        os.makedirs(save_dir, exist_ok=True)
        good_save = os.path.join(save_dir, "slot1.dat")
        with open(good_save, "wb") as f:
            f.write(b"valid-progress")
        outside_target = os.path.join(self.tmp, "outside.txt")
        with open(outside_target, "wb") as f:
            f.write(b"keep-me")

        g = self.sup.new_game(
            "rapid.cmx", None, "default", "rapid", save_dir, None,
            {"cart": "rapid.cmx", "extra_args": [], "game": None, "profile": "default", "network_grant": None},
        )
        g.save_dir = save_dir
        g.saves = sup_mod.SaveWatch(save_dir, 1024)  # 1 KiB quota; slot1.dat is settled at launch!

        # Simulate cart writing a 10 KiB burst + symlink and exiting BEFORE the first 250ms tick!
        burst = os.path.join(save_dir, "burst.bin")
        with open(burst, "wb") as f:
            f.write(b"X" * 10240)
        os.symlink(outside_target, os.path.join(save_dir, "evil_link"))
        g.proc = types.SimpleNamespace(pid=999999, returncode=0, poll=lambda: 0)
        g.pid = 999999
        g.exited.set()
        self.sup.game = g

        self.sup.watch_saves(g)

        self.assertEqual(g.kill_reason, "save_too_large")
        self.assertIn("more than", g.kill_detail)
        self.assertFalse(os.path.exists(burst))
        self.assertFalse(os.path.lexists(os.path.join(save_dir, "evil_link")))
        self.assertEqual(Path(outside_target).read_bytes(), b"keep-me")
        self.assertEqual(Path(good_save).read_bytes(), b"valid-progress")

    def test_dev_cart_traversal_symlinks_and_shared_lib_validation(self):
        outside_dir = os.path.join(self.tmp, "outside-cart")
        os.makedirs(os.path.join(outside_dir, "bin"), exist_ok=True)
        Path(outside_dir, "manifest.json").write_text(json.dumps(DEFAULT_MANIFEST))
        Path(outside_dir, "bin", "game").write_bytes(elf())
        os.symlink(outside_dir, os.path.join(self.carts, "linked_dir"))

        outside_cmx = os.path.join(self.tmp, "outside.cmx")
        Path(outside_cmx).write_bytes(cart())
        os.symlink(outside_cmx, os.path.join(self.carts, "linked.cmx"))

        for bad in ("", ".", "..", "../outside-cart", "a/b.cmx", "bad\x00.cmx", "linked_dir", "linked.cmx"):
            with self.subTest(bad=bad):
                self.assertIsNone(self.sup.dev_cart_path(bad))
                _, tree, problem = self.sup.check_dev_cart(bad)
                self.assertIsNone(tree)
                self.assertIsNotNone(problem)
                del_res = self.sup.delete_dev_cart(bad)
                self.assertFalse(del_res["ok"])
                launch_res = self.sup.launch(cart=bad)
                self.assertFalse(launch_res["ok"])

        # Outside targets were never deleted!
        self.assertTrue(os.path.isdir(outside_dir))
        self.assertTrue(os.path.isfile(outside_cmx))

        # list skips symlinked dev carts and returns [] when --carts is missing.
        self.assertEqual(self.sup.handle(None, {"cmd": "list"})["carts"], [])
        shutil.rmtree(self.carts)
        self.assertEqual(self.sup.handle(None, {"cmd": "list"})["carts"], [])
        os.makedirs(self.carts, exist_ok=True)

        # Directory dev cart shared library checks (manifest.check_shared_lib):
        tree = os.path.join(self.carts, "goodtree")
        os.makedirs(os.path.join(tree, "bin"), exist_ok=True)
        os.makedirs(os.path.join(tree, "lib"), exist_ok=True)
        Path(tree, "manifest.json").write_text(json.dumps(DEFAULT_MANIFEST))
        Path(tree, "bin", "game").write_bytes(elf())
        Path(tree, "lib", "libok.so.1").write_bytes(shared_lib_elf())
        _, ok_tree, problem = self.sup.check_dev_cart("goodtree", tree)
        self.assertEqual(ok_tree, tree)
        self.assertIsNone(problem)

        # Wrong-architecture .so in lib/ is rejected!
        Path(tree, "lib", "libbad.so").write_bytes(x86_program())
        _, bad_tree, problem = self.sup.check_dev_cart("goodtree", tree)
        self.assertIsNone(bad_tree)
        self.assertEqual(problem[0], "bad_elf")

        # 4 KiB-aligned .so in lib/ is rejected!
        Path(tree, "lib", "libbad.so").write_bytes(shared_lib_elf(align=0x1000))
        _, bad_tree, problem = self.sup.check_dev_cart("goodtree", tree)
        self.assertIsNone(bad_tree)
        self.assertEqual(problem[0], "bad_elf")
        os.unlink(os.path.join(tree, "lib", "libbad.so"))

        # Symlink inside lib/ is rejected!
        os.symlink(outside_cmx, os.path.join(tree, "lib", "liblink.so"))
        _, bad_tree, problem = self.sup.check_dev_cart("goodtree", tree)
        self.assertIsNone(bad_tree)
        self.assertEqual(problem[0], "bad_tree")

        # delete_dev_cart removes directory dev cart without following the symlink inside lib/!
        self.assertTrue(self.sup.delete_dev_cart("goodtree")["ok"])
        self.assertFalse(os.path.exists(tree))
        self.assertTrue(os.path.isfile(outside_cmx))

    def test_launch_extra_args_set_pads_and_pad_lost_validation(self):
        tree = os.path.join(self.carts, "argtree")
        os.makedirs(os.path.join(tree, "bin"), exist_ok=True)
        Path(tree, "manifest.json").write_text(json.dumps(DEFAULT_MANIFEST))
        Path(tree, "bin", "game").write_bytes(elf())

        bad_arg_cases = [
            "not-a-list",
            123,
            None,
            [123],
            ["bad\x00arg"],
            ["x" * (cartmanifest.MAX_ARG_LEN + 1)],
            ["a"] * (cartmanifest.MAX_ARGS + 1),
            ["a"] * cartmanifest.MAX_ARGS,  # len(man.exec) + 64 > MAX_ARGS
            ["--script-budget-profile"],
            ["--script-budget-profile=unlimited"],
        ]
        for bad_args in bad_arg_cases:
            with self.subTest(bad_args=repr(bad_args)[:60]):
                r = self.sup.handle(None, {"cmd": "launch", "cart": "argtree", "args": bad_args})
                self.assertFalse(r["ok"])
                self.assertEqual(r["error"], "bad_args")

        # set_pads validation
        for bad_pads in (
            5,
            None,
            ["pad-a"],
            {"-1": "pad-a"},
            {"abc": "pad-a"},
            {True: "pad-a"},
            {"0": ""},
            {"0": 123},
            {"0": {"key": ""}},
            {"0": {"key": 99}},
            {"0": "pad-a", "00": "pad-b"},
        ):
            with self.subTest(bad_pads=bad_pads):
                r = self.sup.handle(None, {"cmd": "set_pads", "pads": bad_pads})
                self.assertFalse(r["ok"])
                self.assertEqual(r["error"], "bad_pads")

        self.assertTrue(self.sup.handle(None, {"cmd": "set_pads", "pads": {0: "pad-0", "1": {"key": "pad-1"}}})["ok"])
        self.assertEqual(self.sup.slots, {
            "0": {"key": "pad-0", "connected": True},
            "1": {"key": "pad-1", "connected": True},
        })

        # pad_lost guards
        for bad_msg in (
            {"cmd": "pad_lost"},
            {"cmd": "pad_lost", "key": ""},
            {"cmd": "pad_lost", "key": 123},
            {"cmd": "pad_lost", "slot": -1},
            {"cmd": "pad_lost", "slot": True},
        ):
            r = self.sup.handle(None, bad_msg)
            self.assertFalse(r["ok"])
            self.assertEqual(r["error"], "bad_pad")

        self.assertEqual(self.sup.handle(None, {"cmd": "pad_lost", "key": "pad-0"})["ok"], True)

    def test_spawn_game_passes_devnull_stdin_and_closes_fds_on_popen_exception(self):
        tree = os.path.join(self.carts, "spawntree")
        os.makedirs(os.path.join(tree, "bin"), exist_ok=True)
        Path(tree, "manifest.json").write_text(json.dumps(DEFAULT_MANIFEST))
        Path(tree, "bin", "game").write_bytes(elf())
        man = cartmanifest.Manifest(DEFAULT_MANIFEST)
        save_dir = os.path.join(self.saves, "default", "dev-spawntree")
        cache_dir = os.path.join(self.library, "caches", "dev-spawntree")
        os.makedirs(save_dir, exist_ok=True)
        os.makedirs(cache_dir, exist_ok=True)
        g = self.sup.new_game("spawntree", None, "default", "spawntree", save_dir, cache_dir, {}, man, tree)

        fake_jail = mock.MagicMock()
        fake_jail.build.return_value = (["/bin/false"], ())

        created_pipes = []
        real_pipe = os.pipe

        def tracked_pipe():
            pair = real_pipe()
            created_pipes.extend(pair)
            return pair

        seen_kwargs = {}

        def raising_popen(*args, **kwargs):
            seen_kwargs.update(kwargs)
            raise ValueError("unexpected Popen failure")

        with mock.patch.object(sup_mod.cartjail, "Jail", return_value=fake_jail), \
                mock.patch("os.pipe", side_effect=tracked_pipe), \
                mock.patch("subprocess.Popen", side_effect=raising_popen):
            with self.assertRaises(ValueError):
                self.sup.spawn_game(g)

        self.assertEqual(seen_kwargs.get("stdin"), subprocess.DEVNULL)
        self.assertEqual(len(created_pipes), 4)
        for fd in created_pipes:
            with self.assertRaises(OSError):
                os.fstat(fd)
        fake_jail.close.assert_called_once_with()
        fake_jail.release.assert_called_once_with()
        self.assertIsNone(g.jail)

    def test_deeply_nested_json_recursion_error_caught_everywhere(self):
        deep = "[" * 1500 + "]" * 1500
        rec_path = os.path.join(self.tmp, "published.json")
        Path(rec_path).write_text(deep)
        ret_path = os.path.join(self.tmp, "retire.json")
        Path(ret_path).write_text(deep)

        gid = "a" * 16
        gdir = os.path.join(self.library, gid)
        os.makedirs(gdir, exist_ok=True)
        Path(gdir, "game.json").write_text(deep)
        Path(self.downloads, gid + ".part").write_bytes(b"1234")
        Path(self.downloads, gid + ".json").write_text(deep)
        Path(self.sup.dev_failures_path).write_text(deep)

        fx = fetch.Fetch(argparse.Namespace(
            url="https://example.com/g.cmx", id=gid, library=self.library, downloads=self.downloads,
        ))

        real_loads = json.loads

        def raising_loads(s, *args, **kwargs):
            txt = s.decode("utf-8", "replace") if isinstance(s, (bytes, bytearray)) else str(s)
            if txt.startswith("[[[["):
                raise RecursionError("maximum recursion depth exceeded")
            return real_loads(s, *args, **kwargs)

        with mock.patch("json.loads", side_effect=raising_loads):
            # 1) dev_install.read_json converts RecursionError to ValueError
            with self.assertRaises(ValueError):
                dev_install.read_json(rec_path)

            # 2) dev_retirement._read converts RecursionError to ValueError
            with self.assertRaises(ValueError):
                dev_retirement._read(ret_path)

            # 3) store.py reconcile & partial handle RecursionError without crashing
            notes = self.sup.library.reconcile()
            self.assertTrue(any(kind == "orphan" for kind, _ in notes))
            Path(self.downloads, gid + ".part").write_bytes(b"1234")
            Path(self.downloads, gid + ".json").write_text(deep)
            self.assertEqual(self.sup.library.partial(gid), {"got": 4, "total": None})

            # 4) supervisor load_failures handles RecursionError cleanly
            self.sup.load_failures()

            # 5) fetch.py load_sidecar and _parse_caps handle RecursionError cleanly
            self.assertIsNone(fx.load_sidecar())
            with self.assertRaises(argparse.ArgumentTypeError):
                fetch._parse_caps(deep)

    def test_sigterm_handler_does_not_raise_systemexit_and_runtime_dir_prefers_run_user(self):
        old_handler = signal.getsignal(signal.SIGTERM)
        try:
            handler = sup_mod.install_sigterm_handler(self.sup)
            # Calling handler directly (including multiple times, e.g. during finally:) never raises!
            handler(signal.SIGTERM, None)
            handler(signal.SIGTERM, None)
            self.assertTrue(self.sup.stopping)
            self.assertEqual(os.read(self.sup.wake_r, 16), b"xx")
        finally:
            signal.signal(signal.SIGTERM, old_handler)

        uid = os.getuid()
        fake_st = os.stat_result((stat.S_IFDIR | 0o700, 1, 1, 1, uid, 0, 0, 0, 0, 0))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("XDG_RUNTIME_DIR", None)
            with mock.patch("os.lstat", return_value=fake_st) as lstat_mock:
                self.assertEqual(sup_mod.default_runtime_dir(), f"/run/user/{uid}")
                lstat_mock.assert_called_once_with(f"/run/user/{uid}")
            with mock.patch("os.lstat", side_effect=FileNotFoundError):
                self.assertEqual(sup_mod.default_runtime_dir(), "/tmp")

    def test_serve_binds_socket_mode_0600_and_exits_cleanly_on_stopping(self):
        sock_dir = tempfile.mkdtemp(prefix="sup-sock-", dir="/tmp")
        try:
            self.sup.args.socket = os.path.join(sock_dir, "couchmix.sock")
            ready = threading.Event()
            seen_mode = []

            def on_notify(msg):
                if msg == "READY=1":
                    seen_mode.append(stat.S_IMODE(os.lstat(self.sup.args.socket).st_mode))
                    self.sup.stopping = True
                    self.sup.wake_serve()
                    ready.set()

            with mock.patch.object(sup_mod, "sd_notify", side_effect=on_notify):
                t = threading.Thread(target=self.sup.serve, daemon=True)
                t.start()
                self.assertTrue(ready.wait(5.0))
                t.join(5.0)
                self.assertFalse(t.is_alive())
            self.assertEqual(seen_mode, [0o600])
        finally:
            shutil.rmtree(sock_dir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
