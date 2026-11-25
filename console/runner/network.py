"""Per-launch transparent networking and its managed DNS server.

The public NetworkSession owns a separate process. Its synchronous start()
belongs on the launch thread, never on the supervisor's lock/watchdog loop.
The child owns network_linux's namespace helper and pasta transport. DNS uses
dnspython, with at most two disposable resolver processes and no recursive
resolver exposed to the game.
"""

import ctypes
import ipaddress
import json
import math
import os
import re
import resource
import secrets
import selectors
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from runner.network_linux import (  # noqa: E402
    CHIAKI_TCP_PORTS,
    CHIAKI_UDP_PORTS,
    DEFAULT_LAN_STREAM_HTTP_PORT,
    DEFAULT_LAN_STREAM_HTTPS_PORT,
    LAN_STREAM_TCP_PORTS,
    LAN_STREAM_UDP_PORTS,
    lan_stream_ports,
    validate_lan_stream_host,
)
from runner import network_policy  # noqa: E402

# Strictly allowlisted public-internet endpoints for console-owned cloud
# streaming adapters (couchmix-cloud). RFC1918/LAN/loopback are unconditionally
# blocked by DENIED_V4 and FORBIDDEN4 inside the isolated --unshare-net netns.
CLOUD_STREAM_ENDPOINTS = {
    "cloud-xcloud": tuple(network_policy.canonical_endpoints({"net": {"endpoints": [
        {"host": "www.xbox.com", "port": 443, "proto": "tcp"},
        {"host": "xbox.com", "port": 443, "proto": "tcp"},
        {"host": "login.live.com", "port": 443, "proto": "tcp"},
        {"host": "login.microsoftonline.com", "port": 443, "proto": "tcp"},
        {"host": "xhome.gssv-play-prod.xboxlive.com", "port": 443, "proto": "tcp"},
        {"host": "gssv-play-prod.xboxlive.com", "port": 443, "proto": "tcp"},
        {"host": "turn.xboxlive.com", "port": 3478, "proto": "udp"},
    ]}})),
    "cloud-gfn": tuple(network_policy.canonical_endpoints({"net": {"endpoints": [
        {"host": "play.geforcenow.com", "port": 443, "proto": "tcp"},
        {"host": "login.nvgs.nvidia.com", "port": 443, "proto": "tcp"},
        {"host": "accounts.nvgs.nvidia.com", "port": 443, "proto": "tcp"},
        {"host": "prod.cloudmatchbeta.nvidiagrid.net", "port": 443, "proto": "tcp"},
    ]}})),
}


def cloud_stream_endpoints(adapter):
    """Return the canonical allowlisted public endpoints for a couchmix-cloud adapter."""
    eps = CLOUD_STREAM_ENDPOINTS.get(adapter)
    if eps is None:
        raise ValueError(f"unsupported cloud stream adapter: {adapter!r}")
    return [dict(e) for e in eps]

DNS_ADDRESS = "127.0.0.53"
MAX_TTL = 60
MAX_ADDRESSES = 64
MAX_DNS_CLIENTS = 16
MAX_WAITERS = 32
MAX_WIRE = 4096
RESOLVE_TIMEOUT = 3.0
DNS_CLIENT_TIMEOUT = 5.0
MAX_MESSAGE = 65536
CLEAN_ERROR_EXIT = 2  # a handled worker error, followed by successful teardown
TRANSPORT_RLIMIT_NOFILE = 1024
TRANSPORT_RLIMIT_AS = 512 << 20

# Conservative public IPv4 policy. In particular, CGNAT and documentation
# ranges are not covered by RFC1918. Denying all of 192.0.0/24 is intentional,
# including its globally reachable special-purpose exceptions.
DENIED_V4 = tuple(ipaddress.ip_network(s) for s in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
    "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24",
    "192.88.99.0/24", "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24",
    "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
))


def public_ipv4(address, blocked=()):
    """Whether a numeric address is eligible, independently of DNS trust."""
    try:
        addr = ipaddress.ip_address(address)
    except (ValueError, TypeError):
        return False
    return (isinstance(addr, ipaddress.IPv4Address)
            and not any(addr in net for net in DENIED_V4)
            and not any(addr in net for net in blocked if net.version == 4))


