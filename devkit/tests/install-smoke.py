#!/usr/bin/env python3
"""Verify a locally installed release candidate outside the checkout and save its receipt."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
import zipfile

_HERE = Path(__file__).resolve()
for _candidate in (_HERE.parent, _HERE.parents[1]):
    if (_candidate / "kit_source.py").is_file():
        if str(_candidate) not in sys.path:
            sys.path.insert(0, str(_candidate))
        break
from kit_source import installed_app


def drop_windows_file_privileges():
    # Hosted runneradmin can restore arbitrary ACLs. Remove these privileges
    # from this process's primary token and therefore from new CLI children.
    import ctypes
    from ctypes import wintypes

    class Luid(ctypes.Structure):
        _fields_ = [("low", wintypes.DWORD), ("high", wintypes.LONG)]

    class TokenPrivilege(ctypes.Structure):
        _fields_ = [("count", wintypes.DWORD), ("luid", Luid), ("attributes", wintypes.DWORD)]

    api = ctypes.WinDLL("advapi32", use_last_error=True)
    token = wintypes.HANDLE()
    # GetCurrentProcess pseudo-handle, TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY.
    if not api.OpenProcessToken(wintypes.HANDLE(-1), 0x0020 | 0x0008, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    names = ("SeBackupPrivilege", "SeRestorePrivilege")
    try:
        for name in names:
            luid = Luid()
            if not api.LookupPrivilegeValueW(None, ctypes.c_wchar_p(name), ctypes.byref(luid)):
                raise ctypes.WinError(ctypes.get_last_error())
            privilege = TokenPrivilege(1, luid, 0x00000004)  # SE_PRIVILEGE_REMOVED
            if not api.AdjustTokenPrivileges(token, False, ctypes.byref(privilege), 0, None, None):
                raise ctypes.WinError(ctypes.get_last_error())
    finally:
        ctypes.windll.kernel32.CloseHandle(token)
    child = subprocess.check_output(["whoami.exe", "/priv", "/fo", "csv", "/nh"])
    if any(name.encode("ascii") in child for name in names):
        raise RuntimeError("a new child retained backup or restore privilege")
    return list(names)


def verify_windows_pair_key(installed, root):
    config = root / "pair config"
    env = dict(os.environ, XDG_CONFIG_HOME=str(config))
    key = config / "couchmix-dev" / "id_ed25519"
    pub = key.with_suffix(".pub")
    # A bound, non-listening loopback port causes pair to stop after key setup.
    with socket.socket() as guard:
        guard.bind(("127.0.0.1", 0))
        args = [installed, "pair", "--json", "--console", "127.0.0.1", "--port", str(guard.getsockname()[1])]

        def pair():
            result = subprocess.run(args, cwd=root, env=env, capture_output=True, timeout=30)
            if result.returncode != 1 or "couldn't reach" not in json.loads(result.stdout).get("error", ""):
                raise RuntimeError(
                    f"pair failed before the connection check (rc={result.returncode}): "
                    f"{result.stdout!r} {result.stderr!r}"
                )

        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(lambda _: pair(), range(3)))
        identity = key.read_bytes()
        expected = subprocess.check_output(["ssh-keygen", "-y", "-f", key]).split()[:2]
        for missing_public in (False, True):
            subprocess.run(["icacls.exe", key, "/grant", "*S-1-1-0:(R)", "/q"], check=True)
            if missing_public:
                pub.unlink()
            pair()
            if pub.read_bytes().split()[:2] != expected or key.read_bytes() != identity:
                raise RuntimeError("pair changed the managed identity while repairing its ACL")
            # Inspect the resulting access rules independently of icacls.
            check = """
