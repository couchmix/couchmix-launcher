"""Uninstall a managed Couchmix CLI installation and its local data."""
import ctypes
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile

import cli_common
import msb_host
from . import completion, toolchain

PROFILE_PATH_LINE = 'case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) export PATH="$HOME/.local/bin:$PATH";; esac'
SIM_OWNER_LABEL = "io.couchmix.dev-console"
DEFAULT_VOLUME = "couchmix-dev-state"
MSB_RUNTIME_DIRS = frozenset({"cache", "db", "logs", "sandboxes", "volumes"})
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_TOOLS_DIR_RE = re.compile(r"^tools-[0-9a-f]{20}$")


@dataclass
class UninstallPlan:
    install_dir: Path
    wrapper: Path = None
    cache_dirs: list = field(default_factory=list)
    prune_empty_dirs: list = field(default_factory=list)
    config_dir: Path = None
    state_dirs: list = field(default_factory=list)
    shell_profiles: list = field(default_factory=list)
    fish_path_file: Path = None
    completion_files: list = field(default_factory=list)
    completion_hooks: list = field(default_factory=list)
    windows_path: bool = False
    msb: str = None
    msb_home: Path = None
    sandboxes: list = field(default_factory=list)  # list of (name, status)
    volumes: list = field(default_factory=list)
    images: list = field(default_factory=list)
    remove_msb_home: bool = False
    warnings: list = field(default_factory=list)


@dataclass
class UninstallResult:
    removed_path: bool = False
    warnings: list = field(default_factory=list)


def _is_windows():
    return sys.platform == "win32"


def _same_path(first, second):
    return os.path.normcase(os.path.realpath(str(first))) == os.path.normcase(os.path.realpath(str(second)))


def _is_within(child, parent):
    child_norm = os.path.normcase(os.path.realpath(str(child)))
    parent_norm = os.path.normcase(os.path.realpath(str(parent)))
    try:
        return os.path.commonpath([child_norm, parent_norm]) == parent_norm
    except ValueError:
        return False


def _exists_or_symlink(path):
    return path.exists() or path.is_symlink()


def _safe_custom_dir(path):
    resolved = path.resolve()
    if resolved == resolved.parent:
        return False
    home = Path.home().resolve()
    if _same_path(resolved, home) or _is_within(home, resolved):
        return False
    return True


def _wrapper_target(wrapper):
    try:
        resolved = wrapper.resolve()
    except OSError:
        return None
    if wrapper.is_symlink() and zipfile.is_zipfile(resolved):
        return resolved
    if not resolved.is_file() or zipfile.is_zipfile(resolved):
        return None
    try:
        text = resolved.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("COUCHMIX_APP="):
            try:
                tokens = shlex.split(line)
            except ValueError:
                return None
            if tokens and tokens[0].startswith("COUCHMIX_APP="):
                return Path(tokens[0].split("=", 1)[1]).resolve()
    return None


def _locate_managed_install(app):
    resolved = Path(app).resolve()
    if _is_windows():
        localappdata = os.environ.get("LOCALAPPDATA")
        if not localappdata:
            raise ValueError("LOCALAPPDATA is not set; cannot locate the managed installation")
        install_dir = Path(localappdata) / "couchmix"
        managed = install_dir / "couchmix.pyz"
        if not _same_path(resolved, managed):
            raise ValueError(
                f"{resolved} is a portable copy, not a managed installation. "
                f"Delete it directly, or run the installed couchmix to uninstall it."
            )
        return install_dir, None

    home = Path.home()
    data_home = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share")
    managed = data_home / "couchmix" / "couchmix.pyz"
    wrapper_path = home / ".local/bin/couchmix"
    wrapper_target = _wrapper_target(wrapper_path) if _exists_or_symlink(wrapper_path) else None

    if _same_path(resolved, managed):
        install_dir = managed.parent
    elif (wrapper_target is not None and _same_path(resolved, wrapper_target)
          and resolved.name == "couchmix.pyz" and resolved.parent.name == "couchmix"):
        install_dir = resolved.parent
    else:
        raise ValueError(
            f"{resolved} is a portable copy, not a managed installation. "
            f"Delete it directly, or run the installed couchmix to uninstall it."
        )

    wrapper = wrapper_path if (wrapper_target is not None and _same_path(wrapper_target, resolved)) else None
    return install_dir, wrapper


