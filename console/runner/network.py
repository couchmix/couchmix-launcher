"""Attach a filtered IPv4 TAP to a paused bwrap jail.

Only the short-lived installer joins the game's namespaces. Its network
namespace belongs to the outer bwrap user namespace, not the nested one
the game runs in. pasta attaches to the installer after nftables commits.
A single-threaded reaper outside the game's scope owns pasta until the
game exits, the supervisor closes its pipe, or the route snapshot expires.
"""

import ctypes
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import resource
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time


TAP = "cmx0"
DNS = "10.0.2.3"
FORBIDDEN4 = (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
    "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24",
    "192.88.99.0/24", "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24",
    "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
)
SETUP_TIMEOUT = 5
SCRIPT = os.path.abspath(__file__)
HELPER_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"}
NS_GET_USERNS = 0xB701


def forbidden_networks(interfaces, routes):
    """Host addresses and on-link destinations, including public-numbered LANs."""
    destinations = list(FORBIDDEN4)
    tunnels = set()
    for interface in interfaces:
        kind = interface.get("linkinfo", {}).get("info_kind")
        if "POINTOPOINT" in interface.get("flags", ()) or kind in ("tun", "wireguard"):
            tunnels.add(interface["ifname"])
        for addr in interface.get("addr_info", ()):
            if addr["family"] == "inet":
                destinations.append(addr["local"])
    for route in routes:
        if route.get("type", "unicast") not in ("unicast", "local", "broadcast", "anycast"):
            continue
        dst = None if route["dst"] == "default" else ipaddress.IPv4Network(route["dst"])
        for hop in route.get("nexthops") or [route]:
            gateway = hop.get("gateway") or hop.get("via", {}).get("host")
            if gateway:
                address = ipaddress.ip_address(gateway)
                if address.version == 4:
                    destinations.append(address)
            elif dst and dst.prefixlen and ("dev" in hop or route.get("scope") in ("link", "host")):
                # A VPN can route the Internet as two /1s. On Ethernet, a
                # gateway-less /1 really is on-link and must stay blocked.
                if dst.prefixlen != 1 or hop.get("dev") not in tunnels:
                    destinations.append(dst)
    return tuple(ipaddress.collapse_addresses(ipaddress.IPv4Network(d) for d in destinations))


def snapshot():
    def query(*args):
        output = subprocess.check_output(["ip", "-j", *args], timeout=SETUP_TIMEOUT)
        return json.loads(output)

    # Include unnumbered tunnel devices when identifying split defaults.
    return forbidden_networks(query("-details", "address"), query("-4", "route", "show", "table", "all"))


def nameserver():
    try:
        text = Path("/etc/resolv.conf").read_text(errors="replace")
    except FileNotFoundError:
        return None
    for line in text.splitlines():
        words = line.split()
        if len(words) >= 2 and words[0] == "nameserver":
            try:
                return str(ipaddress.IPv4Address(words[1]))
            except ValueError:
                continue
    return None


def ruleset(forbidden, resolver):
    blocked = ", ".join(map(str, forbidden))
    # Without an IPv4 resolver there is no DNS mapping. Never allow ordinary
    # traffic to the private forwarder address, even if the LAN uses it.
    dns_rule = f"ip daddr {DNS} meta l4proto {{ tcp, udp }} th dport 53 jump outgoing" if resolver else ""
    return f"""table inet couchmix {{
  set forbidden4 {{ type ipv4_addr; flags interval; elements = {{ {blocked} }}; }}
  chain outgoing {{
    ct direction original ct mark 1 ct state {{ new, established }} accept
    ct direction original ct state new jump admit
  }}
  chain admit {{
    ct count over 256 drop
    ct mark set 1 accept
  }}
  chain output {{
    type filter hook output priority filter; policy drop;
    meta nfproto ipv6 drop
    ct state invalid drop
    oifname "lo" ip daddr 127.0.0.0/8 accept
    oifname != "{TAP}" drop
    {dns_rule}
    ip daddr @forbidden4 drop
    meta l4proto {{ tcp, udp }} jump outgoing
  }}
  chain input {{
    type filter hook input priority filter; policy drop;
    meta nfproto ipv6 drop
    ct state invalid drop
    iifname "lo" ip saddr 127.0.0.0/8 accept
    iifname != "{TAP}" drop
    ct direction reply ct state established ct mark 1 meta l4proto {{ tcp, udp }} accept
    ct state related icmp type {{ destination-unreachable, time-exceeded, parameter-problem }} accept
  }}
  chain forward {{ type filter hook forward priority filter; policy drop; }}
}}
"""


