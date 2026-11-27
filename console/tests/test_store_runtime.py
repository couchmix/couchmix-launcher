"""The store's side of the console's runtime, in process:

- catalog and studio commands answer from a thread of their own and never
  hold the supervisor's lock across their network or disk work;
- a build of the game that is running waits beside its tree and goes in
  once the game is over (a Reload restarts the game for it);
- the .cmx kept for Publish and Remix goes with its install, is never
  reused for another install, and is counted in Storage;
- a cart's own cover is the record's cover_file;
- parking the studio for a game happens on a thread of its own, in order;
- the catalog's address is a setting kept on the console;
- the fetch worker allows the catalog's own private address, and only it.

  cd console/tests && PYTHONPATH=.. python3 -m unittest test_store_runtime
"""

import argparse
import os
import queue
import shutil
import socket
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from test_library_kit import DEFAULT_MANIFEST, PNG, cart
from test_library_store import FakeSupervisor, install as install_tree

from library import fetch, store, urls, validate


class Sup(FakeSupervisor):
    def __init__(self, root):
        super().__init__(root, sys.executable)
        self.game = None
        self.launch_requests = []
        self.restarts = []
        self.restart_ok = True

    def running_game_id(self):
        return self.game.game_id if self.game else None

    def request_studio_launch(self, gid):
        self.launch_requests.append(gid)

    def restart(self):
        with self.lock:
            self.restarts.append(self.running_game_id())
            return {"ok": self.restart_ok}


class Case(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="cmx-store-rt-")
        self.sup = Sup(self.root)
        self.lib = store.Library(self.sup)

    def tearDown(self):
        self.lib.close()
        self.lib.writer.flush(10)
        shutil.rmtree(self.root, ignore_errors=True)

    def staged(self, name="Built", extra=(), manifest=None):
        data = cart(manifest={**DEFAULT_MANIFEST, "name": name, **(manifest or {})}, files=list(extra))
        path = os.path.join(self.root, f"{name}-{time.time_ns()}.cmx")
        with open(path, "wb") as f:
            f.write(data)
        return path

    def build(self, path, project="proj1", auto_launch=False):
        """As the studio hands the store a build."""
        return self.lib._on_studio_built({"project_id": project, "title": "AI Game"}, path,
                                         auto_launch=auto_launch)

    def url_game(self, name="g", data=None, state="installed"):
        url = urls.normalize(f"http://127.0.0.1:9/{name}.cmx")
        gid = urls.game_id(url)
        os.makedirs(self.lib.dir(gid))
        rec = self.lib.new_record(url, url, gid)
        res, sha = install_tree(self.lib, gid, data or cart())
        with self.sup.lock:
            self.lib.apply_validation(rec, res)
            rec.update(state=state, size=1, sha256=sha)
            self.lib.games[gid] = rec
            self.lib.write(rec)
        return gid


