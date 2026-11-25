"""Linux plumbing for one granted game network (see docs/NETWORK.md).

Only the disposable helper joins namespaces for nftables and DNS sockets;
pasta attaches to the helper's owner user/network namespaces to create and
serve the cmx0 TAP device while retaining host-side sockets and self-sandboxing
with pivot_root and seccomp. The game receives neither host sockets nor
capabilities. The helper uses libnftables in-process: exec after setns would
lose its caps.
"""

import array
import ctypes
import errno
import fcntl
import ipaddress
import json
import math
import os
import resource
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time

DNS_ADDRESS = "127.0.0.53"
TAP_NAME = "cmx0"
TAP_ADDRESS = "10.0.2.100"
TAP_NETMASK = "24"
GATEWAY = "10.0.2.2"
# pasta drops IPv4 fragments coming from TAP (passt tap.c), so MTU 1500 silently
# drops UDP payloads over 1472 bytes. Use pasta's default 65520 MTU on cmx0; the
# host kernel handles wire-MTU fragmentation on pasta's host sockets.
TAP_MTU = 65520
# pasta maps a ~196 MiB static demand-paged .bss on 64-bit Linux (~15-26 MiB
# idle RSS; bounded by MemoryMax=128M when systemd scopes are enabled).
PASTA_RLIMIT_NOFILE = 1024
PASTA_RLIMIT_AS = 512 << 20
PASTA_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C"}
MAX_ENDPOINTS = 1024
MAX_MESSAGE = 65536
MAX_TTL = 60
NS_GET_USERNS = 0xB701
CLONE_NEWUSER = 0x10000000
CLONE_NEWNET = 0x40000000
TABLE = "couchmix"
FORBIDDEN4 = ("0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
              "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24",
              "192.88.99.0/24", "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24",
              "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4")

# Dedicated LAN streaming scope for console-owned LAN streaming runtimes
# (couchmix-moonlight and couchmix-chiaki). Public-internet cart policy above
# remains completely unchanged.
DEFAULT_LAN_STREAM_HTTPS_PORT = 47984
DEFAULT_LAN_STREAM_HTTP_PORT = 47989
LAN_STREAM_TCP_PORTS = (47984, 47989, 48010)
LAN_STREAM_UDP_PORTS = (47998, 47999, 48000, 48010)
CHIAKI_TCP_PORTS = (9295,)
CHIAKI_UDP_PORTS = (987, 9296, 9297, 9302)
LAN_STREAM_FORBIDDEN4 = (
    "0.0.0.0/8",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "224.0.0.0/4",
    "240.0.0.0/4",
)
_LAN_STREAM_FORBIDDEN_NETS = tuple(ipaddress.ip_network(s) for s in LAN_STREAM_FORBIDDEN4)
_LAN_STREAM_FORBIDDEN_HOSTS = frozenset((
    ipaddress.IPv4Address(GATEWAY),
    ipaddress.IPv4Address(TAP_ADDRESS),
))


class NetworkError(RuntimeError):
    """A fail-closed network setup or control failure."""


def _validate_port_tuple(ports, label):
    if not isinstance(ports, (list, tuple)) or not ports or len(ports) > 32:
        raise NetworkError(f"invalid lan_stream {label}: {ports!r}")
    out = set()
    for p in ports:
        if type(p) is not int or not 1 <= p <= 65535:
            raise NetworkError(f"invalid lan_stream {label} port: {p!r}")
        out.add(p)
    return tuple(sorted(out))


def lan_stream_ports(https_port=DEFAULT_LAN_STREAM_HTTPS_PORT, http_port=DEFAULT_LAN_STREAM_HTTP_PORT,
                     *, profile="moonlight", tcp_ports=None, udp_ports=None):
    """Validate and derive TCP and UDP ports for lan_stream.

    For profile="moonlight" (default), (https_port=47984, http_port=47989) yields:
      TCP: (47984, 47989, 48010)
      UDP: (47998, 47999, 48000, 48010)
    For profile="chiaki" (PlayStation Remote Play), yields:
      TCP: (9295,)
      UDP: (987, 9296, 9297, 9302)
    """
    if tcp_ports is not None or udp_ports is not None:
        if tcp_ports is None or udp_ports is None:
            raise NetworkError("lan_stream requires both tcp_ports and udp_ports when overriding")
        return _validate_port_tuple(tcp_ports, "tcp_ports"), _validate_port_tuple(udp_ports, "udp_ports")
    if profile == "chiaki":
        return CHIAKI_TCP_PORTS, CHIAKI_UDP_PORTS
    if profile != "moonlight":
        raise NetworkError(f"unsupported lan_stream profile: {profile!r}")
    if type(https_port) is not int or not 1 <= https_port <= 65535:
        raise NetworkError(f"invalid lan_stream https_port: {https_port!r}")
    if type(http_port) is not int or not 1 <= http_port <= 65535:
        raise NetworkError(f"invalid lan_stream http_port: {http_port!r}")
    if http_port + 21 > 65535:
        raise NetworkError(f"lan_stream http_port derived ports exceed 65535: {http_port}")
    tcp = tuple(sorted({https_port, http_port, http_port + 21}))
    udp = tuple(sorted({http_port + 9, http_port + 10, http_port + 11, http_port + 21}))
    return tcp, udp


