"""Google Antigravity through T3's own managed install and Google sign-in.

T3 Code (0.1.11) downloads `agy` itself from Google's manifest (SHA-512
checked) into `<t3 base>/tools/antigravity-acp/<platform>-<arch>/`, and runs
the Google sign-in with `agy acp --login`'s code flow: T3 hands out an
accounts.google.com link, Google sends the browser to antigravity.google,
which shows a code to paste back. That works from a phone, so the companion
page mirrors the Codex device-code UX: open the link, paste the code.

This module drives that over the studio's own jailed T3 server
(T3ServerBridge.acquire_setup + open_rpc): enable the provider instance,
install (with progress), sign in, sign out. The sign-in itself stays in T3's
state dir (`<base>/userdata/providers/antigravity/<sha256(id)>`), which
persists across server restarts and is what later jailed builds use.

Nothing here logs the sign-in link, the pasted code or tokens.
"""

import json
import os
import platform
import queue
import secrets
import threading
import time

from studio import t3_bridge, t3_rpc

INSTANCE = t3_bridge.ANTIGRAVITY_INSTANCE
DRIVER = "antigravity"
SIGNIN_TIMEOUT_S = 330.0  # T3's own flow lasts 5 minutes
INSTALL_TIMEOUT_S = 45 * 60.0  # T3's DOWNLOAD_TIMEOUT
SESSION_KEEP_S = 600.0
_TERMINAL_INSTALL = ("succeeded", "failed", "cancelled")
_TERMINAL_AUTH = ("succeeded", "failed", "cancelled")


class SetupFailed(Exception):
    pass


def _node_arch():
    m = platform.machine().lower()
    return {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64",
            "armv7l": "arm", "i686": "ia32", "i386": "ia32"}.get(m, m)


def managed_install_dir(base_dir):
    plat = "linux" if os.uname().sysname.lower() == "linux" else os.uname().sysname.lower()
    return os.path.join(base_dir, "tools", "antigravity-acp", f"{plat}-{_node_arch()}")


def installed_version(base_dir):
    """The version of T3's managed agy (from its own records), or None."""
    d = managed_install_dir(base_dir)
    try:
        with open(os.path.join(d, "active.json"), "r", encoding="utf-8") as f:
            rel = json.load(f).get("releaseId")
        if not isinstance(rel, str) or len(rel) != 64 or not all(c in "0123456789abcdef" for c in rel):
            return None
        with open(os.path.join(d, "versions", rel, ".install-complete.json"), "r", encoding="utf-8") as f:
            ver = json.load(f).get("version")
        return ver if isinstance(ver, str) and ver else None
    except (OSError, ValueError, AttributeError):
        return None


def token_path(base_dir):
    return os.path.join(base_dir, t3_bridge.ANTIGRAVITY_TOKEN_FILE)


def has_signin_on_disk(base_dir):
    if t3_bridge._first_link(base_dir, t3_bridge.ANTIGRAVITY_TOKEN_FILE) is not None:
        return False
    try:
        return os.path.getsize(token_path(base_dir)) > 0
    except OSError:
        return False


def remove_signin_on_disk(base_dir):
    """Drop agy's stored Google token (never following a planted symlink)."""
    link = t3_bridge._first_link(base_dir, t3_bridge.ANTIGRAVITY_TOKEN_FILE)
    try:
        os.unlink(link or token_path(base_dir))
        return True
    except OSError:
        return False


# -- RPC steps (each takes a T3RpcClient) ------------------------------------

