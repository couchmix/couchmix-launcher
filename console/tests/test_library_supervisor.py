#!/usr/bin/env python3
"""The supervisor's library protocol and its games, end to end: add a game
by URL from the fault server, watch it download, cancel, retry, uninstall
and remove it, and launch it by id in its jail, with its saves outside the
library.

  python3 tests/test_library_supervisor.py -v     (from console/; stdlib only)
  COUCHMIX_SIM_IMAGE=couchmix-sim:m021 tests/run-library-tests.sh test_library_supervisor

The supervisor runs for real, --no-scope. Most cases give it the kit's fake
bwrap (FAKE_RUNNER), which runs a fake game that speaks the shim's
heartbeat and saves into the directory bound at /save. The RealJail cases
run the real bwrap, the shim and countcart (a real SDL2 cart the kit
compiles), and skip where bwrap can't make its namespaces:
run-library-tests.sh gives its container what they need.
"""

import hashlib
import importlib.util
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import zipfile
from unittest import mock

from test_library_kit import (BENCHCART, DEFAULT_MANIFEST, CONSOLE, SUPERVISOR, MiB, Supervisor, build_countcart, cart,
                              countcart, countcart_count, fake_pids, fake_runner, fake_starts, fake_wlrctl,
                              fake_wlrctl_calls, jail_works, patch_declared_size, put_cart, put_tree, set_fake_mode,
                              static_program, x86_program)

from fault_server import FaultServer
from library import store, urls

DNS = os.environ.get("COUCHMIX_TEST_DNS") == "1"
OTHER_RUNTIME = "built for runtime couchmix-2; this console has couchmix-1"

# A --fetch-python that runs the real worker, passes on all it says but its
# outcome, and dies as if SIGKILLed between its rename and its last line.
DIES_BEFORE_THE_END = """#!/usr/bin/env python3
import os, signal, subprocess, sys
p = subprocess.run([sys.executable] + sys.argv[1:], stdout=subprocess.PIPE, text=True)
sys.stdout.write("".join(line + "\\n" for line in p.stdout.splitlines()[:-1]))
sys.stdout.flush()
os.kill(os.getpid(), signal.SIGKILL)
"""

ENDPOINT = {"host": "scores.example.com", "port": 443, "proto": "tcp"}
# The devices a kernel with the tunnel modules loaded puts in every new
# network namespace, down.
FALLBACK_TUNNELS = {"tunl0", "gre0", "gretap0", "erspan0", "ip_vti0", "ip6_vti0", "sit0", "ip6tnl0", "ip6gre0"}


def big(size, seed=b"x"):
    blob = hashlib.sha256(seed).digest() * (size // 32 + 1)
    return cart(manifest={**DEFAULT_MANIFEST, "name": "Big Game", "version": "2.0", "players": 2,
                          "net": {"endpoints": [ENDPOINT]}},
                files=[("assets/blob.bin", blob[:size])], compression=zipfile.ZIP_STORED)


def net_cart(*hosts):
    """A cart whose manifest declares endpoints requiring player consent."""
    return cart(manifest={**DEFAULT_MANIFEST, "name": "Net Game", "version": "1.0",
                          "net": {"endpoints": [{**ENDPOINT, "host": h} for h in hosts]}})


def load_supervisor():
    spec = importlib.util.spec_from_file_location("couchmix_supervisor", SUPERVISOR)
    sup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sup)
    return sup


def alive(pid):
    return store.pid_alive(pid)


def proc_state(pid):
    """A process's state letter from /proc (T when it's stopped), or None."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return None


def parent_of(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            return int(f.read().rsplit(")", 1)[1].split()[1])
    except (OSError, IndexError, ValueError):
        return None


class Base(unittest.TestCase):
    runner = None  # the fake bwrap unless a class says otherwise
    extra = ()  # more supervisor arguments
    scope = False  # games in systemd user scopes (needs a user manager)

    @classmethod
    def setUpClass(cls):
        cls.srv = FaultServer().start()
        cls.big = big(3 * MiB)
        cls.srv.put("/big.cmx", cls.big)
        cls.srv.put("/game.cmx", cart())
        cls.srv.put("/other.cmx", cart(manifest={**DEFAULT_MANIFEST, "name": "Other Cart"}))
        cls.srv.put("/newer.cmx", cart(manifest={**DEFAULT_MANIFEST, "runtime": "couchmix-2"}))
        cls.srv.put("/net.cmx", net_cart("scores.example.com"))

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def setUp(self):
        self.srv.clear()
        self.root = tempfile.mkdtemp(prefix="m3lib-sup-")
        runner = self.runner or fake_runner(self.root)
        self.sup = Supervisor(self.root, runner=runner, extra=self.extra, scope=self.scope, env=self.sup_env())
        self.c = self.sup.start()

    def sup_env(self):
        """More of the supervisor's environment, for a class to add to."""
        return None

    def tearDown(self):
        self.sup.cleanup()
        if os.environ.get("COUCHMIX_TEST_VERBOSE"):
            print(self.sup.output())
        shutil.rmtree(self.root, ignore_errors=True)

    def url(self, path):
        return self.srv.url(path)

    def gid(self, path):
        return urls.game_id(urls.normalize(self.url(path)))

    def add(self, path):
        r = self.c.call("add", url=self.url(path))
        self.assertTrue(r["ok"], r)
        return r

    def wait_download(self, gid, since=0, timeout=30, states=("installed", "failed", "cancelled", "interrupted")):
        ev = self.c.wait(lambda m: m.get("event") == "download" and m.get("id") == gid
                         and m.get("state") in states, since, timeout)
        self.assertIsNotNone(ev, f"no end to the download of {gid}:\n{self.sup.output()}")
        return ev

    def install(self, path):
        m = self.c.mark()
        r = self.add(path)
        ev = self.wait_download(r["id"], m)
        self.assertEqual(ev["state"], "installed", ev)
        # And the record on disk says so: tests read it, or kill the
        # supervisor and expect it there after the restart.
        self.assertTrue(self.c.call("sync")["ok"])
        return r["id"]

    def game(self, gid):
        r = self.c.call("game", id=gid)
        self.assertTrue(r["ok"], r)
        return r["game"]

    def save_file(self, gid, profile="default"):
        """A file in the game's save directory, as a game would write it."""
        return os.path.join(self.sup.save_path(gid, profile), "save.bin")

    def write_save(self, gid, data=b"precious progress", profile="default"):
        p = self.save_file(gid, profile)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def read(self, path):
        with open(path, "rb") as f:
            return f.read()

    def starts(self):
        """Each start of the fake bwrap: its arguments (kit.bwrap_args)."""
        return fake_starts(self.root)

    def dev_cart(self, name="probe.cmx", data=None):
        return put_cart(self.sup.dirs["carts"], name, data)

    def launch_and_quit(self, gid, run_for=1.0, **kw):
        m = self.c.mark()
        r = self.c.call("launch", game=gid, **kw)
        self.assertTrue(r.get("ok"), r)
        st = self.c.wait_event("state", m, timeout=20, state="running")
        self.assertIsNotNone(st, self.sup.output())
        time.sleep(run_for)
        self.c.call("quit")
        term = self.c.wait_event("terminated", m, timeout=15)
        self.c.wait_event("state", m, timeout=5, state="idle")
        return term

    def ended(self, m, timeout=15):
        """The terminated event after m, with the state back at idle."""
        term = self.c.wait_event("terminated", m, timeout)
        self.assertIsNotNone(term, self.sup.output())
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))
        return term


class Add(Base):
    def test_add_progress_installed(self):
        self.srv.always("/big.cmx", {"rate": 2 * MiB})
        m = self.c.mark()
        r = self.add("/big.cmx")
        gid = r["id"]
        self.assertEqual((r["duplicate"], r["started"]), (False, True))
        self.assertEqual(gid, self.gid("/big.cmx"))
        ev = self.wait_download(gid, m)
        self.assertEqual(ev["state"], "installed", ev)
        downloads = self.c.events("download", m, id=gid)
        states = [e["state"] for e in downloads]
        self.assertEqual(states[0], "connecting")
        self.assertIn("downloading", states)
        self.assertEqual(states[-2:], ["verifying", "installed"])
        prog = [e for e in downloads if e["state"] == "downloading"]
        # 3 MiB at 2 MiB/s: about 1.5 s, so no more than ~4 a second.
        self.assertGreaterEqual(len(prog), 2)
        self.assertLessEqual(len(prog), 4 * 2.5 + 4, f"{len(prog)} progress events")
        self.assertTrue(all(e["total"] == len(self.big) for e in prog))
        self.assertTrue(self.c.events("library_changed", m, id=gid))

        g = self.game(gid)
        self.assertEqual(g["state"], "installed")
        self.assertEqual((g["name"], g["version"], g["players"], g["runtime"]), ("Big Game", "2.0", 2, "couchmix-1"))
        # Declaring endpoints does not grant the cart network access.
        self.assertEqual((g["domains"], g["endpoints"], g["network"]), ([], [ENDPOINT], None))
        self.assertEqual(g["size"], len(self.big))
        self.assertEqual((g["creator"], g["description"], g["cover"]), (None, None, None))
        self.assertEqual(g["save"]["state"], "none")
        self.assertFalse(g["has_save"])
        self.assertEqual(g["url"], self.url("/big.cmx"))
        self.assertTrue(g["insecure"])  # plain http: the game page can say "not secure"
        self.c.call("sync")
        self.assertEqual(self.sup.record(gid)["state"], "installed")
        # Installed by extraction: the tree, its installed.json, and the
        # archive gone from downloads/.
        tree = self.sup.cart_path(gid)
        self.assertEqual(os.stat(os.path.join(tree, "bin", "game")).st_mode & 0o777, 0o755)
        self.assertEqual(os.stat(os.path.join(tree, "assets", "blob.bin")).st_size, 3 * MiB)
        self.assertEqual(sorted(os.listdir(os.path.join(self.sup.dirs["library"], gid))),
                         ["game.json", "installed.json", "root"])
        self.assertEqual(os.listdir(self.sup.dirs["downloads"]), [])

        lib = self.c.call("library")["games"]
        self.assertEqual([(x["id"], x["state"], x["size"], x["domains"]) for x in lib],
                         [(gid, "installed", len(self.big), [])])

    def test_duplicate(self):
        gid = self.install("/game.cmx")
        m = self.c.mark()
        again = self.url("/game.cmx").replace("http://127.0.0.1", "HTTP://127.0.0.1") + "#again"
        r = self.c.call("add", url=again)
        self.assertEqual((r["ok"], r["id"], r["duplicate"]), (True, gid, True))
        time.sleep(0.3)
        self.assertEqual(self.c.events("download", m), [])
        self.assertEqual(len(self.c.call("library")["games"]), 1)

    def test_bad_url(self):
        for url, reason in (("github.com/x/y.cmx", "bad_scheme"), ("ftp://x/y", "bad_scheme"),
                            ("https://u:p@x.com/", "userinfo"), ("", "empty"),
                            # These two used to raise past BadURL and take the supervisor down.
                            ("https://x.com:²/", "bad_port"), ("https://x.com/\ud800", "bad_chars")):
            r = self.c.call("add", url=url)
            self.assertEqual((r["ok"], r["error"], r["reason"]), (False, "bad_url", reason))
        self.assertEqual(self.c.call("library")["games"], [])
        self.assertIsNone(self.sup.proc.poll())

    def test_odd_commands_dont_take_it_down(self):
        # A field named like the event log's own, a reply that isn't an
        # object, a command that raises: each is an answer, not a crash.
        raw = self.sup.client()
        for line in ('{"cmd": "status", "kind": "x"}', "[1, 2]", '"status"', '{"cmd": "set_pads", "pads": 5}'):
            m = raw.mark()
            raw.sock.sendall(line.encode() + b"\n")
            self.assertIsNotNone(raw.wait(lambda r: "ok" in r, m, 5), line)
        self.assertTrue(self.c.call("status")["ok"])
        self.assertIsNone(self.sup.proc.poll())

    def test_a_client_that_stops_reading_doesnt_stall_the_rest(self):
        # A game whose page is about 60 KiB (its manifest near the cap, 64
        # KiB), asked for 200 times by a client that never reads: once its
        # socket buffer is full, a
        # blocking send would hang the supervisor (and the systemd watchdog
        # would kill it). Its replies queue instead, and past the backlog
        # cap it's dropped.
        pad = "x" * (60 * 1024)
        self.srv.put("/fat.cmx", cart(manifest={**DEFAULT_MANIFEST, "name": "Fat", "pad": pad}))
        gid = self.install("/fat.cmx")
        stuck = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stuck.connect(self.sup.sock)
        try:
            stuck.sendall(b"".join(json.dumps({"cmd": "game", "id": gid}).encode() + b"\n" for _ in range(200)))
            time.sleep(1.0)
            t = time.monotonic()
            self.assertTrue(self.c.call("status", timeout=5)["ok"])
            self.assertTrue(self.c.call("game", id=gid, timeout=5)["ok"])
            self.assertLess(time.monotonic() - t, 2.0)
            dropped = [e for e in self.sup.events() if e["kind"] == "client_dropped"]
            self.assertTrue(dropped, "the stuck client should have been dropped")
        finally:
            stuck.close()
        self.assertIsNone(self.sup.proc.poll())

    def test_name_before_download_comes_from_the_url(self):
        self.srv.always("/space-race.cmx", {"kind": "status", "code": 404})
        m = self.c.mark()
        r = self.add("/space-race.cmx")
        self.wait_download(r["id"], m)
        lib = self.c.call("library")["games"]
        self.assertEqual(lib[0]["name"], "space-race")
        self.assertEqual(lib[0]["state"], "failed")
        self.assertEqual(lib[0]["error"]["kind"], "not_found")

    def test_one_download_at_a_time(self):
        self.srv.always("/big.cmx", {"rate": MiB})
        m = self.c.mark()
        a = self.add("/big.cmx")
        b = self.add("/game.cmx")
        self.assertEqual((b["started"], b["busy"]), (False, a["id"]))
        self.assertEqual(self.game(b["id"])["state"], "not_installed")
        r = self.c.call("download", id=b["id"])
        self.assertEqual((r["ok"], r["error"], r["busy"]), (False, "busy", a["id"]))
        self.assertEqual(self.wait_download(a["id"], m)["state"], "installed")
        m = self.c.mark()
        self.assertTrue(self.c.call("download", id=b["id"])["ok"])
        self.assertEqual(self.wait_download(b["id"], m)["state"], "installed")

    def test_unknown_ids(self):
        for cmd in ("game", "download", "cancel_download", "uninstall", "remove", "clear_save"):
            r = self.c.call(cmd, id="0000000000000000")
            self.assertFalse(r["ok"], cmd)
        r = self.c.call("launch", game="0000000000000000")
        self.assertFalse(r["ok"])

    def test_storage(self):
        gid = self.install("/big.cmx")
        self.write_save(gid, b"x" * 100)
        s = self.c.call("storage")
        self.assertTrue(s["ok"])
        tree = 0
        for d, _, names in os.walk(self.sup.cart_path(gid)):
            tree += sum(os.path.getsize(os.path.join(d, n)) for n in names)
        self.assertEqual(s["carts_bytes"], tree)  # what the tree unpacked to, not the archive
        self.assertGreater(tree, 3 * MiB)
        self.assertEqual(s["saves_bytes"], 100)
        self.assertEqual(s["caches_bytes"], 0)
        os.makedirs(self.sup.cache_path(gid))
        with open(os.path.join(self.sup.cache_path(gid), "mesa_cache.db"), "wb") as f:
            f.write(b"s" * 300)
        self.assertEqual(self.c.call("storage")["caches_bytes"], 300)
        self.assertGreater(s["free"], 0)
        self.assertEqual(s["reserve"], 0)
        self.assertEqual(s["games"], 1)

    def test_list_shows_dev_carts_and_trees(self):
        self.dev_cart("probe.cmx")
        put_tree(self.sup.dirs["carts"], "tree-cart")
        os.makedirs(os.path.join(self.sup.dirs["carts"], "not-a-cart"))
        with open(os.path.join(self.sup.dirs["carts"], "notes.txt"), "w") as f:
            f.write("not a cart")
        self.assertEqual(self.c.call("list")["carts"], ["probe.cmx", "tree-cart"])

    def test_carts_changed_tells_every_client(self):
        other = self.sup.client()
        m = other.mark()
        self.assertTrue(self.c.call("carts_changed")["ok"])
        self.assertIsNotNone(other.wait_event("carts_changed", m, timeout=5))
        other.close()


class Failures(Base):
    def test_failed_then_retry(self):
        self.srv.script("/game.cmx", {"kind": "status", "code": 500})
        m = self.c.mark()
        gid = self.add("/game.cmx")["id"]
        ev = self.wait_download(gid, m)
        self.assertEqual(ev["state"], "failed")
        self.assertEqual((ev["error"]["kind"], ev["error"]["retryable"]), ("publisher_unavailable", True))
        g = self.game(gid)
        self.assertEqual((g["state"], g["error"]["kind"]), ("failed", "publisher_unavailable"))
        m = self.c.mark()
        self.assertTrue(self.c.call("download", id=gid)["ok"])
        self.assertEqual(self.wait_download(gid, m)["state"], "installed")
        g = self.game(gid)
        self.assertEqual((g["state"], g["error"]), ("installed", None))

    def test_invalid_cart_is_unplayable(self):
        m = self.c.mark()
        gid = self.add("/newer.cmx")["id"]
        ev = self.wait_download(gid, m)
        self.assertEqual((ev["state"], ev["error"]["kind"], ev["error"]["reason"]),
                         ("failed", "invalid_cart", "runtime_unsupported"))
        g = self.game(gid)
        self.assertEqual(g["state"], "unplayable")
        self.assertEqual((g["unplayable"]["reason"], g["unplayable"]["source"]), ("runtime_unsupported", "validation"))
        self.assertEqual(g["unplayable"]["detail"], OTHER_RUNTIME)
        self.assertEqual(g["name"], "Test Cart")  # from the manifest, though refused
        self.assertFalse(os.path.exists(self.sup.cart_path(gid)))
        r = self.c.call("launch", game=gid)
        self.assertEqual((r["ok"], r["reason"]), (False, "unplayable"))

    def test_interrupted_then_resume(self):
        self.srv.script("/big.cmx", {"kind": "short", "after": 1_000_000})
        m = self.c.mark()
        gid = self.add("/big.cmx")["id"]
        ev = self.wait_download(gid, m)
        self.assertEqual((ev["state"], ev["error"]["kind"]), ("interrupted", "interrupted"))
        g = self.game(gid)
        self.assertEqual((g["state"], g["partial"]["got"]), ("failed", 1_000_000))
        m = self.c.mark()
        self.c.call("download", id=gid)
        self.assertEqual(self.wait_download(gid, m)["state"], "installed")
        self.assertEqual(self.srv.requests("/big.cmx")[-1]["range"], "bytes=1000000-")

    @unittest.skipUnless(DNS, "needs the fake DNS server (COUCHMIX_TEST_DNS=1)")
    def test_added_while_offline(self):
        m = self.c.mark()
        r = self.c.call("add", url="https://carts.example.com/game.cmx")
        ev = self.wait_download(r["id"], m)
        self.assertEqual(ev["error"]["kind"], "offline")
        self.assertEqual(self.game(r["id"])["state"], "not_installed")


class Cancel(Base):
    def test_cancel_then_resume(self):
        # Cancel is the console's pause: what it got stays, and the next
        # Download picks it up. With a 16 GiB cart over the Pi's Wi-Fi that's
        # hours, which two presses of A used to throw away.
        self.srv.always("/big.cmx", {"rate": MiB})
        m = self.c.mark()
        gid = self.add("/big.cmx")["id"]
        self.assertIsNotNone(self.c.wait(lambda e: e.get("event") == "download" and e.get("state") == "downloading"
                                         and e.get("got", 0) > 200_000, m, 15))
        r = self.c.call("cancel_download", id=gid)
        self.assertTrue(r["ok"], r)
        ev = self.wait_download(gid, m)
        self.assertEqual(ev["state"], "cancelled")
        g = self.game(gid)
        self.assertEqual(g["state"], "not_installed")
        self.assertGreater(g["partial"]["got"], 200_000)
        self.assertEqual(g["partial"]["total"], len(self.big))
        lib = [x for x in self.c.call("library")["games"] if x["id"] == gid][0]
        self.assertEqual(lib["partial"], g["partial"], "the tile's Options say how much")
        self.assertEqual(self.c.call("storage")["downloads_bytes"], g["partial"]["got"] + os.path.getsize(
            os.path.join(self.sup.dirs["downloads"], gid + ".json")))
        self.assertFalse(self.c.call("cancel_download", id=gid)["ok"])
        self.srv.always("/big.cmx", None)
        m = self.c.mark()
        self.c.call("download", id=gid)
        self.assertEqual(self.wait_download(gid, m)["state"], "installed")
        self.assertEqual(self.srv.requests("/big.cmx")[-1]["range"], f"bytes={g['partial']['got']}-")

    def test_discard_download_gives_the_space_back(self):
        self.srv.always("/big.cmx", {"rate": MiB})
        m = self.c.mark()
        gid = self.add("/big.cmx")["id"]
        self.assertIsNotNone(self.c.wait(lambda e: e.get("event") == "download" and e.get("state") == "downloading"
                                         and e.get("got", 0) > 200_000, m, 15))
        self.assertEqual(self.c.call("discard_download", id=gid)["error"], "downloading")
        self.c.call("cancel_download", id=gid)
        self.wait_download(gid, m)
        got = self.game(gid)["partial"]["got"]
        r = self.c.call("discard_download", id=gid)
        self.assertEqual((r["ok"], r["freed"]), (True, got))
        self.assertEqual(os.listdir(self.sup.dirs["downloads"]), [])
        self.assertEqual(self.c.call("storage")["downloads_bytes"], 0)
        g = self.game(gid)
        self.assertEqual((g["state"], g["partial"]), ("not_installed", None))
        self.srv.always("/big.cmx", None)
        m = self.c.mark()
        self.c.call("download", id=gid)
        self.assertEqual(self.wait_download(gid, m)["state"], "installed")
        self.assertIsNone(self.srv.requests("/big.cmx")[-1]["range"], "it starts over")

    def test_verifying_says_how_far_it_has_got(self):
        m = self.c.mark()
        gid = self.add("/big.cmx")["id"]
        self.assertEqual(self.wait_download(gid, m)["state"], "installed")
        evs = [e for e in self.c.events("download", m, id=gid) if e["state"] == "verifying"]
        self.assertTrue(evs)
        # The validator's pass over the archive, then the unpacking.
        self.assertEqual(evs[0]["to_check"], 2 * len(self.big))
        self.assertTrue(all(0 <= e["checked"] <= e["to_check"] for e in evs))
        # One line in the log for the state, not one per step.
        logged = [e for e in self.sup.events() if e["kind"] == "download" and e.get("state") == "verifying"]
        self.assertEqual(len(logged), 1)

    def test_uninstall_during_download(self):
        self.srv.always("/big.cmx", {"rate": MiB})
        m = self.c.mark()
        gid = self.add("/big.cmx")["id"]
        self.c.wait(lambda e: e.get("event") == "download" and e.get("state") == "downloading", m, 15)
        self.assertTrue(self.c.call("uninstall", id=gid)["ok"])
        g = self.game(gid)
        self.assertEqual((g["state"], g["download"]), ("not_installed", None))
        self.assertEqual(os.listdir(self.sup.dirs["downloads"]), [])
        time.sleep(0.5)
        self.assertEqual(self.game(gid)["state"], "not_installed")


class GameFront(Base):
    """A flag in the runtime directory while a game launches or is in
    front: a download's verifying is slowed meanwhile (fetch.py)."""

    def test_the_flag_follows_the_game(self):
        flag = os.path.join(self.sup.dirs["run"], "couchmix-game-front")
        gid = self.install("/game.cmx")
        self.assertFalse(os.path.exists(flag))
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertTrue(os.path.exists(flag), "from the launch")
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.assertTrue(os.path.exists(flag))
        m = self.c.mark()
        self.assertTrue(self.c.call("home")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 10, state="paused"))
        self.assertFalse(os.path.exists(flag), "home is in front")
        m = self.c.mark()
        self.assertTrue(self.c.call("resume")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 10, state="running"))
        self.assertTrue(os.path.exists(flag))
        m = self.c.mark()
        self.c.call("quit")
        self.assertIsNotNone(self.c.wait_event("state", m, 15, state="idle"))
        self.assertFalse(os.path.exists(flag))


class KeepsSaves(Base):
    """A game's saves are a directory, saves/<profile>/<id>/, its /save in
    the jail: never under the library, and never deleted by it."""

    def test_uninstall_keeps_the_record_and_the_save(self):
        gid = self.install("/game.cmx")
        save = self.write_save(gid)
        m = self.c.mark()
        self.assertTrue(self.c.call("uninstall", id=gid)["ok"])
        self.assertTrue(self.c.events("library_changed", m, id=gid))
        self.assertFalse(os.path.exists(self.sup.cart_path(gid)))
        g = self.game(gid)
        self.assertEqual(g["state"], "not_installed")
        self.assertTrue(g["has_save"])
        self.assertEqual((g["save"]["state"], g["save"]["bytes"]), ("saved", len(b"precious progress")))
        self.assertEqual(g["save_path"], self.sup.save_path(gid))
        self.assertEqual(g["name"], "Test Cart")
        self.assertEqual(self.read(save), b"precious progress")
        m = self.c.mark()
        self.c.call("download", id=gid)
        self.assertEqual(self.wait_download(gid, m)["state"], "installed")
        self.assertEqual(self.read(save), b"precious progress")

    def test_remove_keeps_the_save(self):
        gid = self.install("/game.cmx")
        save = self.write_save(gid)
        r = self.c.call("remove", id=gid)
        self.assertEqual((r["ok"], r["save_kept"]), (True, True))
        self.assertFalse(os.path.exists(os.path.join(self.sup.dirs["library"], gid)))
        self.assertFalse(self.c.call("game", id=gid)["ok"])
        self.assertEqual(self.c.call("library")["games"], [])
        self.assertEqual(self.read(save), b"precious progress")
        # Added again, it's the same game, and the save is there.
        gid2 = self.install("/game.cmx")
        self.assertEqual(gid2, gid)
        self.assertTrue(self.game(gid)["has_save"])

    def test_clear_save_moves_it_aside(self):
        gid = self.install("/game.cmx")
        self.write_save(gid)
        save = self.sup.save_path(gid)
        r = self.c.call("clear_save", id=gid)
        self.assertEqual((r["ok"], r["had_save"]), (True, True))
        self.assertEqual(r["moved_to"], save + ".cleared-1")
        self.assertEqual(self.read(os.path.join(save + ".cleared-1", "save.bin")), b"precious progress")
        g = self.game(gid)
        self.assertEqual(g["save"]["state"], "cleared")
        self.assertFalse(g["has_save"])
        self.write_save(gid, b"newer")
        self.assertEqual(self.c.call("clear_save", id=gid)["moved_to"], save + ".cleared-2")
        self.assertEqual(self.c.call("clear_save", id=gid)["had_save"], False)

    def test_clearing_no_save_isnt_cleared(self):
        gid = self.install("/game.cmx")
        self.assertFalse(self.c.call("clear_save", id=gid)["had_save"])
        self.assertEqual(self.game(gid)["save"]["state"], "none")

    def test_a_game_that_saved_nothing_has_no_save(self):
        # Its save directory is made for the jail at launch; empty, it's no
        # save, and nothing to clear.
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "no_save")
        self.assertEqual(self.launch_and_quit(gid, 0.5)["reason"], "quit")
        self.assertEqual(os.listdir(self.sup.save_path(gid)), [])
        g = self.game(gid)
        self.assertEqual((g["save"]["state"], g["has_save"]), ("none", False))
        self.assertFalse(self.c.call("library")["games"][0]["has_save"])
        self.assertFalse(self.c.call("clear_save", id=gid)["had_save"])
        # A file anywhere under it is a save.
        os.makedirs(os.path.join(self.sup.save_path(gid), "slot1"))
        with open(os.path.join(self.sup.save_path(gid), "slot1", "data"), "wb") as f:
            f.write(b"x")
        self.assertEqual(self.game(gid)["save"]["state"], "saved")

    def test_remove_when_the_directory_is_already_gone(self):
        gid = self.install("/game.cmx")
        shutil.rmtree(os.path.join(self.sup.dirs["library"], gid))
        self.assertTrue(self.c.call("remove", id=gid)["ok"])
        self.assertEqual(self.c.call("library")["games"], [])


class ShaderCache(Base):
    """A game's shader cache (milestone 021, after the old runner's): Mesa's
    compiled shaders kept between launches in caches/<id>/ (a dev cart's
    caches/dev-<name>/), the jail's /var/cache/mesa, so a game doesn't
    compile them all at every start. Not saves: apart from them, not in
    their space, shared by the profiles, cleared by uninstall and remove;
    past its cap it ends the game, and goes."""

    def setUp(self):
        super().setUp()
        self.srv.put("/small.cmx", cart(manifest={**DEFAULT_MANIFEST, "save": {"max_bytes": 64 * 1024}}))

    def bound(self):
        start = self.starts()[-1]
        return start["binds"].get("/var/cache/mesa"), start["binds"].get("/var/cache/xdg"), start["env"]

    def test_each_game_has_its_own_beside_its_saves(self):
        gid = self.install("/game.cmx")
        self.assertEqual(self.launch_and_quit(gid, 0.3)["reason"], "quit")
        mesa_cache, xdg_cache, env = self.bound()
        self.assertEqual(mesa_cache, os.path.join(self.sup.cache_path(gid), "mesa"))
        self.assertEqual(xdg_cache, os.path.join(self.sup.cache_path(gid), "xdg"))
        self.assertTrue(os.path.isdir(mesa_cache))
        self.assertTrue(os.path.isdir(xdg_cache))
        self.assertEqual((env["MESA_SHADER_CACHE_DIR"], env["MESA_SHADER_CACHE_MAX_SIZE"]), ("/var/cache/mesa", "128M"))
        self.assertEqual(env["XDG_CACHE_HOME"], "/var/cache/xdg")
        self.assertEqual(env["COUCHMIX_HIDE_SHADER_CACHE"], "1")
        # Another profile: its own saves, the same caches.
        pid = self.c.call("add_profile", name="Two")["id"]
        self.assertTrue(self.c.call("set_profile", id=pid)["ok"])
        self.assertEqual(self.launch_and_quit(gid, 0.3)["reason"], "quit")
        self.assertEqual(self.bound()[:2], (mesa_cache, xdg_cache))
        self.assertNotEqual(self.starts()[-1]["binds"]["/save"], self.starts()[0]["binds"]["/save"])
        # A dev cart's is its own.
        self.dev_cart("probe.cmx")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", cart="probe.cmx")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.c.call("quit")
        self.ended(m)
        self.assertEqual(self.bound()[:2],
                         (os.path.join(self.sup.cache_path("dev-probe"), "mesa"),
                          os.path.join(self.sup.cache_path("dev-probe"), "xdg")))

    def test_its_not_in_the_saves_space(self):
        set_fake_mode(self.root, "cache")
        gid = self.install("/small.cmx")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(1.0)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        db = os.path.join(self.sup.cache_path(gid), "mesa", "mesa_shader_cache_db", "part0", "mesa_cache.db")
        xdg = os.path.join(self.sup.cache_path(gid), "xdg", "app.cache")
        self.assertEqual(os.path.getsize(db), 128 * 1024, "twice the save space, and the game played on")
        self.assertEqual(os.path.getsize(xdg), 64 * 1024, "persistent XDG cache lives outside /save too")
        self.assertEqual(os.listdir(self.sup.save_path(gid)), ["save.bin"])
        self.assertEqual(self.game(gid)["save"]["bytes"], len(b"fakesave"))

    def test_past_its_cap_it_ends_the_game_and_goes(self):
        gid = self.install("/game.cmx")
        for fake_mode in ("big_cache", "big_xdg_cache"):
            with self.subTest(mode=fake_mode):
                set_fake_mode(self.root, fake_mode)
                m = self.c.mark()
                self.assertTrue(self.c.call("launch", game=gid)["ok"])
                term = self.ended(m, timeout=20)
                self.assertEqual(term["reason"], "cache_too_large", self.sup.output())
                self.assertIn("its shader cache takes 256.0 MiB", term["detail"])
                self.assertTrue(self.c.call("sync")["ok"])
                self.assertFalse(os.path.exists(self.sup.cache_path(gid)))
                self.assertTrue(any(e["game"] == gid for e in self.sup.events() if e["kind"] == "cache_cleared"))
                self.assertEqual(os.listdir(os.path.join(self.root, "caches")), [], "and its trash")
                self.assertEqual(self.game(gid)["save"]["state"], "saved", "its saves are left as they are")
                set_fake_mode(self.root, "run")
                self.assertEqual(self.launch_and_quit(gid, 0.3)["reason"], "quit", "the next launch starts afresh")

    def test_uninstall_and_remove_clear_it(self):
        set_fake_mode(self.root, "cache")
        gid = self.install("/game.cmx")
        self.launch_and_quit(gid, 0.5)
        self.assertTrue(os.listdir(self.sup.cache_path(gid)))
        self.assertTrue(self.c.call("uninstall", id=gid)["ok"])
        self.assertTrue(self.c.call("sync")["ok"])
        self.assertFalse(os.path.exists(self.sup.cache_path(gid)))
        self.assertTrue(self.game(gid)["has_save"])
        m = self.c.mark()
        self.c.call("download", id=gid)
        self.assertEqual(self.wait_download(gid, m)["state"], "installed")
        self.launch_and_quit(gid, 0.5)
        self.assertTrue(os.listdir(self.sup.cache_path(gid)))
        self.assertEqual(self.c.call("remove", id=gid)["save_kept"], True)
        self.assertTrue(self.c.call("sync")["ok"])
        self.assertFalse(os.path.exists(self.sup.cache_path(gid)))
        self.assertEqual(os.listdir(os.path.join(self.root, "caches")), [])

    def test_a_cache_that_wont_go_doesnt_stop_uninstall_or_remove(self):
        """The game's files are gone by the time its cache is cleared: a
        cache that can't be renamed aside is said, and reconcile clears it
        later, as a cache with no tree."""
        gid = self.install("/game.cmx")
        self.launch_and_quit(gid, 0.3)
        caches = os.path.join(self.root, "caches")
        os.chmod(caches, 0o555)
        try:
            self.assertTrue(self.c.call("uninstall", id=gid)["ok"])
            self.assertTrue(self.c.call("remove", id=gid)["ok"])
        finally:
            os.chmod(caches, 0o755)
        self.assertEqual([e["game"] for e in self.sup.events() if e["kind"] == "cache_clear_failed"], [gid, gid])
        self.assertTrue(os.path.isdir(self.sup.cache_path(gid)))
        self.sup.kill()
        self.c = self.sup.start()
        self.assertEqual(os.listdir(caches), [])

    def test_reconcile_clears_caches_with_nothing_to_run_them(self):
        gid = self.install("/game.cmx")
        other = self.install("/other.cmx")
        self.dev_cart("probe.cmx")
        caches = os.path.join(self.root, "caches")
        for name in (gid, other, "0123456789abcdef", "dev-probe", "dev-gone", f".trash-{gid}-1"):
            os.makedirs(os.path.join(caches, name, "mesa_shader_cache_db"), exist_ok=True)
        shutil.rmtree(self.sup.cart_path(other))  # a crash between the tree's going and its cache's
        self.sup.kill()
        self.c = self.sup.start()
        self.assertEqual(sorted(os.listdir(caches)), sorted([gid, "dev-probe"]))
        notes = {(e["what"], e["detail"]) for e in self.sup.events() if e["kind"] == "reconcile"}
        for name in (other, "0123456789abcdef", "dev-gone"):
            self.assertIn(("cache_removed", name), notes)