def validate_lan_stream_host(host):
    """Validate a single unicast IPv4 target for couchmix-moonlight lan_stream.

    Rejects loopback, unspecified (0.0.0.0/8), link-local (169.254.0.0/16),
    multicast, broadcast/reserved (240.0.0.0/4), pasta gateway (10.0.2.2),
    pasta TAP address (10.0.2.100), IPv6, CIDR, hostnames, and non-canonical
    forms.
    """
    if not isinstance(host, str) or not host:
        raise NetworkError("invalid lan_stream host")
    try:
        ip = ipaddress.IPv4Address(host)
    except (ValueError, TypeError, ipaddress.AddressValueError):
        raise NetworkError("lan_stream host must be a single IPv4 address") from None
    if str(ip) != host:
        raise NetworkError("lan_stream host must be a canonical IPv4 address")
    if ip in _LAN_STREAM_FORBIDDEN_HOSTS or any(ip in net for net in _LAN_STREAM_FORBIDDEN_NETS):
        raise NetworkError(f"forbidden lan_stream host: {host}")
    return str(ip)


def _endpoints(values):
    if not isinstance(values, (list, tuple)) or len(values) > MAX_ENDPOINTS:
        raise NetworkError("too many network address tuples")
    result = {}
    for value in values:
        if not isinstance(value, (list, tuple)) or len(value) != 4:
            raise NetworkError("invalid network address tuple")
        address, proto, port, ttl = value
        try:
            ip = ipaddress.IPv4Address(address)
        except (ValueError, TypeError, ipaddress.AddressValueError):
            raise NetworkError("invalid IPv4 destination") from None
        if not ip.is_global or ip.is_multicast:
            raise NetworkError("non-public network destination")
        if proto not in ("tcp", "udp") or type(port) is not int or not 1 <= port <= 65535:
            raise NetworkError("invalid network transport or port")
        if type(ttl) not in (int, float) or not math.isfinite(ttl) or not 0 < ttl <= MAX_TTL:
            raise NetworkError("invalid network address lifetime")
        # Round down: the kernel must never grant beyond the supplied expiry.
        milliseconds = int(ttl * 1000)
        if milliseconds:
            key = (str(ip), proto, port)
            result[key] = max(result.get(key, 0), milliseconds)
    return [(ip, proto, port, ms) for (ip, proto, port), ms in sorted(result.items())]


def _send(sock, message, fds=()):
    payload = json.dumps(message, separators=(",", ":"), allow_nan=False).encode()
    if len(payload) > MAX_MESSAGE:
        raise NetworkError("network control message too large")
    ancillary = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", fds))] if fds else []
    if sock.sendmsg([payload], ancillary) != len(payload):
        raise NetworkError("short network control message")


def _receive(sock, expected_fds=0):
    data, ancillary, flags, _ = sock.recvmsg(MAX_MESSAGE, socket.CMSG_SPACE(16 * 4),
                                            getattr(socket, "MSG_CMSG_CLOEXEC", 0))
    descriptors = []
    try:
        for level, kind, value in ancillary:
            if level != socket.SOL_SOCKET or kind != socket.SCM_RIGHTS:
                raise NetworkError("unexpected network ancillary data")
            ints = array.array("i")
            ints.frombytes(value[:len(value) - len(value) % ints.itemsize])
            descriptors.extend(ints)
        if flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
            raise NetworkError("truncated network control message")
        if not data:
            raise EOFError("network controller closed")
        value = json.loads(data)
        if not isinstance(value, dict):
            raise NetworkError("invalid network control message")
        if value.get("error"):
            raise NetworkError(str(value["error"])[:512])
        if len(descriptors) != expected_fds:
            raise NetworkError("unexpected network descriptor count")
        for fd in descriptors:
            os.set_inheritable(fd, False)
        return value, descriptors
    except BaseException:
        for fd in descriptors:
            os.close(fd)
        raise


def _stop(process):
    if process is None:
        return
    if process.poll() is None:
        denied = False
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except PermissionError:
            denied = True
        try:
            process.wait(timeout=0.05 if denied else 0.4)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except PermissionError:
                denied = True
        if process.poll() is None:
            try:
                process.wait(timeout=0.05 if denied else 1)
            except subprocess.TimeoutExpired:
                if not denied:
                    raise
    else:
        process.wait(timeout=1)


def _pasta_command(helper_pid, pidfile):
    """Build a locked-down pasta argv targeting the helper's namespaces."""
    if type(helper_pid) is not int or helper_pid <= 0:
        raise ValueError("invalid helper process id")
    if not isinstance(pidfile, str) or not pidfile:
        raise ValueError("invalid pasta pid file path")
    return [
        "pasta",
        "--foreground",
        "--quiet",
        "--ipv4-only",
        "--config-net",
        # Pin loopback as the template interface so pasta never falls back to
        # IPv6 local mode when the host has no non-link-local IPv4 route yet.
        "--interface", "lo",
        "--ns-ifname", TAP_NAME,
        "--address", TAP_ADDRESS,
        "--netmask", TAP_NETMASK,
        "--gateway", GATEWAY,
        "--mtu", str(TAP_MTU),
        "--tcp-ports", "none",
        "--tcp-ns", "none",
        "--udp-ports", "none",
        "--udp-ns", "none",
        "--map-host-loopback", "none",
        "--map-guest-addr", "none",
        "--no-map-gw",
        "--no-splice",
        # Keep no open /proc/<pid>/ns dirfd across pasta's pivot_root().
        "--no-netns-quit",
        "--no-dhcp",
        "--no-ndp",
        "--no-dhcpv6",
        "--no-ra",
        "--no-icmp",
        "--pid", pidfile,
        str(helper_pid),
    ]


def _read_stderr_summary(stderr_path):
    if not stderr_path:
        return ""
    try:
        with open(stderr_path, "rb") as handle:
            raw = handle.read(4096).decode("utf-8", errors="replace")
    except OSError:
        return ""
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if not lines:
        return ""
    return "; ".join(lines[-2:])[:256]


