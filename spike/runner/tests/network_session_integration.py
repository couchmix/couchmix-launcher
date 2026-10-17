"""Hermetic full-worker integration test, only for a disposable Linux container.

Run from the repository root with the existing network test image:

    docker run --rm --network none --privileged --init --user 0 \
      -e PYTHONPATH=/repo/spike -e PYTHONDONTWRITEBYTECODE=1 \
      --mount type=bind,src="$PWD",dst=/repo,readonly \
      --entrypoint python3 couchmix-network-backend:check \
      /repo/spike/runner/tests/network_session_integration.py

The root fixture creates a remote namespace and veth pair inside that
container, runs echo servers there, and supplies a local fake upstream DNS.
The actual Jail and NetworkSession run as uid 1000. No internet, host network
configuration, Pi, systemd, GPU, compositor, or compiled game is required.
Requires bwrap, slirp4netns, libnftables, iproute2, seccomp, dnspython and TUN.
"""

import json
import os
from pathlib import Path
import select
import signal
import socket
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading
import time

REMOTE = "93.184.216.34"
HOST = "approved.test"
UNDECLARED = "undeclared.test"
TCP_PORT, UDP_PORT, DENIED_PORT = 38101, 38102, 38103
NETNS = "couchmix-session-test"
VETH = "cmx-test-host"

GAME = r'''#!/usr/bin/python3
import json, os, socket
import dns.message, dns.query, dns.rcode
host, remote = "approved.test", "93.184.216.34"
assert "nameserver 127.0.0.53" in open("/etc/resolv.conf").read()
assert os.getuid() == 1000
addresses = socket.getaddrinfo(host, 38101, socket.AF_INET, socket.SOCK_STREAM)
assert {entry[4][0] for entry in addresses} == {remote}, addresses
tcp = socket.create_connection((host, 38101), 3)
tcp.sendall(b"ordinary TCP")
assert tcp.recv(128) == b"ordinary TCP"
udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
udp.settimeout(3)
udp.connect((host, 38102))
udp.send(b"ordinary UDP")
assert udp.recv(128) == b"ordinary UDP"
# Exercise DNS framing and authorization over both listener transports.
answer = dns.query.tcp(dns.message.make_query(host, "A"), "127.0.0.53", timeout=2)
assert answer.rcode() == dns.rcode.NOERROR
assert [item.address for rr in answer.answer for item in rr] == [remote]
for query in (dns.query.udp, dns.query.tcp):
    answer = query(dns.message.make_query("undeclared.test", "A"), "127.0.0.53", timeout=2)
    assert answer.rcode() == dns.rcode.REFUSED
try:
    socket.getaddrinfo("undeclared.test", 38101, socket.AF_INET, socket.SOCK_STREAM)
except socket.gaierror:
    pass
else:
    raise AssertionError("undeclared name resolved")

def denied(operation):
    try:
        operation()
    except OSError:
        return
    raise AssertionError("forbidden exchange completed")

denied(lambda: socket.create_connection((remote, 38103), .4))
forbidden_udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
forbidden_udp.settimeout(.4)
forbidden_udp.connect((remote, 38103))
def forbidden_exchange():
    forbidden_udp.send(b"forbidden port")
    forbidden_udp.recv(128)
denied(forbidden_exchange)
forbidden_udp.close()
denied(lambda: socket.create_connection(("10.0.2.2", 38101), .4))
print(json.dumps({"event": "connected"}), flush=True)
assert os.read(int(os.environ["COUCHMIX_CONTROL_FD"]), 1) == b"R"
udp.settimeout(.4)
def revoked_udp():
    udp.send(b"revoked UDP")
    udp.recv(128)
denied(revoked_udp)
tcp.settimeout(.4)
try:
    tcp.sendall(b"revoked TCP")
    data = tcp.recv(128)
except OSError:
    pass
else:
    assert data == b"", ("revoked TCP still returned data", data)
dns_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
dns_socket.settimeout(.4)
def revoked_dns():
    dns_socket.sendto(dns.message.make_query(host, "A").to_wire(), ("127.0.0.53", 53))
    dns_socket.recv(4096)
denied(revoked_dns)
for connection in (dns_socket, udp, tcp):
    connection.close()
print(json.dumps({"event": "revoked"}), flush=True)
'''


def run(*args):
    result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        raise AssertionError(f"{args!r} exited {result.returncode}: {result.stderr.decode(errors='replace')}")
    return result


def line(stream, timeout=5):
    if not select.select([stream], [], [], timeout)[0]:
        raise AssertionError("timed out waiting for test process")
    data = stream.readline()
    if not data:
        raise AssertionError("test process exited before reporting readiness")
    return json.loads(data)


