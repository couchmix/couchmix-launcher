"""The real thing: a jailed scratch T3 server (the studio bridge's own), its
WebSocket RPC, T3's managed Antigravity install (a real download from
Google, SHA-512 checked by T3) and the start of a Google sign-in.

Skipped when t3 (COUCHMIX_T3_BIN or PATH), bwrap or node isn't here, when
Google's servers can't be reached, or with COUCHMIX_T3_INTEGRATION=0.
Downloads about 100 MB."""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from studio import antigravity, auth, t3_bridge, t3_rpc  # noqa: E402

MANIFEST_HOST = "antigravity-cli-auto-updater-974169037036.us-central1.run.app"


def _why_skip():
    if os.environ.get("COUCHMIX_T3_INTEGRATION", "").strip() == "0":
        return "COUCHMIX_T3_INTEGRATION=0"
    if not t3_bridge.resolve_t3_bin():
        return "t3 isn't installed"
    if not os.access(t3_bridge.BWRAP, os.X_OK):
        return "bwrap isn't installed"
    if not shutil.which("node"):
        return "T3 needs Node.js on PATH for Antigravity"
    for host in (MANIFEST_HOST, "accounts.google.com"):
        try:
            socket.create_connection((host, 443), timeout=5).close()
        except OSError:
            return f"no network ({host})"
    return None


SKIP = _why_skip()


def _rmtree(path):
    """T3 leaves its agy release read-only: make it writable, then remove it."""
    for root, dirs, _files in os.walk(path):
        for d in dirs:
            try:
                os.chmod(os.path.join(root, d), 0o700)
            except OSError:
                pass
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    shutil.rmtree(path, ignore_errors=True)