def _wait_for_pidfile(process, pidfile, timeout, *, poll_interval=0.005, stderr_path=None):
    """Wait until pasta writes its PID line (signaling setup complete) or exits."""
    deadline = time.monotonic() + timeout
    while True:
        rc = process.poll()
        if rc is not None:
            detail = _read_stderr_summary(stderr_path)
            if detail:
                raise NetworkError(f"pasta failed to become ready (exit {rc}): {detail}")
            raise NetworkError(f"pasta failed to become ready (exit {rc})")
        try:
            with open(pidfile, "rb") as handle:
                data = handle.read(64)
        except OSError:
            data = b""
        if data.endswith(b"\n") and data.strip().isdigit():
            return int(data.strip())
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            detail = _read_stderr_summary(stderr_path)
            if detail:
                raise NetworkError(f"pasta failed to become ready: {detail}")
            raise NetworkError("pasta failed to become ready")
        time.sleep(min(poll_interval, remaining))


class NetworkBackend:
    """Bounded synchronous backend; call only from the network worker.

    start exposes nonblocking dns_udp/dns_tcp sockets. update_endpoints replaces
    all new-flow permissions atomically and acknowledges only committed rules.
    close is terminal: a revoked backend cannot be enabled again.
    """

    def __init__(self, target_pid, namespace_ids=None, generation=1, setup_timeout=3.0):
        if type(target_pid) is not int or target_pid <= 0:
            raise ValueError("invalid network namespace process")
        if type(generation) is not int or not 1 <= generation <= 0x7FFFFFFF:
            raise ValueError("invalid network generation")
        self.target_pid = target_pid
        self.namespace_ids = namespace_ids
        self.generation = generation
        self.setup_timeout = max(0.1, min(float(setup_timeout), 10.0))
        self.dns_udp = self.dns_tcp = None
        self._control = self._helper = self._transport = None
        self._pidfd = None
        self._closed = False
        self._sequence = 0
        self._error = None

    def start(self):
        if self._closed or self._helper is not None:
            raise NetworkError("network backend already started or closed")
        netfd = ownerfd = child = None
        try:
            self._pidfd = os.pidfd_open(self.target_pid)
            netfd = os.open(f"/proc/{self.target_pid}/ns/net", os.O_RDONLY | os.O_CLOEXEC)
            inode = os.fstat(netfd).st_ino
            if inode == os.stat("/proc/self/ns/net").st_ino:
                raise NetworkError("refusing the host network namespace")
            if self.namespace_ids is not None:
                expected = self.namespace_ids.get("net-namespace")
                if type(expected) is not int or expected != inode:
                    raise NetworkError("network namespace identity changed")
            if select.select([self._pidfd], [], [], 0)[0]:
                raise NetworkError("game namespace process exited")
            ownerfd = fcntl.ioctl(netfd, NS_GET_USERNS)
            self._control, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            self._control.settimeout(self.setup_timeout)
            self._helper = subprocess.Popen(
                [sys.executable, os.path.abspath(__file__), "--helper", str(child.fileno()),
                 str(ownerfd), str(netfd), str(self._pidfd), str(self.generation)],
                pass_fds=(child.fileno(), ownerfd, netfd, self._pidfd),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True)
            child.close()
            child = None
            message, fds = _receive(self._control, 2)
            if message != {"ready": self.generation}:
                for fd in fds:
                    os.close(fd)
                raise NetworkError("invalid network helper readiness")
            udpfd, tcpfd = fds
            self.dns_udp = socket.socket(fileno=udpfd)
            self.dns_tcp = socket.socket(fileno=tcpfd)
            self.dns_udp.setblocking(False)
            self.dns_tcp.setblocking(False)
            if self._helper.poll() is not None:
                raise NetworkError("network helper exited")
            # Attach pasta via the helper's PID: bwrap --disable-userns places
            # target_pid in a nested child userns without CAP_SYS_ADMIN over the
            # netns, whereas the helper sits in the netns's owning userns.
            self._start_transport(self._helper.pid)
            if not self.alive():
                raise NetworkError(self._error or "network helper exited")
            return self
        except BaseException:
            self.close()
            raise
        finally:
            if child is not None:
                child.close()
            for fd in (netfd, ownerfd):
                if fd is not None:
                    os.close(fd)

    def _start_transport(self, helper_pid):
        pid_dir = tempfile.mkdtemp(prefix="couchmix-pasta-")
        pidfile = os.path.join(pid_dir, "pasta.pid")
        stderr_path = os.path.join(pid_dir, "pasta.stderr")
        try:
            argv = _pasta_command(helper_pid, pidfile)
            with open(stderr_path, "wb") as err_file:
                self._transport = subprocess.Popen(
                    [sys.executable, os.path.abspath(__file__), "--transport", str(os.getpid()), *argv],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=err_file, env=dict(PASTA_ENV), start_new_session=True)
            _wait_for_pidfile(self._transport, pidfile, self.setup_timeout, stderr_path=stderr_path)
        finally:
            shutil.rmtree(pid_dir, ignore_errors=True)

    def _request(self, command, **kwargs):
        if self._closed or self._control is None:
            raise NetworkError("network session is closed")
        self._sequence += 1
        _send(self._control, {"cmd": command, "generation": self.generation,
                              "sequence": self._sequence, **kwargs})
        response, _ = _receive(self._control)
        if response != {"ack": self._sequence, "generation": self.generation}:
            raise NetworkError("invalid network helper acknowledgement")

    def update_endpoints(self, values):
        published_at = time.monotonic()
        _endpoints(values)  # Reject before IPC; helper validates independently.
        try:
            self._request("replace", endpoints=values, published_at=published_at)
        except BaseException:
            self.close()
            raise

    def poll(self):
        if self._closed:
            return self._error or "network session closed"
        for name, process in (("helper", self._helper), ("transport", self._transport)):
            if process is None or process.poll() is not None:
                self._error = f"network {name} exited"
                return self._error
        if self._pidfd is not None and select.select([self._pidfd], [], [], 0)[0]:
            self._error = "game namespace process exited"
            return self._error
        return None

    def alive(self):
        return self.poll() is None

    def close(self):
        if self._closed:
            return
        if self._control is not None and self._helper is not None and self._helper.poll() is None:
            try:
                self._control.settimeout(0.4)
                self._request("revoke")
            except (OSError, ValueError, EOFError, NetworkError):
                pass
        self._closed = True
        for sock in (self.dns_udp, self.dns_tcp, self._control):
            if sock is not None:
                sock.close()
        self.dns_udp = self.dns_tcp = self._control = None
        try:
            _stop(self._transport)
        finally:
            _stop(self._helper)
            if self._pidfd is not None:
                os.close(self._pidfd)
                self._pidfd = None


