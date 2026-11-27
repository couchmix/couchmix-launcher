"""Google Antigravity as a studio provider, driven through T3 (a fake RPC
standing in for the studio's T3 server): the managed install with progress,
Google sign-in with a pasted code, cancel, sign-out, a Gemini API key,
builds on the antigravity provider, and the jail hiding the sign-in from
other providers' jobs."""

import json
import os
import queue
import shutil
import sys
import tempfile
import threading
import time
import unittest

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from studio import antigravity, auth, service, t3_bridge, t3_rpc  # noqa: E402

GOOGLE_URL = ("https://accounts.google.com/o/oauth2/auth?client_id=x&redirect_uri="
              "https%3A%2F%2Fantigravity.google%2Foauth-callback&response_type=code&state=s1&scope=a")


class FakeT3State:
    """What the fake RPC answers from: settings, install, sign-in."""

    def __init__(self, base_dir, *, installed=False):
        self.base_dir = base_dir
        self.settings = {"providerInstances": {}}
        self.calls = []
        self.install_subs = []
        self.auth_subs = []
        self.install = {"driver": "antigravity", "operationId": None, "phase": "idle", "downloadedBytes": 0,
                        "totalBytes": None, "version": "1.5.18", "installedVersion": None,
                        "canRemove": False, "message": None}
        self.auth = {"instanceId": "antigravity", "phase": "idle", "flowId": None, "authorizationUrl": None,
                     "expiresAt": None, "message": None, "interaction": None}
        self.install_release = threading.Event()
        self.install_release.set()
        if installed:
            self._write_install()

    def _write_install(self):
        d = antigravity.managed_install_dir(self.base_dir)
        rel = "ab" * 32
        os.makedirs(os.path.join(d, "versions", rel), exist_ok=True)
        with open(os.path.join(d, "active.json"), "w") as f:
            json.dump({"releaseId": rel}, f)
        with open(os.path.join(d, "versions", rel, ".install-complete.json"), "w") as f:
            json.dump({"releaseId": rel, "version": "1.5.18", "executable": {"name": "antigravity", "bytes": 1}}, f)

    def push_install(self, **kw):
        self.install = dict(self.install, **kw)
        for q in self.install_subs:
            q.put(dict(self.install))

    def push_auth(self, **kw):
        self.auth = dict(self.auth, **kw)
        for q in self.auth_subs:
            q.put(dict(self.auth))

    def _run_install(self):
        self.install_release.wait(5)
        for n in (1 << 20, 50 << 20, 102 << 20):
            self.push_install(phase="downloading", downloadedBytes=n, message="Downloading.")
        self.push_install(phase="extracting", message="Extracting the verified runtime.")
        self.push_install(phase="verifying", message="Checking the downloaded runtime.")
        self._write_install()
        self.push_install(phase="succeeded", installedVersion="1.5.18", message=None)

    def handle(self, method, payload):
        self.calls.append((method, json.loads(json.dumps(payload))))
        if method == "server.getSettings":
            return json.loads(json.dumps(self.settings))
        if method == "server.updateSettings":
            m = payload["providerInstanceMutation"]
            inst = dict(m["instance"])
            cfg = dict(inst.get("config") or {})
            if cfg.get("apiKey"):
                cfg["apiKey"] = "••••••"  # read back masked, as T3 does
            inst["config"] = cfg
            self.settings["providerInstances"][m["instanceId"]] = inst
            return self.handle("server.getSettings", {})
        if method == "server.refreshProviders":
            inst = antigravity.installed_version(self.base_dir)
            return {"providers": [{"instanceId": "antigravity", "driver": "antigravity", "enabled": True,
                                   "installed": bool(inst), "version": inst, "status": "ready",
                                   "auth": {"status": "authenticated" if self.auth["phase"] == "succeeded"
                                            else "unknown", "email": "player@example.com"}}]}
        if method == "provider.install.start":
            self.push_install(phase="downloading", operationId="op-1", downloadedBytes=0)
            threading.Thread(target=self._run_install, daemon=True).start()
            return dict(self.install)
        if method == "provider.install.cancel":
            self.push_install(phase="cancelled")
            return dict(self.install)
        if method == "provider.auth.start":
            self.push_auth(phase="starting", flowId="flow-1", message="Starting Google sign-in.")

            def later():
                time.sleep(0.05)
                self.push_auth(phase="waiting", authorizationUrl=GOOGLE_URL,
                               message="Open the Google sign-in link, then paste the code from the Antigravity page here.",
                               interaction={"type": "credentials", "id": "flow-1",
                                            "fields": [{"name": "code", "label": "Code", "secret": False}]})
            threading.Thread(target=later, daemon=True).start()
            return dict(self.auth)
        if method == "provider.auth.respond":
            if payload["response"]["values"]["code"] != "4/good-code":
                raise t3_rpc.T3RpcError("Paste the code from the Antigravity page, or that page's full URL.",
                                        code="ProviderSetupError", method=method)
            self.push_auth(phase="verifying", authorizationUrl=None, interaction=None,
                           message="Waiting for Google to finish sign-in.")

            def done():
                time.sleep(0.05)
                tok = os.path.join(self.base_dir, t3_bridge.ANTIGRAVITY_TOKEN_FILE)
                os.makedirs(os.path.dirname(tok), exist_ok=True)
                with open(tok, "w") as f:
                    f.write('{"refresh_token": "secret"}')
                self.push_auth(phase="succeeded", message="Signed in with Google.")
            threading.Thread(target=done, daemon=True).start()
            return dict(self.auth)
        if method == "provider.auth.cancel":
            self.push_auth(phase="cancelled", authorizationUrl=None, interaction=None,
                           message="Google sign-in was cancelled.")
            return dict(self.auth)
        if method == "provider.auth.logout":
            self.push_auth(phase="idle", flowId=None, message="Signed out of Google.")
            return dict(self.auth)
        raise t3_rpc.T3RpcError(f"unknown method {method}", method=method)


