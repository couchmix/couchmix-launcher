#!/usr/bin/env python3
"""Build the standalone Couchmix CLI with the running Python's standard library."""
import argparse
import io
from pathlib import Path
import zipapp
import zipfile

from kit_source import DEFAULT_REPOSITORY, repository_name

DEV = Path(__file__).resolve().parent


def build(output, version="development", repository=DEFAULT_REPOSITORY, image_pin=None):
    repository = repository_name(repository)
    files = {"__main__.py": DEV / "couchmix-dev",
             "couchmix_qr.py": DEV.parent / "launcher/couchmix_launcher/qr.py"}
    for package, modules in (("runner", ("__init__.py", "manifest.py", "pack.py")),
                             ("library", ("__init__.py", "catalog.py", "dev_publisher.py", "urls.py", "validate.py"))):
        for name in modules:
            files[f"{package}/{name}"] = DEV.parent / "console" / package / name
    for name in ("guest_agent.py", "cli_common.py", "simulator.py", "distribution.py", "terminal_ui.py",
                 "msb_host.py", "lan_serve.py", "viewer_events.py", "watcher.py", "build_tasks.py",
                 "project_files.py"):
        files[name] = DEV / name
    for source in (DEV / "kit").iterdir():
        if source.suffix in (".py", ".json"):
            files["kit/" + source.name] = source
    # couchmix new's starter project, with its prebuilt cart.
    for source in (DEV / "kit/starter").rglob("*"):
        if source.is_file() and "__pycache__" not in source.parts and source.name != ".DS_Store":
            files["kit/" + source.relative_to(DEV / "kit").as_posix()] = source

    contents = {name: path.read_bytes() for name, path in files.items()}
    contents["kit/version.txt"] = version.encode("ascii")
    contents["kit/repository.txt"] = repository.encode("ascii")
    if image_pin:
        contents["kit/dev-console.json"] = image_pin.encode("utf-8")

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
    parser.add_argument("--version", default="development", help="version string embedded in the CLI")
    parser.add_argument("--repository", default=DEFAULT_REPOSITORY, help="GitHub OWNER/REPO for upgrades")
    parser.add_argument("--image-pin", help="release metadata produced by build-release.py")
    args = parser.parse_args()
    build(args.output, args.version, args.repository, args.image_pin)