class _Nft:
    def __init__(self):
        self.lib = ctypes.CDLL("libnftables.so.1", use_errno=True)
        self.lib.nft_ctx_new.argtypes = [ctypes.c_int]
        self.lib.nft_ctx_new.restype = ctypes.c_void_p
        self.lib.nft_ctx_free.argtypes = [ctypes.c_void_p]
        for name in ("nft_ctx_buffer_output", "nft_ctx_buffer_error"):
            getattr(self.lib, name).argtypes = [ctypes.c_void_p]
        self.lib.nft_ctx_get_error_buffer.argtypes = [ctypes.c_void_p]
        self.lib.nft_ctx_get_error_buffer.restype = ctypes.c_char_p
        self.lib.nft_run_cmd_from_buffer.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        self.ctx = self.lib.nft_ctx_new(0)
        if not self.ctx:
            raise NetworkError("cannot initialize nftables")
        self.lib.nft_ctx_buffer_output(self.ctx)
        self.lib.nft_ctx_buffer_error(self.ctx)

    def run(self, commands):
        if self.lib.nft_run_cmd_from_buffer(self.ctx, commands.encode()) != 0:
            detail = self.lib.nft_ctx_get_error_buffer(self.ctx) or b"unknown error"
            raise NetworkError("nftables: " + detail.decode(errors="replace")[:512])

    def close(self):
        if self.ctx:
            self.lib.nft_ctx_free(self.ctx)
            self.ctx = None


def _initial_rules(generation):
    # The gate precedes even loopback and conntrack shortcuts. Related traffic
    # is limited to ICMP errors about an already admitted connection.
    return f"""add table inet {TABLE}
add set inet {TABLE} active {{ type nf_proto; elements = {{ ipv4 }}; }}
add set inet {TABLE} forbidden4 {{ type ipv4_addr; flags interval; auto-merge; elements = {{ {', '.join(FORBIDDEN4)} }}; }}
add set inet {TABLE} tcp4 {{ type ipv4_addr . inet_service; flags timeout; size {MAX_ENDPOINTS}; }}
add set inet {TABLE} udp4 {{ type ipv4_addr . inet_service; flags timeout; size {MAX_ENDPOINTS}; }}
add chain inet {TABLE} raw_output {{ type filter hook output priority raw; policy accept; }}
add chain inet {TABLE} raw_input {{ type filter hook prerouting priority raw; policy accept; }}
add rule inet {TABLE} raw_output oifname "lo" notrack
add rule inet {TABLE} raw_input iifname "lo" notrack
add chain inet {TABLE} gate
add rule inet {TABLE} gate meta nfproto @active return
add rule inet {TABLE} gate drop
add chain inet {TABLE} admit
add rule inet {TABLE} admit ct count over 64 drop
add rule inet {TABLE} admit meta l4proto {{ tcp, udp }} ct mark set {generation} accept
add chain inet {TABLE} output {{ type filter hook output priority filter; policy drop; }}
add chain inet {TABLE} input {{ type filter hook input priority filter; policy drop; }}
add chain inet {TABLE} forward {{ type filter hook forward priority filter; policy drop; }}
add rule inet {TABLE} output jump gate
add rule inet {TABLE} input jump gate
add rule inet {TABLE} output oifname "lo" ip daddr 127.0.0.0/8 accept
add rule inet {TABLE} input iifname "lo" ip saddr 127.0.0.0/8 accept
add rule inet {TABLE} output ct state invalid drop
add rule inet {TABLE} input ct state invalid drop
add rule inet {TABLE} output oifname != "{TAP_NAME}" drop
add rule inet {TABLE} input iifname != "{TAP_NAME}" drop
add rule inet {TABLE} output ip daddr @forbidden4 drop
add rule inet {TABLE} output ct original ip daddr @forbidden4 drop
add rule inet {TABLE} input ct original ip daddr @forbidden4 drop
add rule inet {TABLE} input ct mark {generation} ct state related ip protocol icmp icmp type {{ destination-unreachable, time-exceeded, parameter-problem }} accept
add rule inet {TABLE} input ip saddr @forbidden4 drop
add rule inet {TABLE} output ct mark {generation} ct state {{ new, established }} ct direction original meta l4proto {{ tcp, udp }} accept
add rule inet {TABLE} input ct mark {generation} ct state established ct direction reply meta l4proto {{ tcp, udp }} accept
add rule inet {TABLE} output ct mark 0 ct state new ct direction original ip daddr . tcp dport @tcp4 tcp flags & (fin | syn | rst | ack) == syn jump admit
add rule inet {TABLE} output ct mark 0 ct state new ct direction original ip daddr . udp dport @udp4 jump admit
"""