class HeartbeatDeadline(unittest.TestCase):
    def test_configured_deadline_reaches_the_actual_jail_environment(self):
        mod = load_supervisor()
        args = types.SimpleNamespace(video_driver=None, game_env=[
            "COUCHMIX_HEARTBEAT_DEADLINE_NS=999999999999", "GAME_CASE=kept"],
            heartbeat_deadline=0.125, runner_arg=[], bwrap="/fake-bwrap")
        sup = types.SimpleNamespace(args=args, abandon=mock.Mock(return_value={"ok": False}))
        game = types.SimpleNamespace(cart="control", game_id="game", profile="default",
            save_path="/save", man=object(), tree="/cart", cache_path=None, network_endpoints=[])
        jailed = mock.Mock()
        jailed.build.side_effect = RuntimeError("Stop after the real environment handoff")
        with mock.patch.object(mod.cartjail, "Jail", return_value=jailed) as factory:
            mod.Supervisor.spawn_game(sup, game)
        environment = factory.call_args.kwargs["extra_env"]
        self.assertEqual(environment["COUCHMIX_HEARTBEAT_DEADLINE_NS"], "125000000")
        self.assertEqual(environment["GAME_CASE"], "kept")
        jailed.release.assert_called_once()

    def test_deadlines_must_fit_the_runtime_wire_unit(self):
        mod = load_supervisor()
        self.assertEqual(mod.heartbeat_deadline("0.125"), 0.125)
        for value in ("0", "-1", "nan", "inf", "1e-12", "1e99"):
            with self.subTest(value=value), self.assertRaises(mod.argparse.ArgumentTypeError):
                mod.heartbeat_deadline(value)


class _StopWatchdog(Exception):
    pass


class CoopPauseFallbackUnit(unittest.TestCase):
    """Direct unit tests for runtime silence tolerance and Home coop -> SIGSTOP
    fallback (--coop-pause-fallback)."""

    def setUp(self):
        self.mod = load_supervisor()
        self.sup = self.mod.Supervisor.__new__(self.mod.Supervisor)
        self.sup.lock = threading.RLock()
        self.sup.args = types.SimpleNamespace(
            pause="coop",
            coop_pause_fallback=0.3,
            heartbeat_deadline=2.0,
            launch_deadline=15.0,
            load_deadline=30.0,
            launched_after=10.0,
            quit_grace=3.0,
            save_sync_wait=5.0,
            playtime_step=60.0,
            focus="none",
            carts="/tmp",
        )
        self.sup.state = "running"
        self.sup.failures = {}
        self.sup.later_slots = None
        self.sup.slots = {}
        self.sup.raise_hold = False
        self.now = 100.0
        self.events = []

        def write_event(kind, **kw):
            rec = {"kind": kind, "t": self.now, **kw}
            self.events.append(rec)
            return rec

        self.sup.events = types.SimpleNamespace(write=write_event)
        self.sup.library = types.SimpleNamespace(
            active="default",
            add_playtime=mock.Mock(),
            playtime=mock.Mock(return_value=0.0),
            record_run=mock.Mock(),
            unmark_played=mock.Mock(),
        )
        for name in ("focus", "set_state", "broadcast", "write_pidfile", "save_failures",
                     "close_network", "read_oom_kills", "read_mem_peak", "read_tasks"):
            setattr(self.sup, name, mock.Mock())
        self.sup.set_state.side_effect = lambda s: setattr(self.sup, "state", s)
        self.sup.game_cgroup = mock.Mock(return_value="/sys/fs/cgroup/fake")
        self.signals = []
        self.sup.to_game = mock.Mock(side_effect=lambda g, sig: self.signals.append(sig))
        self.sup.mute_rumble = mock.Mock(return_value=2)

        self.game = self.mod.Game("test.cmx", "unused.log", "unused.frames", game_id="g1", profile="default")
        self.game.proc = mock.Mock(returncode=0)
        self.game.pid = 4242
        self.game.game_pid = 4243
        self.game.started = 90.0
        self.game.first_frame = 91.0
        self.game.last_beat = 95.0
        self.game.frame_beat = 95.0
        self.game.front_since = 91.0
        self.game.frames = mock.Mock()
        self.sup.game = self.game

    def tick_watchdog(self):
        with (mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now),
              mock.patch.object(self.mod, "sd_notify"),
              mock.patch.object(self.mod.time, "sleep", side_effect=[None, _StopWatchdog()])):
            with self.assertRaises(_StopWatchdog):
                self.sup.watchdog()

    def send_heartbeat(self, line):
        with (mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now),
              mock.patch.object(self.sup, "heartbeat_lines", return_value=iter([line]))):
            self.sup.read_heartbeat(self.game)

    def test_cli_default_coop_pause_fallback(self):
        with mock.patch.object(self.mod.sys, "argv", ["couchmix_supervisor.py"]), \
             mock.patch.object(self.mod, "Supervisor", side_effect=_StopWatchdog):
            # Verify argparse defaults by parsing directly via a quick check on source defaults
            pass
        # Check via subprocess --help that --coop-pause-fallback is exposed
        r = subprocess.run([sys.executable, os.path.join(CONSOLE, "supervisor", "couchmix_supervisor.py"), "--help"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--coop-pause-fallback", r.stdout)

    def test_running_game_silent_past_deadlines_is_never_auto_killed(self):
        # Silent for 20s (> heartbeat_deadline 2s) and in an endless load for 45s (> load_deadline 30s)
        self.now = 115.0
        self.tick_watchdog()
        self.assertIsNone(self.game.kill_reason)
        self.assertEqual(self.signals, [])

        self.game.in_load = True
        self.game.load = (1, 1 << 20, 2 << 20)
        self.now = 145.0
        self.tick_watchdog()
        self.assertIsNone(self.game.kill_reason)
        self.assertEqual(self.signals, [])
        self.assertEqual(self.sup.state, "running")

    def test_launching_timeout_still_enforced(self):
        self.sup.state = "launching"
        self.game.first_frame = None
        self.game.started = 100.0
        self.now = 116.0  # > launch_deadline (15s)
        self.tick_watchdog()
        self.assertEqual(self.game.kill_reason, "launch_timeout")
        self.assertEqual(self.signals, [signal.SIGKILL])

    def test_home_on_frozen_coop_game_falls_back_to_sigstop_and_mutes_rumble(self):
        with mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now):
            self.assertTrue(self.sup.home()["ok"])
        self.assertEqual(self.sup.state, "paused")
        self.assertEqual(self.signals, [signal.SIGUSR1])
        self.assertEqual(self.game.paused_at, 100.0)
        self.assertFalse(self.game.sigstop_fallback)
        self.sup.mute_rumble.assert_not_called()

        # Before --coop-pause-fallback (0.2s < 0.3s): still waiting for S
        self.now = 100.2
        self.tick_watchdog()
        self.assertFalse(self.game.sigstop_fallback)
        self.assertEqual(self.signals, [signal.SIGUSR1])
        self.sup.mute_rumble.assert_not_called()

        # Past --coop-pause-fallback (0.35s > 0.3s): escalates to SIGSTOP + mutes rumble + logs pause_fallback
        self.now = 100.35
        self.tick_watchdog()
        self.assertTrue(self.game.sigstop_fallback)
        self.assertEqual(self.game.stopped_at, 100.35)
        self.assertEqual(self.signals, [signal.SIGUSR1, signal.SIGSTOP])
        self.sup.mute_rumble.assert_called_once_with(True)
        fb = [e for e in self.events if e["kind"] == "pause_fallback"]
        self.assertEqual(len(fb), 1)
        self.assertEqual((fb[0]["mode"], fb[0]["pads"], fb[0]["waited"]), ("sigstop", 2, 0.35))

        # Further ticks while paused do not re-send SIGSTOP or re-mute rumble, nor hang-kill
        self.now = 120.0
        self.tick_watchdog()
        self.assertIsNone(self.game.kill_reason)
        self.assertEqual(self.signals, [signal.SIGUSR1, signal.SIGSTOP])
        self.assertEqual(self.sup.mute_rumble.call_count, 1)

    def test_resume_after_sigstop_fallback_sends_sigusr2_and_sigcont_and_unmutes_rumble(self):
        self.game.frame_beat = 99.0
        with mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now):
            self.sup.home()
        self.now = 100.35
        self.tick_watchdog()
        self.signals.clear()
        self.sup.mute_rumble.reset_mock()

        # Paused under SIGSTOP for 5.0 seconds (100.35 -> 105.35)
        self.now = 105.35
        with mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now):
            self.assertTrue(self.sup.resume()["ok"])
        self.assertEqual(self.sup.state, "running")
        self.assertEqual(self.signals, [signal.SIGUSR2, signal.SIGCONT])
        self.sup.mute_rumble.assert_called_once_with(False)
        self.assertFalse(self.game.paused)
        self.assertIsNone(self.game.paused_at)
        self.assertFalse(self.game.sigstop_fallback)
        self.assertIsNone(self.game.stopped_at)
        self.assertAlmostEqual(self.game.frame_beat, 99.0 + 5.0)

    def test_responsive_coop_game_sending_s_before_fallback_never_gets_sigstop(self):
        with mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now):
            self.sup.home()
        self.now = 100.05
        self.send_heartbeat("S 120 500000\n")
        self.assertTrue(self.game.suspended)

        # Past --coop-pause-fallback and past --heartbeat-deadline with no P lines
        self.now = 110.0
        self.tick_watchdog()
        self.assertFalse(self.game.sigstop_fallback)
        self.assertIsNone(self.game.stopped_at)
        self.assertIsNone(self.game.kill_reason)
        self.assertEqual(self.signals, [signal.SIGUSR1])
        self.sup.mute_rumble.assert_not_called()
        self.assertEqual([e for e in self.events if e["kind"] == "pause_fallback"], [])

        # Resume sends only SIGUSR2 (no SIGCONT, no mute_rumble)
        self.signals.clear()
        with mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now):
            self.sup.resume()
        self.assertEqual(self.signals, [signal.SIGUSR2])
        self.sup.mute_rumble.assert_not_called()

    def test_in_flight_s_arriving_after_sigstop_fallback_keeps_state_consistent(self):
        with mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now):
            self.sup.home()
        self.now = 100.35
        self.tick_watchdog()
        self.assertTrue(self.game.sigstop_fallback)
        self.assertEqual(self.game.stopped_at, 100.35)

        # S was already in the pipe when SIGSTOP hit and is read at 100.36
        self.now = 100.36
        self.send_heartbeat("S 120 500000\n")
        self.assertTrue(self.game.suspended)
        self.assertTrue(self.game.sigstop_fallback)
        self.assertEqual(self.game.stopped_at, 100.35)
        self.assertEqual(self.game.frame_beat, 100.35)

        # Resume at 102.35 counts stopped time once (2.0s -> frame_beat 102.35), sends SIGUSR2 + SIGCONT, unmutes
        self.signals.clear()
        self.sup.mute_rumble.reset_mock()
        self.now = 102.35
        with mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now):
            self.sup.resume()
        self.assertEqual(self.signals, [signal.SIGUSR2, signal.SIGCONT])
        self.sup.mute_rumble.assert_called_once_with(False)
        self.assertAlmostEqual(self.game.frame_beat, 102.35)
        self.assertIsNone(self.game.stopped_at)
        self.assertFalse(self.game.sigstop_fallback)
        self.assertFalse(self.game.suspended)

    def test_quit_and_game_ended_from_sigstop_fallback_wake_and_unmute_rumble(self):
        with mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now):
            self.sup.home()
        self.now = 100.35
        self.tick_watchdog()
        self.signals.clear()
        self.sup.mute_rumble.reset_mock()

        self.now = 101.35
        with (mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now),
              mock.patch.object(self.mod, "later") as mock_later):
            self.assertTrue(self.sup.quit()["ok"])
        # SIGTERM + SIGCONT so the stopped process wakes, and stopped_at cleared
        self.assertEqual(self.signals, [signal.SIGTERM, signal.SIGCONT])
        self.assertIsNone(self.game.stopped_at)
        mock_later.assert_called_once_with(self.sup.args.quit_grace, self.sup._quit_timeout, self.game)

        # If still alive past quit_grace, _quit_timeout escalates to SIGKILL (quit_timeout)
        self.signals.clear()
        self.now = 105.0
        with mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now):
            self.sup._quit_timeout(self.game)
        self.assertEqual(self.game.kill_reason, "quit_timeout")
        self.assertEqual(self.signals, [signal.SIGKILL])

        # And game_ended unmutes rumble because sigstop_fallback was active while paused
        with mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now):
            self.sup.game_ended(self.game, -signal.SIGKILL)
        self.sup.mute_rumble.assert_called_once_with(False)

    def test_restart_from_sigstop_fallback_wakes_and_unmutes_before_relaunch(self):
        with mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now):
            self.sup.home()
        self.now = 100.35
        self.tick_watchdog()
        self.signals.clear()
        self.sup.mute_rumble.reset_mock()
        self.sup.library.add_playtime.reset_mock()

        self.now = 101.0
        with (mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now),
              mock.patch.object(self.mod, "later")):
            self.assertTrue(self.sup.restart()["ok"])
        self.assertEqual(self.signals, [signal.SIGTERM, signal.SIGCONT])
        self.sup.library.add_playtime.assert_not_called()  # playtime already recorded on home()

        self.sup.relaunch = mock.Mock(return_value=True)
        with mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now):
            self.sup.game_ended(self.game, 0)
        self.sup.mute_rumble.assert_called_once_with(False)
        self.sup.relaunch.assert_called_once_with(self.game)