def ensure_instance(client, *, auth_method="oauth-personal", api_key=None):
    """Turn the Antigravity provider instance on, with `auth_method`.

    `api_key` "" clears a stored key, None leaves it as it is. Returns True
    when settings changed.
    """
    st = client.call("server.getSettings", {})
    cur = ((st or {}).get("providerInstances") or {}).get(INSTANCE) or {}
    cfg = dict(cur.get("config") or {}) if isinstance(cur.get("config"), dict) else {}
    want = {"authMethod": auth_method}
    if api_key is not None:
        want["apiKey"] = api_key
    same = (cur.get("driver") == DRIVER and cur.get("enabled") is True
            and cfg.get("authMethod", "oauth-personal") == auth_method
            and (api_key is None or (api_key == "" and not cfg.get("apiKey"))))
    if same:
        return False
    # A stored key reads back masked: never send that back as the key.
    cfg = {k: v for k, v in cfg.items() if k != "apiKey"}
    cfg.update(want)
    client.call("server.updateSettings", {
        "patch": {},
        "providerInstanceMutation": {
            "operation": "upsert", "instanceId": INSTANCE,
            "instance": {"driver": DRIVER, "enabled": True, "config": cfg},
        },
    })
    return True


def provider_entry(client, *, timeout=90.0, appear_s=30.0):
    """T3's provider row for antigravity. Right after the instance is
    enabled T3 registers it asynchronously, and on the console's slower ARM
    cores the first refresh can still leave it out: refresh again, for up
    to appear_s, before saying it isn't there."""
    deadline = time.monotonic() + appear_s
    while True:
        res = client.call("server.refreshProviders", {"instanceId": INSTANCE}, timeout=timeout)
        for p in (res or {}).get("providers") or []:
            if isinstance(p, dict) and p.get("instanceId") == INSTANCE:
                return p
        if time.monotonic() >= deadline:
            return None
        time.sleep(1.0)


def summarize_provider(p):
    if not isinstance(p, dict):
        return {}
    a = p.get("auth") if isinstance(p.get("auth"), dict) else {}
    return {
        "enabled": bool(p.get("enabled")),
        "installed": bool(p.get("installed")),
        "version": p.get("version") if isinstance(p.get("version"), str) else None,
        "status": p.get("status"),
        "auth_status": a.get("status") or "unknown",
        "email": a.get("email") if isinstance(a.get("email"), str) else None,
        "message": str(p.get("message") or "")[:300],
    }


def install_state(client, *, timeout=15.0):
    sub = client.subscribe("provider.install.subscribe", {"instanceId": INSTANCE})
    try:
        return sub.next(timeout=timeout)
    finally:
        sub.close()


def _public_install(s):
    s = s if isinstance(s, dict) else {}
    return {
        "phase": s.get("phase") or "idle",
        "downloaded_bytes": int(s.get("downloadedBytes") or 0),
        "total_bytes": s.get("totalBytes") if isinstance(s.get("totalBytes"), int) else None,
        "version": s.get("version"),
        "installed_version": s.get("installedVersion"),
        "message": str(s.get("message") or "")[:300],
    }


_BUSY_INSTALL = ("downloading", "extracting", "verifying")

# A pending session's fields that studio status (and so the TV) carries.
SESSION_STATUS_FIELDS = ("kind", "state", "auth_url", "needs_code", "instructions", "message", "code_error")