class Async(Case):
    """A command whose work blocks (a catalog that doesn't answer) leaves
    the lock free, and answers once the work is done."""

    def blocked_client(self):
        gate = threading.Event()
        calls = []

        class Client:
            base_url = "http://catalog.invalid"

            def is_configured(self):
                return True

            def is_secure(self):
                return True

            def _wait(self, name, out):
                calls.append(name)
                gate.wait(10)
                return out

            def list_games(self, **kw):
                return self._wait("list", {"ok": True, "games": [], "total": 0})

            def get_game(self, cid):
                return self._wait("get", {"ok": False, "error": "catalog_unreachable"})

            def report_game(self, *a):
                return self._wait("report", {"ok": True})

            def publish_game(self, *a, **kw):
                return self._wait("publish", {"ok": False, "error": "catalog_unreachable"})

            def fetch_takedowns(self):
                return None

        self.lib._catalog = Client()
        return gate, calls

    def assert_lock_free_while(self, name, msg, gate, calls, expect):
        replies = queue.Queue()
        t = time.monotonic()
        with self.sup.lock:
            out = getattr(self.lib, "cmd_" + name)(msg, reply=replies.put)
        self.assertIsNone(out, name)
        self.assertLess(time.monotonic() - t, 0.5, name)
        deadline = time.monotonic() + 5
        while not calls and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(calls, name)
        # The work is under way, stuck on the network: the lock is free.
        got = threading.Event()
        threading.Thread(target=lambda: (self.sup.lock.acquire(), got.set(), self.sup.lock.release())).start()
        self.assertTrue(got.wait(1), f"{name} held the supervisor's lock")
        self.assertTrue(replies.empty())
        gate.set()
        r = replies.get(timeout=5)
        self.assertEqual(r.get("error") if expect else r.get("ok"), expect or True, r)
        calls.clear()
        gate.clear()

    def test_catalog_commands_leave_the_lock_free(self):
        gate, calls = self.blocked_client()
        gid = self.url_game()
        self.assert_lock_free_while("catalog_list", {}, gate, calls, None)
        self.assert_lock_free_while("catalog_install", {"catalog_id": "00112233aabbccdd"}, gate, calls,
                                    "catalog_unreachable")
        self.assert_lock_free_while("catalog_report", {"catalog_id": "00112233aabbccdd"}, gate, calls, None)
        self.assert_lock_free_while("catalog_publish", {"game_id": gid}, gate, calls, "catalog_unreachable")

    def test_a_crash_in_the_work_is_its_reply(self):
        self.lib._catalog = types.SimpleNamespace(is_configured=lambda: True, base_url="http://x",
                                                  list_games=mock.Mock(side_effect=RuntimeError("boom")))
        replies = queue.Queue()
        self.assertIsNone(self.lib.cmd_catalog_list({}, reply=replies.put))
        r = replies.get(timeout=5)
        self.assertEqual((r["ok"], r["error"]), (False, "catalog_failed"))
        self.assertTrue(self.sup.events.kinds("command_crashed"))

    def test_the_supervisor_runs_them_async(self):
        from test_library_supervisor import load_supervisor
        mod = load_supervisor()
        for cmd in ("catalog_list", "catalog_install", "catalog_publish", "catalog_report", "studio_remix",
                    "studio_create", "studio_tweak", "studio_link_start", "studio_link_complete",
                    "studio_link_key", "studio_unlink", "studio_options", "studio_remix_options"):
            self.assertIn(cmd, mod.ASYNC_LIBRARY_COMMANDS)
            self.assertIn(cmd, mod.LIBRARY_COMMANDS)
        for cmd in ("catalog_config", "set_catalog_url"):
            self.assertIn(cmd, mod.LIBRARY_COMMANDS)


class Pending(Case):
    """A tweak of the game that's running."""

    def running(self, gid):
        self.sup.game = types.SimpleNamespace(game_id=gid)

    def test_the_running_games_tree_is_left_alone_until_it_ends(self):
        r = self.build(self.staged("V1", extra=[("payload/v1.txt", b"one")]))
        self.assertEqual(r["status"], "installed", r)
        gid = r["game_id"]
        root = self.lib.cart(gid)
        ino = os.stat(root).st_ino
        self.running(gid)

        r2 = self.build(self.staged("V2", extra=[("payload/v2.txt", b"two")]))
        self.assertEqual((r2["ok"], r2["status"], r2["game_id"]), (True, "pending", gid))
        # Not a file of the running game's /app changed.
        self.assertEqual(os.stat(root).st_ino, ino)
        self.assertTrue(os.path.isfile(os.path.join(root, "payload", "v1.txt")))
        self.assertFalse(os.path.exists(os.path.join(root, "payload", "v2.txt")))
        self.assertEqual(self.lib.games[gid]["name"], "V1")
        self.assertTrue(os.path.isdir(self.lib.pending_root(gid)))

        with self.sup.lock:
            out = self.lib.apply_pending_install(gid)
        self.assertEqual(out, {"applied": True, "launch": False})
        self.assertTrue(os.path.isfile(os.path.join(root, "payload", "v2.txt")))
        self.assertFalse(os.path.exists(self.lib.pending_root(gid)))
        rec = self.lib.games[gid]
        self.assertEqual(rec["name"], "V2")
        self.assertEqual(self.lib.installed_info(gid)["sha256"], rec["sha256"])
        with self.sup.lock:
            self.assertIsNone(self.lib.check_installed(gid))
            self.assertIsNone(self.lib.apply_pending_install(gid))  # once

    def test_reload_restarts_the_game(self):
        gid = self.build(self.staged("V1"))["game_id"]
        self.running(gid)
        self.build(self.staged("V2"), auto_launch=True)
        self.assertEqual(self.sup.restarts, [gid])
        self.assertEqual(self.sup.launch_requests, [])  # the restart is the launch

    def test_a_game_that_cant_restart_is_played_again_once_its_over(self):
        gid = self.build(self.staged("V1"))["game_id"]
        self.running(gid)
        self.sup.restart_ok = False
        self.build(self.staged("V2"), auto_launch=True)
        with self.sup.lock:
            self.assertEqual(self.lib.apply_pending_install(gid), {"applied": True, "launch": True})

    def test_another_game_running_installs_at_once(self):
        gid = self.build(self.staged("V1"))["game_id"]
        self.sup.game = types.SimpleNamespace(game_id="someone-else")
        r = self.build(self.staged("V2"), auto_launch=True)
        self.assertEqual(r["status"], "installed")
        self.assertEqual(self.sup.launch_requests, [gid])

    def test_a_pending_build_left_by_a_crash_goes_in_at_the_next_start(self):
        gid = self.build(self.staged("V1"))["game_id"]
        self.running(gid)
        self.build(self.staged("V2", extra=[("payload/v2.txt", b"two")]))
        self.assertTrue(self.lib.writer.flush(10))
        self.sup.game = None
        lib2 = store.Library(self.sup)
        with self.sup.lock:
            notes = lib2.reconcile()
        self.assertIn(("pending_install_applied", gid), notes)
        self.assertTrue(os.path.isfile(os.path.join(lib2.cart(gid), "payload", "v2.txt")))
        self.assertEqual(lib2.games[gid]["state"], "installed")
        self.assertEqual(lib2.installed_info(gid)["sha256"], lib2.games[gid]["sha256"])
        lib2.close()

    def test_uninstall_takes_a_pending_build_too(self):
        gid = self.build(self.staged("V1"))["game_id"]
        self.running(gid)
        self.build(self.staged("V2"))
        self.sup.game = None
        with self.sup.lock:
            self.assertTrue(self.lib.cmd_uninstall({"id": gid})["ok"])
        self.assertFalse(os.path.exists(self.lib.pending_root(gid)))
        self.assertFalse(os.path.exists(self.lib.pending_installed_path(gid)))


