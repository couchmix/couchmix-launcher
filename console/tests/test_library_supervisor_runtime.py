#!/usr/bin/env python3
"""The real supervisor, for what the AI-first store asks of it:

- a catalog that takes its time (offline, blackholed) holds up nothing: Home,
  status and the rest are answered while catalog_list waits on it;
- a build of the game that's running waits beside its tree, and goes in
  when the game ends (a restart's relaunch plays it);
- the catalog's address is a setting the console keeps.

  cd console/tests && PYTHONPATH=.. python3 -m unittest test_library_supervisor_runtime
"""

import json
import os
import shutil
import socket
import time
import unittest

from test_library_supervisor import Base


class Blackhole:
    """A catalog that accepts connections and never answers."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.url = f"http://127.0.0.1:{self.sock.getsockname()[1]}"

    def close(self):
        self.sock.close()


class SlowCatalog(Base):
    def setUp(self):
        self.hole = Blackhole()
        self.extra = ("--catalog-url", self.hole.url)
        super().setUp()

    def tearDown(self):
        super().tearDown()
        self.hole.close()

    def test_the_loop_answers_while_the_catalog_doesnt(self):
        m = self.c.mark()
        self.c.sock.sendall(b'{"cmd": "catalog_list"}\n{"cmd": "catalog_install", "catalog_id": "00112233aabbccdd"}\n')
        time.sleep(0.2)  # both are waiting on the catalog now
        for _ in range(5):
            t = time.monotonic()
            st = self.c.call("status", timeout=5)
            self.assertTrue(st["ok"])
            self.assertLess(time.monotonic() - t, 1.0, "status waited behind the catalog")
            self.assertTrue(self.c.call("library", timeout=5)["ok"])
        self.assertIsNone(self.c.wait(lambda x: x.get("reply_to") == "catalog_list", m, timeout=0.1))
        self.hole.close()  # the catalog goes: the replies say so
        r = self.c.wait(lambda x: x.get("reply_to") == "catalog_list", m, timeout=30)
        self.assertIsNotNone(r, self.sup.output())
        self.assertFalse(r["ok"])


class CatalogSetting(Base):
    def sup_env(self):
        return {"COUCHMIX_CATALOG_URL": ""}

    def test_kept_across_a_restart(self):
        self.assertEqual(self.c.call("catalog_config")["source"], "none")
        r = self.c.call("set_catalog_url", url="https://catalog.example")
        self.assertEqual((r["ok"], r["catalog_url"], r["source"]), (True, "https://catalog.example", "setting"))
        self.assertTrue(self.c.call("sync")["ok"])
        self.sup.kill()
        self.c = self.sup.start()
        self.assertEqual(self.c.call("catalog_config")["catalog_url"], "https://catalog.example")
        self.assertTrue(self.c.call("studio_status")["catalog_configured"])


class PendingBuild(Base):
    def test_a_build_of_the_running_game_goes_in_at_its_restart(self):
        gid = self.install("/game.cmx")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        # As _install_local_cart leaves a build of the running game: beside
        # its tree, for when it's over. The running tree isn't touched.
        gdir = os.path.join(self.sup.dirs["library"], gid)
        root = os.path.join(gdir, "root")
        ino = os.stat(root).st_ino
        shutil.copytree(root, os.path.join(gdir, "root.pending"), symlinks=True)
        with open(os.path.join(gdir, "root.pending", "payload", "NEW"), "w") as f:
            f.write("the new build\n")
        with open(os.path.join(gdir, "installed.json")) as f:
            inst = json.load(f)
        inst["sha256"] = "f" * 64
        with open(os.path.join(gdir, "installed.json.pending"), "w") as f:
            json.dump(inst, f)
        self.assertEqual(os.stat(root).st_ino, ino)

        m = self.c.mark()
        self.assertTrue(self.c.call("restart")["ok"])
        self.assertIsNotNone(self.c.wait_event("terminated", m, 15))
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        # Swapped in between: the relaunch runs the new tree.
        self.assertTrue(os.path.isfile(os.path.join(root, "payload", "NEW")))
        self.assertFalse(os.path.exists(os.path.join(gdir, "root.pending")))
        self.assertEqual(self.game(gid)["sha256"], "f" * 64)
        m = self.c.mark()
        self.c.call("quit")
        self.ended(m)


if __name__ == "__main__":
    unittest.main()
