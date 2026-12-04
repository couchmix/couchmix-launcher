"""Uninstall a managed Couchmix CLI installation and its local data."""
import ctypes
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile

import cli_common
from . import completion

PROFILE_PATH_LINE = 'case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) export PATH="$HOME/.local/bin:$PATH";; esac'


@dataclass
class UninstallPlan:
    install_dir: Path
    wrapper: Path = None
    cache_dirs: list = field(default_factory=list)
    config_dir: Path = None
    state_dirs: list = field(default_factory=list)
    shell_profiles: list = field(default_factory=list)
    fish_path_file: Path = None
    completion_files: list = field(default_factory=list)
    completion_hooks: list = field(default_factory=list)
    windows_path: bool = False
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


def _discover_cache_dirs():
    root = _default_cache_root()
    return [root] if root is not None and _exists_or_symlink(root) else []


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
    from ctypes import wintypes
    send = ctypes.windll.user32.SendMessageTimeoutW
    send.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPCWSTR,
        wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t),
    ]
    send.restype = ctypes.c_ssize_t
    result = ctypes.c_size_t()
    send(0xFFFF, 0x001A, 0, "Environment", 0x0002, 1000, ctypes.byref(result))
    return True


def plan_uninstall(app):
    """Build a complete plan of everything `couchmix uninstall` will remove."""
    app_path = Path(app).resolve()
    install_dir, wrapper = _locate_managed_install(app_path)
    config = Path(cli_common.state_dir())
    plan = UninstallPlan(
        install_dir=install_dir,
        wrapper=wrapper,
        cache_dirs=_discover_cache_dirs(),
        config_dir=config if _exists_or_symlink(config) else None,
        state_dirs=_discover_state_dirs(),
    )
    if _is_windows():
        plan.windows_path = _has_windows_user_path(install_dir)
    else:
        plan.shell_profiles, plan.fish_path_file = _discover_unix_shell_paths()
    plan.completion_files, plan.completion_hooks = completion.discover_installed_completions(plan.warnings)
    # Kits up to 0.1.x ran a simulator in microsandbox. Its VMs, volumes and
    # images stay: removing them needs msb, which the kit no longer manages.
    msb_home = Path(os.environ.get("MSB_HOME") or Path.home() / ".microsandbox")
    if msb_home.is_dir():
        plan.warnings.append(
            f"{msb_home} (microsandbox, which the simulator in older kits used) stays. "
            f"Remove it yourself if nothing else uses it."
        )
    return plan


def _has_pending_cards(config_dir):
    cards_file = config_dir / "cards.json"
    if not _exists_or_symlink(cards_file):
        return False
    if cards_file.is_symlink():
        return True
    try:
        data = json.loads(cards_file.read_text(encoding="utf-8"))
        return bool(data.get("cards")) if isinstance(data, dict) else True
    except (OSError, ValueError):
        return True


def format_plan(plan):
    """Format the planned uninstall actions for interactive confirmation."""
    lines = ["This will remove Couchmix and all of its local data:"]
    if plan.wrapper:
        lines.append(f"  CLI:              {plan.wrapper}")
    lines.append(f"  Installation:     {plan.install_dir}")
    for path in plan.cache_dirs:
        lines.append(f"  Cache:            {path}")
    if plan.config_dir:
        lines.append(f"  Paired consoles:  {plan.config_dir}")
        if _has_pending_cards(plan.config_dir):
            lines.append("  Pending cards:    prepared with prepare-card, not yet paired (in the folder above)")
    for path in plan.state_dirs:
        if not _same_path(path, plan.install_dir):
            lines.append(f"  State:            {path}")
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


def execute_uninstall(plan):
    """Execute a previously built uninstall plan."""
    result = UninstallResult()

    # 1. Remove caches, paired console config, and lock/publish state.
    # Never delete install_dir before step 3 (while we are still running from it).
    for cache in plan.cache_dirs:
        if not _same_path(cache, plan.install_dir) and not _is_within(plan.install_dir, cache):
            # An older kit's simulator may still be running from its cached
            # msb, which Windows won't delete. Leave it and say so.
            try:
                _rmtree(cache)
            except OSError as error:
                result.warnings.append(f"Could not remove cache {cache}: {error}")
    if plan.config_dir:
        # Pending cards hold pairing secrets: gone even where the folder
        # itself stays (a link to it, or the install inside it).
        try:
            (plan.config_dir / "cards.json").unlink()
        except (FileNotFoundError, NotADirectoryError):
            pass
    if plan.config_dir and not _same_path(plan.config_dir, plan.install_dir) and not _is_within(plan.install_dir, plan.config_dir):
        _rmtree(plan.config_dir)
    for state in plan.state_dirs:
        if _same_path(state, plan.install_dir):
            for subdir in ("build-locks", "publish"):
                _rmtree(state / subdir)
        elif not _is_within(plan.install_dir, state):
            _rmtree(state)

    # 2. Revert shell / User PATH edits made by the installer. Unwritable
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

    # 3. Remove the CLI installation itself last, and remove the POSIX wrapper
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