def _default_cache_root():
    if _is_windows():
        localappdata = os.environ.get("LOCALAPPDATA")
        return Path(localappdata) / "Couchmix" / "Cache" if localappdata else None
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "couchmix"
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "couchmix"


def _pinned_sdk_digests(app):
    digests = set()
    sources = []
    if app.is_file() and zipfile.is_zipfile(app):
        try:
            with zipfile.ZipFile(app) as archive:
                names = set(archive.namelist())
                for name in ("sdk/zig.json", "sdk/sysroot.json"):
                    if name in names:
                        sources.append(json.loads(archive.read(name)))
        except (OSError, ValueError, zipfile.BadZipFile):
            pass
    if not sources:
        for name in ("zig.json", "sysroot.json"):
            try:
                sources.append(toolchain._pin(name))
            except (OSError, ValueError):
                pass
    for data in sources:
        if not isinstance(data, dict):
            continue
        sha = data.get("sha256")
        if isinstance(sha, str) and _SHA256_RE.match(sha):
            digests.add(sha)
        hosts = data.get("hosts")
        if isinstance(hosts, dict):
            for entry in hosts.values():
                if isinstance(entry, dict):
                    host_sha = entry.get("sha256")
                    if isinstance(host_sha, str) and _SHA256_RE.match(host_sha):
                        digests.add(host_sha)
    return digests


def _is_couchmix_sdk_entry(entry, pinned_digests):
    if entry.is_symlink() or not entry.is_dir():
        return False
    name = entry.name
    if _TOOLS_DIR_RE.match(name):
        return (entry / "couchmix-toolchain.cmake").is_file()
    if _SHA256_RE.match(name):
        return (
            name in pinned_digests
            or (entry / "usr/share/couchmix").is_dir()
            or (entry / "zig").is_file()
            or (entry / "zig.exe").is_file()
        )
    return False


def _discover_cache_dirs(app):
    candidates = []
    prune_empty = []
    default_root = _default_cache_root()
    if default_root is not None and _exists_or_symlink(default_root):
        candidates.append(default_root)
    custom_raw = os.environ.get("COUCHMIX_CACHE_DIR", "").strip()
    if custom_raw:
        custom = Path(custom_raw).expanduser()
        if custom.is_dir() and not custom.is_symlink() and not any(_is_within(custom, existing) for existing in candidates):
            pinned = _pinned_sdk_digests(app)
            msb_digests = set(msb_host.BUNDLES.values())
            try:
                entries = sorted(custom.iterdir())
            except OSError:
                entries = []
            for entry in entries:
                if entry.is_symlink() or not entry.is_dir():
                    continue
                if any(_is_within(entry, existing) for existing in candidates):
                    continue
                if _is_couchmix_sdk_entry(entry, pinned):
                    candidates.append(entry)
                elif entry.name == "microsandbox":
                    matched_msb = False
                    try:
                        msb_entries = sorted(entry.iterdir())
                    except OSError:
                        msb_entries = []
                    for child in msb_entries:
                        if child.is_symlink() or not child.is_dir() or not _SHA256_RE.match(child.name):
                            continue
                        if child.name in msb_digests or (child / "msb").is_file() or (child / "msb.exe").is_file():
                            candidates.append(child)
                            matched_msb = True
                    if matched_msb:
                        prune_empty.append(entry)
    return candidates, prune_empty


def _discover_state_dirs():
    base = os.environ.get("XDG_STATE_HOME") or os.environ.get("LOCALAPPDATA") or Path.home() / ".local/state"
    path = Path(base) / "couchmix"
    return [path] if _exists_or_symlink(path) else []


def _profile_has_path_line(path):
    target = PROFILE_PATH_LINE.encode("ascii")
    try:
        raw = path.read_bytes()
    except OSError:
        return False
    return any(line.rstrip(b"\r\n") == target for line in raw.splitlines())


def _discover_unix_shell_paths():
    home = Path.home()
    zdotdir = Path(os.environ.get("ZDOTDIR") or home)
    candidates = [
        zdotdir / ".zshrc",
        home / ".bashrc",
        home / ".bash_profile",
        home / ".bash_login",
        home / ".profile",
    ]
    profiles = []
    seen = set()
    for path in candidates:
        if not path.is_file():
            continue
        real = os.path.realpath(str(path))
        if real in seen:
            continue
        seen.add(real)
        if _profile_has_path_line(path):
            profiles.append(path)

    fish_file = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "fish/conf.d/couchmix-path.fish"
    return profiles, (fish_file if _exists_or_symlink(fish_file) else None)