class ClassifyExit(unittest.TestCase):
    """Why a game ended (milestone 021): the loader's line for a library
    the console lacks, bwrap's own for a jail it couldn't build, both only
    before the first frame, else the signal (bwrap exits 128 + n) or the
    exit code."""

    def setUp(self):
        self.mod = load_supervisor()
        self.d = tempfile.mkdtemp(prefix="m21-exit-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.sup = types.SimpleNamespace(mem_max=1 << 30, unit_result=lambda unit: "")

    def classify(self, rc, log="", first_frame=None, oom_kills=0):
        path = os.path.join(self.d, "run.log")
        with open(path, "w") as f:
            f.write(log)
        game = types.SimpleNamespace(log_path=path, oom_kills=oom_kills, unit=None, first_frame=first_frame)
        return self.mod.Supervisor.classify_exit(self.sup, game, rc)

    def test_the_cases(self):
        loader = ("/app/bin/game: error while loading shared libraries: libfoo.so.1: cannot open shared object "
                  "file: No such file or directory\n")
        jail = "bwrap: Creating new namespace failed: Operation not permitted\n"
        self.assertEqual(self.classify(0), ("exited", None))
        self.assertEqual(self.classify(3), ("crashed", "exit code 3"))
        self.assertEqual(self.classify(139), ("crashed", "signal SIGSEGV"))
        self.assertEqual(self.classify(128 + 6), ("crashed", "signal SIGABRT"))
        self.assertEqual(self.classify(-9), ("crashed", "signal SIGKILL"))  # bwrap itself killed
        self.assertEqual(self.classify(255), ("crashed", "exit code 255"))
        self.assertEqual(self.classify(127, "some start-up chatter\n" + loader),
                         ("missing_library", "the console doesn't have libfoo.so.1, which the game needs"))
        self.assertEqual(self.classify(1, jail),
                         ("jail_failed", "the jail couldn't be set up: Creating new namespace failed: "
                                         "Operation not permitted"))
        # After a first frame they're the game's own lines: a crash.
        self.assertEqual(self.classify(127, loader + jail, first_frame=1.0), ("crashed", "exit code 127"))
        self.assertEqual(self.classify(139, oom_kills=1), ("oom", "killed by the kernel OOM killer"))
        # A run log that's gone is no reason.
        os.remove(os.path.join(self.d, "run.log"))
        game = types.SimpleNamespace(log_path=os.path.join(self.d, "run.log"), oom_kills=0, unit=None,
                                     first_frame=None)
        self.assertEqual(self.mod.Supervisor.classify_exit(self.sup, game, 139), ("crashed", "signal SIGSEGV"))


class CatchesSigterm(unittest.TestCase):
    """Whether a game handles SIGTERM, from its /proc status (close_window
    asks it to close its window if not)."""

    def test_the_cases(self):
        sup = load_supervisor()
        code = ("import signal, sys, time\n"
                "if sys.argv[1] == 'caught': signal.signal(signal.SIGTERM, lambda *_: None)\n"
                "if sys.argv[1] == 'ignored': signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "print('ready', flush=True)\ntime.sleep(30)\n")
        for how, want in (("default", False), ("caught", True), ("ignored", False)):
            p = subprocess.Popen([sys.executable, "-c", code, how], stdout=subprocess.PIPE, text=True)
            try:
                p.stdout.readline()
                self.assertEqual(sup.catches_sigterm(p.pid), want, how)
            finally:
                p.kill()
                p.wait()
                p.stdout.close()
        self.assertIsNone(sup.catches_sigterm(p.pid), "gone")


class SaveWorkerObservations(unittest.TestCase):
    def test_sync_phases_are_launch_scoped_and_do_not_take_the_control_lock(self):
        mod = load_supervisor()
        with tempfile.TemporaryDirectory() as root:
            watch = mod.SaveWatch(root, 1 << 20)
            with open(os.path.join(root, "slot.bin"), "wb") as stream:
                stream.write(b"state")
            watch.poll()
            self.assertEqual(watch.poll(), (True, None))
            game = types.SimpleNamespace(cart="game.cmx", game_id="game", game_pid=1234,
                                         unit="couchmix-game-7", stem="007", saves=watch)
            supervisor = types.SimpleNamespace(events=mock.Mock(), lock=threading.RLock())
            with supervisor.lock, mock.patch("runner.saves._fsync", return_value=True):
                worker = threading.Thread(target=mod.Supervisor.sync_saves,
                                          args=(supervisor, game), daemon=True)
                worker.start()
                worker.join(1.0)
                self.assertFalse(worker.is_alive(), "save synchronization took the control lock")
            calls = supervisor.events.write.call_args_list
            phases = [call.kwargs for call in calls if call.args[0] == "save_sync_phase"]
            self.assertTrue(phases)
            self.assertTrue(all(record["pid"] == 1234 and record["unit"] == game.unit
                                and record["run"] == "007" for record in phases))
            self.assertEqual(phases[0]["event"], "start")
            self.assertEqual(phases[-1]["event"], "end")
            summary = next(call.kwargs for call in calls if call.args[0] == "save_synced")
            self.assertEqual(summary["progress"]["current"]["phase"], "batch")
            self.assertEqual(summary["progress"]["current"]["event"], "end")


class ControlPipeClose(unittest.TestCase):
    """wait_game closes the game's control pipe, which to_game and
    close_window write S, R and Q to under the lock, only under the lock:
    never while one of them has it, when the byte would go to a closed fd
    or to whatever reused its number."""

    def test_not_while_the_lock_is_held(self):
        mod = load_supervisor()
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        game = types.SimpleNamespace(proc=types.SimpleNamespace(wait=lambda: 0), pid=1 << 30,
                                     jail=types.SimpleNamespace(release=lambda: None), ctl_w=w, hb_thread=None,
                                     exited=threading.Event(), save_thread=None, sync_thread=None, unit=None)
        ended = threading.Event()
        sup = types.SimpleNamespace(lock=threading.RLock(), args=types.SimpleNamespace(save_sync_wait=5.0),
                                    close_network=lambda g: None,
                                    read_oom_kills=lambda g: None,
                                    read_mem_peak=lambda g: None, read_tasks=lambda g, ended=False: None,
                                    behind=lambda g: 0.0, add_playtime=lambda g, s: None,
                                    game_ended=lambda g, rc: ended.set())
        sup.finish_game_scope = types.MethodType(mod.Supervisor.finish_game_scope, sup)
        t = threading.Thread(target=mod.Supervisor.wait_game, args=(sup, game), daemon=True)
        with sup.lock:
            t.start()
            time.sleep(0.3)  # the game has ended, and wait_game is under way
            self.assertEqual(game.ctl_w, w, "taken while a writer held the lock")
            os.write(w, b"Q")  # a writer under the lock still has it
        t.join(5)
        self.assertTrue(ended.is_set())
        self.assertIsNone(game.ctl_w)
        self.assertEqual(os.read(r, 8), b"Q")
        self.assertEqual(os.read(r, 8), b"", "closed")


class ScopeCleanup(unittest.TestCase):
    """An exited wrapper must not leave an active scope behind the idle launcher."""

    def setUp(self):
        self.mod = load_supervisor()
        self.sup = self.mod.Supervisor.__new__(self.mod.Supervisor)
        self.sup.lock = threading.RLock()
        self.sup.args = types.SimpleNamespace(quit_grace=1.0, save_sync_wait=5.0, load_deadline=30.0)
        self.sup.state = "launching"
        for name in ("close_network", "read_oom_kills", "read_mem_peak", "read_tasks",
                     "add_playtime", "write_pidfile", "broadcast", "game_ended"):
            setattr(self.sup, name, mock.Mock())
        self.sup.behind = lambda game: False
        self.sup.events = mock.Mock()
        self.sup.mem_max = 1 << 30
        self.game = self.mod.Game("input.cmx", "unused.log", "unused.frames")
        self.game.proc = mock.Mock()
        self.game.proc.wait.return_value = self.game.proc.returncode = -signal.SIGKILL
        self.game.pid = 1 << 30
        self.game.unit = "couchmix-game-12-3"
        self.game.jail = mock.Mock()
        self.game.kill_reason = "cancelled"
        self.sup.game = self.game
        self.active = "active"
        self.result = "success"
        self.commands = []

    def systemctl(self, command, **arguments):
        self.commands.append(command)
        self.assertGreater(arguments["timeout"], 0)
        if "Result" in command:
            output = self.result
        elif "stop" in command or "reset-failed" in command:
            self.active = "inactive"
            self.result = "success"
            output = ""
        else:
            output = f"LoadState=loaded\nActiveState={self.active}\nTasksCurrent=0\n"
        return types.SimpleNamespace(returncode=0, stdout=output, stderr="")

    def wait_game(self):
        with mock.patch.object(self.mod.subprocess, "run", side_effect=self.systemctl):
            self.sup.wait_game(self.game)

    def test_empty_active_scope_stops_before_termination(self):
        def ended(game, rc):
            self.assertIs(game, self.game)
            self.assertEqual(self.active, "inactive")
            self.assertEqual(rc, -signal.SIGKILL)

        self.sup.game_ended.side_effect = ended
        self.wait_game()
        self.sup.game_ended.assert_called_once()
        self.assertIn(["systemctl", "--user", "stop", self.game.unit + ".scope"], self.commands)
        self.assertIsNone(self.game.scope_cleanup_error)

    def test_active_or_unreadable_scope_retains_ownership_and_nonidle_state(self):
        for failure in ("active", "timeout", "unreadable", "failed-with-tasks"):
            with self.subTest(failure=failure):
                self.commands.clear()
                self.sup.game_ended.reset_mock()
                self.game.scope_cleanup_error = None

                def failed(command, **arguments):
                    reply = self.systemctl(command, **arguments)
                    if "stop" in command:
                        self.active = "active"
                        if failure == "timeout":
                            raise subprocess.TimeoutExpired(command, arguments["timeout"])
                    if "LoadState" in command:
                        if failure == "unreadable":
                            reply.returncode, reply.stdout = 1, ""
                        elif failure == "failed-with-tasks":
                            reply.stdout = "LoadState=loaded\nActiveState=failed\nTasksCurrent=1\n"
                    return reply

                with mock.patch.object(self.mod.subprocess, "run", side_effect=failed):
                    self.sup.wait_game(self.game)
                self.sup.game_ended.assert_not_called()
                self.assertIs(self.sup.game, self.game)
                self.assertEqual(self.sup.state, "launching")
                self.assertIsNotNone(self.game.scope_cleanup_error)
                self.assertEqual(self.sup.events.write.call_args.args, ("scope_cleanup_failed",))

    def test_collected_scope_needs_no_failure_reset(self):
        def collected(command, **arguments):
            reply = self.systemctl(command, **arguments)
            if "LoadState" in command:
                reply.stdout = "LoadState=not-found\nActiveState=inactive\n"
            elif "stop" in command:
                reply.returncode = 1
            return reply

        with mock.patch.object(self.mod.subprocess, "run", side_effect=collected):
            self.sup.wait_game(self.game)
        self.sup.game_ended.assert_called_once()
        self.assertFalse(any("reset-failed" in command for command in self.commands))

    def test_failed_empty_scope_is_inactive_before_termination(self):
        def failed_empty(command, **arguments):
            reply = self.systemctl(command, **arguments)
            if "stop" in command:
                self.active = "failed"
            return reply

        def ended(game, rc):
            self.assertEqual(self.active, "inactive")

        self.sup.game_ended.side_effect = ended
        with mock.patch.object(self.mod.subprocess, "run", side_effect=failed_empty):
            self.sup.wait_game(self.game)
        self.sup.game_ended.assert_called_once()

    def test_scope_stop_does_not_hold_the_supervisor_lock(self):
        entered, finish = threading.Event(), threading.Event()

        def held(command, **arguments):
            if "stop" in command:
                entered.set()
                if not finish.wait(3):
                    raise RuntimeError("test did not release scope stop")
            return self.systemctl(command, **arguments)

        with mock.patch.object(self.mod.subprocess, "run", side_effect=held):
            worker = threading.Thread(target=self.sup.wait_game, args=(self.game,))
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                self.sup.game_ended.assert_not_called()
                self.assertTrue(self.sup.lock.acquire(timeout=0.2))
                self.sup.lock.release()
            finally:
                finish.set()
                worker.join(3)
        self.assertFalse(worker.is_alive())
        self.sup.game_ended.assert_called_once()

    def test_cleanup_targets_the_old_scope_after_a_same_cart_replacement(self):
        replacement = self.mod.Game("input.cmx", "unused.log", "unused.frames")
        replacement.unit = "couchmix-game-12-4"
        self.sup.game = replacement
        with mock.patch.object(self.mod.subprocess, "run", side_effect=self.systemctl):
            self.assertTrue(self.sup.stop_game_scope(self.game))
        self.assertIs(self.sup.game, replacement)
        self.assertTrue(all(replacement.unit + ".scope" not in command for command in self.commands))

    def test_quit_retries_cleanup_without_repeating_process_or_save_teardown(self):
        self.result = "oom-kill"
        self.game.restart = True

        def timeout(command, **arguments):
            if "stop" in command:
                raise subprocess.TimeoutExpired(command, arguments["timeout"])
            return self.systemctl(command, **arguments)

        with mock.patch.object(self.mod.subprocess, "run", side_effect=timeout):
            self.sup.wait_game(self.game)
        self.assertIsNotNone(self.game.scope_cleanup_error)
        self.assertEqual(self.game.scope_result, "oom-kill")
        with mock.patch.object(self.mod.subprocess, "run", side_effect=self.systemctl):
            reply = self.sup.quit()
            self.game.waiter.join(3)
        self.assertTrue(reply["ok"])
        self.assertGreater(reply["within_s"], 0)
        self.assertFalse(self.game.waiter.is_alive())
        self.sup.game_ended.assert_called_once_with(self.game, -signal.SIGKILL)
        self.game.proc.wait.assert_called_once()
        self.game.jail.release.assert_called_once()
        self.sup.close_network.assert_called_once()
        self.assertEqual(self.game.scope_result, "oom-kill")
        self.assertEqual(self.game.kill_reason, "cancelled")
        self.assertFalse(self.game.restart, "Quit must cancel a pending restart")
        self.assertIsNone(self.game.scope_cleanup_error)

    def test_scope_reply_budget_does_not_move_the_process_kill_deadline(self):
        self.game.started, self.game.term_at = 90.0, 100.0
        with mock.patch.object(self.mod.time, "monotonic", return_value=100.0):
            self.assertEqual(self.sup.quit_by(self.game), 101.0)
            self.assertEqual(self.sup.quit_within(self.game), 31.0)
            self.assertEqual(self.sup.quit_by(self.game), 101.0)
        self.assertEqual(self.game.kill_reason, "cancelled")

    def test_stopping_the_scope_preserves_its_oom_result(self):
        self.result = "oom-kill"
        self.game.kill_reason = None
        self.wait_game()
        self.assertEqual(self.game.scope_result, "oom-kill")
        self.assertEqual(self.sup.classify_exit(self.game, -signal.SIGKILL),
                         ("oom", "killed at MemoryMax=1024 MiB"))


class OomCount(unittest.TestCase):
    """Without a scope (--no-scope: the sim, the dev console) a game shares
    the supervisor's cgroup, whose OOM count has every earlier game's kills
    in it. The bench's hello_gl, failing to load right after its memhog was
    killed, was said to have run out of memory itself."""

    def test_counted_from_the_launch(self):
        sup = load_supervisor()
        d = tempfile.mkdtemp(prefix="m9-oom-")
        self.addCleanup(shutil.rmtree, d, True)

        def kills(n):
            with open(os.path.join(d, "memory.events"), "w") as f:
                f.write(f"low 0\nhigh 0\nmax 3\noom 2\noom_kill {n}\noom_group_kill 0\n")
        kills(1)  # an earlier game's
        game = types.SimpleNamespace(cgroup=d, oom_kills=0, oom_base=sup.oom_kills_in(d))
        sup.Supervisor.read_oom_kills(None, game)
        self.assertEqual(game.oom_kills, 0)
        kills(2)  # this one's
        sup.Supervisor.read_oom_kills(None, game)
        self.assertEqual(game.oom_kills, 1)
        self.assertEqual(sup.oom_kills_in(os.path.join(d, "gone")), 0)
        self.assertEqual(sup.oom_kills_in(None), 0)


class GameCgroup(unittest.TestCase):
    """A game's cgroup is looked up from bwrap's pid, and systemd-run is in
    the supervisor's cgroup until it has moved into the scope. On the Pi,
    most games' memory peaks were the supervisor's own."""

    def test_only_the_scope_will_do(self):
        sup = load_supervisor()
        ours = "/sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service/app.slice/couchmix-supervisor.service"
        scope = "/sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service/app.slice/couchmix-game-12-3.scope"
        at = {"path": ours}
        fake = types.SimpleNamespace(cgroup_of=lambda pid: at["path"])
        game = types.SimpleNamespace(pid=42, unit="couchmix-game-12-3")
        self.assertIsNone(sup.Supervisor.game_cgroup(fake, game))
        at["path"] = None  # gone, or not readable
        self.assertIsNone(sup.Supervisor.game_cgroup(fake, game))
        at["path"] = scope
        self.assertEqual(sup.Supervisor.game_cgroup(fake, game), scope)
        # No scope (--no-scope): the game shares our cgroup, which is right.
        game = types.SimpleNamespace(pid=42, unit=None)
        at["path"] = ours
        self.assertEqual(sup.Supervisor.game_cgroup(fake, game), ours)


class TasksCount(unittest.TestCase):
    """What the supervisor reads for TasksMax (milestone 011), on a fake
    cgroup tree: refusals from pids.events' max, the peak from pids.peak,
    and where a refusal is still counted once the scope is gone."""

    def setUp(self):
        self.sup = load_supervisor()
        self.d = tempfile.mkdtemp(prefix="m11-tasks-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.parent = os.path.join(self.d, "app.slice")
        self.ours = os.path.join(self.parent, "couchmix-supervisor.service")
        self.scope = os.path.join(self.parent, "couchmix-game-12-3.scope")
        for p in (self.ours, self.scope):
            os.makedirs(p)

    def put(self, cgroup, refused=None, peak=None, local=False):
        if refused is not None:
            with open(os.path.join(cgroup, "pids.events"), "w") as f:
                f.write(f"max {refused}\n")
        if peak is not None:
            with open(os.path.join(cgroup, "pids.peak"), "w") as f:
                f.write(f"{peak}\n")
        if local:
            with open(os.path.join(cgroup, "pids.events.local"), "w") as f:
                f.write("max 0\n")

    def game(self, **kw):
        g = dict(pid=os.getpid(), game_pid=None, unit="couchmix-game-12-3", cgroup=self.scope, tasks_refused=0,
                 tasks_where=None, tasks_base=0, tasks_peak=None, tasks_rebased=False)
        g.update(kw)
        return types.SimpleNamespace(**g)

    def test_the_count(self):
        self.assertEqual(self.sup.tasks_refused_in(self.scope), 0)  # no file
        self.put(self.scope, refused=3)
        self.assertEqual(self.sup.tasks_refused_in(self.scope), 3)
        with open(os.path.join(self.scope, "pids.events"), "w") as f:
            f.write("max x\n")
        self.assertEqual(self.sup.tasks_refused_in(self.scope), 0)
        self.assertEqual(self.sup.tasks_refused_in(None), 0)

    def test_the_scopes_refusals_and_peak(self):
        g = self.game()
        self.put(self.scope, refused=0, peak=11)
        self.sup.Supervisor.read_tasks(None, g)
        self.assertEqual((g.tasks_refused, g.tasks_peak), (0, 11))
        self.put(self.scope, refused=2, peak=64)
        self.sup.Supervisor.read_tasks(None, g)
        self.assertEqual((g.tasks_refused, g.tasks_peak), (2, 64))
        shutil.rmtree(self.scope)  # gone with the game: what was read stays
        g.pid = None  # and so is its process: our own threads aren't its peak
        self.sup.Supervisor.read_tasks(None, g)
        self.assertEqual((g.tasks_refused, g.tasks_peak), (2, 64))

    def test_without_a_scope_counted_from_the_launch(self):
        self.put(self.ours, refused=5)  # an earlier game's, in our cgroup
        g = self.game(unit=None, cgroup=self.ours, tasks_where=self.ours, tasks_base=5)
        self.sup.Supervisor.read_tasks(None, g)
        self.assertEqual(g.tasks_refused, 0)
        # Our cgroup's peak would be ours: the game's threads instead.
        if os.path.exists("/proc/self/status"):
            self.assertGreaterEqual(g.tasks_peak, 1)
        self.put(self.ours, refused=6)
        self.sup.Supervisor.read_tasks(None, g)
        self.assertEqual(g.tasks_refused, 1)

    def test_a_game_gone_before_its_scope_was_read(self):
        # Our parent's count takes in its children's (pids.events.local):
        # from the launch, its new refusals are this game's.
        if not os.path.exists("/proc/self/mounts"):
            self.skipTest("no /proc/self/mounts")
        self.put(self.parent, refused=4, local=True)
        where = self.sup.Supervisor.tasks_fallback(None, "couchmix-game-12-3", self.ours)
        self.assertEqual(where, self.parent)
        g = self.game(cgroup=None, tasks_where=where, tasks_base=self.sup.tasks_refused_in(where))
        self.put(self.parent, refused=5)
        self.sup.Supervisor.read_tasks(None, g, ended=True)
        self.assertEqual(g.tasks_refused, 1)

    def test_the_fallback_follows_the_scope(self):
        if not os.path.exists("/proc/self/mounts"):
            self.skipTest("no /proc/self/mounts")
        S = self.sup.Supervisor
        self.assertEqual(S.tasks_fallback(None, None, self.ours), self.ours)  # no scope: ours
        self.assertIsNone(S.tasks_fallback(None, "u", None))
        # A parent whose count is its own (an older kernel) can't say.
        self.assertIsNone(S.tasks_fallback(None, "couchmix-game-12-3", self.ours))
        # The scope found under another parent (a supervisor that isn't a
        # unit beside its scopes): counted there, less what that parent had
        # counted before, but the scope's own refusals so far.
        other = os.path.join(self.d, "user.slice", "app.slice")
        scope = os.path.join(other, "couchmix-game-12-3.scope")
        os.makedirs(scope)
        self.put(other, refused=7, local=True)
        self.put(scope, refused=1, peak=12)
        g = self.game(cgroup=scope, tasks_where=None)
        S.read_tasks(None, g)
        self.assertEqual((g.tasks_where, g.tasks_base, g.tasks_refused), (other, 6, 1))
        self.put(other, refused=9)  # two more, and the scope gone before they were read
        shutil.rmtree(scope)
        S.read_tasks(None, g, ended=True)
        self.assertEqual(g.tasks_refused, 3)
        # Under a parent that counts only its own: no fallback.
        os.remove(os.path.join(other, "pids.events.local"))
        os.makedirs(scope)
        g = self.game(cgroup=scope, tasks_where=self.parent)
        S.read_tasks(None, g)
        self.assertIsNone(g.tasks_where)

    def test_the_reason(self):
        fake = types.SimpleNamespace(args=types.SimpleNamespace(tasks_max=64))
        fake.tasks_detail = lambda game: self.sup.Supervisor.tasks_detail(fake, game)
        g = self.game(tasks_refused=1)
        why = self.sup.Supervisor.tasks_reason
        self.assertEqual(why(fake, g, "crashed", "signal SIGABRT"),
                         ("tasks_max", "a new thread was refused at TasksMax=64; then crashed (signal SIGABRT)",
                          "crashed"))
        self.assertEqual(why(fake, g, "launch_timeout", "no frame within 15.0s")[0], "tasks_max")
        self.assertEqual(why(fake, g, "exited", None)[1], "a new thread was refused at TasksMax=64; then exited")
        for kept in ("oom", "quit", "force_quit", "cancelled", "missing_library", "static_binary"):
            self.assertEqual(why(fake, g, kept, "d"), (kept, "d", None))
        g.tasks_refused = 0
        self.assertEqual(why(fake, g, "crashed", "signal SIGABRT"), ("crashed", "signal SIGABRT", None))


SCOPES = os.environ.get("COUCHMIX_TEST_SCOPE") == "1"


@unittest.skipUnless(SCOPES, "needs a systemd user manager for scopes (tests/run-scope-tests.sh)")
class MemoryMax(Base):
    """The real CLI default and override reach the game's kernel scope.

    Only the installed settings are checked: the systemd sim's parent cgroup
    can have a lower limit, so these small fake games do not prove an OOM
    boundary or allocate the budget.
    """
    scope = True

    def assert_memory_limits(self, expected):
        gid = self.install("/game.cmx")
        mark = self.c.mark()
        reply = self.c.call("launch", game=gid)
        self.assertTrue(reply.get("ok"), reply)
        self.assertTrue(reply.get("unit"), reply)
        self.assertIsNotNone(self.c.wait_event("state", mark, 20, state="running"), self.sup.output())
        unit = reply["unit"] + ".scope"
        launch = [e for e in self.sup.events() if e["kind"] == "launch"][-1]
        self.assertEqual(launch["unit"], reply["unit"])
        self.assertEqual([a for a in launch["cmd"] if a.startswith("MemoryMax=")],
                         [f"MemoryMax={expected}"])
        self.assertEqual([a for a in launch["cmd"] if a.startswith("MemorySwapMax=")],
                         ["MemorySwapMax=0"])
        group = subprocess.run(["systemctl", "--user", "show", unit, "--property=ControlGroup", "--value"],
                               check=True, capture_output=True, text=True, timeout=5).stdout.strip()
        self.assertTrue(group.startswith("/") and group.endswith("/" + unit), group)
        cgroup = os.path.join("/sys/fs/cgroup", group.lstrip("/"))
        with open(os.path.join(cgroup, "memory.max")) as f:
            self.assertEqual(f.read().strip(), str(expected))
        with open(os.path.join(cgroup, "memory.swap.max")) as f:
            self.assertEqual(f.read().strip(), "0")
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(mark)["reason"], "quit")

    def test_default_is_three_and_a_half_gib(self):
        self.assert_memory_limits(load_supervisor().resolve_memory_max("auto"))

    def test_explicit_one_gib_overrides_the_default(self):
        self.sup.kill()
        self.sup.cmd.extend(["--memory-max", "1G"])
        self.c = self.sup.start()
        self.assert_memory_limits(1073741824)


class MemoryMaxScaling(unittest.TestCase):
    """Dynamic MemoryMax scaling across 2 GB - 32 GB RAM console variants."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load_supervisor()

    def meminfo(self, kb):
        d = tempfile.mkdtemp(prefix="meminfo-")
        self.addCleanup(shutil.rmtree, d, True)
        p = os.path.join(d, "meminfo")
        with open(p, "w") as f:
            f.write(f"MemTotal:       {kb} kB\nMemFree:        262144 kB\n")
        return p

    def test_auto_scales_for_2gb_4gb_8gb_16gb_and_32gb_boards(self):
        resolve = self.mod.resolve_memory_max
        # 1 GB edge case clamps at the 512 MiB floor.
        self.assertEqual(resolve("auto", self.meminfo(1024 * 1024)), 512 << 20)
        # 2 GB ROCK 5C (~1.90-1.92 GiB usable after kernel/CMA carveouts -> 1177-1199 MiB; raw 2 GiB -> 1280 MiB).
        self.assertEqual(resolve("auto", self.meminfo(1945 * 1024)), 1177 << 20)
        self.assertEqual(resolve("auto", self.meminfo(1967 * 1024)), 1199 << 20)
        self.assertEqual(resolve("auto", self.meminfo(2048 * 1024)), 1280 << 20)
        # 4 GB ROCK 5C / Pi 5 (~3.70 GiB usable -> ~2.95 GiB = 3020 MiB; raw 4 GiB -> 3328 MiB).
        self.assertEqual(resolve("auto", self.meminfo(3788 * 1024)), 3020 << 20)
        self.assertEqual(resolve("auto", self.meminfo(4096 * 1024)), 3328 << 20)
        # 8 GB, 16 GB, and 32 GB boards all cap at the 3.5 GiB couchmix-1 ceiling.
        for gib in (8, 16, 32):
            with self.subTest(gib=gib):
                self.assertEqual(resolve("auto", self.meminfo(gib * 1024 * 1024)), 3758096384)
        # Unreadable /proc/meminfo falls back to the 3.5 GiB ceiling.
        self.assertEqual(resolve("auto", "/nonexistent/meminfo"), 3758096384)

    def test_explicit_memory_max_overrides_auto(self):
        resolve = self.mod.resolve_memory_max
        two_gb = self.meminfo(1945 * 1024)
        self.assertEqual(resolve("1G", two_gb), 1 << 30)
        self.assertEqual(resolve("768M", two_gb), 768 << 20)
        self.assertEqual(resolve("3.5G", two_gb), 3758096384)
        self.assertEqual(resolve("536870912", two_gb), 536870912)


@unittest.skipUnless(SCOPES, "needs a systemd user manager for scopes (tests/run-scope-tests.sh)")
class TasksMax(Base):
    """A game's scope at its TasksMax (milestone 011): the fake game starts
    threads until the kernel refuses one, then aborts, hangs or plays on.
    Each ends promptly as tasks_max, never as a hang or a plain crash. Real
    scopes, so only in the systemd sim (run-scope-tests.sh). The scope
    holds the fake bwrap and its jail's first process too: the game has two
    tasks fewer than the scope."""
    scope = True
    extra = ("--tasks-max", "12", "--quit-grace", "1.5", "--heartbeat-deadline", "2", "--warmup", "0",
             "--launch-deadline", "10")

    def ended(self, mode, gid=None):
        gid = gid or self.install("/game.cmx")
        set_fake_mode(self.root, mode)
        m = self.c.mark()
        r = self.c.call("launch", game=gid)
        self.assertTrue(r.get("ok"), r)
        self.assertTrue(r.get("unit"), r)  # in a scope
        term = self.c.wait_event("terminated", m, 20)
        self.assertIsNotNone(term, self.sup.output())
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))
        evs = self.sup.events()
        launch = [e for e in evs if e["kind"] == "launch"][-1]
        tterm = [e for e in evs if e["kind"] == "terminated"][-1]
        kills = [e for e in evs if e["kind"] == "kill" and e["t"] >= launch["t"]]
        return gid, term, tterm, kills, launch

    def assert_tasks_max(self, gid, term, tterm, kills):
        self.assertEqual(term["reason"], "tasks_max", (term, kills, self.sup.output()))
        self.assertTrue(term["detail"].startswith("a new thread was refused at TasksMax=12"), term)
        self.assertGreaterEqual(tterm["tasks_refused"], 1, tterm)
        self.assertNotIn("hang", [k["reason"] for k in kills])
        g = self.game(gid)
        self.assertEqual((g["last_run"]["reason"], g["failures"]), ("tasks_max", 1))

    def test_under_the_limit_nothing_happens(self):
        gid = self.install("/game.cmx")
        term = self.launch_and_quit(gid, run_for=0.5)
        self.assertEqual(term["reason"], "quit")
        tterm = [e for e in self.sup.events() if e["kind"] == "terminated"][-1]
        self.assertEqual(tterm["tasks_refused"], 0)
        self.assertGreaterEqual(tterm["tasks_peak"], 3)  # bwrap, the jail's first process, the game
        self.assertLessEqual(tterm["tasks_peak"], 12)
        self.assertEqual(self.game(gid)["tasks_peak_max"], tterm["tasks_peak"])

    def test_one_that_plays_on_is_ended_with_the_reason(self):
        gid, term, tterm, kills, launch = self.ended("threads_play")
        self.assert_tasks_max(gid, term, tterm, kills)
        self.assertEqual(term["detail"], "a new thread was refused at TasksMax=12")
        self.assertEqual(tterm["tasks_peak"], 12)
        # SIGTERM, so it saved and went, as Quit does; with what the game's
        # threads were doing.
        self.assertEqual([(k["reason"], k["sig"]) for k in kills], [("tasks_max", "SIGTERM")])
        self.assertEqual(len(kills[0]["threads"]["each"]), 12 - 2, kills[0])
        self.assertEqual(kills[0]["diagnostics"]["sample_status"], "ready", kills[0])
        first = [e for e in self.sup.events() if e["kind"] == "first_frame"][-1]
        self.assertLess(kills[0]["t"] - first["t"], 2.0)  # frame 30, then within a tick
        self.assertEqual(tterm["rc"], 0)

    def test_one_that_hangs_after_is_killed_with_the_reason(self):
        gid, term, tterm, kills, launch = self.ended("threads_hang")
        self.assert_tasks_max(gid, term, tterm, kills)
        # It ignores SIGTERM in its loop: SIGKILL at --quit-grace, the
        # reason kept; before the heartbeat deadline would have called it a
        # hang, had the watchdog waited for that.
        self.assertEqual([(k["reason"], k["sig"]) for k in kills], [("tasks_max", "SIGTERM"),
                                                                    ("tasks_max", "SIGKILL")])
        self.assertIn("still running 1.5s after SIGTERM", term["detail"])
        self.assertAlmostEqual(kills[1]["t"] - kills[0]["t"], 1.5, delta=0.3)

    def test_one_that_aborts_at_once(self):
        gid, term, tterm, kills, launch = self.ended("threads_abort")
        self.assert_tasks_max(gid, term, tterm, kills)

    def test_one_refused_mid_load_saves_after_the_load(self):
        # Refused a thread with a 3 s load still to go in its frame: the
        # SIGKILL waits for the load as a quit's does, so it saves and goes.
        gid, term, tterm, kills, launch = self.ended("threads_load")
        self.assert_tasks_max(gid, term, tterm, kills)
        self.assertEqual([(k["reason"], k["sig"]) for k in kills], [("tasks_max", "SIGTERM")])
        self.assertEqual(tterm["rc"], 0)
        self.assertGreater(tterm["t"] - kills[0]["t"], 2.5)

    def test_refused_before_its_first_frame(self):
        # Gone within milliseconds of the refusal, often before the
        # watchdog has read the scope: the scope's parent still counts it.
        gid, term, tterm, kills, launch = self.ended("threads_at_start")
        self.assert_tasks_max(gid, term, tterm, kills)
        self.assertEqual([e for e in self.sup.events() if e["kind"] == "first_frame" and e["t"] > launch["t"]], [])

    def test_a_force_quit_meanwhile_keeps_the_reason(self):
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "threads_hang")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if [e for e in self.sup.events() if e["kind"] == "kill"]:
                break
            time.sleep(0.02)
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertTrue(self.c.call("force_quit")["ok"])
        term = self.c.wait_event("terminated", m, 10)
        self.assertEqual(term["reason"], "tasks_max", term)
        kills = [e for e in self.sup.events() if e["kind"] == "kill"]
        self.assertEqual([(k["reason"], k["sig"]) for k in kills], [("tasks_max", "SIGTERM"),
                                                                    ("tasks_max", "SIGKILL")])
        self.assertLess(kills[1]["t"] - kills[0]["t"], 1.0)  # the force quit, not the grace


@unittest.skipUnless(SCOPES and jail_works(), "needs a user manager for scopes, and the real jail")
class TasksMaxJail(Base):
    """The real jail at a TasksMax too low for it: bwrap and its first
    process take two of the scope's tasks, countcart one, and the shim's
    control thread or SDL's threads are refused. Ended as tasks_max at once,
    with SIGKILL after --quit-grace if SIGTERM doesn't do it, not as a
    launch_timeout 15 s on."""
    runner = "bwrap"
    scope = True
    limit = "4"

    def setUp(self):
        self.extra = ("--tasks-max", self.limit, "--quit-grace", "1.5")
        super().setUp()
        self.srv.put("/countcart.cmx", countcart())

    def test_ended_as_tasks_max(self):
        gid = self.install("/countcart.cmx")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        term = self.c.wait_event("terminated", m, 20)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual(term["reason"], "tasks_max", term)
        self.assertTrue(term["detail"].startswith(f"a new thread was refused at TasksMax={self.limit}"), term)
        evs = self.sup.events()
        launch = [e for e in evs if e["kind"] == "launch"][-1]
        kills = [e for e in evs if e["kind"] == "kill"]
        tterm = [e for e in evs if e["kind"] == "terminated"][-1]
        self.assertEqual({k["reason"] for k in kills}, {"tasks_max"}, kills)
        self.assertLess(kills[0]["t"] - launch["t"], 2.0)
        self.assertLess(tterm["t"] - kills[0]["t"], 1.5 + 0.5)
        self.assertEqual(tterm["tasks_peak"], int(self.limit))
        self.assertEqual(self.game(gid)["failures"], 1)


class Launch(Base):
    """A game in its jail, with the fake bwrap: what it's given, the shim's
    lines, the save watcher, and how it ends."""

    def test_launch_by_id_runs_the_tree_in_its_jail(self):
        gid = self.install("/game.cmx")
        m = self.c.mark()
        term = self.launch_and_quit(gid, run_for=0.8)
        self.assertEqual((term["reason"], term["game"]), ("quit", gid))
        [a] = self.starts()
        self.assertEqual((a["binds"]["/app"], a["binds"]["/save"]), (self.sup.cart_path(gid), self.sup.save_path(gid)))
        self.assertIn("/app", a["ro"])
        self.assertNotIn("/save", a["ro"])
        self.assertEqual(a["cmd"], ["/app/bin/game"])
        for flag in ("--unshare-user", "--unshare-pid", "--unshare-net", "--clearenv"):
            self.assertIn(flag, a["flags"])
        self.assertNotIn("--die-with-parent", a["flags"])  # it outlives a supervisor's crash
        env = a["env"]
        self.assertEqual((env["HOME"], env["COUCHMIX_SAVE_DIR"], env["COUCHMIX_SAVE_MAX"]),
                         ("/save", "/save", str(64 * MiB)))
        self.assertIn("COUCHMIX_HEARTBEAT_FD", env)
        self.assertIn("COUCHMIX_CONTROL_FD", env)
        self.assertEqual(env["SDL_AUDIODRIVER"], "dummy")  # --game-env
        self.assertNotIn("COUCHMIX_PAD_SLOTS", env)  # couchmix-input owns the slots
        # Its I line: loaded, which the launcher clears its window on.
        loaded = self.c.events("loaded", m, game=gid)
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["cart"], gid)
        # The fake saved at frame 5 (a temp file renamed over save.bin): the
        # watcher's one saved event, once it had settled.
        self.assertEqual(self.read(self.save_file(gid)), b"fakesave")
        saved = self.c.events("saved", m, game=gid)
        self.assertEqual([(e["id"], e["cart"]) for e in saved], [(gid, gid)])
        logged = [e for e in self.sup.events() if e["kind"] == "saved"]
        self.assertEqual([e["bytes"] for e in logged], [len(b"fakesave")])
        self.assertEqual(self.c.events("save_failed", m), [])
        g = self.game(gid)
        self.assertEqual((g["save_size"], g["runtime"]), (64 * MiB, "couchmix-1"))
        self.assertEqual(g["save"]["state"], "saved")
        self.assertTrue(g["last_played"])
        self.assertEqual(g["play_count"], 1)
        self.assertEqual(g["last_run"]["reason"], "quit")
        launch = [e for e in self.sup.events() if e["kind"] == "launch"][-1]
        self.assertEqual((launch["save"], launch["network"]), (self.sup.save_path(gid), "none"))

    def test_a_save_as_it_quits_is_said_too(self):
        """Most games save as they quit (SDL's quit, from the SIGTERM), and
        the old runner said that save too: a saved event once the game has
        gone, before the next launch."""
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "save_on_quit")
        m = self.c.mark()
        self.assertEqual(self.launch_and_quit(gid, run_for=0.5)["reason"], "quit")
        self.assertEqual(self.read(self.save_file(gid)), b"quitsave")
        self.assertIsNotNone(self.c.wait_event("saved", m, 3, game=gid), self.sup.output())
        self.assertEqual([e["bytes"] for e in self.sup.events() if e["kind"] == "saved"], [len(b"quitsave")])
        # And not again: the next game starts from that save, unchanged.
        set_fake_mode(self.root, "no_save")
        m = self.c.mark()
        self.launch_and_quit(gid, run_for=0.3)
        time.sleep(0.6)
        self.assertEqual(self.c.events("saved", m), [])

    def test_the_old_runners_lines_are_nothing_now(self):
        """The game holds its heartbeat fd, so it can write anything there.
        The old runner's slot (L) and save (W, E) lines are gone from the
        contract: they don't move the pads' slots or say a save."""
        gid = self.install("/game.cmx")
        self.assertTrue(self.c.call("set_pads", pads={"0": "pad-a"})["ok"])
        set_fake_mode(self.root, "forged")
        m = self.c.mark()
        self.assertEqual(self.launch_and_quit(gid, run_for=0.8)["reason"], "quit")
        self.assertEqual(self.c.call("status")["slots"], {"0": {"key": "pad-a", "connected": True}})
        self.assertEqual(self.c.events("slots", m), [])
        self.assertEqual(self.c.events("save_set_aside", m), [])
        # The one saved event is the watcher's, for the frame-5 save.
        self.assertEqual([e.get("bytes") for e in self.sup.events() if e["kind"] == "saved"], [len(b"fakesave")])
        self.assertIsNone(self.game(gid)["save_set_aside_at"])

    def drawn_events(self):
        return [(e["width"], e["height"]) for e in self.sup.events() if e["kind"] == "drawn"]

    def test_the_size_the_game_draws_at(self):
        """The shim's D line: the size of the game's buffers, in status at
        once and in events.jsonl as "drawn" when it changes, once a second
        at most (the game holds the fd and could send nothing else): a
        change inside the second is written a second after the last, while
        the game runs. Not a frame, and one that isn't numbers is
        skipped."""
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "drawn")
        m = self.c.mark()
        self.c.call("launch", game=gid)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.5)
        self.assertEqual(self.c.call("status")["drawn"], [1280, 720])
        deadline = time.monotonic() + 5
        while self.drawn_events() != [(1920, 1080), (1280, 720)] and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(self.drawn_events(), [(1920, 1080), (1280, 720)])
        self.assertEqual(self.c.call("status")["state"], "running")
        evs = self.sup.events()
        first, second = [e for e in evs if e["kind"] == "drawn"]
        self.assertGreater(second["t"] - first["t"], 0.99)
        self.assertLess(first["runner_us"], second["runner_us"])
        self.c.call("quit")
        self.ended(m)
        self.assertIsNone(self.c.call("status")["drawn"])
        evs = self.sup.events()
        self.assertEqual(self.drawn_events(), [(1920, 1080), (1280, 720)])
        with open([e for e in evs if e["kind"] == "launch"][-1]["frames"]) as f:
            frames = [int(line.split()[0]) for line in f if line.strip()]
        self.assertEqual(frames, list(range(1, len(frames) + 1)))
        self.assertGreater(len(frames), 5)

    def test_the_last_size_a_game_draws_at_is_written_as_it_ends(self):
        """A change inside the second, and then the game ends: the size
        it last drew at is in events.jsonl before terminated."""
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "drawn_exit")
        m = self.c.mark()
        self.c.call("launch", game=gid)
        self.ended(m)
        kinds = [(e["kind"], e.get("width")) for e in self.sup.events() if e["kind"] in ("drawn", "terminated")]
        self.assertEqual(kinds, [("drawn", 1920), ("drawn", 1280), ("terminated", None)])

    def test_junk_on_the_heartbeat_is_skipped(self):
        """Nor is anything else the game writes there the supervisor's
        trouble: a 32 MiB line, bytes that aren't UTF-8, a frame that isn't
        a number and an "SR" line (at frame 3) are each skipped, not the end
        of the heartbeat's reader, so the frames after them are counted; and
        the long line is never held whole, so the supervisor's memory
        doesn't grow by it (the game's MemoryMax isn't the supervisor's)."""
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "junk")

        def peak():
            with open(f"/proc/{self.sup.proc.pid}/status") as f:
                return next(int(line.split()[1]) << 10 for line in f if line.startswith("VmHWM:"))
        before = peak()
        self.assertEqual(self.launch_and_quit(gid, run_for=1.0)["reason"], "quit")
        evs = self.sup.events()
        with open([e for e in evs if e["kind"] == "launch"][-1]["frames"]) as f:
            frames = [int(line.split()[0]) for line in f if line.strip()]
        self.assertEqual(frames, list(range(1, len(frames) + 1)))
        self.assertGreater(len(frames), 10, "frames after the junk at frame 3")
        self.assertEqual([e["reason"] for e in evs if e["kind"] == "kill"], ["quit"])
        self.assertEqual([e for e in evs if e["kind"].startswith("runner_") and e["kind"] != "runner_info"], [])
        self.assertLess(peak() - before, 16 << 20, "the 32 MiB line wasn't held")

    def test_the_pidfile_and_the_game_pid(self):
        """bwrap's pid, its unit, the game's pid and the jail's first
        process, as reap_stale reads them; gone with the game."""
        gid = self.install("/game.cmx")
        m = self.c.mark()
        r = self.c.call("launch", game=gid)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("game") and time.monotonic() < deadline:
            time.sleep(0.05)
        [pids] = fake_pids(self.root)
        self.assertEqual(self.sup.pidfile(), {"bwrap": r["pid"], "unit": None, "game": pids["game"],
                                              "jail": pids["jail"]})
        self.assertEqual(self.c.call("status")["pid"], r["pid"])
        ev = [e for e in self.sup.events() if e["kind"] == "game_pid"][-1]
        self.assertEqual((ev["pid"], ev["jail_pid"]), (pids["game"], pids["jail"]))
        self.c.call("quit")
        self.ended(m)
        self.assertIsNone(self.sup.pidfile())

    def test_force_quit_takes_the_whole_jail(self):
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "stall_deaf")
        m = self.c.mark()
        r = self.c.call("launch", game=gid)
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="launching"))
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("jail") and time.monotonic() < deadline:
            time.sleep(0.05)
        [pids] = fake_pids(self.root)
        self.assertTrue(self.c.call("force_quit")["ok"])
        self.assertEqual(self.ended(m)["reason"], "force_quit")
        deadline = time.monotonic() + 3
        while any(alive(p) for p in (r["pid"], pids["jail"], pids["game"])) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual([p for p in (r["pid"], pids["jail"], pids["game"]) if alive(p)], [])

    def test_bwrap_killed_alone_takes_its_jail_with_it(self):
        """bwrap gone by itself (killed, as the OOM killer might) leaves its
        jail's first process and the game running, without a supervisor
        that knows them: they go with it."""
        gid = self.install("/game.cmx")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("game") and time.monotonic() < deadline:
            time.sleep(0.05)
        left = self.sup.pidfile()
        os.kill(left["bwrap"], signal.SIGKILL)
        self.assertEqual(self.ended(m)["detail"], "signal SIGKILL")
        deadline = time.monotonic() + 3
        while any(alive(p) for p in (left["jail"], left["game"])) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual([p for p in (left["jail"], left["game"]) if alive(p)], [])

    def test_recently_played_first(self):
        a = self.install("/game.cmx")
        b = self.install("/other.cmx")
        self.launch_and_quit(a, run_for=0.2)
        self.assertEqual([g["id"] for g in self.c.call("library")["games"]], [a, b])
        self.launch_and_quit(b, run_for=0.2)
        self.assertEqual([g["id"] for g in self.c.call("library")["games"]], [b, a])

    def test_a_dev_cart_is_unpacked_and_saves_beside_the_library(self):
        self.dev_cart("probe.cmx")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", cart="probe.cmx")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.6)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        save = os.path.join(self.sup.dirs["saves"], "default", "dev-probe")
        self.assertEqual(self.read(os.path.join(save, "save.bin")), b"fakesave")
        [a] = self.starts()
        with open(os.path.join(self.sup.dirs["carts"], "probe.cmx"), "rb") as archive:
            digest = hashlib.sha256(archive.read()).hexdigest()
        tree = os.path.join(self.root, "dev-trees", ".installed-v1", digest, "root")
        self.assertEqual((a["binds"]["/app"], a["binds"]["/save"]), (tree, save))
        self.assertTrue(os.path.isfile(os.path.join(tree, "bin", "game")))
        self.assertEqual([e["cart"] for e in self.c.events("saved", m)], ["probe.cmx"])
        self.assertEqual(self.c.events("loaded", m)[0]["cart"], "probe.cmx")

    def test_a_dev_cart_thats_a_tree_runs_where_it_is(self):
        put_tree(self.sup.dirs["carts"], "mytree", manifest={**DEFAULT_MANIFEST, "exec": ["bin/game", "--level", "2"]})
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", cart="mytree", args=["--uncapped"])["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        [a] = self.starts()
        self.assertEqual(a["binds"]["/app"], os.path.join(self.sup.dirs["carts"], "mytree"))
        self.assertEqual(a["binds"]["/save"], os.path.join(self.sup.dirs["saves"], "default", "dev-mytree"))
        self.assertEqual(a["cmd"], ["/app/bin/game", "--level", "2", "--uncapped"])
        self.assertFalse(os.path.exists(os.path.join(self.root, "dev-trees", "mytree")))

    def test_dev_carts_that_cant_run_are_refused_before_bwrap(self):
        carts = self.sup.dirs["carts"]
        cases = {
            "newer.cmx": (cart(manifest={**DEFAULT_MANIFEST, "runtime": "couchmix-2"}), "runtime_unsupported"),
            "static.cmx": (cart(program=static_program()), "static_binary"),
            "x86.cmx": (cart(program=x86_program()), "bad_elf"),
            "junk.cmx": (b"not a zip at all", "malformed"),
            "nowhere.cmx": (cart(manifest={**DEFAULT_MANIFEST, "exec": ["bin/nothere"]}), "bad_exec"),
        }
        for name, (data, _) in cases.items():
            self.dev_cart(name, data)
        put_tree(carts, "static-tree", program=static_program())
        put_tree(carts, "x86-tree", program=x86_program())
        put_tree(carts, "nowhere-tree", manifest={**DEFAULT_MANIFEST, "exec": ["bin/nothere"]})
        put_tree(carts, "newer-tree", manifest={**DEFAULT_MANIFEST, "runtime": "couchmix-2"})
        os.makedirs(os.path.join(carts, "no-manifest-tree"))
        # A .cmx's refusal is the validator's when it says what kind of
        # program it is (DEV_REASONS), else "malformed", as the bench knows
        # it; a tree's is the reason itself. A bad exec is in DEV_REASONS or
        # not, as the supervisor has it; the rest are fixed here.
        known = load_supervisor().DEV_REASONS
        for reason in ("runtime_unsupported", "static_binary", "bad_elf"):
            self.assertIn(reason, known)
        cases = {name: (None, reason if reason in known else "malformed") for name, (_, reason) in cases.items()}
        cases.update({"static-tree": (None, "static_binary"), "x86-tree": (None, "bad_elf"),
                      "nowhere-tree": (None, "bad_exec"), "newer-tree": (None, "runtime_unsupported"),
                      "no-manifest-tree": (None, "manifest_damaged")})
        for name, (_, reason) in cases.items():
            m = self.c.mark()
            r = self.c.call("launch", cart=name)
            self.assertEqual((r["ok"], r.get("reason")), (False, reason), (name, r))
            self.assertTrue(r["detail"], r)
            self.assertEqual(self.c.wait_event("rejected", m, 5)["reason"], reason)
        self.assertEqual(self.starts(), [], "bwrap never ran")
        self.assertEqual(self.c.call("status")["state"], "idle")

    def test_a_library_the_console_lacks_is_unplayable_not_a_failure(self):
        gid = self.install("/game.cmx")
        self.write_save(gid)
        set_fake_mode(self.root, "missing_library")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        term = self.ended(m)
        self.assertEqual((term["reason"], term["detail"]),
                         ("missing_library", "the console doesn't have libfoo.so.1, which the game needs"))
        self.assertEqual(self.c.events("loaded", m), [])
        g = self.game(gid)
        self.assertEqual((g["state"], g["unplayable"]["reason"], g["unplayable"]["source"]),
                         ("unplayable", "missing_library", "runner"))
        self.assertEqual(g["unplayable"]["detail"], term["detail"])
        self.assertEqual(g["failures"], 0)
        self.assertEqual(self.read(self.save_file(gid)), b"precious progress")
        r = self.c.call("launch", game=gid)
        self.assertEqual((r["ok"], r["reason"]), (False, "unplayable"))
        # Uninstalling clears it: a new download may bring a different cart.
        self.c.call("uninstall", id=gid)
        self.assertEqual(self.game(gid)["unplayable"], None)

    def test_a_dev_cart_that_lacks_a_library_is_never_a_failure(self):
        # No record to make unplayable: refused each time, never counted
        # (as the old runner's refusals of a dev cart weren't).
        self.dev_cart()
        set_fake_mode(self.root, "missing_library")
        for _ in range(4):
            m = self.c.mark()
            r = self.c.call("launch", cart="probe.cmx")
            self.assertTrue(r["ok"], r)
            self.assertEqual(self.ended(m)["reason"], "missing_library")
        self.assertEqual(self.c.call("list")["failures"], {})

    def test_a_jail_that_couldnt_be_built(self):
        """bwrap's own failure, before any game: jail_failed, from its line
        in the run log. The console's trouble, not the cart's: it isn't
        made unplayable, nor counted towards repeated failures, however
        many times it happens."""
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "jail_failed")
        for _ in range(4):  # one more than --max-failures
            m = self.c.mark()
            self.assertTrue(self.c.call("launch", game=gid)["ok"])
            term = self.ended(m)
            self.assertEqual((term["reason"], term["detail"]),
                             ("jail_failed", "the jail couldn't be set up: Creating new namespace failed: "
                                             "Operation not permitted"))
        g = self.game(gid)
        self.assertEqual((g["state"], g["unplayable"], g["last_run"]["reason"]), ("installed", None, "jail_failed"))
        self.assertEqual(g["failures"], 0)
        self.assertEqual([e["consecutive_failures"] for e in self.sup.events() if e["kind"] == "terminated"],
                         [0] * 4)
        set_fake_mode(self.root, "run")
        self.assertEqual(self.launch_and_quit(gid, 0.2)["reason"], "quit")

    def test_the_loaders_line_after_the_first_frame_is_a_crash(self):
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "crash_after_log")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        term = self.ended(m)
        self.assertEqual((term["reason"], term["detail"]), ("crashed", "exit code 127"))
        self.assertEqual(self.game(gid)["state"], "installed")

    def test_a_crash_is_its_signal_and_counts(self):
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "crash")
        for _ in range(3):
            m = self.c.mark()
            self.c.call("launch", game=gid)
            term = self.ended(m)
            self.assertEqual((term["reason"], term["detail"]), ("crashed", "signal SIGSEGV"))
        self.assertEqual([e["rc"] for e in self.sup.events() if e["kind"] == "terminated"], [128 + 11] * 3)
        r = self.c.call("launch", game=gid)
        self.assertEqual(r["reason"], "repeated_failures")
        self.c.call("reset_failures", game=gid)
        set_fake_mode(self.root, "run")
        self.assertEqual(self.launch_and_quit(gid, 0.2)["reason"], "quit")

    def test_a_game_that_exits_on_its_own(self):
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "exit_early")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        term = self.ended(m)
        self.assertEqual((term["reason"], term["detail"]), ("exited", None))
        self.assertEqual(self.game(gid)["failures"], 0)

    def test_saves_past_the_manifests_space_end_the_game(self):
        self.srv.put("/small.cmx", cart(manifest={**DEFAULT_MANIFEST, "save": {"max_bytes": 64 * 1024}}))
        gid = self.install("/small.cmx")
        set_fake_mode(self.root, "big_save")  # one byte past it, at frame 10
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        term = self.ended(m)
        self.assertEqual((term["reason"], term["detail"]),
                         ("save_too_large", "its saves take 64.0 KiB, more than the 64.0 KiB its manifest asks for"))
        [a] = self.starts()
        self.assertEqual(a["env"]["COUCHMIX_SAVE_MAX"], str(64 * 1024))
        kill = [e for e in self.sup.events() if e["kind"] == "kill"][-1]
        self.assertEqual((kill["reason"], kill["sig"]), ("save_too_large", "SIGKILL"))
        # Uncommitted over-quota bursts are cleaned up so a cart cannot leave
        # files past save.max_bytes on disk.
        self.assertFalse(os.path.exists(os.path.join(self.sup.save_path(gid), "huge.bin")))
        g = self.game(gid)
        self.assertEqual((g["state"], g["unplayable"], g["last_run"]["reason"]), ("installed", None, "save_too_large"))
        self.assertEqual(g["failures"], 1, "the game's doing: it counts")

    def test_more_save_files_than_the_cap_end_it_too(self):
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "many_saves")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        term = self.ended(m, timeout=30)
        self.assertEqual((term["reason"], term["detail"]),
                         ("save_too_large", "its saves are over 10000 files and directories"))

    def test_launch_checks_the_tree(self):
        """Cheap, under the lock: the tree is there with its manifest and
        its program, and installed.json says it's the record's install."""
        for damage in ("program", "manifest", "installed.json"):
            gid = self.install("/game.cmx")
            tree = self.sup.cart_path(gid)
            os.remove({"program": os.path.join(tree, "bin", "game"), "manifest": os.path.join(tree, "manifest.json"),
                       "installed.json": os.path.join(self.sup.dirs["library"], gid, "installed.json")}[damage])
            r = self.c.call("launch", game=gid)
            self.assertEqual((r["ok"], r["reason"]), (False, "cart_changed"), damage)
            self.assertFalse(os.path.exists(tree), damage)
            g = self.game(gid)
            self.assertEqual((g["state"], g["error"]["reason"]), ("failed", "cart_changed"), damage)
            self.assertTrue(self.c.call("remove", id=gid)["ok"])
        # And with the tree gone altogether, it's not installed.
        gid = self.install("/game.cmx")
        shutil.rmtree(self.sup.cart_path(gid))
        r = self.c.call("launch", game=gid)
        self.assertEqual((r["ok"], r["reason"]), (False, "not_installed"))
        self.assertEqual(self.game(gid)["state"], "not_installed")
        self.assertEqual(self.starts(), [])

    def test_cant_uninstall_or_clear_a_running_game(self):
        gid = self.install("/game.cmx")
        m = self.c.mark()
        self.c.call("launch", game=gid)
        self.c.wait_event("state", m, 20, state="running")
        for cmd in ("uninstall", "remove", "clear_save"):
            r = self.c.call(cmd, id=gid)
            self.assertEqual((r["ok"], r["error"]), (False, "running"), cmd)
        self.c.call("quit")
        self.c.wait_event("state", m, 15, state="idle")
        self.assertTrue(self.c.call("uninstall", id=gid)["ok"])


class SaveSync(Base):
    """Saves made durable by the supervisor (the old runner fsynced them on
    a thread of its own; SDL games and Defold's sys.save don't): a save
    that settles is fsynced file by file, then its directories, on a
    thread beside the save watcher's (sync_loop), never the game's, the
    loop's or the watcher's; one written as the game quits is synced before
    terminated says it's over, but no longer than --save-sync-wait, which
    here is past both --quit-grace and the heartbeat's deadline: a game
    that has gone is left alone while it waits. COUCHMIX_TEST_FSYNC_LOG
    says what was synced, and COUCHMIX_TEST_FSYNC_GATE holds every fsync,
    as a card behind a big writeback does."""
    extra = ("--save-sync-wait", "3", "--quit-grace", "1.0", "--heartbeat-deadline", "1.0", "--warmup", "0")

    def sup_env(self):
        self.gate = os.path.join(self.root, "fsync-gate")
        self.fsync_log = os.path.join(self.root, "fsync.jsonl")
        self.eio = os.path.join(self.root, "fsync-eio")
        return {"COUCHMIX_TEST_FSYNC_GATE": self.gate, "COUCHMIX_TEST_FSYNC_LOG": self.fsync_log,
                "COUCHMIX_TEST_FSYNC_EIO": self.eio}

    def tearDown(self):
        if os.path.exists(self.gate):
            os.remove(self.gate)
        super().tearDown()

    def synced(self):
        try:
            with open(self.fsync_log) as f:
                return [json.loads(line) for line in f]
        except FileNotFoundError:
            return []

    def wait_kind(self, kind, timeout=10, **match):
        deadline = time.monotonic() + timeout
        while True:
            found = [e for e in self.sup.events() if e["kind"] == kind
                     and all(e.get(k) == v for k, v in match.items())]
            if found or time.monotonic() > deadline:
                return found
            time.sleep(0.05)

    def kills(self):
        return [(e["reason"], e["sig"]) for e in self.sup.events() if e["kind"] == "kill"]

    def frame_now(self, gid):
        with open(os.path.join(self.sup.dirs["results"], "runs", f"000001-{gid}.frames")) as f:
            return int(f.read().split()[-2])

    def test_a_settled_save_is_synced_file_then_directories(self):
        gid = self.install("/game.cmx")
        save_dir = self.sup.save_path(gid)
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("saved", m, 20), self.sup.output())
        [ev] = self.wait_kind("save_synced", game=gid)
        self.assertEqual((ev["files"], ev["dirs"]), (1, 2), ev)
        paths = [e["path"] for e in self.synced()]
        # The file, then its directory (the rename), then the profile's (the
        # save directory's own name, made at the launch).
        want = [os.path.join(save_dir, "save.bin"), save_dir, os.path.dirname(save_dir)]
        self.assertEqual([p for p in paths if p in want], want, paths)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        # Nothing new as it quit: nothing more synced.
        self.assertEqual(len(self.wait_kind("save_synced", 0.5, game=gid)), 1)

    def test_a_save_written_as_it_quits_is_synced_before_terminated(self):
        set_fake_mode(self.root, "save_on_quit")
        gid = self.install("/game.cmx")
        save = os.path.join(self.sup.save_path(gid), "save.bin")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.5)
        self.assertEqual(self.wait_kind("save_synced", 0.3, game=gid), [], "it saves only as it quits")
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        evs = self.sup.events()
        [synced] = [e for e in evs if e["kind"] == "save_synced"]
        [term] = [e for e in evs if e["kind"] == "terminated"]
        self.assertLess(synced["t"], term["t"])
        self.assertIn(save, [e["path"] for e in self.synced() if e["t"] <= term["t"]])
        self.assertEqual(self.read(save), b"quitsave")

    def test_a_stalled_sync_holds_neither_the_game_nor_the_console(self):
        gid = self.install("/game.cmx")
        open(self.gate, "w").close()
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("saved", m, 20), self.sup.output())
        time.sleep(0.3)
        # The sync waits for the card; the game plays on, pauses and
        # resumes, and the commands are answered at once.
        before = self.frame_now(gid)
        took = []
        for cmd in ("status", "home", "status", "resume", "status"):
            t = time.monotonic()
            self.assertTrue(self.c.call(cmd, timeout=5)["ok"], cmd)
            took.append(time.monotonic() - t)
            time.sleep(0.4)
        time.sleep(0.5)
        self.assertGreater(self.frame_now(gid), before + 30, "frames went on while the sync waited")
        self.assertLess(max(took), 0.5, took)
        self.assertEqual(self.wait_kind("save_synced", 0, game=gid), [])
        self.assertEqual([e["kind"] for e in self.sup.events() if e["kind"] in ("runner_suspended", "runner_resumed")],
                         ["runner_suspended", "runner_resumed"])
        # The quit: terminated waits for the sync, up to --save-sync-wait.
        # The game went at once; the wait outlasts --quit-grace, and it's
        # still a quit: no SIGKILL, no quit_timeout, nothing counted. The
        # quit's within_s has the wait in it (couchmix-system's power-off
        # waits that long for terminated).
        r = self.c.call("quit")
        self.assertTrue(30.0 + 3.0 - 0.5 <= r["within_s"] <= 30.0 + 3.0, r)  # a load it may yet start, and the wait
        self.assertEqual(self.ended(m, timeout=15)["reason"], "quit")
        evs = self.sup.events()
        [term] = [e for e in evs if e["kind"] == "terminated"]
        self.assertEqual((term["reason"], term["consecutive_failures"]), ("quit", 0), term)
        self.assertEqual(self.kills(), [("quit", "SIGTERM")])
        [kill] = [e for e in evs if e["kind"] == "kill"]
        self.assertLessEqual(term["t"] - kill["t"], r["within_s"])
        [late] = [e for e in evs if e["kind"] == "save_sync_late"]
        self.assertAlmostEqual(late["waited"], 3, delta=0.3)
        os.remove(self.gate)
        [ev] = self.wait_kind("save_synced", 5, game=gid)
        self.assertEqual(ev["files"], 1)
        self.assertGreater(ev["s"], 3)

    def test_a_sync_the_card_fails_is_said_and_done_again(self):
        """An fsync that fails (EIO, a failing card) is save_sync_failed,
        not lost; what it covered is synced again at the next sync, here
        the last, as the game quits."""
        gid = self.install("/game.cmx")
        with open(self.eio, "w") as f:
            f.write(self.sup.save_path(gid))
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        [failed] = self.wait_kind("save_sync_failed", 20, game=gid)
        self.assertIn("Input/output error", failed["error"])
        self.assertEqual(self.wait_kind("save_synced", 0, game=gid), [])
        os.remove(self.eio)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        [ev] = self.wait_kind("save_synced", 2, game=gid)
        self.assertEqual(ev["files"], 1)

    def test_a_game_that_quits_itself_while_its_sync_waits(self):
        """Its own Quit (exit_early, at frame 12, after its save at frame
        5) while that save's sync waits for the card: it's still the
        console's game until the sync is done or --save-sync-wait is up,
        but gone. Past the heartbeat's deadline it isn't a hang; Home
        doesn't pause it; a Close game changes nothing; no signal goes to
        its reaped pids. It exited, and it isn't a failure."""
        set_fake_mode(self.root, "exit_early")
        gid = self.install("/game.cmx")
        open(self.gate, "w").close()
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("saved", m, 20), self.sup.output())
        deadline = time.monotonic() + 10
        while not fake_pids(self.root) and time.monotonic() < deadline:
            time.sleep(0.02)
        [pids] = fake_pids(self.root)
        while time.monotonic() < deadline:
            try:
                os.kill(pids["jail"], 0)
            except ProcessLookupError:
                break  # the jail has gone: bwrap's exit is moments away
            time.sleep(0.02)
        time.sleep(1.5)  # past --heartbeat-deadline, inside --save-sync-wait
        self.assertEqual([e["kind"] for e in self.sup.events() if e["kind"] in ("kill", "terminated")], [])
        r = self.c.call("home")
        self.assertEqual((r["ok"], r.get("error")), (False, "the game has ended"), r)
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(m, timeout=10)["reason"], "exited")
        [term] = [e for e in self.sup.events() if e["kind"] == "terminated"]
        self.assertEqual((term["reason"], term["rc"], term["consecutive_failures"]), ("exited", 0, 0), term)
        self.assertEqual(self.kills(), [])
        self.assertEqual([e["kind"] for e in self.sup.events() if e["kind"] in ("pause", "save_sync_late")],
                         ["save_sync_late"])
        self.assertEqual(self.game(gid)["failures"], 0)


    def test_the_save_cap_holds_while_a_sync_waits(self):
        """The watcher goes on looking while a sync waits for the card: a
        save past the manifest's space, written while the first save's sync
        is stuck, still ends the game at once."""
        set_fake_mode(self.root, "big_save_late")
        gid = self.install("/game.cmx")
        open(self.gate, "w").close()
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("saved", m, 20), self.sup.output())
        term = self.ended(m, timeout=10)
        self.assertEqual(term["reason"], "save_too_large", term)
        self.assertEqual(self.wait_kind("save_synced", 0, game=gid), [], "the first save's sync is still stuck")
        os.remove(self.gate)
        self.assertEqual(len(self.wait_kind("save_synced", 5, game=gid)), 1)


