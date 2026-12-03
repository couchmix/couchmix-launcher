"""Fetch verified release archives into the local Couchmix cache."""
from contextlib import contextmanager
from functools import partial
import hashlib
import os
from pathlib import Path
import re
import shutil
import ssl
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from .host import diagnostic

try:
    from ntpath import isreserved as _windows_reserved
except ImportError:  # Python 3.9–3.12
    from pathlib import PureWindowsPath

    def _windows_reserved(part):
        return PureWindowsPath(part).is_reserved() or part.endswith((" ", "."))


def cache_dir():
    if "COUCHMIX_CACHE_DIR" in os.environ:
        return Path(os.environ["COUCHMIX_CACHE_DIR"]).expanduser().resolve()
    if os.name == "nt":
        base = Path(os.environ["LOCALAPPDATA"]) / "Couchmix" / "Cache"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches" / "couchmix"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "couchmix"
    return base


def _destination(root, name, strip):
    parts = name.rstrip("/").split("/")
    if (not all(parts) or any(p in (".", "..") for p in parts)
            or "\\" in name or ":" in name or "\0" in name):
        raise ValueError(f"unsafe archive path: {name!r}")
    if os.name == "nt" and any(_windows_reserved(p) for p in parts):
        raise ValueError(f"unsafe Windows archive path: {name!r}")
    if strip is not None and parts.pop(0) != strip:
        raise ValueError(f"unexpected archive prefix: {name!r}")
    return root.joinpath(*parts)


def _file(path, source, executable):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as dest:
        shutil.copyfileobj(source, dest, 1024 * 1024)
    if executable:
        path.chmod(0o755)


class _StreamFailed(OSError):
    """The subprocess producing this stream could not run to completion."""


def _stderr_tail(errors):
    end = errors.seek(0, os.SEEK_END)
    errors.seek(max(0, end - 8192))
    return diagnostic(errors.read())


@contextmanager
def _command_stream(command, stdin, description):
    # A file drains stderr even when a consumer is blocked reading stdout.
    with tempfile.TemporaryFile() as errors:
        try:
            process = subprocess.Popen(command, stdin=stdin, stdout=subprocess.PIPE, stderr=errors)
        except OSError as error:
            raise _StreamFailed(f"{description}: {error}") from error
        with process as child:
            try:
                with child.stdout as stream:
                    yield stream
                code = child.wait()
            except BaseException as error:
                # __exit__ waits for the child. Stop a stalled curl process
                # before joining it.
                child.kill()
                if isinstance(error, tarfile.ReadError):
                    child.wait()
                    detail = _stderr_tail(errors)
                    if detail:
                        raise _StreamFailed(f"{description}: {detail}") from error
                raise
            if code:
                detail = _stderr_tail(errors)
                raise _StreamFailed(f"{description} with exit code {code}\n{detail}".rstrip())


def _extract(path, root, name, strip, tick=None):
    # Give an interrupted bootstrap a chance to stop before publishing the
    # cache. Tar and zip each yield one archive member at a time.
    def entries(members):
        next_tick = time.monotonic() + .25
        for member in members:
            if tick is not None and time.monotonic() >= next_tick:
                tick()
                next_tick = time.monotonic() + .25
            yield member

    if name.endswith(".zip"):
        with zipfile.ZipFile(path) as archive:
            for item in entries(archive.infolist()):
                dest = _destination(root, item.filename, strip)
                mode = item.external_attr >> 16
                if stat.S_IFMT(mode) not in (0, stat.S_IFDIR, stat.S_IFREG):
                    raise ValueError(f"unsupported archive entry: {item.filename}")
                if item.is_dir():
                    dest.mkdir(parents=True, exist_ok=True)
                else:
                    with archive.open(item) as source:
                        _file(dest, source, mode & 0o111)
        return
    with tarfile.open(path, mode="r:*") as archive:
        for item in entries(archive):
            dest = _destination(root, item.name, strip)
            if item.isdir():
                dest.mkdir(parents=True, exist_ok=True)
            elif item.isfile():
                with archive.extractfile(item) as source:
                    _file(dest, source, item.mode & 0o111)
            else:
                raise ValueError(f"unsupported archive entry: {item.name}")


def _system_curl():
    if sys.platform == "win32":
        return str(Path(os.environ["SystemRoot"]) / "System32" / "curl.exe")
    if sys.platform == "darwin" and Path("/usr/bin/curl").is_file():
        return "/usr/bin/curl"
    return shutil.which("curl")


@contextmanager
def _release_stream(url):
    try:
        source = urllib.request.urlopen(url, timeout=60)
    except urllib.error.URLError as error:
        if not isinstance(error.reason, ssl.SSLCertVerificationError):
            raise
        curl = _system_curl()
        if not curl:
            raise
    else:
        with source:
            yield source
        return

    # System curl uses the OS trust store (Schannel on Windows, Keychain on
    # macOS, distro CA bundles on Linux) when Python's OpenSSL lacks trusted
    # roots, such as fresh Windows hosts or python.org macOS installers.
    command = [curl, "-q", "--fail", "--silent", "--show-error", "--location",
               "--proto", "=https", "--proto-redir", "=https", "--connect-timeout", "60",
               "--speed-limit", "1", "--speed-time", "60", url]
    with _command_stream(command, subprocess.DEVNULL, "HTTPS download failed (curl)") as stream:
        yield stream


def install(cache, pin, *, strip=None, progress=None, label=None, staging=None):
    """Install a verified archive, optionally reporting (detail, bytes read, total bytes).

    Non-transfer phases report None for both counts. The HTTPS response or
    local mirror supplies the total when available.
    """
    url, digest = pin["url"], pin["sha256"]
    if urllib.parse.urlsplit(url).scheme != "https" or not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("invalid release URL or SHA-256 in Couchmix metadata")
    name = urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]
    label = label or name
    download_detail = f"Downloading {label}"
    target = cache / digest
    if target.is_dir():
        if progress:
            progress(f"Using cached {label}", None, None)
        return target
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=staging or cache) as tmp:
        download = Path(tmp) / "download"
        root = Path(tmp) / "tree"
        root.mkdir()
        mirror = os.environ.get("COUCHMIX_ARTIFACT_DIR")
        local = Path(mirror) / name if mirror else None
        try:
            if progress:
                progress(download_detail, 0, None)
            from_mirror = local and local.is_file()
            source = local.open("rb") if from_mirror else _release_stream(url)
            with source as stream, download.open("xb") as dest:
                checksum = hashlib.sha256()
                received = 0
                if progress:
                    if from_mirror:
                        total = os.fstat(stream.fileno()).st_size
                    else:
                        length = getattr(stream, "headers", {}).get("Content-Length", "")
                        total = int(length) if length.isascii() and length.isdecimal() else None
                    if total is not None:
                        progress(download_detail, 0, total)
                for chunk in iter(lambda: stream.read(64 * 1024), b""):
                    dest.write(chunk)
                    checksum.update(chunk)
                    if progress:
                        received += len(chunk)
                        progress(download_detail, received, total)
        except OSError as error:
            raise RuntimeError(f"could not fetch {url}: {error}") from error
        if checksum.hexdigest() != digest:
            raise ValueError(f"SHA-256 mismatch for {name}")
        tick = partial(progress, f"Extracting {label}", None, None) if progress else None
        if tick:
            tick()
        _extract(download, root, name, strip, tick)
        try:
            root.rename(target)
        except OSError:
            # Another process may have published the same complete artifact.
            if not target.is_dir():
                raise
    return target
