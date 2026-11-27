"""Loopback-only bridge to the local T3 Code server (`t3 serve` + `t3 project/thread`).

Guarantees:
  - `t3 serve` is ALWAYS bound strictly to `127.0.0.1` (never LAN/0.0.0.0).
  - Never uses reserved host/dev ports (22, 2222, 3773, 8188, 13305).
  - The server, and every coding agent it spawns, runs jailed in bubblewrap
    (see `build_sandbox_argv`): the system read-only, the studio HOME and T3
    state read-write, the ONE game workspace the current job works on
    read-write, the Toybox and the console source (for `couchmix-verify`)
    read-only, a private /tmp, and its own PID namespace. The real HOME,
    ~/.ssh, the library and saves, the device key, the stored provider
    credentials (`<studio>/auth`) and the other workspaces aren't there.
    Where `systemd-run --user --scope` works the jail also gets a MemoryMax.
    The network is shared: there is no egress allowlist yet.
  - The workspace bound read-write is always a direct child of
    `<studio>/workspaces`; the thread -> workspace map lives in
    `<studio>/t3-threads.json`, outside everything the jail can write.
  - Known limits: the agent shares the server's uid and PID namespace, so it
    can read the ACTIVE provider's key from its environment (only that one:
    credentials.json and the other keys stay outside). The studio HOME is
    shared by every job: before each start the bridge removes the agent
    instruction, settings and hook files a job could leave there for later
    jobs (`HOME_SCRUB_PATHS`) and hides the other providers' CLI sign-in
    files when the active one is known from the environment.
  - Lazy startup on the first AI build/remix/tweak request. The server is
    started for one workspace and credential set; asking for another
    restarts it, so a key that was replaced or unlinked doesn't linger.
  - `park()` stops the server, its agents and any in-flight CLI call, and
    keeps the studio from starting again (`StudioParked`) until `resume()`.
  - Account setup (T3's managed Antigravity install and Google sign-in,
    studio.antigravity) talks to the server over its WebSocket RPC
    (studio.t3_rpc) with a scoped token from `t3 auth session issue`. With
    no build running, `acquire_setup()` starts the server with no keys in
    its environment, the other providers' CLI sign-in files masked, and the
    empty `<workspaces>/_setup` workspace; agy and its sign-in land in the
    T3 state dir, so later jailed builds find them. Other providers' jobs
    get agy's whole profile dir (its Google sign-in) masked.
  - Translates raw T3 thread progress into friendly console milestones.
"""

import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time

from studio import t3_rpc

RESERVED_PORTS = frozenset((22, 2222, 3773, 8188, 13305))

CONSOLE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SYSTEM_TOYBOX_DIR = "/usr/share/couchmix/toybox"
BWRAP = "/usr/bin/bwrap"
DEFAULT_MEMORY_MAX = "1536M"
# Agent CLIs (and node, which some of them need) that T3 may spawn. Each one
# found on the console's PATH is linked into the jail's bin dir.
AGENT_CLIS = ("claude", "codex", "opencode", "node")
# T3's own default model per provider instance (t3 v0.1.11's
# DEFAULT_MODEL_BY_PROVIDER). `t3 thread start` takes --provider only with
# --model, so a provider chosen without a model gets T3's default for it.
T3_DEFAULT_MODELS = {
    "claudeAgent": "claude-opus-5-5",
    "codex": "gpt-6-astra",
    "opencode": "openai/gpt-5",
    # T3's ANTIGRAVITY_DEFAULT_MODEL: whatever model agy picks for the account.
    "antigravity": "antigravity-default",
}
# What the bridge's own RPC session may do (`t3 auth session issue --scope`):
# read and change settings and set up providers, nothing else.
T3_RPC_SCOPES = ("orchestration:read", "settings:write", "providers:manage")
# The workspace a server runs in when it's started only for account setup
# (installing agy, a sign-in): no game is bound into the jail.
SETUP_WORKSPACE = "_setup"
_TOKEN_RE = re.compile(r"^[A-Za-z0-9._~+/=-]{16,8192}$")
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
# Files and dirs in the shared studio HOME that steer an agent (instructions,
# settings, hooks, commands, MCP servers). A job could leave them for every
# later job, so they are removed before each server start.
HOME_SCRUB_PATHS = (
    "CLAUDE.md", "AGENTS.md", ".mcp.json", ".agents",
    ".claude/CLAUDE.md", ".claude/settings.json", ".claude/settings.local.json",
    ".claude/commands", ".claude/agents", ".claude/skills", ".claude/hooks",
    ".claude/plugins", ".claude/output-styles",
    ".codex/AGENTS.md", ".codex/AGENTS.override.md", ".codex/config.toml",
    ".codex/prompts", ".codex/skills", ".codex/rules",
    ".config/opencode/AGENTS.md", ".config/opencode/opencode.json",
    ".config/opencode/opencode.jsonc", ".config/opencode/agent",
    ".config/opencode/command", ".config/opencode/plugin",
)
# Each CLI's sign-in file in the studio HOME, and the env keys that say a job
# runs on that provider. A job on one provider can't read the others' files.
CLI_CRED_FILES = {
    "claude": ".claude/.credentials.json",
    "codex": ".codex/auth.json",
    "opencode": ".local/share/opencode/auth.json",
}
PROVIDER_ENV_KEYS = {
    "claude": ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"),
    "codex": ("OPENAI_API_KEY",),
    "opencode": ("OPENROUTER_API_KEY",),
}
# Set by StudioAuth.agent_env for a job on a provider whose secret isn't in
# the environment (Antigravity: T3 holds the Google sign-in itself).
PROVIDER_MARKER_ENV = "COUCHMIX_STUDIO_PROVIDER"
# Google Antigravity's sign-in, relative to the T3 base dir: T3 keeps each
# instance's agy profile under userdata/providers/antigravity/<sha256(id)>.
ANTIGRAVITY_INSTANCE = "antigravity"
ANTIGRAVITY_PROFILE_DIR = os.path.join(
    "userdata", "providers", "antigravity", hashlib.sha256(ANTIGRAVITY_INSTANCE.encode("utf-8")).hexdigest())