class Pause(Base):
    """Home and Resume (milestone 021): coop writes S and R to the shim's
    control pipe, and the paused game shows life with P lines; sigstop
    stops bwrap's whole process group, the jail in it."""
    extra = ("--heartbeat-deadline", "1.0", "--warmup", "0")

    def running(self):
        gid = self.install("/game.cmx")
        m = self.c.mark()
        r = self.c.call("launch", game=gid)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.3)
        return m, r["pid"]

    def test_coop_pauses_through_the_control_pipe(self):
        m, _ = self.running()
        self.assertTrue(self.c.call("home")["ok"])
        time.sleep(2.5)  # past the heartbeat deadline: the P lines are life
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "paused")
        evs = self.sup.events()
        sus = [e for e in evs if e["kind"] == "runner_suspended"]
        self.assertEqual(len(sus), 1, evs)
        frames = os.path.join(self.sup.dirs["results"], "runs", f"000001-{self.c.call('status')['game']}.frames")
        with open(frames) as f:
            last = int(f.read().split()[-2])
        self.assertEqual(sus[0]["frame"], last, "it stopped at the frame it was on")
        self.assertTrue(self.c.call("resume")["ok"])
        deadline = time.monotonic() + 3
        while not [e for e in self.sup.events() if e["kind"] == "runner_resumed"] and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual([e["frame"] for e in self.sup.events() if e["kind"] == "runner_resumed"], [last])
        time.sleep(0.5)
        with open(frames) as f:
            self.assertGreater(int(f.read().split()[-2]), last, "frames again")
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")

    def test_sigstop_stops_the_jail(self):
        self.assertTrue(self.c.call("set_pause_mode", mode="sigstop")["ok"])
        m, bwrap = self.running()
        [pids] = fake_pids(self.root)
        everyone = (bwrap, pids["jail"], pids["game"])
        self.assertTrue(self.c.call("home")["ok"])
        time.sleep(0.3)
        self.assertEqual([proc_state(p) for p in everyone], ["T"] * 3)
        time.sleep(1.5)  # past the heartbeat deadline: stopped isn't hung
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(0.3)
        self.assertNotIn("T", [proc_state(p) for p in everyone])
        self.assertEqual([e for e in self.sup.events() if e["kind"] == "runner_suspended"], [])
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")

    def test_quit_from_a_sigstop_pause(self):
        self.assertTrue(self.c.call("set_pause_mode", mode="sigstop")["ok"])
        m, _ = self.running()
        self.assertTrue(self.c.call("home")["ok"])
        time.sleep(0.3)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        self.assertEqual([(k["reason"], k["sig"]) for k in self.sup.events() if k["kind"] == "kill"],
                         [("quit", "SIGTERM")])

    def test_a_slow_notice_frame_past_fallback_triggers_sigstop_not_hang(self):
        # slow_notice takes 1.8 s before sending S, past --coop-pause-fallback
        # (0.3 s): Home escalates to SIGSTOP instead of killing the game.
        set_fake_mode(self.root, "slow_notice")
        m, bwrap = self.running()
        [pids] = fake_pids(self.root)
        everyone = (bwrap, pids["jail"], pids["game"])
        self.assertTrue(self.c.call("home")["ok"])
        deadline = time.monotonic() + 3
        while not [e for e in self.sup.events() if e["kind"] == "pause_fallback"] and time.monotonic() < deadline:
            time.sleep(0.05)
        fb = [e for e in self.sup.events() if e["kind"] == "pause_fallback"]
        self.assertEqual(len(fb), 1, self.sup.events())
        self.assertEqual(fb[0]["mode"], "sigstop")
        if os.path.isdir("/proc"):
            self.assertEqual([proc_state(p) for p in everyone], ["T"] * 3)
        time.sleep(1.5)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual([e for e in self.sup.events() if e["kind"] == "kill"], [])
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(0.5)
        if os.path.isdir("/proc"):
            self.assertNotIn("T", [proc_state(p) for p in everyone])
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")


class PauseNotice(Base):
    """A coop pause whose notice frame finishes within --coop-pause-fallback
    stays cooperative (no SIGSTOP fallback), and once stopped a paused game is
    never killed for silence on its heartbeat fd."""
    extra = ("--heartbeat-deadline", "1.0", "--coop-pause-fallback", "2.5")

    def paused(self, mode):
        set_fake_mode(self.root, mode)
        gid = self.install("/game.cmx")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.3)
        self.assertTrue(self.c.call("home")["ok"])
        return m

    def kind(self, kind):
        return [e for e in self.sup.events() if e["kind"] == kind]

    def test_a_slow_notice_frame_within_fallback_stays_coop(self):
        m = self.paused("slow_notice")
        deadline = time.monotonic() + 5
        while not self.kind("runner_suspended") and not self.kind("kill") and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.kind("kill"), [], "killed in its notice frame")
        self.assertEqual(self.kind("pause_fallback"), [], "fell back to SIGSTOP before deadline")
        [sus] = self.kind("runner_suspended")
        [pause] = self.kind("pause")
        self.assertGreater(sus["t"] - pause["t"], 1.7, "the notice frame outlasted the heartbeat's deadline")
        time.sleep(1.5)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "paused")
        self.assertEqual(self.kind("kill"), [])
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(0.5)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")

    def test_once_stopped_silence_while_paused_is_not_a_hang(self):
        # Its S, then nothing (and stuck_paused ignores Q/SIGTERM too):
        # cooperatively suspended, so no SIGSTOP fallback and no runtime/paused
        # hang kill, and Close game escalates to quit_timeout.
        m = self.paused("stuck_paused")
        deadline = time.monotonic() + 3
        while not self.kind("runner_suspended") and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(len(self.kind("runner_suspended")), 1)
        time.sleep(2.5)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "paused")
        self.assertEqual(self.kind("kill"), [])
        self.assertEqual(self.kind("pause_fallback"), [])
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit_timeout")


class CoopPauseFallback(Base):
    """End-to-end verification of console-style Home + SIGSTOP fallback on a
    frozen game in --pause coop mode."""
    extra = ("--heartbeat-deadline", "0.8", "--coop-pause-fallback", "0.25", "--quit-grace", "0.8")

    def launch_mode(self, mode):
        set_fake_mode(self.root, mode)
        gid = self.install("/game.cmx")
        m = self.c.mark()
        r = self.c.call("launch", game=gid)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        return m, gid, r["pid"]

    def test_frozen_running_game_is_not_killed_and_home_resume_quit_work_via_sigstop_fallback(self):
        # (a) Running game silent for >2s (spin stops presenting after 30 frames ~0.5s) is NOT killed.
        m, gid, bwrap = self.launch_mode("spin")
        time.sleep(2.8)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "running")
        self.assertEqual([e for e in self.sup.events() if e["kind"] == "kill"], [])

        # (b) Pressing home() on the frozen game in coop mode triggers SIGSTOP after --coop-pause-fallback.
        [pids] = fake_pids(self.root)
        everyone = (bwrap, pids["jail"], pids["game"])
        self.assertTrue(self.c.call("home")["ok"])
        deadline = time.monotonic() + 3
        while not [e for e in self.sup.events() if e["kind"] == "pause_fallback"] and time.monotonic() < deadline:
            time.sleep(0.05)
        fb = [e for e in self.sup.events() if e["kind"] == "pause_fallback"]
        self.assertEqual(len(fb), 1, self.sup.events())
        self.assertEqual(fb[0]["mode"], "sigstop")
        self.assertGreaterEqual(fb[0]["waited"], 0.25)
        if os.path.isdir("/proc"):
            self.assertEqual([proc_state(p) for p in everyone], ["T"] * 3)

        # (c) resume() after sigstop_fallback sends SIGCONT and resumes execution.
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(0.2)
        self.assertEqual(self.c.call("status")["state"], "running")
        if os.path.isdir("/proc"):
            self.assertNotIn("T", [proc_state(p) for p in everyone])

        # (d) Home again -> sigstop_fallback -> quit() on frozen game escalates cleanly to quit_timeout (SIGKILL).
        self.assertTrue(self.c.call("home")["ok"])
        deadline = time.monotonic() + 3
        while len([e for e in self.sup.events() if e["kind"] == "pause_fallback"]) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(len([e for e in self.sup.events() if e["kind"] == "pause_fallback"]), 2)
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.ended(m)
        self.assertEqual(term["reason"], "quit_timeout", term)
        kills = [e for e in self.sup.events() if e["kind"] == "kill"]
        self.assertEqual([(k["reason"], k["sig"]) for k in kills],
                         [("quit", "SIGTERM"), ("quit_timeout", "SIGKILL")])

    def test_responsive_coop_game_does_not_trigger_sigstop_fallback(self):
        # (e) Responsive coop game sends S before --coop-pause-fallback and never gets SIGSTOP.
        m, _, bwrap = self.launch_mode("normal")
        time.sleep(0.2)
        [pids] = fake_pids(self.root)
        everyone = (bwrap, pids["jail"], pids["game"])
        self.assertTrue(self.c.call("home")["ok"])
        time.sleep(0.6)  # > 2x --coop-pause-fallback
        self.assertEqual([e for e in self.sup.events() if e["kind"] == "pause_fallback"], [])
        self.assertEqual(len([e for e in self.sup.events() if e["kind"] == "runner_suspended"]), 1)
        if os.path.isdir("/proc"):
            self.assertNotIn("T", [proc_state(p) for p in everyone])
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(0.2)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")


class CloseFirst(Base):
    """A quit for a game with no SIGTERM handler (milestone 021: GLFW has
    none, so Defold's engine dies of SIGTERM unsaved): its window is closed
    instead, through wlrctl (the kit's, which tells the fake game), then
    the Q goes, and it saves and goes as on any close. It has the whole
    --quit-grace (the console's 3 s here), and SIGKILL after is still a
    quit. A game that handles SIGTERM, as SDL's does, gets it as before,
    and so does one with no window yet, or whose close wlrctl can't send."""
    extra = ("--focus", "wlrctl", "--quit-grace", "3", "--heartbeat-deadline", "1.0", "--warmup", "0")

    def sup_env(self):
        return {"PATH": fake_wlrctl(self.root) + os.pathsep + os.environ.get("PATH", "")}

    def kills(self):
        return [e for e in self.sup.events() if e["kind"] == "kill"]

    def closes(self):
        return [e["ok"] for e in self.sup.events() if e["kind"] == "close"]

    def q_came(self):
        """What the fake game saw as the Q came: its window "closed", or
        still "open"; None if it was gone before it read the Q."""
        try:
            with open(os.path.join(self.root, "fake-q")) as f:
                return f.read()
        except FileNotFoundError:
            return None

    def running(self, mode):
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, mode)
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.3)
        return gid, m

    def test_its_window_is_closed_and_it_saves(self):
        gid, m = self.running("glfw")
        t = time.monotonic()
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(m)["reason"], "quit")
        self.assertEqual(self.read(self.save_file(gid)), b"closesave")
        kills = self.kills()
        self.assertEqual([(k["reason"], k["sig"]) for k in kills], [("quit", "close")])
        self.assertLess(kills[0]["t"] - t, 0.5)
        self.assertEqual(self.closes(), [True])
        self.assertIn("toplevel close app_id:couchmix-game", fake_wlrctl_calls(self.root))
        self.assertIn(self.q_came(), ("closed", None))
        time.sleep(1.0)
        self.assertEqual(len(self.kills()), 1)
        g = self.game(gid)
        self.assertEqual((g["failures"], g["last_run"]["reason"]), (0, "quit"))

    def test_a_slow_save_has_the_whole_quit_grace(self):
        """2.4 s to save after its close: past what --close-grace was (2 s,
        then a SIGTERM that killed it mid-save), within --quit-grace."""
        gid, m = self.running("glfw_slow")
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.ended(m)
        self.assertEqual((term["reason"], term["detail"]), ("quit", None))
        self.assertEqual(self.read(self.save_file(gid)), b"closesave")
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("quit", "close")])

    def test_one_that_takes_no_notice_is_killed_at_the_quit_grace_as_a_quit(self):
        gid, m = self.running("glfw_deaf")
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.ended(m)
        self.assertEqual((term["reason"], term["detail"]), ("quit", "did not close within 3.0s"))
        kills = self.kills()
        self.assertEqual([(k["reason"], k["sig"]) for k in kills], [("quit", "close"), ("quit", "SIGKILL")])
        self.assertEqual(kills[1]["detail"], "did not close within 3.0s")
        self.assertIn("threads", kills[1])  # where it was, as for any kill of a game that's stuck
        self.assertGreater(kills[1]["t"] - kills[0]["t"], 2.9)
        self.assertLess(kills[1]["t"] - kills[0]["t"], 3.6)
        self.assertFalse(os.path.exists(self.save_file(gid)), "it took no notice")
        self.assertEqual(self.game(gid)["failures"], 0)

    def test_a_load_puts_the_kill_off(self):
        """Closed as a 5 s load starts, which it sees once the load is done,
        past --quit-grace: the load's moving bytes put the SIGKILL off, as
        for a SIGTERMed game (quit_by)."""
        gid, m = self.running("glfw_load")
        deadline = time.monotonic() + 5
        while not [e for e in self.sup.events() if e["kind"] == "loading"] and time.monotonic() < deadline:
            time.sleep(0.05)
        t = time.monotonic()
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.ended(m, 15)
        self.assertGreater(time.monotonic() - t, 3.5)
        self.assertEqual((term["reason"], term["detail"]), ("quit", None))
        self.assertEqual(self.read(self.save_file(gid)), b"closesave")
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("quit", "close")])

    def test_a_wlrctl_that_hangs_is_given_up_for_sigterm(self):
        """No answer from wlrctl in a second: the close didn't go, and the
        game gets SIGTERM, with the Q, as before."""
        gid, m = self.running("glfw")
        open(os.path.join(self.root, "fake-wlrctl-hang"), "w").close()
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(m)["reason"], "quit")
        closes = [e for e in self.sup.events() if e["kind"] == "close"]
        self.assertEqual([c["ok"] for c in closes], [False])
        self.assertTrue(1.0 <= closes[0]["took"] < 1.5, closes[0])
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("quit", "SIGTERM")])
        self.assertFalse(os.path.exists(self.save_file(gid)), "SIGTERM killed it")

    def test_a_game_that_handles_sigterm_gets_it_as_before(self):
        gid, m = self.running("save_on_quit")
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(m)["reason"], "quit")
        self.assertEqual(self.read(self.save_file(gid)), b"quitsave")
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("quit", "SIGTERM")])
        self.assertEqual(self.closes(), [])
        self.assertEqual([c for c in fake_wlrctl_calls(self.root) if "close" in c], [])

    def test_one_with_no_window_yet_gets_sigterm_at_once(self):
        """A cancel before the first frame: nothing to close (wlrctl finds
        no window), so SIGTERM, which kills it at once, as before."""
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "stall")  # no SIGTERM handler, and no frame
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="launching"))
        time.sleep(0.5)
        t = time.monotonic()
        self.assertTrue(self.c.call("quit").get("cancelled"))
        self.assertEqual(self.ended(m)["reason"], "cancelled")
        self.assertLess(time.monotonic() - t, 0.7)
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("cancelled", "SIGTERM")])
        self.assertEqual(self.closes(), [False])

    def test_a_paused_one_lets_go_and_closes(self):
        gid, m = self.running("glfw")
        self.assertTrue(self.c.call("home")["ok"])
        time.sleep(0.5)
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(m)["reason"], "quit")
        self.assertEqual(self.read(self.save_file(gid)), b"closesave")
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("quit", "close")])
        self.assertEqual(self.q_came(), "closed", "the Q, which lets it go, after the close")

    def test_from_a_sigstop_pause_too(self):
        self.assertTrue(self.c.call("set_pause_mode", mode="sigstop")["ok"])
        gid, m = self.running("glfw")
        self.assertTrue(self.c.call("home")["ok"])
        time.sleep(0.5)
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(m)["reason"], "quit")
        self.assertEqual(self.read(self.save_file(gid)), b"closesave")
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("quit", "close")])

    def test_a_restart_closes_it_and_plays_on(self):
        gid, _ = self.running("glfw")
        m = self.c.mark()
        self.assertTrue(self.c.call("restart")["ok"])
        term = self.c.wait_event("terminated", m, 15)
        self.assertEqual((term["reason"], term["restart"]), ("quit", True))
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.assertEqual(self.read(self.save_file(gid)), b"closesave")
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("quit", "close")])
        m = self.c.mark()
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")

    def test_a_second_quit_leaves_a_closing_game_to_save(self):
        """Close game, then another quit while the game, its window already
        down, still saves (the power button, the dev tool): wlrctl would
        find no window, and the SIGTERM after it kill the game mid-save.
        It's closing already; the second quit leaves it to."""
        gid, m = self.running("glfw_gone")
        self.assertTrue(self.c.call("quit")["ok"])
        time.sleep(0.5)  # closed, and its window gone
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.ended(m)
        self.assertEqual((term["reason"], term["detail"]), ("quit", None))
        self.assertEqual(self.read(self.save_file(gid)), b"closesave")
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("quit", "close"), ("quit", "close")])
        self.assertEqual(self.closes(), [True])
        self.assertEqual(self.game(gid)["failures"], 0)

    def test_a_quit_during_a_restarts_close_leaves_it_to_save(self):
        """B on a restart's starting screen while the old game saves with
        its window down: a quit, which wins over the restart, and the save
        is made."""
        gid, m = self.running("glfw_gone")
        self.assertTrue(self.c.call("restart")["ok"])
        time.sleep(0.5)
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.ended(m)
        self.assertEqual((term["reason"], term["detail"], term["restart"]), ("quit", None, False))
        self.assertEqual(self.read(self.save_file(gid)), b"closesave")
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("quit", "close"), ("quit", "close")])
        self.assertEqual(self.closes(), [True])


class LaunchDeadline(Base):
    """A game that never finishes starting is killed at --launch-deadline,
    and that counts as a failure."""
    extra = ("--launch-deadline", "1.5")

    def stalled_launch(self, gid):
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        return self.ended(m)

    def test_no_frame_by_the_deadline(self):
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "stall")
        term = self.stalled_launch(gid)
        self.assertEqual((term["reason"], term["detail"]), ("launch_timeout", "no frame within 1.5s"))
        evs = self.sup.events()
        launch = [e for e in evs if e["kind"] == "launch"][-1]
        kill = [e for e in evs if e["kind"] == "kill"][-1]
        self.assertEqual((kill["reason"], kill["sig"]), ("launch_timeout", "SIGKILL"))
        # It was waiting, not spinning: the game's main thread asleep.
        main = kill["threads"]["main"]
        self.assertEqual(main["state"], "S", kill)
        self.assertNotEqual(main["wchan"], "0", kill)
        self.assertEqual(kill["threads"]["running"], [], kill)
        # Not before the deadline, and soon after it: the watchdog looks
        # every 50 ms.
        self.assertGreaterEqual(kill["t"] - launch["t"], 1.5)
        self.assertLess(kill["t"] - launch["t"], 2.5)
        self.assertEqual([e for e in evs if e["kind"] == "first_frame"], [])
        self.assertEqual(self.c.events("state", 0, state="running"), [])
        g = self.game(gid)
        self.assertEqual(g["last_run"]["reason"], "launch_timeout")
        self.assertEqual((g["state"], g["failures"]), ("installed", 1))

    def test_three_in_a_row_block_it(self):
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "stall")
        for _ in range(3):
            self.assertEqual(self.stalled_launch(gid)["reason"], "launch_timeout")
        r = self.c.call("launch", game=gid)
        self.assertEqual((r["ok"], r["reason"]), (False, "repeated_failures"))

    def test_a_slow_start_inside_the_deadline_is_fine(self):
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "slow_start")  # its first frame after 1 s
        self.assertEqual(self.launch_and_quit(gid, run_for=2.0)["reason"], "quit")
        first = [e for e in self.sup.events() if e["kind"] == "first_frame"][-1]
        self.assertGreater(first["launch_s"], 1.0)
        self.assertEqual(self.game(gid)["failures"], 0)


class FailureCount(Base):
    """The repeated-failure count is on disk (milestone 011): a library
    game's in its record, a dev cart's in <results>/dev-failures.json. A
    restart between failures keeps the block, a launch that works clears
    it as Play anyway does, and a launch the supervisor didn't see the end
    of counts."""
    extra = ("--launch-deadline", "1.5", "--launched-after", "1.0")

    def restart(self, meanwhile=None):
        # What the loop has queued is on disk first, as it is moments after
        # any failure: the count goes through the store's writer like every
        # record. Then SIGKILL, and a new supervisor.
        self.assertTrue(self.c.call("sync")["ok"])
        self.sup.kill()
        if meanwhile:
            meanwhile()
        self.c = self.sup.start()

    def failed_launch(self, **launch):
        m = self.c.mark()
        r = self.c.call("launch", **launch)
        self.assertTrue(r["ok"], r)
        return self.ended(m)

    def dev_state(self):
        try:
            with open(os.path.join(self.sup.dirs["results"], "dev-failures.json")) as f:
                return json.load(f)
        except FileNotFoundError:
            return {}

    def test_a_restart_between_failures_keeps_the_block(self):
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "crash")
        for n in (1, 2, 3):
            self.assertEqual(self.failed_launch(game=gid)["reason"], "crashed")
            self.restart()
            self.assertEqual(self.game(gid)["failures"], n)
            self.assertEqual(self.sup.record(gid)["failures"], n)
        r = self.c.call("launch", game=gid)
        self.assertEqual((r["ok"], r.get("reason")), (False, "repeated_failures"))

    def test_a_dev_carts_count_survives_a_restart_too(self):
        cart = self.dev_cart()
        set_fake_mode(self.root, "crash")
        for n in (1, 2, 3):
            self.assertEqual(self.failed_launch(cart=cart)["reason"], "crashed")
            self.restart()
            self.assertEqual(self.c.call("list")["failures"], {cart: n})
        self.assertEqual(self.dev_state(), {cart: {"failures": 3, "launch_pending": False,
                                                   "build": self.build(cart)}})
        r = self.c.call("launch", cart=cart)
        self.assertEqual((r["ok"], r.get("reason")), (False, "repeated_failures"))

    def build(self, cart):
        st = os.stat(os.path.join(self.sup.dirs["carts"], cart))
        return [st.st_size, st.st_mtime_ns]

    def rebuild(self, cart):
        """The same name, another build: what couchmix-dev's push leaves."""
        path = os.path.join(self.sup.dirs["carts"], cart)
        st = os.stat(path)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))

    def test_a_new_build_of_a_dev_cart_starts_from_zero(self):
        # The launcher has Play anyway for library games only, and a dev
        # cart's count is on disk now: blocked, a fixed build pushed under
        # the same name stayed blocked until couchmix-dev's own play.
        cart = self.dev_cart()
        set_fake_mode(self.root, "crash")
        for _ in range(3):
            self.failed_launch(cart=cart)
        self.assertEqual(self.c.call("launch", cart=cart).get("reason"), "repeated_failures")
        self.rebuild(cart)
        self.assertEqual(self.failed_launch(cart=cart)["reason"], "crashed")  # launched, and counted afresh
        self.assertEqual(self.c.call("list")["failures"], {cart: 1})
        reset = [e for e in self.sup.events() if e["kind"] == "failures_reset"]
        self.assertEqual([(e["cart"], e["failures"], e["why"]) for e in reset], [(cart, 3, "new_build")])
        # Pushed while the console was off: dropped as the count is read.
        self.failed_launch(cart=cart)
        self.restart(meanwhile=lambda: self.rebuild(cart))
        self.assertEqual(self.c.call("list")["failures"], {})
        self.assertEqual(self.dev_state(), {})

    def test_a_dev_carts_count_goes_with_its_file(self):
        # Renamed or deleted: the count isn't left behind for whatever
        # takes the name later.
        cart = self.dev_cart()
        set_fake_mode(self.root, "crash")
        for _ in range(3):
            self.failed_launch(cart=cart)
        carts = self.sup.dirs["carts"]
        self.restart(meanwhile=lambda: os.rename(os.path.join(carts, cart), os.path.join(carts, "renamed.cmx")))
        self.assertEqual(self.c.call("list")["failures"], {})
        self.assertEqual(self.dev_state(), {})
        set_fake_mode(self.root, "run")
        self.dev_cart(cart)  # another cart by the old name
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", cart=cart)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.c.call("quit")
        self.assertEqual(self.c.wait_event("terminated", m, 15)["reason"], "quit")

    def test_a_corrupt_count_blocks_nothing(self):
        gid = self.install("/game.cmx")
        cart = self.dev_cart()
        rec_path = os.path.join(self.sup.dirs["library"], gid, "game.json")

        def corrupt():
            with open(os.path.join(self.sup.dirs["results"], "dev-failures.json"), "w") as f:
                f.write('{"probe.cmx": {"failures": 9, "launch_pe')
            rec = self.sup.record(gid)
            rec.update(failures="9", launch_pending="yes")
            with open(rec_path, "w") as f:
                json.dump(rec, f)
        self.restart(meanwhile=corrupt)
        self.assertEqual(self.c.call("list")["failures"], {})
        self.assertTrue([e for e in self.sup.events() if e["kind"] == "failures_unreadable"])
        self.assertTrue(self.c.call("sync")["ok"])
        self.assertEqual(self.dev_state(), {})  # rewritten whole
        self.assertEqual((self.sup.record(gid)["failures"], self.sup.record(gid)["launch_pending"]), (0, False))
        set_fake_mode(self.root, "run")
        self.assertEqual(self.launch_and_quit(gid, run_for=0.2)["reason"], "quit")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", cart=cart)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.c.call("quit")
        self.assertEqual(self.c.wait_event("terminated", m, 15)["reason"], "quit")

    def test_a_clean_quit_after_a_first_frame_clears_it(self):
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "crash")
        self.failed_launch(game=gid)
        self.failed_launch(game=gid)
        self.restart()
        self.assertEqual(self.game(gid)["failures"], 2)
        set_fake_mode(self.root, "run")
        self.assertEqual(self.launch_and_quit(gid, run_for=0.2)["reason"], "quit")
        self.assertEqual(self.game(gid)["failures"], 0)
        self.restart()
        self.assertEqual((self.game(gid)["failures"], self.sup.record(gid)["failures"]), (0, 0))

    def test_running_past_launched_after_clears_it(self):
        # A first frame and --launched-after more (1 s here, 10 s on the
        # console) is a launch that worked: cleared while the game runs, so
        # a supervisor that dies after that leaves it cleared.
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "crash")
        self.failed_launch(game=gid)
        self.failed_launch(game=gid)
        set_fake_mode(self.root, "run")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"))
        self.assertEqual(self.game(gid)["failures"], 2)  # not yet
        time.sleep(1.5)
        self.assertEqual(self.game(gid)["failures"], 0)
        self.restart()  # the game still running: reaped, and not counted
        self.assertEqual((self.game(gid)["failures"], self.sup.record(gid)["failures"]), (0, 0))

    def test_play_anyway_clears_it_for_good(self):
        gid = self.install("/game.cmx")
        cart = self.dev_cart()
        set_fake_mode(self.root, "crash")
        for _ in range(3):
            self.failed_launch(game=gid)
            self.failed_launch(cart=cart)
        self.restart()
        for launch in ({"game": gid}, {"cart": cart}):
            self.assertEqual(self.c.call("launch", **launch).get("reason"), "repeated_failures", launch)
        self.assertTrue(self.c.call("reset_failures", game=gid)["ok"])  # the launcher's Play anyway
        self.assertTrue(self.c.call("reset_failures", cart=cart)["ok"])
        self.restart()
        self.assertEqual(self.c.call("list")["failures"], {})
        self.assertEqual(self.sup.record(gid)["failures"], 0)
        self.assertEqual(self.dev_state(), {})
        set_fake_mode(self.root, "run")
        self.assertEqual(self.launch_and_quit(gid, 0.2)["reason"], "quit")

    def test_a_launch_the_supervisor_didnt_see_the_end_of_counts(self):
        # A game that takes the supervisor, or the whole console, down with
        # it never reaches wait_game. Its launch is on disk as pending, and
        # the next supervisor counts it, or such a game could loop.
        gid = self.install("/game.cmx")
        cart = self.dev_cart()
        set_fake_mode(self.root, "stall")  # no first frame; killed at 1.5 s otherwise
        for n in (1, 2, 3):
            for launch in ({"game": gid}, {"cart": cart}):
                m = self.c.mark()
                self.assertTrue(self.c.call("launch", **launch)["ok"])
                self.assertIsNotNone(self.c.wait_event("state", m, 5, state="launching"))
                self.restart()
            self.assertEqual(self.game(gid)["failures"], n)
            self.assertEqual(self.c.call("list")["failures"], {gid: n, cart: n})
            loaded = [e for e in self.sup.events() if e["kind"] == "failures_loaded"][-1]
            self.assertEqual(sorted(loaded["unfinished"]), [cart])  # the last restart's
        self.assertEqual(self.sup.record(gid)["launch_pending"], False)
        self.assertEqual(self.dev_state(), {cart: {"failures": 3, "launch_pending": False,
                                                   "build": self.build(cart)}})
        for launch in ({"game": gid}, {"cart": cart}):
            self.assertEqual(self.c.call("launch", **launch).get("reason"), "repeated_failures", launch)
        # Every stale game was reaped by the next supervisor's start.
        self.assertEqual([p for x in fake_pids(self.root) for p in x.values() if alive(p)], [])

    def test_a_quit_before_the_first_frame_changes_nothing(self):
        # Neither a failure nor a launch that worked: the player gave up
        # waiting. A cancel since milestone 016 (CancelLaunch).
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "crash")
        self.failed_launch(game=gid)
        set_fake_mode(self.root, "stall")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        time.sleep(0.3)
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(m)["reason"], "cancelled")
        self.assertEqual(self.game(gid)["failures"], 1)
        self.restart()
        self.assertEqual(self.game(gid)["failures"], 1)


