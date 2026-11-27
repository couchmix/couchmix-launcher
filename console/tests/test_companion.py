"""The LAN QR's scope: Settings' one-time AI account QR (lan_drop_start
mode ai_auth) serves the AI account page and its link API and nothing more;
a plain LAN Drop (any other mode) serves its upload page and no API. Making,
remixing, tweaking, publishing and launching games aren't reachable from
the LAN at all (the spec's locked v1 decision)."""

import json
import os
import shutil
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CONSOLE = os.path.join(REPO, "console")
for p in (REPO, CONSOLE):
    if p not in sys.path:
        sys.path.insert(0, p)

from library import store  # noqa: E402
from studio import service, t3_bridge  # noqa: E402

# What the LAN must never be able to ask for.
FORBIDDEN_POSTS = ("studio/create", "studio/remix", "studio/tweak", "studio/cancel",
                   "games/publish", "games/launch", "auth/unlink")


class _MiniSup:
    """What Library uses of the supervisor."""

    def __init__(self, tmp):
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
            catalog_url="",
            studio_dir=os.path.join(tmp, "studio"),
        )
        for d in (self.args.library, self.args.downloads, self.args.saves, self.args.runtime_dir):
            os.makedirs(d, exist_ok=True)

    def broadcast(self, msg, droppable=False):
        self.broadcasts.append(msg)

    def running_game_id(self):
        return None

    def request_studio_launch(self, gid):
        self.launch_requests.append(gid)


def _fake_t3(args, env=None, timeout_s=60):
    if args[:2] == ["thread", "start"]:
        return 0, json.dumps({"threadId": "thr-comp-1"}), ""
    return 0, json.dumps({"reply": "ok"}), ""


class CompanionScope(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cmx-comp-")
        self.sup = _MiniSup(self.tmp)
        self.lib = store.Library(self.sup)
        sdir = self.sup.args.studio_dir
        br = t3_bridge.T3ServerBridge(os.path.join(sdir, "t3"), command_runner=_fake_t3)
        self.lib._studio = service.StudioService(
            sdir, bridge=br, on_event=self.lib._on_studio_job_event, on_built=self.lib._on_studio_built)

    def tearDown(self):
        self.lib.close()
        self.lib.writer.flush()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def request(self, url, body=None):
        """-> (status, body text), errors included."""
        if body is not None:
            req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"}, method="POST")
        else:
            req = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read().decode()

    def api(self, base, path, body=None):
        code, text = self.request(f"{base}/api/{path}", body)
        return code, json.loads(text)

    def test_ai_auth_serves_only_the_account_link(self):
        st = self.lib.cmd_lan_drop_start({"mode": "ai_auth"})
        self.assertTrue(st["ok"], st)
        self.assertEqual(st["mode"], "ai_auth")
        base = st["url"]

        code, _ = self.request(base.rsplit("/", 1)[0] + "/wrongtoken/api/status")
        self.assertEqual(code, 403)

        code, page = self.request(base)
        self.assertEqual(code, 200)
        self.assertIn("Connect AI Account", page)
        for gone in ("Make a Godot Game", "One-Tap Publish", "Live Tweak", "studio/create",
                     "games/publish", "games/launch", "auth/unlink"):
            self.assertNotIn(gone, page)

        code, s = self.api(base, "status")
        self.assertEqual(code, 200)
        self.assertEqual(set(s), {"ok", "studio"})  # no games, no projects, no jobs
        self.assertEqual(set(s["studio"]), {"linked", "active_provider", "providers"})
        self.assertFalse(s["studio"]["linked"])

        code, res = self.api(base, "auth/key", {"provider": "claude", "api_key": "sk-ant-companion-123456"})
        self.assertEqual(code, 200)
        self.assertTrue(res["ok"] and res["linked"])
        self.assertTrue(self.api(base, "status")[1]["studio"]["linked"])

        for path in FORBIDDEN_POSTS:
            code, res = self.api(base, path, {"prompt": "4 player bumper cars", "game_id": "x", "provider": "claude"})
            self.assertEqual((code, res.get("error")), (404, "not_found"), path)
        # Nothing was built, and the account the phone linked is still linked.
        self.assertIsNone(self.lib.studio.status()["active_job"])
        self.assertTrue(self.lib.studio.status()["linked"])
        self.assertEqual(self.sup.launch_requests, [])

    def test_lan_drop_has_no_companion(self):
        for msg in ({}, {"mode": "create"}, {"mode": "tweak"}, {"mode": "drop"}):
            st = self.lib.cmd_lan_drop_start(msg)
            self.assertTrue(st["ok"], st)
            self.assertEqual(st["mode"], "drop", msg)
            base = st["url"]
            code, page = self.request(base)
            self.assertEqual(code, 200)
            self.assertIn("Couchmix LAN Drop", page)
            self.assertNotIn("Connect AI Account", page)
            self.assertEqual(self.api(base, "status")[0], 404)
            self.assertEqual(self.api(base, "auth/key", {"provider": "claude", "api_key": "sk-ant-x-123456"})[0], 404)
            self.assertEqual(self.api(base, "studio/create", {"prompt": "x"})[0], 404)
        self.assertFalse(self.lib.studio.status()["linked"])


if __name__ == "__main__":
    unittest.main()