def _replace_rules(values, published_at=None, now=None):
    entries = _endpoints(values)
    now = time.monotonic() if now is None else now
    if published_at is not None:
        if type(published_at) not in (int, float) or not math.isfinite(published_at) or not 0 <= published_at <= now:
            raise NetworkError("invalid network publication time")
        elapsed_ms = math.ceil((now - published_at) * 1000)
        entries = [(ip, proto, port, ms - elapsed_ms) for ip, proto, port, ms in entries if ms > elapsed_ms]
    commands = [f"flush set inet {TABLE} tcp4", f"flush set inet {TABLE} udp4"]
    for proto in ("tcp", "udp"):
        elements = [f"{ip} . {port} timeout {ms}ms" for ip, p, port, ms in entries if p == proto]
        if elements:
            commands.append(f"add element inet {TABLE} {proto}4 {{ " + ", ".join(elements) + " }")
    return "\n".join(commands) + "\n"


def _lan_stream_rules(host, generation, *,
                      https_port=DEFAULT_LAN_STREAM_HTTPS_PORT,
                      http_port=DEFAULT_LAN_STREAM_HTTP_PORT,
                      profile="moonlight",
                      tcp_ports=None,
                      udp_ports=None):
    """Strict default-drop nftables ruleset for lan_stream (Moonlight & Chiaki).

    Allows ONLY established/related return traffic + outbound TCP to <host> on
    the profile's TCP ports and outbound UDP to <host> on the profile's UDP
    ports via cmx0. Blocks DNS, loopback (127.0.0.1), pasta gateway (10.0.2.2),
    TAP (10.0.2.100), every other LAN IP, and the public internet.
    """
    if type(generation) is not int or not 1 <= generation <= 0x7FFFFFFF:
        raise ValueError("invalid network generation")
    target = validate_lan_stream_host(host)
    tcp_tuple, udp_tuple = lan_stream_ports(
        https_port=https_port,
        http_port=http_port,
        profile=profile,
        tcp_ports=tcp_ports,
        udp_ports=udp_ports,
    )
    tcp_ports_s = ", ".join(str(p) for p in tcp_tuple)
    udp_ports_s = ", ".join(str(p) for p in udp_tuple)
    return f"""add table inet {TABLE}
add set inet {TABLE} active {{ type nf_proto; elements = {{ ipv4 }}; }}
add chain inet {TABLE} gate
add rule inet {TABLE} gate meta nfproto @active return
add rule inet {TABLE} gate drop
add chain inet {TABLE} admit
add rule inet {TABLE} admit ct count over 64 drop
add rule inet {TABLE} admit meta l4proto {{ tcp, udp }} ct mark set {generation} accept
add chain inet {TABLE} output {{ type filter hook output priority filter; policy drop; }}
add chain inet {TABLE} input {{ type filter hook input priority filter; policy drop; }}
add chain inet {TABLE} forward {{ type filter hook forward priority filter; policy drop; }}
add rule inet {TABLE} output jump gate
add rule inet {TABLE} input jump gate
add rule inet {TABLE} output ct state invalid drop
add rule inet {TABLE} input ct state invalid drop
add rule inet {TABLE} output oifname != "{TAP_NAME}" drop
add rule inet {TABLE} input iifname != "{TAP_NAME}" drop
add rule inet {TABLE} output ip daddr != {target} drop
add rule inet {TABLE} input ip saddr != {target} drop
add rule inet {TABLE} input ct mark {generation} ct state related ip protocol icmp icmp type {{ destination-unreachable, time-exceeded, parameter-problem }} accept
add rule inet {TABLE} output ct mark {generation} ct state {{ new, established }} ct direction original meta l4proto {{ tcp, udp }} accept
add rule inet {TABLE} input ct mark {generation} ct state established ct direction reply meta l4proto {{ tcp, udp }} accept
add rule inet {TABLE} output ct mark 0 ct state new ct direction original ip daddr {target} tcp dport {{ {tcp_ports_s} }} tcp flags & (fin | syn | rst | ack) == syn jump admit
add rule inet {TABLE} output ct mark 0 ct state new ct direction original ip daddr {target} udp dport {{ {udp_ports_s} }} jump admit
"""


lan_stream_rules = _lan_stream_rules


