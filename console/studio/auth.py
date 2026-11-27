"""AI provider account linking & credential storage for couchmix-studio.

Supports:
  - Claude (Anthropic API key OR `claude setup-token` sign-in, whose
    long-lived OAuth token is captured and handed to the agent as
    CLAUDE_CODE_OAUTH_TOKEN)
  - OpenAI / Codex (OpenAI API key OR `codex login --device-auth` flow)
  - OpenRouter / custom API key
  - Google Antigravity (T3's own "antigravity" provider, `agy acp`): Google
    sign-in through T3's managed install and sign-in flow (studio.antigravity;
    T3 keeps that sign-in in its state dir), and/or a Gemini API key, which
    also drives the fast option cards (Gemini Flash)

Secrets are written atomically with mode 0600 inside `<studio_dir>/auth/`
and are never returned raw in status payloads or logs. The agent jail
(studio.t3_bridge) never mounts `<studio_dir>/auth/`; an agent only sees the
one secret `agent_env` hands it for the provider it runs on.

That one secret IS readable by the agent: it is in the jailed server's
environment, and the agent shares the server's uid and PID namespace. An
agent could copy it into a game's source, so what gets published or packed
needs a secret scan (sk-ant-, sk-ant-oat, sk-or-, sk- keys). The fix for good
is a loopback proxy that injects the key, so the agent only holds a dummy.
"""

import fcntl
import json
import os
import pty
import re
import secrets
import select
import shutil
import struct
import subprocess
import termios
import threading
import time

from studio import antigravity as studio_antigravity
from studio import t3_bridge

PROVIDERS = {
    "claude": {
        "label": "Claude",
        "env_key": "ANTHROPIC_API_KEY",
        "t3_provider": "claudeAgent",
        "cli_bin": "claude",
        "supports_cli_login": True,
        "key_placeholder": "sk-ant-...",
    },
    "codex": {
        "label": "OpenAI Codex",
        "env_key": "OPENAI_API_KEY",
        "t3_provider": "codex",
        "cli_bin": "codex",
        "supports_cli_login": True,
        "key_placeholder": "sk-...",
    },
    "openrouter": {
        "label": "OpenRouter",
        "env_key": "OPENROUTER_API_KEY",
        "t3_provider": "opencode",
        "cli_bin": None,
        "supports_cli_login": False,
        "key_placeholder": "sk-or-...",
    },
    "antigravity": {
        "label": "Google Antigravity",
        # Only for the fast option cards: T3 takes a Gemini key for builds
        # through its settings (never the env), see StudioService.
        "env_key": "GEMINI_API_KEY",
        "t3_provider": "antigravity",
        "cli_bin": None,
        "supports_cli_login": True,
        # T3 installs agy and runs the Google sign-in itself.
        "t3_managed": True,
        "sign_in_label": "Sign in with Google",
        "key_placeholder": "AIza...",
    },
}
FAST_PROVIDER_ORDER = ("claude", "codex", "openrouter", "antigravity")

CLAUDE_OAUTH_ENV = "CLAUDE_CODE_OAUTH_TOKEN"
LOGIN_TIMEOUT_S = 300.0
# A sign-in session's record is kept this long after it ends, for the phone to poll.
LOGIN_SESSION_KEEP_S = 600.0

# Only https, and the URL must be followed by a terminator so a URL cut off
# at the end of a read isn't taken whole.
_URL_RE = re.compile(r"https://[^\s<>\"'`\x00-\x1f\x7f]+(?=[\s<>\"'`])")
_DEVICE_CODE_RE = re.compile(r"\b([A-Z0-9]{4,5}-[A-Z0-9]{4,5})\b")
_OAUTH_TOKEN_RE = re.compile(r"(sk-ant-oat\d{2}-[A-Za-z0-9_-]{20,})(?=[^A-Za-z0-9_-])")
_OAUTH_ERROR_RE = re.compile(r"OAuth error:?\s*([^\r\n]{0,240})")
# OSC (hyperlinks, title, colour queries): ESC ] ... BEL | ESC \
_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
# CSI: cursor moves stand in for spaces in Ink's output, so they become one.
_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_ESC_RE = re.compile(r"\x1b[ -/]*[0-~]")
_C0_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_PTY_COLS = 500


