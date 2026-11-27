"""Loopback-only bridge to the local T3 Code server (`t3 serve` + `t3 project/thread`).

Guarantees:
  - `t3 serve` is ALWAYS bound strictly to `127.0.0.1` (never LAN/0.0.0.0).
  - Never uses reserved host/dev ports (22, 2222, 3773, 8188, 13305).
  - Lazy startup on first AI build/remix/tweak request, and clean `park()`
    shutdown when a game launches on low-RAM (2 GB ROCK 5C) boards.
  - Translates raw T3 thread progress into friendly console milestones.
"""

import json
import os
import shutil
import socket
import subprocess
import threading
import time

RESERVED_PORTS = frozenset((22, 2222, 3773, 8188, 13305))

MILESTONE_LABELS = {
    "queued": "Starting AI builder...",
    "designing": "Designing your game...",
    "coding": "Writing Godot scripts & scenes...",
    "verifying": "Testing game on Couchmix...",
    "fixing": "Fixing issues found in self-test...",
    "packaging": "Packing cartridge...",
    "installing": "Installing to your console...",
    "ready": "Ready to play!",
    "failed": "Build failed",
    "cancelled": "Build cancelled",
}


def _pick_loopback_port(preferred=0):
    if preferred and preferred not in RESERVED_PORTS:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", int(preferred)))
                return int(preferred)
            except OSError:
                pass
    for _ in range(32):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
            if port not in RESERVED_PORTS:
                return port
    raise RuntimeError("unable to allocate loopback port for T3 server")


class T3ServerBridge:
    """Manages the local `127.0.0.1` T3 Code server lifecycle and thread calls."""

    def __init__(self, base_dir, *, host="127.0.0.1", port=0, t3_bin=None,
                 command_runner=None, start_timeout_s=12.0):
        if host != "127.0.0.1":
            raise ValueError("T3ServerBridge must bind strictly to 127.0.0.1")
        if port in RESERVED_PORTS:
            raise ValueError(f"port {port} is reserved")
        self.base_dir = os.path.abspath(base_dir)
        self.host = "127.0.0.1"
        self.requested_port = int(port)
        self.port = None
        self.t3_bin = t3_bin or shutil.which("t3") or "t3"
        self._runner = command_runner
        self.start_timeout_s = float(start_timeout_s)
        self._lock = threading.RLock()
        self._proc = None
        self._parked = False
        os.makedirs(self.base_dir, mode=0o700, exist_ok=True)

    @property
    def parked(self):
        with self._lock:
            return self._parked

    @property
    def running(self):
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def _is_listening(self, port):
        if not port:
            return False
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                return True
        except OSError:
            return False

    def ensure_started(self, env=None):
        """Lazily boot `t3 serve --host 127.0.0.1` if not already running."""
        with self._lock:
            self._parked = False
            if self._runner is not None:
                if self.port is None:
                    self.port = self.requested_port or 17301
                return self.port
            if self._proc is not None and self._proc.poll() is None:
                return self.port
            port = _pick_loopback_port(self.requested_port)
            run_env = dict(env or os.environ)
            run_env["T3CODE_HOME"] = self.base_dir
            cmd = [
                self.t3_bin, "serve",
                "--host", "127.0.0.1",
                "--port", str(port),
                "--base-dir", self.base_dir,
                "--no-browser",
            ]
            log_path = os.path.join(self.base_dir, "t3-server.log")
            log_f = open(log_path, "ab")
            try:
                self._proc = subprocess.Popen(
                    cmd, stdin=subprocess.DEVNULL, stdout=log_f, stderr=log_f,
                    env=run_env, start_new_session=True,
                )
            finally:
                log_f.close()
            self.port = port

        deadline = time.monotonic() + self.start_timeout_s
        while time.monotonic() < deadline:
            with self._lock:
                if self._proc is None or self._proc.poll() is not None:
                    raise RuntimeError("t3 serve exited before becoming ready")
            if self._is_listening(port):
                return port
            time.sleep(0.1)
        return port

    def park(self):
        """Stop the idle T3 server to return RAM to active gameplay on 2 GB boards."""
        with self._lock:
            self._parked = True
            proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except OSError:
                    pass
        return True

    def resume(self):
        with self._lock:
            self._parked = False
        return True

    def close(self):
        self.park()

    def _run_cli(self, args, *, env=None, timeout_s=600.0):
        if self._runner is not None:
            return self._runner(args, env=env, timeout_s=timeout_s)
        run_env = dict(env or os.environ)
        run_env["T3CODE_HOME"] = self.base_dir
        cmd = [self.t3_bin, *args]
        r = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=run_env, timeout=timeout_s,
        )
        return r.returncode, r.stdout, r.stderr

    def add_project(self, workspace_dir, title, *, env=None):
        self.ensure_started(env=env)
        rc, out, err = self._run_cli(
            ["project", "add", "--base-dir", self.base_dir, "--title", title, workspace_dir],
            env=env, timeout_s=30.0,
        )
        if rc != 0:
            raise RuntimeError(f"t3 project add failed: {(err or out).strip()}")
        return out.strip()

    def start_thread(self, workspace_dir, prompt, *, title, provider=None, model=None,
                     env=None, wait=True, timeout_s=600.0):
        self.ensure_started(env=env)
        args = ["thread", "start", "--base-dir", self.base_dir, "--title", title, "--json"]
        if provider and model:
            args += ["--provider", provider, "--model", model]
        if wait:
            args.append("--wait")
        args += [workspace_dir, prompt]
        rc, out, err = self._run_cli(args, env=env, timeout_s=timeout_s)
        data = _parse_json_output(out)
        if rc != 0:
            detail = (data.get("error") if isinstance(data, dict) else None) or (err or out).strip()
            raise RuntimeError(f"t3 thread start failed: {detail}")
        thread_id = (
            data.get("threadId") or data.get("thread_id") or data.get("id")
            if isinstance(data, dict) else out.strip().splitlines()[0] if out.strip() else ""
        )
        reply = data.get("reply") or data.get("summary") or "" if isinstance(data, dict) else out.strip()
        return {"thread_id": str(thread_id), "reply": str(reply), "raw": data}

    def send_thread(self, thread_id, prompt, *, env=None, wait=True, timeout_s=600.0):
        self.ensure_started(env=env)
        args = ["thread", "send", "--base-dir", self.base_dir, "--json"]
        if wait:
            args.append("--wait")
        args += [str(thread_id), prompt]
        rc, out, err = self._run_cli(args, env=env, timeout_s=timeout_s)
        data = _parse_json_output(out)
        if rc != 0:
            detail = (data.get("error") if isinstance(data, dict) else None) or (err or out).strip()
            raise RuntimeError(f"t3 thread send failed: {detail}")
        reply = data.get("reply") or data.get("summary") or "" if isinstance(data, dict) else out.strip()
        return {"thread_id": str(thread_id), "reply": str(reply), "raw": data}

    def show_thread(self, thread_id, *, messages=5, env=None):
        self.ensure_started(env=env)
        rc, out, err = self._run_cli(
            ["thread", "show", "--base-dir", self.base_dir, "--messages", str(messages), "--json", str(thread_id)],
            env=env, timeout_s=30.0,
        )
        if rc != 0:
            raise RuntimeError(f"t3 thread show failed: {(err or out).strip()}")
        return _parse_json_output(out)


def _parse_json_output(text):
    s = (text or "").strip()
    if not s:
        return {}
    try:
        return json.loads(s)
    except ValueError:
        for line in reversed(s.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    return json.loads(line)
                except ValueError:
                    continue
        return {"text": s}