class FakeSub:
    def __init__(self, client, q):
        self.q = q
        self.client = client

    def next(self, timeout=None):
        if self.client.closed:
            raise t3_rpc.T3RpcClosed()
        try:
            return self.q.get(timeout=timeout)
        except queue.Empty:
            raise t3_rpc.T3RpcTimeout("no update") from None

    def close(self):
        pass


class FakeClient:
    def __init__(self, state):
        self.state = state
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def call(self, method, payload=None, *, timeout=None):
        if self.closed:
            raise t3_rpc.T3RpcClosed()
        return self.state.handle(method, payload or {})

    def subscribe(self, method, payload=None):
        q = queue.Queue()
        if method == "provider.install.subscribe":
            q.put(dict(self.state.install))
            self.state.install_subs.append(q)
        elif method == "provider.auth.subscribe":
            q.put(dict(self.state.auth))
            self.state.auth_subs.append(q)
        return FakeSub(self, q)

    def close(self):
        self.closed = True


def fake_runner(calls):
    def run(args, env=None, timeout_s=60):
        calls.append(list(args))
        if args[:2] == ["thread", "start"]:
            return 0, json.dumps({"threadId": "thr-ag-1"}), ""
        return 0, json.dumps({"reply": "ok"}), ""
    return run


class _Base(unittest.TestCase):
    installed = False

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sdir = os.path.join(self.tmp.name, "studio")
        self.cli_calls = []
        self.base = os.path.join(self.sdir, "t3")
        self.t3 = FakeT3State(self.base, installed=self.installed)
        self.clients = []

        def factory(port):
            c = FakeClient(self.t3)
            self.clients.append(c)
            return c

        self.bridge = t3_bridge.T3ServerBridge(self.base, command_runner=fake_runner(self.cli_calls),
                                               rpc_factory=factory)
        ok = {"ok": True, "errors": [], "cart_path": os.path.join(self.tmp.name, "x.cmx"), "manifest": {}}
        self.svc = service.StudioService(self.sdir, bridge=self.bridge, verifier=lambda *a, **k: dict(ok))
        self.auth = self.svc.auth
        self.updates = []
        self.auth.on_login_update = lambda: self.updates.append(self.auth.status())

    def wait(self, pred, timeout=8.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            v = pred()
            if v:
                return v
            time.sleep(0.02)
        self.fail("timed out")

    def provider(self):
        return next(p for p in self.auth.status()["providers"] if p["id"] == "antigravity")

    def sign_in(self):
        s = self.auth.start_cli_login("antigravity")
        self.assertTrue(s["ok"], s)
        self.wait(lambda: self.auth.get_login_session(s["session_id"]).get("auth_url"))
        return s


class InstallAndSignInTests(_Base):
    def test_install_with_progress_then_google_code_links(self):
        self.t3.install_release.clear()
        self.assertEqual(self.provider()["sign_in_label"], "Sign in with Google")
        self.assertFalse(self.provider()["setup"]["installed"])
        s = self.auth.start_cli_login("antigravity")
        self.assertTrue(s["ok"], s)
        self.assertEqual((s["provider"], s["state"], s["phase"]), ("antigravity", "pending", "installing"))
        self.assertTrue(self.bridge.setup_active, "setup holds the server")
        refused = self.svc.create_game("lava sumo")
        self.assertEqual(refused.get("error"), "ai_not_linked")
        # Linking a key meanwhile doesn't stop the setup server (it holds no
        # credentials), and no build starts under the install.
        self.auth.set_api_key("claude", "sk-ant-test-key-12345678")
        self.assertTrue(self.bridge.setup_active)
        refused = self.svc.create_game("lava sumo")
        self.assertEqual(refused.get("error"), "studio_busy")
        self.assertIn("Antigravity", refused["detail"])
        self.t3.install_release.set()
        sess = self.wait(lambda: (lambda g: g if g.get("auth_url") else None)(
            self.auth.get_login_session(s["session_id"])))
        self.assertEqual(sess["auth_url"], GOOGLE_URL)
        self.assertTrue(sess["needs_code"])
        self.assertEqual(sess["phase"], "waiting")
        self.assertEqual(sess["install"]["phase"], "succeeded")
        self.assertEqual(sess["install"]["downloaded_bytes"], 102 << 20)
        self.assertTrue(self.provider()["setup"]["installed"])
        self.assertEqual(self.provider()["setup"]["installed_version"], "1.5.18")
        # Progress was announced while it downloaded.
        phases = {u_p["setup"]["install"]["phase"] for u in self.updates for u_p in u["providers"]
                  if u_p["id"] == "antigravity" and u_p["setup"] and u_p["setup"].get("install")}
        self.assertTrue({"downloading", "succeeded"} & phases, phases)
        # The provider instance was turned on for Google sign-in first.
        upd = [p for m, p in self.t3.calls if m == "server.updateSettings"][0]
        self.assertEqual(upd["providerInstanceMutation"]["instance"],
                         {"driver": "antigravity", "enabled": True, "config": {"authMethod": "oauth-personal"}})
        self.assertLess([m for m, _ in self.t3.calls].index("provider.install.start"),
                        [m for m, _ in self.t3.calls].index("provider.auth.start"))

        bad = self.auth.complete_cli_login(s["session_id"], "not a code", wait_s=3)
        self.assertFalse(bad["ok"])
        self.assertIn("Paste the code", bad["detail"])
        self.assertEqual(bad["state"], "pending", "a bad code can be pasted again")

        good = self.auth.complete_cli_login(s["session_id"], " 4/good-code ", wait_s=5)
        self.assertTrue(good["ok"], good)
        self.assertEqual(good["state"], "linked")
        resp = [p for m, p in self.t3.calls if m == "provider.auth.respond"][-1]
        self.assertEqual(resp, {"instanceId": "antigravity", "flowId": "flow-1", "interactionId": "flow-1",
                                "response": {"type": "credentials", "values": {"code": "4/good-code"}}})
        st = self.auth.status()
        p = self.provider()
        self.assertEqual((p["linked"], p["mode"], p["signed_in"]), (True, "cli_oauth", True))
        self.assertEqual(p["detail"], "Signed in with Google (player@example.com)")
        self.assertEqual(st["active_provider"], "antigravity")
        self.assertNotIn("4/good-code", json.dumps(st))
        env, pid = self.auth.agent_env()
        self.assertEqual((pid, env[t3_bridge.PROVIDER_MARKER_ENV]), ("antigravity", "antigravity"))
        self.assertFalse({"GEMINI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"} & set(env))
        self.wait(lambda: not self.bridge.setup_active)
        self.assertTrue(all(c.closed for c in self.clients), "every RPC connection was closed")
        # Persisted: a new StudioAuth over the same dir sees the sign-in.
        again = auth.StudioAuth(self.sdir)
        self.assertTrue(next(p for p in again.status()["providers"] if p["id"] == "antigravity")["linked"])

    def test_studio_status_carries_antigravity_setup(self):
        st = self.svc.status()
        self.assertIn("antigravity", st)
        self.assertFalse(st["antigravity"]["installed"])


class InstalledTests(_Base):
    installed = True

    def test_cancel_stops_the_flow_in_t3(self):
        s = self.sign_in()
        self.assertNotIn("provider.install.start", [m for m, _ in self.t3.calls], "already installed")
        self.assertEqual(self.auth.cancel_login(s["session_id"])["ok"], True)
        g = self.wait(lambda: (lambda g: g if g["state"] != "pending" else None)(
            self.auth.get_login_session(s["session_id"])))
        self.assertEqual((g["state"], g["error"]), ("failed", "Sign-in was cancelled."))
        self.assertIn(("provider.auth.cancel", {"instanceId": "antigravity", "flowId": "flow-1"}), self.t3.calls)
        self.assertFalse(self.provider()["linked"])
        self.wait(lambda: not self.bridge.setup_active)

    def test_park_ends_the_sign_in(self):
        s = self.sign_in()
        self.svc.park()
        g = self.wait(lambda: (lambda g: g if g["state"] != "pending" else None)(
            self.auth.get_login_session(s["session_id"])))
        self.assertEqual(g["state"], "failed")
        self.svc.resume()

    def test_unlink_signs_out_through_t3_and_drops_the_token(self):
        s = self.sign_in()
        self.assertTrue(self.auth.complete_cli_login(s["session_id"], "4/good-code", wait_s=5)["ok"])
        self.wait(lambda: not self.bridge.setup_active)
        tok = os.path.join(self.base, t3_bridge.ANTIGRAVITY_TOKEN_FILE)
        self.assertTrue(os.path.isfile(tok))
        res = self.auth.unlink("antigravity")
        self.assertTrue(res["ok"])
        self.assertIn(("provider.auth.logout", {"instanceId": "antigravity"}), self.t3.calls)
        self.assertFalse(os.path.exists(tok))
        self.assertFalse(self.provider()["linked"])

    def test_antigravity_build_uses_t3_provider_and_default_model(self):
        s = self.sign_in()
        self.assertTrue(self.auth.complete_cli_login(s["session_id"], "4/good-code", wait_s=5)["ok"])
        self.wait(lambda: not self.bridge.setup_active)
        res = self.svc.create_game("lava sumo")
        self.assertTrue(res["ok"], res)
        self.wait(lambda: not self.svc.get_job(res["job"]["job_id"])["active"])
        self.assertEqual(self.svc.get_job(res["job"]["job_id"])["stage"], "ready")
        start = next(a for a in self.cli_calls if a[:2] == ["thread", "start"])
        i = start.index("--provider")
        self.assertEqual(start[i:i + 4], ["--provider", "antigravity", "--model", "antigravity-default"])
        cfg = self.t3.settings["providerInstances"]["antigravity"]["config"]
        self.assertEqual(cfg.get("authMethod"), "oauth-personal")

    def test_gemini_key_links_builds_through_t3_settings_and_is_cleared(self):
        key = "AIzaSyTestKey1234567890abcd"
        res = self.auth.set_api_key("antigravity", key)
        self.assertTrue(res["ok"])
        p = self.provider()
        self.assertEqual((p["linked"], p["mode"], p["detail"]), (True, "api_key", "Gemini API key (…abcd)"))
        self.assertEqual(self.auth.fast_model_credentials(), ("antigravity", key))
        env, pid = self.auth.agent_env()
        self.assertEqual(pid, "antigravity")
        self.assertNotIn(key, json.dumps(env), "T3 takes the key from its settings, never the env")
        job = self.svc.create_game("lava sumo")
        self.assertTrue(job["ok"], job)
        self.wait(lambda: not self.svc.get_job(job["job"]["job_id"])["active"])
        muts = [p["providerInstanceMutation"]["instance"]["config"] for m, p in self.t3.calls
                if m == "server.updateSettings"]
        self.assertEqual(muts[0], {"authMethod": "gemini-api-key", "apiKey": key})
        self.assertEqual(muts[-1], {"authMethod": "oauth-personal", "apiKey": ""}, "the key leaves T3 after the job")


class GeminiKeyOnlyTests(_Base):
    """A Gemini key alone: agy still has to be installed (T3 never does it on
    its own), and a key added for the option cards keeps builds where they are."""

    KEY = "AIzaSyTestKey1234567890abcd"

    def test_linking_the_key_installs_agy_in_the_background(self):
        res = self.auth.set_api_key("antigravity", self.KEY)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["active_provider"], "antigravity")
        sess = res.get("setup_session")
        self.assertTrue(sess and sess["kind"] == "install", res)
        self.wait(lambda: antigravity.installed_version(self.base))
        g = self.wait(lambda: (lambda g: g if g["state"] != "pending" else None)(
            self.auth.get_login_session(sess["session_id"])))
        self.assertEqual((g["state"], g["phase"]), ("linked", "succeeded"))
        self.wait(lambda: not self.bridge.setup_active)
        methods = [m for m, _ in self.t3.calls]
        self.assertIn("provider.install.start", methods)
        self.assertNotIn("provider.auth.start", methods, "no Google sign-in for a key")
        self.assertFalse(self.provider()["signed_in"])
        self.assertNotIn(self.KEY, json.dumps(self.auth.status()))

    def test_a_build_installs_agy_when_it_isnt_there(self):
        self.auth._maybe_install_antigravity = lambda: None  # as if the console was off meanwhile
        self.assertTrue(self.auth.set_api_key("antigravity", self.KEY)["ok"])
        self.assertIsNone(antigravity.installed_version(self.base))
        messages = []
        real_update = self.svc._update_job

        def spy(job_id, **fields):
            if "message" in fields:
                messages.append(fields["message"])
            return real_update(job_id, **fields)

        self.svc._update_job = spy
        job = self.svc.create_game("lava sumo")
        self.assertTrue(job["ok"], job)
        self.wait(lambda: not self.svc.get_job(job["job"]["job_id"])["active"])
        self.assertEqual(self.svc.get_job(job["job"]["job_id"])["stage"], "ready")
        self.assertEqual(antigravity.installed_version(self.base), "1.5.18")
        self.assertIn("provider.install.start", [m for m, _ in self.t3.calls])
        self.assertTrue(any(a[:2] == ["thread", "start"] for a in self.cli_calls))
        self.assertTrue(any("Downloading Google Antigravity" in m for m in messages), messages)

    def test_failed_install_fails_the_build_clearly(self):
        self.auth._maybe_install_antigravity = lambda: None
        self.assertTrue(self.auth.set_api_key("antigravity", self.KEY)["ok"])
        orig = self.t3.handle

        def handle(method, payload):
            if method == "provider.install.start":
                self.t3.calls.append((method, payload))
                self.t3.push_install(phase="failed", message="Antigravity needs a kernel with 4 KiB memory pages.")
                return dict(self.t3.install)
            return orig(method, payload)

        self.t3.handle = handle
        job = self.svc.create_game("lava sumo")
        self.assertTrue(job["ok"], job)
        self.wait(lambda: not self.svc.get_job(job["job"]["job_id"])["active"])
        j = self.svc.get_job(job["job"]["job_id"])
        self.assertEqual(j["stage"], "failed")
        self.assertIn("4 KiB", j["error"])
        self.assertFalse(any(a[:2] == ["thread", "start"] for a in self.cli_calls))

    def test_key_for_option_cards_keeps_builds_on_the_linked_provider(self):
        self.assertTrue(self.auth.set_api_key("claude", "sk-ant-test-key-12345678")["ok"])
        res = self.auth.set_api_key("antigravity", self.KEY)
        self.assertTrue(res["ok"])
        self.assertEqual(res["active_provider"], "claude")
        self.assertNotIn("setup_session", res, "nothing to install for the option cards")
        self.assertEqual(self.auth.agent_env()[1], "claude")
        time.sleep(0.1)
        self.assertNotIn("provider.install.start", [m for m, _ in self.t3.calls])
        # Switching builds to Antigravity installs agy.
        sw = self.auth.set_active_provider("antigravity")
        self.assertTrue(sw["ok"])
        self.assertEqual(sw["setup_session"]["kind"], "install")
        self.wait(lambda: antigravity.installed_version(self.base))
        self.wait(lambda: not self.bridge.setup_active)