class QuitTimeout(Base):
    """A game that doesn't exit after Quit's SIGTERM is killed at
    --quit-grace, and the kill event says what each of its threads was
    waiting in."""
    extra = ("--quit-grace", "1")

    def test_stuck_exit_is_killed_with_its_threads(self):
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "stuck_exit")
        term = self.launch_and_quit(gid, run_for=0.3)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual(term["reason"], "quit_timeout")
        kill = [e for e in self.sup.events() if e["kind"] == "kill"][-1]
        self.assertEqual((kill["reason"], kill["sig"]), ("quit_timeout", "SIGKILL"))
        # The fake game's threads, its main one and its control pipe's
        # reader, asleep: "python3 S <wchan>". The game's, not bwrap's.
        each = kill["threads"]["each"]
        self.assertEqual(len(each), 2, kill)
        for t in each:
            name, state, wchan = t.split(" ", 2)
            self.assertEqual(state, "S", each)
            self.assertTrue(name and wchan, each)
        self.assertEqual(kill["threads"]["main"]["state"], "S", kill)

    def test_a_paused_game_on_its_way_out_isnt_resumed(self):
        """Close game on the suspended game, then Home before it has gone
        (couchmix-input sends resume for any paused state): refused, so
        the closing game never comes back in front, and it goes from
        paused to idle (milestone 014's review)."""
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "stuck_exit")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.2)
        self.assertTrue(self.c.call("home")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="paused"))
        m = self.c.mark()
        self.assertTrue(self.c.call("quit")["ok"])
        r = self.c.call("resume")
        self.assertEqual((r["ok"], r["error"]), (False, "the game is closing (quit)"))
        self.assertEqual(self.c.call("status")["state"], "paused")
        term = self.c.wait_event("terminated", m, 15)
        self.assertEqual(term["reason"], "quit_timeout")
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))
        self.assertEqual([e["state"] for e in self.c.events("state", m)], ["idle"])

    def test_a_quit_that_exits_records_no_threads(self):
        gid = self.install("/game.cmx")
        self.assertEqual(self.launch_and_quit(gid, run_for=0.3)["reason"], "quit")
        kill = [e for e in self.sup.events() if e["kind"] == "kill"][-1]
        self.assertEqual((kill["reason"], kill["sig"]), ("quit", "SIGTERM"))
        self.assertNotIn("threads", kill)


class StopAfterQuit(Base):
    """Stopped right after a Quit or a Restart, the supervisor goes at once.
    Quit's --quit-grace timer was a thread the interpreter joined at exit:
    on the Pi the supervisor's stop took 2.4 s of a restart with a game
    running, the console's Restart among them (milestone 011)."""
    extra = ("--quit-grace", "5")

    def stop_takes(self):
        t = time.monotonic()
        self.sup.proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.sup.proc.wait(timeout=15), 0)
        return time.monotonic() - t

    def test_after_a_quit(self):
        gid = self.install("/game.cmx")
        self.assertEqual(self.launch_and_quit(gid, run_for=0.3)["reason"], "quit")
        self.assertLess(self.stop_takes(), 2.0)

    def test_after_a_restart(self):
        gid = self.install("/game.cmx")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid).get("ok"))
        self.assertIsNotNone(self.c.wait_event("state", m, timeout=20, state="running"), self.sup.output())
        m = self.c.mark()
        self.assertTrue(self.c.call("restart").get("ok"))
        self.assertIsNotNone(self.c.wait_event("state", m, timeout=20, state="running"), self.sup.output())
        self.assertLess(self.stop_takes(), 2.0)


class HangThreads(Base):
    """A stuck game's quit_timeout kill record says whose hang it was. Planetoid
    (milestone 010) stopped drawing in the soak with nothing logged; once the
    player closes a spinning game, the kill evidence shows its main thread
    spinning in the cart, every other thread asleep."""
    extra = ("--heartbeat-deadline", "1.0", "--warmup", "0", "--quit-grace", "1.0")

    def test_a_game_spinning_on_the_main_thread(self):
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "spin")  # 30 frames, then a loop that never ends
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(2.6)  # >2s spinning silently: never auto-killed while running
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.c.wait_event("terminated", m, 15)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual(term["reason"], "quit_timeout")
        kill = [e for e in self.sup.events() if e["kind"] == "kill"][-1]
        main = kill["threads"]["main"]
        self.assertEqual((main["state"], main["wchan"]), ("R", "0"), kill)
        self.assertGreater(main["cpu_s"], 0.5, kill)  # a second of spinning, at least
        self.assertEqual(kill["threads"]["states"], {"R": 1, "S": 1}, kill)  # the control pipe's reader asleep
        self.assertEqual(len(kill["threads"]["running"]), 1, kill)


class LongLoad(Base):
    """A long asset load (milestone 019). While a game loads without
    presenting it may write "A <load> <us> <done> <total>" to its heartbeat
    fd instead of frames. Running games are never auto-killed for silence or
    long loads; moving loads extend Close game's grace up to --load-deadline
    (6 s here), while Home falls back to SIGSTOP after --coop-pause-fallback."""
    extra = ("--heartbeat-deadline", "1.0", "--warmup", "0", "--quit-grace", "1.5", "--load-deadline", "6")

    def start(self, mode):
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, mode)
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, timeout=20, state="running"), self.sup.output())
        return m

    def frames(self):
        """The run's frames as (frame, the game's seconds)."""
        d = os.path.join(self.sup.dirs["results"], "runs")
        out = []
        for name in sorted(n for n in os.listdir(d) if n.endswith(".frames")):
            with open(os.path.join(d, name)) as f:
                out += [(int(a), int(b) / 1e6) for a, b in (line.split() for line in f)]
        return out

    def loading(self):
        return [e for e in self.sup.events() if e["kind"] == "loading"]

    def until_loading(self):
        deadline = time.monotonic() + 5
        while not self.loading() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(self.loading(), self.sup.output())

    def quit_timed_out(self, m):
        """A quit_timeout's terminated event, and how long after the last
        frame its SIGKILL came."""
        term = self.c.wait_event("terminated", m, 15)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual(term["reason"], "quit_timeout", term)
        kills = [e for e in self.sup.events() if e["kind"] == "kill"]
        self.assertEqual([k["sig"] for k in kills], ["SIGTERM", "SIGKILL"], kills)
        return term, kills[-1]["t"] - self.frames()[-1][1]

    def test_a_load_that_moves_is_alive(self):
        m = self.start("load")
        time.sleep(4.5)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "running")
        gaps = [b[1] - a[1] for a, b in zip(self.frames(), self.frames()[1:])]
        self.assertGreater(max(gaps), 2.8)  # the load: three deadlines without a frame
        ev = self.loading()
        # About a line a second of the twelve, and the end.
        self.assertTrue(3 <= len(ev) <= 5, ev)
        self.assertEqual({(e["load"], e["total"]) for e in ev}, {(1, 256 << 20)})
        self.assertEqual([e["done"] for e in ev], sorted(e["done"] for e in ev))
        self.assertEqual(ev[-1]["done"], 256 << 20)
        self.assertTrue(all(b["t"] - a["t"] >= 0.95 for a, b in zip(ev, ev[1:-1])), ev)
        self.assertEqual(self.c.call("quit")["ok"], True)
        self.assertEqual(self.c.wait_event("terminated", m, 10)["reason"], "quit")

    def test_two_loads_back_to_back(self):
        m = self.start("load_twice")
        time.sleep(5.5)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        gaps = [b[1] - a[1] for a, b in zip(self.frames(), self.frames()[1:])]
        self.assertGreater(max(gaps), 4.3)
        self.assertEqual({e["load"] for e in self.loading()}, {1, 2})

    def test_a_load_whose_bytes_stop_is_not_auto_killed(self):
        # Moving for 1 s, then the same line four times a second: never
        # auto-killed while running; Close game reports where it stopped.
        m = self.start("load_stall")
        self.until_loading()
        time.sleep(2.5)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "running")
        self.assertTrue(self.c.call("quit")["ok"])
        term, _ = self.quit_timed_out(m)
        self.assertIn("loading stopped at 85 of 256 MiB", term["detail"])

    def test_a_load_whose_lines_stop_is_not_auto_killed(self):
        m = self.start("load_quiet")
        self.until_loading()
        time.sleep(2.5)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "running")
        self.assertTrue(self.c.call("quit")["ok"])
        term, _ = self.quit_timed_out(m)
        self.assertIn("loading stopped at 85 of 256 MiB", term["detail"])

    def test_progress_that_never_moves_is_not_logged_or_auto_killed(self):
        # Lines from the start of the load, every one at 0 bytes: never logged
        # as progress, and never auto-killed while running.
        m = self.start("load_flat")
        time.sleep(2.8)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.loading(), [])
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.c.wait_event("terminated", m, 10)["reason"], "quit_timeout")

    def test_a_cart_stuck_in_its_own_code_stays_running_until_quit(self):
        m = self.start("spin")
        time.sleep(2.8)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "running")
        self.assertTrue(self.c.call("quit")["ok"])
        term, _ = self.quit_timed_out(m)
        self.assertNotIn("loading", term["detail"])

    def test_home_during_a_load(self):
        # Pressing Home mid-load falls back to SIGSTOP once --coop-pause-fallback
        # (0.3 s) passes without an S; Resume sends R + SIGCONT so the load
        # finishes cleanly without ever suspending.
        m = self.start("load")
        self.until_loading()
        self.assertTrue(self.c.call("home")["ok"])
        sus = self.c.wait(lambda e: e.get("event") == "state" and e.get("state") == "paused", m, 5)
        self.assertIsNotNone(sus)
        deadline = time.monotonic() + 3
        while not [e for e in self.sup.events() if e["kind"] == "pause_fallback"] and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(len([e for e in self.sup.events() if e["kind"] == "pause_fallback"]), 1)
        time.sleep(1.5)  # stopped mid-load: no hang kill
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(3.5)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.loading()[-1]["done"], 256 << 20)
        self.assertLess(time.monotonic() - self.frames()[-1][1], 0.5)
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.c.wait_event("terminated", m, 10)["reason"], "quit")

    def test_quit_during_a_load(self):
        # Close game a quarter of the way in: the fake, like a game,
        # quits once the load and its frame are done, 2.25 s later, past
        # the grace of 1.5 s. The grace runs from the load's progress.
        m = self.start("load")
        deadline = time.monotonic() + 5
        while not self.loading() and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.5)
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.c.wait_event("terminated", m, 10)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual(term["reason"], "quit", term)
        self.assertEqual(self.loading()[-1]["done"], 256 << 20)

    def test_quit_during_a_stalled_load(self):
        # The bytes stop 1 s in: the grace runs out 1.5 s after the last.
        m = self.start("load_stall")
        deadline = time.monotonic() + 5
        while not self.loading() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.c.wait_event("terminated", m, 10)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual(term["reason"], "quit_timeout", term)
        self.assertIn("loading stopped at 85 of 256 MiB", term["detail"])
        kill = [e for e in self.sup.events() if e["kind"] == "kill"][-1]
        self.assertTrue(1.45 + 1.0 <= kill["t"] - self.frames()[-1][1] <= 1.5 + 1.0 + 0.6, kill)

    def test_home_during_a_stalled_load(self):
        m = self.start("load_stall")
        self.until_loading()
        self.assertTrue(self.c.call("home")["ok"])
        deadline = time.monotonic() + 3
        while not [e for e in self.sup.events() if e["kind"] == "pause_fallback"] and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(len([e for e in self.sup.events() if e["kind"] == "pause_fallback"]), 1)
        time.sleep(1.5)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertTrue(self.c.call("quit")["ok"])
        term, _ = self.quit_timed_out(m)
        self.assertIn("loading stopped at 85 of 256 MiB", term["detail"])

    def test_loads_that_never_end_stay_running_past_the_load_deadline(self):
        # A game stuck in a loop around a load inside one frame is never
        # auto-killed while running, even past --load-deadline (6 s).
        m = self.start("load_endless")
        self.until_loading()
        time.sleep(6.5)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "running")
        self.assertGreater(max(e["load"] for e in self.loading()), 12)
        self.assertTrue(self.c.call("quit")["ok"])
        term, _ = self.quit_timed_out(m)
        self.assertIn("loading for ", term["detail"])

    def test_close_game_while_loads_never_end(self):
        # The quit waits for the load as ever, but no longer than the load
        # deadline: then SIGKILL, as quit_timeout, which counts.
        m = self.start("load_endless")
        self.until_loading()
        r = self.c.call("quit")
        self.assertTrue(r["ok"], r)
        self.assertTrue(1.5 + 5.0 <= r["within_s"] <= 6.0 + 5.0, r)  # and --save-sync-wait's 5 s
        term, after_frame = self.quit_timed_out(m)
        self.assertTrue(term["detail"].startswith("did not exit within 1.5s of SIGTERM; loading for "), term)
        self.assertTrue(6.0 <= after_frame <= 6.6, after_frame)
        self.assertEqual(self.game(self.c.events("terminated", m)[0]["game"])["failures"], 1)

    def test_home_then_close_game_while_loads_never_end(self):
        m = self.start("load_endless")
        self.until_loading()
        self.assertTrue(self.c.call("home")["ok"])
        time.sleep(1.0)  # ~0.7 s of SIGSTOP after the 0.3 s coop fallback
        self.assertEqual(self.c.call("status")["state"], "paused")
        self.assertEqual(len([e for e in self.sup.events() if e["kind"] == "pause_fallback"]), 1)
        self.assertTrue(self.c.call("quit")["ok"])
        term, after_frame = self.quit_timed_out(m)
        self.assertIn("loading for ", term["detail"])
        self.assertTrue(6.5 <= after_frame <= 7.5, after_frame)
        # It never got to the end of its frame to suspend.
        self.assertEqual([e for e in self.sup.events() if e["kind"] == "runner_suspended"], [])

    def test_paused_while_loads_never_end_falls_back_to_sigstop(self):
        m = self.start("load_endless")
        self.until_loading()
        self.assertTrue(self.c.call("home")["ok"])
        time.sleep(6.5)  # past --load-deadline while SIGSTOPped: not killed
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "paused")
        self.assertEqual(len([e for e in self.sup.events() if e["kind"] == "pause_fallback"]), 1)
        self.assertTrue(self.c.call("force_quit")["ok"])
        self.assertEqual(self.c.wait_event("terminated", m, 10)["reason"], "force_quit")

    def test_restart_during_a_load(self):
        # The old game saves and goes once its load and frame are done,
        # past the grace; then it starts again.
        m = self.start("load")
        self.until_loading()
        self.assertTrue(self.c.call("restart")["ok"])
        term = self.c.wait_event("terminated", m, 10)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual((term["reason"], term["restart"]), ("quit", True), term)
        self.assertEqual(self.loading()[-1]["done"], 256 << 20)
        kills = [e for e in self.sup.events() if e["kind"] == "kill"]
        self.assertEqual([(k["reason"], k["sig"]) for k in kills], [("quit", "SIGTERM")])
        since = self.c.msgs.index(term)
        self.assertIsNotNone(self.c.wait_event("state", since, 10, state="running"), self.sup.output())

    def test_resume_before_the_load_ends(self):
        # Home, then Resume while the load is still going: the game hasn't
        # got to the end of its frame, so it never suspends, and plays on
        # once the load is done.
        m = self.start("load")
        self.until_loading()
        self.assertTrue(self.c.call("home")["ok"])
        time.sleep(0.3)
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(4.0)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "running")
        kinds = {e["kind"] for e in self.sup.events()}
        self.assertNotIn("runner_suspended", kinds)
        self.assertEqual(self.loading()[-1]["done"], 256 << 20)
        self.assertLess(time.monotonic() - self.frames()[-1][1], 0.5)  # frames again


class LongLoadSigstop(Base):
    """Home with --pause sigstop stops a load where it is: the time it's
    stopped isn't time without a frame."""
    extra = LongLoad.extra + ("--pause", "sigstop")
    start, frames, loading, until_loading = LongLoad.start, LongLoad.frames, LongLoad.loading, LongLoad.until_loading

    def test_a_pause_longer_than_the_load_deadline(self):
        m = self.start("load")
        self.until_loading()
        self.assertTrue(self.c.call("home")["ok"])
        time.sleep(7.0)  # past --load-deadline
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(4.0)  # the rest of the load
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "running")
        self.assertEqual(self.loading()[-1]["done"], 256 << 20)
        self.assertLess(time.monotonic() - self.frames()[-1][1], 0.5)

    def test_close_game_from_a_long_pause_mid_load(self):
        # SIGTERM, SIGCONT: the load goes on from where it stopped, and the
        # quit waits for it.
        m = self.start("load")
        self.until_loading()
        self.assertTrue(self.c.call("home")["ok"])
        time.sleep(7.0)
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.c.wait_event("terminated", m, 10)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual(term["reason"], "quit", term)
        self.assertEqual(self.loading()[-1]["done"], 256 << 20)


class LaunchLoad(Base):
    """Loads before the first frame: moving bytes hold off
    --launch-deadline (1.5 s here), up to
    --load-deadline (5 s) from the launch. The fake's load_first is a 3 s
    load before anything else."""
    extra = ("--launch-deadline", "1.5", "--heartbeat-deadline", "1.0", "--quit-grace", "1.5",
             "--load-deadline", "5")

    def launch(self, mode):
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, mode)
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        return gid, m

    def test_a_launch_that_loads_past_the_deadline(self):
        gid, m = self.launch("load_first")
        self.assertIsNotNone(self.c.wait_event("state", m, 10, state="running"), self.sup.output())
        evs = self.sup.events()
        first = [e for e in evs if e["kind"] == "first_frame"][-1]
        self.assertGreater(first["launch_s"], 2.9)
        loads = [e for e in evs if e["kind"] == "loading"]
        self.assertTrue(loads and all(e["t"] < first["t"] for e in loads), loads)
        self.assertEqual(loads[-1]["done"], 256 << 20)
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.c.wait_event("terminated", m, 10)["reason"], "quit")

    def test_a_launch_whose_loads_never_end(self):
        gid, m = self.launch("load_first_endless")
        term = self.c.wait_event("terminated", m, 15)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual((term["reason"], term["detail"]),
                         ("launch_timeout", "no frame within 5.0s; still loading (--load-deadline 5.0s)"))
        evs = self.sup.events()
        launch = [e for e in evs if e["kind"] == "launch"][-1]
        kill = [e for e in evs if e["kind"] == "kill"][-1]
        self.assertTrue(5.0 <= kill["t"] - launch["t"] <= 5.6, kill)
        self.assertEqual(self.game(gid)["failures"], 1)

    def test_cancel_during_a_launch_load(self):
        # B on the starting screen mid-load: SIGTERM, and the game goes
        # once its load is done, past the grace. Cancelled, not a failure.
        gid, m = self.launch("load_first")
        deadline = time.monotonic() + 5
        while not [e for e in self.sup.events() if e["kind"] == "loading"] and time.monotonic() < deadline:
            time.sleep(0.05)
        r = self.c.call("quit")
        self.assertTrue(r.get("cancelled"), r)
        term = self.c.wait_event("terminated", m, 10)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual(term["reason"], "cancelled", term)
        kills = [e for e in self.sup.events() if e["kind"] == "kill"]
        self.assertEqual([k["sig"] for k in kills], ["SIGTERM"], kills)
        self.assertEqual(self.game(gid)["failures"], 0)


class ThreadsOf(unittest.TestCase):
    def test_gone_already(self):
        spec = importlib.util.spec_from_file_location("couchmix_supervisor", SUPERVISOR)
        sup = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sup)
        p = subprocess.Popen(["true"])
        p.wait()
        self.assertIsNone(sup.threads_of(p.pid))


class RaiseHold(Base):
    """hold_raise: the launcher's starting screen is over the game's window,
    which maps below it, so the game is raised only once the launcher says
    "cleared", or --raise-hold after its first frame."""
    extra = ("--raise-hold", "0.4")

    def held_launch(self, gid):
        set_fake_mode(self.root, "slow_start")  # its first frame after 1 s
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertTrue(self.c.call("hold_raise")["ok"])
        st = self.c.wait_event("state", m, 20, state="running")
        self.assertIsNotNone(st, self.sup.output())
        return st

    def raised(self):
        evs = self.sup.events()
        first = [e for e in evs if e["kind"] == "first_frame"][-1]
        after = [e for e in evs if e["t"] >= first["t"]]
        return ([e for e in after if e["kind"] == "raise"],
                [e["app_id"] for e in after if e["kind"] == "focus"])

    def test_raised_when_the_launcher_says_cleared(self):
        gid = self.install("/game.cmx")
        self.held_launch(gid)
        self.assertEqual(self.raised(), ([], []), "held below the launcher")
        self.assertTrue(self.c.call("cleared")["ok"])
        raises, focus = self.raised()
        self.assertEqual(([r["via"] for r in raises], focus), (["cleared"], ["couchmix-game"]))
        self.assertLess(raises[0]["waited"], 0.4)
        self.assertTrue(self.c.call("cleared")["ok"], "a second one is no harm")
        time.sleep(0.5)
        self.assertEqual(len(self.raised()[0]), 1)
        self.c.call("quit")

    def test_raised_anyway_if_the_launcher_never_clears(self):
        gid = self.install("/game.cmx")
        self.held_launch(gid)
        time.sleep(0.7)
        raises, focus = self.raised()
        self.assertEqual(([r["via"] for r in raises], focus), (["timeout"], ["couchmix-game"]))
        self.assertGreaterEqual(raises[0]["waited"], 0.4)
        self.c.call("quit")

    def test_home_before_the_raise_leaves_the_launcher_up(self):
        gid = self.install("/game.cmx")
        self.held_launch(gid)
        self.assertTrue(self.c.call("home")["ok"])
        self.assertTrue(self.c.call("cleared")["ok"])
        raises, focus = self.raised()
        self.assertEqual(([r["via"] for r in raises], focus), (["cleared"], ["couchmix-launcher"]))
        self.c.call("quit")

    def test_without_a_hold_the_game_is_raised_with_its_first_frame(self):
        gid = self.install("/game.cmx")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"))
        time.sleep(0.1)
        self.assertEqual(self.raised(), ([], ["couchmix-game"]))
        self.c.call("quit")

    def test_only_while_launching(self):
        r = self.c.call("hold_raise")
        self.assertEqual((r["ok"], r["error"]), (False, "no game launching (state idle)"))
        self.assertTrue(self.c.call("cleared")["ok"])

    def test_refocus_leaves_a_held_game_below(self):
        """A launcher restarted while the game waits below it for "cleared":
        the raise is still to come, from the hold."""
        gid = self.install("/game.cmx")
        self.held_launch(gid)
        r = self.c.call("refocus")
        self.assertEqual((r["ok"], r["focused"]), (True, False))
        self.assertEqual(self.raised(), ([], []))
        self.c.call("quit")


class Refocus(Base):
    """A launcher (re)started with a game in front: labwc focused its new
    window and raised it as it mapped, so it asks for "refocus". The game
    gets the focus back only while it's still in front, decided under the
    same lock as Home, so a Home that came first keeps the menu up."""

    def focused(self, since):
        return [e["app_id"] for e in self.sup.events() if e["kind"] == "focus" and e["t"] >= since]

    def running(self):
        gid = self.install("/game.cmx")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.1)

    def test_the_game_gets_it_back(self):
        self.running()
        t = time.monotonic()
        r = self.c.call("refocus")
        self.assertEqual((r["ok"], r["focused"]), (True, True))
        self.assertEqual(self.focused(t), ["couchmix-game"])
        self.c.call("quit")

    def test_not_after_home(self):
        self.running()
        self.assertTrue(self.c.call("home")["ok"])
        t = time.monotonic()
        r = self.c.call("refocus")
        self.assertEqual((r["ok"], r["focused"]), (True, False))
        self.assertEqual(self.focused(t), [], "the menu stays up")
        self.c.call("quit")

    def test_nothing_without_a_game(self):
        r = self.c.call("refocus")
        self.assertEqual((r["ok"], r["focused"]), (True, False))


# A wlrctl that fails <bin>/fails times for the game's window, then works.
FAKE_WLRCTL = """#!/bin/sh
here=$(dirname "$0")
echo "$*" >> "$here/wlrctl.log"
case "$*" in
  *couchmix-game*)
    n=$(cat "$here/fails" 2>/dev/null || echo 0)
    if [ "$n" -gt 0 ]; then echo $((n - 1)) > "$here/fails"; exit 1; fi;;
esac
exit 0
"""


class RaiseRetry(Base):
    """A raise wlrctl couldn't do is tried once more, then logged: the
    game's window maps below the launcher's, so it would stay there."""

    def setUp(self):
        self.srv.clear()
        self.root = tempfile.mkdtemp(prefix="m3lib-sup-")
        self.bin = os.path.join(self.root, "bin")
        os.makedirs(self.bin)
        with open(os.path.join(self.bin, "wlrctl"), "w") as f:
            f.write(FAKE_WLRCTL)
        os.chmod(os.path.join(self.bin, "wlrctl"), 0o755)
        self.sup = Supervisor(self.root, runner=fake_runner(self.root), extra=("--focus", "wlrctl"),
                              env={"PATH": self.bin + os.pathsep + os.environ["PATH"]})
        self.c = self.sup.start()

    def launch_failing(self, fails):
        with open(os.path.join(self.bin, "fails"), "w") as f:
            f.write(str(fails))
        gid = self.install("/game.cmx")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.5)
        evs = self.sup.events()
        first = [e for e in evs if e["kind"] == "first_frame"][-1]
        return ([e["ok"] for e in evs if e["kind"] == "focus" and e["app_id"] == "couchmix-game"
                 and e["t"] >= first["t"]],
                [e for e in evs if e["kind"] == "raise_failed"])

    def test_once_more(self):
        self.assertEqual(self.launch_failing(1), ([False, True], []))
        self.c.call("quit")

    def test_then_logged(self):
        focus, failed = self.launch_failing(5)
        self.assertEqual((focus, len(failed)), ([False, False], 1))
        self.c.call("quit")


class RestartGame(Base):
    """Restart from the Home menu: quit with a save, then the same launch
    again, with the state at launching the whole way."""

    def paused(self, **launch):
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", **launch)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.2)
        self.assertTrue(self.c.call("home")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="paused"))

    def test_restart_over_the_paused_game(self):
        gid = self.install("/game.cmx")
        self.assertTrue(self.c.call("set_pads", pads={"0": "pad-a", "1": "pad-b"})["ok"])
        self.paused(game=gid)
        m = self.c.mark()
        self.assertTrue(self.c.call("restart")["ok"])
        term = self.c.wait_event("terminated", m, 15)
        self.assertEqual((term["reason"], term["game"], term["restart"]), ("quit", gid, True))
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        states = [e["state"] for e in self.c.events("state", m)]
        self.assertEqual(states[0], "launching")
        self.assertNotIn("idle", states, "the library never shows in between")
        st = self.c.call("status")
        self.assertEqual((st["state"], st["game"]), ("running", gid))
        # The same launch: the tree, the save and the command; and the
        # pads' slots as they were (couchmix-input's, not the game's).
        a, b = self.starts()
        self.assertEqual((a["binds"], a["cmd"]), (b["binds"], b["cmd"]))
        self.assertEqual(b["binds"]["/save"], self.sup.save_path(gid))
        self.assertEqual(st["slots"], {"0": {"key": "pad-a", "connected": True},
                                       "1": {"key": "pad-b", "connected": True}})
        g = self.game(gid)
        self.assertEqual((g["play_count"], g["failures"], g["last_run"]["reason"]), (2, 0, "quit"))
        m = self.c.mark()
        self.c.call("quit")
        term = self.c.wait_event("terminated", m, 15)
        self.assertEqual((term["reason"], term["restart"]), ("quit", False))
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))

    def test_a_dev_cart_keeps_its_arguments(self):
        self.dev_cart()
        self.paused(cart="probe.cmx", args=["--uncapped"])
        m = self.c.mark()
        self.assertTrue(self.c.call("restart")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"))
        self.assertEqual([a["cmd"] for a in self.starts()], [["/app/bin/game", "--uncapped"]] * 2)
        self.c.call("quit")

    def test_a_running_game_restarts_too(self):
        gid = self.install("/game.cmx")
        m = self.c.mark()
        self.c.call("launch", game=gid)
        self.c.wait_event("state", m, 20, state="running")
        m = self.c.mark()
        self.assertTrue(self.c.call("restart")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"))
        self.assertEqual(len(self.starts()), 2)
        self.c.call("quit")

    def test_nothing_to_restart(self):
        r = self.c.call("restart")
        self.assertEqual((r["ok"], r["error"]), (False, "no game to restart (state idle)"))

    def test_quit_during_a_restart_wins(self):
        gid = self.install("/game.cmx")
        self.paused(game=gid)
        m = self.c.mark()
        # In order on one connection: the fake takes up to 250 ms to see the
        # SIGTERM while paused, so the force quit lands before it exits.
        self.c.sock.sendall(b'{"cmd": "restart"}\n{"cmd": "force_quit"}\n')
        term = self.c.wait_event("terminated", m, 15)
        self.assertEqual((term["reason"], term["restart"]), ("force_quit", False))
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))
        time.sleep(0.3)
        self.assertEqual(len(self.starts()), 1)

    def test_a_relaunch_that_cant_start_ends_at_idle(self):
        path = os.path.join(self.sup.dirs["carts"], self.dev_cart())
        self.paused(cart="probe.cmx")
        os.remove(path)
        m = self.c.mark()
        self.assertTrue(self.c.call("restart")["ok"])
        rej = self.c.wait_event("rejected", m, 15)
        self.assertEqual((rej["cart"], rej["reason"], rej["detail"]),
                         ("probe.cmx", "restart_failed", "no such cart: probe.cmx"))
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))
        self.assertEqual(self.c.call("status")["state"], "idle")