def _norm_windows_path(value):
    return value.strip().strip('"').replace("/", "\\").rstrip("\\").lower()


def _windows_path_matches(entry, install_dir):
    cleaned = entry.strip().strip('"')
    if not cleaned:
        return False
    expanded = os.path.expandvars(cleaned)
    if os.name == "nt":
        return _same_path(expanded, install_dir)
    return _norm_windows_path(expanded) == _norm_windows_path(str(install_dir))


def _has_windows_user_path(install_dir):
    if not _is_windows():
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ) as key:
            raw, _ = winreg.QueryValueEx(key, "Path")
    except OSError:
        return False
    if not isinstance(raw, str):
        return False
    return any(_windows_path_matches(entry, install_dir) for entry in raw.split(";"))


def _remove_windows_user_path(install_dir):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        try:
            raw, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            return False
        if not isinstance(raw, str):
            return False
        entries = raw.split(";")
        kept = [entry for entry in entries if not _windows_path_matches(entry, install_dir)]
        if len(kept) == len(entries):
            return False
        winreg.SetValueEx(key, "Path", 0, kind, ";".join(kept))
    result = ctypes.c_size_t()
    ctypes.windll.user32.SendMessageTimeoutW(
        0xFFFF, 0x001A, 0, "Environment", 0x0002, 1000, ctypes.byref(result)
    )
    return True


def _pinned_console_images(app):
    refs = set()
    repos = set()
    if app.is_file() and zipfile.is_zipfile(app):
        try:
            with zipfile.ZipFile(app) as archive:
                if "sdk/dev-console.json" in archive.namelist():
                    pin = json.loads(archive.read("sdk/dev-console.json"))
                    ref = pin.get("reference")
                    if isinstance(ref, str) and ref:
                        refs.add(ref)
                        if "@sha256:" in ref:
                            repos.add(ref.partition("@")[0])
        except (OSError, ValueError, zipfile.BadZipFile):
            pass
    override = os.environ.get("COUCHMIX_DEV_IMAGE", "").strip()
    if override:
        refs.add(override)
        if "@sha256:" in override:
            repos.add(override.partition("@")[0])
    return refs, repos