class SetupRaceTests(_Base):
    def test_sign_in_is_refused_once_a_build_is_admitted(self):
        # Admitted (active) but its server isn't up yet: setup can't slip in.
        with self.svc._lock:
            self.svc._jobs["job-x"] = {"active": True}
            self.svc._active_job_id = "job-x"
        s = self.auth.start_cli_login("antigravity")
        self.assertFalse(s["ok"])
        self.assertIn("being built", s["detail"])
        self.assertFalse(self.bridge.setup_active)
        with self.svc._lock:
            self.svc._jobs["job-x"]["active"] = False
        self.assertTrue(self.sign_in()["ok"])
        self.auth.cancel_login(self.auth.antigravity.status()["session_id"])
        self.wait(lambda: not self.bridge.setup_active)

    def test_sign_in_replacing_an_install_keeps_the_download_going(self):
        self.t3.install_release.clear()
        res = self.auth.set_api_key("antigravity", "AIzaSyTestKey1234567890abcd")
        inst = res["setup_session"]
        self.wait(lambda: "provider.install.start" in [m for m, _ in self.t3.calls])
        s = self.auth.start_cli_login("antigravity")
        self.assertTrue(s["ok"], s)
        g = self.wait(lambda: (lambda g: g if g["state"] != "pending" else None)(
            self.auth.get_login_session(inst["session_id"])))
        self.assertEqual(g["state"], "failed")
        self.assertTrue(self.bridge.setup_active, "the server stays up between the two")
        self.t3.install_release.set()
        self.wait(lambda: self.auth.get_login_session(s["session_id"]).get("auth_url"))
        methods = [m for m, _ in self.t3.calls]
        self.assertNotIn("provider.install.cancel", methods)
        self.assertEqual(methods.count("provider.install.start"), 1)
        self.auth.cancel_login(s["session_id"])
        self.wait(lambda: not self.bridge.setup_active)