@dataclass(frozen=True)
class HostSnapshot:
    blocked: tuple
    signature: str

    @classmethod
    def from_data(cls, addresses, routes):
        blocked, local, route_keys, links = set(), [], [], []
        for interface in addresses:
            name = interface.get("ifname", "")
            links.append((name, tuple(sorted(interface.get("flags", []))), interface.get("operstate")))
            for entry in interface.get("addr_info", []):
                if entry.get("family") != "inet":
                    continue
                addr = ipaddress.IPv4Address(entry["local"])
                blocked.add(ipaddress.IPv4Network(f"{addr}/32"))
                local.append((name, str(addr), entry.get("prefixlen")))
        for route in routes:
            # Exclude volatile expiry/counters, but include default and routed
            # prefixes in the change signature: a gateway change tears down.
            key = {k: route[k] for k in ("dst", "gateway", "dev", "table",
                                       "scope", "type", "prefsrc", "nexthops")
                   if k in route}
            route_keys.append(json.dumps(key, sort_keys=True, separators=(",", ":")))
            dst = route.get("dst", "default")
            if (dst != "default" and not route.get("gateway")
                    and not route.get("nexthops") and route.get("dev")
                    and route.get("type", "unicast") == "unicast"):
                net = ipaddress.ip_network(dst, strict=False)
                if net.version == 4 and net.prefixlen:
                    blocked.add(net)
        signature = json.dumps([sorted(local), sorted(route_keys), sorted(links)], separators=(",", ":"))
        return cls(tuple(sorted(blocked, key=lambda n: (int(n.network_address), n.prefixlen))),
                   signature)

    @classmethod
    def read(cls):
        values = []
        for args in (("address", "show"), ("route", "show", "table", "all")):
            proc = subprocess.run(["ip", "-j", "-4", *args], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  timeout=1, check=True)
            if len(proc.stdout) > (1 << 20):
                raise RuntimeError("host network configuration exceeds limit")
            values.append(json.loads(proc.stdout))
        return cls.from_data(*values)


class NetworkPolicy:
    """Only approved names can add temporary numeric destination grants."""

    def __init__(self, endpoints, blocked=(), clock=time.monotonic):
        self.endpoints = tuple(endpoints)
        self.hosts = frozenset(e["host"] for e in endpoints)
        self.blocked = tuple(blocked)
        self.clock = clock
        self.records = {}
        self.leases = {}  # host -> {address: expiry}; previous answers remain usable

    def store(self, host, addresses, ttl):
        if host not in self.hosts:
            raise ValueError("undeclared hostname")
        safe = sorted({str(ipaddress.IPv4Address(a)) for a in addresses
                       if public_ipv4(a, self.blocked)})[:MAX_ADDRESSES]
        now = self.clock()
        leases = {addr: expiry for addr, expiry in self.leases.get(host, {}).items() if expiry > now}
        self.leases[host] = leases
        if not safe or not math.isfinite(ttl) or ttl <= 0:
            self.records.pop(host, None)
            return False
        expires = now + min(ttl, MAX_TTL)
        accepted = []
        for addr in safe:
            if addr in leases or len(leases) < MAX_ADDRESSES:
                leases[addr] = max(leases.get(addr, 0), expires)
                accepted.append(addr)
        if not accepted:
            self.records.pop(host, None)
            return False
        self.records[host] = (accepted, expires)
        return True

    def lookup(self, host):
        record = self.records.get(host)
        if record is None:
            return None
        addresses, expires = record
        remaining = expires - self.clock()
        if remaining <= 0:
            return None
        return list(addresses), remaining

    def tuples(self):
        grants = {}
        for endpoint in self.endpoints:
            for addr, expires in self.leases.get(endpoint["host"], {}).items():
                remaining = expires - self.clock()
                if remaining > 0:
                    key = (addr, endpoint["proto"], endpoint["port"])
                    grants[key] = max(grants.get(key, 0), remaining)
        return [(*key, math.floor(ttl * 1000) / 1000) for key, ttl in sorted(grants.items())
                if ttl >= .001]


def _parent_death(expected_parent):
    if sys.platform != "linux":
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, signal.SIGKILL, 0, 0, 0):  # PR_SET_PDEATHSIG
        raise OSError(ctypes.get_errno(), "could not install parent-death signal")
    if os.getppid() != expected_parent:
        os.kill(os.getpid(), signal.SIGKILL)


def _limits(*, preserve_transport_hard=False):
    # The worker keeps its own soft limits at 256 fds / 128 MiB while preserving
    # hard-limit headroom so its pasta transport child can raise soft limits to
    # fit pasta's ~196 MiB static .bss and 1024 fds. Disposable resolvers and
    # the namespace helper clamp both soft and hard down to 256 / 128 MiB.
    for kind, desired_soft, desired_hard in (
        (resource.RLIMIT_NOFILE, 256, TRANSPORT_RLIMIT_NOFILE),
        (resource.RLIMIT_AS, 128 << 20, TRANSPORT_RLIMIT_AS),
        (resource.RLIMIT_CORE, 0, 0),
    ):
        _, current_hard = resource.getrlimit(kind)
        cap = desired_hard if preserve_transport_hard else desired_soft
        hard = cap if current_hard == resource.RLIM_INFINITY else min(cap, current_hard)
        soft = min(desired_soft, hard)
        resource.setrlimit(kind, (soft, hard))