class Archive(Case):
    def test_kept_with_its_install_and_gone_with_it(self):
        r = self.build(self.staged("V1"))
        gid = r["game_id"]
        arch = self.lib.cart_archive(gid)
        self.assertTrue(os.path.isfile(arch))
        self.assertEqual(self.lib._ensure_game_cmx(gid), arch)
        with self.sup.lock:
            st = self.lib.cmd_storage({})
        self.assertGreaterEqual(st["carts_bytes"], os.path.getsize(arch))
        with self.sup.lock:
            self.assertTrue(self.lib.cmd_uninstall({"id": gid})["ok"])
        self.assertFalse(os.path.exists(arch))
        self.assertFalse(os.path.exists(self.lib.cart_archive_for(gid)))

    def test_never_an_archive_of_another_install(self):
        gid = self.url_game(data=cart(manifest={**DEFAULT_MANIFEST, "name": "One"}))
        first = self.lib._ensure_game_cmx(gid)
        self.assertEqual(validate.validate(first)["meta"]["name"], "One")
        # The same URL installed again, serving something else.
        shutil.rmtree(self.lib.cart(gid))
        res, sha = install_tree(self.lib, gid, cart(manifest={**DEFAULT_MANIFEST, "name": "Two"}))
        with self.sup.lock:
            self.lib.games[gid].update(sha256=sha)
        self.assertIsNone(self.lib._fresh_archive(gid))
        again = self.lib._ensure_game_cmx(gid)
        self.assertEqual(validate.validate(again)["meta"]["name"], "Two")


class Cover(Case):
    def test_the_carts_cover_is_its_cover_file(self):
        r = self.build(self.staged("Covered", extra=[("cover.png", PNG)], manifest={"cover": "cover.png"}))
        rec = self.lib.games[r["game_id"]]
        self.assertEqual(rec["cover_file"], os.path.join(self.lib.cart(rec["id"]), "cover.png"))
        self.assertTrue(os.path.isfile(rec["cover_file"]))
        with self.sup.lock:
            self.assertEqual(self.lib.summary(rec)["cover_file"], rec["cover_file"])
            self.lib.cmd_uninstall({"id": rec["id"]})
            self.assertIsNone(self.lib.summary(rec)["cover_file"])

    def test_a_cover_not_in_the_tree_is_none(self):
        r = self.build(self.staged("Bare", manifest={"cover": "cover.png"}))
        self.assertIsNone(self.lib.games[r["game_id"]]["cover_file"])


class FakeStudio:
    def __init__(self, park=True, slow=0.0):
        self.calls = []
        self.should = park
        self.slow = slow

    def should_park_for_gameplay(self):
        return self.should

    def park(self):
        time.sleep(self.slow)
        self.calls.append("park")

    def resume(self):
        self.calls.append("resume")

    def close(self):
        pass


