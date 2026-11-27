"""End-to-end integration test: Phone Companion -> Studio -> Library -> SQLite Catalog."""

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CONSOLE = os.path.join(REPO, "console")
for p in (REPO, CONSOLE):
    if p not in sys.path:
        sys.path.insert(0, p)

from catalog.server import CatalogServer  # noqa: E402
from library import store  # noqa: E402
from studio import service, t3_bridge  # noqa: E402


class _MiniSup:
    """Minimal supervisor facade for testing Library + Phone Companion + Studio + Catalog."""

    def __init__(self, tmp, catalog_url):
        self.lock = threading.RLock()
        self.caps = {}
        self.failures = {}
        self.game = None
        self.broadcasts = []
        self.launch_requests = []
        self.events = types.SimpleNamespace(write=lambda *a, **kw: None)
        self.args = types.SimpleNamespace(
            library=os.path.join(tmp, "library"),
            downloads=os.path.join(tmp, "downloads"),
            saves=os.path.join(tmp, "saves"),
            runtime_dir=os.path.join(tmp, "run"),
            profiles=os.path.join(tmp, "profiles.json"),
            profile="default",
            download_reserve=1024 * 1024,
            lan_drop_bind_host="127.0.0.1",
            catalog_url=catalog_url,
            studio_dir=os.path.join(tmp, "studio"),
        )
        for d in (self.args.library, self.args.downloads, self.args.saves, self.args.runtime_dir):
            os.makedirs(d, exist_ok=True)

    def broadcast(self, msg):
        self.broadcasts.append(msg)

    def running_game_id(self):
        return None

    def request_studio_launch(self, gid):
        self.launch_requests.append(gid)
        self.broadcast({"event": "studio_launch", "game_id": gid})


class PhoneCompanionIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cmx-comp-")
        self.cat_srv = CatalogServer(os.path.join(self.tmp, "cat"), host="127.0.0.1", port=0)
        self.cat_url = self.cat_srv.start()
        self.sup = _MiniSup(self.tmp, self.cat_url)
        self.lib = store.Library(self.sup)

        # Plug a deterministic fake T3 bridge into self.lib.studio
        def fake_t3(args, env=None, timeout_s=60):
            if args[:2] == ["thread", "start"]:
                return 0, json.dumps({"threadId": "thr-comp-1"}), ""
            return 0, json.dumps({"reply": "ok"}), ""

        sdir = self.sup.args.studio_dir
        br = t3_bridge.T3ServerBridge(os.path.join(sdir, "t3"), command_runner=fake_t3)
        self.lib._studio = service.StudioService(
            sdir, bridge=br,
            on_event=self.lib._on_studio_job_event,
            on_built=self.lib._on_studio_built,
        )

    def tearDown(self):
        self.lib.close()
        self.lib.writer.flush()
        self.cat_srv.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _api(self, base_url, path, body=None):
        url = f"{base_url}/api/{path}"
        if body is not None:
            req = urllib.request.Request(
                url, data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"}, method="POST",
            )
        else:
            req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8"))

    def test_phone_companion_end_to_end_link_create_install_and_publish(self):
        st = self.lib.cmd_lan_drop_start({"mode": "create"})
        self.assertTrue(st["ok"], st)
        base = st["url"]

        # Unauthenticated request gets opaque 403
        bad_url = base.rsplit("/", 1)[0] + "/wrongtoken/api/status"
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(bad_url)
        self.assertEqual(ctx.exception.code, 403)

        # Companion HTML page renders cleanly
        with urllib.request.urlopen(base) as r:
            html_body = r.read().decode("utf-8")
            self.assertIn("Make a Godot Game", html_body)
            self.assertIn("One-Tap Publish", html_body)

        # Link Claude API key via phone companion
        code, res = self._api(base, "auth/key", {"provider": "claude", "api_key": "sk-ant-companion-123456"})
        self.assertEqual(code, 200)
        self.assertTrue(res["ok"] and res["linked"])

        # Create game via phone companion -> verifies, packs, installs into Library, requests TV launch
        code, c_res = self._api(base, "studio/create", {
            "prompt": "4 player bumper cars", "template": "party_4p", "players": 4, "title": "Bumper Bash",
        })
        self.assertEqual(code, 200)
        self.assertTrue(c_res["ok"])

        deadline = time.monotonic() + 10.0
        gid = None
        while time.monotonic() < deadline:
            _, s = self._api(base, "status")
            job = (s.get("studio") or {}).get("active_job") or {}
            if job.get("stage") == "ready":
                gid = job.get("game_id")
                break
            time.sleep(0.05)
        self.assertIsNotNone(gid, f"Build did not finish; broadcasts={self.sup.broadcasts}")
        self.assertIn(gid, self.lib.games)
        self.assertEqual(self.lib.games[gid]["state"], "installed")
        self.assertIn(gid, self.sup.launch_requests)

        # One-tap Publish from phone companion -> uploads to real SQLite catalog server!
        code, p_res = self._api(base, "games/publish", {"game_id": gid, "title": "Bumper Bash"})
        self.assertEqual(code, 200)
        self.assertTrue(p_res["ok"], p_res)
        cid = p_res["game"]["id"]
        self.assertEqual(self.lib.games[gid]["catalog_id"], cid)

        # Catalog list from console now includes our published game!
        listed = self.lib.cmd_catalog_list({"sort": "popular"})
        self.assertTrue(listed["ok"])
        self.assertEqual([g["id"] for g in listed["games"]], [cid])


if __name__ == "__main__":
    unittest.main()