def run_install(client, *, first=None, on_state=None, should_cancel=None, cancel_in_t3=None,
                timeout=INSTALL_TIMEOUT_S):
    """Install T3's managed agy (provider.install.start) and follow it to the end.

    `first` is the install state already seen (an install T3 is running is
    followed, not started again). `on_state(public_state)` gets each update;
    `should_cancel()` True stops it (and T3's download too, unless
    `cancel_in_t3()` says to leave it running). Raises SetupFailed.
    """
    sub = client.subscribe("provider.install.subscribe", {"instanceId": INSTANCE})
    op_id = None
    try:
        cur = sub.next(timeout=15)
        first = first if isinstance(first, dict) else cur
        if (cur or {}).get("phase") in ("idle", "succeeded") and (cur or {}).get("installedVersion"):
            return cur
        if (first or {}).get("phase") not in _BUSY_INSTALL and (cur or {}).get("phase") not in _BUSY_INSTALL:
            st = client.call("provider.install.start", {"instanceId": INSTANCE}, timeout=60)
            op_id = (st or {}).get("operationId")
            if on_state is not None:
                on_state(_public_install(st))
        deadline = time.monotonic() + timeout
        while True:
            if should_cancel is not None and should_cancel():
                if op_id and (cancel_in_t3 is None or cancel_in_t3()):
                    try:
                        client.call("provider.install.cancel", {"instanceId": INSTANCE, "operationId": op_id})
                    except t3_rpc.T3RpcError:
                        pass
                raise SetupFailed("The Antigravity install was cancelled.")
            if time.monotonic() > deadline:
                raise SetupFailed("Downloading Antigravity took too long. Try again.")
            try:
                s = sub.next(timeout=0.5)
            except t3_rpc.T3RpcTimeout:
                continue
            except StopIteration:
                raise SetupFailed("T3 stopped reporting the Antigravity install.") from None
            op_id = op_id or s.get("operationId")
            if on_state is not None:
                on_state(_public_install(s))
            phase = s.get("phase")
            if phase == "succeeded" or (phase == "idle" and s.get("installedVersion")):
                return s
            if phase in ("failed", "cancelled"):
                raise SetupFailed(str(s.get("message") or "Antigravity couldn't be installed.")[:300])
    finally:
        sub.close()


def ensure_installed(client, base_dir, **kw):
    """run_install() unless T3's managed agy is already there. Returns its version."""
    ver = installed_version(base_dir)
    if ver:
        return ver
    st = run_install(client, **kw)
    return installed_version(base_dir) or (st or {}).get("installedVersion") or (st or {}).get("version")