class Parking(Case):
    def test_park_and_resume_off_the_lock_in_order(self):
        st = self.lib._studio = FakeStudio(slow=0.3)
        t = time.monotonic()
        with self.sup.lock:
            self.lib.park_studio_for_gameplay()
        self.assertLess(time.monotonic() - t, 0.1)  # the launch doesn't wait for it
        self.lib.resume_studio_after_gameplay()
        self.assertTrue(self.lib.wait_studio_parked(5))
        self.assertIn(st.calls, (["park", "resume"], []))  # [] if the thread saw only the end

    def test_parked_while_a_game_runs(self):
        st = self.lib._studio = FakeStudio()
        self.lib.park_studio_for_gameplay()
        self.assertTrue(self.lib.wait_studio_parked(5))
        self.assertEqual(st.calls, ["park"])
        self.lib.park_studio_for_gameplay()  # a relaunch: once is enough
        self.lib.resume_studio_after_gameplay()
        self.lib.resume_studio_after_gameplay()
        self.assertTrue(self.lib.wait_studio_parked(5))
        self.assertEqual(st.calls, ["park", "resume"])

    def test_not_on_a_board_with_the_ram(self):
        st = self.lib._studio = FakeStudio(park=False)
        self.lib.park_studio_for_gameplay()
        self.assertTrue(self.lib.wait_studio_parked(5))
        self.assertEqual(st.calls, [])

    def test_a_studio_made_during_a_game_is_parked_too(self):
        self.lib.park_studio_for_gameplay()
        self.assertTrue(self.lib.wait_studio_parked(5))
        st = FakeStudio()
        with mock.patch.object(store.studio_service, "StudioService", lambda *a, **kw: st):
            self.assertIs(self.lib.studio, st)
        self.assertTrue(self.lib.wait_studio_parked(5))
        self.assertEqual(st.calls, ["park"])

    def test_the_supervisor_resumes_whatever_way_the_game_went(self):
        from test_library_supervisor import load_supervisor
        mod = load_supervisor()
        lib = mock.Mock()
        fake = types.SimpleNamespace(library=lib)
        fake.resume_studio = types.MethodType(mod.Supervisor.resume_studio, fake)
        g = types.SimpleNamespace(waiter=None, proc=None, jail=None, frames=None, cart="c", game_id="g")
        fake.game = g
        fake.events = mock.Mock()
        fake.write_pidfile = lambda: None
        fake.spawn_game = lambda game: {"ok": False, "reason": "jail_failed"}
        mod.Supervisor.start_game(fake, g)
        lib.park_studio_for_gameplay.assert_called_once()
        lib.resume_studio_after_gameplay.assert_called_once()
        lib.reset_mock()

        def boom(game):
            raise RuntimeError("spawn broke")
        fake.spawn_game = boom
        self.assertEqual(mod.Supervisor.start_game(fake, g)["error"], "internal_error")
        lib.resume_studio_after_gameplay.assert_called_once()


class CatalogSetting(Case):
    def setUp(self):
        super().setUp()
        self.env = mock.patch.dict(os.environ, {"COUCHMIX_CATALOG_URL": ""})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        super().tearDown()

    def test_set_kept_and_overridden(self):
        self.assertEqual(self.lib.cmd_catalog_config()["source"], "none")
        self.assertFalse(self.lib.catalog.is_configured())
        r = self.lib.cmd_set_catalog_url({"url": "https://catalog.example/"})
        self.assertTrue(r["ok"], r)
        self.assertEqual((r["catalog_url"], r["source"], r["configured"]),
                         ("https://catalog.example", "setting", True))
        self.assertEqual(self.lib.catalog.base_url, "https://catalog.example")
        self.assertTrue(self.lib.writer.flush(10))
        again = store.Library(self.sup)
        self.assertEqual(again.catalog.base_url, "https://catalog.example")
        with mock.patch.dict(os.environ, {"COUCHMIX_CATALOG_URL": "https://env.example"}):
            self.assertEqual(again.catalog_url_setting(), ("https://env.example", "env"))
        self.sup.args.catalog_url = "https://flag.example"
        self.assertEqual(again.catalog_url_setting(), ("https://flag.example", "flag"))
        again.close()

    def test_a_bad_address(self):
        for bad in ("ftp://x", "catalog.example", "http://", "https://a b\n"):
            self.assertEqual(self.lib.cmd_set_catalog_url({"url": bad})["error"], "bad_url", bad)
        self.assertTrue(self.lib.cmd_set_catalog_url({"url": ""})["ok"])

    def test_takedowns_are_the_configured_catalogs(self):
        self.lib.cmd_set_catalog_url({"url": "https://a.example"})
        gid = self.url_game()
        with self.sup.lock:
            self.lib.games[gid]["catalog_id"] = "00112233aabbccdd"
            self.lib._takedowns, self.lib._takedowns_url = {"00112233aabbccdd"}, "https://a.example"
            self.assertTrue(self.lib.catalog_removed(gid))
        self.lib.cmd_set_catalog_url({"url": "https://b.example"})
        with self.sup.lock:
            self.assertFalse(self.lib.catalog_removed(gid))

    def test_a_taken_down_game_isnt_launched(self):
        from test_library_supervisor import load_supervisor
        mod = load_supervisor()
        self.lib.cmd_set_catalog_url({"url": "https://a.example"})
        gid = self.url_game()
        with self.sup.lock:
            self.lib.games[gid]["catalog_id"] = "00112233aabbccdd"
            self.lib._takedowns, self.lib._takedowns_url = {"00112233aabbccdd"}, "https://a.example"
            rec, info, problem = mod.Supervisor.check_library_game(types.SimpleNamespace(library=self.lib), gid)
        self.assertEqual(problem, ("removed_by_catalog", store.REMOVED_BY_CATALOG))
        self.assertTrue(os.path.isdir(self.lib.cart(gid)))  # nothing deleted


