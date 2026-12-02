"""Fetch the exact release bytes before publishing an extracted SDK into the cache."""
from contextlib import contextmanager
import hashlib
from pathlib import Path
import os
import re
import shutil
import ssl
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile

try:
    from ntpath import isreserved as _windows_reserved
except ImportError:  # Python 3.9–3.12
    from pathlib import PureWindowsPath

    def _windows_reserved(part):
        return PureWindowsPath(part).is_reserved() or part.endswith((" ", "."))


def _destination(root, name, strip):
    parts = name.rstrip("/").split("/")
    if (not all(parts) or any(p in (".", "..") for p in parts)
            or "\\" in name or ":" in name or "\0" in name):
        raise ValueError(f"unsafe SDK archive path: {name!r}")
    if os.name == "nt" and any(_windows_reserved(p) for p in parts):
        raise ValueError(f"unsafe Windows SDK archive path: {name!r}")
    if strip is not None and parts.pop(0) != strip:
        raise ValueError(f"unexpected SDK archive prefix: {name!r}")
    return root.joinpath(*parts)


def _file(path, source, executable):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as dest:
        shutil.copyfileobj(source, dest, 1024 * 1024)
    if executable:
        path.chmod(0o755)


def _unframe(src, dst):
    # build-sysroot emits one Zstandard frame of raw 128 KiB blocks. Reading
    # this restricted, interoperable profile needs no zstd binary on Windows.
    if src.read(6) != bytes.fromhex("28 b5 2f fd 00 38"):
        raise ValueError("unsupported couchmix sysroot Zstandard frame")
    while True:
        header = src.read(3)
        if len(header) != 3:
            raise ValueError("truncated sysroot block header")
        value = int.from_bytes(header, "little")
        size = value >> 3
        if value & 6 or size > 128 * 1024:
            raise ValueError("invalid sysroot raw block")
        block = src.read(size)
        if len(block) != size:
            raise ValueError("truncated sysroot raw block")
        dst.write(block)
        if value & 1:
            if src.read(1):
                raise ValueError("trailing data after sysroot frame")
            return


def _extract(path, root, name, strip):
    if name.endswith(".zip"):
        with zipfile.ZipFile(path) as archive:
            for item in archive.infolist():
                dest = _destination(root, item.filename, strip)
                mode = item.external_attr >> 16
                if stat.S_IFMT(mode) not in (0, stat.S_IFDIR, stat.S_IFREG):
                    raise ValueError(f"unsupported SDK archive entry: {item.filename}")
                if item.is_dir():
                    dest.mkdir(parents=True, exist_ok=True)
                else:
                    with archive.open(item) as source:
                        _file(dest, source, mode & 0o111)
        return
    if name.endswith(".tar.zst"):
        tar = path.with_suffix(".tar")
        with path.open("rb") as source, tar.open("xb") as dest:
            _unframe(source, dest)
        path = tar
    with tarfile.open(path, "r|*") as archive:
        for item in archive:
            dest = _destination(root, item.name, strip)
            if item.isdir():
                dest.mkdir(parents=True, exist_ok=True)
            elif item.isfile():
                with archive.extractfile(item) as source:
                    _file(dest, source, item.mode & 0o111)
            else:
                raise ValueError(f"unsupported SDK archive entry: {item.name}")


@contextmanager
def _release_stream(url):
    try:
        source = urllib.request.urlopen(url, timeout=60)
    except urllib.error.URLError as error:
        if sys.platform != "win32" or not isinstance(error.reason, ssl.SSLCertVerificationError):
            raise
    else:
        with source:
            yield source
        return

    # Fresh Windows installations fetch some trusted roots on demand through
    # Schannel. Embedded Python's OpenSSL may not have those roots yet.
    curl = Path(os.environ["SystemRoot"]) / "System32" / "curl.exe"
    command = [str(curl), "-q", "--fail", "--silent", "--show-error", "--location",
               "--proto", "=https", "--proto-redir", "=https", "--connect-timeout", "60",
               "--speed-limit", "1", "--speed-time", "60", url]
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) as transfer:
        with transfer.stdout as stream:
            yield stream
        if transfer.wait():
            raise OSError(f"Windows HTTPS download failed with curl exit code {transfer.returncode}")


def install(cache, pin, *, strip=None):
    url, digest = pin["url"], pin["sha256"]
    if urllib.parse.urlsplit(url).scheme != "https" or not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("invalid release URL or SHA-256 in Couchmix SDK metadata")
    name = urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]
    target = cache / digest
    if target.is_dir():
        return target
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        download = Path(tmp) / "download"
        root = Path(tmp) / "tree"
        root.mkdir()
        mirror = os.environ.get("COUCHMIX_ARTIFACT_DIR")
        local = Path(mirror) / name if mirror else None
        try:
            source = (local.open("rb") if local and local.is_file()
                      else _release_stream(url))
            with source as stream, download.open("xb") as dest:
                checksum = hashlib.sha256()
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    dest.write(chunk)
                    checksum.update(chunk)
        except OSError as error:
            raise RuntimeError(f"could not fetch {url}: {error}") from error
        if checksum.hexdigest() != digest:
            raise ValueError(f"SHA-256 mismatch for {name}")
        _extract(download, root, name, strip)
        try:
            root.rename(target)
        except OSError:
            # Another process may have published the same complete artifact.
            if not target.is_dir():
                raise
    return target
