"""Serve one project over a live paired SSH session, or to the console itself (the soak)."""
from contextlib import contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading


def _closed_pipe(error):
    # Windows also returns EINVAL when writing/flushing stdin after the child exits.
    return isinstance(error, BrokenPipeError) or (os.name == "nt" and error.errno == errno.EINVAL)


def project_token(directory, state, *, create=True):
    key = hashlib.sha256(os.fsencode(os.path.normcase(os.path.realpath(directory)))).hexdigest()
    publishers = Path(state) / "publishers"
    dest = publishers / key
    if create and not dest.exists():
        publishers.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.NamedTemporaryFile(dir=publishers, delete=False) as f:
            tmp = Path(f.name)
            f.write(secrets.token_hex(16).encode("ascii"))
        try:
            # An existing project keeps its original URL even for concurrent serves.
            try:
                os.link(tmp, dest)
            except FileExistsError:
                pass
        finally:
            tmp.unlink()
    value = dest.read_text(encoding="ascii")
    if not re.fullmatch("[a-f0-9]{32}", value):
        raise ValueError("damaged Couchmix local-publisher key")
    return value


def routed_address(target):
    target.reach()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((target.addr, 22))
        return sock.getsockname()[0]


@contextmanager
def grant(target, url):
    remote = """import os, sys
sys.path.insert(0, os.path.expanduser('~/couchmix-console'))
from library.dev_publisher import hold
hold(sys.argv[1])
"""
    with _session(target.python(remote, url)) as (line, _):
        if line != b"ready\n":
            raise ValueError("the console could not authorize this publisher; check its software version "
                             "and that --bind matches this SSH connection's LAN address")
        yield


@contextmanager
def local_server(target, output, token, port, *, console_dir=None):
    remote = """import errno, os, sys
sys.path.insert(0, sys.argv[3] or os.path.expanduser('~/couchmix-console'))
from library.dev_publisher import serve_local
try:
    serve_local(sys.argv[1], int(sys.argv[2]))
except OSError as exc:
    print("error " + errno.errorcode.get(exc.errno, "unknown"), flush=True)
except (ValueError, EOFError):
    print("error invalid-upload", flush=True)
"""
    def reply(read_line):
        line = read_line()
        if line == b"error EADDRINUSE\n":
            raise ValueError("the local publisher port is already in use; choose another --port")
        if line in (b"error ENOSPC\n", b"error EDQUOT\n"):
            raise ValueError("the console has insufficient space for this project")
        if not line or line.startswith(b"error "):
            raise ValueError("the console could not stage the project; check its software version and free space")
        return line

    def send(stream):
        for path in sorted(output.rglob("*")):
            if path.is_file():
                entry = [path.relative_to(output).as_posix(), path.stat().st_size]
                stream.write(json.dumps(entry).encode() + b"\n")
                with path.open("rb") as source:
                    shutil.copyfileobj(source, stream, 1 << 20)
        stream.write(b"null\n")
        stream.flush()

    def upload(stream, read_line):
        if reply(read_line) != b"upload\n":
            raise ValueError("the console software does not support project uploads with this CLI")
        try:
            send(stream)
        except OSError as exc:
            if not _closed_pipe(exc):
                raise
            reply(read_line)  # a disk failure may close stdin mid-upload
            raise ValueError("the console disconnected while receiving the project") from None
        return reply(read_line)

    with _session(target.python(remote, token, str(port), console_dir or ""), upload) as (line, proc):
        if not line.strip().isdigit() or not 0 < int(line) <= 65535:
            raise ValueError("the console could not start the publisher; check its software version and port")
        yield f"http://127.0.0.1:{int(line)}/cmx/{token}/catalog.json", proc


@contextmanager
def _session(command, handshake=None):
    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    done = threading.Event()
    ready = queue.Queue()
    readers = []

    def read_line():
        reader = threading.Thread(target=lambda: ready.put(proc.stdout.readline(64)), daemon=True)
        readers.append(reader)
        reader.start()
        try:
            return ready.get(timeout=20)
        except queue.Empty:
            raise ValueError("timed out authorizing the local publisher on the selected target") from None

    def keep_alive():
        while not done.wait(5):
            try:
                proc.stdin.write(b".")
                proc.stdin.flush()
            except OSError:
                print("The console's LAN publisher session disconnected.", file=sys.stderr)
                return

    thread = threading.Thread(target=keep_alive, daemon=True)
    try:
        line = handshake(proc.stdin, read_line) if handshake else read_line()
        thread.start()
        yield line, proc
    finally:
        done.set()
        if thread.is_alive():
            thread.join(1)
        try:
            proc.stdin.close()
        except OSError as exc:
            if not _closed_pipe(exc):
                raise
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        for reader in readers:
            if reader.is_alive():
                reader.join(1)
        proc.stdout.close()