class LanStreamBackend:
    """Dedicated pasta + nftables backend pinned to one paired LAN streaming IP.

    Used exclusively by console-owned LAN streaming runtimes (couchmix-moonlight
    and couchmix-chiaki). Never exposes DNS, loopback, pasta gateway, other LAN
    hosts, or public internet.
    """

    def __init__(self, target_pid, host, namespace_ids=None, generation=1, setup_timeout=3.0, *,
                 https_port=DEFAULT_LAN_STREAM_HTTPS_PORT,
                 http_port=DEFAULT_LAN_STREAM_HTTP_PORT,
                 profile="moonlight",
                 tcp_ports=None,
                 udp_ports=None):
        if type(target_pid) is not int or target_pid <= 0:
            raise ValueError("invalid network namespace process")
        if type(generation) is not int or not 1 <= generation <= 0x7FFFFFFF:
            raise ValueError("invalid network generation")
        self.target_pid = target_pid
        self.host = validate_lan_stream_host(host)
        self.profile = profile
        self.tcp_ports, self.udp_ports = lan_stream_ports(
            https_port=https_port,
            http_port=http_port,
            profile=profile,
            tcp_ports=tcp_ports,
            udp_ports=udp_ports,
        )
        self._explicit_ports = tcp_ports is not None or udp_ports is not None
        self.https_port = https_port
        self.http_port = http_port
        self.namespace_ids = namespace_ids
        self.generation = generation
        self.setup_timeout = max(0.1, min(float(setup_timeout), 10.0))
        self._control = self._helper = self._transport = None
        self._pidfd = None
        self._closed = False
        self._sequence = 0
        self._error = None

    def start(self):
        if self._closed or self._helper is not None:
            raise NetworkError("lan_stream backend already started or closed")
        netfd = ownerfd = child = None
        try:
            self._pidfd = os.pidfd_open(self.target_pid)
            netfd = os.open(f"/proc/{self.target_pid}/ns/net", os.O_RDONLY | os.O_CLOEXEC)
            inode = os.fstat(netfd).st_ino
            if inode == os.stat("/proc/self/ns/net").st_ino:
                raise NetworkError("refusing the host network namespace")
            if self.namespace_ids is not None:
                expected = self.namespace_ids.get("net-namespace")
                if type(expected) is not int or expected != inode:
                    raise NetworkError("network namespace identity changed")
            if select.select([self._pidfd], [], [], 0)[0]:
                raise NetworkError("game namespace process exited")
            ownerfd = fcntl.ioctl(netfd, NS_GET_USERNS)
            self._control, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            self._control.settimeout(self.setup_timeout)
            helper_cmd = [
                sys.executable, os.path.abspath(__file__), "--lan-helper", str(child.fileno()),
                str(ownerfd), str(netfd), str(self._pidfd), str(self.generation), self.host,
            ]
            if self._explicit_ports:
                helper_cmd += [
                    "--lan-tcp-ports", ",".join(str(p) for p in self.tcp_ports),
                    "--lan-udp-ports", ",".join(str(p) for p in self.udp_ports),
                ]
            elif self.profile != "moonlight":
                helper_cmd += ["--lan-profile", self.profile]
            else:
                helper_cmd += [
                    "--lan-https-port", str(self.https_port),
                    "--lan-http-port", str(self.http_port),
                ]
            self._helper = subprocess.Popen(
                helper_cmd,
                pass_fds=(child.fileno(), ownerfd, netfd, self._pidfd),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True)
            child.close()
            child = None
            message, _ = _receive(self._control, 0)
            if message != {"ready": self.generation}:
                raise NetworkError("invalid lan_stream helper readiness")
            if self._helper.poll() is not None:
                raise NetworkError("lan_stream helper exited")
            self._start_transport(self._helper.pid)
            if not self.alive():
                raise NetworkError(self._error or "lan_stream helper exited")
            return self
        except BaseException:
            self.close()
            raise
        finally:
            if child is not None:
                child.close()
            for fd in (netfd, ownerfd):
                if fd is not None:
                    os.close(fd)

    def _start_transport(self, helper_pid):
        pid_dir = tempfile.mkdtemp(prefix="couchmix-pasta-")
        pidfile = os.path.join(pid_dir, "pasta.pid")
        stderr_path = os.path.join(pid_dir, "pasta.stderr")
        try:
            argv = _pasta_command(helper_pid, pidfile)
            with open(stderr_path, "wb") as err_file:
                self._transport = subprocess.Popen(
                    [sys.executable, os.path.abspath(__file__), "--transport", str(os.getpid()), *argv],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=err_file, env=dict(PASTA_ENV), start_new_session=True)
            _wait_for_pidfile(self._transport, pidfile, self.setup_timeout, stderr_path=stderr_path)
        finally:
            shutil.rmtree(pid_dir, ignore_errors=True)

    def _request(self, command, **kwargs):
        if self._closed or self._control is None:
            raise NetworkError("lan_stream session is closed")
        self._sequence += 1
        _send(self._control, {"cmd": command, "generation": self.generation,
                              "sequence": self._sequence, **kwargs})
        response, _ = _receive(self._control)
        if response != {"ack": self._sequence, "generation": self.generation}:
            raise NetworkError("invalid lan_stream helper acknowledgement")

    def poll(self):
        if self._closed:
            return self._error or "lan_stream session closed"
        for name, process in (("helper", self._helper), ("transport", self._transport)):
            if process is None or process.poll() is not None:
                self._error = f"lan_stream {name} exited"
                return self._error
        if self._pidfd is not None and select.select([self._pidfd], [], [], 0)[0]:
            self._error = "game namespace process exited"
            return self._error
        return None

    def alive(self):
        return self.poll() is None

    def close(self):
        if self._closed:
            return
        if self._control is not None and self._helper is not None and self._helper.poll() is None:
            try:
                self._control.settimeout(0.4)
                self._request("revoke")
            except (OSError, ValueError, EOFError, NetworkError):
                pass
        self._closed = True
        if self._control is not None:
            self._control.close()
            self._control = None
        try:
            _stop(self._transport)
        finally:
            _stop(self._helper)
            if self._pidfd is not None:
                os.close(self._pidfd)
                self._pidfd = None


def _check_c(result, operation):
    if result < 0:
        code = ctypes.get_errno()
        raise OSError(code, operation + ": " + os.strerror(code))


def _setns(fd, kind):
    libc = ctypes.CDLL(None, use_errno=True)
    _check_c(libc.setns(fd, kind), "setns")


def _parent_death(expected_parent):
    libc = ctypes.CDLL(None, use_errno=True)
    _check_c(libc.prctl(1, signal.SIGKILL, 0, 0, 0), "parent-death signal")
    if os.getppid() != expected_parent:
        os.kill(os.getpid(), signal.SIGKILL)


def _limits():
    for kind, desired in ((resource.RLIMIT_NOFILE, 256),
                          (resource.RLIMIT_CORE, 0),
                          (resource.RLIMIT_AS, 128 << 20)):
        _, hard = resource.getrlimit(kind)
        value = desired if hard == resource.RLIM_INFINITY else min(desired, hard)
        resource.setrlimit(kind, (value, value))