class JailMaskTests(unittest.TestCase):
    def test_antigravity_sign_in_is_hidden_from_other_providers_jobs(self):
        with tempfile.TemporaryDirectory() as d:
            b = t3_bridge.T3ServerBridge(os.path.join(d, "studio", "t3"))
            tok = os.path.join(b.base_dir, t3_bridge.ANTIGRAVITY_TOKEN_FILE)
            os.makedirs(os.path.dirname(tok))
            with open(tok, "w") as f:
                f.write("{}")
            codex = os.path.join(b.home_dir, ".codex", "auth.json")
            os.makedirs(os.path.dirname(codex))
            with open(codex, "w") as f:
                f.write("{}")
            prof = os.path.join(b.base_dir, t3_bridge.ANTIGRAVITY_PROFILE_DIR)
            # The whole agy profile (acp_token.json, antigravity-oauth-token,
            # anything else agy keeps) is hidden from a Claude job.
            claude_masks = b._home_masks({"ANTHROPIC_API_KEY": "k"})
            self.assertIn(prof, claude_masks)
            argv = t3_bridge.build_sandbox_argv(["t3"], rw_paths=[b.base_dir], masks=claude_masks)
            i = argv.index(prof)
            self.assertEqual(argv[i - 1], "--tmpfs")
            self.assertLess(argv.index(b.base_dir), i, "the mask comes after the state dir's bind")
            ag = b._home_masks({t3_bridge.PROVIDER_MARKER_ENV: "antigravity"})
            self.assertNotIn(prof, ag)
            self.assertNotIn(tok, ag)
            self.assertIn(codex, ag)
            self.assertEqual(t3_bridge.provider_from_env({t3_bridge.PROVIDER_MARKER_ENV: "antigravity"}),
                             "antigravity")
            self.assertEqual(b._home_masks({"HOME": "/x"}), [], "no provider named: nothing to hide")
            # The setup-only server (agy's install, sign-in and sign-out run
            # in it) holds no keys and has the other providers' files masked.
            senv = b.setup_env()
            self.assertEqual(senv[t3_bridge.PROVIDER_MARKER_ENV], "antigravity")
            self.assertFalse({"ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY", "GEMINI_API_KEY"} & set(senv))
            self.assertIn(codex, b._home_masks(senv))
            self.assertEqual(os.path.basename(os.path.dirname(t3_bridge.ANTIGRAVITY_PROFILE_DIR)), "antigravity")

    def test_missing_profile_is_made_so_it_can_be_masked(self):
        with tempfile.TemporaryDirectory() as d:
            b = t3_bridge.T3ServerBridge(os.path.join(d, "studio", "t3"))
            prof = os.path.join(b.base_dir, t3_bridge.ANTIGRAVITY_PROFILE_DIR)
            self.assertFalse(os.path.exists(prof))
            self.assertIn(prof, b._home_masks({"OPENAI_API_KEY": "k"}))
            self.assertTrue(os.path.isdir(prof))
            # A planted symlink on the way isn't followed (nor masked).
            shutil.rmtree(os.path.join(b.base_dir, "userdata"))
            os.makedirs(os.path.join(b.base_dir, "userdata", "providers"))
            os.symlink(d, os.path.join(b.base_dir, "userdata", "providers", "antigravity"))
            self.assertNotIn(prof, b._home_masks({"OPENAI_API_KEY": "k"}))