def _run_msb(binary, *args, timeout=30):
    env = dict(os.environ, MSB_BACKEND="local", NO_COLOR="1")
    return subprocess.run(
        [str(binary), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
    )


def _find_msb_for_cleanup(msb_home, cache_dirs=()):
    try:
        found = msb_host.find_msb()
        if found:
            return found
    except RuntimeError:
        pass
    # Virtualization checks (e.g. /dev/kvm) can fail even when local msb state
    # exists on disk; fall back to checking cached or installed msb binaries.
    binary = "msb.exe" if _is_windows() else "msb"
    candidates = []
    search_roots = [toolchain._cache() / "microsandbox"]
    for root in cache_dirs:
        direct = root / binary
        if direct.is_file():
            candidates.append(direct)
        search_roots.append(root / "sdk" / "microsandbox")
        search_roots.append(root / "microsandbox")
    seen_roots = set()
    for cache_msb in search_roots:
        real = os.path.realpath(str(cache_msb))
        if real in seen_roots or not cache_msb.is_dir():
            continue
        seen_roots.add(real)
        try:
            entries = sorted(cache_msb.iterdir())
        except OSError:
            continue
        for entry in entries:
            cand = entry / binary
            if cand.is_file():
                candidates.append(cand)
    candidates.append(msb_home / "bin" / binary)
    on_path = shutil.which(binary)
    if on_path:
        candidates.append(Path(on_path))
    seen_cands = set()
    for cand in candidates:
        if not cand.is_file():
            continue
        real = os.path.realpath(str(cand))
        if real in seen_cands:
            continue
        seen_cands.add(real)
        try:
            res = _run_msb(cand, "--version", timeout=10)
            if res.returncode == 0 and res.stdout.strip().startswith("msb "):
                return str(cand.resolve())
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def _msb_managed_only(msb_binary, msb_home, cache_roots):
    binary = "msb.exe" if _is_windows() else "msb"
    if not any(_is_within(msb_binary, root) for root in cache_roots):
        return False
    if (msb_home / "bin").exists():
        return False
    on_path = shutil.which(binary)
    if on_path and not any(_is_within(on_path, root) for root in cache_roots):
        return False
    return True


def _msb_home_has_only_runtime_dirs(msb_home):
    try:
        entries = list(msb_home.iterdir())
    except OSError:
        return False
    return all(entry.name in MSB_RUNTIME_DIRS for entry in entries)


def _discover_simulator(app, plan):
    msb_home = Path(os.environ.get("MSB_HOME") or Path.home() / ".microsandbox")
    if not msb_home.exists():
        return
    msb = _find_msb_for_cleanup(msb_home, plan.cache_dirs)
    if not msb:
        plan.warnings.append(
            f"Found microsandbox catalog at {msb_home} but no usable msb binary; "
            f"any local simulator VM, volume, or image there will be left untouched."
        )
        return

    plan.msb = msb
    plan.msb_home = msb_home
    try:
        listed = _run_msb(msb, "--local", "list", "--format", "json")
        if listed.returncode != 0:
            detail = (listed.stderr or listed.stdout).strip()
            plan.warnings.append(f"Could not inspect local simulator state ({detail or f'exit {listed.returncode}'}).")
            return
        records = json.loads(listed.stdout or "[]")
        if not isinstance(records, list):
            raise ValueError("unexpected sandbox list")

        candidate_volumes = {DEFAULT_VOLUME}
        env_volume = os.environ.get("COUCHMIX_DEV_VOLUME", "").strip()
        if env_volume:
            candidate_volumes.add(env_volume)
        candidate_images, candidate_repos = _pinned_console_images(app)

        other_sandboxes = 0
        for entry in records:
            name = entry.get("name") if isinstance(entry, dict) else None
            if not name:
                continue
            inspected = _run_msb(msb, "--local", "inspect", "--format", "json", name)
            if inspected.returncode != 0:
                detail = (inspected.stderr or inspected.stdout).strip()
                plan.warnings.append(
                    f"Could not inspect simulator sandbox {name} ({detail or f'exit {inspected.returncode}'})."
                )
                other_sandboxes += 1
                continue
            info = json.loads(inspected.stdout)
            labels = (info.get("config") or {}).get("labels") or {}
            if labels.get(SIM_OWNER_LABEL) == "1":
                status = str(info.get("status") or "").lower()
                plan.sandboxes.append((name, status))
                vol = labels.get(SIM_OWNER_LABEL + ".volume")
                if isinstance(vol, str) and vol:
                    candidate_volumes.add(vol)
                img = labels.get(SIM_OWNER_LABEL + ".image")
                if isinstance(img, str) and img:
                    candidate_images.add(img)
                    if "@sha256:" in img:
                        candidate_repos.add(img.partition("@")[0])
            else:
                other_sandboxes += 1

        vol_list = _run_msb(msb, "--local", "volume", "list", "--quiet")
        other_volumes = 0
        if vol_list.returncode == 0:
            for line in vol_list.stdout.splitlines():
                vol = line.strip()
                if not vol:
                    continue
                if vol in candidate_volumes:
                    plan.volumes.append(vol)
                else:
                    other_volumes += 1
        else:
            detail = (vol_list.stderr or vol_list.stdout).strip()
            plan.warnings.append(f"Could not list simulator volumes ({detail or f'exit {vol_list.returncode}'}).")
            other_volumes = 1

        img_list = _run_msb(msb, "image", "list", "--quiet")
        other_images = 0
        if img_list.returncode == 0:
            for line in img_list.stdout.splitlines():
                img = line.strip()
                if not img:
                    continue
                matched = img in candidate_images or any(
                    img.startswith(repo + "@sha256:") or img.startswith(repo + ":")
                    for repo in candidate_repos
                )
                if matched:
                    plan.images.append(img)
                else:
                    other_images += 1
        else:
            detail = (img_list.stderr or img_list.stdout).strip()
            plan.warnings.append(f"Could not list simulator images ({detail or f'exit {img_list.returncode}'}).")
            other_images = 1

        if other_sandboxes == 0 and other_volumes == 0 and other_images == 0:
            if (_safe_custom_dir(msb_home)
                    and _msb_managed_only(msb, msb_home, plan.cache_dirs)
                    and _msb_home_has_only_runtime_dirs(msb_home)):
                snaps = _run_msb(msb, "--local", "snapshot", "list", "--quiet")
                ctx = _run_msb(msb, "context", "list", "--format", "json")
                if snaps.returncode == 0 and not snaps.stdout.strip() and ctx.returncode == 0:
                    ctx_data = json.loads(ctx.stdout or "{}")
                    if not ctx_data.get("profiles") and ctx_data.get("saved_profile") is None:
                        plan.remove_msb_home = True
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
        plan.warnings.append(f"Could not inspect local simulator state ({error}).")


def plan_uninstall(app):
    """Build a complete plan of everything `couchmix uninstall` will remove."""
    app_path = Path(app).resolve()
    install_dir, wrapper = _locate_managed_install(app_path)
    config = Path(cli_common.state_dir())
    cache_dirs, prune_empty = _discover_cache_dirs(app_path)
    plan = UninstallPlan(
        install_dir=install_dir,
        wrapper=wrapper,
        cache_dirs=cache_dirs,
        prune_empty_dirs=prune_empty,
        config_dir=config if _exists_or_symlink(config) else None,
        state_dirs=_discover_state_dirs(),
    )
    if _is_windows():
        plan.windows_path = _has_windows_user_path(install_dir)
    else:
        plan.shell_profiles, plan.fish_path_file = _discover_unix_shell_paths()
    plan.completion_files, plan.completion_hooks = completion.discover_installed_completions(plan.warnings)
    _discover_simulator(app_path, plan)
    return plan


def format_plan(plan):
    """Format the planned uninstall actions for interactive confirmation."""
    lines = ["This will remove Couchmix and all of its local data:"]
    if plan.wrapper:
        lines.append(f"  CLI:              {plan.wrapper}")
    lines.append(f"  Installation:     {plan.install_dir}")
    for path in plan.cache_dirs:
        lines.append(f"  SDK cache:        {path}")
    if plan.config_dir:
        lines.append(f"  Paired consoles:  {plan.config_dir}")
    for path in plan.state_dirs:
        if not _same_path(path, plan.install_dir):
            lines.append(f"  State:            {path}")
    sim_parts = []
    if plan.sandboxes:
        names = ", ".join(f"{name} ({status})" if status else name for name, status in plan.sandboxes)
        sim_parts.append(f"sandbox {names}" if len(plan.sandboxes) == 1 else f"sandboxes {names}")
    if plan.volumes:
        names = ", ".join(plan.volumes)
        sim_parts.append(f"volume {names}" if len(plan.volumes) == 1 else f"volumes {names}")
    if plan.images:
        count = len(plan.images)
        sim_parts.append("1 cached image" if count == 1 else f"{count} cached images")
    if plan.remove_msb_home and plan.msb_home:
        sim_parts.append(f"catalog {plan.msb_home}")
    if sim_parts:
        lines.append(f"  Simulator:        {', '.join(sim_parts)}")
    path_targets = [str(p) for p in plan.shell_profiles]
    if plan.fish_path_file:
        path_targets.append(str(plan.fish_path_file))
    if path_targets:
        lines.append(f"  Shell PATH:       {', '.join(path_targets)}")
    for path in plan.completion_files:
        lines.append(f"  Shell completion: {path}")
    for path, _ in plan.completion_hooks:
        lines.append(f"  Completion hook:  {path}")
    if plan.windows_path:
        lines.append(f"  User PATH:        remove {plan.install_dir}")
    for warning in plan.warnings:
        lines.append(f"  Note:             {warning}")
    return "\n".join(lines)


def _make_tree_writable(root):
    """Best-effort chmod pass on a directory tree without following symlinks."""
    stack = [Path(root)]
    while stack:
        current = stack.pop()
        if current.is_symlink():
            continue
        try:
            st = os.lstat(current)
        except OSError:
            continue
        if stat.S_ISDIR(st.st_mode):
            try:
                if (st.st_mode & stat.S_IRWXU) != stat.S_IRWXU:
                    os.chmod(current, stat.S_IMODE(st.st_mode) | stat.S_IRWXU)
            except OSError:
                pass
            try:
                with os.scandir(current) as entries:
                    for entry in entries:
                        if not entry.is_symlink():
                            stack.append(Path(entry.path))
            except OSError:
                pass
        else:
            try:
                if not (st.st_mode & stat.S_IWUSR):
                    os.chmod(current, stat.S_IMODE(st.st_mode) | stat.S_IWUSR)
            except OSError:
                pass


def _rmtree(path):
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        path.unlink()
        return
    if not path.exists():
        return
    try:
        shutil.rmtree(path)
    except OSError:
        _make_tree_writable(path)
        shutil.rmtree(path)


def _remove_profile_line(path):
    target = path.resolve()
    raw = target.read_bytes()
    needle = PROFILE_PATH_LINE.encode("ascii")
    out = []
    removed = False
    for line in raw.splitlines(keepends=True):
        if line.rstrip(b"\r\n") == needle:
            removed = True
            if out and out[-1].rstrip(b"\r\n") == b"":
                out.pop()
            continue
        out.append(line)
    if not removed:
        return False
    mode = stat.S_IMODE(target.stat().st_mode)
    with tempfile.NamedTemporaryFile(
        mode="wb", dir=target.parent, prefix="." + target.name + ".", delete=False
    ) as tmp:
        tmp_path = Path(tmp.name)
        tmp.write(b"".join(out))
        tmp.flush()
        os.fsync(tmp.fileno())
    try:
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return True


def _schedule_windows_self_delete(install_dir):
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    executable = str(powershell) if powershell.is_file() else (shutil.which("powershell.exe") or shutil.which("pwsh") or str(powershell))
    script = (
        "$p = [int]$env:COUCHMIX_UNINSTALL_PID; "
        "try { Wait-Process -Id $p -Timeout 30 -ErrorAction SilentlyContinue } catch {}; "
        "Start-Sleep -Milliseconds 300; "
        "$d = $env:COUCHMIX_UNINSTALL_DIR; "
        "for ($i = 0; $i -lt 40; $i++) { "
        "if (!(Test-Path -LiteralPath $d)) { break }; "
        "Remove-Item -LiteralPath $d -Recurse -Force -ErrorAction SilentlyContinue; "
        "if (!(Test-Path -LiteralPath $d)) { break }; "
        "Start-Sleep -Milliseconds 250 "
        "}"
    )
    env = dict(
        os.environ,
        COUCHMIX_UNINSTALL_DIR=str(install_dir),
        COUCHMIX_UNINSTALL_PID=str(os.getpid()),
    )
    flags = (
        getattr(subprocess, "DETACHED_PROCESS", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    )
    subprocess.Popen(
        [executable, "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", script],
        cwd=str(install_dir.parent),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=flags,
    )


def _cleanup_simulator(plan, result):
    if not plan.msb or not (plan.sandboxes or plan.volumes or plan.images or plan.remove_msb_home):
        return
    can_remove_home = plan.remove_msb_home

    for name, status in plan.sandboxes:
        force_remove = False
        if status != "stopped":
            try:
                stopped = _run_msb(plan.msb, "--local", "stop", "-t", "30", name, timeout=40)
                if stopped.returncode != 0:
                    force_remove = True
            except (OSError, subprocess.SubprocessError):
                force_remove = True
        remove_args = ("--local", "remove", "--force", name) if force_remove else ("--local", "remove", name)
        try:
            removed = _run_msb(plan.msb, *remove_args, timeout=60)
            if removed.returncode != 0:
                detail = (removed.stderr or removed.stdout).strip()
                result.warnings.append(f"Could not remove simulator sandbox {name}: {detail or f'exit {removed.returncode}'}")
                can_remove_home = False
        except (OSError, subprocess.SubprocessError) as error:
            result.warnings.append(f"Could not remove simulator sandbox {name}: {error}")
            can_remove_home = False

    for vol in plan.volumes:
        try:
            removed = _run_msb(plan.msb, "--local", "volume", "remove", vol, timeout=60)
            if removed.returncode != 0:
                detail = (removed.stderr or removed.stdout).strip()
                result.warnings.append(f"Could not remove simulator volume {vol}: {detail or f'exit {removed.returncode}'}")
                can_remove_home = False
        except (OSError, subprocess.SubprocessError) as error:
            result.warnings.append(f"Could not remove simulator volume {vol}: {error}")
            can_remove_home = False

    for img in plan.images:
        try:
            removed = _run_msb(plan.msb, "image", "remove", img, timeout=60)
            if removed.returncode != 0:
                detail = (removed.stderr or removed.stdout).strip()
                result.warnings.append(f"Could not remove simulator image {img}: {detail or f'exit {removed.returncode}'}")
                can_remove_home = False
        except (OSError, subprocess.SubprocessError) as error:
            result.warnings.append(f"Could not remove simulator image {img}: {error}")
            can_remove_home = False

    if can_remove_home and plan.msb_home and _exists_or_symlink(plan.msb_home):
        try:
            left_sbx = _run_msb(plan.msb, "--local", "list", "--format", "json")
            left_vol = _run_msb(plan.msb, "--local", "volume", "list", "--quiet")
            left_img = _run_msb(plan.msb, "image", "list", "--quiet")
            if (left_sbx.returncode == 0 and json.loads(left_sbx.stdout or "[]") == []
                    and left_vol.returncode == 0 and not left_vol.stdout.strip()
                    and left_img.returncode == 0 and not left_img.stdout.strip()
                    and _msb_home_has_only_runtime_dirs(plan.msb_home)):
                _rmtree(plan.msb_home)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            result.warnings.append(f"Could not remove unused simulator catalog {plan.msb_home}: {error}")


def execute_uninstall(plan):
    """Execute a previously built uninstall plan."""
    result = UninstallResult()

    # 1. Clean up simulator resources while cached msb is still on disk.
    _cleanup_simulator(plan, result)

    # 2. Remove caches, paired console config, and lock/publish state.
    # Never delete install_dir before step 4 (while we are still running from it).
    for cache in plan.cache_dirs:
        if not _same_path(cache, plan.install_dir) and not _is_within(plan.install_dir, cache):
            _rmtree(cache)
    for directory in plan.prune_empty_dirs:
        try:
            directory.rmdir()
        except OSError:
            pass
    if plan.config_dir and not _same_path(plan.config_dir, plan.install_dir) and not _is_within(plan.install_dir, plan.config_dir):
        _rmtree(plan.config_dir)
    for state in plan.state_dirs:
        if _same_path(state, plan.install_dir):
            for subdir in ("build-locks", "publish"):
                _rmtree(state / subdir)
        elif not _is_within(plan.install_dir, state):
            _rmtree(state)

    # 3. Revert shell / User PATH edits made by the installer. Unwritable
    # profile files or registry errors warn rather than stranding the uninstall.
    for path in plan.completion_files:
        try:
            if completion.is_installed_completion(path):
                path.unlink()
        except OSError as error:
            result.warnings.append(f"Could not remove completion file {path}: {error}")
    for profile, hook in plan.completion_hooks:
        try:
            completion.edit_profile_hook(profile, hook, remove=True)
        except (ValueError, OSError) as error:
            result.warnings.append(f"Could not update completion hook in {profile}: {error}")
    if _is_windows():
        if plan.windows_path:
            try:
                result.removed_path = _remove_windows_user_path(plan.install_dir)
            except OSError as error:
                result.warnings.append(f"Could not update User PATH: {error}")
    else:
        if plan.fish_path_file and _exists_or_symlink(plan.fish_path_file):
            try:
                plan.fish_path_file.unlink()
                result.removed_path = True
            except OSError as error:
                result.warnings.append(f"Could not remove Fish PATH file {plan.fish_path_file}: {error}")
        for profile in plan.shell_profiles:
            try:
                if _remove_profile_line(profile):
                    result.removed_path = True
            except OSError as error:
                result.warnings.append(f"Could not update shell profile {profile}: {error}")

    # 4. Remove the CLI installation itself last, and remove the POSIX wrapper
    # only after install_dir is gone so a failure never leaves an unreachable install.
    if _is_windows():
        _schedule_windows_self_delete(plan.install_dir)
    else:
        try:
            _rmtree(plan.install_dir)
        except OSError as error:
            extra = f" along with {plan.wrapper}" if plan.wrapper and _exists_or_symlink(plan.wrapper) else ""
            raise RuntimeError(
                f"Could not finish removing {plan.install_dir}: {error}. "
                f"Remove {plan.install_dir} manually{extra}."
            ) from error
        if plan.wrapper and _exists_or_symlink(plan.wrapper):
            try:
                plan.wrapper.unlink()
            except OSError as error:
                result.warnings.append(
                    f"Removed {plan.install_dir}, but could not remove {plan.wrapper}: {error}. Remove it manually."
                )

    return result