def install_rules(rules):
    # exec'ing nft after setns drops the capabilities gained in the owner userns.
    lib = ctypes.CDLL("libnftables.so.1")
    lib.nft_ctx_new.argtypes = [ctypes.c_uint]
    lib.nft_ctx_new.restype = ctypes.c_void_p
    lib.nft_ctx_free.argtypes = [ctypes.c_void_p]
    lib.nft_ctx_buffer_error.argtypes = [ctypes.c_void_p]
    lib.nft_ctx_get_error_buffer.argtypes = [ctypes.c_void_p]
    lib.nft_ctx_get_error_buffer.restype = ctypes.c_char_p
    lib.nft_run_cmd_from_buffer.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    ctx = lib.nft_ctx_new(0)
    if not ctx:
        raise RuntimeError("could not initialize libnftables")
    try:
        lib.nft_ctx_buffer_error(ctx)
        if lib.nft_run_cmd_from_buffer(ctx, rules.encode()):
            msg = lib.nft_ctx_get_error_buffer(ctx) or b"could not install nftables rules"
            raise RuntimeError(msg.decode(errors="replace").strip())
    finally:
        lib.nft_ctx_free(ctx)


def _install(pid, net_inode, rules):
    # Compare with bwrap's own --info-fd before gaining any namespace capabilities.
    netfd = os.open(f"/proc/{pid}/ns/net", os.O_RDONLY)
    if (os.fstat(netfd).st_ino != net_inode or
            os.stat("/proc/self/ns/net").st_ino == net_inode):
        raise RuntimeError("bwrap's private network namespace was lost")
    owner = fcntl.ioctl(netfd, NS_GET_USERNS)
    os.setns(owner, os.CLONE_NEWUSER)
    os.setns(netfd, os.CLONE_NEWNET)
    os.close(owner)
    os.close(netfd)
    install_rules(rules)
    # Without a loopback IPv6 address even a local connect(::1) fails promptly.
    for name in ("all", "default"):
        path = Path(f"/proc/sys/net/ipv6/conf/{name}/disable_ipv6")
        if path.exists():
            path.write_text("1")
    print("ready", flush=True)
    sys.stdin.buffer.read(1)  # Keep the owning userns as pasta's attach target.


def pasta_command(installer_pid, pidfile, resolver, netns):
    dns = ["--dns-forward", DNS, "--dns-host", resolver] if resolver else []
    return ["pasta", "--foreground", "--quiet", "--ipv4-only", "--config-net",
            "--interface", "lo", "--ns-ifname", TAP, "--address", "10.0.2.100",
            # pasta discards fragmented IPv4 from TAP; host sockets handle wire MTU.
            "--netmask", "24", "--gateway", "10.0.2.2", "--mtu", "65520",
            *dns, "--tcp-ports", "none", "--tcp-ns", "none",
            "--udp-ports", "none", "--udp-ns", "none", "--map-host-loopback", "none",
            "--map-guest-addr", "none", "--no-map-gw", "--no-splice",
            "--no-dhcp", "--no-ndp", "--no-dhcpv6", "--no-ra", "--no-icmp",
            "--pid", str(pidfile), "--userns", f"/proc/{installer_pid}/ns/user", "--netns", str(netns)]


def _child_setup(parent):
    # Only used by the single-threaded reaper. The supervisor creates games on
    # transient threads; tying pasta's parent-death signal to those loses it
    # immediately after a successful launch.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, signal.SIGKILL, 0, 0, 0) or os.getppid() != parent:
        os._exit(1)
    for kind, cap in ((resource.RLIMIT_NOFILE, 1024), (resource.RLIMIT_CORE, 0),
                      (resource.RLIMIT_AS, 512 << 20)):
        _, hard = resource.getrlimit(kind)
        limit = cap if hard == resource.RLIM_INFINITY else min(hard, cap)
        resource.setrlimit(kind, (limit, limit))


def _setup_wait(inputs, cancelled, timeout):
    ready = select.select([*inputs, *cancelled], [], [], timeout)[0]
    if any(fd in ready for fd in cancelled):
        raise RuntimeError("game network setup was cancelled")
    return ready


def _ready(stream, timeout, cancelled=()):
    deadline = time.monotonic() + timeout
    reply = b""
    while b"\n" not in reply and len(reply) < 2048:
        if not _setup_wait([stream], cancelled, max(0, deadline - time.monotonic())):
            raise RuntimeError("game network setup timed out")
        chunk = os.read(stream.fileno(), 2048 - len(reply))
        if not chunk:
            break
        reply += chunk
    message = reply.decode(errors="replace").strip()
    if message != "ready":
        raise RuntimeError(message or "game network setup exited before it was ready")


def _wait_pasta(process, pidfile, cancelled):
    deadline = time.monotonic() + SETUP_TIMEOUT
    stderr = process.stderr
    tail = b""
    while True:
        rc = process.poll()
        if time.monotonic() >= deadline:
            break
        if rc is None:
            try:
                if pidfile.read_bytes() == f"{process.pid}\n".encode():
                    return
            except FileNotFoundError:
                pass
        ready = _setup_wait([stderr] if stderr else [], cancelled, .005 if rc is None else 0)
        if stderr in ready:
            chunk = os.read(stderr.fileno(), 16384)
            if chunk:
                tail = (tail + chunk)[-1024:]
                continue
            stderr = None
        if rc is not None:
            break
    reason = "timed out" if rc is None else f"exit {rc}"
    detail = tail.decode(errors="replace").strip()
    raise RuntimeError(f"pasta did not configure the TAP ({reason})" + (f": {detail}" if detail else ""))


