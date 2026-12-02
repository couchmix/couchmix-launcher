#!/usr/bin/env python3
"""Verify a locally installed release candidate outside the checkout and save its build receipt."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import zipfile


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
    shim = Path(installed)
    app = shim.with_name("couchmix.pyz") if system == "Windows" else shim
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
        cache = root / "sdk"
        env = dict(os.environ, COUCHMIX_ARTIFACT_DIR=str(kit), COUCHMIX_CACHE_DIR=str(cache))

        def cli(*args, capture=False):
            return subprocess.run([installed, *args], cwd=root, env=env, check=True,
                                  stdout=subprocess.PIPE if capture else None)

        project = root / "native smoke"
        cli("new", str(project))
        for language in ("c", "cpp"):
            if language == "cpp":
                src = project / "src/main.c"
                src.unlink()
                (src.parent / "main.cpp").write_text(
                    "#include <SDL3/SDL.h>\n#include <iostream>\n"
                    "int main() { std::cout << SDL_GetVersion() << std::endl; return 0; }\n", encoding="ascii")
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
        for pin in (sdk, zig):
            if not (cache / pin["sha256"]).is_dir():
                raise RuntimeError(f"the installed CLI did not use the expected verified {host} SDK artifacts")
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