class SetupLeaseTests(unittest.TestCase):
    def test_job_end_waits_for_setup_and_setup_server_stops_after(self):
        with tempfile.TemporaryDirectory() as d:
            b = t3_bridge.T3ServerBridge(os.path.join(d, "studio", "t3"), command_runner=fake_runner([]))
            stops = []
            real_stop = b.stop
            b.stop = lambda: (stops.append(1), real_stop())[1]
            b.acquire_setup()
            self.assertTrue(b.setup_active)
            self.assertFalse(b.release_job(), "a job ending while setup runs leaves the server")
            self.assertFalse(b.invalidate_env(), "the setup server holds no credentials")
            self.assertEqual(stops, [])
            self.assertTrue(b.release_setup())
            self.assertEqual(stops, [1])
            self.assertFalse(b.setup_active)
            # Two leases (a sign-in and a sign-out): only the last one stops it.
            self.assertTrue(b.reserve_setup())
            b.acquire_setup(reserved=True)
            b.acquire_setup()
            self.assertFalse(b.release_setup())
            self.assertEqual(stops, [1])
            self.assertTrue(b.release_setup())
            self.assertEqual(stops, [1, 1])
            b.park()
            with self.assertRaises(t3_bridge.StudioParked):
                b.acquire_setup()
            self.assertFalse(b.setup_active)