def stop(process):
    if process.poll() is None:
        process.kill()
    process.wait()


def _revoke(directory):
    # Remove the watch path atomically before unlinking its entry. A pasta
    # that already watches the directory receives IN_DELETE; one still
    # installing its watch cannot miss the unlink and then start watching.
    revoked = directory / "revoked"
    try:
        (directory / "watch").rename(revoked)
    except FileNotFoundError:
        pass
    (revoked / "game.netns").unlink(missing_ok=True)


def _serve(pid, net_inode, directory):
    parent = os.getpid()
    pidfd = os.pidfd_open(pid)
    cancelled = [sys.stdin, pidfd]
    netns = directory / "watch" / "game.netns"
    with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, socket.NETLINK_ROUTE) as changes:
        # RTMGRP_IPV4_IFADDR | RTMGRP_IPV4_ROUTE. Subscribe before taking the
        # snapshot; shut down the transport if a newly local range wasn't blocked.
        changes.bind((0, 0x10 | 0x40))
        blocked = snapshot()
        resolver = nameserver()
        pasta = None
        configured = False
        try:
            installer = subprocess.Popen(
                [sys.executable, SCRIPT, "--install", str(pid), str(net_inode)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, preexec_fn=lambda: _child_setup(parent))
            try:
                installer.stdin.write(json.dumps(ruleset(blocked, resolver)).encode() + b"\n")
                installer.stdin.flush()
                _ready(installer.stdout, SETUP_TIMEOUT, cancelled)
                # pasta watches this directory for removal, even when AppArmor
                # forbids its parent from signalling it. Keeping the watch on
                # a private directory also avoids pinning a host /proc dirfd.
                netns.symlink_to(f"/proc/{pid}/ns/net")
                pidfile = directory / "pasta.pid"
                pasta = subprocess.Popen(pasta_command(installer.pid, pidfile, resolver, netns),
                                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                         preexec_fn=lambda: _child_setup(parent))
                _wait_pasta(pasta, pidfile, cancelled)
                configured = True
            finally:
                installer.stdin.close()
                installer.stdout.close()
                stop(installer)
            if select.select([pidfd], [], [], 0)[0]:
                raise RuntimeError("game exited during network setup")
            transport_fd = os.pidfd_open(pasta.pid)
            inputs = [*cancelled, transport_fd, changes, pasta.stderr]
            timeout = 0  # process changes queued during setup before allowing the game to run
            while True:
                ready = select.select(inputs, [], [], timeout)[0]
                if not ready:
                    print("ready", flush=True)
                    timeout = None
                if any(fd in ready for fd in (*cancelled, transport_fd)):
                    break
                if pasta.stderr in ready:
                    # Keep stderr drained for the lifetime of the transport.
                    chunk = os.read(pasta.stderr.fileno(), 16384)
                    if chunk:
                        os.write(2, chunk)
                    else:
                        inputs.remove(pasta.stderr)
                if changes in ready:
                    changes.recv(65536)
                    current = snapshot()
                    if any(not any(net.subnet_of(old) for old in blocked) for net in current):
                        break
        finally:
            _revoke(directory)
            if pasta is not None:
                pasta.stderr.close()
                if not configured:
                    try:
                        pasta.kill()
                    except PermissionError:
                        pass  # AppArmor: pasta exits when its watch path goes
                try:
                    pasta.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    stop(pasta)


class Session:
    """The supervisor's handle on a network reaper. Closing stdin revokes access."""

    def __init__(self, pid, net_inode):
        self.directory = tempfile.TemporaryDirectory(prefix="couchmix-net-", ignore_cleanup_errors=True)
        try:
            (Path(self.directory.name) / "watch").mkdir()
            self.process = subprocess.Popen(
                [sys.executable, SCRIPT, "--serve", str(pid), str(net_inode), self.directory.name],
                env=HELPER_ENV, stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True)
        except BaseException:
            self.directory.cleanup()
            raise

    def wait_ready(self):
        # This thread owns stdout even if the game exits during the handshake.
        with self.process.stdout as stream:
            _ready(stream, 2 * SETUP_TIMEOUT + 2)

    def close(self):
        # Revoke even if the reaper has crashed. It may still be creating
        # files during startup; remove the directory only after it exits.
        try:
            try:
                _revoke(Path(self.directory.name))
            finally:
                self.process.stdin.close()
                try:
                    self.process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    stop(self.process)
        finally:
            self.directory.cleanup()


if __name__ == "__main__":
    try:
        mode, raw_pid, inode = sys.argv[1:4]
        if mode == "--serve":
            directory = Path(sys.argv[4])
            try:
                _serve(int(raw_pid), int(inode), directory)
            finally:
                shutil.rmtree(directory, ignore_errors=True)
        elif mode == "--install":
            _install(int(raw_pid), int(inode), json.loads(sys.stdin.buffer.readline()))
        else:
            raise ValueError("unknown network helper")
    except Exception as exc:
        print("game network: " + str(exc).replace("\n", " ")[:1500], flush=True)
        sys.exit(1)