ANTIGRAVITY_TOKEN_FILE = os.path.join(ANTIGRAVITY_PROFILE_DIR, "antigravity-acp", "acp_token.json")
# The other file T3 itself reads the sign-in from (its usage probe).
ANTIGRAVITY_CLI_TOKEN_FILE = os.path.join(ANTIGRAVITY_PROFILE_DIR, "antigravity-acp", "antigravity-oauth-token")
_THREAD_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
# Install roots are bound read-only; never one of these, which hold secrets.
_SECRET_DIR_NAMES = frozenset((".ssh", ".gnupg", ".codex", ".claude", ".config", ".t3", ".local", "couchmix"))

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
    "parked": "Paused while a game runs",
}


class StudioParked(RuntimeError):
    """The studio is parked while a game runs; nothing may start until resume()."""

    def __init__(self, msg="Couchmix Studio is paused while a game runs."):
        super().__init__(msg)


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


# ---------------------------------------------------------------------------
# Executable resolution
# ---------------------------------------------------------------------------

def _follow_launcher(path):
    """Follow a tiny `exec '/abs/path' "$@"` shell launcher (what `t3 install` writes)."""
    try:
        if os.path.getsize(path) > 4096:
            return path
        with open(path, "rb") as f:
            head = f.read(4096)
    except OSError:
        return path
    if not head.startswith(b"#!"):
        return path
    for line in head.decode("utf-8", "replace").splitlines()[1:]:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            words = shlex.split(line)
        except ValueError:
            return path
        if len(words) == 3 and words[0] == "exec" and words[2] == "$@" and os.path.isabs(words[1]):
            target = os.path.realpath(words[1])
            if os.path.isfile(target) and os.access(target, os.X_OK):
                return target
        return path
    return path


def resolve_executable(path):
    """Real path of an executable, through symlinks and an exec launcher."""
    if not path:
        return None
    real = os.path.realpath(path)
    if not (os.path.isfile(real) and os.access(real, os.X_OK)):
        return None
    return _follow_launcher(real)


def resolve_t3_bin(configured=None):
    """Which `t3` to run: the configured path (argument, else COUCHMIX_T3_BIN), then PATH.

    A configured path that doesn't exist resolves to None rather than falling
    back to whatever `t3` happens to be on PATH.
    """
    configured = configured or os.environ.get("COUCHMIX_T3_BIN", "").strip() or None
    if configured:
        return resolve_executable(configured)
    return resolve_executable(shutil.which("t3"))


def _install_root(real):
    """The directory to bind read-only for an executable at `real`.

    `<root>/bin/<exe>` binds `<root>` (a package laid out with a bin dir), else
    the executable's own directory; never a directory that holds secrets or
    the user's home itself, where only the file is bound.
    """
    parent = os.path.dirname(real)
    root = os.path.dirname(parent) if os.path.basename(parent) == "bin" else parent
    home = os.path.realpath(os.path.expanduser("~"))
    unsafe = (
        root in ("/", "") or root == home or home.startswith(root.rstrip("/") + "/")
        or os.path.basename(root) in _SECRET_DIR_NAMES
    )
    return real if unsafe else root


def _under(path, roots):
    return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)


def _first_link(root, rel):
    """The first symlink on the way from `root` to `root/rel` (rel included), or None."""
    cur = root
    for part in rel.split("/"):
        cur = os.path.join(cur, part)
        if os.path.islink(cur):
            return cur
        if not os.path.lexists(cur):
            return None
    return None


def scrub_home(home, rels=HOME_SCRUB_PATHS):
    """Remove `rels` under `home` without following any symlink the agent left.

    A symlink on the way is removed itself (never its target). Returns what
    was removed, relative to `home`.
    """
    removed = []
    for rel in rels:
        link = _first_link(home, rel)
        target = link or os.path.join(home, rel)
        try:
            if link or not os.path.isdir(target):
                os.unlink(target)
            else:
                shutil.rmtree(target)
        except FileNotFoundError:
            continue
        except OSError:
            continue
        removed.append(os.path.relpath(target, home))
    return removed


def provider_from_env(env):
    """The provider a job's environment carries a secret (or a marker) for, or None."""
    env = env or {}
    marked = str(env.get(PROVIDER_MARKER_ENV) or "")
    if marked in PROVIDER_ENV_KEYS or marked == "antigravity":
        return marked
    for pid, keys in PROVIDER_ENV_KEYS.items():
        if any(env.get(k) for k in keys):
            return pid
    return None


def _open_log(path):
    """Append to `path`, never through a symlink (the dir is writable in the jail)."""
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        fd = os.open(path, flags, 0o600)
    except OSError:
        try:
            os.unlink(path)
        except OSError:
            pass
        fd = os.open(path, flags, 0o600)
    return os.fdopen(fd, "ab")


def _write_json_atomic(path, data):
    """Replace `path` with `data`; a planted symlink is replaced, never followed."""
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".couchmix-", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# Sandbox
# ---------------------------------------------------------------------------

_SYSTEM_DIRS = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32")
_ETC_REQUIRED = ("/etc/ssl", "/etc/resolv.conf", "/etc/hosts", "/etc/passwd", "/etc/group")
_ETC_OPTIONAL = ("/etc/ca-certificates", "/etc/nsswitch.conf", "/etc/localtime", "/etc/ld.so.cache",
                 "/etc/alternatives", "/etc/host.conf", "/etc/gai.conf", "/etc/gitconfig")