def strip_terminal(text):
    """Plain text from a TUI's output: OSC, CSI and other escapes and C0 controls removed."""
    text = _OSC_RE.sub("", text)
    text = _CSI_RE.sub(" ", text)
    text = _ESC_RE.sub("", text)
    return _C0_RE.sub("", text)


def _mask_key(key):
    """A hint that never gives away much of the key: the last 4 of a long key, else a fixed mask."""
    if not key or len(key) < 20:
        return "••••"
    return f"…{key[-4:]}"


def _valid_api_key(key):
    if not isinstance(key, str):
        return False
    s = key.strip()
    return 8 <= len(s) <= 512 and all(33 <= ord(c) <= 126 for c in s)


class StudioAuth:
    """Manages provider credentials for the studio's agent home directory."""

    def __init__(self, studio_dir, *, cli_runner=None, sandbox=True, memory_max=None):
        self.studio_dir = os.path.abspath(studio_dir)
        self.studio_home = os.path.join(self.studio_dir, "home")
        self.auth_dir = os.path.join(self.studio_dir, "auth")
        self.creds_path = os.path.join(self.auth_dir, "credentials.json")
        self._cli_runner = cli_runner
        self.sandbox = bool(sandbox)
        self.memory_max = memory_max or t3_bridge.DEFAULT_MEMORY_MAX
        # Called with no arguments after linked credentials change (link,
        # replace, unlink, switch), outside the lock.
        self.on_change = None
        # Called with no arguments when a sign-in's progress changes (the
        # Antigravity install and Google sign-in run in the background).
        self.on_login_update = None
        self._lock = threading.RLock()
        self._login_sessions = {}
        self._antigravity = None
        self._t3 = None
        os.makedirs(self.studio_home, mode=0o700, exist_ok=True)
        os.makedirs(self.auth_dir, mode=0o700, exist_ok=True)
        self._data = self._load()

    @staticmethod
    def _empty():
        return {"active_provider": None, "keys": {}, "oauth_tokens": {}, "t3_signins": {}}

    def _load(self):
        if not os.path.isfile(self.creds_path):
            return self._empty()
        try:
            with open(self.creds_path, "r", encoding="utf-8") as f:
                obj = json.load(f)
            if isinstance(obj, dict):
                return {
                    "active_provider": obj.get("active_provider"),
                    "keys": dict(obj.get("keys") or {}),
                    "oauth_tokens": dict(obj.get("oauth_tokens") or {}),
                    # Sign-ins T3 itself holds (Antigravity): only a record.
                    "t3_signins": dict(obj.get("t3_signins") or {}),
                }
        except (OSError, ValueError):
            pass
        return self._empty()

    def _save(self):
        os.makedirs(self.auth_dir, mode=0o700, exist_ok=True)
        tmp = self.creds_path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self._data, f, indent=2, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.creds_path)
            os.chmod(self.creds_path, 0o600)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    # -- T3-managed providers (Google Antigravity) -------------------------------

    def attach_t3(self, bridge, *, reserve_setup=None):
        """Use the studio's T3 bridge for the providers T3 sets up itself.

        `reserve_setup(allow_job) -> bool` takes the bridge's setup lease
        when no build runs (StudioService passes one that checks its jobs).
        """
        self._t3 = bridge
        self._antigravity = studio_antigravity.AntigravitySetup(
            bridge, on_linked=self._antigravity_linked, on_update=self._login_progress,
            reserve=reserve_setup)

    def _maybe_install_antigravity(self):
        """Builds run on Antigravity but T3 hasn't installed agy yet (only a
        Gemini key is linked): install it now, in the background, with
        progress in status. Returns that session, or None."""
        ag = self._antigravity
        with self._lock:
            active = self._data.get("active_provider")
        if ag is None or active != "antigravity" or not self._t3_available():
            return None
        if studio_antigravity.installed_version(ag.base_dir):
            return None
        try:
            sess = ag.start(install_only=True, wait_s=0)
        except Exception:  # noqa: BLE001
            return None
        # A build that's running installs it itself when it needs it.
        return sess if sess.get("state") != "failed" else None

    @property
    def antigravity(self):
        return self._antigravity

    def _login_progress(self):
        cb = self.on_login_update
        if cb is not None:
            try:
                cb()
            except Exception:  # noqa: BLE001
                pass

    def _antigravity_linked(self, info):
        with self._lock:
            self._data.setdefault("t3_signins", {})["antigravity"] = {
                "linked_at": time.time(),
                "email": (info or {}).get("email") or "",
            }
            self._data["active_provider"] = "antigravity"
            self._save()
        # No on_change: nothing a running server holds changed, and a build
        # sharing the server must not be stopped.
        self._login_progress()

    def antigravity_build_auth(self):
        """(auth_method, api_key) for an Antigravity build: the Google
        sign-in when there is one, else the Gemini key; (None, None) unlinked."""
        with self._lock:
            if self._data.get("t3_signins", {}).get("antigravity"):
                return "oauth-personal", None
            key = self._data["keys"].get("antigravity")
            if key:
                return "gemini-api-key", key
        return None, None

    def _notify_change(self):
        cb = self.on_change
        if cb is not None:
            try:
                cb()
            except Exception:  # noqa: BLE001
                pass

    def _has_cli_creds_on_disk(self, provider):
        """Credentials a CLI sign-in left in the studio home.

        Not ~/.claude.json: Claude writes that config file whenever it starts.
        """
        if provider == "claude":
            path = os.path.join(self.studio_home, ".claude", ".credentials.json")
        elif provider == "codex":
            path = os.path.join(self.studio_home, ".codex", "auth.json")
        else:
            return False
        try:
            return os.path.getsize(path) > 0
        except OSError:
            return False

    def _provider_state(self, pid):
        spec = PROVIDERS[pid]
        has_key = bool(self._data["keys"].get(pid))
        if spec.get("t3_managed"):
            rec = self._data.get("t3_signins", {}).get(pid)
            has_cli = bool(rec)
        else:
            rec = None
            has_cli = bool(self._data["oauth_tokens"].get(pid)) or self._has_cli_creds_on_disk(pid)
        linked = has_key or has_cli
        mode = "api_key" if has_key else ("cli_oauth" if has_cli else "none")
        detail = (
            f"API key ({_mask_key(self._data['keys'][pid])})" if has_key
            else "Signed in on console" if has_cli
            else "Not linked"
        )
        if spec.get("t3_managed"):
            google = "Signed in with Google" + (f" ({rec['email']})" if rec and rec.get("email") else "")
            if has_cli and has_key:
                mode = "cli_oauth"
                detail = f"{google} + Gemini API key ({_mask_key(self._data['keys'][pid])})"
            elif has_cli:
                detail = google
            elif has_key:
                detail = f"Gemini API key ({_mask_key(self._data['keys'][pid])})"
        out = {
            "id": pid,
            "label": spec["label"],
            "linked": linked,
            "mode": mode,
            "detail": detail,
            "key_hint": _mask_key(self._data["keys"][pid]) if has_key else "",
            "supports_cli_login": spec["supports_cli_login"],
            "key_placeholder": spec["key_placeholder"],
            "cli_available": bool(spec["cli_bin"] and shutil.which(spec["cli_bin"])),
        }
        if spec.get("t3_managed"):
            out["t3_managed"] = True
            out["sign_in_label"] = spec.get("sign_in_label") or "Sign in"
            out["signed_in"] = has_cli
            out["cli_available"] = self._antigravity is not None and self._t3_available()
            out["setup"] = self._antigravity.status() if self._antigravity is not None else None
        return out

    def _t3_available(self):
        b = self._t3
        if b is None:
            return False
        try:
            return bool(b.t3_bin) or getattr(b, "_runner", None) is not None
        except Exception:  # noqa: BLE001
            return False

    def status(self):
        with self._lock:
            provs = [self._provider_state(pid) for pid in PROVIDERS]
            active = self._data.get("active_provider")
            linked_ids = [p["id"] for p in provs if p["linked"]]
            if active not in linked_ids:
                active = linked_ids[0] if linked_ids else None
            return {
                "linked": bool(linked_ids),
                "active_provider": active,
                "providers": provs,
            }

    def set_api_key(self, provider, api_key):
        if provider not in PROVIDERS:
            return {"ok": False, "error": "unknown_provider", "detail": f"Unsupported provider: {provider}"}
        if not _valid_api_key(api_key):
            return {"ok": False, "error": "invalid_api_key", "detail": "Enter a valid API key (8-512 ASCII chars)."}
        with self._lock:
            self._data["keys"][provider] = api_key.strip()
            active = self._data.get("active_provider")
            keep = (PROVIDERS[provider].get("t3_managed") and active in PROVIDERS and active != provider
                    and self._provider_state(active)["linked"])
            if not keep:
                # A Gemini key added only for the fast option cards leaves
                # builds on the provider they already run on.
                self._data["active_provider"] = provider
            self._save()
            res = {"ok": True, **self.status()}
        self._notify_change()
        if PROVIDERS[provider].get("t3_managed"):
            sess = self._maybe_install_antigravity()
            if sess is not None:
                res["setup_session"] = sess
        return res

    def set_active_provider(self, provider):
        if provider not in PROVIDERS:
            return {"ok": False, "error": "unknown_provider", "detail": f"Unsupported provider: {provider}"}
        with self._lock:
            st = self._provider_state(provider)
            if not st["linked"]:
                return {"ok": False, "error": "not_linked", "detail": f"{st['label']} is not linked yet."}
            self._data["active_provider"] = provider
            self._save()
            res = {"ok": True, **self.status()}
        self._notify_change()
        if PROVIDERS[provider].get("t3_managed"):
            sess = self._maybe_install_antigravity()
            if sess is not None:
                res["setup_session"] = sess
        return res

    def unlink(self, provider):
        if provider not in PROVIDERS:
            return {"ok": False, "error": "unknown_provider", "detail": f"Unsupported provider: {provider}"}
        self._cancel_logins(provider)
        if PROVIDERS[provider].get("t3_managed") and self._antigravity is not None and (
                self._data.get("t3_signins", {}).get(provider)
                or studio_antigravity.has_signin_on_disk(self._antigravity.base_dir)):
            # Sign out in agy (through T3), which also drops its token.
            self._antigravity.logout()
        with self._lock:
            self._data["keys"].pop(provider, None)
            self._data["oauth_tokens"].pop(provider, None)
            self._data.setdefault("t3_signins", {}).pop(provider, None)
            if provider == "claude":
                shutil.rmtree(os.path.join(self.studio_home, ".claude"), ignore_errors=True)
                try:
                    os.unlink(os.path.join(self.studio_home, ".claude.json"))
                except OSError:
                    pass
            elif provider == "codex":
                shutil.rmtree(os.path.join(self.studio_home, ".codex"), ignore_errors=True)
            if self._data.get("active_provider") == provider:
                remaining = [p for p in PROVIDERS if self._provider_state(p)["linked"]]
                self._data["active_provider"] = remaining[0] if remaining else None
            self._save()
            res = {"ok": True, **self.status()}
        self._notify_change()
        return res

    # -- CLI sign-in ----------------------------------------------------------

    def _mark_cli_linked(self, provider, token=None):
        """Record a finished CLI sign-in. Caller holds the lock; True when it took."""
        if provider == "claude":
            if not token:
                return False
            self._data["oauth_tokens"]["claude"] = token
        elif not self._has_cli_creds_on_disk(provider):
            return False
        self._data["active_provider"] = provider
        self._save()
        return True

    def _prune_sessions(self):
        now = time.time()
        for sid, s in list(self._login_sessions.items()):
            if s["state"] != "pending" and now - s.get("ended_at", now) > LOGIN_SESSION_KEEP_S:
                del self._login_sessions[sid]

    def _cancel_logins(self, provider=None, reason="Sign-in was cancelled."):
        """Kill live sign-in CLIs (one provider's, or all); returns how many."""
        with self._lock:
            victims = []
            for s in self._login_sessions.values():
                if s["state"] == "pending" and (provider is None or s["provider"] == provider):
                    s["state"] = "failed"
                    s["error"] = reason
                    s["ended_at"] = time.time()
                    if s.get("_proc") is not None:
                        victims.append((s["_proc"], s.get("_jailed", False)))
        for proc, jailed in victims:
            t3_bridge.kill_process_tree(proc, grace_s=0.5, leader_last=jailed)
        n = len(victims)
        if self._antigravity is not None and provider in (None, "antigravity"):
            n += self._antigravity.cancel(reason=reason)
        return n

    def cancel_login(self, session_id):
        """Stop one sign-in (the phone's Cancel)."""
        reason = "Sign-in was cancelled."
        if self._antigravity is not None and self._antigravity.get(session_id) is not None:
            self._antigravity.cancel(session_id, reason=reason)
            return {"ok": True, "session_id": session_id}
        with self._lock:
            sess = self._login_sessions.get(session_id)
            if not sess:
                return {"ok": False, "error": "no_such_session", "detail": "Sign-in session expired."}
            proc = sess.get("_proc") if sess["state"] == "pending" else None
            if sess["state"] == "pending":
                sess.update(state="failed", error=reason, ended_at=time.time())
            jailed = sess.get("_jailed", False)
        if proc is not None:
            t3_bridge.kill_process_tree(proc, grace_s=0.5, leader_last=jailed)
        return {"ok": True, "session_id": session_id}

    def cancel_cli_logins(self):
        """Stop every sign-in CLI still running (a game launched, or the companion closed)."""
        return self._cancel_logins(None, "Sign-in stopped. Tap Sign in to try again.")

    def _login_command(self, provider, cli_real):
        cmd = [cli_real, "login", "--device-auth"] if provider == "codex" else [cli_real, "setup-token"]
        if not (self.sandbox and os.access(t3_bridge.BWRAP, os.X_OK)):
            return cmd, False
        argv = t3_bridge.build_sandbox_argv(
            cmd, rw_paths=[self.studio_home], ro_paths=[t3_bridge._install_root(cli_real)],
            chdir=self.studio_home,
        )
        return t3_bridge.scope_prefix(self.memory_max) + argv, True

    def start_cli_login(self, provider):
        """Initiate headless CLI sign-in (device-code for Codex, OAuth code for Claude).

        Starting one ends any earlier sign-in for the same provider.
        """
        if provider not in PROVIDERS or not PROVIDERS[provider]["supports_cli_login"]:
            return {"ok": False, "error": "unsupported_cli_login",
                    "detail": f"{provider} uses an API key rather than CLI sign-in."}
        session_id = secrets.token_hex(8)
        spec = PROVIDERS[provider]
        if spec.get("t3_managed"):
            if self._antigravity is None or not self._t3_available():
                return {"ok": False, "error": "cli_not_installed",
                        "detail": "T3 isn't installed on this console, so Google sign-in can't run yet."}
            sess = self._antigravity.start(session_id=session_id)
            return {"ok": sess.get("state") != "failed", **sess,
                    **({"detail": sess.get("error")} if sess.get("state") == "failed" else {})}
        self._cancel_logins(provider, "A newer sign-in replaced this one.")
        with self._lock:
            self._prune_sessions()

        if self._cli_runner is not None:
            res = self._cli_runner("start", provider, session_id, self.studio_home)
            sess = {
                "session_id": session_id,
                "provider": provider,
                "state": res.get("state", "pending"),
                "auth_url": res.get("auth_url", ""),
                "user_code": res.get("user_code", ""),
                "needs_code": bool(res.get("needs_code", provider == "claude")),
                "instructions": res.get("instructions", "Open the link on your phone to sign in."),
                "error": res.get("error", ""),
                "started_at": time.time(),
            }
            changed = False
            with self._lock:
                self._login_sessions[session_id] = sess
                if sess["state"] == "linked":
                    changed = self._mark_cli_linked(provider, res.get("token"))
                    if not changed:
                        sess["state"] = "failed"
                        sess["error"] = "Sign-in finished without credentials."
            if changed:
                self._notify_change()
            return {"ok": True, **self._public_login_session(session_id)}

        cli_bin = shutil.which(spec["cli_bin"])
        cli_real = t3_bridge.resolve_executable(cli_bin) if cli_bin else None
        if not cli_real:
            return {"ok": False, "error": "cli_not_installed",
                    "detail": f"The {spec['label']} CLI isn't installed on this console yet. You can paste an API key instead."}

        cmd, jailed = self._login_command(provider, cli_real)
        master_fd, slave_fd = pty.openpty()
        try:
            # Wide enough that the URL and the token never wrap.
            fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, struct.pack("HHHH", 50, _PTY_COLS, 0, 0))
        except OSError:
            pass
        env = {
            "HOME": self.studio_home,
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "TERM": "xterm-256color",
            "NO_COLOR": "1",
            "BROWSER": "true",
            "COLUMNS": str(_PTY_COLS),
        }
        if jailed:
            env = t3_bridge._scope_env(env)
        try:
            proc = subprocess.Popen(
                cmd, stdin=slave_fd, stdout=slave_fd, stderr=slave_fd,
                env=env, cwd=self.studio_home, close_fds=True, start_new_session=True,
            )
        except OSError as e:
            os.close(master_fd)
            os.close(slave_fd)
            return {"ok": False, "error": "cli_spawn_failed", "detail": str(e)}
        os.close(slave_fd)

        sess = {
            "session_id": session_id,
            "provider": provider,
            "state": "pending",
            "auth_url": "",
            "user_code": "",
            "needs_code": provider == "claude",
            "instructions": (
                "Open the link on your phone, enter the code shown below, and approve access."
                if provider == "codex"
                else "Open the link on your phone, sign in, and paste the verification code below."
            ),
            "error": "",
            "started_at": time.time(),
            "_proc": proc,
            "_jailed": jailed,
            "_master_fd": master_fd,
            "_code_sent": False,
        }
        with self._lock:
            self._login_sessions[session_id] = sess

        t = threading.Thread(target=self._watch_login_pty, args=(session_id,), daemon=True,
                             name=f"studio-login-{provider}")
        t.start()
        # Give the CLI a brief window to emit its device/OAuth URL before returning.
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            with self._lock:
                cur = self._login_sessions.get(session_id)
                if cur and ((cur["auth_url"] and (provider != "codex" or cur["user_code"]))
                            or cur["state"] in ("linked", "failed")):
                    break
            time.sleep(0.05)
        return {"ok": True, **self._public_login_session(session_id)}

    def _watch_login_pty(self, session_id):
        with self._lock:
            sess = self._login_sessions.get(session_id)
            if not sess:
                return
            fd = sess["_master_fd"]
            proc = sess["_proc"]
            provider = sess["provider"]
        raw = ""
        token = None
        oauth_err = None
        try:
            deadline = time.monotonic() + LOGIN_TIMEOUT_S
            while time.monotonic() < deadline:
                with self._lock:
                    if sess["state"] != "pending":
                        break
                r, _, _ = select.select([fd], [], [], 0.25)
                if r:
                    try:
                        chunk = os.read(fd, 65536)
                    except OSError:
                        break
                    if not chunk:
                        break
                    # Escapes can straddle reads, so strip the whole (bounded) buffer.
                    raw = (raw + chunk.decode("utf-8", errors="replace"))[-65536:]
                    text = strip_terminal(raw)
                    url_m = _URL_RE.search(text)
                    code_m = _DEVICE_CODE_RE.search(text)
                    tok_m = _OAUTH_TOKEN_RE.search(text) if provider == "claude" else None
                    with self._lock:
                        if url_m and not sess["auth_url"]:
                            sess["auth_url"] = url_m.group(0).rstrip(".,;:")
                        if code_m and not sess["user_code"] and provider == "codex":
                            sess["user_code"] = code_m.group(1)
                        code_sent = sess["_code_sent"]
                    if tok_m:
                        token = tok_m.group(1)
                        break
                    err_m = _OAUTH_ERROR_RE.search(text) if code_sent else None
                    if err_m:
                        oauth_err = err_m.group(1).strip()
                        break
                if proc.poll() is not None:
                    # Read what it printed before it went, then stop.
                    tail = self._drain(fd)
                    if tail and provider == "claude":
                        raw = (raw + tail)[-65536:]
                        tok_m = _OAUTH_TOKEN_RE.search(strip_terminal(raw) + "\n")
                        token = tok_m.group(1) if tok_m else None
                    break
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
            with self._lock:
                jailed = sess.get("_jailed", False)
            # setup-token waits for a key press after showing the token; the
            # CLI has nothing left to do either way.
            if token or oauth_err or proc.poll() is None:
                t3_bridge.kill_process_tree(proc, grace_s=1.0, leader_last=jailed)
            rc = proc.wait()
            changed = False
            with self._lock:
                sess["_master_fd"] = None
                sess["_proc"] = None
                if sess["state"] == "pending":
                    sess["ended_at"] = time.time()
                    ok_exit = rc == 0 and provider == "codex"
                    if (token or ok_exit) and self._mark_cli_linked(provider, token):
                        sess["state"] = "linked"
                        changed = True
                    else:
                        sess["state"] = "failed"
                        sess["error"] = (
                            f"Sign-in failed: {oauth_err}" if oauth_err
                            else "Sign-in did not complete. Try again or paste an API key."
                        )
            if changed:
                self._notify_change()

    @staticmethod
    def _drain(fd, limit=65536):
        out = b""
        while len(out) < limit:
            try:
                r, _, _ = select.select([fd], [], [], 0.05)
                if not r:
                    break
                chunk = os.read(fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
        return out.decode("utf-8", errors="replace")

    def complete_cli_login(self, session_id, code="", *, wait_s=20.0):
        if self._antigravity is not None and self._antigravity.get(session_id) is not None:
            pub = self._antigravity.submit_code(session_id, code, wait_s=wait_s)
            res = {"ok": pub.get("state") == "linked", **pub, "auth": self.status()}
            if pub.get("code_error"):
                res["detail"] = pub["code_error"]
            elif pub.get("state") == "failed":
                res["detail"] = pub.get("error") or "Sign-in failed."
            elif pub.get("state") == "pending":
                res["detail"] = "Still checking the code. Give it a moment."
            return res
        changed = False
        with self._lock:
            sess = self._login_sessions.get(session_id)
            if not sess:
                return {"ok": False, "error": "no_such_session", "detail": "Sign-in session expired."}
            provider = sess["provider"]
            if self._cli_runner is not None:
                res = self._cli_runner("complete", provider, session_id, code)
                state = res.get("state", "linked" if res.get("ok") else "failed")
                sess["error"] = res.get("error", "")
                if state == "linked":
                    changed = self._mark_cli_linked(provider, res.get("token"))
                    if not changed:
                        state = "failed"
                        sess["error"] = sess["error"] or "Sign-in finished without credentials."
                sess["state"] = state
                out = {"ok": state == "linked", **self._public_login_session(session_id)}
            else:
                out = None
                fd = sess.get("_master_fd")
                if sess["state"] == "pending" and fd is not None and code:
                    try:
                        # Claude's TUI is in raw mode: Enter is a carriage return.
                        os.write(fd, (code.strip() + "\r").encode("utf-8"))
                        sess["_code_sent"] = True
                    except OSError as e:
                        return {"ok": False, "error": "write_failed", "detail": str(e)}
        if out is not None:
            if changed:
                self._notify_change()
            return {**out, "auth": self.status()}
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            pub = self._public_login_session(session_id)
            if pub.get("state") in ("linked", "failed"):
                break
            time.sleep(0.05)
        pub = self._public_login_session(session_id)
        res = {"ok": pub.get("state") == "linked", **pub, "auth": self.status()}
        if pub.get("state") == "pending":
            res["detail"] = "Still checking the code. Give it a moment."
        return res

    def _public_login_session(self, session_id):
        with self._lock:
            sess = self._login_sessions.get(session_id) or {}
            return {k: v for k, v in sess.items() if not k.startswith("_")}

    def get_login_session(self, session_id):
        pub = self._public_login_session(session_id)
        if not pub and self._antigravity is not None:
            pub = self._antigravity.get(session_id) or {}
        if not pub:
            return {"ok": False, "error": "no_such_session"}
        return {"ok": True, **pub, "auth": self.status()}

    def agent_env(self, provider=None):
        """Return a minimal allowlisted environment for spawning T3 / CLI agents.

        It carries one secret at most: the chosen provider's API key, or for
        Claude signed in on the console, its OAuth token.
        """
        with self._lock:
            st = self.status()
            pid = provider or st.get("active_provider")
            env = {
                "HOME": self.studio_home,
                "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
                "LANG": os.environ.get("LANG", "C.UTF-8"),
                "TERM": "dumb",
                "NO_COLOR": "1",
                # The CLIs are pinned (tools_pin.json) and installed read-only.
                "DISABLE_AUTOUPDATER": "1",
            }
            if pid in PROVIDERS and PROVIDERS[pid].get("t3_managed"):
                # T3 holds this provider's credential (the Google sign-in, or
                # a Gemini key put in its settings for the job): the env only
                # says which provider the job runs on.
                env[t3_bridge.PROVIDER_MARKER_ENV] = pid
            elif pid in PROVIDERS and self._data["keys"].get(pid):
                env[PROVIDERS[pid]["env_key"]] = self._data["keys"][pid]
            elif pid == "claude" and self._data["oauth_tokens"].get("claude"):
                env[CLAUDE_OAUTH_ENV] = self._data["oauth_tokens"]["claude"]
            return env, pid

    def fast_model_credentials(self, provider=None):
        """Return (provider_id, api_key) for fast remote option-card generation, or (None, None)."""
        with self._lock:
            keys = self._data.get("keys") or {}
            preferred = []
            if provider and provider in PROVIDERS:
                preferred.append(provider)
            active = self._data.get("active_provider")
            if active and active not in preferred:
                preferred.append(active)
            # Prefer fast/cheap providers next if multiple keys are stored.
            for pid in FAST_PROVIDER_ORDER:
                if pid not in preferred:
                    preferred.append(pid)
            for pid in preferred:
                key = keys.get(pid)
                if key:
                    return pid, key
        # Also allow console-level environment key if configured for menu generation.
        for pid in FAST_PROVIDER_ORDER:
            env_val = os.environ.get(PROVIDERS[pid]["env_key"], "").strip()
            if env_val:
                return pid, env_val
        return None, None
