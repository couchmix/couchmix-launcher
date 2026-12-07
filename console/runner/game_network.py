"""Hold an unpacked game in bwrap until its private network is configured."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import select
import socket
import tempfile
import threading
import time

from . import network


def bwrap_options(directory, stack):
    """Open the trusted launcher's pipes after Gamescope has set up its display."""
    descriptors = []

    def fd(path, mode):
        handle = os.open(directory / path, mode)
        stack.callback(os.close, handle)
        descriptors.append(handle)
        return handle

    # bwrap keeps the writer too: a supervisor crash cannot open its barrier by EOF.
    args = ["--info-fd", str(fd("info", os.O_WRONLY)), "--block-fd", str(fd("ready", os.O_RDONLY)),
            "--sync-fd", str(fd("ready", os.O_WRONLY))]
    for name, content in (("resolv.conf", f"nameserver {network.DNS}\noptions timeout:1 attempts:2\n"),
                          ("hosts", "127.0.0.1 localhost\n"), ("nsswitch.conf", "hosts: files dns\n")):
        handle = os.memfd_create(name)
        stack.callback(os.close, handle)
        descriptors.append(handle)
        os.write(handle, content.encode())
        os.lseek(handle, 0, os.SEEK_SET)
        args.extend(["--ro-bind-data", str(handle), "/etc/" + name])
    return args, descriptors


class GameNetwork:
    """Own the transport outside the game's scope so Home cannot freeze the firewall watcher."""
    def __init__(self):
        self.resources = ExitStack()
        self.lock = threading.Lock()
        self.released = False
        self.network_session = None
        self.child_pid = self.net_inode = None
        self.info_buffer = b""
        try:
            self.directory = Path(self.resources.enter_context(tempfile.TemporaryDirectory(prefix="couchmix-launch-")))
            for name in ("info", "ready"):
                os.mkfifo(self.directory / name, 0o600)
            self.info = os.open(self.directory / "info", os.O_RDWR | os.O_NONBLOCK)
            self.resources.callback(os.close, self.info)
            self.ready = os.open(self.directory / "ready", os.O_RDWR | os.O_NONBLOCK)
            self.resources.callback(os.close, self.ready)
            stop, notify = socket.socketpair()
            self.stop = self.resources.enter_context(stop)
            self.notify = self.resources.enter_context(notify)
        except BaseException:
            self.resources.close()
            raise

    def read_info(self, timeout=None):
        # Source imports may take time before bwrap starts the actual game. A
        # cancellation interrupts the wait even if no writer ever opened the FIFO.
        deadline = None if timeout is None else time.monotonic() + timeout
        while self.child_pid is None:
            remaining = None if deadline is None else max(0, deadline - time.monotonic())
            ready = select.select([self.stop, self.info], [], [], remaining)[0]
            if self.stop in ready or not ready:
                return None
            self.info_buffer += os.read(self.info, 4096)
            if len(self.info_buffer) > 4096:
                raise ValueError("Invalid bwrap namespace report.")
            try:
                report = json.loads(self.info_buffer)
            except json.JSONDecodeError:
                continue
            if not isinstance(report, dict):
                raise ValueError("Invalid bwrap namespace report.")
            self.child_pid, self.net_inode = report.get("child-pid"), report.get("net-namespace")
            if type(self.child_pid) is not int or self.child_pid <= 0 or type(self.net_inode) is not int:
                raise ValueError("Invalid bwrap namespace identity.")
        return self.child_pid

    def start_network(self, timeout=5):
        pid = self.read_info(timeout)
        with self.lock:
            if self.released:
                raise RuntimeError("this game network session has ended")
            if not pid:
                raise RuntimeError("bwrap did not identify a private network namespace")
            session = self.network_session = network.Session(pid, self.net_inode)
        try:
            session.wait_ready()
            with self.lock:
                if self.released:
                    raise RuntimeError("this game network session has ended")
                os.write(self.ready, b"1")
        except BaseException:
            self.release()
            raise

    def wait_network(self):
        with self.lock:
            session = self.network_session
        if session:
            session.process.wait()
            self.release()

    def release(self):
        # Wake a worker reading the namespace report, or cancel pasta startup.
        with self.lock:
            if self.released:
                return
            self.released = True
            self.notify.shutdown(socket.SHUT_WR)
            session, self.network_session = self.network_session, None
        if session:
            session.close()

    def close(self):
        # Called once the startup worker has returned.
        self.release()
        self.resources.close()