def _transport_limits():
    for kind, desired in ((resource.RLIMIT_NOFILE, PASTA_RLIMIT_NOFILE),
                          (resource.RLIMIT_CORE, 0),
                          (resource.RLIMIT_AS, PASTA_RLIMIT_AS)):
        _, hard = resource.getrlimit(kind)
        value = desired if hard == resource.RLIM_INFINITY else min(desired, hard)
        resource.setrlimit(kind, (value, value))


def _restrict_helper():
    import seccomp
    libc = ctypes.CDLL(None, use_errno=True)
    # Drop bounding capabilities while CAP_SETPCAP is still available.
    for capability in range(41):
        if capability != 12:  # CAP_NET_ADMIN
            result = libc.prctl(24, capability, 0, 0, 0)  # PR_CAPBSET_DROP
            if result < 0 and ctypes.get_errno() != errno.EINVAL:
                _check_c(result, "capability bounding set")
    header = (ctypes.c_uint32 * 2)(0x20080522, 0)
    data = (ctypes.c_uint32 * 6)(1 << 12, 1 << 12, 0, 0, 0, 0)
    _check_c(libc.capset(header, data), "capset")
    _check_c(libc.prctl(38, 1, 0, 0, 0), "no_new_privs")
    policy = seccomp.SyscallFilter(defaction=seccomp.ALLOW)
    for call in ("setns", "unshare", "mount", "umount2", "pivot_root", "chroot",
                 "mount_setattr", "move_mount", "open_tree", "fsopen", "fsconfig",
                 "fsmount", "fspick", "ptrace", "process_vm_readv", "process_vm_writev",
                 "execve", "execveat", "clone", "clone3", "fork", "vfork", "bpf",
                 "io_uring_setup", "keyctl", "init_module", "finit_module"):
        try:
            policy.add_rule(seccomp.ERRNO(errno.EPERM), call)
        except (RuntimeError, ValueError, OSError):
            pass
    policy.load()


def _netlink(request, kind, flags, body):
    sequence = 1
    request.send(struct.pack("IHHII", 16 + len(body), kind, flags | 1 | 4, sequence, 0) + body)
    while True:
        packet = request.recv(65536)
        offset = 0
        while offset + 16 <= len(packet):
            length, msgtype, _, seq, _ = struct.unpack_from("IHHII", packet, offset)
            if length < 16 or offset + length > len(packet):
                raise NetworkError("invalid netlink acknowledgement")
            if seq == sequence and msgtype == 2:
                error = struct.unpack_from("i", packet, offset + 16)[0]
                if error:
                    raise OSError(-error, os.strerror(-error))
                return
            offset += (length + 3) & ~3


def _bring_up_loopback():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as control:
        name = b"lo".ljust(16, b"\x00")
        flags = fcntl.ioctl(control, 0x8913, name + b"\x00" * 24)  # SIOCGIFFLAGS
        current = struct.unpack_from("H", flags, 16)[0]
        fcntl.ioctl(control, 0x8914, name + struct.pack("H", current | 1) + b"\x00" * 22)


def _flush_conntrack():
    with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 12) as control:
        control.settimeout(0.4)
        _netlink(control, 0x102, 0, struct.pack("BBH", socket.AF_UNSPEC, 0, 0))


def _configure_sysctls():
    for path, value in (("/proc/sys/net/ipv6/conf/all/disable_ipv6", "1"),
                        ("/proc/sys/net/ipv6/conf/default/disable_ipv6", "1"),
                        ("/proc/sys/net/netfilter/nf_conntrack_helper", "0")):
        try:
            with open(path, "w") as out:
                out.write(value)
        except FileNotFoundError:
            # IPv6 may be compiled out; modern kernels removed auto helpers.
            pass
    # These are per-network-namespace defaults, unlike nf_conntrack_max. Use
    # them instead of named timeout objects (Pi kernels may omit CT_TIMEOUT).
    for name, seconds in {"tcp_timeout_syn_sent": 30, "tcp_timeout_syn_recv": 30,
                          "tcp_timeout_established": 300, "tcp_timeout_fin_wait": 30,
                          "tcp_timeout_close_wait": 30, "tcp_timeout_last_ack": 30,
                          "tcp_timeout_time_wait": 30, "tcp_timeout_close": 10,
                          "tcp_timeout_max_retrans": 30, "tcp_timeout_unacknowledged": 30,
                          "udp_timeout": 30, "udp_timeout_stream": 30}.items():
        with open("/proc/sys/net/netfilter/nf_conntrack_" + name, "w") as out:
            out.write(str(seconds))


def _helper(control_fd, ownerfd, netfd, pidfd, generation):
    _limits()
    control = socket.socket(fileno=control_fd)
    nft = None
    configured = False
    descriptors = []
    sockets = []
    try:
        # Opening TUN before setns would attach it to the host network namespace.
        _setns(ownerfd, CLONE_NEWUSER)
        _setns(netfd, CLONE_NEWNET)
        os.close(ownerfd)
        os.close(netfd)
        nft = _Nft()
        nft.run(_initial_rules(generation))
        configured = True
        _configure_sysctls()
        _bring_up_loopback()
        for kind in (socket.SOCK_DGRAM, socket.SOCK_STREAM):
            dns = socket.socket(socket.AF_INET, kind)
            sockets.append(dns)
            dns.bind((DNS_ADDRESS, 53))
            if kind == socket.SOCK_STREAM:
                dns.listen(16)
            descriptors.append(dns.fileno())
        _restrict_helper()
        _send(control, {"ready": generation}, descriptors)
        descriptors.clear()
        for dns in sockets:
            dns.close()
        sockets.clear()
        sequence = 0
        while True:
            ready, _, _ = select.select([control, pidfd], [], [])
            if pidfd in ready:
                break
            message, _ = _receive(control)
            if message.get("generation") != generation or message.get("sequence") != sequence + 1:
                raise NetworkError("stale network generation or sequence")
            sequence += 1
            command = message.get("cmd")
            if command == "replace" and set(message) == {"cmd", "generation", "sequence", "endpoints", "published_at"}:
                nft.run(_replace_rules(message["endpoints"], message["published_at"]))
            elif command == "revoke" and set(message) == {"cmd", "generation", "sequence"}:
                nft.run(f"flush set inet {TABLE} active\n")
                _flush_conntrack()
                _send(control, {"ack": sequence, "generation": generation})
                break
            else:
                raise NetworkError("invalid network helper command")
            _send(control, {"ack": sequence, "generation": generation})
    except BaseException as exc:
        try:
            _send(control, {"error": str(exc)[:512]})
        except (OSError, ValueError):
            pass
    finally:
        if configured:
            try:
                nft.run(f"flush set inet {TABLE} active\n")
                _flush_conntrack()
            except (OSError, NetworkError):
                pass
        for dns in sockets:
            dns.close()
        if nft is not None:
            nft.close()
        control.close()
        os.close(pidfd)