def build_sandbox_argv(cmd, *, rw_paths=(), ro_paths=(), chdir=None, bwrap=BWRAP,
                       hostname="couchmix-studio", masks=()):
    """Wrap `cmd` in bubblewrap with only the listed paths visible.

    `masks` are files under a bound path that read as empty (and can't be
    written) inside the jail, or dirs that read as an empty scratch dir
    (a tmpfs: what's written there is gone with the jail). The environment comes from the caller (Popen
    env=); it is never put on the command line, so keys don't show up in `ps`.
    """
    argv = [
        bwrap,
        "--unshare-all", "--share-net",
        "--hostname", hostname,
        "--die-with-parent", "--new-session",
    ]
    for d in _SYSTEM_DIRS:
        if os.path.islink(d):
            argv += ["--symlink", os.readlink(d), d]
        elif os.path.isdir(d):
            argv += ["--ro-bind", d, d]
    argv += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/var/tmp"]
    for p in _ETC_REQUIRED:
        argv += ["--ro-bind", p, p] if os.path.exists(p) else []
    for p in _ETC_OPTIONAL:
        argv += ["--ro-bind-try", p, p]
    seen = set()
    for p in ro_paths:
        p = os.path.abspath(p)
        if p in seen or not os.path.exists(p) or _under(p, ("/usr",)):
            continue
        seen.add(p)
        argv += ["--ro-bind", p, p]
    for p in rw_paths:
        p = os.path.abspath(p)
        if p in seen:
            continue
        seen.add(p)
        argv += ["--bind", p, p]
    for p in masks:
        p = os.path.abspath(p)
        if os.path.islink(p):
            continue
        if os.path.isfile(p):
            argv += ["--ro-bind", "/dev/null", p]
        elif os.path.isdir(p):
            argv += ["--tmpfs", p]
    argv += ["--unsetenv", "XDG_RUNTIME_DIR", "--unsetenv", "DBUS_SESSION_BUS_ADDRESS"]
    if chdir:
        argv += ["--chdir", chdir]
    return argv + ["--", *cmd]


# exe -> (ok, checked_at). A success is kept; a failure (say, at boot before
# the user manager is up) is tried again after _SCOPE_RETRY_S.
_scope_ok = {}
_scope_lock = threading.Lock()
_SCOPE_RETRY_S = 60.0