class BridgeSessionTests(unittest.TestCase):
    def test_rpc_session_is_issued_scoped_and_revoked(self):
        calls = []
        sid = "122e3c6b-e514-49f8-af5c-dcaab991cbc5"
        tok = "eyJ2IjoxLCJraW5kIjoic2Vzc2lvbiJ9.sig-" + "x" * 20

        def run(args, env=None, timeout_s=60):
            calls.append(list(args))
            if args[:3] == ["auth", "session", "issue"]:
                return 0, "note: something\n" + json.dumps({"sessionId": sid, "token": tok}, indent=2), ""
            return 0, f"Revoked session {sid}.", ""

        with tempfile.TemporaryDirectory() as d:
            b = t3_bridge.T3ServerBridge(os.path.join(d, "studio", "t3"), command_runner=run)
            self.assertEqual(b.issue_session(), (tok, sid))
            issue = calls[0]
            self.assertIn("--json", issue)
            scopes = [issue[i + 1] for i, a in enumerate(issue) if a == "--scope"]
            self.assertEqual(scopes, list(t3_bridge.T3_RPC_SCOPES))
            self.assertTrue(b.revoke_session(sid))
            self.assertEqual(calls[-1], ["auth", "session", "revoke", "--base-dir", b.base_dir, sid])
            self.assertFalse(b.revoke_session("--all"), "never a flag")
            self.assertEqual(len(calls), 2)

    def test_a_second_caller_waits_for_the_server_another_is_starting(self):
        with tempfile.TemporaryDirectory() as d:
            b = t3_bridge.T3ServerBridge(os.path.join(d, "studio", "t3"))
            ws = b.setup_workspace()
            env = b.setup_env()

            class Proc:
                pid = 1

                def poll(self):
                    return None

            proc = Proc()
            with b._lock:
                b._proc, b.port = proc, 45678
                b._fingerprint = t3_bridge._env_fingerprint(env, os.path.realpath(ws))
                b._ready_proc = None
            threading.Timer(0.3, lambda: setattr(b, "_ready_proc", proc)).start()
            t0 = time.monotonic()
            self.assertEqual(b.ensure_started(env=env, workspace_dir=ws), 45678)
            self.assertGreaterEqual(time.monotonic() - t0, 0.25, "it waited for readiness")
            with b._lock:
                b._proc = None


if __name__ == "__main__":
    unittest.main()
