"""Fetch the exact release bytes before publishing an extracted SDK into the cache."""
from contextlib import contextmanager
from functools import partial
from importlib import resources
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
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from .host import build_host_helper, diagnostic, macos_helper_target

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
                # __exit__ waits for the child. Stop a stalled curl or decoder
                # before joining it.
                child.kill()
                if isinstance(error, tarfile.ReadError):
                    # A decoder may report a useful error and exit before
                    # tarfile can even read the first member header.
                    child.wait()
                    detail = _stderr_tail(errors)
                    if detail:
                        raise _StreamFailed(f"{description}: {detail}") from error
                raise
            if code:
                detail = _stderr_tail(errors)
                raise _StreamFailed(f"{description} with exit code {code}\n{detail}".rstrip())


class _SystemZstdFailed(RuntimeError):
    """Retry the verified archive with the SDK's decoder in a fresh tree."""


@contextmanager
def _tar_stream(path, name, zig, *, use_system_zstd=True):
    if not name.endswith(".tar.zst"):
        with path.open("rb") as stream:
            yield stream
        return
    try:
        from compression import zstd  # Python 3.14+
    except ImportError:
        pass
    else:
        with zstd.open(path, "rb") as stream:
            yield stream
        return

    zstd_program = shutil.which("zstd") if use_system_zstd else None
    if zstd_program or zig is None:
        decoder = [zstd_program or "zstd", "-qd", "-c"]
    else:
        # Python 3.9+ including the Windows embeddable distribution. The
        # already-installed Zig SDK contains the decoder for every host.
        helper = path.parent / ("unzstd.exe" if os.name == "nt" else "unzstd")
        source = path.parent / "unzstd.zig"
        source.write_bytes(resources.files(__package__).joinpath("unzstd.zig").read_bytes())
        build_host_helper("unzstd", [zig, "build-exe", *macos_helper_target(), "-O", "ReleaseSafe",
                                     "-fstrip", "-femit-bin=" + str(helper), source], path.parent)
        decoder = [helper]
    with path.open("rb") as compressed:
        try:
            with _command_stream(decoder, compressed, "could not decompress Couchmix sysroot") as stream:
                yield stream
                # tarfile stops at the first end marker. Consume the frame trailer
                # before checking the decoder's exit status and publishing the tree.
                while stream.read(65536):
                    pass
        except (_StreamFailed, tarfile.ReadError) as error:
            if zstd_program and zig is not None:
                raise _SystemZstdFailed(str(error)) from error
            raise


def _extract(path, root, name, strip, zig=None, tick=None, *, use_system_zstd=True):
    # Give an interrupted parallel bootstrap a chance to stop before publishing
    # the cache. Tar and zip each yield one archive member at a time.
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
                    raise ValueError(f"unsupported SDK archive entry: {item.filename}")
                if item.is_dir():
                    dest.mkdir(parents=True, exist_ok=True)
                else:
                    with archive.open(item) as source:
                        _file(dest, source, mode & 0o111)
        return
    with _tar_stream(path, name, zig, use_system_zstd=use_system_zstd) as stream, \
            tarfile.open(fileobj=stream, mode="r|*") as archive:
        for item in entries(archive):
            dest = _destination(root, item.name, strip)
            if item.isdir():
                dest.mkdir(parents=True, exist_ok=True)
            elif item.isfile():
                with archive.extractfile(item) as source:
                    _file(dest, source, item.mode & 0o111)
            else:
                raise ValueError(f"unsupported SDK archive entry: {item.name}")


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


def install(cache, pin, *, strip=None, zig=None, progress=None, label=None, staging=None):
    """Install a verified archive, optionally reporting (detail, bytes read, total bytes).

    Non-transfer phases report None for both counts. The HTTPS response or
    local mirror supplies the total when available.
    """
    url, digest = pin["url"], pin["sha256"]
    if urllib.parse.urlsplit(url).scheme != "https" or not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("invalid release URL or SHA-256 in Couchmix SDK metadata")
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
        try:
            _extract(download, root, name, strip, zig, tick)
        except _SystemZstdFailed:
            # The system decoder may have produced complete members before
            # failing. Only retry from the same verified bytes in an empty tree.
            shutil.rmtree(root)
            root.mkdir()
            _extract(download, root, name, strip, zig, tick, use_system_zstd=False)
        try:
            root.rename(target)
        except OSError:
            # Another process may have published the same complete artifact.
            if not target.is_dir():
                raise
    return target
