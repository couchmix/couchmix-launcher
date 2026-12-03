#!/usr/bin/env python3
"""Verify a locally installed release candidate outside the checkout and save its build receipt."""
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


def verify_windows_pair_key(installed, root, env):
    config = root / "pair config"
    env = dict(env, XDG_CONFIG_HOME=str(config))
    key = config / "couchmix-dev" / "id_ed25519"
    pub = key.with_suffix(".pub")
    # A bound, non-listening loopback port causes pair to stop after key setup.
    with socket.socket() as guard:
        guard.bind(("127.0.0.1", 0))
        args = [installed, "pair", "--json", "--console", "127.0.0.1", "--port", str(guard.getsockname()[1])]

        def pair():
            result = subprocess.run(args, cwd=root, env=env, capture_output=True, timeout=30)
            if result.returncode != 1 or "couldn't reach" not in json.loads(result.stdout).get("error", ""):
                raise RuntimeError(f"pair failed before the connection check: {result.stdout!r} {result.stderr!r}")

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


def verify_sdl2_cmake(cli, root):
    """Build a real SDL2 CMake consumer with the installed kit's spaced cache."""
    generator = "Ninja" if shutil.which("ninja") else "Unix Makefiles"
    project = root / "SDL2 game"
    cli("new", str(project))
    config = project / "couchmix-dev.json"
    settings = json.loads(config.read_text())
    settings["build"] = f'cmake -S . -B build -G "{generator}" && cmake --build build'
    config.write_text(json.dumps(settings))
    (project / "src/main.c").write_text(
        "#include <SDL.h>\n#include <SDL_image.h>\n#include <SDL_mixer.h>\n"
        "#include <SDL_net.h>\n#include <SDL_ttf.h>\n"
        "int main(void) { SDL_version v; SDL_GetVersion(&v); return v.major + "
        "IMG_Linked_Version()->major + Mix_Linked_Version()->major + "
        "SDLNet_Linked_Version()->major + TTF_Linked_Version()->major; }\n")
    (project / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.21)\nproject(probe C)\n"
        'if(NOT "$ENV{COUCHMIX_SYSROOT}" MATCHES " ")\n'
        '  message(FATAL_ERROR "Expected an SDK path containing spaces")\nendif()\n'
        'set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/cart/bin")\n'
        'configure_file(manifest.json cart/manifest.json COPYONLY)\n'
        'configure_file(cover.png cart/cover.png COPYONLY)\n'
        "add_executable(game src/main.c)\n"
        "foreach(pkg IN ITEMS SDL2 SDL2_image SDL2_mixer SDL2_ttf SDL2_net)\n"
        "  find_package(${pkg} CONFIG REQUIRED)\n"
        "  target_link_libraries(game PRIVATE ${pkg}::${pkg})\n"
        "endforeach()\n")
    cli("-C", str(project), "build")
    report = json.loads(cli("-C", str(project), "check", "--static", "--json", capture=True).stdout)
    expected = {f"lib{lib}-2.0.so.0" for lib in ("SDL2", "SDL2_image", "SDL2_mixer", "SDL2_ttf", "SDL2_net")}
    if not report["ok"] or not expected.issubset(report["static"]["needed"]):
        raise RuntimeError(f"CMake did not link the expected SDL2 libraries: {report}")
    return report["static"]


def verify(kit, arch, carts=None, sdl2_cmake=False):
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
        sdk = json.loads(archive.read("sdk/sysroot.json"))
        zig = json.loads(archive.read("sdk/zig.json"))["hosts"][host]

    receipt = {"system": system, "os_release": platform.release(), "machine": machine, "sdk_host": host,
               "cli_sha256": hashlib.sha256(candidate).hexdigest(), "sysroot_sha256": sdk["sha256"],
               "zig_sha256": zig["sha256"], "builds": {}}
    with tempfile.TemporaryDirectory() as staging:
        root = Path(staging)
        cache = root / "SDK cache"
        env = dict(os.environ, COUCHMIX_ARTIFACT_DIR=str(kit), COUCHMIX_CACHE_DIR=str(cache))

        if system == "Windows":
            import ctypes
            receipt["administrator_group_enabled"] = bool(ctypes.windll.shell32.IsUserAnAdmin())
            receipt["removed_token_privileges"] = drop_windows_file_privileges()
            verify_windows_pair_key(installed, root, env)
            receipt["managed_key_acl"] = "current-user read only"

        def cli(*args, capture=False):
            return subprocess.run([installed, *args], cwd=root, env=env, check=True,
                                  stdout=subprocess.PIPE if capture else None)

        project = root / "native smoke"
        cli("new", str(project))
        for language in ("c", "cpp"):
            if language == "cpp":
                src = project / "src/main.c"
                code = src.read_text(encoding="utf-8")
                entry = "int main(void)\n{"
                if code.count(entry) != 1:
                    raise RuntimeError("could not instrument the starter's main function")
                (src.parent / "main.cpp").write_text(
                    "#include <iostream>\n" + code.replace(entry, entry + "\n    std::cout << SDL_GetVersion() << std::endl;"),
                    encoding="utf-8")
                src.unlink()
            cli("-C", str(project), "build")
            report = json.loads(cli("-C", str(project), "check", "--static", "--json", capture=True).stdout)
            audit = report["static"]
            needed = set(audit["needed"])
            if (report["ok"] is not True or audit["machine"] != 183 or audit["interp"] != "/lib/ld-linux-aarch64.so.1"
                    or not {"libSDL3.so.0", "libc.so.6"} <= needed
                    or needed & {"libstdc++.so.6", "libc++.so.1", "libc++abi.so.1", "libunwind.so.1"}):
                raise RuntimeError(f"{language} violates the Couchmix target contract: {report}")
            program = project / "build/cart" / audit["program"]
            receipt["builds"][language] = dict(audit, executable_sha256=hashlib.sha256(program.read_bytes()).hexdigest())
            if carts is not None:
                cart = carts / language / f"{host}-{language}.cmx"
                cart.parent.mkdir(parents=True, exist_ok=True)
                cli("pack", str(project / "build/cart"), "-o", str(cart))
                receipt["builds"][language]["cart_sha256"] = hashlib.sha256(cart.read_bytes()).hexdigest()
        if sdl2_cmake:
            receipt["sdl2_cmake"] = verify_sdl2_cmake(cli, root)
        for pin in (sdk, zig):
            if not (cache / pin["sha256"]).is_dir():
                raise RuntimeError(f"the installed CLI did not use the expected verified {host} SDK artifacts")
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kit", type=Path, required=True)
    parser.add_argument("--arch", choices=("arm64", "x64"), required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--carts", type=Path, help="keep each packed game, cover and sidecar for board testing")
    parser.add_argument("--sdl2-cmake", action="store_true", help="also verify all SDL2 CMake packages")
    args = parser.parse_args()
    result = json.dumps(verify(args.kit.resolve(), args.arch, args.carts.resolve() if args.carts else None,
                               args.sdl2_cmake), indent=2)
    args.receipt.write_text(result + "\n", encoding="utf-8")
    print(result)