def _scope_env(env):
    out = dict(env or {})
    for k in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"):
        if k in os.environ and k not in out:
            out[k] = os.environ[k]
    if "XDG_RUNTIME_DIR" not in out and os.path.isdir(f"/run/user/{os.getuid()}"):
        out["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"
    return out


def scope_prefix(memory_max):
    """`systemd-run --user --scope -p MemoryMax=...` when that works here, else []."""
    if not memory_max:
        return []
    exe = shutil.which("systemd-run")
    if not exe:
        return []
    prefix = [exe, "--user", "--scope", "--quiet", "--collect",
              "-p", f"MemoryMax={memory_max}", "-p", "TasksMax=512", "--"]
    with _scope_lock:
        ok, at = _scope_ok.get(exe, (None, 0.0))
        if ok is None or (not ok and time.monotonic() - at >= _SCOPE_RETRY_S):
            try:
                r = subprocess.run(prefix + ["/bin/true"], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   env=_scope_env({"PATH": "/usr/bin:/bin"}), timeout=10)
                ok = r.returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                ok = False
            _scope_ok[exe] = (ok, time.monotonic())
    return prefix if ok else []


def _descendants(pid):
    """PIDs below `pid`, read from /proc before anything is killed."""
    children = {}
    try:
        names = os.listdir("/proc")
    except OSError:
        return []
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "rb") as f:
                stat = f.read().decode("ascii", "replace")
            ppid = int(stat[stat.rindex(")") + 2:].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        children.setdefault(ppid, []).append(int(name))
    out, todo = [], [pid]
    while todo:
        for c in children.get(todo.pop(), ()):
            if c not in out:
                out.append(c)
                todo.append(c)
    return out


def _signal_all(pids, sig):
    for p in pids:
        try:
            os.kill(p, sig)
        except OSError:
            pass


def kill_process_tree(proc, *, grace_s=2.0, leader_last=False):
    """Stop `proc` (started with start_new_session=True) and everything below it.

    With leader_last the descendants get SIGTERM first and the leader is left
    to exit on its own (a bwrap leader tears the jail down when its child
    goes). Whatever is left after `grace_s` is SIGKILLed, process group and all.
    """
    if proc is None:
        return
    pids = _descendants(proc.pid)
    if proc.poll() is None or pids:
        _signal_all(list(reversed(pids)), signal.SIGTERM)
        if not leader_last:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                pass
        try:
            proc.wait(timeout=grace_s)
        except subprocess.TimeoutExpired:
            pass
        pids = list(dict.fromkeys(pids + _descendants(proc.pid)))
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        _signal_all(pids, signal.SIGKILL)
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        pass


# ---------------------------------------------------------------------------
# Bridge
# ---------------------------------------------------------------------------

def _env_fingerprint(env, workspace_dir):
    blob = json.dumps([sorted((env or {}).items()), workspace_dir], sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class T3ServerBridge:
    """Manages the local `127.0.0.1` T3 Code server lifecycle and thread calls."""

    def __init__(self, base_dir, *, host="127.0.0.1", port=0, t3_bin=None,
                 command_runner=None, start_timeout_s=20.0, studio_dir=None,
                 home_dir=None, toybox_dirs=None, console_dir=None, sandbox=True,
                 memory_max=None, bwrap=BWRAP, workspaces_dir=None, rpc_factory=None):
        if host != "127.0.0.1":
            raise ValueError("T3ServerBridge must bind strictly to 127.0.0.1")
        if port in RESERVED_PORTS:
            raise ValueError(f"port {port} is reserved")
        self.base_dir = os.path.abspath(base_dir)
        self.studio_dir = os.path.abspath(studio_dir or os.path.dirname(self.base_dir))
        self.home_dir = os.path.abspath(home_dir or os.path.join(self.studio_dir, "home"))
        self.bin_dir = os.path.join(self.studio_dir, "bin")
        # The only place a workspace bound into the jail may live.
        self.workspaces_dir = os.path.abspath(workspaces_dir or os.path.join(self.studio_dir, "workspaces"))
        # Outside base_dir and home_dir (both writable in the jail), so an
        # agent can't choose what a later server binds.
        self.threads_path = os.path.join(self.studio_dir, "t3-threads.json")
        self.console_dir = os.path.abspath(console_dir or CONSOLE_DIR)
        if toybox_dirs is None:
            toybox_dirs = [os.path.join(self.console_dir, "toybox"), SYSTEM_TOYBOX_DIR]
        self.toybox_dirs = [os.path.abspath(p) for p in toybox_dirs]
        self.host = "127.0.0.1"
        self.requested_port = int(port)
        self.port = None
        self._configured_t3 = t3_bin
        self._t3_bin = None
        self._t3_version = None
        self._version_thread = None
        self._runner = command_runner
        # Tests only: run t3 without the jail.
        self.sandbox = bool(sandbox)
        self.bwrap = bwrap
        self.memory_max = memory_max or os.environ.get("COUCHMIX_STUDIO_MEMORY_MAX", "").strip() or DEFAULT_MEMORY_MAX
        self.start_timeout_s = float(start_timeout_s)
        self._lock = threading.RLock()
        self._proc = None
        self._jailed = False
        self._fingerprint = None
        self._workspace = None
        self._clients = set()
        self._parked = False
        self._memory_capped = False
        # Account setup (installing agy, a sign-in) holds the server: a
        # job that ends meanwhile leaves it running until setup is done.
        self._setup_leases = 0
        self._stop_when_idle = False
        self._started_for_setup = False
        self._env_has_secret = False
        self._ready_proc = None
        # Tests: rpc_factory(port) -> a client with call()/subscribe()/close().
        self._rpc_factory = rpc_factory
        os.makedirs(self.base_dir, mode=0o700, exist_ok=True)

    # -- state ---------------------------------------------------------------

    @property
    def t3_bin(self):
        """The resolved t3 executable, or None when none is installed.

        Resolved again once the cached path is gone (a `t3` upgrade removes
        the old version's directory).
        """
        with self._lock:
            if self._t3_bin is not None and not os.path.isfile(self._t3_bin):
                self._t3_bin = None
                self._t3_version = None
            if self._t3_bin is None:
                self._t3_bin = resolve_t3_bin(self._configured_t3)
            return self._t3_bin

    def _ask_version(self, t3):
        try:
            r = subprocess.run([t3, "--version"], stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               text=True, timeout=15, env=self._base_env(None))
            line = (r.stdout or "").strip().splitlines()
            known = line[0].strip() if r.returncode == 0 and line else ""
        except (OSError, subprocess.TimeoutExpired):
            known = ""
        with self._lock:
            if self._t3_bin == t3:
                self._t3_version = known
        return known

    @property
    def t3_version(self):
        """`t3 --version` of the resolved binary (asked once, blocking), or None."""
        t3 = self.t3_bin if self._runner is None else None
        with self._lock:
            known = self._t3_version
        if known is None and t3:
            known = self._ask_version(t3)
        return known or None

    def _fetch_version_async(self):
        """Ask `t3 --version` in the background (status() never waits on it)."""
        t3 = self.t3_bin if self._runner is None else None
        with self._lock:
            if not t3 or self._t3_version is not None or (
                    self._version_thread is not None and self._version_thread.is_alive()):
                return
            self._version_thread = threading.Thread(
                target=self._ask_version, args=(t3,), daemon=True, name="studio-t3-version")
            self._version_thread.start()

    @property
    def parked(self):
        with self._lock:
            return self._parked

    @property
    def running(self):
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def status(self):
        """What the studio runs: t3 path and version, sandbox, and server state.

        Never blocks on t3: the version is None until a background
        `t3 --version` (started by the first call) has answered.
        """
        bin_ = self.t3_bin if self._runner is None else None
        self._fetch_version_async()
        with self._lock:
            return {
                "t3_bin": bin_,
                "t3_version": self._t3_version or None,
                "t3_installed": bool(bin_) or self._runner is not None,
                "sandbox": self.sandbox and self._runner is None,
                "memory_max": self.memory_max if self._memory_capped else None,
                "running": self.running,
                "parked": self._parked,
                "port": self.port if self.running else None,
                "workspace": self._workspace if self.running else None,
            }

    def _is_listening(self, port):
        if not port:
            return False
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                return True
        except OSError:
            return False

    # -- environment & jail ----------------------------------------------------

    def _base_env(self, env):
        run_env = dict(env) if env is not None else {
            "HOME": self.home_dir,
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "LANG": os.environ.get("LANG", "C.UTF-8"),
        }
        run_env["T3CODE_HOME"] = self.base_dir
        return run_env

    def _agent_bin_links(self):
        """{name: real path} for the agent CLIs installed on this console."""
        links = {}
        for name in AGENT_CLIS:
            real = resolve_executable(shutil.which(name))
            if real:
                links[name] = real
        return links

    def _write_bin_dir(self, links):
        os.makedirs(self.bin_dir, mode=0o755, exist_ok=True)
        wanted = dict(links)
        for name in os.listdir(self.bin_dir):
            p = os.path.join(self.bin_dir, name)
            if name != "couchmix-verify" and os.path.islink(p) and (
                    name not in wanted or os.readlink(p) != wanted[name]):
                os.unlink(p)
        for name, real in wanted.items():
            p = os.path.join(self.bin_dir, name)
            if not os.path.islink(p):
                os.symlink(real, p)
        write_verify_wrapper(self.bin_dir, self.console_dir)

    def _home_masks(self, env):
        """Sign-in files of the providers this job doesn't run on (when the env says which)."""
        active = provider_from_env(env)
        if active is None:
            return []
        out = []
        for pid, rel in CLI_CRED_FILES.items():
            if pid != active and _first_link(self.home_dir, rel) is None:
                out.append(os.path.join(self.home_dir, rel))
        # T3 keeps the Google Antigravity sign-in in agy's profile under its
        # own state dir: the whole profile is hidden (an empty tmpfs), so no
        # file agy keeps there reaches another provider's agent. It is made
        # first when missing, so nothing planted there outlives the job.
        if active != "antigravity" and _first_link(self.base_dir, ANTIGRAVITY_PROFILE_DIR) is None:
            prof = os.path.join(self.base_dir, ANTIGRAVITY_PROFILE_DIR)
            try:
                os.makedirs(prof, mode=0o700, exist_ok=True)
            except OSError:
                pass
            if _first_link(self.base_dir, ANTIGRAVITY_PROFILE_DIR) is None:
                out.append(prof)
        return out

    def setup_env(self):
        """The environment of a server started only for account setup: no
        keys, and marked Antigravity so the other providers' CLI sign-in
        files are masked from agy (and anything else) in that jail."""
        env = self._base_env(None)
        env.pop("T3CODE_HOME", None)
        env[PROVIDER_MARKER_ENV] = ANTIGRAVITY_INSTANCE
        return env

    def _jail(self, cmd, workspace_dir, env=None):
        """Wrap a t3 command in the studio jail for `workspace_dir`."""
        links = self._agent_bin_links()
        self._write_bin_dir(links)
        scrub_home(self.home_dir)
        ro = [_install_root(cmd[0]), self.bin_dir, self.console_dir, *self.toybox_dirs]
        ro += [_install_root(real) for real in links.values()]
        rw = [self.home_dir, self.base_dir]
        if workspace_dir:
            rw.append(workspace_dir)
        argv = build_sandbox_argv(cmd, rw_paths=rw, ro_paths=ro, masks=self._home_masks(env),
                                  chdir=workspace_dir or self.home_dir, bwrap=self.bwrap)
        prefix = scope_prefix(self.memory_max)
        self._memory_capped = bool(prefix)
        return prefix + argv

    def _jail_env(self, env):
        run_env = self._base_env(env)
        run_env["PATH"] = self.bin_dir + ":/usr/local/bin:/usr/bin:/bin"
        run_env["TMPDIR"] = "/tmp"
        return _scope_env(run_env) if self._memory_capped else run_env

    def _fix_runtime_pid(self, host_pid):
        """Point server-runtime.json at the jail's host PID.

        The server records its PID as seen inside its PID namespace; the
        `t3 thread` client on the host checks that PID is alive before it
        connects, so it has to be one the host can see.
        """
        data = self._read_runtime()
        if data is None or data.get("port") != self.port:
            return False
        if data.get("pid") == host_pid:
            return True
        data["pid"] = host_pid
        _write_json_atomic(self._runtime_path(), data)
        return True

    def _runtime_path(self):
        return os.path.join(self.base_dir, "userdata", "server-runtime.json")

    def _read_runtime(self):
        """server-runtime.json as a dict, or None (missing, bad, or reached through a symlink)."""
        if _first_link(self.base_dir, "userdata/server-runtime.json") is not None:
            return None
        try:
            with open(self._runtime_path(), "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def _pin_runtime(self):
        """Point the host's t3 client at OUR jailed server before every call.

        The record lives where the agent can write; one rewritten to another
        port (one the agent listens on) would feed the client fake replies.
        """
        with self._lock:
            proc, port = self._proc, self.port
        if proc is None or proc.poll() is not None:
            raise RuntimeError("The studio's T3 server isn't running; start the build again.")
        want = {"host": "127.0.0.1", "port": port, "pid": proc.pid, "origin": f"http://127.0.0.1:{port}"}
        data = self._read_runtime()
        if data is None:
            # Clear a planted symlink on the way; the server's own record is gone.
            link = _first_link(self.base_dir, "userdata/server-runtime.json")
            if link:
                try:
                    os.unlink(link)
                except OSError:
                    pass
            raise RuntimeError("The studio's T3 server record went missing; start the build again.")
        if all(data.get(k) == v for k, v in want.items()):
            return
        data.update(want)
        _write_json_atomic(self._runtime_path(), data)

    def _log_tail(self, n=6):
        try:
            with open(os.path.join(self.base_dir, "t3-server.log"), "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 4096))
                lines = f.read().decode("utf-8", "replace").strip().splitlines()
            return " | ".join(l.strip() for l in lines[-n:] if l.strip())
        except OSError:
            return ""

    # -- lifecycle -------------------------------------------------------------

    def ensure_started(self, env=None, workspace_dir=None):
        """Boot `t3 serve --host 127.0.0.1` for `workspace_dir` if it isn't already.

        A server running for another workspace or another environment (a
        credential was linked, replaced or unlinked) is restarted. Raises
        StudioParked while parked.
        """
        workspace_dir = os.path.realpath(workspace_dir) if workspace_dir else None
        with self._lock:
            if self._parked:
                raise StudioParked()
            if self._runner is not None:
                if self.port is None:
                    self.port = self.requested_port or 17301
                self._workspace = workspace_dir or self._workspace
                return self.port
            alive = self._proc is not None and self._proc.poll() is None
            if workspace_dir is None:
                if not alive:
                    raise RuntimeError("The studio lost track of this game's workspace; start a new build.")
                workspace_dir = self._workspace
            fp = _env_fingerprint(env, workspace_dir)
            if alive and fp == self._fingerprint:
                if self._ready_proc is self._proc:
                    return self.port
                # Another caller is still starting this same server.
                starting, port = self._proc, self.port
            else:
                starting = None
                proc, port = self._spawn_locked(env, workspace_dir, fp)
        if starting is not None:
            return self._wait_started(starting, port)
        self._fetch_version_async()

        deadline = time.monotonic() + self.start_timeout_s
        ready = False
        while time.monotonic() < deadline:
            with self._lock:
                if self._parked:
                    raise StudioParked()
                if self._proc is not proc:
                    raise RuntimeError("t3 serve was stopped while starting")
                if proc.poll() is not None:
                    self._proc = None
                    raise RuntimeError(f"t3 serve exited before becoming ready: {self._log_tail()}")
            if self._is_listening(port):
                if not self._jailed or self._fix_runtime_pid(proc.pid):
                    ready = True
                    break
            time.sleep(0.1)
        if not ready:
            with self._lock:
                if self._proc is proc:
                    self._stop_locked()
            raise RuntimeError(f"t3 serve did not become ready: {self._log_tail()}")
        with self._lock:
            if self._proc is proc:
                self._ready_proc = proc
        return port

    def _spawn_locked(self, env, workspace_dir, fp):
        """Start `t3 serve` (call under self._lock). Returns (proc, port)."""
        if self._proc is not None:
            self._stop_locked()
        t3 = self.t3_bin
        if not t3:
            raise RuntimeError("T3 isn't installed on this console (set COUCHMIX_T3_BIN or put t3 on PATH).")
        if self.sandbox and not os.access(self.bwrap, os.X_OK):
            raise RuntimeError(f"The studio sandbox ({self.bwrap}) isn't installed on this console.")
        if workspace_dir:
            self._check_workspace(workspace_dir)
        port = _pick_loopback_port(self.requested_port)
        # A stale record (its PID reused) would make t3 refuse to start.
        try:
            os.unlink(os.path.join(self.base_dir, "userdata", "server-runtime.json"))
        except OSError:
            pass
        os.makedirs(self.home_dir, mode=0o700, exist_ok=True)
        cmd = [
            t3, "serve",
            "--host", "127.0.0.1",
            "--port", str(port),
            "--base-dir", self.base_dir,
            "--no-browser",
        ]
        if self.sandbox:
            cmd = self._jail(cmd, workspace_dir, env)
            run_env = self._jail_env(env)
        else:
            self._memory_capped = False
            run_env = self._base_env(env)
        log_f = _open_log(os.path.join(self.base_dir, "t3-server.log"))
        try:
            proc = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=log_f, stderr=log_f,
                env=run_env, cwd=workspace_dir or self.home_dir, start_new_session=True,
            )
        finally:
            log_f.close()
        self._proc = proc
        self._jailed = self.sandbox
        self._fingerprint = fp
        self._workspace = workspace_dir
        self._started_for_setup = os.path.basename(workspace_dir or "") == SETUP_WORKSPACE
        # A setup server's env carries only the provider marker.
        self._env_has_secret = not self._started_for_setup and provider_from_env(env) is not None
        self._ready_proc = None
        self.port = port
        return proc, port

    def _wait_started(self, proc, port):
        """Wait for a server another ensure_started() call is bringing up."""
        deadline = time.monotonic() + self.start_timeout_s + 1.0
        while time.monotonic() < deadline:
            with self._lock:
                if self._parked:
                    raise StudioParked()
                if self._proc is not proc or proc.poll() is not None:
                    raise RuntimeError("t3 serve was stopped while starting")
                if self._ready_proc is proc:
                    return port
            time.sleep(0.05)
        raise RuntimeError("t3 serve did not become ready")

    def _check_workspace(self, real):
        """Refuse to bind anything but one game's dir under the studio workspaces."""
        parent = os.path.realpath(self.workspaces_dir)
        private = [os.path.realpath(p) for p in
                   (self.home_dir, self.base_dir, self.bin_dir, os.path.join(self.studio_dir, "auth"),
                    self.threads_path, self.studio_dir)]
        if (os.path.dirname(real) != parent or not os.path.isdir(real)
                or any(p == real or p.startswith(real.rstrip("/") + "/") for p in private)):
            raise RuntimeError(f"Not a studio game workspace: {real}")

    def _stop_locked(self):
        proc, self._proc = self._proc, None
        jailed = self._jailed
        self._fingerprint = None
        self._workspace = None
        kill_process_tree(proc, leader_last=jailed)

    def stop(self):
        """Stop the server, its agents and any in-flight `t3 thread ... --wait`
        client (a job finished or was cancelled: a cancel ends at once, not
        when that call returns); the studio can start again."""
        with self._lock:
            proc, self._proc = self._proc, None
            jailed = self._jailed
            clients, self._clients = list(self._clients), set()
            self._fingerprint = None
            self._workspace = None
        for c in clients:
            kill_process_tree(c, grace_s=0.5)
        kill_process_tree(proc, leader_last=jailed)
        return True

    def invalidate_env(self):
        """Credentials changed: the next call starts a fresh server with the new env.

        A server that runs only for account setup holds no credentials, so
        it's left to finish (an agy download, a sign-in).
        """
        with self._lock:
            if self._setup_leases and not self._env_has_secret:
                self._fingerprint = None
                return False
        return self.stop()

    def release_job(self):
        """A build is over: stop the server now, or once account setup that
        shares it is done."""
        with self._lock:
            if self._setup_leases:
                self._stop_when_idle = True
                return False
        return self.stop()

    # -- account setup (no build job) -----------------------------------------

    @property
    def job_running(self):
        """A build's server is up (not one started for account setup)."""
        with self._lock:
            return (self._proc is not None and self._proc.poll() is None
                    and not self._started_for_setup)

    @property
    def setup_active(self):
        with self._lock:
            return self._setup_leases > 0

    def setup_workspace(self):
        """The empty workspace the server gets when it runs only for setup."""
        p = os.path.join(self.workspaces_dir, SETUP_WORKSPACE)
        os.makedirs(p, mode=0o700, exist_ok=True)
        return p

    def reserve_setup(self, *, allow_job=False):
        """Take a setup lease now (no server started yet); False when a
        build's server runs and `allow_job` is off. While a lease is held
        StudioService admits no build. Pair with acquire_setup(reserved=True)
        and release_setup()."""
        with self._lock:
            if self._parked:
                raise StudioParked()
            if not allow_job and self.job_running:
                return False
            self._setup_leases += 1
            return True

    def acquire_setup(self, *, reserved=False):
        """Hold a running server for account setup; start one (with no keys,
        the other providers' sign-in files masked and the empty setup
        workspace) when none runs. A build's server is shared as it is.
        Pair with release_setup() (also when this raises: it releases its
        own lease, a reserved one included)."""
        if not reserved:
            self.reserve_setup(allow_job=True)
        try:
            with self._lock:
                if self._parked:
                    raise StudioParked()
                alive = self._runner is not None and self.port is not None or (
                    self._proc is not None and self._proc.poll() is None)
                shared = alive and not self._started_for_setup
            if not shared:
                # Not running, or a setup server (another lease may still be
                # starting it: ensure_started waits for it to be ready).
                self.ensure_started(env=self.setup_env(), workspace_dir=self.setup_workspace())
                with self._lock:
                    self._started_for_setup = True
            return self.port
        except BaseException:
            self.release_setup()
            raise

    def release_setup(self):
        """Give a setup lease back; the last one stops a server that was
        started for setup (or whose build ended meanwhile)."""
        with self._lock:
            self._setup_leases = max(0, self._setup_leases - 1)
            if self._setup_leases:
                return False
            stop = self._stop_when_idle or self._started_for_setup
            self._stop_when_idle = False
            if not stop:
                return False
            # Decided and done under the lock: a build admitted from here on
            # starts its own server after this one is gone.
            self.stop()
        return True

    def issue_session(self, ttl="30m"):
        """(token, session_id) of a scoped bearer session for the bridge's own
        RPC connection (the token is never logged)."""
        args = ["auth", "session", "issue", "--base-dir", self.base_dir, "--ttl", str(ttl),
                "--label", "couchmix-studio", "--json"]
        for scope in T3_RPC_SCOPES:
            args += ["--scope", scope]
        rc, out, err = self._run_cli(args, timeout_s=30.0)
        out = out or ""
        token, sid = "", None
        try:
            obj = json.loads(out[out.index("{"):out.rindex("}") + 1])
            token = str(obj.get("token") or "")
            sid = obj.get("sessionId") if isinstance(obj.get("sessionId"), str) else None
        except (ValueError, AttributeError):
            pass
        if rc != 0 or not _TOKEN_RE.match(token):
            detail = (err or "").strip().splitlines()[-1:] or ["no token"]
            raise RuntimeError(f"T3 wouldn't issue a session for the studio: {detail[0][:200]}")
        if sid is not None and not _SESSION_ID_RE.match(sid):
            sid = None
        return token, sid

    def issue_token(self, ttl="30m"):
        return self.issue_session(ttl)[0]

    def revoke_session(self, session_id):
        """End one of the bridge's RPC sessions in T3 (best effort)."""
        if not session_id or not _SESSION_ID_RE.match(session_id):
            return False
        for attempt in range(10):
            if attempt:
                # Say the server was stopping as the connection closed, or
                # another t3 CLI call held T3's state database (slow on the
                # console's ARM cores): the CLI works without a server, so a
                # later try gets through. ~15 s in all, then the TTL ends it.
                time.sleep(min(2.0, 0.5 * attempt))
            try:
                rc, _out, _err = self._run_cli(["auth", "session", "revoke", "--base-dir", self.base_dir,
                                                session_id], timeout_s=30.0)
                if rc == 0:
                    return True
            except StudioParked:
                return False
            except Exception:  # noqa: BLE001
                pass
        return False

    def open_rpc(self, *, timeout=15.0, ttl="30m"):
        """A T3RpcClient on the running server (start it with acquire_setup or a job)."""
        with self._lock:
            if self._parked:
                raise StudioParked()
            port = self.port
        if self._rpc_factory is not None:
            return self._rpc_factory(port)
        if not self.running or not port:
            raise RuntimeError("The studio's T3 server isn't running.")
        token, sid = self.issue_session(ttl)
        try:
            client = t3_rpc.T3RpcClient(port, token, timeout=timeout)
        except BaseException:
            self._revoke_later(sid)
            raise
        # The session ends with the connection, not after its TTL.
        client.on_close = lambda: self._revoke_later(sid)
        return client

    def _revoke_later(self, sid):
        if sid:
            threading.Thread(target=self.revoke_session, args=(sid,), daemon=True,
                             name="studio-t3-revoke").start()

    def park(self):
        """Stop T3, its agents and in-flight CLI calls, and refuse to start until resume().

        Used when a game launches on 2 GB boards so the game gets the RAM.
        """
        with self._lock:
            self._parked = True
            proc, self._proc = self._proc, None
            jailed = self._jailed
            clients, self._clients = list(self._clients), set()
            self._fingerprint = None
            self._workspace = None
        for c in clients:
            kill_process_tree(c, grace_s=0.5)
        kill_process_tree(proc, leader_last=jailed)
        return True

    def resume(self):
        with self._lock:
            self._parked = False
        return True

    def close(self):
        self.park()

    # -- CLI calls ---------------------------------------------------------------

    def _run_cli(self, args, *, env=None, timeout_s=600.0):
        with self._lock:
            if self._parked:
                raise StudioParked()
        if self._runner is not None:
            return self._runner(args, env=env, timeout_s=timeout_s)
        t3 = self.t3_bin
        if not t3:
            raise RuntimeError("T3 isn't installed on this console (set COUCHMIX_T3_BIN or put t3 on PATH).")
        # The client only talks to the jailed server over loopback; it runs no agent.
        with self._lock:
            jailed = self._jailed and self._proc is not None
        if jailed:
            self._pin_runtime()
        run_env = self._base_env(env)
        proc = subprocess.Popen(
            [t3, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=run_env, cwd=self.home_dir if os.path.isdir(self.home_dir) else None,
            start_new_session=True,
        )
        with self._lock:
            parked = self._parked
            if not parked:
                self._clients.add(proc)
        if parked:
            kill_process_tree(proc, grace_s=0.5)
            proc.communicate()
            raise StudioParked()
        try:
            out, err = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            kill_process_tree(proc, grace_s=0.5)
            proc.communicate()
            raise RuntimeError(f"t3 {' '.join(args[:2])} timed out after {int(timeout_s)}s")
        finally:
            with self._lock:
                self._clients.discard(proc)
        with self._lock:
            if self._parked:
                raise StudioParked()
        return proc.returncode, out, err

    # -- thread -> workspace map (a tweak restarts the server for its workspace) --

    def _remember_thread(self, thread_id, workspace_dir):
        if not thread_id or not workspace_dir:
            return
        with self._lock:
            data = self._load_threads()
            data[str(thread_id)] = os.path.abspath(workspace_dir)
            os.makedirs(os.path.dirname(self.threads_path), mode=0o700, exist_ok=True)
            _write_json_atomic(self.threads_path, data)

    def _load_threads(self):
        try:
            with open(self.threads_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def workspace_for_thread(self, thread_id):
        return self._load_threads().get(str(thread_id))

    # -- T3 operations ---------------------------------------------------------

    def add_project(self, workspace_dir, title, *, env=None):
        self.ensure_started(env=env, workspace_dir=workspace_dir)
        rc, out, err = self._run_cli(
            ["project", "add", "--base-dir", self.base_dir, "--title", title, workspace_dir],
            env=env, timeout_s=30.0,
        )
        if rc != 0:
            raise RuntimeError(f"t3 project add failed: {(err or out).strip()}")
        return out.strip()

    def start_thread(self, workspace_dir, prompt, *, title, provider=None, model=None,
                     env=None, wait=True, timeout_s=600.0):
        """Start an agent thread in `workspace_dir` on `provider` (a T3 instance id).

        t3 takes --provider only together with --model, so a provider given
        without a model gets T3's default model for it (T3_DEFAULT_MODELS).
        With neither, T3 uses the project's default.
        """
        self.ensure_started(env=env, workspace_dir=workspace_dir)
        args = ["thread", "start", "--base-dir", self.base_dir, "--title", title, "--json"]
        model = model or (T3_DEFAULT_MODELS.get(provider) if provider else None)
        if provider and model:
            args += ["--provider", provider, "--model", model]
        elif provider:
            raise RuntimeError(f"No model is known for AI provider {provider!r}; pick one in settings.")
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
        thread_id = _check_thread_id(thread_id)
        self._remember_thread(thread_id, workspace_dir)
        reply = data.get("reply") or data.get("summary") or "" if isinstance(data, dict) else out.strip()
        return {"thread_id": str(thread_id), "reply": str(reply), "raw": data}

    def send_thread(self, thread_id, prompt, *, env=None, wait=True, timeout_s=600.0, workspace_dir=None):
        thread_id = _check_thread_id(thread_id)
        self.ensure_started(env=env, workspace_dir=workspace_dir or self.workspace_for_thread(thread_id))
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

    def show_thread(self, thread_id, *, messages=5, env=None, workspace_dir=None):
        thread_id = _check_thread_id(thread_id)
        self.ensure_started(env=env, workspace_dir=workspace_dir or self.workspace_for_thread(thread_id))
        rc, out, err = self._run_cli(
            ["thread", "show", "--base-dir", self.base_dir, "--messages", str(messages), "--json", str(thread_id)],
            env=env, timeout_s=30.0,
        )
        if rc != 0:
            raise RuntimeError(f"t3 thread show failed: {(err or out).strip()}")
        return _parse_json_output(out)


VERIFY_WRAPPER = """#!/bin/sh
# couchmix-verify [workspace]: check a Couchmix game workspace (default: here).
# Written by the Couchmix studio; prints a report and exits 0 when it passes.
PYTHONPATH={console}${{PYTHONPATH:+:$PYTHONPATH}}
PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH PYTHONDONTWRITEBYTECODE
exec python3 -m studio.cli verify "${{1:-$PWD}}"
"""


def write_verify_wrapper(bin_dir, console_dir=CONSOLE_DIR):
    """Write `<bin_dir>/couchmix-verify` (on the agent's PATH inside the jail)."""
    os.makedirs(bin_dir, mode=0o755, exist_ok=True)
    path = os.path.join(bin_dir, "couchmix-verify")
    text = VERIFY_WRAPPER.format(console=shlex.quote(os.path.abspath(console_dir)))
    try:
        with open(path, "r", encoding="utf-8") as f:
            if f.read() == text and os.access(path, os.X_OK):
                return path
    except OSError:
        pass
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, 0o755)
    os.replace(tmp, path)
    return path


def _check_thread_id(thread_id):
    """A thread id t3 can take on argv: no flag look-alikes, no paths, bounded."""
    tid = str(thread_id or "")
    if not _THREAD_ID_RE.match(tid):
        raise RuntimeError(f"T3 gave an unexpected thread id: {tid[:40]!r}")
    return tid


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