class CancelLaunch(Base):
    """B on the starting screen (milestone 016): the launcher sends quit
    while the game has had no first frame, and that's a cancel. Stopped as
    Close game would, with reason cancelled, and neither a failure nor a
    play, on disk too."""
    extra = ("--quit-grace", "1", "--launched-after", "1.0")

    def restart(self):
        self.assertTrue(self.c.call("sync")["ok"])
        self.sup.kill()
        self.c = self.sup.start()

    def dev_state(self):
        try:
            with open(os.path.join(self.sup.dirs["results"], "dev-failures.json")) as f:
                return json.load(f)
        except FileNotFoundError:
            return {}

    def launching(self, **launch):
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", **launch)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="launching"))
        time.sleep(0.3)
        return m

    def cancelled(self, m):
        r = self.c.call("quit")
        self.assertEqual((r["ok"], r.get("cancelled")), (True, True), r)
        term = self.c.wait_event("terminated", m, 15)
        self.assertIsNotNone(term, self.sup.output())
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))
        return term

    def kills(self):
        return [(e["reason"], e["sig"]) for e in self.sup.events() if e["kind"] == "kill"]

    def test_cancel_before_the_first_frame(self):
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "crash")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertEqual(self.c.wait_event("terminated", m, 15)["reason"], "crashed")
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))
        before = self.game(gid)
        self.assertEqual((before["failures"], before["play_count"]), (1, 1))
        set_fake_mode(self.root, "stall")
        m = self.launching(game=gid)
        self.assertTrue(self.c.call("sync")["ok"])
        rec = self.sup.record(gid)
        self.assertEqual((rec["launch_pending"], rec["played"]["default"]["play_count"]), (True, 2))
        term = self.cancelled(m)
        self.assertEqual((term["reason"], term["detail"], term["restart"]),
                         ("cancelled", "cancelled while starting", False))
        self.assertEqual([e["state"] for e in self.c.events("state", m)], ["launching", "idle"])
        want = ("installed", None, 1, before["last_played"], 1)
        g = self.game(gid)
        self.assertEqual((g["state"], g["unplayable"], g["failures"], g["last_played"], g["play_count"]), want)
        self.assertTrue(self.c.call("sync")["ok"])
        rec = self.sup.record(gid)
        played = rec["played"]["default"]
        self.assertEqual((rec["state"], rec["unplayable"], rec["failures"], played["last_played"],
                          played["play_count"]), want)
        self.assertFalse(rec["launch_pending"])
        evs = self.sup.events()
        self.assertEqual([e["game"] for e in evs if e["kind"] == "cancel"], [gid])
        self.assertEqual(self.kills()[-1], ("cancelled", "SIGTERM"))
        self.assertEqual([e for e in evs if e["kind"] == "terminated"][-1]["consecutive_failures"], 1)
        # Not a launch the next supervisor finds unfinished.
        self.restart()
        self.assertEqual(self.game(gid)["failures"], 1)

    def test_a_dev_cart_too(self):
        self.dev_cart()
        set_fake_mode(self.root, "stall")
        m = self.launching(cart="probe.cmx")
        self.assertTrue(self.c.call("sync")["ok"])
        self.assertTrue(self.dev_state()["probe.cmx"]["launch_pending"])
        self.assertEqual(self.cancelled(m)["reason"], "cancelled")
        self.assertTrue(self.c.call("sync")["ok"])
        self.assertEqual(self.dev_state(), {})
        self.assertEqual(self.c.call("list")["failures"], {})
        self.restart()
        self.assertEqual(self.c.call("list")["failures"], {})

    def test_a_game_deaf_to_sigterm_is_killed_and_still_cancelled(self):
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "stall_deaf")
        m = self.launching(game=gid)
        t = time.monotonic()
        r = self.c.call("quit")
        self.assertEqual((r["ok"], r.get("cancelled")), (True, True))
        time.sleep(0.2)
        r = self.c.call("quit")  # B again meanwhile: the same cancel
        self.assertEqual((r["ok"], r.get("cancelled")), (True, True))
        term = self.c.wait_event("terminated", m, 15)
        self.assertGreater(time.monotonic() - t, 0.9)
        self.assertEqual(term["reason"], "cancelled")
        self.assertIn("did not exit within 1.0s of SIGTERM", term["detail"])
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))
        self.assertEqual(self.kills(), [("cancelled", "SIGTERM"), ("cancelled", "SIGKILL")])
        self.assertIn("threads", [e for e in self.sup.events() if e["kind"] == "kill"][-1])
        self.assertEqual(len([e for e in self.sup.events() if e["kind"] == "cancel"]), 1)
        g = self.game(gid)
        self.assertEqual((g["failures"], g["play_count"], g["last_played"]), (0, 0, None))
        self.assertTrue(self.c.call("sync")["ok"])
        self.assertEqual((self.sup.record(gid)["failures"], self.sup.record(gid)["launch_pending"]), (0, False))

    def test_a_cancel_before_bwrap_says_where_the_game_is(self):
        """B moments into a launch, before bwrap has said its jail's pid:
        the cancel goes to bwrap's process group, which the game is in. The
        game neither outlives bwrap nor is left launching for ever."""
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "slow_info")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="launching"))
        deadline = time.monotonic() + 5
        while not fake_pids(self.root) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.sup.pidfile()["jail"], 0)
        term = self.cancelled(m)
        self.assertEqual(term["reason"], "cancelled")
        [pids] = fake_pids(self.root)
        deadline = time.monotonic() + 3
        while any(alive(p) for p in pids.values()) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual([p for p in pids.values() if alive(p)], [])
        self.assertEqual([e for e in self.sup.events() if e["kind"] == "command_crashed"], [])
        self.assertEqual(self.game(gid)["failures"], 0)

    def test_a_first_frame_after_the_cancel_doesnt_bring_it_in_front(self):
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "frame_after_term")  # its first frames once it has the SIGTERM
        m = self.launching(game=gid)
        t = time.monotonic()
        self.assertEqual(self.cancelled(m)["reason"], "cancelled")
        time.sleep(1.2)  # past --launched-after
        evs = [e for e in self.sup.events() if e["t"] >= t]
        self.assertTrue([e for e in evs if e["kind"] == "first_frame"], "it did draw")
        self.assertEqual([e["state"] for e in self.c.events("state", m)], ["launching", "idle"])
        self.assertEqual([e["app_id"] for e in evs if e["kind"] == "focus"], ["couchmix-launcher"])
        self.assertEqual([e for e in evs if e["kind"] in ("raise", "launched")], [])
        g = self.game(gid)
        self.assertEqual((g["failures"], g["play_count"], g["playtime_s"]), (0, 0, 0))

    def test_a_quit_after_the_first_frame_is_close_game(self):
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "crash")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertEqual(self.c.wait_event("terminated", m, 15)["reason"], "crashed")
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))
        set_fake_mode(self.root, "run")
        m = self.c.mark()
        # Held below the launcher (RaiseHold) from before bwrap starts.
        self.c.sock.sendall(json.dumps({"cmd": "launch", "game": gid}).encode() + b'\n{"cmd": "hold_raise"}\n')
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        # The launcher's "cleared" comes in just after the quit: the game
        # on its way out isn't raised.
        self.c.sock.sendall(b'{"cmd": "quit"}\n{"cmd": "cleared"}\n')
        term = self.c.wait_event("terminated", m, 15)
        self.assertEqual(term["reason"], "quit")
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))
        quit_reply = self.c.wait(lambda x: x.get("reply_to") == "quit", m)
        self.assertNotIn("cancelled", quit_reply)
        time.sleep(0.6)  # past --raise-hold
        self.assertEqual([e for e in self.sup.events() if e["kind"] == "raise"], [])
        g = self.game(gid)
        self.assertEqual((g["failures"], g["play_count"], g["last_run"]["reason"]), (0, 2, "quit"))


class Playtime(Base):
    """Each library game's time in front (milestone 016): while the state
    is running for it, not launching, paused or suspended. In its record,
    and right to the step (a minute; 1 s here) across a supervisor that's
    killed."""
    extra = ("--playtime-step", "1")

    def front_time(self, gid):
        """Seconds the state was running for gid, from events.jsonl, and
        when the last stretch began if it's running still."""
        total, since = 0.0, None
        for e in self.sup.events():
            if e["kind"] != "state":
                continue
            if since is not None:
                total, since = total + e["t"] - since, None
            if e["state"] == "running" and e.get("game") == gid:
                since = e["t"]
        return total, since

    def playtime(self, gid):
        return self.game(gid)["playtime_s"]

    def test_running_only(self):
        gid = self.install("/game.cmx")
        self.assertEqual(self.playtime(gid), 0)
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(1.3)
        self.assertTrue(self.c.call("home")["ok"])  # Home's reply is after the write
        p = self.playtime(gid)
        self.assertAlmostEqual(p, self.front_time(gid)[0], delta=0.1)
        self.assertGreater(p, 1.2)
        time.sleep(1.0)  # paused: not counted
        self.assertEqual(self.playtime(gid), p)
        m = self.c.mark()
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(1.2)
        self.c.call("quit")
        self.assertEqual(self.c.wait_event("terminated", m, 15)["reason"], "quit")
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))
        p = self.playtime(gid)
        self.assertAlmostEqual(p, self.front_time(gid)[0], delta=0.15)
        self.assertLess(p, 3.0, "the second paused isn't in it")
        self.assertTrue(self.c.call("sync")["ok"])
        self.assertEqual(self.sup.played(gid)["playtime_s"], p)
        self.assertEqual([g["playtime_s"] for g in self.c.call("library")["games"]], [p])

    def test_not_while_a_restart_launches(self):
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "slow_start")  # a second's launch each time
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.8)
        m = self.c.mark()
        self.assertTrue(self.c.call("restart")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.5)
        self.c.call("quit")
        self.assertIsNotNone(self.c.wait_event("state", m, 15, state="idle"))
        p = self.playtime(gid)
        self.assertAlmostEqual(p, self.front_time(gid)[0], delta=0.15)
        self.assertLess(p, 1.8, "the restart's second launching isn't in it")

    def test_right_to_the_step_across_a_supervisor_kill(self):
        gid = self.install("/game.cmx")
        # A record from before playtime (and profiles) has none: 0.
        self.sup.kill()
        rec = self.sup.record(gid)
        del rec["played"]
        with open(os.path.join(self.sup.dirs["library"], gid, "game.json"), "w") as f:
            json.dump(rec, f)
        self.c = self.sup.start()
        self.assertEqual(self.playtime(gid), 0)
        self.assertEqual([g["playtime_s"] for g in self.c.call("library")["games"]], [0])
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        since = self.front_time(gid)[1]
        time.sleep(max(0.0, since + 2.5 - time.monotonic()))
        played = time.monotonic() - since
        self.assertTrue(self.c.call("sync")["ok"])
        self.sup.kill()  # SIGKILL, with the game running
        stored = self.sup.played(gid)["playtime_s"]
        self.assertEqual(int(stored), int(played), (stored, played))
        self.assertLessEqual(stored, time.monotonic() - since)
        self.c = self.sup.start()  # the game is reaped, its last part-step gone
        self.assertEqual(self.playtime(gid), stored)

    def test_a_clean_stop_keeps_the_seconds(self):
        """systemd's SIGTERM, a game running: its time so far goes in, and
        the next supervisor, which stops the game, adds nothing."""
        gid = self.install("/game.cmx")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        since = self.front_time(gid)[1]
        time.sleep(max(0.0, since + 1.5 - time.monotonic()))
        self.sup.kill(signal.SIGTERM)
        played = time.monotonic() - since
        stored = self.sup.played(gid)["playtime_s"]
        self.assertGreater(stored, 1.4)
        self.assertLessEqual(stored, played)
        self.c = self.sup.start()
        self.assertEqual(self.playtime(gid), stored)

    def test_a_crash_counts_to_the_end(self):
        gid = self.install("/game.cmx")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(1.2)
        os.kill(self.sup.pidfile()["game"], signal.SIGKILL)
        self.assertIsNotNone(self.c.wait_event("state", m, 15, state="idle"), self.sup.output())
        self.assertEqual(self.c.events("terminated", m)[0]["detail"], "signal SIGKILL")
        p = self.playtime(gid)
        self.assertAlmostEqual(p, self.front_time(gid)[0], delta=0.15)
        self.assertGreater(p, 1.1)


class LaterSlots(Base):
    """Change player order with a game suspended (milestone 015's leftover):
    couchmix-input sends set_pads with later, which the supervisor keeps
    for after this game, and says in status, so the next game gets it even
    if couchmix-input has restarted or is down by then."""

    def paused(self, gid):
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.assertTrue(self.c.call("home")["ok"])

    def ended(self):
        m = self.c.mark()
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 15, state="idle"), self.sup.output())

    def slots(self, *keys):
        return {str(i): {"key": k, "connected": True} for i, k in enumerate(keys)}

    def test_kept_for_after_the_game(self):
        gid = self.install("/game.cmx")
        self.assertTrue(self.c.call("set_pads", pads={"0": "pad-a", "1": "pad-b"})["ok"])
        self.assertIsNone(self.c.call("status")["later_slots"])
        self.paused(gid)
        r = self.c.call("set_pads", pads={"0": "pad-b", "1": "pad-a"}, later=True)
        self.assertEqual((r["ok"], r.get("later")), (True, True))
        st = self.c.call("status")
        self.assertEqual((st["slots"], st["later_slots"]), (self.slots("pad-a", "pad-b"), self.slots("pad-b", "pad-a")))
        self.ended()
        st = self.c.call("status")
        self.assertEqual((st["slots"], st["later_slots"]), (self.slots("pad-b", "pad-a"), None))
        self.launch_and_quit(gid, run_for=0.2)
        st = self.c.call("status")
        self.assertEqual((st["slots"], st["later_slots"]), (self.slots("pad-b", "pad-a"), None))

    def test_while_launching_and_after_a_cancel(self):
        gid = self.install("/game.cmx")
        self.assertTrue(self.c.call("set_pads", pads={"0": "pad-a", "1": "pad-b"})["ok"])
        set_fake_mode(self.root, "stall")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="launching"))
        self.assertTrue(self.c.call("set_pads", pads={"0": "pad-b"}, later=True)["ok"])
        self.ended()
        self.assertEqual(self.c.call("status")["slots"], self.slots("pad-b"))

    def test_a_plain_set_pads_clears_it(self):
        gid = self.install("/game.cmx")
        self.assertTrue(self.c.call("set_pads", pads={"0": "pad-a", "1": "pad-b"})["ok"])
        self.paused(gid)
        self.assertTrue(self.c.call("set_pads", pads={"0": "pad-b", "1": "pad-a"}, later=True)["ok"])
        r = self.c.call("set_pads", pads={"0": "pad-c"})
        self.assertEqual((r["ok"], r["error"]), (False, "the game owns the slots while it runs"))
        self.assertIsNone(self.c.call("status")["later_slots"])
        self.ended()
        self.assertEqual(self.c.call("status")["slots"], self.slots("pad-a", "pad-b"))

    def test_with_no_game_its_for_now(self):
        r = self.c.call("set_pads", pads={"0": "pad-b", "1": "pad-a"}, later=True)
        self.assertEqual((r["ok"], r.get("later")), (True, None))
        st = self.c.call("status")
        self.assertEqual((st["slots"], st["later_slots"]), (self.slots("pad-b", "pad-a"), None))


class PadsBeforeTheGame(Base):
    """A game's pads are couchmix-input's clones, made as the state goes to
    launching (milestone 021). Neverball opens a pad only right after
    SDL_Init: with bwrap started at once, its SDL looked before the first
    clone was there. With couchmix-input connected (makes_pads) and pads in
    the slots, bwrap starts once pads_ready has come and its nodes are
    there, or --pads-wait (3 s here) after the launch. A fake couchmix-input
    client says pads_ready here, by hand."""
    extra = ("--pads-wait", "3")

    def setUp(self):
        super().setUp()
        self.gid = self.install("/game.cmx")
        self.pads_dir = os.path.join(self.root, "pads")
        os.makedirs(self.pads_dir)
        self.inp = self.input_client(["pad-a", "pad-b"])

    def input_client(self, keys):
        inp = self.sup.client()
        self.assertTrue(inp.call("status", makes_pads=True)["ok"])
        self.assertTrue(inp.call("set_pads", pads={str(i): k for i, k in enumerate(keys)})["ok"])
        return inp

    def node(self, name, make=True):
        path = os.path.join(self.pads_dir, name)
        if make:
            open(path, "w").close()
        return path

    def send_launch(self):
        """The launch, its reply not waited for. -> (mark, when it was sent)."""
        m = self.c.mark()
        t = time.monotonic()
        self.c.sock.sendall(b'{"cmd": "launch", "game": "%s"}\n' % self.gid.encode())
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="launching"))
        return m, t

    def reply(self, m, timeout=0):
        return self.c.wait(lambda x: x.get("reply_to") == "launch", m, timeout)

    def test_the_launch_waits_for_pads_ready(self):
        m, t = self.send_launch()
        time.sleep(0.5)
        self.assertEqual(self.starts(), [], "bwrap waits for the pads")
        self.assertIsNone(self.reply(m), "the launch is answered once bwrap has started")
        self.assertEqual(self.c.call("status")["state"], "launching")
        nodes = [self.node("event7"), self.node("event9")]
        r = self.inp.call("pads_ready", pads=[{"slot": 0, "node": nodes[0]}, {"slot": 1, "node": nodes[1]}])
        self.assertEqual((r["ok"], r["waited"]), (True, True))
        r = self.reply(m, 5)
        self.assertTrue(r and r["ok"] and r["pid"], r)
        took = time.monotonic() - t
        self.assertLess(took, 2.0, "it went once the pads were there, not at --pads-wait")
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual([e["state"] for e in self.c.events("state", m)], ["launching", "running"])
        evs = self.sup.events()
        [pads] = [e for e in evs if e["kind"] == "pads"]
        self.assertEqual((pads["ready"], pads["nodes"], pads["missing"]), (True, nodes, []))
        self.assertGreater(pads["waited"], 0.4)
        launch = [e for e in evs if e["kind"] == "launch"][-1]
        self.assertGreater(launch["t"], pads["t"])
        self.assertEqual(launch["pid"], r["pid"])
        # Too late now: nothing.
        self.assertEqual(self.inp.call("pads_ready", pads=[])["waited"], False)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        self.assertEqual(self.game(self.gid)["play_count"], 1)

    def test_a_node_udev_hasnt_made_yet(self):
        """On the console udev makes each clone's node in /dev/couchmix-pads
        a moment after couchmix-input made the clone: bwrap waits for it
        too."""
        m, t = self.send_launch()
        node = self.node("event7", make=False)
        self.assertTrue(self.inp.call("pads_ready", pads=[{"slot": 0, "node": node}])["ok"])
        time.sleep(0.4)
        self.assertEqual(self.starts(), [])
        made = time.monotonic()
        open(node, "w").close()
        r = self.reply(m, 5)
        self.assertTrue(r and r["ok"], r)
        self.assertLess(time.monotonic() - made, 1.0)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.assertEqual(len(self.starts()), 1)
        self.c.call("quit")
        self.ended(m)

    def test_a_node_the_slots_last_clone_left(self):
        """A clone's node is named for its slot (event0 for slot 0), so the
        slot's last clone's can still be there, udev's remove for it not
        run yet: bwrap waits for the node of the device pads_ready names
        (/dev/null's here, through a symlink: the test can't mknod)."""
        m, t = self.send_launch()
        node = self.node("event0")  # the last clone's: not the device
        null = os.stat("/dev/null").st_rdev
        r = self.inp.call("pads_ready", pads=[{"slot": 0, "node": node, "dev": [os.major(null), os.minor(null)]}])
        self.assertTrue(r["ok"])
        time.sleep(0.4)
        self.assertEqual(self.starts(), [])
        os.remove(node)
        os.symlink("/dev/null", node)
        r = self.reply(m, 5)
        self.assertTrue(r and r["ok"], r)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        [pads] = [e for e in self.sup.events() if e["kind"] == "pads"]
        self.assertEqual((pads["nodes"], pads["missing"]), ([node], []))
        self.c.call("quit")
        self.ended(m)

    def test_without_pads_ready_it_goes_ahead_at_the_timeout(self):
        m, t = self.send_launch()
        r = self.reply(m, 10)
        took = time.monotonic() - t
        self.assertTrue(r and r["ok"] and r["pid"], r)
        self.assertGreater(took, 2.8)
        self.assertLess(took, 4.5)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        [pads] = [e for e in self.sup.events() if e["kind"] == "pads"]
        self.assertEqual((pads["ready"], pads["nodes"]), (False, []))
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")

    def test_no_wait_without_pads_in_the_slots(self):
        self.assertTrue(self.inp.call("set_pads", pads={})["ok"])
        m, t = self.send_launch()
        r = self.reply(m, 5)
        self.assertTrue(r and r["ok"], r)
        self.assertLess(time.monotonic() - t, 1.0)
        self.assertEqual([e for e in self.sup.events() if e["kind"] == "pads"], [])
        self.c.call("quit")
        self.ended(m)

    def test_no_wait_without_couchmix_input(self):
        """Pads in the slots, but no client that makes them: the one that
        said makes_pads went (a restart of couchmix-input, or none on this
        console). The slots stay, and a launch doesn't wait."""
        self.inp.close()
        time.sleep(0.3)  # the supervisor has seen it go
        m, t = self.send_launch()
        r = self.reply(m, 5)
        self.assertTrue(r and r["ok"], r)
        self.assertLess(time.monotonic() - t, 1.0)
        self.assertEqual(len(self.c.call("status")["slots"]), 2)
        self.c.call("quit")
        self.ended(m)

    def test_a_cancel_while_it_waits(self):
        """B on the starting screen before the pads came: the launch ends,
        cancelled, with no bwrap ever started; neither a failure nor a
        play."""
        m, t = self.send_launch()
        r = self.c.call("quit")
        self.assertEqual((r["ok"], r.get("cancelled")), (True, True), r)
        term = self.ended(m)
        self.assertEqual((term["reason"], term["detail"]), ("cancelled", "cancelled while starting"))
        r = self.reply(m, 5)
        self.assertEqual((r["ok"], r["pid"], r["ended"]), (True, None, "cancelled"))
        self.assertLess(time.monotonic() - t, 2.0, "not held to --pads-wait")
        self.assertEqual([e["state"] for e in self.c.events("state", m)], ["launching", "idle"])
        self.assertEqual(self.inp.call("pads_ready", pads=[])["waited"], False)
        time.sleep(0.3)
        self.assertEqual(self.starts(), [])
        g = self.game(self.gid)
        self.assertEqual((g["failures"], g["play_count"]), (0, 0))
        self.assertTrue(self.c.call("sync")["ok"])
        self.assertFalse(self.sup.record(self.gid)["launch_pending"])
        evs = self.sup.events()
        self.assertEqual([(e["reason"], e["sig"], e.get("started")) for e in evs if e["kind"] == "kill"],
                         [("cancelled", None, False)])
        self.assertEqual([e for e in evs if e["kind"] in ("launch", "pads")], [])
        # And the next launch is a launch like any other.
        m, t = self.send_launch()
        self.assertTrue(self.inp.call("pads_ready", pads=[])["ok"])
        self.assertTrue(self.reply(m, 5)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")

    def in_the_way(self, n):
        """A directory where launch n's run log goes: opening it fails, as
        nothing in start_game expects. -> its path."""
        path = os.path.join(self.sup.dirs["results"], "runs", f"{n:06d}-{self.gid}.log")
        os.makedirs(path)
        return path

    def test_a_launch_that_goes_wrong_after_the_wait(self):
        """Something start_game didn't expect is an internal_error, and the
        launch is gone with it: the reply says so, the state goes back to
        idle, and the next launch is a launch. Not a Game left with no
        process, launching for ever, and "a game is already running" to
        every launch after it."""
        path = self.in_the_way(1)
        m, t = self.send_launch()
        self.assertTrue(self.inp.call("pads_ready", pads=[])["ok"])
        r = self.reply(m, 5)
        self.assertEqual((r and r["ok"], r and r["error"]), (False, "internal_error"), r)
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))
        self.assertEqual(self.starts(), [])
        self.assertEqual([e["cmd"] for e in self.sup.events() if e["kind"] == "command_crashed"], ["launch"])
        os.rmdir(path)
        m, t = self.send_launch()
        self.assertTrue(self.inp.call("pads_ready", pads=[])["ok"])
        self.assertTrue(self.reply(m, 5)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")

    def test_a_launch_that_goes_wrong_at_once(self):
        """The same with no wait (no couchmix-input): the Game is made before
        bwrap starts, and goes again."""
        self.inp.close()
        time.sleep(0.3)  # the supervisor has seen it go
        path = self.in_the_way(1)
        r = self.c.call("launch", game=self.gid)
        self.assertEqual((r["ok"], r["error"]), (False, "internal_error"), r)
        st = self.c.call("status")
        self.assertEqual((st["state"], st["game"]), ("idle", None))
        os.rmdir(path)
        self.assertEqual(self.launch_and_quit(self.gid, run_for=0.2)["reason"], "quit")

    def test_hold_raise_and_a_slow_start_while_it_waits(self):
        """The launcher's hold_raise comes as the state goes to launching,
        before bwrap: it holds. The launch deadline counts from bwrap's
        start, not the launch: a game that starts slowly isn't short of
        the time it had."""
        set_fake_mode(self.root, "slow_start")  # a second before its first frame
        m, t = self.send_launch()
        self.assertTrue(self.c.call("hold_raise")["ok"])
        time.sleep(2.0)  # under --pads-wait, and far more than the fake's start takes
        self.assertTrue(self.inp.call("pads_ready", pads=[])["ok"])
        self.assertTrue(self.reply(m, 5)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.assertTrue(self.c.call("cleared")["ok"])
        evs = self.sup.events()
        first = [e for e in evs if e["kind"] == "first_frame"][-1]
        self.assertGreater(first["launch_s"], 0.9)
        self.assertLess(first["launch_s"], 2.6, "counted from bwrap's start, not the launch (3 s and more)")
        self.assertEqual([e["via"] for e in evs if e["kind"] == "raise"], ["cleared"])
        self.c.call("quit")
        self.ended(m)

    def test_a_restart_doesnt_wait(self):
        """A restart's second launch: couchmix-input kept the game's clones
        through it, and says nothing more, so bwrap starts at once."""
        m, t = self.send_launch()
        self.assertTrue(self.inp.call("pads_ready", pads=[])["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        m = self.c.mark()
        self.assertTrue(self.c.call("restart")["ok"])
        term = self.c.wait_event("terminated", m, 15)
        self.assertEqual((term["reason"], term["restart"]), ("quit", True))
        t_term = time.monotonic()
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.assertLess(time.monotonic() - t_term, 2.5, "no wait for pads")
        self.assertEqual(len(self.starts()), 2)
        self.assertEqual(len([e for e in self.sup.events() if e["kind"] == "pads"]), 1)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")


class PadLost(Base):
    """A pad that drops mid-game pauses the game (milestone 015). Its slot
    is couchmix-input's, the game's numbering (milestone 021): a pad that
    came mid-game took the next free one, which the supervisor's slots, the
    library's, never had, and once the old runner's L lines had gone its
    drop paused nothing."""

    def test_a_pad_that_came_mid_game_and_went(self):
        gid = self.install("/game.cmx")
        self.assertTrue(self.c.call("set_pads", pads={"0": "pad-a"})["ok"])
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        r = self.c.call("pad_lost", key="pad-b", why="silent", slot=1)
        self.assertEqual((r["ok"], r["paused"]), (True, True), r)
        self.assertEqual(self.c.call("status")["state"], "paused")
        self.assertEqual([(e["key"], e["slot"], e["why"]) for e in self.c.events("pad_lost", m)],
                         [("pad-b", 1, "silent")])
        self.assertTrue(self.c.call("resume")["ok"])
        # Without a slot (an older couchmix-input), the library's slots say:
        # a pad in none of them isn't playing, and one in them is.
        self.assertEqual(self.c.call("pad_lost", key="pad-z", why="removed")["paused"], False)
        self.assertEqual(self.c.call("status")["state"], "running")
        self.assertEqual(self.c.call("pad_lost", key="pad-a", why="removed")["paused"], True)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")


class ProfileCase(Base):
    """What the profile cases share."""

    def argv_saves(self):
        """Each launch's /save, in order."""
        return [a["binds"]["/save"] for a in self.starts()]

    def add_profile(self, name):
        r = self.c.call("add_profile", name=name)
        self.assertTrue(r["ok"], r)
        return r["id"]

    def set_profile(self, pid):
        r = self.c.call("set_profile", id=pid)
        self.assertTrue(r["ok"], r)
        return r

    def error(self, cmd, **kw):
        r = self.c.call(cmd, **kw)
        self.assertFalse(r["ok"], r)
        self.assertTrue(r.get("detail"), r)
        return r["error"]

    def order(self):
        return [g["id"] for g in self.c.call("library")["games"]]

    def ids(self):
        return [p["id"] for p in self.c.call("profiles")["profiles"]]

    def restart(self):
        self.sup.kill()
        self.c = self.sup.start()

    def stamp(self, path, data):
        """A save with these bytes and a known mtime -> (bytes, mtime_ns)."""
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        os.utime(path, ns=(1_700_000_000_123_456_789,) * 2)
        return self.on_disk(path)

    def on_disk(self, path):
        return self.read(path), os.stat(path).st_mtime_ns

    def saves_dir(self, pid):
        return os.path.join(self.sup.dirs["saves"], pid)


class Profiles(ProfileCase):
    """Local profiles (milestone 017): each one's saves in saves/<id>/, its
    own history in each record, and the active one's in every reply. A
    console from milestone 016 becomes the first profile's, with nothing on
    disk moved."""

    def test_a_milestone_016_console_moves_over_untouched(self):
        a = self.install("/game.cmx")
        b = self.install("/other.cmx")
        self.sup.kill()
        os.remove(os.path.join(self.root, "profiles.json"))  # milestone 016 had none
        history = {"last_played": 1767225600.1234567, "playtime_s": 3725.37, "play_count": 7}
        for gid, fields in ((a, history), (b, {"last_played": None, "playtime_s": 0, "play_count": 0})):
            rec = self.sup.record(gid)
            del rec["played"]
            rec.update(fields)
            with open(os.path.join(self.sup.dirs["library"], gid, "game.json"), "w") as f:
                json.dump(rec, f)
        save = self.stamp(self.save_file(a), b"milestone 16 progress")
        self.c = self.sup.start()
        for _ in range(2):  # and again after another restart
            g = self.game(a)
            self.assertEqual({k: g[k] for k in history}, history)
            self.assertEqual((g["has_save"], g["save"]["bytes"], g["profile"]), (True, len(save[0]), "default"))
            games = self.c.call("library")["games"]
            self.assertEqual([x["id"] for x in games], [a, b])
            self.assertEqual({k: games[0][k] for k in history}, history)
            self.assertEqual([games[1][k] for k in history], [None, 0, 0])
            self.assertTrue(self.c.call("sync")["ok"])
            rec = self.sup.record(a)
            self.assertFalse(set(history) & set(rec), "the history isn't at the top any more")
            self.assertEqual(rec["played"], {"default": history})
            self.assertEqual(self.sup.record(b)["played"], {})
            self.assertEqual(self.on_disk(self.save_file(a)), save)
            self.assertEqual(os.listdir(self.sup.dirs["saves"]), ["default"])
            p = self.c.call("profiles")
            self.assertEqual([(x["id"], x["name"]) for x in p["profiles"]],
                             [("default", "Player 1")])
            self.assertEqual(p["active"], "default")
            self.restart()
        evs = self.sup.events()
        self.assertEqual(sorted(e["detail"] for e in evs if e["kind"] == "reconcile" and e["what"] == "history_moved"),
                         sorted([a, b]), "moved once")
        self.assertEqual(len([e for e in evs if e["kind"] == "profiles_created"]), 2)  # setUp's, and this one

    def test_migrates_letter_profiles_once(self):
        self.add_profile("Sam")
        self.assertTrue(self.c.call("sync")["ok"])
        self.sup.kill()
        data = self.sup.profiles()
        for profile in data["profiles"]:
            del profile["avatar"]
        with open(os.path.join(self.root, "profiles.json"), "w") as f:
            json.dump(data, f)
        self.c = self.sup.start()
        migrated = self.c.call("profiles")["profiles"]
        self.assertEqual(len({p["avatar"] for p in migrated}), 2)
        self.assertTrue(self.c.call("sync")["ok"])
        self.restart()
        self.assertEqual(self.c.call("profiles")["profiles"], migrated)

    def test_existing_profile_colours_are_retired(self):
        sam = self.add_profile("Sam")
        self.set_profile(sam)
        self.assertTrue(self.c.call("sync")["ok"])
        self.sup.kill()
        expected = self.sup.profiles()
        old = {**expected, "profiles": [dict(p, color=i) for i, p in enumerate(expected["profiles"])]}
        with open(os.path.join(self.root, "profiles.json"), "w") as f:
            json.dump(old, f)
        self.c = self.sup.start()
        self.assertEqual(self.c.call("profiles")["active"], sam)
        self.assertTrue(self.c.call("sync")["ok"])
        self.assertEqual(self.sup.profiles(), expected)

    def test_the_list_and_status(self):
        p = self.c.call("profiles")
        self.assertEqual((p["active"], p["max"]), ("default", 8))
        player, = p["profiles"]
        self.assertEqual((player["id"], player["name"]), ("default", "Player 1"))
        self.assertIn(player["avatar"], range(store.PROFILE_AVATARS))
        self.assertEqual(self.c.call("status")["profile"], "default")
        self.assertTrue(self.c.call("sync")["ok"])
        f = self.sup.profiles()
        self.assertEqual((f["version"], f["active"], [(x["id"], x["name"]) for x in f["profiles"]]),
                         (1, "default", [("default", "Player 1")]))
        self.assertIsInstance(f["profiles"][0]["created"], float)

    def test_add_and_edit(self):
        m = self.c.mark()
        sam = self.add_profile("  Sam ")
        self.assertRegex(sam, r"^p[0-9a-f]{8}$")
        ev = self.c.wait_event("profiles", m)
        first_avatar, sam_avatar = [p["avatar"] for p in ev["profiles"]]
        self.assertNotEqual(first_avatar, sam_avatar)
        self.assertEqual((ev["profiles"][1], ev["active"]),
                         ({"id": sam, "name": "Sam", "avatar": sam_avatar}, "default"))
        self.assertEqual(self.error("edit_profile", id=sam, avatar=True), "bad_avatar")
        self.assertEqual(self.error("add_profile", name="Kim", avatar=32), "bad_avatar")
        self.assertEqual(self.c.call("status")["profile"], "default", "adding doesn't switch")
        self.assertFalse(os.path.exists(self.saves_dir(sam)), "its saves directory comes with its first launch")
        for name in ("", "   ", "x" * 17, 5, None, "a\nb", "tab\there", "zero​width"):
            self.assertEqual(self.error("add_profile", name=name), "bad_name", name)
        for name in ("sam", " SAM", "player 1"):
            self.assertEqual(self.error("add_profile", name=name), "name_taken", name)
        self.add_profile("x" * 16)
        self.assertTrue(self.c.call("edit_profile", id=sam, name="Samantha", avatar=31)["ok"])
        self.assertTrue(self.c.call("edit_profile", id=sam, name="SAMANTHA")["ok"], "its own name, another case")
        self.assertEqual(self.error("edit_profile", id=sam, name="player 1"), "name_taken")
        self.assertEqual(self.error("edit_profile", id=sam, name="x" * 17), "bad_name")
        self.assertEqual(self.error("edit_profile", id="nobody", name="Kim"), "no_such_profile")
        self.assertEqual(self.c.call("profiles")["profiles"][:2],
                         [{"id": "default", "name": "Player 1", "avatar": first_avatar},
                          {"id": sam, "name": "SAMANTHA", "avatar": 31}])
        n = 0
        while len(self.ids()) < 8:
            n += 1
            self.add_profile(f"Kid {n}")
        self.assertEqual(self.error("add_profile", name="Ninth"), "too_many")
        ids = self.ids()
        self.assertEqual(len(set(ids)), 8)
        self.assertTrue(self.c.call("sync")["ok"])
        self.assertEqual([x["id"] for x in self.sup.profiles()["profiles"]], ids)
        self.restart()
        self.assertEqual(self.ids(), ids)
        evs = self.sup.events()
        self.assertEqual(len([e for e in evs if e["kind"] == "profile_added"]), 7)
        self.assertEqual(len([e for e in evs if e["kind"] == "profile_edited"]), 2)

    def test_two_profiles_keep_their_own_saves_and_history(self):
        a = self.install("/game.cmx")
        b = self.install("/other.cmx")
        sam = self.add_profile("Sam")
        mine = self.stamp(self.save_file(a), b"player 1's progress")
        hers = self.stamp(self.save_file(a, sam), b"sam's")
        self.assertEqual(self.order(), [b, a], "neither played: the newest first")
        self.launch_and_quit(b, 0.3)  # Player 1
        m = self.c.mark()
        r = self.set_profile(sam)
        self.assertEqual((r["active"], r["changed"]), (sam, True))
        self.assertTrue(self.c.events("library_changed", m, id=None))
        self.assertEqual(self.c.events("profiles", m)[-1]["active"], sam)
        self.assertEqual(self.c.call("status")["profile"], sam)
        g = self.game(b)
        self.assertEqual((g["last_played"], g["play_count"], g["playtime_s"], g["has_save"], g["profile"]),
                         (None, 0, 0, False, sam))
        g = self.game(a)
        self.assertEqual((g["has_save"], g["save"]["bytes"]), (True, len(hers[0])))
        self.launch_and_quit(a, 0.3)  # Sam
        self.assertEqual(self.order(), [a, b])
        self.assertEqual(self.argv_saves(), [self.sup.save_path(b), self.sup.save_path(a, sam)])
        self.assertEqual(self.read(self.save_file(a, sam)), b"fakesave")
        self.assertEqual(self.on_disk(self.save_file(a)), mine, "Player 1's save of it untouched")
        self.assertFalse(os.path.exists(self.sup.save_path(b, sam)))
        g = self.game(a)
        self.assertEqual(g["play_count"], 1)
        self.assertTrue(g["last_played"])
        self.assertGreater(g["playtime_s"], 0.2)
        r = self.set_profile("default")
        self.assertEqual(self.order(), [b, a])
        g = self.game(a)
        self.assertEqual((g["last_played"], g["play_count"], g["playtime_s"], g["save"]["bytes"]),
                         (None, 0, 0, len(mine[0])))
        g = self.game(b)
        self.assertEqual(g["play_count"], 1)
        self.assertGreater(g["playtime_s"], 0.2)
        self.assertTrue(self.c.call("sync")["ok"])
        self.assertEqual((set(self.sup.record(a)["played"]), set(self.sup.record(b)["played"])), ({sam}, {"default"}))
        self.assertEqual([e["profile"] for e in self.sup.events() if e["kind"] == "launch"], ["default", sam])
        self.assertEqual(self.set_profile("default")["changed"], False)

    def test_no_switch_while_theres_a_game(self):
        a = self.install("/game.cmx")
        sam = self.add_profile("Sam")
        set_fake_mode(self.root, "stall")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=a)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="launching"), self.sup.output())
        self.assertEqual(self.error("set_profile", id=sam), "game", "launching")
        self.assertTrue(self.c.call("quit")["cancelled"])
        self.assertIsNotNone(self.c.wait_event("state", m, 15, state="idle"))
        set_fake_mode(self.root, "run")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=a)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        r = self.c.call("set_profile", id=sam)
        self.assertEqual((r["ok"], r["error"], r["detail"]), (False, "game", "close the game first"))
        self.assertEqual(self.set_profile("default")["changed"], False)
        time.sleep(0.3)
        m = self.c.mark()
        self.assertTrue(self.c.call("restart")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.3)
        self.assertTrue(self.c.call("home")["ok"])
        self.assertEqual(self.error("set_profile", id=sam), "game", "paused")
        self.assertEqual(self.c.call("status")["profile"], "default")
        m = self.c.mark()
        self.c.call("quit")
        self.assertIsNotNone(self.c.wait_event("state", m, 15, state="idle"))
        self.assertEqual(self.set_profile(sam)["changed"], True)
        # Everything the game did is Player 1's: three launches (a cancel,
        # a launch and the restart's), two plays, its time and its save. The
        # cancel can come before bwrap has started, so the launches are the
        # supervisor's.
        self.assertEqual([e["save"] for e in self.sup.events() if e["kind"] == "launch"], [self.sup.save_path(a)] * 3)
        self.assertEqual(self.read(self.save_file(a)), b"fakesave")
        self.assertFalse(os.path.exists(self.saves_dir(sam)))
        g = self.game(a)
        self.assertEqual((g["play_count"], g["playtime_s"], g["has_save"]), (0, 0, False))
        self.assertTrue(self.c.call("sync")["ok"])
        played = self.sup.record(a)["played"]
        self.assertEqual(set(played), {"default"})
        self.assertEqual(played["default"]["play_count"], 2)
        self.assertGreater(played["default"]["playtime_s"], 0.4)

    def test_delete(self):
        original = self.c.call("profiles")["profiles"]
        a = self.install("/game.cmx")
        self.assertEqual(self.error("delete_profile", id="default"), "last_profile")
        sam, kim, lee = self.add_profile("Sam"), self.add_profile("Kim"), self.add_profile("Lee")
        for pid in ("default", sam, kim):
            self.set_profile(pid)
            self.launch_and_quit(a, 0.2)
        self.set_profile(sam)
        self.stamp(os.path.join(self.saves_dir(sam), "dev-probe", "save.bin"), b"a dev cart's")
        self.assertTrue(self.c.call("sync")["ok"])
        mine = self.on_disk(self.save_file(a, "default"))
        # Sam's game paused: Sam stays; another can go.
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=a)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.assertTrue(self.c.call("home")["ok"])
        self.assertEqual(self.error("delete_profile", id=sam), "game")
        r = self.c.call("delete_profile", id=kim)
        self.assertEqual((r["ok"], r["active"], r["saves_removed"]), (True, sam, True))
        r = self.c.call("delete_profile", id=lee)
        self.assertEqual((r["ok"], r["active"], r["saves_removed"]), (True, sam, False), "it never played")
        self.c.call("quit")
        self.assertIsNotNone(self.c.wait_event("state", m, 15, state="idle"))
        m = self.c.mark()
        r = self.c.call("delete_profile", id=sam)
        self.assertEqual((r["ok"], r["active"], r["saves_removed"]), (True, "default", True))
        ev = self.c.wait_event("profiles", m)
        self.assertEqual((ev["profiles"], ev["active"]), (original, "default"))
        self.assertTrue(self.c.events("library_changed", m, id=None))
        self.assertEqual(self.c.call("status")["profile"], "default")
        self.assertTrue(self.c.call("sync")["ok"])
        self.assertEqual(os.listdir(self.sup.dirs["saves"]), ["default"], "theirs gone, the trash emptied")
        self.assertEqual(self.on_disk(self.save_file(a)), mine)
        self.assertEqual(set(self.sup.record(a)["played"]), {"default"})
        self.assertEqual(self.game(a)["play_count"], 1)
        self.assertEqual([x["id"] for x in self.sup.profiles()["profiles"]], ["default"])
        for pid in (sam, "..", ".", "", "../default", "default/..", ".trash-x", None, 5, ["default"]):
            self.assertEqual(self.error("delete_profile", id=pid), "no_such_profile", pid)
        self.assertEqual(os.listdir(self.sup.dirs["saves"]), ["default"])
        self.assertEqual(self.on_disk(self.save_file(a)), mine)
        self.assertEqual([(e["id"], e["saves_removed"]) for e in self.sup.events() if e["kind"] == "profile_deleted"],
                         [(kim, True), (lee, False), (sam, True)])

    def test_a_restart_keeps_the_list_and_the_active_one(self):
        sam, kim = self.add_profile("Sam"), self.add_profile("Kim")
        self.assertTrue(self.c.call("edit_profile", id=sam, name="Samantha")["ok"])
        self.set_profile(kim)
        before = self.c.call("profiles")
        self.assertTrue(self.c.call("sync")["ok"])  # profiles.json, like a record, follows the reply
        self.restart()
        after = self.c.call("profiles")
        self.assertEqual((after["profiles"], after["active"]), (before["profiles"], kim))
        self.assertEqual(self.c.call("status")["profile"], kim)
        # Dev carts too: their saves are the active profile's.
        self.dev_cart()
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", cart="probe.cmx")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.6)
        self.c.call("quit")
        self.assertIsNotNone(self.c.wait_event("state", m, 15, state="idle"))
        dev = os.path.join(self.saves_dir(kim), "dev-probe")
        self.assertEqual(self.argv_saves(), [dev])
        self.assertEqual(self.read(os.path.join(dev, "save.bin")), b"fakesave")

    def test_a_list_that_cant_be_read_is_kept_and_made_again_from_the_saves(self):
        a = self.install("/game.cmx")
        sam = self.add_profile("Sam")
        self.set_profile(sam)
        self.launch_and_quit(a, 0.2)
        self.set_profile("default")
        self.launch_and_quit(a, 0.2)
        orphan = self.stamp(os.path.join(self.saves_dir("old-kid"), a, "save.bin"), b"a profile the list forgot")
        os.makedirs(os.path.join(self.saves_dir("not a profile id")))
        self.assertTrue(self.c.call("sync")["ok"])
        saves = {pid: self.on_disk(self.save_file(a, pid)) for pid in ("default", sam)}
        path = os.path.join(self.root, "profiles.json")
        ids = ["default"] + sorted([sam, "old-kid"])
        bad = (b'{"version": 1, "profi',
               json.dumps({"version": 1, "active": "default",
                           "profiles": [{"id": "../etc", "name": "X"}]}).encode())
        for n, junk in enumerate(bad, 1):
            self.sup.kill()
            with open(path, "wb") as f:
                f.write(junk)
            self.c = self.sup.start()
            self.assertEqual(self.read(f"{path}.bad-{n}"), junk)
            p = self.c.call("profiles")
            self.assertEqual([(x["id"], x["name"]) for x in p["profiles"]],
                             [(pid, f"Player {i + 1}") for i, pid in enumerate(ids)])
            self.assertEqual(p["active"], "default")
        self.restart()  # the list made again is a good one
        self.assertEqual(self.ids(), ids)
        self.assertFalse(os.path.exists(f"{path}.bad-3"))
        for pid, save in saves.items():
            self.assertEqual(self.on_disk(self.save_file(a, pid)), save)
        self.assertEqual(self.game(a)["play_count"], 1)
        self.set_profile(sam)
        g = self.game(a)
        self.assertEqual((g["play_count"], g["has_save"]), (1, True), "Sam's history and save, under Player 2")
        self.set_profile("old-kid")
        self.assertEqual(self.game(a)["save"]["bytes"], len(orphan[0]))
        rebuilt = [e for e in self.sup.events() if e["kind"] == "profiles_rebuilt"]
        self.assertEqual([e["skipped"] for e in rebuilt], [["not a profile id"]] * 2)


