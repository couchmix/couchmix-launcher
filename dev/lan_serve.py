"""Serve one project over a live paired SSH or local simulator session."""
from contextlib import contextmanager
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


def project_token(directory, state):
    key = hashlib.sha256(os.fsencode(os.path.normcase(os.path.realpath(directory)))).hexdigest()
    publishers = Path(state) / "publishers"
    publishers.mkdir(parents=True, exist_ok=True, mode=0o700)
    dest = publishers / key
    if not dest.exists():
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
def sim_server(target, output, token, port):
    remote = """import sys
sys.path.insert(0, '/home/couch/couchmix-console')
from library.dev_publisher import serve_sim
serve_sim(sys.argv[1], int(sys.argv[2]))
"""
    def send(stream):
        for path in sorted(output.rglob("*")):
            if path.is_file():
                entry = [path.relative_to(output).as_posix(), path.stat().st_size]
                stream.write(json.dumps(entry).encode() + b"\n")
                with path.open("rb") as source:
                    shutil.copyfileobj(source, stream, 1 << 20)
        stream.write(b"null\n")
        stream.flush()

    with _session(target.python(remote, token, str(port)), send) as (line, proc):
        if not line.strip().isdigit() or not 0 < int(line) <= 65535:
            raise ValueError("the simulator could not start the publisher; check its image and port")
        yield f"http://127.0.0.1:{int(line)}/cmx/{token}/catalog.json", proc


@contextmanager
def _session(command, send=None):
    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    done = threading.Event()
    ready = queue.Queue()

    def read():
        ready.put(proc.stdout.readline(64))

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
        if send:
            send(proc.stdin)
        threading.Thread(target=read, daemon=True).start()
        try:
            line = ready.get(timeout=20)
        except queue.Empty:
            raise ValueError("timed out authorizing the local publisher on the selected target") from None
        thread.start()
        yield line, proc
    finally:
        done.set()
        if thread.is_alive():
            thread.join(1)
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        proc.stdout.close()
