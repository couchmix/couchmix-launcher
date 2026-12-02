"""Keep a single development publisher authorized on its paired TV while serving."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import queue
import re
import secrets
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
    proc = subprocess.Popen(target.python(remote, url), stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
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
        threading.Thread(target=read, daemon=True).start()
        try:
            line = ready.get(timeout=20)
        except queue.Empty:
            raise ValueError("timed out authorizing the local publisher on the paired console") from None
        if line != b"ready\n":
            raise ValueError("the console could not authorize this publisher; check its software version "
                             "and that --bind matches this SSH connection's LAN address")
        thread.start()
        yield
    finally:
        done.set()
        if thread.is_alive():
            thread.join(1)
        proc.stdin.close()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        proc.stdout.close()
        proc.stderr.close()
