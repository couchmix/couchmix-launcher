"""Stream Couchmix release downloads over HTTPS, with a system curl fallback."""
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

from .host import diagnostic


def cache_root():
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "couchmix"


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        if urllib.parse.urlsplit(resolved).scheme.lower() != "https":
            raise urllib.error.URLError(f"refused non-HTTPS redirect to {resolved!r}")
        return super().redirect_request(req, fp, code, msg, headers, resolved)


_REAL_URLOPEN = urllib.request.urlopen
_HTTPS_OPENER = urllib.request.build_opener(_HttpsOnlyRedirectHandler())


def _stderr_tail(errors):
    end = errors.seek(0, os.SEEK_END)
    errors.seek(max(0, end - 8192))
    return diagnostic(errors.read())


@contextmanager
def _command_stream(command, description):
    # A file drains stderr even when a consumer is blocked reading stdout.
    with tempfile.TemporaryFile() as errors:
        try:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors)
        except OSError as error:
            raise OSError(f"{description}: {error}") from error
        with process as child:
            try:
                with child.stdout as stream:
                    yield stream
                code = child.wait()
            except BaseException:
                # __exit__ waits for the child. Stop a stalled curl process
                # before joining it.
                child.kill()
                raise
            if code:
                detail = _stderr_tail(errors)
                raise OSError(f"{description} with exit code {code}\n{detail}".rstrip())


def _system_curl():
    if sys.platform == "win32":
        system_root = os.environ.get("SystemRoot")
        if system_root:
            return str(Path(system_root) / "System32" / "curl.exe")
        return shutil.which("curl.exe") or shutil.which("curl")
    if sys.platform == "darwin" and Path("/usr/bin/curl").is_file():
        return "/usr/bin/curl"
    return shutil.which("curl")


@contextmanager
def _release_stream(url):
    if urllib.parse.urlsplit(url).scheme.lower() != "https":
        raise ValueError(f"release URL must use HTTPS: {url!r}")
    try:
        if urllib.request.urlopen is _REAL_URLOPEN:
            source = _HTTPS_OPENER.open(url, timeout=60)
        else:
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
    with _command_stream(command, "HTTPS download failed (curl)") as stream:
        yield stream
