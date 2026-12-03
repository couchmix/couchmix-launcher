#!/usr/bin/env python3
"""Build the standalone Couchmix CLI with the running Python's standard library."""
import argparse
import io
import json
from pathlib import Path
import zipapp
import zipfile

DEV = Path(__file__).resolve().parent


def build(output, sysroot_pin=None, image_pin=None):
    files = {"__main__.py": DEV / "couchmix-dev",
             "couchmix_qr.py": DEV.parent / "launcher/couchmix_launcher/qr.py"}
    for package, modules in (("runner", ("__init__.py", "manifest.py", "pack.py")),
                             ("library", ("__init__.py", "catalog.py", "dev_publisher.py", "urls.py", "validate.py"))):
        for name in modules:
            files[f"{package}/{name}"] = DEV.parent / "console" / package / name
    for name in ("guest_agent.py", "cli_common.py", "simulator.py", "distribution.py", "terminal_ui.py",
                 "msb_host.py", "lan_serve.py", "viewer_events.py", "watcher.py", "build_tasks.py"):
        files[name] = DEV / name
    for source in (DEV / "templates").rglob("*"):
        if source.is_file() and "__pycache__" not in source.parts:
            files[source.relative_to(DEV).as_posix()] = source
    for source in (DEV / "sdk").iterdir():
        if source.suffix in (".py", ".json", ".zig") and source.name != "build-sysroot.py":
            files["sdk/" + source.name] = source

    contents = {name: path.read_bytes() for name, path in files.items()}
    contents["sdk/kit-version.txt"] = (json.loads(sysroot_pin)["version"] if sysroot_pin else "development").encode("ascii")
    if sysroot_pin:
        contents["sdk/sysroot.json"] = sysroot_pin.encode("utf-8")
    if image_pin:
        contents["sdk/dev-console.json"] = image_pin.encode("utf-8")

    # Fixed ZIP metadata and stored entries make retries independent of the
    # checkout's mtimes, permissions, filesystem order and zlib version.
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, data in sorted(contents.items()):
            entry = zipfile.ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data)
    stream.seek(0)
    zipapp.create_archive(stream, str(output), interpreter="/usr/bin/env python3")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-o", "--output", type=Path, default=Path("couchmix.pyz"))
    parser.add_argument("--sysroot-pin", help="release metadata produced by build-release.py")
    parser.add_argument("--image-pin", help="release metadata produced by build-release.py")
    args = parser.parse_args()
    build(args.output, args.sysroot_pin, args.image_pin)