def _send(channel, message):
    data = json.dumps(message, separators=(",", ":")).encode()
    if len(data) > MAX_MESSAGE:
        raise RuntimeError("network control record exceeds limit")
    channel.sendall(data)


def _receive(channel):
    data = channel.recv(MAX_MESSAGE + 1)
    if not data:
        raise EOFError("network control channel closed")
    if len(data) > MAX_MESSAGE:
        raise ValueError("oversized network control record")
    return json.loads(data)


def _resolver(host, parent):
    _parent_death(parent)
    _limits()
    import dns.rdatatype
    import dns.resolver
    try:
        resolver = dns.resolver.Resolver(configure=True)
        resolver.timeout = 1.0
        answer = resolver.resolve(host + ".", "A", lifetime=RESOLVE_TIMEOUT - .25,
                                  search=False, raise_on_no_answer=True)
        ttl = min(rr.ttl for rr in answer.response.answer
                  if rr.rdtype in (dns.rdatatype.A, dns.rdatatype.CNAME))
        result = {"addresses": [r.address for r in answer][:MAX_ADDRESSES], "ttl": ttl}
    except Exception:
        result = {"error": "resolution_failed"}
    sys.stdout.write(json.dumps(result, separators=(",", ":")))


class NetworkSession:
    """A disposable network worker, started after the game reaches its barrier."""

    def __init__(self, target_pid, endpoints=(), *, namespace_ids=None, launch_id=None, scope=False,
                 mode="public-internet", lan_stream_host=None,
                 lan_stream_https_port=None, lan_stream_http_port=None,
                 lan_stream_profile="moonlight",
                 lan_stream_tcp_ports=None, lan_stream_udp_ports=None):
        if mode not in ("public-internet", "lan_stream"):
            raise ValueError(f"unsupported network mode: {mode!r}")
        if mode == "lan_stream":
            if endpoints:
                raise ValueError("lan_stream mode does not accept public-internet endpoints")
            lan_stream_host = validate_lan_stream_host(lan_stream_host)
            https_port = DEFAULT_LAN_STREAM_HTTPS_PORT if lan_stream_https_port is None else lan_stream_https_port
            http_port = DEFAULT_LAN_STREAM_HTTP_PORT if lan_stream_http_port is None else lan_stream_http_port
            tcp_ports, udp_ports = lan_stream_ports(
                https_port=https_port,
                http_port=http_port,
                profile=lan_stream_profile,
                tcp_ports=lan_stream_tcp_ports,
                udp_ports=lan_stream_udp_ports,
            )
            explicit_ports = lan_stream_tcp_ports is not None or lan_stream_udp_ports is not None
        else:
            if lan_stream_host is not None:
                raise ValueError("lan_stream_host requires mode='lan_stream'")
            if lan_stream_https_port is not None or lan_stream_http_port is not None:
                raise ValueError("lan_stream ports require mode='lan_stream'")
            if lan_stream_tcp_ports is not None or lan_stream_udp_ports is not None:
                raise ValueError("lan_stream ports require mode='lan_stream'")
            if lan_stream_profile != "moonlight":
                raise ValueError("lan_stream_profile requires mode='lan_stream'")
            https_port = None
            http_port = None
            tcp_ports = None
            udp_ports = None
            explicit_ports = False
        self.target_pid = target_pid
        self.endpoints = endpoints
        self.mode = mode
        self.lan_stream_host = lan_stream_host
        self.lan_stream_https_port = https_port
        self.lan_stream_http_port = http_port
        self.lan_stream_profile = lan_stream_profile
        self.lan_stream_tcp_ports = tcp_ports
        self.lan_stream_udp_ports = udp_ports
        self._lan_explicit_ports = explicit_ports
        self.namespace_ids = namespace_ids
        self.launch_id = launch_id
        suffix = re.sub(r"[^a-zA-Z0-9_-]", "-", str(launch_id or "run"))[:40]
        self.unit = f"couchmix-network-{os.getpid()}-{suffix}-{secrets.token_hex(4)}" if scope else None
        self.process = None
        self.channel = None
        self.error = None
        self._stats = {}
        self._lock = threading.RLock()
        self._closed = False
        self._ready = False
        self._reaped = False

    def start(self, timeout=10.0):
        with self._lock:
            if self._closed or self.process is not None:
                raise RuntimeError("network session already started or closed")
            parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            self.channel = parent
            worker_flag = "--lan-worker" if self.mode == "lan_stream" else "--worker"
            command = [sys.executable, os.path.abspath(__file__), worker_flag,
                       str(child.fileno()), str(os.getpid())]
            if self.mode == "lan_stream":
                if self._lan_explicit_ports:
                    command += [
                        "--lan-tcp-ports", ",".join(str(p) for p in self.lan_stream_tcp_ports),
                        "--lan-udp-ports", ",".join(str(p) for p in self.lan_stream_udp_ports),
                    ]
                elif self.lan_stream_profile != "moonlight":
                    command += ["--lan-profile", self.lan_stream_profile]
                else:
                    command += ["--lan-https-port", str(self.lan_stream_https_port),
                                "--lan-http-port", str(self.lan_stream_http_port)]
            if self.unit:
                command = ["systemd-run", "--user", "--scope", "--quiet", f"--unit={self.unit}",
                           "-pMemoryMax=128M", "-pMemorySwapMax=0", "-pTasksMax=16",
                           "-pCPUWeight=25", "-pTimeoutStopSec=2s", "--", *command]
            try:
                self.process = subprocess.Popen(
                    command, pass_fds=(child.fileno(),),
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, start_new_session=True)
            except Exception:
                parent.close()
                self.channel = None
                raise
            finally:
                child.close()
            parent.settimeout(timeout)
        try:
            if self.mode == "lan_stream":
                payload = {"pid": self.target_pid, "host": self.lan_stream_host,
                           "https_port": self.lan_stream_https_port,
                           "http_port": self.lan_stream_http_port,
                           "profile": self.lan_stream_profile,
                           "tcp_ports": list(self.lan_stream_tcp_ports) if self._lan_explicit_ports else None,
                           "udp_ports": list(self.lan_stream_udp_ports) if self._lan_explicit_ports else None,
                           "namespace_ids": self.namespace_ids, "launch_id": self.launch_id,
                           "timeout": timeout}
            else:
                payload = {"pid": self.target_pid, "endpoints": self.endpoints,
                           "namespace_ids": self.namespace_ids, "launch_id": self.launch_id,
                           "timeout": timeout}
            _send(parent, payload)
            result = _receive(parent)
            if result.get("event") != "ready":
                raise RuntimeError(result.get("error", "network setup failed"))
            with self._lock:
                if self._closed:
                    raise RuntimeError("network launch was cancelled")
                parent.setblocking(False)
                self._ready = True
                return self
        except Exception as exc:
            self.error = str(exc) or "network_setup_failed"
            self.close()
            raise RuntimeError(self.error) from exc

    def _drain(self):
        if self.channel is None or not self._ready:
            return
        while True:
            try:
                event = _receive(self.channel)
            except BlockingIOError:
                return
            except (EOFError, OSError, ValueError):
                return
            if event.get("event") == "error":
                self.error = event.get("error", "network worker failed")
            elif event.get("event") == "stats":
                self._stats = event.get("stats", {})

    def alive(self):
        with self._lock:
            self._drain()
            alive = self.process is not None and self.process.poll() is None and not self._closed
            if not alive and not self._closed and self.process is not None and self.error is None:
                self.error = "network worker exited"
            return alive

    def stats(self):
        with self._lock:
            self._drain()
            return dict(self._stats)

    def close(self):
        with self._lock:
            if self._closed and self._reaped:
                return
            self._closed = True
            if self.channel is not None:
                try:
                    self.channel.settimeout(.1)
                    _send(self.channel, {"cmd": "close"})
                except OSError:
                    pass
                self.channel.close()
                self.channel = None
            reap_error = None
            if self.process is not None:
                try:
                    try:
                        self.process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(self.process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        self.process.wait(timeout=1)
                except (OSError, subprocess.TimeoutExpired) as exc:
                    reap_error = exc
            if self.unit and self.process is not None:
                # A successfully exited worker should already have reaped its
                # backend. Kill the whole scope as well to cover worker death.
                subprocess.run(["systemctl", "--user", "kill", "--kill-whom=all",
                                "--signal=SIGKILL", self.unit + ".scope"],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=1)
                subprocess.run(["systemctl", "--user", "stop", self.unit + ".scope"],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=2.5)
                status = subprocess.run(["systemctl", "--user", "show", "--property=LoadState",
                                         "--property=ActiveState", self.unit + ".scope"],
                                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, timeout=1)
                if status.returncode:
                    raise RuntimeError("could not confirm network scope teardown")
                properties = dict(line.split(b"=", 1) for line in status.stdout.splitlines()
                                  if b"=" in line)
                # A completed transient scope may already be garbage-collected.
                # Its machine-readable state comes from a reachable manager;
                # never mistake an English bus/manager error for an absent unit.
                if properties.get(b"LoadState") not in (b"loaded", b"not-found"):
                    raise RuntimeError("could not confirm network scope teardown")
                if properties.get(b"ActiveState") not in (b"inactive", b"failed"):
                    raise RuntimeError("network scope has not exited")
                # Killing the scope can finish a previously stuck worker.
                if reap_error is not None:
                    self.process.wait(timeout=1)
            elif self.process is not None:
                if reap_error is not None:
                    raise RuntimeError("could not reap network worker") from reap_error
                if self.process.returncode not in (0, CLEAN_ERROR_EXIT):
                    # Private control/exit descriptors make children shut down
                    # on worker death, but only its normal exit confirms reap.
                    # The caller must keep the game stopped when this fails.
                    raise RuntimeError("network worker exited before confirming teardown")
            self._reaped = True

    revoke = close


class _Worker:
    def __init__(self, channel, config):
        import dns.flags
        import dns.message
        import dns.rcode
        import dns.rdataclass
        import dns.rdatatype
        import dns.rrset
        from runner.network_policy import canonical_endpoints, canonical_host
        from runner.network_linux import NetworkBackend
        self.dns = dns
        self.canonical_host = canonical_host
        self.channel = channel
        self.config = config
        self.endpoints = canonical_endpoints({"net": {"endpoints": config["endpoints"]}})
        self.route_monitor = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, socket.NETLINK_ROUTE)
        self.route_monitor.bind((0, 0x51))  # link, IPv4 address, IPv4 route multicast groups
        self.route_monitor.setblocking(False)
        self.snapshot = HostSnapshot.read()
        self.policy = NetworkPolicy(self.endpoints, self.snapshot.blocked)
        self.backend = NetworkBackend(config["pid"], namespace_ids=config.get("namespace_ids"),
                                      generation=1, setup_timeout=3)
        self.selector = selectors.DefaultSelector()
        self.selector.register(self.route_monitor, selectors.EVENT_READ, ("route", None))
        self.resolving = {}  # host -> process, deadline, output bytearray
        self.waiters = {}  # host -> [(query, client, UDP peer or None)]
        self.clients = {}  # TCP socket -> {input, output, deadline, needed}
        self.retry_at = {}
        self.closed = False
        self.counts = {"dns_queries": 0, "dns_refused": 0, "dns_failures": 0}
        self.last_snapshot = time.monotonic()
        self.last_stats = time.monotonic()

    def start(self):
        self.backend.start()
        self.channel.setblocking(False)
        self.selector.register(self.channel, selectors.EVENT_READ, ("control", None))
        for name in ("dns_udp", "dns_tcp"):
            self.selector.register(getattr(self.backend, name), selectors.EVENT_READ, (name, None))
        # Bound startup independently of the number of declarations. Endpoints
        # not reached in this budget are resolved lazily after launch.
        deadline = time.monotonic() + min(4, max(.1, self.config.get("timeout", 10) - 5))
        todo = list(sorted(self.policy.hosts))
        while (todo or self.resolving) and time.monotonic() < deadline:
            while todo and len(self.resolving) < 2:
                self._resolve(todo.pop(0))
            self._step(min(.1, max(0, deadline - time.monotonic())))
        _send(self.channel, {"event": "ready"})

    def _resolve(self, host):
        if host in self.resolving:
            return True
        if len(self.resolving) >= 2 or time.monotonic() < self.retry_at.get(host, 0):
            return False
        proc = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--resolve", host,
                                 str(os.getpid())], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        os.set_blocking(proc.stdout.fileno(), False)
        self.resolving[host] = (proc, time.monotonic() + RESOLVE_TIMEOUT, bytearray())
        self.selector.register(proc.stdout, selectors.EVENT_READ, ("resolver", host))
        return True

    def _finish_resolution(self, host, success=True):
        proc, deadline, output = self.resolving.pop(host)
        self.selector.unregister(proc.stdout)
        proc.stdout.close()
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=1)
        result = None
        if success:
            try:
                result = json.loads(output)
            except (ValueError, UnicodeError):
                pass
        if result and "addresses" in result:
            try:
                self.policy.store(host, result["addresses"], float(result["ttl"]))
            except (TypeError, ValueError, KeyError):
                result = None
            else:
                # A failed update is fatal, including a backend ValueError. Never
                # answer from memory when publication to the kernel failed.
                self.backend.update_endpoints(self.policy.tuples())
        if not result or "addresses" not in result:
            self.counts["dns_failures"] += 1
        self.retry_at[host] = time.monotonic() + (1 if self.policy.lookup(host) else 5)
        for query, client, peer in self.waiters.pop(host, []):
            self._answer(query, host, client, peer)

    def _response(self, query, code=0):
        response = self.dns.message.make_response(query)
        response.flags |= self.dns.flags.RA
        response.flags &= ~self.dns.flags.AD
        response.set_rcode(code)
        return response

    def _write_response(self, response, query, client, peer):
        if peer is None and client not in self.clients:
            return
        limit = MAX_WIRE if peer is None else min(1232, max(512, query.payload or 512))
        wire = response.to_wire(max_size=limit, prefer_truncation=True)
        if peer is not None:
            try:
                client.sendto(wire, peer)
            except (BlockingIOError, OSError):
                pass
        else:
            state = self.clients[client]
            state["output"] = bytearray(struct.pack("!H", len(wire)) + wire)
            try:
                self.selector.modify(client, selectors.EVENT_WRITE, ("client", None))
            except KeyError:
                self.selector.register(client, selectors.EVENT_WRITE, ("client", None))

    def _answer(self, query, host, client, peer):
        record = self.policy.lookup(host)
        response = self._response(query, 0 if record else self.dns.rcode.SERVFAIL)
        if record:
            addresses, remaining = record
            response.answer.append(self.dns.rrset.from_text_list(
                query.question[0].name, int(remaining), "IN", "A", addresses))
        self._write_response(response, query, client, peer)

    def _query(self, wire, client, peer):
        self.counts["dns_queries"] += 1
        try:
            query = self.dns.message.from_wire(wire, ignore_trailing=False)
        except Exception:
            if peer is None and client is not None:
                self._drop_client(client)
            return
        if (query.flags & self.dns.flags.QR or query.opcode() != 0
                or len(query.question) != 1):
            # Not a supported query. In particular, make_response() refuses QR
            # packets, and echoing many questions could exceed response bounds.
            if peer is None and client is not None:
                self._drop_client(client)
            return
        question = query.question[0]
        try:
            host = self.canonical_host(question.name.to_text(omit_final_dot=True))
        except ValueError:
            host = None
        if (host not in self.policy.hosts or question.rdclass != self.dns.rdataclass.IN
                or question.rdtype not in (self.dns.rdatatype.A, self.dns.rdatatype.AAAA)):
            self.counts["dns_refused"] += 1
            self._write_response(self._response(query, self.dns.rcode.REFUSED), query, client, peer)
        elif question.rdtype == self.dns.rdatatype.AAAA:
            self._write_response(self._response(query), query, client, peer)
        elif self.policy.lookup(host):
            self._answer(query, host, client, peer)
        elif sum(map(len, self.waiters.values())) < MAX_WAITERS and self._resolve(host):
            self.waiters.setdefault(host, []).append((query, client, peer))
        else:
            self._write_response(self._response(query, self.dns.rcode.SERVFAIL), query, client, peer)

    def _drop_client(self, client):
        self.clients.pop(client, None)
        try:
            self.selector.unregister(client)
        except KeyError:
            pass
        client.close()
        for host in list(self.waiters):
            self.waiters[host] = [w for w in self.waiters[host] if w[1] is not client]

    def _client_io(self, client, mask):
        state = self.clients[client]
        if mask & selectors.EVENT_WRITE:
            sent = client.send(state["output"])
            del state["output"][:sent]
            if not state["output"]:
                state["deadline"] = time.monotonic() + DNS_CLIENT_TIMEOUT
                self.selector.modify(client, selectors.EVENT_READ, ("client", None))
                self._dispatch_client(client)
            return
        chunk = client.recv(MAX_WIRE + 2 - len(state["input"]))
        if not chunk:
            self._drop_client(client)
            return
        state["input"].extend(chunk)
        self._dispatch_client(client)

    def _dispatch_client(self, client):
        state = self.clients[client]
        data = state["input"]
        if len(data) < 2:
            return
        length = struct.unpack("!H", data[:2])[0]
        if not 12 <= length <= MAX_WIRE:
            self._drop_client(client)
        elif len(data) >= length + 2:
            # Stop reading while a resolver owns the request. A zero mask isn't
            # supported by selectors; unregister until the answer is available.
            self.selector.unregister(client)
            wire = bytes(data[2:length + 2])
            del data[:length + 2]
            self._query(wire, client, None)

    def _step(self, timeout=.2):
        for key, mask in self.selector.select(timeout):
            kind, host = key.data
            obj = key.fileobj
            if kind == "control":
                message = _receive(self.channel)
                if message.get("cmd") == "close":
                    raise EOFError("network session revoked")
            elif kind == "route":
                self.route_monitor.recv(65536)
                if HostSnapshot.read().signature != self.snapshot.signature:
                    raise RuntimeError("host_network_changed")
            elif kind == "resolver":
                proc, deadline, output = self.resolving[host]
                chunk = os.read(proc.stdout.fileno(), 32769)
                output.extend(chunk)
                if len(output) > 32768 or not chunk:
                    self._finish_resolution(host, len(output) <= 32768)
            elif kind == "dns_udp":
                data, peer = obj.recvfrom(MAX_WIRE + 1)
                if len(data) <= MAX_WIRE and peer[0] == "127.0.0.1":
                    self._query(data, obj, peer)
            elif kind == "dns_tcp":
                client, peer = obj.accept()
                client.setblocking(False)
                if len(self.clients) >= MAX_DNS_CLIENTS or peer[0] != "127.0.0.1":
                    client.close()
                    continue
                self.clients[client] = {"input": bytearray(), "output": bytearray(),
                                        "deadline": time.monotonic() + DNS_CLIENT_TIMEOUT}
                self.selector.register(client, selectors.EVENT_READ, ("client", None))
            elif kind == "client":
                try:
                    self._client_io(obj, mask)
                except (OSError, ValueError):
                    self._drop_client(obj)
        now = time.monotonic()
        for host, (_, deadline, _) in list(self.resolving.items()):
            if now >= deadline:
                self._finish_resolution(host, False)
        for client, state in list(self.clients.items()):
            if now >= state["deadline"]:
                self._drop_client(client)

    def run(self):
        while True:
            self._step()
            error = self.backend.poll()
            if error or not self.backend.alive():
                raise RuntimeError(error or "network backend exited")
            now = time.monotonic()
            if now - self.last_snapshot >= 5:
                current = HostSnapshot.read()
                if current.signature != self.snapshot.signature:
                    raise RuntimeError("host_network_changed")
                self.last_snapshot = now
            for host in sorted(self.policy.hosts):
                record = self.policy.lookup(host)
                if not record or record[1] <= 10:
                    self._resolve(host)
            if now - self.last_stats >= 1:
                try:
                    _send(self.channel, {"event": "stats", "stats": {
                        **self.counts, "address_grants": len(self.policy.tuples()),
                        "dns_pending": len(self.resolving)}})
                except BlockingIOError:
                    pass
                self.last_stats = now

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            for host in list(self.resolving):
                proc, _, _ = self.resolving.pop(host)
                if proc.poll() is None:
                    proc.kill()
                try:
                    proc.wait(timeout=1)
                finally:
                    proc.stdout.close()
        finally:
            try:
                self.backend.close()
            finally:
                for client in list(self.clients):
                    self._drop_client(client)
                self.selector.close()
                self.route_monitor.close()