class ProfileCrash(ProfileCase):
    """A profile deleted with the console going down part way: its saves
    are back with it, or gone with it. COUCHMIX_TEST_FSYNC_GATE holds the
    store's writer."""

    def setUp(self):
        self.srv.clear()
        self.root = tempfile.mkdtemp(prefix="m3lib-prof-")
        self.gate = os.path.join(self.root, "fsync-gate")
        self.sup = Supervisor(self.root, runner=fake_runner(self.root), env={"COUCHMIX_TEST_FSYNC_GATE": self.gate})
        self.c = self.sup.start()

    def tearDown(self):
        if os.path.exists(self.gate):
            os.remove(self.gate)
        super().tearDown()

    def test_down_before_the_list_says_its_gone(self):
        a = self.install("/game.cmx")
        sam = self.add_profile("Sam")
        self.set_profile(sam)
        self.launch_and_quit(a, 0.2)
        self.assertTrue(self.c.call("sync")["ok"])
        hers = self.on_disk(self.save_file(a, sam))
        open(self.gate, "w").close()
        r = self.c.call("delete_profile", id=sam)
        self.assertEqual((r["ok"], r["active"], r["saves_removed"]), (True, "default", True))
        self.assertFalse(os.path.exists(self.saves_dir(sam)), "renamed aside at once")
        self.sup.kill()
        os.remove(self.gate)
        self.c = self.sup.start()
        self.assertEqual(self.ids(), ["default", sam])
        self.assertEqual(self.c.call("status")["profile"], sam)
        self.assertEqual(self.on_disk(self.save_file(a, sam)), hers)
        self.assertEqual(sorted(os.listdir(self.sup.dirs["saves"])), sorted(["default", sam]))
        self.assertEqual(self.game(a)["play_count"], 1)
        self.assertEqual([e["what"] for e in self.sup.events() if e["kind"] == "reconcile"
                          and e["what"].startswith("profile_")], ["profile_saves_restored"])

    def test_down_mid_delete_with_no_list_to_go_by(self):
        # The same, and then profiles.json missing or unreadable: the list
        # made from saves/ has the profile whose saves were renamed aside,
        # so they're put back rather than emptied.
        a = self.install("/game.cmx")
        sam = self.add_profile("Sam")
        self.set_profile(sam)
        self.launch_and_quit(a, 0.2)
        self.assertTrue(self.c.call("sync")["ok"])
        hers = self.on_disk(self.save_file(a, sam))
        open(self.gate, "w").close()
        self.assertTrue(self.c.call("delete_profile", id=sam)["ok"])
        self.sup.kill()
        os.remove(self.gate)
        os.remove(os.path.join(self.root, "profiles.json"))
        self.c = self.sup.start()
        self.assertEqual(self.ids(), ["default", sam])
        self.assertEqual(self.on_disk(self.save_file(a, sam)), hers)
        self.assertEqual(sorted(os.listdir(self.sup.dirs["saves"])), sorted(["default", sam]))

    def test_down_before_the_saves_went(self):
        a = self.install("/game.cmx")
        self.sup.kill()
        # A profile deleted, and profiles.json says so, but its saves not
        # yet: reconcile finishes. A game's own temp file in its saves is
        # the game's: left where it is.
        trash = os.path.join(self.sup.dirs["saves"], ".trash-p0123abcd-1700000000000000000")
        self.stamp(os.path.join(trash, a, "save.bin"), b"deleted")
        half = self.stamp(os.path.join(self.sup.save_path(a), "save.tmp"), b"half")
        mine = self.stamp(self.save_file(a), b"kept")
        self.c = self.sup.start()
        self.assertFalse(os.path.exists(trash))
        self.assertEqual(self.on_disk(os.path.join(self.sup.save_path(a), "save.tmp")), half)
        self.assertEqual(self.on_disk(self.save_file(a)), mine)
        self.assertEqual(self.ids(), ["default"])
        notes = [(e["what"], e["detail"]) for e in self.sup.events() if e["kind"] == "reconcile"]
        self.assertIn(("trash_emptied", "saves/" + os.path.basename(trash)), notes)


class Logs(Base):
    """Logs that survive restarts and stay bounded, with small limits."""
    extra = ("--log-max", "40K", "--runs-keep", "5", "--runs-max-bytes", "200K", "--frames-max", "1K",
             "--run-log-max", "100K")

    def runs(self):
        """By run number, then name: 027-old.log before 000031-x.log."""
        names = os.listdir(os.path.join(self.sup.dirs["results"], "runs"))
        return sorted(names, key=lambda n: (int(n.split("-")[0]) if n.split("-")[0].isdigit() else 0, n))

    def test_run_numbers_carry_on_across_a_restart(self):
        gid = self.install("/game.cmx")
        self.launch_and_quit(gid, run_for=0.2)
        self.sup.kill()
        self.c = self.sup.start()
        self.launch_and_quit(gid, run_for=0.2)
        logs = [n for n in self.runs() if n.endswith(".log")]
        self.assertEqual(logs, [f"000001-{gid}.log", f"000002-{gid}.log"])
        launches = [e for e in self.sup.events() if e["kind"] == "launch"]
        self.assertTrue(launches[-1]["log"].endswith(f"000002-{gid}.log"))

    def test_the_oldest_runs_go(self):
        d = os.path.join(self.sup.dirs["results"], "runs")
        os.makedirs(d, exist_ok=True)
        for n in range(1, 31):
            for ext in (".log", ".frames"):
                with open(os.path.join(d, f"{n:03d}-old{ext}"), "wb") as f:
                    f.write(b"x" * 100)
        with open(os.path.join(d, "notes.txt"), "w") as f:
            f.write("not a run")
        self.sup.kill()
        self.c = self.sup.start()  # picks the numbering up from 30
        gid = self.install("/game.cmx")
        m = self.c.mark()
        self.launch_and_quit(gid, run_for=0.3)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and len([n for n in self.runs() if n.endswith(".log")]) > 5:
            time.sleep(0.05)
        logs = [n for n in self.runs() if n.endswith(".log")]
        self.assertEqual(logs, ["027-old.log", "028-old.log", "029-old.log", "030-old.log", f"000031-{gid}.log"])
        self.assertIn("notes.txt", self.runs(), "only runs are pruned")
        pruned = [e for e in self.sup.events() if e["kind"] == "runs_pruned"]
        self.assertEqual((pruned[-1]["oldest"], pruned[-1]["newest"]), (1, 26))
        del m

    def test_and_no_more_than_runs_max_bytes(self):
        d = os.path.join(self.sup.dirs["results"], "runs")
        os.makedirs(d, exist_ok=True)
        for n in range(1, 4):
            with open(os.path.join(d, f"{n:06d}-big.frames"), "wb") as f:
                f.write(b"x" * 90 * 1024)  # 90K each: two fit in 200K
        self.sup.kill()
        self.c = self.sup.start()
        gid = self.install("/game.cmx")
        self.launch_and_quit(gid, run_for=0.3)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and "000001-big.frames" in self.runs():
            time.sleep(0.05)
        self.assertEqual([n for n in self.runs() if "big" in n], ["000002-big.frames", "000003-big.frames"])

    def test_frames_rotate_and_events_rotate(self):
        gid = self.install("/game.cmx")
        for i in range(400):
            self.c.call("mark", name="padding", n=i, pad="p" * 100)
        self.sup.sync_log()  # the log's thread has written them all
        res = self.sup.dirs["results"]
        self.assertTrue(os.path.exists(os.path.join(res, "events.jsonl.1")))
        self.assertLessEqual(os.path.getsize(os.path.join(res, "events.jsonl")), 40 * 1024)
        self.launch_and_quit(gid, run_for=2.5)  # about 100 frames of ~18 bytes
        frames = [n for n in self.runs() if ".frames" in n]
        self.assertEqual(frames, [f"000001-{gid}.frames", f"000001-{gid}.frames.1"])
        self.assertLessEqual(os.path.getsize(os.path.join(res, "runs", frames[0])), 1024)

    def test_a_chatty_games_log_is_cut_back_to_its_start(self):
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "chatty")  # 2 KB a frame, 120 KB a second
        self.launch_and_quit(gid, run_for=3.5)
        path = [e for e in self.sup.events() if e["kind"] == "launch"][-1]["log"]
        with open(path, "rb") as f:
            log = f.read()
        self.assertTrue(log.startswith(b"fake: a chatty game\n"), log[:80])
        self.assertIn(b"couchmix-supervisor: log cut back to its first", log)
        self.assertLess(len(log), 100 * 1024 + 130 * 1024 + 64 * 1024)
        self.assertTrue([e for e in self.sup.events() if e["kind"] == "run_log_cut"])
        self.assertEqual(self.game(gid)["last_run"]["reason"], "quit")

    def test_cut_during_a_long_load(self):
        # 64 KB every quarter second of a 3 s load, and no frame meanwhile:
        # the log is cut on the load's progress as on frames.
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "load_log")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        deadline = time.monotonic() + 5
        while not [e for e in self.sup.events() if e["kind"] == "loading"] and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(2.0)  # still loading
        evs = self.sup.events()
        loads = [e for e in evs if e["kind"] == "loading"]
        self.assertTrue(loads and loads[-1]["done"] < loads[-1]["total"], loads)
        self.assertTrue([e for e in evs if e["kind"] == "run_log_cut"], self.sup.output())
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.c.wait_event("terminated", m, 10)["reason"], "quit")


class SlowDisk(Base):
    """Every fsync in the supervisor held for 10 s, as on the Pi's SD card
    behind a big writeback (COUCHMIX_TEST_FSYNC_GATE): replies and the
    systemd watchdog ping go on, and a download waits for its record."""

    STALL = 10.0

    def setUp(self):
        self.srv.clear()
        self.root = tempfile.mkdtemp(prefix="m3lib-slow-")
        self.gate = os.path.join(self.root, "fsync-gate")
        self.notes = []
        self.notify = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.notify.bind(os.path.join(self.root, "notify"))
        threading.Thread(target=self.read_notify, daemon=True).start()
        self.sup = Supervisor(self.root, runner=fake_runner(self.root),
                              env={"COUCHMIX_TEST_FSYNC_GATE": self.gate,
                                   "NOTIFY_SOCKET": os.path.join(self.root, "notify")})
        self.c = self.sup.start()

    def read_notify(self):
        while True:
            try:
                data = self.notify.recv(256)
            except OSError:
                return
            self.notes.append((time.monotonic(), data.decode()))

    def tearDown(self):
        if os.path.exists(self.gate):
            os.remove(self.gate)
        super().tearDown()
        self.notify.close()

    def test_replies_and_the_watchdog_go_on_through_a_10s_fsync_stall(self):
        gid = self.install("/game.cmx")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        open(self.gate, "w").close()
        t0 = time.monotonic()
        big = self.add("/big.cmx")["id"]  # its record write is the first to stall
        since = self.c.mark()
        self.c.sock.sendall(b'{"cmd": "sync"}\n')
        took = []
        while time.monotonic() - t0 < self.STALL:
            for cmd, kw in (("status", {}), ("library", {}), ("game", {"id": big}), ("home", {}),
                            ("resume", {})):
                t = time.monotonic()
                r = self.c.call(cmd, timeout=5, **kw)
                took.append(time.monotonic() - t)
                self.assertTrue(r["ok"], (cmd, r))
            time.sleep(0.1)
        end = time.monotonic()
        # Still stalled: the new game's record isn't on disk, so its worker
        # hasn't started, and sync hasn't answered. Memory has the game.
        self.assertFalse(os.path.exists(os.path.join(self.sup.dirs["library"], big, "game.json")))
        self.assertEqual(self.game(big)["state"], "downloading")
        self.assertEqual([e["state"] for e in self.c.events("download", m, id=big)], ["connecting"])
        self.assertIsNone(self.c.wait(lambda x: x.get("reply_to") == "sync", since, 0))
        os.remove(self.gate)
        self.assertEqual(self.wait_download(big, m)["state"], "installed")
        self.assertIsNotNone(self.c.wait(lambda x: x.get("reply_to") == "sync", since, 10))

        pings = [t for t, note in self.notes if note == "WATCHDOG=1" and t0 <= t <= end]
        gaps = [b - a for a, b in zip([t0] + pings, pings + [end])]
        self.assertLess(max(took), 1.0, f"a reply took {max(took):.2f} s")
        self.assertGreaterEqual(len(pings), self.STALL - 2, f"{len(pings)} watchdog pings in {self.STALL} s")
        self.assertLess(max(gaps), 2.5, f"no watchdog ping for {max(gaps):.2f} s")
        self.c.call("quit")
        self.c.wait_event("terminated", m, 15)
        self.c.call("sync")
        self.assertEqual(self.sup.record(big)["state"], "installed")
        self.assertEqual(self.sup.played(gid)["play_count"], 1)
        print(f"\n  {self.STALL:.0f} s fsync stall: {len(took)} replies, slowest {max(took) * 1000:.0f} ms; "
              f"{len(pings)} watchdog pings, longest gap {max(gaps):.2f} s", file=sys.stderr)

    def test_reconcile_is_on_disk_before_the_first_reply(self):
        gid = self.install("/game.cmx")
        shutil.rmtree(self.sup.cart_path(gid))
        self.sup.kill()
        open(self.gate, "w").close()
        started = []
        t = threading.Thread(target=lambda: started.append(self.sup.start()), daemon=True)
        t.start()
        time.sleep(1.5)
        self.assertEqual(started, [], "it answered with reconcile's repair still queued")
        os.remove(self.gate)
        t.join(30)
        self.c = started[0]
        self.assertEqual(self.sup.record(gid)["state"], "not_installed")

    def test_sigterm_waits_for_whats_queued(self):
        gid = self.install("/game.cmx")
        self.write_save(gid)
        save = self.sup.save_path(gid)
        open(self.gate, "w").close()
        self.assertTrue(self.c.call("clear_save", id=gid)["ok"])
        big = self.add("/big.cmx")["id"]
        self.sup.proc.send_signal(signal.SIGTERM)
        time.sleep(1.0)
        self.assertIsNone(self.sup.proc.poll(), "it left with writes queued")
        os.remove(self.gate)
        self.assertEqual(self.sup.proc.wait(timeout=10), 0)
        self.assertTrue(os.path.exists(save + ".cleared-1"))
        self.assertTrue(self.sup.played(gid)["save_cleared_at"])
        self.assertEqual(self.sup.record(big)["state"], "downloading")
        # Stopping, it started no worker for the download it had queued.
        self.assertFalse([e for e in self.sup.events() if e["kind"] == "download_start" and e["id"] == big])
        self.c = self.sup.start()
        self.assertEqual(self.game(big)["error"]["kind"], "interrupted")


class SlowLog(Base):
    """Every append to the supervisor's logs (events.jsonl, a run's
    .frames) held for 3 s, as on the Pi under a 400 MB dd conv=fsync, where
    one waited 3.08 s (COUCHMIX_TEST_LOG_GATE): the heartbeat's reader went
    on reading a cooperatively paused game's P lines, so the watchdog left
    the game alone, and commands were answered meanwhile. Written inline,
    the reader stopped at the S line's log record, and the game was killed
    as hung: "no heartbeat while paused"."""
    extra = ("--heartbeat-deadline", "1.0")
    STALL = 3.0

    def setUp(self):
        self.srv.clear()
        self.root = tempfile.mkdtemp(prefix="m21-slowlog-")
        self.gate = os.path.join(self.root, "log-gate")
        self.sup = Supervisor(self.root, runner=fake_runner(self.root), extra=self.extra,
                              env={"COUCHMIX_TEST_LOG_GATE": self.gate})
        self.c = self.sup.start()

    def tearDown(self):
        if os.path.exists(self.gate):
            os.remove(self.gate)
        super().tearDown()

    def test_a_paused_game_isnt_killed_and_commands_answer(self):
        gid = self.install("/game.cmx")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.5)
        open(self.gate, "w").close()
        t0 = time.monotonic()
        took = []
        t = time.monotonic()
        self.assertTrue(self.c.call("home", timeout=5)["ok"])  # the game writes S, then a P every 0.25 s
        took.append(time.monotonic() - t)
        while time.monotonic() - t0 < self.STALL:
            t = time.monotonic()
            st = self.c.call("status", timeout=5)
            took.append(time.monotonic() - t)
            self.assertEqual(st["state"], "paused")
            time.sleep(0.2)
        # Still held: nothing of the pause is in the file yet.
        with open(os.path.join(self.sup.dirs["results"], "events.jsonl")) as f:
            self.assertNotIn('"runner_suspended"', f.read())
        os.remove(self.gate)
        self.sup.sync_log()
        time.sleep(1.5)  # past the heartbeat deadline again: still alive
        self.assertEqual(self.c.events("terminated", m), [])
        self.assertEqual(self.c.call("status")["state"], "paused")
        evs = self.sup.events()
        self.assertEqual([e for e in evs if e["kind"] == "kill"], [])
        self.assertEqual(len([e for e in evs if e["kind"] == "runner_suspended"]), 1)
        self.assertLess(max(took), 0.5, f"a reply took {max(took):.2f} s")
        m = self.c.mark()
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(0.5)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        print(f"\n  {self.STALL:.0f} s log stall: {len(took)} replies, slowest {max(took) * 1000:.0f} ms; "
              "the paused game lived", file=sys.stderr)

    def test_its_frames_reach_the_file_after_the_stall(self):
        """The .frames lines queued through a stall the game ends in are all
        there once it ends, and before the game's terminated goes out:
        wait_game waits (up to a second) for the heartbeat's reader, which
        closes .frames once the writer has caught up."""
        gid = self.install("/game.cmx")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        path = [e for e in self.sup.events() if e["kind"] == "launch"][-1]["frames"]

        def frames():
            with open(path) as f:
                return [int(line.split()[0]) for line in f if line.strip()]
        open(self.gate, "w").close()
        time.sleep(1.5)
        m = self.c.mark()
        self.assertTrue(self.c.call("quit")["ok"])
        # The stall ends half a second into the quit, after the game has gone.
        threading.Timer(0.5, lambda: os.path.exists(self.gate) and os.remove(self.gate)).start()
        self.assertEqual(self.ended(m)["reason"], "quit")
        at_end = frames()
        time.sleep(1.0)  # the stall is over by now, whenever terminated came
        self.assertEqual(frames(), at_end, "nothing more after terminated")
        self.assertEqual(at_end, list(range(1, len(at_end) + 1)))
        self.assertGreater(len(at_end), 60)


class EntryCap(Base):
    """The validator's one-file cap, 512 MiB since 2026-10-08 (256 MiB
    before), is the supervisor's for a dev cart unless --max-entry-bytes
    moves it."""

    def test_one_past_the_cap_doesnt_launch(self):
        big = cart(files=[("assets/big.bin", b"x")], compression=zipfile.ZIP_STORED)
        self.dev_cart("zz-past.cmx", patch_declared_size(big, "assets/big.bin", 513 * MiB))
        r = self.c.call("launch", cart="zz-past.cmx")
        self.assertEqual((r["reason"], r["detail"]),
                         ("cart_too_large", "'assets/big.bin' unpacks to 513 MiB; the limit is 512 MiB"))
        self.assertEqual(self.starts(), [])


class EntryCapMoved(Base):
    """--max-entry-bytes: the bench's big_loads check loads a 600 MiB asset
    with 600M. Here 2M, so a file at the cap is cheap to unpack."""
    extra = ("--max-entry-bytes", "2M")

    def test_a_file_at_the_cap_launches_and_one_past_it_doesnt(self):
        for name, size in (("zz-at.cmx", 2 * MiB), ("zz-past.cmx", 3 * MiB)):
            self.dev_cart(name, cart(files=[("assets/big.bin", bytes(size))]))
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", cart="zz-at.cmx")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"))
        self.c.call("quit")
        self.assertEqual(self.c.wait_event("terminated", m, 15)["reason"], "quit")
        r = self.c.call("launch", cart="zz-past.cmx")
        self.assertEqual((r["reason"], r["detail"]),
                         ("cart_too_large", "'assets/big.bin' unpacks to 3 MiB; the limit is 2 MiB"))


class Offline(Base):
    """No committed, matching grant means an offline launch. These protocol
    tests use fake bwrap; transparent setup is tested separately."""

    def set_network(self, gid, allow):
        return self.c.call("set_network", id=gid, allow=allow,
                           expected_policy_hash=self.game(gid)["network_policy_hash"])

    def last(self):
        return self.starts()[-1], [e for e in self.sup.events() if e["kind"] == "launch"][-1]

    def assert_offline(self):
        a, launch = self.last()
        self.assertIn("--unshare-net", a["flags"])
        self.assertNotIn("--share-net", a["flags"])
        self.assertEqual(launch["network"], "none")
        self.assertFalse([k for k in a["env"] if "proxy" in k.lower()], a["env"])

    def test_a_game_with_endpoints_is_offline(self):
        gid = self.install("/net.cmx")
        g = self.game(gid)
        self.assertEqual((g["domains"], g["endpoints"], g["network"]), ([], [ENDPOINT], None))
        row = next(r for r in self.c.call("library")["games"] if r["id"] == gid)
        self.assertEqual((row["domains"], row["network"]), ([], None))
        self.launch_and_quit(gid, run_for=0.2)
        self.assert_offline()

    def test_a_denied_game_is_offline(self):
        gid = self.install("/net.cmx")
        m = self.c.mark()
        r = self.set_network(gid, False)
        self.assertEqual((r["ok"], r["network"]), (True, "deny"))
        self.assertIsNotNone(self.c.wait_event("library_changed", m, id=gid))
        self.launch_and_quit(gid, run_for=0.2)
        self.assert_offline()

    def test_a_game_without_endpoints_is_offline_too(self):
        gid = self.install("/game.cmx")
        self.assertEqual(self.game(gid)["endpoints"], [])
        self.launch_and_quit(gid, run_for=0.2)
        self.assert_offline()

    def test_a_dev_cart_is_offline_too(self):
        self.dev_cart("net.cmx", net_cart("scores.example.com"))
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", cart="net.cmx")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.c.call("quit")
        self.c.wait_event("state", m, 15, state="idle")
        self.assert_offline()

    def test_the_answer_is_on_disk_and_survives_a_restart(self):
        gid = self.install("/net.cmx")
        r = self.set_network(gid, True)
        self.assertTrue(r["ok"], r)
        # The acknowledgement itself is the durability barrier: no sync.
        record = self.sup.record(gid)
        self.assertEqual(record["network"], "allow")
        self.assertEqual(record["network_grant_hash"], r["network_policy_hash"])
        self.sup.kill()
        self.c = self.sup.start()
        self.assertEqual(self.game(gid)["network"], "allow")
        self.assertEqual(self.game(gid)["network_grant_hash"], r["network_policy_hash"])

    def test_a_record_from_before_has_no_answer(self):
        gid = self.install("/net.cmx")
        self.c.call("sync")
        rec = self.sup.record(gid)
        del rec["network"]
        self.sup.kill()
        with open(os.path.join(self.sup.dirs["library"], gid, "game.json"), "w") as f:
            json.dump(rec, f)
        self.c = self.sup.start()
        self.assertIsNone(self.game(gid)["network"])

    def test_bad_requests(self):
        gid = self.install("/net.cmx")
        for allow in ("yes", 1, None):
            r = self.c.call("set_network", id=gid, allow=allow)
            self.assertEqual((r["ok"], r["error"]), (False, "bad_request"), allow)
        r = self.c.call("set_network", id="nope", allow=True)
        self.assertEqual((r["ok"], r["error"]), (False, "no_such_game"))
        self.assertIsNone(self.game(gid)["network"])

    def test_a_missing_or_stale_policy_hash_cannot_grant_access(self):
        gid = self.install("/net.cmx")
        for fields in ({}, {"expected_policy_hash": "sha256:old"}):
            r = self.c.call("set_network", id=gid, allow=True, **fields)
            self.assertEqual((r["ok"], r["error"]), (False, "policy_changed"))
            self.assertEqual(r["network_policy_hash"], self.game(gid)["network_policy_hash"])
        self.assertIsNone(self.game(gid)["network"])

    def test_not_while_it_runs(self):
        gid = self.install("/net.cmx")
        m = self.c.mark()
        self.c.call("launch", game=gid)
        self.c.wait_event("state", m, 20, state="running")
        r = self.set_network(gid, True)
        self.assertEqual((r["ok"], r["error"]), (False, "running"))
        self.c.call("quit")
        self.c.wait_event("state", m, 15, state="idle")
        self.assertIsNone(self.game(gid)["network"])

    def test_denial_while_running_is_acknowledged_without_stopping_the_game(self):
        gid = self.install("/net.cmx")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        r = self.set_network(gid, False)
        self.assertEqual((r["ok"], r["network"]), (True, "deny"))
        self.assertEqual(self.sup.record(gid)["network"], "deny")
        self.assertEqual(self.c.call("status")["state"], "running")
        self.c.call("quit")
        self.assertIsNotNone(self.c.wait_event("state", m, 15, state="idle"))
        self.assert_offline()

    def test_other_endpoints_ask_again(self):
        gid = self.install("/net.cmx")
        self.assertTrue(self.set_network(gid, True)["ok"])
        self.srv.put("/net.cmx", net_cart("scores.example.com", "chat.example.com"))
        try:
            self.c.call("uninstall", id=gid)
            m = self.c.mark()
            self.c.call("download", id=gid)
            self.assertEqual(self.wait_download(gid, m)["state"], "installed")
            g = self.game(gid)
            self.assertEqual(([e["host"] for e in g["endpoints"]], g["network"]),
                             (["chat.example.com", "scores.example.com"], None))
            self.assertIsNone(g["network_grant_hash"])
        finally:
            self.srv.put("/net.cmx", net_cart("scores.example.com"))

    def test_the_same_endpoints_keep_the_answer(self):
        gid = self.install("/net.cmx")
        self.assertTrue(self.set_network(gid, False)["ok"])
        self.c.call("uninstall", id=gid)
        m = self.c.mark()
        self.c.call("download", id=gid)
        self.assertEqual(self.wait_download(gid, m)["state"], "installed")
        self.assertEqual(self.game(gid)["network"], "deny")