class LaunchAfterInstall(Case):
    def test_played_once_its_download_is_in(self):
        gid = self.url_game(state="not_installed")
        with self.sup.lock:
            self.lib.dl = store.Download(gid)
            self.lib._launch_after_install.add(gid)
            self.lib.games[gid]["state"] = "installed"
            self.lib.dl.final = {"state": "installed"}
            self.lib.on_exit(self.lib.dl, 0)
        self.assertEqual(self.sup.launch_requests, [gid])

    def test_not_when_it_failed(self):
        gid = self.url_game(state="not_installed")
        shutil.rmtree(self.lib.cart(gid))
        with self.sup.lock:
            self.lib.dl = store.Download(gid)
            self.lib._launch_after_install.add(gid)
            self.lib.dl.final = {"state": "failed", "error": {"kind": "http", "detail": "404"}}
            self.lib.on_exit(self.lib.dl, 1)
        self.assertEqual(self.sup.launch_requests, [])
        self.assertNotIn(gid, self.lib._launch_after_install)


class PrivateOrigin(unittest.TestCase):
    """--allow-private-origin: the catalog's own address, exactly."""

    def setUp(self):
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(4)
        self.port = self.srv.getsockname()[1]

    def tearDown(self):
        self.srv.close()

    def test_only_that_host_and_port(self):
        allowed = frozenset({fetch.parse_origin(f"http://127.0.0.1:{self.port}")})
        s = fetch._connect_checked("127.0.0.1", self.port, 2.0, allow_private=allowed)
        s.close()
        for host, port in (("127.0.0.1", self.port + 1 if self.port < 65535 else 1), ("localhost", self.port)):
            with self.assertRaises(fetch.Fail) as ctx:
                fetch._connect_checked(host, port, 2.0, allow_private=allowed)
            self.assertEqual(ctx.exception.kind, "access_denied")
        with self.assertRaises(fetch.Fail):
            fetch._connect_checked("127.0.0.1", self.port, 2.0, allow_private=frozenset())

    def test_parse(self):
        self.assertEqual(fetch.parse_origin("https://Cat.Example"), ("cat.example", 443))
        self.assertEqual(fetch.parse_origin("http://[::1]:8765"), ("::1", 8765))
        with self.assertRaises(argparse.ArgumentTypeError):
            fetch.parse_origin("ftp://x")

    def test_the_store_names_only_its_catalogs_games(self):
        root = tempfile.mkdtemp(prefix="cmx-origin-")
        try:
            sup = Sup(root)
            sup.args.catalog_url = "http://192.168.1.20:8765"
            lib = store.Library(sup)
            rec = {"catalog_id": "00112233aabbccdd", "normalized_url": "http://192.168.1.20:8765/v1/games/x/cart.cmx"}
            self.assertEqual(lib.catalog_origin_for(rec), "http://192.168.1.20:8765")
            self.assertIsNone(lib.catalog_origin_for({**rec, "normalized_url": "http://192.168.1.20:8766/x.cmx"}))
            self.assertIsNone(lib.catalog_origin_for({**rec, "catalog_id": None}))
            lib.close()
        finally:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