$ErrorActionPreference = 'Stop'
$acl = [System.IO.File]::GetAccessControl($env:COUCHMIX_TEST_PRIVATE_KEY)
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
$rules = @($acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier]))
if (!$acl.AreAccessRulesProtected -or $rules.Count -ne 1 -or $rules[0].IdentityReference -ne $sid -or
    $rules[0].AccessControlType -ne 'Allow' -or [int]$rules[0].FileSystemRights -ne 0x120089) {
    throw "Unexpected pairing key DACL: $($acl.Sddl)"
}
"""
            subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", check],
                           check=True, env=dict(env, COUCHMIX_TEST_PRIVATE_KEY=str(key)))


def verify(kit, arch):
    machine = platform.machine().lower()
    architectures = {"arm64": "aarch64", "aarch64": "aarch64", "x64": "x86_64",
                     "x86_64": "x86_64", "amd64": "x86_64"}
    if architectures.get(machine) != architectures[arch]:
        raise RuntimeError(f"expected {arch} Python, found {machine}")
    system = platform.system()
    host = architectures[arch] + "-" + {"Linux": "linux", "Darwin": "macos", "Windows": "windows"}[system]
    installed = shutil.which("couchmix")
    if not installed:
        raise RuntimeError("installer did not put couchmix on PATH")
    app = installed_app(installed)
    candidate = (kit / "couchmix.pyz").read_bytes()
    if app.read_bytes() != candidate:
        raise RuntimeError(f"{app} differs from the release candidate")
    with zipfile.ZipFile(app) as archive:
        kit_version = archive.read("kit/version.txt").decode("ascii").strip()
        kit_repo = archive.read("kit/repository.txt").decode("ascii").strip()

    receipt = {"system": system, "os_release": platform.release(), "machine": machine, "host": host,
               "cli_sha256": hashlib.sha256(candidate).hexdigest(),
               "kit_version": kit_version, "kit_repository": kit_repo}
    with tempfile.TemporaryDirectory() as staging:
        root = Path(staging)

        if system == "Windows":
            import ctypes
            receipt["administrator_group_enabled"] = bool(ctypes.windll.shell32.IsUserAnAdmin())
            receipt["removed_token_privileges"] = drop_windows_file_privileges()
            verify_windows_pair_key(installed, root)
            receipt["managed_key_acl"] = "current-user read only"

        def cli(*args, capture=False):
            return subprocess.run([installed, *args], cwd=root, check=True,
                                  stdout=subprocess.PIPE if capture else None)

        reported = cli("--version", capture=True).stdout.decode("utf-8", "replace").strip()
        if reported != f"couchmix {kit_version}":
            raise RuntimeError(f"unexpected --version output: {reported!r}")
        cli("flash", "--help", capture=True)

        project = root / "installed game"
        cli("new", str(project))
        report = json.loads(cli("-C", str(project), "check", "--json", capture=True).stdout)
        if not report["ok"] or report["path"] != "bin/game" or report["runtime"] != "native":
            raise RuntimeError(f"Invalid ARM64 starter project: {report}")
        receipt["native_check"] = report
        packed = json.loads(cli("-C", str(project), "pack", "--no-build", "--json", capture=True).stdout)
        archive = Path(packed["path"])
        if (not packed["ok"] or packed["exec"] != ["bin/game"] or archive.name != packed["asset"]
                or not archive.name.endswith("-linux-arm64.tar.gz") or archive.stat().st_size != packed["size"]
                or hashlib.sha256(archive.read_bytes()).hexdigest() != packed["sha256"]):
            raise RuntimeError(f"couchmix pack made an unexpected release archive: {packed}")
        receipt["pack"] = {key: packed[key] for key in ("asset", "size", "sha256", "files", "exec")}
        cli("-C", str(project), "init", "--agents")
        if not (project / "AGENTS.md").is_file():
            raise RuntimeError("couchmix init --agents did not write AGENTS.md")
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kit", type=Path, required=True)
    parser.add_argument("--arch", choices=("arm64", "x64"), required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    result = json.dumps(verify(args.kit.resolve(), args.arch), indent=2)
    args.receipt.write_text(result + "\n", encoding="utf-8")
    print(result)