class LanStreamNetwork(NetworkSession):
    """Dedicated disposable LAN stream worker for console-owned LAN streaming
    runtimes (couchmix-moonlight and couchmix-chiaki).

    Pins the jail's network namespace to one paired host IPv4 address on the
    profile's streaming ports with no DNS, no loopback, no gateway, no other
    LAN hosts, and no public internet.
    """

    def __init__(self, target_pid, host, *, namespace_ids=None, launch_id=None, scope=False,
                 https_port=DEFAULT_LAN_STREAM_HTTPS_PORT,
                 http_port=DEFAULT_LAN_STREAM_HTTP_PORT,
                 profile="moonlight",
                 tcp_ports=None,
                 udp_ports=None):
        super().__init__(
            target_pid,
            (),
            namespace_ids=namespace_ids,
            launch_id=launch_id,
            scope=scope,
            mode="lan_stream",
            lan_stream_host=host,
            lan_stream_https_port=https_port,
            lan_stream_http_port=http_port,
            lan_stream_profile=profile,
            lan_stream_tcp_ports=tcp_ports,
            lan_stream_udp_ports=udp_ports,
        )
        self.host = self.lan_stream_host
        self.https_port = self.lan_stream_https_port
        self.http_port = self.lan_stream_http_port
        self.profile = self.lan_stream_profile
        self.tcp_ports = self.lan_stream_tcp_ports
        self.udp_ports = self.lan_stream_udp_ports


