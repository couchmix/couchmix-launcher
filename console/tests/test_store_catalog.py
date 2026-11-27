"""The store and a real catalog server, end to end, on this machine: a game
built here and published; Popular's Download & Play (catalog_install,
launch=True) installing it through the real fetch worker from the catalog's
own loopback address, which no other private address may share, and
playing it once it's in; Mix it up on a Popular game ({catalog_id} alone)
installing it first and remixing the local copy; and the takedown list
blocking the copies the catalog took down without deleting them.

Every command here is run as the supervisor runs it, with a reply callback:
they answer from a thread of their own, never holding the supervisor's lock
across the catalog's network calls.

  cd console/tests && PYTHONPATH=.. python3 -m unittest test_store_catalog
"""

import json
import os
import queue
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CONSOLE = os.path.join(REPO, "console")
for p in (REPO, CONSOLE):
    if p not in sys.path:
        sys.path.insert(0, p)

from catalog.server import CatalogServer  # noqa: E402
from library import store  # noqa: E402
from studio import service, t3_bridge  # noqa: E402


class Events:
    def __init__(self):
        self.got = []

    def write(self, kind, /, **fields):
        self.got.append({"kind": kind, **fields})


class _MiniSup:
    """What Library uses of the supervisor, downloads included (the real
    fetch worker, with no --allow-private)."""

    def __init__(self, tmp, catalog_url):
        self.lock = threading.RLock()
        self.caps = {}
        self.failures = {}
        self.game = None
        self.broadcasts = []
        self.launch_requests = []
        self.events = Events()
        d = {k: os.path.join(tmp, k) for k in ("library", "downloads", "saves", "results", "run")}
        for path in d.values():
            os.makedirs(path, exist_ok=True)
        self.args = types.SimpleNamespace(
            library=d["library"], downloads=d["downloads"], saves=d["saves"], results=d["results"],
            runtime_dir=d["run"], profiles=os.path.join(tmp, "profiles.json"), profile="default",
            download_reserve=1024 * 1024, download_stall=20.0, fetch_python=sys.executable, scope=False,
            fetch_cpu_weight=20, fetch_memory_max="512M", allow_private=False,
            lan_drop_bind_host="127.0.0.1", catalog_url=catalog_url, studio_dir=os.path.join(tmp, "studio"),
        )

    def broadcast(self, msg, droppable=False):
        self.broadcasts.append(msg)

    def running_game_id(self):
        return None

    def request_studio_launch(self, gid):
        self.launch_requests.append(gid)


def _fake_t3(args, env=None, timeout_s=60):
    if args[:2] == ["thread", "start"]:
        return 0, json.dumps({"threadId": "thr-cat-1"}), ""
    return 0, json.dumps({"reply": "ok"}), ""


class Console:
    """A console: its Library, a linked studio with a fake T3."""

    def __init__(self, tmp, catalog_url):
        self.sup = _MiniSup(tmp, catalog_url)
        self.lib = store.Library(self.sup)
        sdir = self.sup.args.studio_dir
        br = t3_bridge.T3ServerBridge(os.path.join(sdir, "t3"), command_runner=_fake_t3)
        self.lib._studio = service.StudioService(
            sdir, bridge=br, on_event=self.lib._on_studio_job_event, on_built=self.lib._on_studio_built)
        r = self.lib.cmd_studio_link_key({"provider": "claude", "api_key": "sk-ant-store-catalog-123456"})
        assert r["ok"], r

    def call(self, name, timeout=30, **msg):
        """As the supervisor's loop: the command under its lock, with a
        reply callback; -> the reply, waited for. The lock is free while
        the command's thread works (a command that held it would stall
        here)."""
        replies = queue.Queue()
        with self.sup.lock:
            out = getattr(self.lib, "cmd_" + name)(msg, reply=replies.put)
        if out is not None:
            return out
        return replies.get(timeout=timeout)

    def wait(self, cond, timeout=30, what="condition"):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.sup.lock:
                v = cond()
            if v:
                return v
            time.sleep(0.05)
        raise AssertionError(f"timed out waiting for {what}; events={self.sup.events.got[-12:]}")

    def wait_job(self, timeout=30):
        def done():
            job = self.lib.studio.status().get("active_job") or {}
            return job if job.get("stage") in ("ready", "failed", "cancelled", "parked") else None
        job = self.wait(done, timeout, "the studio job")
        assert job["stage"] == "ready", job
        return job

    def close(self):
        self.lib.close()
        self.lib.writer.flush()


class CatalogEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cmx-store-cat-")
        self.cat = CatalogServer(os.path.join(self.tmp, "catalog"), host="127.0.0.1", port=0)
        self.cat_url = self.cat.start()
        self.consoles = []

    def tearDown(self):
        for c in self.consoles:
            c.close()
        self.cat.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def console(self, name):
        c = Console(os.path.join(self.tmp, name), self.cat_url)
        self.consoles.append(c)
        return c

    def publish_one(self, maker):
        r = maker.call("studio_create", prompt="4 player bumper cars", template="party_4p", players=4,
                       title="Bumper Bash")
        self.assertTrue(r["ok"], r)
        job = maker.wait_job()
        gid = job["game_id"]
        rec = maker.lib.games[gid]
        self.assertEqual(rec["state"], "installed")
        self.assertIn(gid, maker.sup.launch_requests)
        # The build's cover.png, as a file the launcher can open.
        self.assertTrue(rec["cover_file"] and os.path.isfile(rec["cover_file"]), rec["cover_file"])
        self.assertEqual(maker.lib.summary(rec)["cover_file"], rec["cover_file"])
        p = maker.call("catalog_publish", game_id=gid, title="Bumper Bash")
        self.assertTrue(p["ok"], p)
        self.assertEqual(maker.lib.games[gid]["catalog_id"], p["game"]["id"])
        return gid, p["game"]["id"]

    def test_publish_list_download_and_play_remix_and_takedown(self):
        maker = self.console("maker")
        made_gid, cid = self.publish_one(maker)
        listed = maker.call("catalog_list", sort="popular")
        self.assertTrue(listed["ok"], listed)
        self.assertEqual([g["id"] for g in listed["games"]], [cid])

        # Download & Play on another console: the reply names the LOCAL id
        # at once; the game is played once its download is in. The cart
        # comes from the catalog's own loopback address, which the fetch
        # worker allows (and only it).
        player = self.console("player")
        r = player.call("catalog_install", catalog_id=cid, launch=True)
        self.assertTrue(r["ok"], r)
        gid = r["game_id"]
        self.assertNotEqual(gid, cid)
        self.assertEqual(r["catalog_id"], cid)
        player.wait(lambda: player.lib.games[gid]["state"] in ("installed", "failed", "unplayable"),
                    what="the download")
        self.assertEqual(player.lib.games[gid]["state"], "installed", player.lib.games[gid].get("error"))
        self.assertEqual(player.lib.games[gid]["catalog_id"], cid)
        player.wait(lambda: gid in player.sup.launch_requests, what="Download & Play's launch")
        start = next(e for e in player.sup.events.got if e["kind"] == "download_start")
        self.assertIn("--allow-private-origin", start["cmd"])
        self.assertNotIn("--allow-private", start["cmd"])
        # Pinned to the listing's hash and size.
        listing = player.lib.catalog.get_game(cid)["game"]
        self.assertEqual(start["cmd"][start["cmd"].index("--expect-sha256") + 1], listing["sha256"])
        self.assertEqual(start["cmd"][start["cmd"].index("--expect-size") + 1], str(listing["size_bytes"]))

        # Again, already installed: no second download, played at once.
        player.sup.launch_requests.clear()
        again = player.call("catalog_install", catalog_id=cid, launch=True)
        self.assertEqual((again["ok"], again["game_id"], again["duplicate"]), (True, gid, True))
        player.wait(lambda: player.sup.launch_requests == [gid], what="the second launch")

        # Mix it up on a Popular game the console doesn't have: {catalog_id}
        # alone, installed first, then the local copy remixed.
        mixer = self.console("mixer")
        m = mixer.call("studio_remix", catalog_id=cid, prompt="lower gravity")
        self.assertTrue(m["ok"], m)
        local = mixer.lib._local_for_catalog(cid)
        self.assertEqual(mixer.lib.games[local]["state"], "installed")
        job = mixer.wait_job()
        remix = mixer.lib.games[job["game_id"]]
        self.assertEqual(remix["parent_id"], cid)

        # The catalog takes the game down. A console that has it keeps it
        # (and its saves), marked, but doesn't play, remix or reinstall it.
        self.cat.db.hide_game(cid)
        self.assertTrue(player.lib.refresh_takedowns())
        with player.sup.lock:
            self.assertTrue(player.lib.catalog_removed(gid))
            self.assertTrue(player.lib.summary(player.lib.games[gid])["catalog_removed"])
            self.assertEqual(player.lib.games[gid]["state"], "installed")
        self.assertTrue(os.path.isdir(player.lib.cart(gid)))
        rr = player.call("studio_remix", game_id=gid, prompt="x")
        self.assertEqual(rr["error"], "removed_by_catalog")
        ri = player.call("catalog_install", catalog_id=cid)
        self.assertEqual(ri["error"], "removed_by_catalog")
        sent = []
        player.lib.catalog.send_session = lambda *a, **kw: sent.append(a)
        player.lib.record_play_session(gid, 60.0)  # no telemetry for it either
        time.sleep(0.1)
        self.assertEqual(sent, [])
        # Kept across a restart, without fetching again.
        self.assertTrue(player.lib.writer.flush(10))
        with open(player.lib.catalog_state_path) as f:
            self.assertIn(cid, json.load(f)["takedowns"])
        again_lib = store.Library(player.sup)
        self.assertEqual(again_lib._takedown_ids(), {cid})

        # The game made on the maker console is its own, and keeps playing
        # there; but it isn't published again.
        self.assertTrue(maker.lib.refresh_takedowns())
        with maker.sup.lock:
            self.assertFalse(maker.lib.catalog_removed(made_gid))
        pub = maker.call("catalog_publish", game_id=made_gid)
        self.assertEqual(pub["error"], "removed_by_catalog")
        # Popular stops listing it (the server hides it; so would the console).
        self.assertEqual(maker.call("catalog_list")["games"], [])

    def test_a_cart_that_isnt_the_one_listed_is_refused(self):
        """The catalog's listing pins the cart: a different file at its
        address (a swapped or tampered cart) doesn't get installed."""
        maker = self.console("maker")
        _, cid = self.publish_one(maker)
        player = self.console("player")
        real = player.lib.catalog.get_game

        def lying(game_id):
            info = real(game_id)
            info["game"]["sha256"] = "0" * 64
            return info

        player.lib.catalog.get_game = lying
        r = player.call("catalog_install", catalog_id=cid)
        self.assertTrue(r["ok"], r)
        gid = r["game_id"]
        player.wait(lambda: player.lib.games[gid]["state"] not in ("downloading", "not_installed"),
                    what="the download")
        rec = player.lib.games[gid]
        self.assertEqual(rec["state"], "failed", rec)
        self.assertEqual(rec["error"]["kind"], "hash_mismatch")
        self.assertFalse(os.path.isdir(player.lib.cart(gid)))

    def test_a_catalog_that_cant_say_keeps_the_list(self):
        c = self.console("offline")
        with c.sup.lock:
            c.lib._takedowns, c.lib._takedowns_url = {"00112233aabbccdd"}, self.cat_url
        self.cat.stop()
        self.assertFalse(c.lib.refresh_takedowns())
        self.assertEqual(c.lib._takedown_ids(), {"00112233aabbccdd"})
        self.cat = CatalogServer(os.path.join(self.tmp, "catalog"), host="127.0.0.1", port=0)
        self.cat.start()


if __name__ == "__main__":
    unittest.main()
