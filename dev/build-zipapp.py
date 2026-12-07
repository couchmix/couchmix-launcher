#!/usr/bin/env python3
"""Build the standalone Couchmix CLI with the running Python's standard library."""
import argparse
import io
from pathlib import Path
import zipapp
import zipfile

from kit_source import DEFAULT_REPOSITORY, repository_name

DEV = Path(__file__).resolve().parent


def build(output, version="development", repository=DEFAULT_REPOSITORY):
    repository = repository_name(repository)
    files = {"__main__.py": DEV / "couchmix-dev",
             "couchmix_qr.py": DEV.parent / "launcher/couchmix_launcher/qr.py"}
    for name in ("__init__.py", "manifest.py"):
        files[f"runner/{name}"] = DEV.parent / "console/runner" / name
    for name in ("guest_agent.py", "cli_common.py", "terminal_ui.py", "watcher.py", "project_files.py"):
        files[name] = DEV / name
    for source in (DEV / "kit").glob("*.py"):
        files["kit/" + source.name] = source
    for directory, prefix in ((DEV.parent / "console/starter-game", "kit/starter"),
                              (DEV / "kit/templates", "kit/templates")):
        for source in directory.rglob("*"):
            if source.is_file() and "__pycache__" not in source.parts:
                files[f"{prefix}/{source.relative_to(directory).as_posix()}"] = source

    contents = {name: path.read_bytes() for name, path in files.items()}
    contents["kit/version.txt"] = version.encode("ascii")
    contents["kit/repository.txt"] = repository.encode("ascii")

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
    args = parser.parse_args()
    build(args.output, args.version, args.repository)