def _lan_helper(control_fd, ownerfd, netfd, pidfd, generation, host,
                https_port=DEFAULT_LAN_STREAM_HTTPS_PORT,
                http_port=DEFAULT_LAN_STREAM_HTTP_PORT,
                profile="moonlight",
                tcp_ports=None,
                udp_ports=None):
    _limits()
    control = socket.socket(fileno=control_fd)
    nft = None
    configured = False
    try:
        target = validate_lan_stream_host(host)
        lan_stream_ports(
            https_port=https_port,
            http_port=http_port,
            profile=profile,
            tcp_ports=tcp_ports,
            udp_ports=udp_ports,
        )
        _setns(ownerfd, CLONE_NEWUSER)
        _setns(netfd, CLONE_NEWNET)
        os.close(ownerfd)
        os.close(netfd)
        nft = _Nft()
        nft.run(_lan_stream_rules(
            target,
            generation,
            https_port=https_port,
            http_port=http_port,
            profile=profile,
            tcp_ports=tcp_ports,
            udp_ports=udp_ports,
        ))
        configured = True
        _configure_sysctls()
        _restrict_helper()
        _send(control, {"ready": generation})
        sequence = 0
        while True:
            ready, _, _ = select.select([control, pidfd], [], [])
            if pidfd in ready:
                break
            message, _ = _receive(control)
            if message.get("generation") != generation or message.get("sequence") != sequence + 1:
                raise NetworkError("stale network generation or sequence")
            sequence += 1
            command = message.get("cmd")
            if command == "revoke" and set(message) == {"cmd", "generation", "sequence"}:
                nft.run(f"flush set inet {TABLE} active\n")
                _flush_conntrack()
                _send(control, {"ack": sequence, "generation": generation})
                break
            raise NetworkError("invalid lan_stream helper command")
    except BaseException as exc:
        try:
            _send(control, {"error": str(exc)[:512]})
        except (OSError, ValueError):
            pass
    finally:
        if configured:
            try:
                nft.run(f"flush set inet {TABLE} active\n")
                _flush_conntrack()
            except (OSError, NetworkError):
                pass
        if nft is not None:
            nft.close()
        control.close()
        os.close(pidfd)


def _parse_port_csv(raw):
    if not raw:
        raise SystemExit("private network helper; empty port list")
    parts = [int(p) for p in raw.split(",")]
    return tuple(parts)


def _parse_lan_port_flags(args):
    https_port = DEFAULT_LAN_STREAM_HTTPS_PORT
    http_port = DEFAULT_LAN_STREAM_HTTP_PORT
    profile = "moonlight"
    tcp_ports = None
    udp_ports = None
    i = 0
    while i < len(args):
        flag = args[i]
        if i + 1 >= len(args):
            raise SystemExit("private network helper; missing port argument")
        if flag == "--lan-https-port":
            https_port = int(args[i + 1])
        elif flag == "--lan-http-port":
            http_port = int(args[i + 1])
        elif flag == "--lan-profile":
            profile = args[i + 1]
        elif flag == "--lan-tcp-ports":
            tcp_ports = _parse_port_csv(args[i + 1])
        elif flag == "--lan-udp-ports":
            udp_ports = _parse_port_csv(args[i + 1])
        else:
            raise SystemExit("private network helper; unexpected argument")
        i += 2
    return https_port, http_port, profile, tcp_ports, udp_ports


if __name__ == "__main__":
    if len(sys.argv) == 7 and sys.argv[1] == "--helper":
        _helper(*(int(value) for value in sys.argv[2:]))
    elif len(sys.argv) >= 8 and sys.argv[1] == "--lan-helper":
        _https_port, _http_port, _profile, _tcp_ports, _udp_ports = _parse_lan_port_flags(sys.argv[8:])
        _lan_helper(*(int(value) for value in sys.argv[2:7]), sys.argv[7],
                    https_port=_https_port, http_port=_http_port,
                    profile=_profile, tcp_ports=_tcp_ports, udp_ports=_udp_ports)
    elif len(sys.argv) > 3 and sys.argv[1] == "--transport":
        _parent_death(int(sys.argv[2]))
        _transport_limits()
        try:
            os.execvpe(sys.argv[3], sys.argv[3:], dict(PASTA_ENV))
        except OSError as exc:
            sys.stderr.write(f"{sys.argv[3]}: {exc.strerror or exc}\n")
            raise SystemExit(127 if exc.errno == errno.ENOENT else 126) from None
    else:
        raise SystemExit("private network helper; launch through NetworkBackend")
