"""Opt-in rootless Pi smoke test using public internet endpoints.

Claim the Pi before running this test. Copy the runner package to a temporary
directory and run as the console user, with its user systemd manager available::

    PYTHONPATH=/tmp/couchmix-network-check python3 \
      /tmp/couchmix-network-check/runner/tests/network_pi_smoke.py

The default also tests the network worker's separate systemd scope. --no-scope
can isolate namespace/TAP/firewall failures from user-manager configuration.
This test changes no host routes, firewall, resolver, console services or carts.
It needs the networking runtime dependencies already installed on the Pi and
outbound TCP to example.com:80 plus UDP to one.one.one.one:53. Public services
can fail independently; a bounded host UDP DNS preflight distinguishes that
common failure from game networking. The hermetic integration tests cover
address expiry, flow limits, and established TCP revocation deterministically.
"""

import argparse
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import time
import uuid

SPIKE = str(Path(__file__).resolve().parents[2])
if SPIKE not in sys.path:
    sys.path.insert(0, SPIKE)


GAME = r'''#!/usr/bin/python3
import json, os, socket
from pathlib import Path
import dns.message, dns.query, dns.rcode, dns.rdatatype

assert os.getuid() != 0, "game must run without host-root privileges"
assert "nameserver 127.0.0.53" in Path("/etc/resolv.conf").read_text()

def denied(operation):
    try:
        value = operation()
    except OSError:
        return
    if isinstance(value, socket.socket):
        value.close()
    raise AssertionError("forbidden network operation completed")

addresses = sorted({entry[4][0] for entry in socket.getaddrinfo(
    "example.com", 80, socket.AF_INET, socket.SOCK_STREAM)})
assert addresses, "managed DNS returned no IPv4 addresses"
http = socket.create_connection(("example.com", 80), 4)
with http:
    http.settimeout(4)
    http.sendall(b"HEAD / HTTP/1.1\r\nHost: example.com\r\nConnection: close\r\n\r\n")
    header = bytearray()
    while b"\r\n\r\n" not in header:
        data = http.recv(4096)
        assert data, "HTTP server closed before completing its headers"
        header.extend(data)
        assert len(header) <= 65536, "HTTP response headers exceed test limit"
    assert header.startswith(b"HTTP/"), bytes(header[:128])

# A game can connect directly to an address returned for its approved endpoint.
with socket.create_connection((addresses[0], 80), 4):
    pass

dns_addresses = sorted({entry[4][0] for entry in socket.getaddrinfo(
    "one.one.one.one", 53, socket.AF_INET, socket.SOCK_DGRAM)})
assert dns_addresses, "managed DNS returned no UDP endpoint addresses"
udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
udp.settimeout(4)
udp.connect((dns_addresses[0], 53))
question = dns.message.make_query("example.com", "A")
udp.send(question.to_wire())
answer = dns.message.from_wire(udp.recv(4096))
assert answer.id == question.id and answer.rcode() == dns.rcode.NOERROR
assert any(rr.rdtype == dns.rdatatype.A for rr in answer.answer)

for query in (dns.query.udp, dns.query.tcp):
    refused = query(dns.message.make_query("undeclared.test", "A"),
                    "127.0.0.53", timeout=2)
    assert refused.rcode() == dns.rcode.REFUSED
aaaa = dns.query.udp(dns.message.make_query("example.com", "AAAA"),
                     "127.0.0.53", timeout=2)
assert aaaa.rcode() == dns.rcode.NOERROR and not aaaa.answer

denied(lambda: socket.create_connection((addresses[0], 443), .5))
denied(lambda: socket.create_connection(("10.0.2.2", 80), .5))
assert "8.8.8.8" not in dns_addresses, "test's undeclared IP unexpectedly became approved"
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as other:
    other.settimeout(.5)
    def undeclared_address():
        other.sendto(question.to_wire(), ("8.8.8.8", 53))
        other.recv(4096)
    denied(undeclared_address)

for name in ("all", "default"):
    path = Path("/proc/sys/net/ipv6/conf") / name / "disable_ipv6"
    if path.exists():
        assert path.read_text().strip() == "1", str(path)
ipv6_addresses = Path("/proc/net/if_inet6")
if ipv6_addresses.exists():
    assert not ipv6_addresses.read_text().strip(), "game has an IPv6 interface address"

def ipv6_connect(address, port):
    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as connection:
        connection.settimeout(.5)
        connection.connect((address, port, 0, 0))

denied(lambda: ipv6_connect("2606:4700:4700::1111", 53))
# AF_INET6 mapped addresses must still obey the IPv4 destination tuple policy.
denied(lambda: ipv6_connect("::ffff:" + dns_addresses[0], 443))

print(json.dumps({"event": "connected", "tcp_addresses": addresses,
                  "udp_addresses": dns_addresses,
                  "checks": ["managed_dns", "tcp_http", "direct_ip", "udp_dns",
                             "undeclared_name", "undeclared_port", "undeclared_ip",
                             "slirp_gateway", "aaaa_nodata", "ipv6_disabled",
                             "native_ipv6_denied", "mapped_ipv4_denied"]}), flush=True)
assert os.read(int(os.environ["COUCHMIX_CONTROL_FD"]), 1) == b"R"

denied(lambda: socket.create_connection((addresses[0], 80), .5))
udp.settimeout(.5)
def revoked_udp():
    query = dns.message.make_query("example.com", "A")
    udp.send(query.to_wire())
    answer = dns.message.from_wire(udp.recv(4096))
    assert answer.id == query.id, "unexpected buffered UDP response"
denied(revoked_udp)
udp.close()
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as resolver:
    resolver.settimeout(.5)
    def revoked_dns():
        resolver.sendto(dns.message.make_query("example.com", "A").to_wire(),
                        ("127.0.0.53", 53))
        resolver.recv(4096)
    denied(revoked_dns)
print(json.dumps({"event": "revoked",
                  "checks": ["new_tcp_denied", "existing_udp_denied", "dns_stopped"]}),
      flush=True)
'''


