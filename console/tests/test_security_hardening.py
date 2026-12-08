#!/usr/bin/env python3
"""Unit tests for supervisor and library security & reliability hardening."""

import argparse
import contextlib
import io
import json
import os
import shutil
import signal
import socket
import stat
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
from test_library_kit import DEFAULT_MANIFEST, cart, cart_manifest_bytes, elf
from test_library_supervisor import load_supervisor

from library import dev_install, dev_retirement, fetch, store, urls, validate
from runner import manifest as cartmanifest

sup_mod = load_supervisor()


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
        url = "http://rebind.example.com/game.cmx.json"
        a = argparse.Namespace(
            url=url,
            id=urls.game_id(url),
            library="/tmp/lib",
            downloads="/tmp/dl",
            stall=2.0,
            reserve=0,
            progress_every=0.25,
            slow_rate=fetch.SLOW_RATE,
            allow_private=False,
        )
        fx = fetch.Fetch(a)
        public_info = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80))]
        rebound_info = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))]

        with mock.patch("socket.getaddrinfo", side_effect=[public_info, rebound_info]), \
                mock.patch("socket.socket") as sock_cls:
            fx.resolve(url)  # passes on public IP
            with self.assertRaises(fetch.Fail) as cm:
                fx._open(url, method="GET")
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
            front_flag=None,
            slow_rate=fetch.SLOW_RATE,
            allow_private=False,
        )
        return fetch.Fetch(a), gid

    def test_resume_206_and_416_preserve_insecure_and_redirects(self):
        man_url = "https://games.example.com/game.cmx.json"
        cart_url = "https://games.example.com/game.cmx"
        http_hop = "http://cdn.example.com/game.cmx"
        man_bytes = cart_manifest_bytes(self.cart_bytes, cart_url="game.cmx")

        # 1) Initial download redirects cart https -> http and stops halfway.
        fx1, gid = self._make_fetch(man_url)
        half = len(self.cart_bytes) // 2

        def open_initial(target, *, method="GET", headers=None, **_kw):
            if target == man_url:
                return 200, {"ETag": '"m1"', "Content-Type": "application/json"}, man_url, FakeHTTPResponse(man_bytes, url=man_url)
            fx1.hops[:] = [http_hop]
            return 200, {
                "ETag": '"v1"',
                "Content-Length": str(len(self.cart_bytes)),
                "Content-Type": "application/octet-stream",
            }, http_hop, FakeHTTPResponse(self.cart_bytes[:half], status=200, url=http_hop)

        fx1.resolve = lambda _u=None: None
        fx1._open = open_initial
        with self.assertRaises(fetch.Fail) as cm:
            fx1.run()
        self.assertEqual(cm.exception.kind, "interrupted")

        sc = fx1.load_sidecar()
        self.assertTrue(sc["insecure"])
        self.assertEqual(sc["redirects"], [http_hop])

        # 2) Resume via 206 over direct https (no new hops) still preserves insecure=True & redirects!
        fx2, _ = self._make_fetch(man_url)
        fx2.resolve = lambda _u=None: None

        def open_resume_206(target, *, method="GET", headers=None, **_kw):
            if target == man_url:
                return 200, {"ETag": '"m1"', "Content-Type": "application/json"}, man_url, FakeHTTPResponse(man_bytes, url=man_url)
            self.assertEqual((headers or {}).get("Range"), f"bytes={half}-")
            fx2.hops[:] = []
            return 206, {
                "ETag": '"v1"',
                "Content-Range": f"bytes {half}-{len(self.cart_bytes) - 1}/{len(self.cart_bytes)}",
                "Content-Type": "application/octet-stream",
            }, cart_url, FakeHTTPResponse(self.cart_bytes[half:], status=206, url=cart_url)

        fx2._open = open_resume_206
        outcomes = []
        with mock.patch.object(fetch, "finish", side_effect=lambda state, **msg: outcomes.append((state, msg))):
            rc = fx2.run()
        self.assertEqual(rc, 0)
        self.assertEqual(outcomes[-1][0], "installed")
        self.assertTrue(outcomes[-1][1]["insecure"])
        self.assertEqual(outcomes[-1][1]["redirects"], [http_hop])

        with open(os.path.join(self.lib_dir, gid, "installed.json")) as f:
            inst = json.load(f)
        self.assertTrue(inst["insecure"])
        self.assertEqual(inst["redirects"], [http_hop])

        # 3) HTTP 416 already-complete resume path also preserves sidecar insecure & redirects.
        url416 = "https://games.example.com/already.cmx.json"
        cart416 = "https://games.example.com/already.cmx"
        man416 = cart_manifest_bytes(self.cart_bytes, cart_url="already.cmx")
        fx416, gid416 = self._make_fetch(url416)
        with open(fx416.part, "wb") as f:
            f.write(self.cart_bytes)
        fetch.write_json_atomic(fx416.side, {
            "url": url416,
            "cart_url": cart416,
            "expected_sha256": fetch.hashlib.sha256(self.cart_bytes).hexdigest(),
            "cart_etag": '"v2"',
            "cart_last_modified": None,
            "total": len(self.cart_bytes),
            "final_url": "http://mirror.example.com/already.cmx.json",
            "redirects": ["http://mirror.example.com/already.cmx"],
            "insecure": True,
            "started": time.time(),
        })
        fx416.resolve = lambda _u=None: None

        def open_416(target, *, method="GET", headers=None, **_kw):
            if target == url416:
                return 200, {"ETag": '"m416"', "Content-Type": "application/json"}, "http://mirror.example.com/already.cmx.json", FakeHTTPResponse(man416, url="http://mirror.example.com/already.cmx.json")
            return 416, {}, cart416, FakeHTTPResponse(b"", status=416, url=cart416)

        fx416._open = open_416
        outcomes_416 = []
        with mock.patch.object(fetch, "finish", side_effect=lambda state, **msg: outcomes_416.append((state, msg))):
            rc = fx416.run()
        self.assertEqual(rc, 0)
        self.assertTrue(outcomes_416[-1][1]["insecure"])
        self.assertIn("http://mirror.example.com/already.cmx", outcomes_416[-1][1]["redirects"])
        self.assertEqual(outcomes_416[-1][1]["final_url"], "http://mirror.example.com/already.cmx.json")

        # 4) store.py reconcile_one adopts insecure & redirects from installed.json into game record.
        sup_stub = types.SimpleNamespace(
            args=types.SimpleNamespace(
                library=self.lib_dir,
                downloads=self.dl_dir,
                saves=self.saves_dir,
                profiles=os.path.join(self.tmp, "profiles.json"),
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
        )
        lib = store.Library(sup_stub)
        try:
            rec = lib.new_record(url416, url416, gid416)
            rec["state"] = "downloading"
            notes = []
            lib.reconcile_one(rec, notes)
            self.assertEqual(rec["state"], "installed")
            self.assertTrue(rec["insecure"])
            self.assertIn("http://mirror.example.com/already.cmx", rec["redirects"])
            self.assertEqual(rec["final_url"], "http://mirror.example.com/already.cmx.json")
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
        )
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

    def test_set_pads_and_pad_lost_validation(self):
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

        self.assertTrue(self.sup.handle(None, {"cmd": "set_pads", "pads": {0: "pad-0", "1": "pad-1"}})["ok"])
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
        g = self.sup.new_game("spawntree", None, "default", "spawntree", save_dir, cache_dir, man, tree)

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

    def test_installed_root_never_prefers_rogue_manifest_inside_root(self):
        from runner.tests import harness as cartrun
        game_dir = os.path.join(self.tmp, "installed-game")
        root = os.path.join(game_dir, "root")
        os.makedirs(root, exist_ok=True)
        checked = {**DEFAULT_MANIFEST, "name": "Checked", "exec": ["bin/checked"]}
        rogue = {**DEFAULT_MANIFEST, "name": "Rogue", "exec": ["bin/evil"]}
        Path(game_dir, "manifest.json").write_text(json.dumps(checked))
        Path(root, "manifest.json").write_text(json.dumps(rogue))
        for path in (root, root + "/", root + "/."):
            with self.subTest(path=path):
                self.assertEqual(sup_mod.tree_manifest(path)["exec"], ["bin/checked"])
        Path(root, "bin").mkdir()
        Path(root, "bin/checked").write_bytes(elf())
        self.assertEqual(cartrun.check_tree(root).exec, ["bin/checked"])
        alias = os.path.join(game_dir, "alias")
        os.symlink(root, alias)
        with self.assertRaises(OSError):
            sup_mod.tree_manifest(alias + "/.")

    def _read_events(self):
        self.sup.events.flush()
        path = os.path.join(self.results, "events.jsonl")
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(line) for line in f if line.strip()]

    def _setup_cgroup_game(self, unit="couchmix-game-1-1", pid=4242):
        cg_root = os.path.join(self.tmp, "cgroup")
        cg_dir = os.path.join(cg_root, f"{unit}.scope")
        sup_cg_dir = os.path.join(cg_root, "couchmix-supervisor.service")
        os.makedirs(cg_dir, exist_ok=True)
        os.makedirs(sup_cg_dir, exist_ok=True)
        Path(cg_dir, "cgroup.freeze").write_text("0")
        Path(sup_cg_dir, "cgroup.freeze").write_text("0")

        log_path = os.path.join(self.results, "runs", "001-test.log")
        frames_path = os.path.join(self.results, "runs", "001-test.frames")
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        g = self.sup.new_game(
            "test.cmx", "game-1", "default", "test",
            os.path.join(self.saves, "default", "game-1"),
            os.path.join(self.library, "caches", "game-1"),
        )
        g.log_path = log_path
        g.frames_path = frames_path
        g.proc = mock.Mock(pid=pid, returncode=0)
        g.pid = pid
        g.game_pid = pid + 1
        g.unit = unit
        g.started = 90.0
        g.first_frame = 91.0
        g.last_beat = 95.0
        g.frame_beat = 95.0
        g.front_since = 91.0
        g.frames = mock.Mock()
        self.sup.game = g
        self.sup.state = "running"

        def fake_cgroup_of(p):
            if p == pid:
                return cg_dir
            if p == os.getpid():
                return sup_cg_dir
            return None

        return g, cg_dir, sup_cg_dir, fake_cgroup_of

    def test_cgroup_freeze_coop_lying_game_and_resume(self):
        g, cg_dir, sup_cg_dir, fake_cgroup_of = self._setup_cgroup_game()
        now = [100.0]
        signals = []
        with (mock.patch.object(sup_mod.time, "monotonic", side_effect=lambda: now[0]),
              mock.patch.object(self.sup, "cgroup_of", side_effect=fake_cgroup_of),
              mock.patch.object(self.sup, "to_game", side_effect=lambda _g, s: signals.append(s)),
              mock.patch.object(self.sup, "mute_rumble", return_value=2) as mute_mock,
              mock.patch.object(self.sup, "focus"),
              mock.patch.object(self.sup, "front")):
            self.assertTrue(self.sup.home()["ok"])
            self.assertEqual(signals, [signal.SIGUSR1])

            # Lying/slow-audio cooperative game emits S at 100.05s.
            now[0] = 100.05
            with mock.patch.object(self.sup, "heartbeat_lines", return_value=iter(["S 10 500000\n"])):
                self.sup.read_heartbeat(g)
            self.assertTrue(g.suspended)

            # Before coop_pause_fallback (0.3s): must NOT freeze yet (allows audio fade-out).
            now[0] = 100.20
            self.sup.watchdog_tick(now=now[0])
            self.assertEqual(Path(cg_dir, "cgroup.freeze").read_text(), "0")
            self.assertFalse(g.cgroup_frozen)

            # Past coop_pause_fallback: freezes cgroup and emits pause_freeze without pause_fallback or rumble mute.
            now[0] = 100.35
            self.sup.watchdog_tick(now=now[0])
            self.assertEqual(Path(cg_dir, "cgroup.freeze").read_text(), "1")
            self.assertEqual(Path(sup_cg_dir, "cgroup.freeze").read_text(), "0")
            self.assertTrue(g.cgroup_frozen)
            self.assertFalse(g.sigstop_fallback)
            self.assertFalse(g.rumble_muted)
            self.assertEqual(g.stopped_at, 100.35)
            self.assertEqual(signals, [signal.SIGUSR1])
            mute_mock.assert_not_called()

            evs = self._read_events()
            self.assertEqual([e for e in evs if e["kind"] == "pause_fallback"], [])
            freezes = [e for e in evs if e["kind"] == "pause_freeze"]
            self.assertEqual(len(freezes), 1)
            self.assertEqual(freezes[0]["waited"], 0.35)

            # resume() writes "0", clears frozen state, sends SIGUSR2 (no SIGCONT), and adjusts frame_beat.
            g.frame_beat = 99.0
            now[0] = 105.35
            self.assertTrue(self.sup.resume()["ok"])
            self.assertEqual(Path(cg_dir, "cgroup.freeze").read_text(), "0")
            self.assertFalse(g.cgroup_frozen)
            self.assertFalse(g.suspended)
            self.assertIsNone(g.stopped_at)
            self.assertAlmostEqual(g.frame_beat, 99.0 + 5.0)
            self.assertEqual(signals, [signal.SIGUSR1, signal.SIGUSR2])
            mute_mock.assert_not_called()

    def test_quit_after_case2_cgroup_freeze_thaws_and_preserves_shutdown_frame_beat(self):
        g, cg_dir, _, fake_cgroup_of = self._setup_cgroup_game()
        g.frame_beat = 95.0
        now = [100.0]
        with (mock.patch.object(sup_mod.time, "monotonic", side_effect=lambda: now[0]),
              mock.patch.object(self.sup, "cgroup_of", side_effect=fake_cgroup_of),
              mock.patch.object(self.sup, "to_game"),
              mock.patch.object(self.sup, "close_window", return_value=False),
              mock.patch.object(self.sup, "mute_rumble"),
              mock.patch.object(self.sup, "focus"),
              mock.patch.object(self.sup, "front"),
              mock.patch.object(sup_mod, "later")):
            self.assertTrue(self.sup.home()["ok"])
            now[0] = 100.05
            with mock.patch.object(self.sup, "heartbeat_lines", return_value=iter(["S 10 500000\n"])):
                self.sup.read_heartbeat(g)
            self.assertTrue(g.suspended)

            # Case 2 freezes the lying cooperative game once coop_pause_fallback elapses.
            now[0] = 100.35
            self.sup.watchdog_tick(now=now[0])
            self.assertTrue(g.cgroup_frozen)
            self.assertFalse(g.sigstop_fallback)
            self.assertEqual(Path(cg_dir, "cgroup.freeze").read_text(), "1")

            # Quitting 60s later thaws cgroup, clears stopped_at, and sets frame_beat == term_at
            # (never double-adding freeze time onto term_at).
            now[0] = 160.35
            reply = self.sup.quit()
            self.assertTrue(reply["ok"])
            self.assertEqual(Path(cg_dir, "cgroup.freeze").read_text(), "0")
            self.assertFalse(g.cgroup_frozen)
            self.assertIsNone(g.stopped_at)
            self.assertEqual(g.term_at, 160.35)
            self.assertEqual(g.frame_beat, g.term_at)

    def test_cgroup_freeze_unresponsive_game_mutes_rumble_and_thaws_on_resume_and_kill(self):
        g, cg_dir, _, fake_cgroup_of = self._setup_cgroup_game()
        now = [100.0]
        events_order = []

        def fake_to_game(_g, sig):
            events_order.append(("to_game", sig, Path(cg_dir, "cgroup.freeze").read_text(), g.cgroup_frozen, g.stopped_at))

        def fake_close_window(_g):
            events_order.append(("close_window", Path(cg_dir, "cgroup.freeze").read_text(), g.cgroup_frozen, g.stopped_at))
            return False

        with (mock.patch.object(sup_mod.time, "monotonic", side_effect=lambda: now[0]),
              mock.patch.object(self.sup, "cgroup_of", side_effect=fake_cgroup_of),
              mock.patch.object(self.sup, "to_game", side_effect=fake_to_game),
              mock.patch.object(self.sup, "close_window", side_effect=fake_close_window),
              mock.patch.object(self.sup, "mute_rumble", return_value=2) as mute_mock,
              mock.patch.object(self.sup, "focus"),
              mock.patch.object(self.sup, "front")):
            self.assertTrue(self.sup.home()["ok"])
            now[0] = 100.35
            self.sup.watchdog_tick(now=now[0])

            self.assertEqual(Path(cg_dir, "cgroup.freeze").read_text(), "1")
            self.assertTrue(g.cgroup_frozen)
            self.assertFalse(g.sigstop_fallback)
            self.assertTrue(g.rumble_muted)
            mute_mock.assert_called_once_with(True)
            fb = [e for e in self._read_events() if e["kind"] == "pause_fallback"]
            self.assertEqual(len(fb), 1)
            self.assertEqual((fb[0]["mode"], fb[0]["pads"]), ("cgroup_freeze", 2))

            # resume() thaws, sends SIGUSR2, adjusts frame_beat, and unmutes rumble.
            g.frame_beat = 98.0
            now[0] = 104.35
            mute_mock.reset_mock()
            self.assertTrue(self.sup.resume()["ok"])
            self.assertEqual(Path(cg_dir, "cgroup.freeze").read_text(), "0")
            self.assertFalse(g.cgroup_frozen)
            self.assertFalse(g.rumble_muted)
            self.assertAlmostEqual(g.frame_beat, 98.0 + 4.0)
            mute_mock.assert_called_once_with(False)

            # Freeze again, then quit() -> kill_game(SIGTERM) must thaw BEFORE close_window and to_game.
            now[0] = 110.0
            self.assertTrue(self.sup.home()["ok"])
            now[0] = 110.35
            self.sup.watchdog_tick(now=now[0])
            self.assertEqual(Path(cg_dir, "cgroup.freeze").read_text(), "1")

            events_order.clear()
            mute_mock.reset_mock()
            with mock.patch.object(sup_mod, "later"):
                self.assertTrue(self.sup.quit()["ok"])
            self.assertEqual(events_order, [
                ("close_window", "0", False, None),
                ("to_game", signal.SIGTERM, "0", False, None),
            ])
            # game_ended() unmutes rumble since game.rumble_muted was still True.
            self.sup.game_ended(g, 0)
            mute_mock.assert_called_once_with(False)
            self.assertFalse(g.rumble_muted)

        # Direct kill_game(SIGKILL) while cgroup_frozen also thaws BEFORE to_game(SIGKILL).
        g2, cg_dir2, _, fake_cgroup_of2 = self._setup_cgroup_game(unit="couchmix-game-1-2", pid=4343)
        kill_order = []
        with (mock.patch.object(sup_mod.time, "monotonic", side_effect=lambda: now[0]),
              mock.patch.object(self.sup, "cgroup_of", side_effect=fake_cgroup_of2),
              mock.patch.object(self.sup, "to_game", side_effect=lambda _g, s: kill_order.append(
                  (s, Path(cg_dir2, "cgroup.freeze").read_text(), g2.cgroup_frozen, g2.stopped_at))),
              mock.patch.object(self.sup, "mute_rumble", return_value=1) as mute_mock2,
              mock.patch.object(self.sup, "focus"),
              mock.patch.object(self.sup, "front")):
            now[0] = 120.0
            self.assertTrue(self.sup.home()["ok"])
            now[0] = 120.35
            self.sup.watchdog_tick(now=now[0])
            self.assertEqual(Path(cg_dir2, "cgroup.freeze").read_text(), "1")
            kill_order.clear()
            with self.sup.lock:
                self.sup.kill_game("oom", "oom", signal.SIGKILL)
            self.assertEqual(kill_order, [(signal.SIGKILL, "0", False, None)])
            self.sup.game_ended(g2, -signal.SIGKILL)
            mute_mock2.assert_called_with(False)

    def test_cgroup_freeze_safety_guards_and_stop_game_scope_thaw(self):
        g, cg_dir, sup_cg_dir, fake_cgroup_of = self._setup_cgroup_game()
        with mock.patch.object(self.sup, "cgroup_of", side_effect=fake_cgroup_of):
            # 1) Never freeze when game.unit is None (even if game.cgroup points at a cgroup with cgroup.freeze).
            g.unit = None
            g.cgroup = cg_dir
            self.assertFalse(self.sup._freeze_game_cgroup(g))
            self.assertEqual(Path(cg_dir, "cgroup.freeze").read_text(), "0")

            # 2) Never freeze supervisor's own cgroup even if game.unit matches its basename!
            g.unit = "couchmix-supervisor.service"
            g.cgroup = sup_cg_dir
            self.assertFalse(self.sup._freeze_game_cgroup(g))
            self.assertEqual(Path(sup_cg_dir, "cgroup.freeze").read_text(), "0")

            # 3) Never freeze if basename does not match unit or unit.scope.
            g.unit = "couchmix-game-9-9"
            g.cgroup = cg_dir
            self.assertFalse(self.sup._freeze_game_cgroup(g))
            self.assertEqual(Path(cg_dir, "cgroup.freeze").read_text(), "0")

            # 4) stop_game_scope thaws frozen cgroup before systemctl --user stop, off self.lock.
            g.unit = "couchmix-game-1-1"
            g.cgroup = cg_dir
            Path(cg_dir, "cgroup.freeze").write_text("1")
            g.cgroup_frozen = True
            seen = []

            def fake_subproc(cmd, **kw):
                seen.append((cmd, Path(cg_dir, "cgroup.freeze").read_text(), g.cgroup_frozen))
                if "Result" in cmd:
                    return types.SimpleNamespace(returncode=0, stdout="success\n", stderr="")
                if "LoadState" in cmd:
                    return types.SimpleNamespace(returncode=0, stdout="LoadState=loaded\nActiveState=inactive\nTasksCurrent=0\n", stderr="")
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")

            with mock.patch.object(sup_mod.subprocess, "run", side_effect=fake_subproc):
                self.assertTrue(self.sup.stop_game_scope(g))
            self.assertTrue(seen)
            for cmd, freeze_val, flag in seen:
                self.assertEqual(freeze_val, "0", cmd)
                self.assertFalse(flag, cmd)

            # 5) _thaw_game_cgroup clears cgroup_frozen even when cgroup directory already vanished (OSError).
            shutil.rmtree(cg_dir)
            g.cgroup_frozen = True
            self.assertFalse(self.sup._thaw_game_cgroup(g))
            self.assertFalse(g.cgroup_frozen)

    def test_watchdog_check_log_truncates_oversized_run_log_with_zero_heartbeats(self):
        log_path = os.path.join(self.results, "runs", "001-chatty.log")
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        self.sup.run_log_max = 128 * 1024
        with open(log_path, "wb") as f:
            f.write(b"HEADER:" + b"X" * (256 * 1024))

        g = self.sup.new_game(
            "chatty.cmx", None, "default", "chatty",
            os.path.join(self.saves, "default", "dev-chatty"),
            os.path.join(self.library, "caches", "dev-chatty"),
        )
        g.log_path = log_path
        g.proc = types.SimpleNamespace(pid=5555, returncode=None, poll=lambda: None)
        g.pid = 5555
        g.started = 100.0
        g.first_frame = 100.5
        self.sup.game = g
        self.sup.state = "running"

        # Zero heartbeats emitted: watchdog_tick still enforces run_log_max.
        self.sup.watchdog_tick(now=102.0)

        new_size = os.path.getsize(log_path)
        self.assertLess(new_size, 128 * 1024)
        self.assertGreaterEqual(new_size, sup_mod.RUN_LOG_HEAD)
        content = Path(log_path).read_bytes()
        self.assertTrue(content.startswith(b"HEADER:"))
        self.assertIn(b"couchmix-supervisor: log cut back", content)
        cuts = [e for e in self._read_events() if e["kind"] == "run_log_cut"]
        self.assertEqual(len(cuts), 1)
        self.assertEqual(cuts[0]["log"], log_path)

    def test_wait_game_exception_injection_reaps_clears_state_and_allows_next_launch(self):
        self.sup.args.dev_backtraces = True
        self.sup.args.bwrap = "/bin/true"

        next_bytes = cart()
        next_cart = os.path.join(self.carts, "nextgame.cmx")
        Path(next_cart).write_bytes(next_bytes)
        Path(next_cart + ".json").write_bytes(cart_manifest_bytes(next_bytes, cart_url="nextgame.cmx"))

        for idx, phase in enumerate(("symbolize_crash", "read_oom_kills", "jail_release", "finish_game_scope")):
            with self.subTest(phase=phase):
                g = self.sup.new_game(
                    "broken.cmx", None, "default", "broken",
                    os.path.join(self.saves, "default", "dev-broken"),
                    os.path.join(self.library, "caches", "dev-broken"),
                )
                g.proc = mock.Mock()
                g.proc.wait.return_value = -signal.SIGSEGV
                g.pid = 990000 + idx
                g.frames = mock.Mock()
                g.jail = mock.Mock()
                if phase == "jail_release":
                    g.jail.release.side_effect = RuntimeError("boom-jail")
                self.sup.game = g
                self.sup.state = "running"

                patches = []
                if phase == "symbolize_crash":
                    patches.append(mock.patch.object(sup_mod, "symbolize_crash", side_effect=RuntimeError("boom-symbolize")))
                elif phase == "read_oom_kills":
                    patches.append(mock.patch.object(self.sup, "read_oom_kills", side_effect=RuntimeError("boom-oom")))
                elif phase == "finish_game_scope":
                    patches.append(mock.patch.object(self.sup, "finish_game_scope", side_effect=RuntimeError("boom-scope")))

                with patches[0] if patches else contextlib.nullcontext():
                    self.sup.wait_game(g)

                self.assertTrue(g.exited.is_set())
                self.assertTrue(g.reaped)
                self.assertIsNone(self.sup.game)
                self.assertEqual(self.sup.state, "idle")
                evs = self._read_events()
                errs = [e for e in evs if e["kind"] == "wait_game_error" and e["phase"] == phase]
                self.assertTrue(errs, f"missing wait_game_error for {phase}: {evs}")
                self.assertIn("boom-", errs[-1]["error"])

                # Subsequent launch is accepted (not wedged with "a game is already running").
                with mock.patch.object(self.sup, "prepare_dev_launch"):
                    res = self.sup.launch(cart="nextgame.cmx")
                self.assertIsNotNone(res)
                self.assertTrue(res["ok"], res)
                self.assertEqual(self.sup.state, "launching")
                if self.sup.game and self.sup.game.prepare_thread is not None:
                    self.sup.game.prepare_thread.join(2.0)
                self.sup.game = None
                self.sup.state = "idle"

    def test_cgroup_freeze_rejects_none_ancestor_and_symlink_and_falls_back_on_oserror(self):
        g, cg_dir, sup_cg_dir, fake_cgroup_of = self._setup_cgroup_game()
        # 1) cgroup_of(os.getpid()) returning None must fail closed.
        g.cgroup = cg_dir
        with mock.patch.object(self.sup, "cgroup_of", return_value=None):
            self.assertFalse(self.sup._eligible_game_cgroup(g))
            self.assertFalse(self.sup._freeze_game_cgroup(g))
            self.assertEqual(Path(cg_dir, "cgroup.freeze").read_text(), "0")

        # 2) Ancestor cgroup of supervisor must be rejected.
        anc_dir = os.path.join(self.tmp, "ancestor.scope")
        child_sup = os.path.join(anc_dir, "couchmix-supervisor.service")
        os.makedirs(child_sup, exist_ok=True)
        Path(anc_dir, "cgroup.freeze").write_text("0")
        g.unit = "ancestor"
        g.cgroup = anc_dir
        with mock.patch.object(self.sup, "cgroup_of", return_value=child_sup):
            self.assertFalse(self.sup._eligible_game_cgroup(g))
            self.assertFalse(self.sup._freeze_game_cgroup(g))
            self.assertEqual(Path(anc_dir, "cgroup.freeze").read_text(), "0")

        # 3) Symlink resolving to supervisor's cgroup must be rejected.
        link_cg = os.path.join(self.tmp, "couchmix-game-1-1.scope")
        os.symlink(sup_cg_dir, link_cg)
        g.unit = "couchmix-game-1-1"
        g.cgroup = link_cg
        with mock.patch.object(self.sup, "cgroup_of", return_value=sup_cg_dir):
            self.assertFalse(self.sup._eligible_game_cgroup(g))
            self.assertFalse(self.sup._freeze_game_cgroup(g))
            self.assertEqual(Path(sup_cg_dir, "cgroup.freeze").read_text(), "0")

        # 4) OSError when writing cgroup.freeze falls back cleanly to SIGSTOP + mute_rumble.
        g.cgroup = cg_dir
        os.chmod(Path(cg_dir, "cgroup.freeze"), 0o444)
        now = [100.0]
        signals = []
        orig_open = open

        def deny_freeze_open(path, *a, **kw):
            if str(path).endswith("cgroup.freeze"):
                raise PermissionError("read-only")
            return orig_open(path, *a, **kw)

        try:
            with (mock.patch.object(sup_mod.time, "monotonic", side_effect=lambda: now[0]),
                  mock.patch.object(self.sup, "cgroup_of", side_effect=fake_cgroup_of),
                  mock.patch.object(self.sup, "to_game", side_effect=lambda _g, s: signals.append(s)),
                  mock.patch.object(self.sup, "mute_rumble", return_value=1) as mute_mock,
                  mock.patch.object(self.sup, "focus"),
                  mock.patch.object(self.sup, "front"),
                  mock.patch("builtins.open", side_effect=deny_freeze_open) if os.geteuid() == 0 else contextlib.nullcontext()):
                self.assertTrue(self.sup.home()["ok"])
                now[0] = 100.35
                self.sup.watchdog_tick(now=now[0])
        finally:
            os.chmod(Path(cg_dir, "cgroup.freeze"), 0o644)
        self.assertFalse(g.cgroup_frozen)
        self.assertTrue(g.sigstop_fallback)
        self.assertTrue(g.rumble_muted)
        self.assertIn(signal.SIGSTOP, signals)
        mute_mock.assert_called_once_with(True)
        fb = [e for e in self._read_events() if e["kind"] == "pause_fallback"]
        self.assertEqual(fb[-1]["mode"], "sigstop")

    def test_late_s_waits_for_audio_fade_grace_before_case2_freeze(self):
        g, cg_dir, _, fake_cgroup_of = self._setup_cgroup_game()
        now = [100.0]
        with (mock.patch.object(sup_mod.time, "monotonic", side_effect=lambda: now[0]),
              mock.patch.object(self.sup, "cgroup_of", side_effect=fake_cgroup_of),
              mock.patch.object(self.sup, "to_game"),
              mock.patch.object(self.sup, "mute_rumble"),
              mock.patch.object(self.sup, "focus"),
              mock.patch.object(self.sup, "front")):
            self.assertTrue(self.sup.home()["ok"])
            # Late S arrives at paused_at + 0.28s.
            now[0] = 100.28
            with mock.patch.object(self.sup, "heartbeat_lines", return_value=iter(["S 10 500000\n"])):
                self.sup.read_heartbeat(g)
            self.assertTrue(g.suspended)
            self.assertEqual(g.suspended_at, 100.28)

            # At 100.35 (past coop_pause_fallback=0.3, only 0.07s after S): must still wait for audio fade grace.
            now[0] = 100.35
            self.sup.watchdog_tick(now=now[0])
            self.assertFalse(g.cgroup_frozen)
            self.assertEqual(Path(cg_dir, "cgroup.freeze").read_text(), "0")

            # Past suspended_at + AUDIO_FADE_GRACE: freezes cleanly.
            now[0] = 100.28 + sup_mod.AUDIO_FADE_GRACE + 0.01
            self.sup.watchdog_tick(now=now[0])
            self.assertTrue(g.cgroup_frozen)
            self.assertEqual(Path(cg_dir, "cgroup.freeze").read_text(), "1")

    def test_reap_stale_thaws_frozen_scope_before_stop(self):
        cg_root = os.path.join(self.tmp, "cgroup")
        scope_rel = "/user.slice/couchmix-game-1-1.scope"
        cg_dir = os.path.join(cg_root, "user.slice", "couchmix-game-1-1.scope")
        sup_cg = os.path.join(cg_root, "user.slice", "couchmix-supervisor.service")
        os.makedirs(cg_dir, exist_ok=True)
        os.makedirs(sup_cg, exist_ok=True)
        Path(cg_dir, "cgroup.freeze").write_text("1")

        seen = []

        def fake_run(cmd, **kw):
            if cmd[:3] == ["systemctl", "--user", "list-units"]:
                return types.SimpleNamespace(returncode=0, stdout="couchmix-game-1-1.scope loaded active running\n", stderr="")
            if cmd[:3] == ["systemctl", "--user", "show"]:
                return types.SimpleNamespace(returncode=0, stdout=scope_rel + "\n", stderr="")
            if cmd[:3] == ["systemctl", "--user", "stop"]:
                seen.append((cmd, Path(cg_dir, "cgroup.freeze").read_text()))
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        self.sup.args.scope = True
        orig_thaw = self.sup._thaw_cgroup_path

        def mapped_thaw(cg, unit):
            if cg.startswith("/sys/fs/cgroup/"):
                cg = cg_root + "/" + cg[len("/sys/fs/cgroup/"):]
            return orig_thaw(cg, unit)

        with (mock.patch.object(sup_mod.subprocess, "run", side_effect=fake_run),
              mock.patch.object(self.sup, "cgroup_of", return_value=sup_cg),
              mock.patch.object(self.sup, "_thaw_cgroup_path", side_effect=mapped_thaw)):
            self.sup.reap_stale()
        self.assertEqual(Path(cg_dir, "cgroup.freeze").read_text(), "0")
        self.assertEqual(seen, [(["systemctl", "--user", "stop", "couchmix-game-1-1.scope"], "0")])

    def test_wait_game_recovers_on_proc_wait_error_events_error_and_game_ended_after_reaped(self):
        for scenario in ("proc_wait", "events_write_and_game_ended_after_reaped"):
            with self.subTest(scenario=scenario):
                g = self.sup.new_game(
                    "broken.cmx", None, "default", "broken",
                    os.path.join(self.saves, "default", "dev-broken"),
                    os.path.join(self.library, "caches", "dev-broken"),
                )
                g.proc = mock.Mock()
                g.pid = 991234
                g.frames = mock.Mock()
                g.jail = mock.Mock()
                self.sup.game = g
                self.sup.state = "running"

                if scenario == "proc_wait":
                    g.proc.wait.side_effect = RuntimeError("wait-boom")
                    self.sup.wait_game(g)
                    self.assertTrue(g.exited.is_set())
                    self.assertTrue(g.reaped)
                    self.assertIsNone(self.sup.game)
                    self.assertEqual(self.sup.state, "idle")
                    terms = [e for e in self._read_events() if e["kind"] == "terminated"]
                    self.assertEqual(terms[-1]["detail"], "unknown exit status")
                else:
                    g.proc.wait.return_value = 1

                    def broken_game_ended(game_obj, rc):
                        game_obj.reaped = True
                        raise RuntimeError("boom-inside-game-ended")

                    with (mock.patch.object(self.sup.events, "write", side_effect=RuntimeError("disk-full")),
                          mock.patch.object(self.sup, "game_ended", side_effect=broken_game_ended)):
                        self.sup.wait_game(g)
                    self.assertTrue(g.exited.is_set())
                    self.assertIsNone(self.sup.game)
                    self.assertEqual(self.sup.state, "idle")

    def test_unreadable_save_dir_kills_and_clean_over_quota_and_clear_cache_remove_it_safely(self):
        from runner import saves as runner_saves
        save_dir = os.path.join(self.tmp, "save-locked")
        hidden = os.path.join(save_dir, "hidden")
        os.makedirs(hidden, exist_ok=True)
        outside = os.path.join(self.tmp, "outside-secret")
        os.makedirs(outside, exist_ok=True)
        Path(outside, "keep.txt").write_bytes(b"keep")
        os.chmod(outside, 0o000)

        try:
            Path(hidden, "blob.bin").write_bytes(b"X" * 8192)
            os.symlink(outside, os.path.join(save_dir, "escape"))
            os.chmod(hidden, 0o000)

            g = self.sup.new_game(
                "hide.cmx", None, "default", "hide", save_dir, None,
            )
            g.saves = sup_mod.SaveWatch(save_dir, 1024)
            g.proc = types.SimpleNamespace(pid=999998, returncode=0, poll=lambda: 0)
            g.pid = 999998
            g.exited.set()
            self.sup.game = g

            self.sup.watch_saves(g)
            self.assertEqual(g.kill_reason, "save_too_large")
            self.assertFalse(os.path.lexists(hidden))
            self.assertFalse(os.path.lexists(os.path.join(save_dir, "escape")))
            self.assertEqual(stat.S_IMODE(os.stat(outside).st_mode), 0o000)
            os.chmod(outside, 0o700)
            self.assertEqual(Path(outside, "keep.txt").read_bytes(), b"keep")
        finally:
            runner_saves.chmod_dirs_nofollow(save_dir)
            if os.path.lexists(outside):
                os.chmod(outside, 0o700)

        # store.clear_cache also deletes caches containing chmod 000 directories cleanly.
        cache_name = "locked-cache"
        cache_path = self.sup.library.cache_dir(cache_name)
        nested = os.path.join(cache_path, "sub")
        os.makedirs(nested, exist_ok=True)
        Path(nested, "shader.bin").write_bytes(b"shader")
        os.chmod(nested, 0o000)
        try:
            self.assertTrue(self.sup.library.clear_cache(cache_name))
            self.sup.library.writer.flush()
            self.assertFalse(os.path.lexists(cache_path))
        finally:
            runner_saves.chmod_dirs_nofollow(cache_path)


if __name__ == "__main__":
    unittest.main()