@unittest.skipIf(SKIP, SKIP or "")
class RealT3AntigravityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cmx-t3-it-")
        self.addCleanup(_rmtree, self.tmp)
        self.studio = os.path.join(self.tmp, "studio")
        self.bridge = t3_bridge.T3ServerBridge(os.path.join(self.studio, "t3"))
        self.addCleanup(self.bridge.close)

    def test_install_agy_in_the_jail_and_start_google_sign_in(self):
        b = self.bridge
        b.acquire_setup()
        try:
            self.assertTrue(b.running and b._jailed, "the server runs jailed")
            with b.open_rpc(timeout=30) as c:
                # Auth: the scoped token reads settings; turn the instance on.
                self.assertTrue(antigravity.ensure_instance(c))
                inst = c.call("server.getSettings", {})["providerInstances"]["antigravity"]
                self.assertEqual((inst["driver"], inst["enabled"]), ("antigravity", True))
                self.assertFalse(antigravity.ensure_instance(c), "already on: no change")
                before = antigravity.summarize_provider(antigravity.provider_entry(c))
                self.assertFalse(before["installed"], "the host's agy isn't visible in the jail")

                # Install: T3 downloads and verifies (it runs `agy acp` in the jail).
                sub = c.subscribe("provider.install.subscribe", {"instanceId": "antigravity"})
                self.assertEqual(sub.next(timeout=15)["phase"], "idle")
                st = c.call("provider.install.start", {"instanceId": "antigravity"}, timeout=60)
                self.assertEqual(st["phase"], "downloading")
                phases, last = [], st
                deadline = time.monotonic() + 1800
                while last["phase"] not in ("succeeded", "failed", "cancelled"):
                    self.assertLess(time.monotonic(), deadline, "install took too long")
                    try:
                        last = sub.next(timeout=120)
                    except t3_rpc.T3RpcTimeout:
                        continue
                    if not phases or phases[-1] != last["phase"]:
                        phases.append(last["phase"])
                sub.close()
                self.assertEqual(last["phase"], "succeeded", last.get("message"))
                self.assertIn("verifying", phases)
                self.assertGreater(last["downloadedBytes"], 10 << 20)
                version = last["installedVersion"]
                self.assertTrue(version)
                self.assertEqual(antigravity.installed_version(b.base_dir), version,
                                 "installed under the T3 state dir the studio keeps")
                after = antigravity.summarize_provider(antigravity.provider_entry(c))
                self.assertEqual((after["installed"], after["version"]), (True, version))
        finally:
            b.release_setup()
        self.assertFalse(b.running, "the setup-only server stops when setup is done")

        # The managed agy runs in a studio jail (exec allowed under the T3 state dir).
        d = antigravity.managed_install_dir(b.base_dir)
        exe = os.path.join(d, "versions", os.listdir(os.path.join(d, "versions"))[0], "antigravity")
        argv = t3_bridge.build_sandbox_argv([exe, "--version"], rw_paths=[b.home_dir], ro_paths=[b.base_dir],
                                            chdir=b.home_dir)
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
                           env={"HOME": b.home_dir, "PATH": "/usr/bin:/bin"})
        self.assertEqual(r.returncode, 0, r.stderr[-500:])
        self.assertIn(version, r.stdout + r.stderr)

        # Sign-in through StudioAuth, as the phone does: a fresh server (the
        # install persisted), a well-formed Google link, then cancel.
        a = auth.StudioAuth(self.studio)
        a.attach_t3(b)
        s = a.start_cli_login("antigravity")
        self.assertTrue(s["ok"], s)
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            s = a.get_login_session(s["session_id"])
            if s.get("auth_url") or s["state"] != "pending":
                break
            time.sleep(0.2)
        self.assertEqual(s["state"], "pending", s.get("error"))
        self.assertIsNone(s.get("install"), "nothing to download the second time")
        u = urllib.parse.urlsplit(s["auth_url"])
        q = urllib.parse.parse_qs(u.query)
        self.assertEqual((u.scheme, u.netloc), ("https", "accounts.google.com"))
        self.assertEqual(q["response_type"], ["code"])
        self.assertEqual(q["redirect_uri"], ["https://antigravity.google/oauth-callback"],
                         "the code flow, not a loopback redirect: a phone can finish it")
        self.assertTrue(q.get("state") and q.get("client_id"))
        self.assertTrue(s["needs_code"])
        bad = a.complete_cli_login(s["session_id"], "not a code", wait_s=10)
        self.assertFalse(bad["ok"])
        self.assertIn("Paste the code", bad.get("detail", ""))
        self.assertTrue(a.cancel_login(s["session_id"])["ok"])
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and a.get_login_session(s["session_id"])["state"] == "pending":
            time.sleep(0.1)
        self.assertEqual(a.get_login_session(s["session_id"])["state"], "failed")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and (b.setup_active or b.running):
            time.sleep(0.1)
        self.assertFalse(b.running)
        prof = os.path.join(b.base_dir, t3_bridge.ANTIGRAVITY_PROFILE_DIR)
        self.assertTrue(os.path.isdir(prof), "the agy profile lives in the T3 state dir")

        # Another provider's job sees agy's profile as an empty dir.
        with open(os.path.join(prof, "probe-signin"), "w") as f:
            f.write("secret")
        argv = t3_bridge.build_sandbox_argv(["/bin/ls", "-A", prof], rw_paths=[b.base_dir],
                                            masks=b._home_masks({"ANTHROPIC_API_KEY": "k"}))
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
                           env={"PATH": "/usr/bin:/bin"})
        self.assertEqual((r.returncode, r.stdout.strip()), (0, ""), r.stderr[-300:])

        # Every RPC session the studio opened was revoked when it closed.
        deadline = time.monotonic() + 30
        live = None
        while time.monotonic() < deadline:
            rc, out, _err = b._run_cli(["auth", "session", "list", "--base-dir", b.base_dir, "--json"],
                                       timeout_s=30)
            self.assertEqual(rc, 0)
            live = [x for x in json.loads(out[out.index("["):]) if (x.get("client") or {}).get("label")
                    == "couchmix-studio"]
            if not live:
                break
            time.sleep(0.5)
        self.assertEqual(live, [], "no studio session outlives its connection")


if __name__ == "__main__":
    unittest.main()
