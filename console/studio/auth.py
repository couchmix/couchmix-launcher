"""Isolated AI provider account linking & credential storage for couchmix-studio.

Supports:
  - Claude (Anthropic API key OR headless Claude CLI login)
  - OpenAI / Codex (OpenAI API key OR `codex login --device-auth` flow)
  - OpenRouter / custom API key

Secrets are written atomically with mode 0600 inside `<studio_dir>/auth/`
and are never returned raw in status payloads or logs.
"""

import json
import os
import pty
import re
import secrets
import select
import shutil
import subprocess
import threading
import time

PROVIDERS = {
    "claude": {
        "label": "Claude",
        "env_key": "ANTHROPIC_API_KEY",
        "t3_provider": "claude",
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
    "gemini": {
        "label": "Google Gemini / Luna",
        "env_key": "GEMINI_API_KEY",
        "t3_provider": "gemini",
        "cli_bin": None,
        "supports_cli_login": False,
        "key_placeholder": "AIza...",
    },
    "openrouter": {
        "label": "OpenRouter",
        "env_key": "OPENROUTER_API_KEY",
        "t3_provider": "opencode",
        "cli_bin": None,
        "supports_cli_login": False,
        "key_placeholder": "sk-or-...",
    },
}

_URL_RE = re.compile(r"https?://[^\s<>\"')]+")
_DEVICE_CODE_RE = re.compile(r"\b([A-Z0-9]{4,5}-[A-Z0-9]{4,5})\b")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def _mask_key(key):
    if not key or len(key) < 8:
        return "••••"
    return f"{key[:4]}…{key[-4:]}"


def _valid_api_key(key):
    if not isinstance(key, str):
        return False
    s = key.strip()
    return 8 <= len(s) <= 512 and all(33 <= ord(c) <= 126 for c in s)


class StudioAuth:
    """Manages provider credentials inside an isolated studio home directory."""

    def __init__(self, studio_dir, *, cli_runner=None):
        self.studio_dir = os.path.abspath(studio_dir)
        self.studio_home = os.path.join(self.studio_dir, "home")
        self.auth_dir = os.path.join(self.studio_dir, "auth")
        self.creds_path = os.path.join(self.auth_dir, "credentials.json")
        self._cli_runner = cli_runner
        self._lock = threading.RLock()
        self._login_sessions = {}
        os.makedirs(self.studio_home, mode=0o700, exist_ok=True)
        os.makedirs(self.auth_dir, mode=0o700, exist_ok=True)
        self._data = self._load()

    def _load(self):
        if not os.path.isfile(self.creds_path):
            return {"active_provider": None, "keys": {}, "cli_linked": {}}
        try:
            with open(self.creds_path, "r", encoding="utf-8") as f:
                obj = json.load(f)
            if isinstance(obj, dict):
                return {
                    "active_provider": obj.get("active_provider"),
                    "keys": dict(obj.get("keys") or {}),
                    "cli_linked": dict(obj.get("cli_linked") or {}),
                }
        except (OSError, ValueError):
            pass
        return {"active_provider": None, "keys": {}, "cli_linked": {}}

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

    def _has_cli_creds_on_disk(self, provider):
        if provider == "claude":
            return (os.path.isfile(os.path.join(self.studio_home, ".claude", ".credentials.json"))
                    or os.path.isfile(os.path.join(self.studio_home, ".claude.json")))
        if provider == "codex":
            return os.path.isfile(os.path.join(self.studio_home, ".codex", "auth.json"))
        return False

    def _provider_state(self, pid):
        spec = PROVIDERS[pid]
        has_key = bool(self._data["keys"].get(pid))
        has_cli = bool(self._data["cli_linked"].get(pid)) or self._has_cli_creds_on_disk(pid)
        linked = has_key or has_cli
        mode = "api_key" if has_key else ("cli_oauth" if has_cli else "none")
        detail = (
            f"API key ({_mask_key(self._data['keys'][pid])})" if has_key
            else "Signed in on console" if has_cli
            else "Not linked"
        )
        return {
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
            self._data["active_provider"] = provider
            self._save()
            return {"ok": True, **self.status()}

    def set_active_provider(self, provider):
        if provider not in PROVIDERS:
            return {"ok": False, "error": "unknown_provider", "detail": f"Unsupported provider: {provider}"}
        with self._lock:
            st = self._provider_state(provider)
            if not st["linked"]:
                return {"ok": False, "error": "not_linked", "detail": f"{st['label']} is not linked yet."}
            self._data["active_provider"] = provider
            self._save()
            return {"ok": True, **self.status()}

    def unlink(self, provider):
        if provider not in PROVIDERS:
            return {"ok": False, "error": "unknown_provider", "detail": f"Unsupported provider: {provider}"}
        with self._lock:
            self._data["keys"].pop(provider, None)
            self._data["cli_linked"].pop(provider, None)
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
            return {"ok": True, **self.status()}

    def start_cli_login(self, provider):
        """Initiate headless CLI sign-in (device-code for Codex, OAuth code for Claude)."""
        if provider not in PROVIDERS or not PROVIDERS[provider]["supports_cli_login"]:
            return {"ok": False, "error": "unsupported_cli_login",
                    "detail": f"{provider} uses an API key rather than CLI sign-in."}
        session_id = secrets.token_hex(8)
        spec = PROVIDERS[provider]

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
            with self._lock:
                self._login_sessions[session_id] = sess
                if sess["state"] == "linked":
                    self._data["cli_linked"][provider] = True
                    self._data["active_provider"] = provider
                    self._save()
            return {"ok": True, **sess}

        cli_bin = shutil.which(spec["cli_bin"])
        if not cli_bin:
            return {"ok": False, "error": "cli_not_installed",
                    "detail": f"The {spec['label']} CLI isn't installed on this console yet. You can paste an API key instead."}

        cmd = [cli_bin, "login", "--device-auth"] if provider == "codex" else [cli_bin, "setup-token"]
        master_fd, slave_fd = pty.openpty()
        env = {
            "HOME": self.studio_home,
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "TERM": "xterm-256color",
            "NO_COLOR": "1",
            "BROWSER": "true",
        }
        try:
            proc = subprocess.Popen(
                cmd, stdin=slave_fd, stdout=slave_fd, stderr=slave_fd,
                env=env, close_fds=True, start_new_session=True,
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
            "_master_fd": master_fd,
            "_output": "",
        }
        with self._lock:
            self._login_sessions[session_id] = sess

        t = threading.Thread(target=self._watch_login_pty, args=(session_id,), daemon=True)
        t.start()
        # Give the CLI a brief window (~1.5s) to emit its device/OAuth URL before returning.
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            with self._lock:
                cur = self._login_sessions.get(session_id)
                if cur and (cur["auth_url"] or cur["state"] in ("linked", "failed")):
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
        buf = ""
        try:
            deadline = time.monotonic() + 300.0
            while time.monotonic() < deadline:
                r, _, _ = select.select([fd], [], [], 0.25)
                if r:
                    try:
                        chunk = os.read(fd, 4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    text = _ANSI_RE.sub("", chunk.decode("utf-8", errors="replace"))
                    buf = (buf + text)[-8192:]
                    url_m = _URL_RE.search(buf)
                    code_m = _DEVICE_CODE_RE.search(buf)
                    with self._lock:
                        if url_m and not sess["auth_url"]:
                            sess["auth_url"] = url_m.group(0).rstrip(".,;:")
                        if code_m and not sess["user_code"]:
                            sess["user_code"] = code_m.group(1)
                if proc.poll() is not None:
                    break
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
            rc = proc.poll()
            if rc is None:
                proc.terminate()
                rc = -1
            with self._lock:
                sess["_master_fd"] = None
                if rc == 0:
                    sess["state"] = "linked"
                    self._data["cli_linked"][sess["provider"]] = True
                    self._data["active_provider"] = sess["provider"]
                    self._save()
                elif sess["state"] == "pending":
                    sess["state"] = "failed"
                    sess["error"] = "Sign-in did not complete. Try again or paste an API key."

    def complete_cli_login(self, session_id, code=""):
        with self._lock:
            sess = self._login_sessions.get(session_id)
            if not sess:
                return {"ok": False, "error": "no_such_session", "detail": "Sign-in session expired."}
            provider = sess["provider"]
            if self._cli_runner is not None:
                res = self._cli_runner("complete", provider, session_id, code)
                sess["state"] = res.get("state", "linked" if res.get("ok") else "failed")
                sess["error"] = res.get("error", "")
                if sess["state"] == "linked":
                    self._data["cli_linked"][provider] = True
                    self._data["active_provider"] = provider
                    self._save()
                return {"ok": sess["state"] == "linked", **self._public_login_session(session_id),
                        "auth": self.status()}
            fd = sess.get("_master_fd")
            if fd is not None and code:
                try:
                    os.write(fd, (code.strip() + "\n").encode("utf-8"))
                except OSError as e:
                    return {"ok": False, "error": "write_failed", "detail": str(e)}
        # Brief wait for completion.
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            pub = self._public_login_session(session_id)
            if pub.get("state") in ("linked", "failed"):
                break
            time.sleep(0.05)
        pub = self._public_login_session(session_id)
        return {"ok": pub.get("state") != "failed", **pub, "auth": self.status()}

    def _public_login_session(self, session_id):
        with self._lock:
            sess = self._login_sessions.get(session_id) or {}
            return {k: v for k, v in sess.items() if not k.startswith("_")}

    def get_login_session(self, session_id):
        pub = self._public_login_session(session_id)
        if not pub:
            return {"ok": False, "error": "no_such_session"}
        return {"ok": True, **pub, "auth": self.status()}

    def agent_env(self, provider=None):
        """Return a minimal allowlisted environment for spawning T3 / CLI agents."""
        with self._lock:
            st = self.status()
            pid = provider or st.get("active_provider")
            env = {
                "HOME": self.studio_home,
                "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
                "LANG": os.environ.get("LANG", "C.UTF-8"),
                "TERM": "dumb",
                "NO_COLOR": "1",
            }
            if pid in PROVIDERS and self._data["keys"].get(pid):
                env[PROVIDERS[pid]["env_key"]] = self._data["keys"][pid]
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
            for pid in ("gemini", "claude", "openrouter", "codex"):
                if pid not in preferred:
                    preferred.append(pid)
            for pid in preferred:
                key = keys.get(pid)
                if key:
                    return pid, key
        # Also allow console-level environment key if configured for menu generation.
        for pid in ("gemini", "claude", "openrouter", "codex"):
            env_val = os.environ.get(PROVIDERS[pid]["env_key"], "").strip()
            if env_val:
                return pid, env_val
        return None, None