class AntigravitySetup:
    """Install + Google sign-in sessions for the Antigravity provider.

    A session looks like a StudioAuth CLI sign-in (session_id, provider,
    state pending|linked|failed, auth_url, needs_code, instructions, error)
    plus `phase` and `install` progress. One runs at a time.
    """

    def __init__(self, bridge, *, on_linked=None, on_update=None, reserve=None):
        self.bridge = bridge
        # reserve(allow_job) -> bool: take a setup lease now, False when a
        # build is running (StudioService checks its own jobs too).
        self.reserve = reserve or (lambda allow_job: bridge.reserve_setup(allow_job=allow_job))
        self.on_linked = on_linked   # (info: dict) -> None, after a sign-in
        self.on_update = on_update   # () -> None, on progress (throttled)
        self._lock = threading.RLock()
        self._sessions = {}
        self._provider = {}
        self._last_note = 0.0

    @property
    def base_dir(self):
        return self.bridge.base_dir

    # -- status ---------------------------------------------------------------

    def status(self):
        """What's known without asking T3 (never blocks on the server)."""
        with self._lock:
            cur = next((s for s in self._sessions.values() if s["state"] == "pending"), None)
            prov = dict(self._provider)
            fields = {k: cur.get(k) for k in SESSION_STATUS_FIELDS} if cur else {}
        ver = installed_version(self.base_dir)
        out = {
            "installed": bool(ver),
            "installed_version": ver,
            "install": dict(cur["install"]) if cur and cur.get("install") else None,
            "phase": cur["phase"] if cur else None,
            "session_id": cur["session_id"] if cur else None,
            "signed_in_on_disk": has_signin_on_disk(self.base_dir),
        }
        # The running session's link and prompt, so the TV can show the QR
        # from the "studio" event at the phase change, without asking.
        out.update(fields)
        if prov:
            out["t3"] = prov
        return out

    def _note(self, force=False):
        cb = self.on_update
        now = time.monotonic()
        if cb is None or (not force and now - self._last_note < 1.0):
            return
        self._last_note = now
        try:
            cb()
        except Exception:  # noqa: BLE001
            pass

    def _set(self, sess, **fields):
        with self._lock:
            sess.update(fields)

    def _public(self, sess):
        with self._lock:
            out = {k: v for k, v in sess.items() if not k.startswith("_")}
            if isinstance(out.get("install"), dict):
                out["install"] = dict(out["install"])
            return out

    def get(self, session_id):
        with self._lock:
            sess = self._sessions.get(session_id)
            return self._public(sess) if sess else None

    def _prune(self):
        now = time.time()
        for sid, s in list(self._sessions.items()):
            if s["state"] != "pending" and now - s.get("ended_at", now) > SESSION_KEEP_S:
                del self._sessions[sid]

    # -- start / code / cancel ---------------------------------------------------

    def _failed(self, sid, kind, error):
        return {"session_id": sid, "provider": "antigravity", "kind": kind, "state": "failed",
                "phase": "failed", "auth_url": "", "user_code": "", "needs_code": False,
                "instructions": "", "message": "", "code_error": "", "install": None,
                "started_at": time.time(), "error": error}

    def start(self, *, session_id=None, wait_s=8.0, install_only=False):
        """Install agy if needed, then start Google sign-in (or only install,
        `install_only`: a Gemini key was linked). Returns the session."""
        sid = session_id or secrets.token_hex(8)
        kind = "install" if install_only else "sign_in"
        with self._lock:
            pending = [s for s in self._sessions.values() if s["state"] == "pending"]
            if install_only and pending:
                # A sign-in (or install) under way installs agy anyway.
                return self._public(pending[0])
        # The lease first: the session this one replaces gives its own back
        # as it ends, and the server must stay up between the two.
        try:
            reserved = self.reserve(False)
        except t3_bridge.StudioParked:
            return self._failed(sid, kind, "Couchmix Studio is paused while a game runs. Try again after it.")
        if not reserved:
            # A build's jail is set up for its provider (it hides agy's
            # sign-in): set up Antigravity after the build.
            return self._failed(sid, kind, "A game is being built right now. Sign in with Google once it's done."
                                if not install_only else
                                "A game is being built right now. Antigravity installs once it's done.")
        with self._lock:
            for s in self._sessions.values():
                if s["state"] == "pending" and s.get("kind") == "install":
                    # Its download goes on, for this sign-in to follow.
                    s["_keep_install"] = True
        self.cancel(reason="A newer sign-in replaced this one.")
        sess = {
            "session_id": sid,
            "provider": "antigravity",
            "kind": kind,
            "state": "pending",
            "phase": "preparing",
            "auth_url": "",
            "user_code": "",
            "needs_code": False,
            "instructions": "Getting Google Antigravity ready on your console…",
            "message": "",
            "error": "",
            "code_error": "",
            "install": None,
            "started_at": time.time(),
            "_codes": queue.Queue(),
            "_cancel": threading.Event(),
            "_code_done": threading.Event(),
        }
        with self._lock:
            self._prune()
            self._sessions[sid] = sess
        try:
            threading.Thread(target=self._run, args=(sess,), daemon=True, name="studio-antigravity").start()
        except BaseException:
            self.bridge.release_setup()
            self._finish(sess, "failed", "Sign-in couldn't start.")
            raise
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            with self._lock:
                if sess["state"] != "pending" or sess["auth_url"] or sess["phase"] == "installing":
                    break
            time.sleep(0.05)
        return self._public(sess)

    def submit_code(self, session_id, code, *, wait_s=20.0):
        with self._lock:
            sess = self._sessions.get(session_id)
        if not sess:
            return None
        code = str(code or "").strip()
        if not code:
            return self._public(sess)  # just the session as it is: never waits
        if sess["state"] == "pending":
            sess["_code_done"].clear()
            self._set(sess, code_error="")
            sess["_codes"].put(code)
            sess["_code_done"].wait(wait_s)
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            with self._lock:
                if sess["state"] != "pending" or sess["code_error"]:
                    break
            time.sleep(0.05)
        return self._public(sess)

    def cancel(self, session_id=None, *, reason="Sign-in was cancelled."):
        n = 0
        with self._lock:
            for s in self._sessions.values():
                if s["state"] == "pending" and (session_id is None or s["session_id"] == session_id):
                    s["_cancel_reason"] = reason
                    s["_cancel"].set()
                    n += 1
        return n

    # -- worker ------------------------------------------------------------------

    def _finish(self, sess, state, error=""):
        with self._lock:
            if sess["state"] != "pending":
                return
            sess.update(state=state, error=error, ended_at=time.time(), needs_code=False)
            if state == "linked":
                sess.update(phase="succeeded", auth_url="",
                            instructions="Google Antigravity is installed." if sess.get("kind") == "install"
                            else "Signed in with Google.")
        sess["_code_done"].set()
        self._note(force=True)

    def _cancelled(self, sess):
        if sess["_cancel"].is_set():
            raise SetupFailed(sess.get("_cancel_reason") or "Sign-in was cancelled.")

    def _run(self, sess):
        leased = False
        try:
            try:
                # The lease start() reserved: acquire_setup gives it back
                # itself when it raises.
                self.bridge.acquire_setup(reserved=True)
                leased = True
            except t3_bridge.StudioParked:
                raise SetupFailed("Couchmix Studio is paused while a game runs. Try again after it.") from None
            except Exception as e:  # noqa: BLE001
                raise SetupFailed(f"The studio's T3 server didn't start: {str(e)[:200]}") from None
            self._cancelled(sess)
            with self.bridge.open_rpc() as client:
                ensure_instance(client)
                self._cancelled(sess)
                st = install_state(client)
                ver = installed_version(self.base_dir) or (st or {}).get("installedVersion")
                if not ver or (st or {}).get("phase") in _BUSY_INSTALL:
                    self._install(client, sess, st)
                self._cancelled(sess)
                info = {}
                if sess.get("kind") != "install":
                    self._sign_in(client, sess)
                    try:
                        info = summarize_provider(provider_entry(client))
                        with self._lock:
                            self._provider = info
                    except t3_rpc.T3RpcError:
                        pass
            self._finish(sess, "linked")
            cb = self.on_linked if sess.get("kind") != "install" else None
            if cb is not None:
                try:
                    cb(info)
                except Exception:  # noqa: BLE001
                    pass
        except SetupFailed as e:
            self._finish(sess, "failed", str(e))
        except t3_rpc.T3RpcClosed:
            msg = sess.get("_cancel_reason") if sess["_cancel"].is_set() else None
            self._finish(sess, "failed", msg or "The studio's T3 server stopped. Tap Sign in to try again.")
        except t3_rpc.T3RpcError as e:
            self._finish(sess, "failed", e.detail[:300])
        except Exception as e:  # noqa: BLE001
            self._finish(sess, "failed", f"Sign-in failed: {type(e).__name__}")
        finally:
            if leased:
                try:
                    self.bridge.release_setup()
                except Exception:  # noqa: BLE001
                    pass

    def _install(self, client, sess, first):
        self._set(sess, phase="installing", instructions="Downloading Google Antigravity to your console…",
                  install=_public_install(first))
        self._note(force=True)

        def on_state(pub):
            self._set(sess, install=pub)
            self._note()

        try:
            run_install(client, first=first, on_state=on_state, should_cancel=sess["_cancel"].is_set,
                        cancel_in_t3=lambda: not sess.get("_keep_install"))
        except SetupFailed:
            self._cancelled(sess)
            raise

    def _sign_in(self, client, sess):
        self._set(sess, phase="starting", instructions="Starting Google sign-in…")
        self._note(force=True)
        sub = client.subscribe("provider.auth.subscribe", {"instanceId": INSTANCE})
        flow = None
        interaction = None
        try:
            st = client.call("provider.auth.start", {"instanceId": INSTANCE}, timeout=60)
            flow = (st or {}).get("flowId")
            if not flow:
                raise SetupFailed(str((st or {}).get("message") or "T3 didn't start Google sign-in."))
            deadline = time.monotonic() + SIGNIN_TIMEOUT_S
            while True:
                if sess["_cancel"].is_set():
                    try:
                        client.call("provider.auth.cancel", {"instanceId": INSTANCE, "flowId": flow})
                    except t3_rpc.T3RpcError:
                        pass
                    self._cancelled(sess)
                if time.monotonic() > deadline:
                    raise SetupFailed("Google sign-in expired. Tap Sign in to start again.")
                try:
                    code = sess["_codes"].get_nowait()
                except queue.Empty:
                    code = None
                if code is not None:
                    self._send_code(client, sess, flow, interaction, code)
                try:
                    s = sub.next(timeout=0.25)
                except t3_rpc.T3RpcTimeout:
                    continue
                except StopIteration:
                    raise SetupFailed("T3 stopped the Google sign-in.") from None
                if s.get("flowId") not in (flow, None):
                    continue
                phase = s.get("phase")
                msg = str(s.get("message") or "")[:300]
                if phase == "waiting" and s.get("authorizationUrl"):
                    interaction = s.get("interaction") if isinstance(s.get("interaction"), dict) else None
                    paste = bool(interaction) and interaction.get("type") in ("credentials", "browser")
                    self._set(sess, phase="waiting", auth_url=str(s["authorizationUrl"]), needs_code=paste,
                              message=msg, instructions=(
                                  "Open the link on your phone and sign in with Google. "
                                  "Then paste the code the Antigravity page shows below."
                                  if not interaction or interaction.get("type") == "credentials" else
                                  "Open the link on your phone and sign in with Google. "
                                  "Then paste the address the page ended on below."))
                    self._note(force=True)
                elif phase == "verifying":
                    self._set(sess, phase="verifying", needs_code=False, message=msg,
                              instructions="Checking your Google account…")
                    self._note(force=True)
                elif phase == "starting":
                    self._set(sess, message=msg)
                elif phase == "succeeded":
                    return
                elif phase in ("failed", "cancelled"):
                    raise SetupFailed(msg or "Google sign-in didn't finish. Tap Sign in to try again.")
                elif phase == "idle" and s.get("flowId") is None and sess.get("phase") in ("waiting", "verifying"):
                    raise SetupFailed(msg or "Google sign-in ended. Tap Sign in to try again.")
        finally:
            sub.close()

    def _send_code(self, client, sess, flow, interaction, code):
        try:
            if interaction and interaction.get("type") == "browser":
                client.call("provider.auth.complete",
                            {"instanceId": INSTANCE, "flowId": flow, "callbackUrl": code}, timeout=60)
            else:
                iid = (interaction or {}).get("id") or flow
                client.call("provider.auth.respond", {
                    "instanceId": INSTANCE, "flowId": flow, "interactionId": iid,
                    "response": {"type": "credentials", "values": {"code": code}},
                }, timeout=30)
            self._set(sess, phase="verifying", needs_code=False, instructions="Checking your Google account…")
        except t3_rpc.T3RpcClosed:
            raise
        except t3_rpc.T3RpcError as e:
            # The flow stays open: the code can be pasted again.
            self._set(sess, code_error=e.detail[:300])
        finally:
            sess["_code_done"].set()
            self._note(force=True)

    # -- sign out / API key --------------------------------------------------------

    def logout(self):
        """Sign out of Google in agy (T3's provider.auth.logout); the stored
        token is removed either way. Returns (ok, detail)."""
        self.cancel(reason="Signed out.")
        detail = ""
        ok = False
        leased = False
        try:
            self.bridge.acquire_setup()
            leased = True
            if installed_version(self.base_dir):
                with self.bridge.open_rpc(timeout=30) as client:
                    client.call("provider.auth.logout", {"instanceId": INSTANCE}, timeout=120)
            ok = True
        except t3_bridge.StudioParked:
            detail = "paused"
        except t3_rpc.T3RpcError as e:
            detail = e.detail[:200]
        except Exception as e:  # noqa: BLE001
            detail = str(e)[:200]
        finally:
            if leased:
                try:
                    self.bridge.release_setup()
                except Exception:  # noqa: BLE001
                    pass
        remove_signin_on_disk(self.base_dir)
        with self._lock:
            self._provider = {}
        return ok, detail