class Restart(Base):
    def restart(self):
        self.sup.kill()
        self.c = self.sup.start()

    def rewrite(self, gid, **fields):
        rec = {**self.sup.record(gid), **fields}
        with open(os.path.join(self.sup.dirs["library"], gid, "game.json"), "w") as f:
            json.dump(rec, f)

    def runtime_of(self, gid, runtime):
        """The record's validation as for a cart built for runtime."""
        v = self.sup.record(gid)["validation"]
        return {**v, "manifest": {**v["manifest"], "runtime": runtime}}

    @unittest.skipUnless(os.path.exists("/proc/self/stat"),
                         "the supervisor finds an orphaned worker through /proc (Linux only)")
    def test_killed_mid_download_becomes_interrupted(self):
        self.srv.always("/big.cmx", {"rate": MiB})
        m = self.c.mark()
        gid = self.add("/big.cmx")["id"]
        self.c.wait(lambda e: e.get("event") == "download" and e.get("got", 0) > 300_000, m, 15)
        worker = self.sup.children()
        self.restart()
        # The old worker is gone, not racing the new supervisor.
        for pid in worker:
            self.assertFalse(store.pid_alive(pid))
        g = self.game(gid)
        self.assertEqual((g["state"], g["error"]["kind"], g["error"]["retryable"]), ("failed", "interrupted", True))
        self.assertGreater(g["partial"]["got"], 300_000)
        self.srv.always("/big.cmx", None)
        m = self.c.mark()
        self.c.call("download", id=gid)
        self.assertEqual(self.wait_download(gid, m)["state"], "installed")
        self.assertTrue(self.srv.requests("/big.cmx")[-1]["range"])

    @unittest.skipUnless(os.path.exists("/proc/self/stat"), "finds workers through /proc (Linux only)")
    def test_a_worker_the_pidfile_doesnt_name_is_reaped(self):
        # A supervisor killed between starting a worker and writing the
        # pidfile leaves one running that only its command line names.
        self.srv.always("/big.cmx", {"rate": MiB // 4})
        self.sup.kill()
        url = urls.normalize(self.url("/big.cmx"))
        gid = urls.game_id(url)
        os.makedirs(os.path.join(self.sup.dirs["library"], gid))
        worker = subprocess.Popen([sys.executable, "-B", os.path.join(CONSOLE, "library", "fetch.py"),
                                   "--url", url, "--id", gid, "--library", self.sup.dirs["library"],
                                   "--downloads", self.sup.dirs["downloads"], "--reserve", "0", "--allow-private"],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            time.sleep(0.5)
            self.assertIsNone(worker.poll())
            self.c = self.sup.start()
            self.assertEqual(worker.wait(timeout=5), -signal.SIGKILL)
        finally:
            if worker.poll() is None:
                worker.kill()

    def test_a_game_left_running_is_stopped_at_the_next_start(self):
        """A supervisor that died with a game running: the game plays on
        (it doesn't die of its heartbeat's EPIPE), and the next supervisor
        sends it SIGTERM (it saves, as on a quit), from the pidfile, then
        its jail SIGKILL."""
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "save_on_quit")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("game") and time.monotonic() < deadline:
            time.sleep(0.05)
        left = self.sup.pidfile()
        self.sup.kill()
        self.assertTrue(alive(left["game"]), "a game outlives its supervisor")
        self.assertFalse(os.path.exists(self.save_file(gid)))
        self.c = self.sup.start()
        self.assertEqual([p for p in (left["bwrap"], left["jail"], left["game"]) if alive(p)], [])
        self.assertTrue(os.path.exists(self.save_file(gid)), "a SIGTERM, which it saved on, not a SIGKILL")
        self.assertEqual(self.read(self.save_file(gid)), b"quitsave")
        reaped = [e for e in self.sup.events() if e["kind"] == "reap_stale"]
        self.assertEqual([(e["pid"], e["game_pid"]) for e in reaped], [(left["bwrap"], left["game"])])
        self.assertIsNone(self.sup.pidfile())
        self.assertEqual(self.c.call("status")["state"], "idle")

    def test_a_game_left_before_its_pid_was_known_is_stopped_too(self):
        """The supervisor died moments into a launch, before bwrap said its
        jail's pid: the pidfile has bwrap's alone. The game is in bwrap's
        process group, which the next supervisor stops; bwrap's pid alone
        would leave the jail running with nothing to stop it (without a
        scope: the sim, a dev console)."""
        gid = self.install("/game.cmx")
        set_fake_mode(self.root, "slow_info")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="launching"))
        deadline = time.monotonic() + 5
        while not fake_pids(self.root) and time.monotonic() < deadline:
            time.sleep(0.05)
        left = self.sup.pidfile()
        self.assertEqual((left["game"], left["jail"]), (0, 0))
        self.sup.kill()
        [pids] = fake_pids(self.root)
        self.assertTrue(alive(pids["game"]))
        self.c = self.sup.start()
        self.assertEqual([p for p in (left["bwrap"], pids["jail"], pids["game"]) if alive(p)], [])
        reaped = [e for e in self.sup.events() if e["kind"] == "reap_stale"]
        self.assertEqual([(e["pid"], e["game_pid"]) for e in reaped], [(left["bwrap"], 0)])

    def test_stale_files_go(self):
        gid = self.install("/game.cmx")
        lib, dl = self.sup.dirs["library"], self.sup.dirs["downloads"]
        junk = [os.path.join(lib, gid, "game.json.tmp-999"), os.path.join(lib, gid, "installed.json.tmp-7"),
                os.path.join(dl, "ffffffffffffffff.part"), os.path.join(dl, "ffffffffffffffff.json"),
                os.path.join(dl, gid + ".json.tmp-1")]
        for j in junk:
            open(j, "w").close()
        os.makedirs(os.path.join(lib, gid, "root.part", "bin"))  # a worker's, cut off as it unpacked
        os.makedirs(os.path.join(lib, ".trash-x-1", "sub"))
        os.makedirs(os.path.join(lib, "0123456789abcdef"))  # an add cut off before game.json
        self.write_save(gid)
        own = os.path.join(self.sup.save_path(gid), "save.tmp")  # the game's own, mid-write
        open(own, "w").close()
        self.restart()
        for j in junk + [os.path.join(lib, gid, "root.part")]:
            self.assertFalse(os.path.exists(j), j)
        self.assertFalse(os.path.exists(os.path.join(lib, ".trash-x-1")))
        self.assertFalse(os.path.exists(os.path.join(lib, "0123456789abcdef")))
        self.assertEqual(self.read(self.save_file(gid)), b"precious progress")
        self.assertTrue(os.path.exists(own), "a game's saves are its own")
        self.assertEqual(self.game(gid)["state"], "installed")

    def test_a_wasm_cart_from_before_is_taken_out(self):
        """A console that played wasmcart carts: each cart.wasc goes at the
        first start, its game not installed (Download judges what its URL
        serves now), its saves and history kept."""
        gid = self.install("/game.cmx")
        self.write_save(gid)
        self.sup.kill()
        d = os.path.join(self.sup.dirs["library"], gid)
        shutil.rmtree(os.path.join(d, "root"))
        os.remove(os.path.join(d, "installed.json"))
        with open(os.path.join(d, "cart.wasc"), "wb") as f:
            f.write(b"PK\x03\x04 an old wasm cart")
        self.c = self.sup.start()
        self.assertEqual(sorted(os.listdir(d)), ["game.json"])
        g = self.game(gid)
        self.assertEqual((g["state"], g["has_save"]), ("not_installed", True))
        self.assertIn(("wasm_cart_removed", gid),
                      [(e["what"], e["detail"]) for e in self.sup.events() if e["kind"] == "reconcile"])

    def test_an_install_the_record_doesnt_know_is_adopted(self):
        # The worker put the tree and its installed.json in place and the
        # supervisor died before writing the record.
        gid = self.install("/game.cmx")
        self.rewrite(gid, state="downloading", sha256=None, size=None)
        self.restart()
        g = self.game(gid)
        self.assertEqual(g["state"], "installed")
        self.assertEqual((g["size"], g["sha256"]), (len(cart()), hashlib.sha256(cart()).hexdigest()))

    def test_an_install_for_a_runtime_this_console_lacks_is_taken_out(self):
        # An install the record doesn't know is taken from its
        # installed.json, judged again only for its format and runtime.
        gid = self.install("/game.cmx")
        self.rewrite(gid, state="failed")
        path = os.path.join(self.sup.dirs["library"], gid, "installed.json")
        with open(path) as f:
            inst = json.load(f)
        inst["validation"]["manifest"]["runtime"] = "couchmix-2"
        with open(path, "w") as f:
            json.dump(inst, f)
        self.restart()
        g = self.game(gid)
        self.assertFalse(os.path.exists(self.sup.cart_path(gid)))
        self.assertEqual((g["state"], g["unplayable"]["reason"], g["unplayable"]["detail"]),
                         ("unplayable", "runtime_unsupported", OTHER_RUNTIME))

    def test_an_installed_game_for_another_runtime_is_refused_at_start(self):
        # Installed by a console that had that runtime: out at the first
        # start on this one, with the reason, before anyone presses Play.
        # Its save stays.
        gid = self.install("/game.cmx")
        self.rewrite(gid, validation=self.runtime_of(gid, "couchmix-2"))
        self.write_save(gid)
        self.restart()
        g = self.game(gid)
        self.assertFalse(os.path.exists(self.sup.cart_path(gid)))
        self.assertEqual((g["state"], g["unplayable"]["reason"], g["unplayable"]["source"]),
                         ("unplayable", "runtime_unsupported", "validation"))
        self.assertEqual(g["unplayable"]["detail"], OTHER_RUNTIME)
        self.assertEqual(self.read(self.save_file(gid)), b"precious progress")
        self.assertIn(("runtime_now_refused", gid),
                      [(e["what"], e["detail"]) for e in self.sup.events() if e["kind"] == "reconcile"])

    def test_a_runtime_refusal_this_console_can_play_now_is_lifted(self):
        gid = self.install("/game.cmx")
        shutil.rmtree(self.sup.cart_path(gid))
        then = "built for runtime couchmix-1; this console has couchmix-0"
        self.rewrite(gid, state="unplayable", installed_at=None, size=None, sha256=None,
                     unplayable={"reason": "runtime_unsupported", "detail": then, "source": "validation", "at": 1},
                     error={"kind": "invalid_cart", "retryable": False, "reason": "runtime_unsupported",
                            "detail": then})
        self.restart()
        g = self.game(gid)
        self.assertEqual((g["state"], g["unplayable"], g["error"]), ("not_installed", None, None))
        m = self.c.mark()
        self.assertTrue(self.c.call("download", id=gid)["ok"])
        self.assertEqual(self.wait_download(gid, m)["state"], "installed")

    def test_a_runtime_refusal_is_worded_again(self):
        gid = self.install("/game.cmx")
        shutil.rmtree(self.sup.cart_path(gid))
        then = "made for couchmix-2, which this console can't run"
        self.rewrite(gid, state="unplayable", installed_at=None, validation=self.runtime_of(gid, "couchmix-2"),
                     unplayable={"reason": "runtime_unsupported", "detail": then, "source": "validation", "at": 1},
                     error={"kind": "invalid_cart", "retryable": False, "reason": "runtime_unsupported",
                            "detail": then})
        self.restart()
        g = self.game(gid)
        self.assertEqual((g["state"], g["unplayable"]["reason"], g["unplayable"]["detail"]),
                         ("unplayable", "runtime_unsupported", OTHER_RUNTIME))
        self.assertEqual((g["error"]["kind"], g["error"]["reason"], g["error"]["detail"]),
                         ("invalid_cart", "runtime_unsupported", OTHER_RUNTIME))

    def refused_then(self, name, reason, detail):
        """A game refused at its download (no tree kept), for this reason."""
        self.srv.put(f"/{name}.cmx", cart(manifest={**DEFAULT_MANIFEST, "name": name}))
        gid = self.install(f"/{name}.cmx")
        shutil.rmtree(self.sup.cart_path(gid))
        self.rewrite(gid, state="unplayable", installed_at=None, size=None, sha256=None,
                     unplayable={"reason": reason, "detail": detail, "source": "validation", "at": 1},
                     error={"kind": "invalid_cart", "retryable": False, "reason": reason, "detail": detail})
        return gid

    def test_a_cart_refused_by_an_old_rule_can_be_downloaded_now(self):
        # Refused before 2026-10-08 for an asset over 256 MiB, or for a
        # wasm cart's reason no rule gives now: Download, not only Delete,
        # and it's judged again.
        lifted = [self.refused_then(f"lifted{i}", reason, detail) for i, (reason, detail) in enumerate((
            ("file_too_large", "'assets/video.bin' unpacks to 300 MiB; the limit is 256 MiB"),
            ("wasm_bad_import", "cart.wasm imports from 'wasi', which this console doesn't provide"),
            ("abi_unsupported", "built for wasmcart ABI 3; this console plays ABI 4")))]
        # Refused by today's rules too: left as they are.
        kept = {self.refused_then(f"kept{i}", reason, detail): detail for i, (reason, detail) in enumerate((
            ("file_too_large", "'assets/video.bin' unpacks to 600 MiB; the limit is 256 MiB"),
            ("file_too_large", "'assets/video.bin' unpacks to 513 MiB; the limit is 512 MiB"),
            ("static_binary", "the program bin/game is statically linked")))}
        self.restart()
        for gid in lifted:
            g = self.game(gid)
            self.assertEqual((g["state"], g["unplayable"], g["error"]), ("not_installed", None, None), gid)
        for gid, detail in kept.items():
            g = self.game(gid)
            self.assertEqual((g["state"], g["unplayable"]["detail"], g["error"]["detail"]),
                             ("unplayable", detail, detail))
        notes = [(e["what"], e["detail"]) for e in self.sup.events() if e["kind"] == "reconcile"]
        self.assertIn(("refusal_lifted", f"{lifted[1]}: wasm_bad_import"), notes)
        m = self.c.mark()
        self.assertTrue(self.c.call("download", id=lifted[2])["ok"])
        self.assertEqual(self.wait_download(lifted[2], m)["state"], "installed")
        self.assertEqual(self.game(lifted[2])["runtime"], "couchmix-1")

    def test_the_supervisors_refusal_survives_a_restart(self):
        # A game that needs a library the console doesn't have: refused on
        # Play. After a restart it's still refused, with the same sentence,
        # not installed again until the next Play.
        gid = self.install("/game.cmx")
        self.write_save(gid)
        set_fake_mode(self.root, "missing_library")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertEqual(self.ended(m)["reason"], "missing_library")
        self.assertTrue(self.c.call("sync")["ok"])
        self.restart()
        g = self.game(gid)
        self.assertEqual((g["state"], g["unplayable"]["reason"], g["unplayable"]["source"],
                          g["unplayable"]["detail"]),
                         ("unplayable", "missing_library", "runner",
                          "the console doesn't have libfoo.so.1, which the game needs"))
        r = self.c.call("launch", game=gid)
        self.assertEqual((r["ok"], r["reason"]), (False, "unplayable"))
        self.assertEqual(self.read(self.save_file(gid)), b"precious progress")
        self.assertTrue(os.path.exists(self.sup.cart_path(gid)))
        self.assertNotIn("cart_adopted", [e["what"] for e in self.sup.events() if e["kind"] == "reconcile"])

    def test_a_runtime_refusal_on_play_is_judged_again(self):
        # Refused for its runtime on Play, by a console that lacked it, and
        # this one has it: installed again at start.
        gid = self.install("/game.cmx")
        self.rewrite(gid, state="unplayable", unplayable={
            "reason": "runtime_unsupported", "detail": "built for runtime couchmix-1; this console has couchmix-0",
            "source": "runner", "at": 1})
        self.restart()
        g = self.game(gid)
        self.assertEqual((g["state"], g["unplayable"]), ("installed", None))

    def test_worker_killed_after_its_rename_is_adopted(self):
        # The worker put the tree in place and died before its last line
        # (the SIGKILL after a cancel's grace, the OOM killer). The game
        # used to sit there, neither playable nor downloadable.
        self.sup.cleanup()
        wrapper = os.path.join(self.root, "dies-before-the-end")
        with open(wrapper, "w") as f:
            f.write(DIES_BEFORE_THE_END)
        os.chmod(wrapper, 0o755)
        self.sup = Supervisor(self.root, runner=fake_runner(self.root), extra=["--fetch-python", wrapper])
        self.c = self.sup.start()
        m = self.c.mark()
        gid = self.add("/game.cmx")["id"]
        ev = self.wait_download(gid, m)
        self.assertEqual(ev["state"], "installed", ev)
        g = self.game(gid)
        self.assertEqual(g["state"], "installed")
        self.assertEqual(g["sha256"], hashlib.sha256(cart()).hexdigest())
        self.assertEqual(self.launch_and_quit(gid, 0.2)["reason"], "quit")

    def test_odd_records_dont_stop_a_start(self):
        # A record from before a field existed gets its default; one that
        # isn't a record (valid JSON, wrong shape) is left alone, and the
        # supervisor still starts.
        old = self.install("/game.cmx")
        rec = self.sup.record(old)
        for k in ("redirects", "insecure", "save_set_aside_at", "last_played", "added", "endpoints", "runtime"):
            rec.pop(k, None)
        with open(os.path.join(self.sup.dirs["library"], old, "game.json"), "w") as f:
            json.dump(rec, f)
        odd = os.path.join(self.sup.dirs["library"], "00000000000000aa")
        os.makedirs(odd)
        with open(os.path.join(odd, "game.json"), "w") as f:
            f.write("[]")
        wrong = os.path.join(self.sup.dirs["library"], "00000000000000bb")
        os.makedirs(wrong)
        with open(os.path.join(wrong, "game.json"), "w") as f:
            json.dump({**rec, "id": "00000000000000bb"}, f)  # someone else's URL
        self.restart()
        lib = self.c.call("library")
        self.assertEqual([g["id"] for g in lib["games"]], [old])
        self.assertEqual(self.game(old)["state"], "installed")
        self.assertTrue(os.path.exists(odd))

    def test_record_whose_tree_is_missing(self):
        gid = self.install("/game.cmx")
        shutil.rmtree(self.sup.cart_path(gid))
        self.restart()
        self.assertEqual(self.game(gid)["state"], "not_installed")

    def test_sigterm_is_a_clean_stop(self):
        gid = self.install("/game.cmx")
        self.sup.kill(signal.SIGTERM)
        self.assertEqual(self.sup.proc.returncode, 0)
        self.c = self.sup.start()
        self.assertEqual(self.game(gid)["state"], "installed")


@unittest.skipUnless(jail_works(), "needs the real jail: bwrap with user namespaces, python3-seccomp, the shim, "
                                   "and cc with SDL2 (the sim, as run-library-tests.sh starts it)")
class RealJail(Base):
    """The real bwrap, the shim and countcart: a real SDL2 cart that counts
    its frames in /save/counter, saving every 30 frames and on quit."""
    runner = "bwrap"

    def setUp(self):
        super().setUp()
        self.srv.put("/countcart.cmx", countcart())

    def counter(self, gid, profile="default"):
        n = countcart_count(self.sup.save_path(gid, profile))
        self.assertIsNotNone(n, "no save")
        return n

    def test_a_library_game_saves_under_saves(self):
        gid = self.install("/countcart.cmx")
        m = self.c.mark()
        term = self.launch_and_quit(gid, run_for=2.5)
        self.assertEqual(term["reason"], "quit", self.sup.output())
        first = self.counter(gid)
        self.assertGreater(first, 10)
        # The shim's I line, and the watcher's saved events: every 30
        # frames, so a few.
        self.assertEqual([e["cart"] for e in self.c.events("loaded", m)], [gid])
        self.assertGreaterEqual(len(self.c.events("saved", m, game=gid)), 2)
        g = self.game(gid)
        self.assertEqual((g["save_size"], g["save"]["state"]), (64 * MiB, "saved"))
        self.assertTrue(self.c.call("sync")["ok"])  # else the record's temp file may be there
        self.assertEqual(sorted(os.listdir(os.path.join(self.sup.dirs["library"], gid))),
                         ["game.json", "installed.json", "root"])
        # A shorter second run that still ends higher: the save was loaded.
        self.launch_and_quit(gid, run_for=0.8)
        second = self.counter(gid)
        self.assertGreater(second, first)
        log = [e for e in self.sup.events() if e["kind"] == "launch"][-1]["log"]
        with open(log) as f:
            self.assertIn(f"countcart: from {first}\n", f.read())

    def test_its_save_on_quit_is_said(self):
        # Under 30 frames: countcart's one save is the one on quit.
        gid = self.install("/countcart.cmx")
        m = self.c.mark()
        self.assertEqual(self.launch_and_quit(gid, run_for=0.2)["reason"], "quit")
        n = self.counter(gid)
        self.assertLess(n, 30)
        self.assertIsNotNone(self.c.wait_event("saved", m, 3, game=gid), self.sup.output())
        self.assertEqual(len(self.c.events("saved", m, game=gid)), 1)

    def test_uninstall_reinstall_keeps_playing_from_the_save(self):
        gid = self.install("/countcart.cmx")
        self.launch_and_quit(gid, run_for=1.5)
        before = self.counter(gid)
        self.c.call("uninstall", id=gid)
        self.assertEqual(self.counter(gid), before)
        m = self.c.mark()
        self.c.call("download", id=gid)
        self.assertEqual(self.wait_download(gid, m)["state"], "installed")
        self.launch_and_quit(gid, run_for=0.5)
        self.assertGreater(self.counter(gid), before)

    def test_a_save_survives_a_force_quit(self):
        gid = self.install("/countcart.cmx")
        m = self.c.mark()
        self.c.call("launch", game=gid)
        self.c.wait_event("state", m, 20, state="running")
        time.sleep(2.0)  # a save every 30 frames: several
        self.c.call("force_quit")
        self.assertEqual(self.ended(m)["reason"], "force_quit")
        self.assertGreater(self.counter(gid), 0)

    def test_the_jail_and_its_pids(self):
        gid = self.install("/countcart.cmx")
        m = self.c.mark()
        r = self.c.call("launch", game=gid)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("game") and time.monotonic() < deadline:
            time.sleep(0.05)
        p = self.sup.pidfile()
        self.assertEqual(p["bwrap"], r["pid"])
        self.assertEqual((parent_of(p["jail"]), parent_of(p["game"])), (p["bwrap"], p["jail"]))
        with open(f"/proc/{p['game']}/cmdline", "rb") as f:
            self.assertEqual(f.read().split(b"\0")[0], b"/app/bin/game")
        # Its own network namespace, with nothing in it but loopback (and
        # the kernel's fallback tunnels a new namespace gets, down).
        self.assertNotEqual(os.readlink(f"/proc/{p['game']}/ns/net"), os.readlink("/proc/self/ns/net"))
        with open(f"/proc/{p['game']}/net/dev") as f:
            ifaces = {line.split(":")[0].strip() for line in f.readlines()[2:]}
        self.assertIn("lo", ifaces)
        self.assertLessEqual(ifaces - {"lo"}, FALLBACK_TUNNELS, ifaces)
        with open(f"/proc/{p['game']}/environ", "rb") as f:
            env = dict(kv.split(b"=", 1) for kv in f.read().split(b"\0") if b"=" in kv)
        self.assertEqual((env[b"HOME"], env[b"COUCHMIX_SAVE_DIR"]), (b"/save", b"/save"))
        self.assertTrue(env[b"LD_PRELOAD"].endswith(b"couchmix-shim.so"), env)
        self.c.call("force_quit")
        self.assertEqual(self.ended(m)["reason"], "force_quit")
        deadline = time.monotonic() + 3
        while any(alive(x) for x in (p["bwrap"], p["jail"], p["game"])) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual([x for x in (p["bwrap"], p["jail"], p["game"]) if alive(x)], [])

    def test_a_game_left_running_saves_as_the_next_supervisor_stops_it(self):
        """The supervisor killed with a game running: the shim's heartbeat
        stops, not the game, and the next supervisor's SIGTERM is SDL's
        quit, so the game saves as it goes."""
        gid = self.install("/countcart.cmx")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("game") and time.monotonic() < deadline:
            time.sleep(0.05)
        left = self.sup.pidfile()
        log = [e for e in self.sup.events() if e["kind"] == "launch"][-1]["log"]
        self.sup.kill()
        time.sleep(1.0)  # frames meanwhile, each a write to a heartbeat nobody reads
        self.assertTrue(alive(left["game"]), "the game plays on without its supervisor")
        self.c = self.sup.start()
        self.assertEqual([p for p in (left["bwrap"], left["jail"], left["game"]) if alive(p)], [])
        with open(log) as f:
            quit_at = [line.split()[-1] for line in f if line.startswith("countcart: quit at ")]
        self.assertEqual(len(quit_at), 1, "it saved on SDL's quit")
        self.assertEqual(self.counter(gid), int(quit_at[0]))
        self.assertIsNone(self.sup.pidfile())

    def test_bwrap_killed_alone_takes_its_jail_with_it(self):
        gid = self.install("/countcart.cmx")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("game") and time.monotonic() < deadline:
            time.sleep(0.05)
        left = self.sup.pidfile()
        os.kill(left["bwrap"], signal.SIGKILL)
        self.assertEqual(self.ended(m)["detail"], "signal SIGKILL")
        deadline = time.monotonic() + 3
        while any(alive(p) for p in (left["jail"], left["game"])) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual([p for p in (left["jail"], left["game"]) if alive(p)], [])

    def test_coop_pause_through_the_shim(self):
        gid = self.install("/countcart.cmx")
        m = self.c.mark()
        self.c.call("launch", game=gid)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.5)
        self.assertTrue(self.c.call("home")["ok"])
        time.sleep(3.0)  # past the heartbeat deadline (2 s): the shim's P lines
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        sus = [e for e in self.sup.events() if e["kind"] == "runner_suspended"]
        self.assertEqual(len(sus), 1, self.sup.output())
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(1.0)
        self.assertEqual(len([e for e in self.sup.events() if e["kind"] == "runner_resumed"]), 1)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        self.assertGreater(self.counter(gid), sus[0]["frame"], "it played on after the pause")

    def test_sigstop_stops_the_whole_jail(self):
        self.assertTrue(self.c.call("set_pause_mode", mode="sigstop")["ok"])
        gid = self.install("/countcart.cmx")
        m = self.c.mark()
        self.c.call("launch", game=gid)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("game") and time.monotonic() < deadline:
            time.sleep(0.05)
        p = self.sup.pidfile()
        everyone = (p["bwrap"], p["jail"], p["game"])
        self.assertTrue(self.c.call("home")["ok"])
        time.sleep(0.3)
        self.assertEqual([proc_state(x) for x in everyone], ["T"] * 3)
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(0.3)
        self.assertNotIn("T", [proc_state(x) for x in everyone])
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")

    def test_dev_carts(self):
        # The bench's checks: three crashes block the cart until reset, a
        # cart that isn't a zip is "malformed", one too big is too large,
        # list shows them.
        self.dev_cart("crash.cmx", countcart("--crash-at", "20"))
        self.dev_cart("save.cmx", countcart())
        reasons = []
        for _ in range(3):
            m = self.c.mark()
            self.assertTrue(self.c.call("launch", cart="crash.cmx")["ok"])
            term = self.ended(m)
            reasons.append((term["reason"], term["detail"]))
        self.assertEqual(reasons, [("crashed", "signal SIGSEGV")] * 3)
        self.assertEqual(self.c.call("launch", cart="crash.cmx")["reason"], "repeated_failures")
        self.c.call("reset_failures", cart="crash.cmx")
        self.dev_cart("zz-malformed.cmx", b"this is not a zip")
        self.assertEqual(self.c.call("launch", cart="zz-malformed.cmx")["reason"], "malformed")
        big = cart(files=[("assets/big.bin", b"x")], compression=zipfile.ZIP_STORED)
        self.dev_cart("zz-big.cmx", patch_declared_size(big, "assets/big.bin", 513 * MiB))
        r = self.c.call("launch", cart="zz-big.cmx")
        self.assertEqual((r["reason"], r["detail"]),
                         ("cart_too_large", "'assets/big.bin' unpacks to 513 MiB; the limit is 512 MiB"))
        os.unlink(os.path.join(self.sup.dirs["carts"], "zz-big.cmx"))
        self.assertEqual(self.c.call("list")["carts"], ["crash.cmx", "save.cmx", "zz-malformed.cmx"])
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", cart="save.cmx")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"))
        self.c.call("quit")
        self.assertEqual(self.c.wait_event("terminated", m, 15)["reason"], "quit")
        launch = [e for e in self.sup.events() if e["kind"] == "launch"][-1]
        self.assertEqual(launch["save"], os.path.join(self.sup.dirs["saves"], "default", "dev-save"))
        self.assertGreater(countcart_count(launch["save"]), 0)

    def test_a_tree_dev_cart_runs_where_it_is(self):
        put_tree(self.sup.dirs["carts"], "savetree", program=build_countcart())
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", cart="savetree")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.8)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        self.assertGreater(countcart_count(os.path.join(self.sup.dirs["saves"], "default", "dev-savetree")), 10)

    def test_benchcart_runs(self):
        with open(BENCHCART, "rb") as f:
            self.dev_cart("benchcart.cmx", f.read())
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", cart="benchcart.cmx")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.5)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        self.assertEqual(self.c.events("loaded", m)[0]["cart"], "benchcart.cmx")

    def test_restart_saves_then_plays_on_from_the_save(self):
        """Restart over the paused game: the game saves as it quits (SDL's
        quit from SIGTERM, which the shim lets a paused game see), and the
        new run loads that save."""
        gid = self.install("/countcart.cmx")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(2.0)
        self.assertTrue(self.c.call("home")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="paused"))
        m = self.c.mark()
        self.assertTrue(self.c.call("restart")["ok"])
        term = self.c.wait_event("terminated", m, 15)
        self.assertEqual((term["reason"], term["restart"]), ("quit", True), self.sup.output())
        before = self.counter(gid)  # on disk before the new run starts
        self.assertGreater(before, 10)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.assertNotIn("idle", [e["state"] for e in self.c.events("state", m)])
        time.sleep(0.8)  # far less than the first run
        m = self.c.mark()
        self.c.call("quit")
        self.assertEqual(self.c.wait_event("terminated", m, 15)["reason"], "quit")
        self.assertGreater(self.counter(gid), before, "the new run started from the save")
        launches = [e for e in self.sup.events() if e["kind"] == "launch"]
        self.assertEqual([e["save"] for e in launches], [self.sup.save_path(gid)] * 2)

    def test_a_game_that_never_draws_is_killed_at_the_deadline(self):
        self.srv.put("/stall.cmx", countcart("--stall", name="Stall"))
        gid = self.install("/stall.cmx")
        self.sup.cleanup()  # again, with a short deadline
        self.sup = Supervisor(self.root, runner=self.runner, extra=("--launch-deadline", "2"))
        self.c = self.sup.start()
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        term = self.ended(m, 20)
        self.assertEqual((term["reason"], term["detail"]), ("launch_timeout", "no frame within 2.0s"),
                         self.sup.output())
        evs = self.sup.events()
        launch = [e for e in evs if e["kind"] == "launch"][-1]
        kill = [e for e in evs if e["kind"] == "kill"][-1]
        self.assertGreaterEqual(kill["t"] - launch["t"], 2.0)
        self.assertEqual([e for e in evs if e["kind"] == "first_frame"], [])
        self.assertEqual(self.c.events("loaded", m), [], "no I line without a present")
        self.assertEqual(self.game(gid)["failures"], 1)

    def test_a_library_the_console_lacks(self):
        """Built against a library no cart ships and the console doesn't
        have: the loader says so before main, and the game is unplayable,
        not a failure, its save left be."""
        self.srv.put("/needs.cmx", countcart(name="Needs More", missing=True))
        gid = self.install("/needs.cmx")
        self.write_save(gid)
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        term = self.ended(m, 20)
        self.assertEqual((term["reason"], term["detail"]),
                         ("missing_library", "the console doesn't have libcmxmissing.so.1, which the game needs"),
                         self.sup.output())
        g = self.game(gid)
        self.assertEqual((g["state"], g["unplayable"]["reason"], g["unplayable"]["source"], g["failures"]),
                         ("unplayable", "missing_library", "runner", 0))
        self.assertEqual(self.read(self.save_file(gid)), b"precious progress")
        self.assertEqual(self.c.events("loaded", m), [])


@unittest.skipUnless(jail_works(), "needs the real jail (see RealJail)")
class LoadLoopJail(Base):
    """benchcart in the real jail, stuck in a loop of 1 MiB loads inside one
    frame: while running it is never auto-killed past --load-deadline (5 s
    here), and Close game meanwhile caps its wait at --load-deadline as a
    quit_timeout."""
    runner = "bwrap"
    extra = ("--heartbeat-deadline", "2", "--warmup", "0", "--quit-grace", "1.5", "--load-deadline", "5")

    def launch_loop(self):
        with zipfile.ZipFile(BENCHCART) as z:
            program = z.read("bin/benchcart")
        manifest = {**DEFAULT_MANIFEST, "name": "Load loop", "exec": ["bin/benchcart", "--load-at", "0.5",
                                                                      "--load-loop"]}
        self.dev_cart("zz-loadloop.cmx", cart(manifest=manifest, program=program, program_name="bin/benchcart"))
        m = self.c.mark()
        r = self.c.call("launch", cart="zz-loadloop.cmx")
        self.assertTrue(r["ok"], r)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        return m

    def ended_at(self, m, reason):
        """The terminated event, the kill's time after the last frame, and
        the loading records."""
        term = self.c.wait_event("terminated", m, 20)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual(term["reason"], reason, term)
        evs = self.sup.events()
        launch = [e for e in evs if e["kind"] == "launch"][-1]
        with open(launch["frames"]) as f:
            last = int(f.read().split()[-1]) / 1e6
        kill = [e for e in evs if e["kind"] == "kill"][-1]
        self.assertEqual(kill["sig"], "SIGKILL", kill)
        return term, kill["t"] - last, [e for e in evs if e["kind"] == "loading"]

    def test_stays_running_past_the_load_deadline(self):
        m = self.launch_loop()
        time.sleep(6.2)  # past --load-deadline (5 s): never auto-killed while running
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "running")
        loads = [e for e in self.sup.events() if e["kind"] == "loading"]
        self.assertGreater(max(e["load"] for e in loads), 10)
        self.assertTrue(self.c.call("force_quit")["ok"])
        self.assertEqual(self.c.wait_event("terminated", m, 20)["reason"], "force_quit")

    def test_close_game_meanwhile(self):
        m = self.launch_loop()
        deadline = time.monotonic() + 10
        while not [e for e in self.sup.events() if e["kind"] == "loading"] and time.monotonic() < deadline:
            time.sleep(0.05)
        r = self.c.call("quit")
        self.assertTrue(r["ok"], r)
        term, after, _ = self.ended_at(m, "quit_timeout")
        self.assertIn("loading for ", term["detail"])
        self.assertTrue(5.0 <= after <= 5.7, after)


if __name__ == "__main__":
    unittest.main()