LanStreamSession = LanStreamNetwork


class _LanWorker:
    def __init__(self, channel, config):
        from runner.network_linux import LanStreamBackend
        self.channel = channel
        self.config = config
        self.host = validate_lan_stream_host(config.get("host"))
        self.https_port = config.get("https_port", DEFAULT_LAN_STREAM_HTTPS_PORT)
        self.http_port = config.get("http_port", DEFAULT_LAN_STREAM_HTTP_PORT)
        self.profile = config.get("profile", "moonlight")
        cfg_tcp = config.get("tcp_ports")
        cfg_udp = config.get("udp_ports")
        self.tcp_ports, self.udp_ports = lan_stream_ports(
            https_port=self.https_port,
            http_port=self.http_port,
            profile=self.profile,
            tcp_ports=cfg_tcp,
            udp_ports=cfg_udp,
        )
        self.route_monitor = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, socket.NETLINK_ROUTE)
        self.route_monitor.bind((0, 0x51))
        self.route_monitor.setblocking(False)
        self.snapshot = HostSnapshot.read()
        self.backend = LanStreamBackend(config["pid"], self.host,
                                        namespace_ids=config.get("namespace_ids"),
                                        generation=1, setup_timeout=3,
                                        https_port=self.https_port,
                                        http_port=self.http_port,
                                        profile=self.profile,
                                        tcp_ports=cfg_tcp,
                                        udp_ports=cfg_udp)
        self.selector = selectors.DefaultSelector()
        self.selector.register(self.route_monitor, selectors.EVENT_READ, ("route", None))
        self.closed = False
        self.last_snapshot = time.monotonic()
        self.last_stats = time.monotonic()

    def start(self):
        self.backend.start()
        self.channel.setblocking(False)
        self.selector.register(self.channel, selectors.EVENT_READ, ("control", None))
        _send(self.channel, {"event": "ready"})

    def _step(self, timeout=.2):
        for key, _mask in self.selector.select(timeout):
            kind, _ = key.data
            if kind == "control":
                message = _receive(self.channel)
                if message.get("cmd") == "close":
                    raise EOFError("lan_stream session revoked")
            elif kind == "route":
                self.route_monitor.recv(65536)
                if HostSnapshot.read().signature != self.snapshot.signature:
                    raise RuntimeError("host_network_changed")

    def run(self):
        while True:
            self._step()
            error = self.backend.poll()
            if error or not self.backend.alive():
                raise RuntimeError(error or "lan_stream backend exited")
            now = time.monotonic()
            if now - self.last_snapshot >= 5:
                if HostSnapshot.read().signature != self.snapshot.signature:
                    raise RuntimeError("host_network_changed")
                self.last_snapshot = now
            if now - self.last_stats >= 1:
                try:
                    _send(self.channel, {"event": "stats", "stats": {
                        "mode": "lan_stream",
                        "host": self.host,
                        "tcp_ports": list(self.tcp_ports),
                        "udp_ports": list(self.udp_ports),
                    }})
                except BlockingIOError:
                    pass
                self.last_stats = now

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.backend.close()
        finally:
            self.selector.close()
            self.route_monitor.close()