def stop(process):
    if process is None:
        return
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
    process.wait(timeout=2)


def processes():
    result = {}
    for path in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = path.read_text().rsplit(")", 1)[1].split()
            result[int(path.parent.name)] = (int(fields[1]), fields[19])
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    return result


def descendants(pid):
    all_processes = processes()
    found = {pid}
    while True:
        children = {child for child, (parent, _) in all_processes.items() if parent in found}
        if children <= found:
            return {child: all_processes[child][1] for child in found if child in all_processes}
        found |= children


def assert_reaped(expected):
    deadline = time.monotonic() + 3
    while True:
        current = processes()
        remaining = [pid for pid, started in expected.items()
                     if pid in current and current[pid][1] == started]
        if not remaining:
            return
        if time.monotonic() >= deadline:
            raise AssertionError(f"network processes were not reaped: {remaining}")
        time.sleep(.05)


def client():
    from runner.jail import Jail
    from runner.manifest import Manifest
    from runner.network import HostSnapshot, NetworkSession, public_ipv4

    assert os.getuid() == 1000, "the session must run without host-root privileges"
    assert public_ipv4(REMOTE, HostSnapshot.read().blocked), "fixture remote is not eligible"
    endpoints = [{"host": HOST, "proto": proto, "port": port}
                 for proto, port in (("tcp", TCP_PORT), ("udp", UDP_PORT))]
    game = session = jail = None
    command_r, command_w = os.pipe()
    with tempfile.TemporaryDirectory(prefix="couchmix-session-") as directory, tempfile.TemporaryFile() as errors:
        root = Path(directory)
        cart, saves = root / "cart", root / "save"
        cart.mkdir()
        saves.mkdir()
        program = cart / "game.py"
        program.write_text(GAME)
        program.chmod(0o755)
        manifest = Manifest({"couchmix": 1, "exec": ["game.py"], "net": {"endpoints": endpoints}})
        try:
            jail = Jail(str(cart), str(saves), manifest, network=True, control_fd=command_r,
                        environ={}, input_dir=None, dri=[])
            jail.shim = None  # The fixture tests networking, without a graphics/audio lifecycle shim.
            argv, fds = jail.build()
            game = subprocess.Popen(argv, pass_fds=fds, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=errors, start_new_session=True)
            jail.close()
            os.close(command_r)
            command_r = None
            pid = jail.read_info(3)
            assert pid is not None, "bubblewrap did not publish namespace identity"
            session = NetworkSession(pid, manifest.endpoints, namespace_ids=jail.namespace_ids,
                                     launch_id="hermetic-test", scope=False).start(timeout=10)
            jail.release_network()
            assert line(game.stdout) == {"event": "connected"}
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                assert session.alive(), session.error
                stats = session.stats()
                if stats.get("dns_refused", 0) >= 2 and stats.get("address_grants") == 2:
                    break
                time.sleep(.05)
            else:
                raise AssertionError(f"worker did not report expected DNS/grant stats: {stats}")
            children = descendants(session.process.pid)
            assert len(children) >= 3, f"worker/backend descendants missing: {children}"
            session.revoke()
            assert session.process.returncode == 0, session.process.returncode
            assert_reaped(children)
            assert game.poll() is None, "revocation unexpectedly killed the game"
            os.write(command_w, b"R")
            assert line(game.stdout) == {"event": "revoked"}
            assert game.wait(timeout=3) == 0
            print("PASS: actual Jail + rootless NetworkSession, managed UDP/TCP DNS, "
                  "ordinary TCP/UDP, name/port denial, live-flow revoke, descendant reap", flush=True)
        except BaseException:
            errors.seek(0)
            diagnostic = errors.read().decode(errors="replace")
            if diagnostic:
                print(diagnostic, file=sys.stderr)
            raise
        finally:
            try:
                if session is not None:
                    session.close()
            finally:
                if game is not None and game.poll() is None:
                    os.killpg(game.pid, signal.SIGKILL)
                    game.wait(timeout=3)
                if jail is not None:
                    jail.release()
                for fd in (command_r, command_w):
                    if fd is not None:
                        os.close(fd)


class TCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class UDPServer(socketserver.ThreadingUDPServer):
    allow_reuse_address = True
    daemon_threads = True