def emit(**values):
    print(json.dumps(values, separators=(",", ":")), flush=True)


def event(stream, timeout):
    if not select.select([stream], [], [], timeout)[0]:
        raise AssertionError("timed out waiting for game test result")
    value = stream.readline()
    if not value:
        raise AssertionError("game exited before reporting its test result")
    result = json.loads(value)
    if not isinstance(result, dict):
        raise AssertionError("invalid game test result")
    return result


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
    snapshot = processes()
    found = {pid}
    while True:
        children = {child for child, (parent, _) in snapshot.items() if parent in found}
        if children <= found:
            return {child: snapshot[child][1] for child in found if child in snapshot}
        found |= children


def assert_reaped(expected, timeout=3):
    deadline = time.monotonic() + timeout
    while True:
        snapshot = processes()
        remaining = [pid for pid, started in expected.items()
                     if pid in snapshot and snapshot[pid][1] == started]
        if not remaining:
            return
        if time.monotonic() >= deadline:
            raise AssertionError(f"network processes were not reaped: {remaining}")
        time.sleep(.05)


def preflight(scope):
    import dns.message
    import dns.query
    import dns.rcode
    import dns.rdatatype
    import seccomp  # noqa: F401 - required by both rootless sandbox processes

    if sys.platform != "linux" or os.geteuid() == 0:
        raise RuntimeError("run this opt-in Pi test as the unprivileged console user on Linux")
    if not Path("/dev/net/tun").exists():
        raise RuntimeError("TUN is unavailable; install/load the game network runtime first")
    try:
        answer = dns.query.udp(dns.message.make_query("example.com", "A"),
                               "1.1.1.1", timeout=3)
        if (answer.rcode() != dns.rcode.NOERROR
                or not any(rr.rdtype == dns.rdatatype.A for rr in answer.answer)):
            raise RuntimeError("public DNS returned no IPv4 answer")
    except Exception as exc:
        raise RuntimeError("host UDP DNS preflight to 1.1.1.1:53 failed; "
                           "check the Pi's upstream network before testing the sandbox") from exc
    if scope:
        manager = subprocess.run(["systemctl", "--user", "show-environment"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.PIPE, timeout=3)
        if manager.returncode:
            raise RuntimeError("the console user's systemd manager is unavailable; "
                               "set XDG_RUNTIME_DIR/DBUS_SESSION_BUS_ADDRESS or use --no-scope")
    emit(event="preflight", uid=os.getuid(), scope=scope, public_udp_dns=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-scope", action="store_true",
                        help="omit the separate user systemd network scope")
    args = parser.parse_args()
    scope = not args.no_scope
    preflight(scope)

    from runner.jail import Jail
    from runner.manifest import Manifest
    from runner.network import NetworkSession

    manifest = Manifest({"couchmix": 1, "exec": ["network-smoke.py"], "net": {"endpoints": [
        {"host": "example.com", "port": 80, "proto": "tcp"},
        {"host": "one.one.one.one", "port": 53, "proto": "udp"},
    ]}})
    game = session = jail = None
    command_r, command_w = os.pipe()
    with tempfile.TemporaryDirectory(prefix="couchmix-network-pi-") as directory, \
            tempfile.TemporaryFile() as errors:
        root = Path(directory)
        cart, save = root / "cart", root / "save"
        cart.mkdir()
        save.mkdir()
        program = cart / "network-smoke.py"
        program.write_text(GAME)
        program.chmod(0o755)
        try:
            jail = Jail(str(cart), str(save), manifest, network=True, control_fd=command_r,
                        environ={}, input_dir=None, dri=[])
            jail.shim = None
            argv, fds = jail.build()
            game = subprocess.Popen(argv, pass_fds=fds, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=errors, bufsize=0,
                                    start_new_session=True)
            jail.close()
            os.close(command_r)
            command_r = None
            pid = jail.read_info(3)
            if pid is None:
                raise AssertionError("bubblewrap did not publish its namespace identity")
            session = NetworkSession(pid, manifest.endpoints, namespace_ids=jail.namespace_ids,
                                     launch_id="pi-smoke-" + uuid.uuid4().hex[:12],
                                     scope=scope)
            session.start(timeout=12)
            jail.release_network()
            connected = event(game.stdout, 30)
            assert connected.get("event") == "connected", connected
            emit(**connected)
            deadline = time.monotonic() + 3
            stats = {}
            while time.monotonic() < deadline:
                assert session.alive(), session.error
                stats = session.stats()
                if stats.get("dns_refused", 0) >= 2 and stats.get("address_grants", 0) >= 2:
                    break
                time.sleep(.05)
            else:
                raise AssertionError(f"worker did not report DNS/grant statistics: {stats}")
            children = descendants(session.process.pid)
            assert len(children) >= 3, f"worker/backend descendants missing: {children}"
            assert game.poll() is None, "game exited before revocation"
            session.close()
            assert_reaped(children)
            assert game.poll() is None, "revocation unexpectedly killed the game"
            os.write(command_w, b"R")
            revoked = event(game.stdout, 5)
            assert revoked.get("event") == "revoked", revoked
            emit(**revoked)
            assert game.wait(timeout=3) == 0, "game test failed"
            emit(event="PASS", scope=scope, stats=stats,
                 network_processes_reaped=len(children),
                 checks=["actual_jail", "rootless_network", "game_survives_revocation",
                         "descendant_cleanup"] + (["systemd_scope_cleanup"] if scope else []))
        except BaseException:
            errors.seek(0)
            diagnostic = errors.read().decode(errors="replace")
            if diagnostic:
                print(diagnostic, file=sys.stderr, end="" if diagnostic.endswith("\n") else "\n")
            raise
        finally:
            # EOF releases bubblewrap's barrier. Always kill the game first on
            # failure, before releasing any remaining barrier or partial setup.
            try:
                if game is not None and game.poll() is None:
                    try:
                        os.killpg(game.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    game.wait(timeout=3)
            finally:
                try:
                    if session is not None:
                        session.close()
                finally:
                    if jail is not None:
                        jail.release()
                    for fd in (command_r, command_w):
                        if fd is not None:
                            os.close(fd)


if __name__ == "__main__":
    main()