def _parse_lan_worker_ports(args):
    https_port = None
    http_port = None
    profile = None
    tcp_ports = None
    udp_ports = None
    i = 0
    while i < len(args):
        flag = args[i]
        if i + 1 >= len(args):
            return None, None, None, None, None, False
        if flag == "--lan-https-port":
            try:
                https_port = int(args[i + 1])
            except ValueError:
                return None, None, None, None, None, False
        elif flag == "--lan-http-port":
            try:
                http_port = int(args[i + 1])
            except ValueError:
                return None, None, None, None, None, False
        elif flag == "--lan-profile":
            profile = args[i + 1]
        elif flag == "--lan-tcp-ports":
            try:
                tcp_ports = [int(p) for p in args[i + 1].split(",") if p]
            except ValueError:
                return None, None, None, None, None, False
        elif flag == "--lan-udp-ports":
            try:
                udp_ports = [int(p) for p in args[i + 1].split(",") if p]
            except ValueError:
                return None, None, None, None, None, False
        else:
            return None, None, None, None, None, False
        i += 2
    return https_port, http_port, profile, tcp_ports, udp_ports, True


def _main():
    if len(sys.argv) < 4:
        return 2
    if sys.argv[1] == "--resolve":
        if len(sys.argv) != 4:
            return 2
        _resolver(sys.argv[2], int(sys.argv[3]))
        return 0
    if sys.argv[1] == "--worker":
        if len(sys.argv) != 4:
            return 2
        cli_https_port = cli_http_port = cli_profile = cli_tcp_ports = cli_udp_ports = None
    elif sys.argv[1] == "--lan-worker":
        cli_https_port, cli_http_port, cli_profile, cli_tcp_ports, cli_udp_ports, ok = _parse_lan_worker_ports(sys.argv[4:])
        if not ok:
            return 2
    else:
        return 2
    # start() is normally called from a short-lived supervisor launch thread.
    # PR_SET_PDEATHSIG observes that thread's lifetime, not the whole supervisor,
    # so the private control socket's EOF is the top worker's lifetime signal.
    # Our resolver/helper children are created by this persistent main thread.
    _limits(preserve_transport_hard=True)
    channel = socket.socket(fileno=int(sys.argv[2]))
    channel.settimeout(5)
    worker = None
    try:
        config = _receive(channel)
        if sys.argv[1] == "--lan-worker":
            if cli_https_port is not None:
                config.setdefault("https_port", cli_https_port)
            if cli_http_port is not None:
                config.setdefault("http_port", cli_http_port)
            if cli_profile is not None:
                config.setdefault("profile", cli_profile)
            if cli_tcp_ports is not None:
                config.setdefault("tcp_ports", cli_tcp_ports)
            if cli_udp_ports is not None:
                config.setdefault("udp_ports", cli_udp_ports)
        worker_cls = _LanWorker if sys.argv[1] == "--lan-worker" else _Worker
        worker = worker_cls(channel, config)
        worker.start()
        worker.run()
    except EOFError:
        return 0
    except Exception as exc:
        try:
            _send(channel, {"event": "error", "error": str(exc)[:512]})
        except OSError:
            pass
        return CLEAN_ERROR_EXIT
    finally:
        if worker is not None:
            worker.close()
        channel.close()


if __name__ == "__main__":
    raise SystemExit(_main())
