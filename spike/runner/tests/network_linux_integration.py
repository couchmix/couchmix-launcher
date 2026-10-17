"""Opt-in, deterministic Linux TAP test; run only in a disposable container.

Before dropping to uid 1000, give that container's network namespace a dummy
interface with 93.184.216.34/32. This simulates a public remote without sending
packets to the internet. No test requires host/root networking changes.

    ip link add testremote type dummy
    ip addr add 93.184.216.34/32 dev testremote
    ip link set testremote up
    setpriv --reuid=1000 --regid=1000 --clear-groups python3 <this file>

Requires bwrap, slirp4netns, libnftables, python3-seccomp and /dev/net/tun.
Set COUCHMIX_NETWORK_TEST_EOF=1 to exercise controller-death lifelines instead
of an explicit close command.
"""

import json
import os
import select
import socket
import subprocess
import threading
import time

from runner.network_linux import NetworkBackend

REMOTE = "93.184.216.34"
TCP_PORT = 38101
UDP_PORT = 38102

GAME = r'''
import os, socket, subprocess, sys
commands = int(sys.argv[1])
remote = "93.184.216.34"
def denied(operation):
    try:
        operation()
    except OSError:
        return
    raise AssertionError("forbidden packet was admitted")
assert not os.path.exists("/dev/net/tun")
denied(lambda: socket.socket(socket.AF_PACKET, socket.SOCK_RAW))
assert subprocess.run(["nft", "add", "table", "inet", "game_bypass"],
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0
dns = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
dns.settimeout(3)
dns.sendto(b"udp dns", ("127.0.0.53", 53))
assert dns.recv(128) == b"dns reply"
dns.close()
dns = socket.create_connection(("127.0.0.53", 53), 3)
dns.sendall(b"tcp dns")
assert dns.recv(128) == b"dns reply"
dns.close()
tcp = socket.create_connection((remote, 38101), 3)
tcp.sendall(b"tcp echo")
assert tcp.recv(128) == b"tcp echo"
udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
udp.settimeout(3)
udp.connect((remote, 38102))
udp.send(b"udp echo")
assert udp.recv(128) == b"udp echo"
print("connected", flush=True)
os.read(commands, 1)
tcp.sendall(b"existing tcp")
assert tcp.recv(128) == b"existing tcp"
udp.send(b"existing udp")
assert udp.recv(128) == b"existing udp"
fresh = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
fresh.settimeout(0.3)
fresh.connect((remote, 38102))
denied(lambda: fresh.send(b"new expired flow"))
denied(lambda: socket.create_connection((remote, 38101), 0.3))
denied(lambda: socket.create_connection((remote, 38103), 0.3))
denied(lambda: socket.create_connection(("10.0.2.2", 38101), 0.3))
print("expiry enforced", flush=True)
os.read(commands, 1)
# The controller refreshed permissions. Existing flows still count against the
# shared cap: these additional 62 sockets fill it without resetting accounting.
flows = []
for _ in range(62):
    extra = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    extra.settimeout(3)
    extra.connect((remote, 38102))
    extra.send(b"flow limit")
    assert extra.recv(128) == b"flow limit"
    flows.append(extra)
overflow = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
overflow.connect((remote, 38102))
denied(lambda: overflow.send(b"65th flow"))
print("flow cap enforced", flush=True)
os.read(commands, 1)
denied(lambda: udp.send(b"revoked existing flow"))
print("revocation enforced", flush=True)
'''


def _line(stream, expected):
    if not select.select([stream], [], [], 5)[0]:
        raise AssertionError("game did not report " + expected)
    actual = stream.readline().decode().strip()
    assert actual == expected, (actual, expected)


def main():
    tcp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    tcp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    tcp.bind((REMOTE, TCP_PORT))
    tcp.listen(4)
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.bind((REMOTE, UDP_PORT))

    def tcp_echo():
        connection, _ = tcp.accept()
        with connection:
            while data := connection.recv(4096):
                connection.sendall(data)

    def udp_echo():
        while True:
            try:
                data, address = udp.recvfrom(4096)
                udp.sendto(data, address)
            except OSError:
                return

    threading.Thread(target=tcp_echo, daemon=True).start()
    threading.Thread(target=udp_echo, daemon=True).start()
    info_r, info_w = os.pipe()
    block_r, block_w = os.pipe()
    command_r, command_w = os.pipe()
    argv = ["bwrap", "--unshare-user", "--unshare-pid", "--unshare-net", "--disable-userns",
            "--assert-userns-disabled", "--die-with-parent", "--cap-drop", "ALL",
            "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin",
            "--symlink", "usr/lib", "/lib", "--proc", "/proc", "--dev", "/dev",
            "--info-fd", str(info_w), "--block-fd", str(block_r), "--",
            "python3", "-c", GAME, str(command_r)]
    game = subprocess.Popen(argv, pass_fds=(info_w, block_r, command_r), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, start_new_session=True)
    for fd in (info_w, block_r, command_r):
        os.close(fd)
    backend = None
    try:
        assert select.select([info_r], [], [], 3)[0], "no bwrap namespace info"
        info = json.loads(os.read(info_r, 65536))
        backend = NetworkBackend(info["child-pid"], namespace_ids=info).start()
        backend.update_endpoints([(REMOTE, "tcp", TCP_PORT, 2), (REMOTE, "udp", UDP_PORT, 2)])
        os.write(block_w, b"1")
        assert select.select([backend.dns_udp], [], [], 3)[0], "no UDP DNS"
        data, address = backend.dns_udp.recvfrom(128)
        assert data == b"udp dns"
        backend.dns_udp.sendto(b"dns reply", address)
        assert select.select([backend.dns_tcp], [], [], 3)[0], "no TCP DNS"
        connection, _ = backend.dns_tcp.accept()
        with connection:
            connection.settimeout(3)
            assert connection.recv(128) == b"tcp dns"
            connection.sendall(b"dns reply")
        _line(game.stdout, "connected")
        time.sleep(2.1)
        os.write(command_w, b"1")
        _line(game.stdout, "expiry enforced")
        backend.update_endpoints([(REMOTE, "tcp", TCP_PORT, 30), (REMOTE, "udp", UDP_PORT, 30)])
        os.write(command_w, b"1")
        _line(game.stdout, "flow cap enforced")
        if os.environ.get("COUCHMIX_NETWORK_TEST_EOF") == "1":
            backend._control.close()
            backend._control = None
            os.close(backend._exit_fd)
            backend._exit_fd = None
            backend._helper.wait(timeout=3)
            backend._transport.wait(timeout=3)
        backend.close()
        assert backend._helper.poll() is not None
        assert backend._transport.poll() is not None
        os.write(command_w, b"1")
        _line(game.stdout, "revocation enforced")
        assert game.wait(timeout=3) == 0, game.stderr.read().decode()
        print("PASS: rootless owner entry, TAP/slirp TCP+UDP, DNS FD handoff, cap64, TTL, deny and revoke")
    finally:
        if backend is not None:
            backend.close()
        if game.poll() is None:
            game.terminate()
            game.wait(timeout=3)
        for fd in (info_r, block_w, command_w):
            os.close(fd)
        tcp.close()
        udp.close()
        errors = game.stderr.read().decode()
        if errors:
            print(errors)


if __name__ == "__main__":
    main()