class TCPEcho(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(10)
        try:
            while data := self.request.recv(4096):
                self.request.sendall(data)
        except OSError:
            pass


class UDPEcho(socketserver.BaseRequestHandler):
    def handle(self):
        data, connection = self.request
        connection.sendto(data, self.client_address)


def serve_remote():
    servers = [TCPServer((REMOTE, TCP_PORT), TCPEcho), UDPServer((REMOTE, UDP_PORT), UDPEcho),
               TCPServer((REMOTE, DENIED_PORT), TCPEcho), UDPServer((REMOTE, DENIED_PORT), UDPEcho)]
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    print(json.dumps({"event": "remote-ready"}), flush=True)
    signal.pause()


def fixture():
    import dns.message
    import dns.rdatatype
    import dns.rrset

    if sys.platform != "linux" or os.geteuid() != 0 or not Path("/.dockerenv").exists():
        raise SystemExit("Run only as root inside the disposable --network=none container in the docstring")
    links = json.loads(run("ip", "-j", "link", "show").stdout)
    # Loaded tunnel modules can add inactive fallback links even with Docker's
    # network=none. Reject usable non-loopback links or pre-existing routes.
    if (any(link["ifname"] != "lo" and "UP" in link["flags"] for link in links)
            or json.loads(run("ip", "-j", "route", "show").stdout)
            or json.loads(run("ip", "-j", "-6", "route", "show").stdout)):
        raise SystemExit("Refusing fixture setup: container must start with --network=none")
    queries, servers = [], []
    original_resolv = Path("/etc/resolv.conf").read_bytes()
    remote = test = None
    created = False

    def answer(wire):
        query = dns.message.from_wire(wire)
        response = dns.message.make_response(query)
        for question in query.question:
            queries.append(question.name.to_text(omit_final_dot=True).lower())
            if question.rdtype == dns.rdatatype.A:
                response.answer.append(dns.rrset.from_text(question.name, 60, "IN", "A", REMOTE))
        return response.to_wire()

    class DNSUDP(socketserver.BaseRequestHandler):
        def handle(self):
            data, connection = self.request
            connection.sendto(answer(data), self.client_address)

    class DNSTCP(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.settimeout(2)
            header = self.request.recv(2)
            if len(header) != 2:
                return
            length, = struct.unpack("!H", header)
            data = bytearray()
            while len(data) < length:
                chunk = self.request.recv(length - len(data))
                if not chunk:
                    return
                data.extend(chunk)
            response = answer(bytes(data))
            self.request.sendall(struct.pack("!H", len(response)) + response)

    try:
        run("ip", "link", "set", "lo", "up")
        run("ip", "netns", "add", NETNS)
        created = True
        run("ip", "link", "add", VETH, "type", "veth", "peer", "name", "cmx-test-peer")
        run("ip", "link", "set", "cmx-test-peer", "netns", NETNS)
        run("ip", "addr", "add", "10.200.0.1/30", "dev", VETH)
        run("ip", "link", "set", VETH, "up")
        for args in (("link", "set", "lo", "up"),
                     ("addr", "add", "10.200.0.2/30", "dev", "cmx-test-peer"),
                     ("link", "set", "cmx-test-peer", "up"),
                     ("addr", "add", REMOTE + "/32", "dev", "lo")):
            run("ip", "-n", NETNS, *args)
        run("ip", "route", "add", REMOTE + "/32", "via", "10.200.0.2", "dev", VETH)
        remote = subprocess.Popen(["ip", "netns", "exec", NETNS, sys.executable, __file__, "--remote"],
                                  stdout=subprocess.PIPE)
        assert line(remote.stdout) == {"event": "remote-ready"}
        servers = [UDPServer(("127.0.0.1", 53), DNSUDP), TCPServer(("127.0.0.1", 53), DNSTCP)]
        for server in servers:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        Path("/etc/resolv.conf").write_text("nameserver 127.0.0.1\noptions timeout:1 attempts:1\n")
        test = subprocess.Popen([sys.executable, __file__, "--client"], user=1000, group=1000,
                                extra_groups=[], env={**os.environ, "HOME": "/tmp"})
        assert test.wait(timeout=35) == 0, "full-worker integration failed"
        assert HOST in queries, f"approved name never reached upstream: {queries}"
        assert UNDECLARED not in queries, f"undeclared query escaped the managed resolver: {queries}"
        print("PASS: only approved names reached fake upstream; all traffic stayed inside --network=none", flush=True)
    finally:
        stop(test)
        stop(remote)
        for server in servers:
            server.shutdown()
            server.server_close()
        Path("/etc/resolv.conf").write_bytes(original_resolv)
        if created:
            subprocess.run(["ip", "netns", "del", NETNS], check=False)


if __name__ == "__main__":
    if sys.argv[1:] == ["--client"]:
        client()
    elif sys.argv[1:] == ["--remote"]:
        serve_remote()
    elif not sys.argv[1:]:
        fixture()
    else:
        raise SystemExit("unknown integration test mode")
