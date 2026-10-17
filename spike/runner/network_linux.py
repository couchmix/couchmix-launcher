"""Linux plumbing for one granted game network (see docs/NETWORK.md).

Only the disposable helper joins namespaces. The caller and slirp retain the
host network namespace; the game receives neither their sockets nor capabilities.
The helper uses libnftables in-process: exec after setns would lose its caps.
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
import signal
import socket
import struct
import subprocess
import sys
import time

DNS_ADDRESS = "127.0.0.53"
TAP_NAME = "cmx0"
TAP_ADDRESS = "10.0.2.100"
GATEWAY = "10.0.2.2"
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


class NetworkError(RuntimeError):
    """A fail-closed network setup or control failure."""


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
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=0.4)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    process.wait(timeout=1)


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
        self._exit_fd = self._pidfd = None
        self._closed = False
        self._sequence = 0
        self._error = None

    def start(self):
        if self._closed or self._helper is not None:
            raise NetworkError("network backend already started or closed")
        netfd = ownerfd = child = tapfd = None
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
            message, fds = _receive(self._control, 3)
            if message != {"ready": self.generation}:
                for fd in fds:
                    os.close(fd)
                raise NetworkError("invalid network helper readiness")
            tapfd, udpfd, tcpfd = fds
            self.dns_udp = socket.socket(fileno=udpfd)
            self.dns_tcp = socket.socket(fileno=tcpfd)
            self.dns_udp.setblocking(False)
            self.dns_tcp.setblocking(False)
            self._start_transport(tapfd)
            os.close(tapfd)
            tapfd = None
            if not self.alive():
                raise NetworkError(self._error or "network helper exited")
            return self
        except BaseException:
            self.close()
            raise
        finally:
            if child is not None:
                child.close()
            for fd in (netfd, ownerfd, tapfd):
                if fd is not None:
                    os.close(fd)

    def _start_transport(self, tapfd):
        from runner import jail
        ready_r, ready_w = os.pipe2(os.O_CLOEXEC)
        exit_r, self._exit_fd = os.pipe2(os.O_CLOEXEC)
        filterfd = None
        try:
            filterfd = jail.seccomp_filter_fd()
            argv = ["bwrap", "--unshare-user", "--unshare-pid", "--unshare-ipc",
                    "--unshare-uts", "--disable-userns", "--assert-userns-disabled",
                    "--die-with-parent", "--new-session", "--cap-drop", "ALL",
                    "--ro-bind", "/usr", "/usr", "--proc", "/proc", "--dev", "/dev",
                    "--tmpfs", "/tmp", "--dir", "/etc", "--clearenv",
                    "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "LANG", "C",
                    "--seccomp", str(filterfd)]
            for path in ("/bin", "/sbin", "/lib", "/lib64"):
                if os.path.islink(path):
                    argv += ["--symlink", os.readlink(path), path]
                elif os.path.exists(path):
                    argv += ["--ro-bind", path, path]
            if os.path.isfile("/etc/ld.so.cache"):
                argv += ["--ro-bind", "/etc/ld.so.cache", "/etc/ld.so.cache"]
            argv += ["--", "slirp4netns", "--netns-type=tapfd", "--disable-host-loopback",
                     "--disable-dns", "--mtu=1500", f"--ready-fd={ready_w}",
                     f"--exit-fd={exit_r}", str(tapfd)]
            self._transport = subprocess.Popen(
                [sys.executable, os.path.abspath(__file__), "--transport", *argv],
                pass_fds=(tapfd, ready_w, exit_r, filterfd), stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            os.close(ready_w)
            ready_w = None
            os.close(exit_r)
            exit_r = None
            if not select.select([ready_r], [], [], self.setup_timeout)[0] or os.read(ready_r, 1) != b"1":
                raise NetworkError("slirp4netns failed to become ready")
        finally:
            for fd in (ready_r, ready_w, exit_r, filterfd):
                if fd is not None:
                    os.close(fd)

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
        # Closing the only exit writer also stops slirp after abrupt worker death.
        if self._exit_fd is not None:
            os.close(self._exit_fd)
            self._exit_fd = None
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


def _check_c(result, operation):
    if result < 0:
        code = ctypes.get_errno()
        raise OSError(code, operation + ": " + os.strerror(code))


def _setns(fd, kind):
    libc = ctypes.CDLL(None, use_errno=True)
    _check_c(libc.setns(fd, kind), "setns")


def _limits():
    resource.setrlimit(resource.RLIMIT_NOFILE, (256, 256))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_AS, (128 << 20, 128 << 20))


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


def _attribute(kind, value):
    size = 4 + len(value)
    return struct.pack("HH", size, kind) + value + b"\x00" * ((-size) % 4)


def _configure_tap():
    tun = os.open("/dev/net/tun", os.O_RDWR | os.O_CLOEXEC)
    try:
        fcntl.ioctl(tun, 0x400454CA, struct.pack("16sH22x", TAP_NAME.encode(), 0x1002))
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as control:
            def ifreq(name, tail):
                return name.encode().ljust(16, b"\x00") + tail.ljust(24, b"\x00")
            for name in ("lo", TAP_NAME):
                flags = fcntl.ioctl(control, 0x8913, ifreq(name, b""))  # SIOCGIFFLAGS
                current = struct.unpack_from("H", flags, 16)[0]
                fcntl.ioctl(control, 0x8914, ifreq(name, struct.pack("H", current | 1)))
            for operation, address in ((0x8916, TAP_ADDRESS), (0x891C, "255.255.255.0")):
                fcntl.ioctl(control, operation, ifreq(TAP_NAME, struct.pack("H", socket.AF_INET) +
                                                    b"\x00\x00" + socket.inet_aton(address)))
            fcntl.ioctl(control, 0x8922, ifreq(TAP_NAME, struct.pack("i", 1500)))
        # RTM_NEWROUTE, main table, static unicast default route via slirp.
        with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 0) as route:
            route.settimeout(1)
            body = struct.pack("BBBBBBBBI", socket.AF_INET, 0, 0, 0, 254, 4, 0, 1, 0)
            body += _attribute(5, socket.inet_aton(GATEWAY))
            body += _attribute(4, struct.pack("I", socket.if_nametoindex(TAP_NAME)))
            _netlink(route, 24, 0x600, body)  # NLM_F_CREATE | NLM_F_EXCL
        return tun
    except BaseException:
        os.close(tun)
        raise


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
        descriptors.append(_configure_tap())
        for kind in (socket.SOCK_DGRAM, socket.SOCK_STREAM):
            dns = socket.socket(socket.AF_INET, kind)
            sockets.append(dns)
            dns.bind((DNS_ADDRESS, 53))
            if kind == socket.SOCK_STREAM:
                dns.listen(16)
            descriptors.append(dns.fileno())
        _restrict_helper()
        _send(control, {"ready": generation}, descriptors)
        os.close(descriptors[0])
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
        if descriptors:
            os.close(descriptors[0])
        if nft is not None:
            nft.close()
        control.close()
        os.close(pidfd)


if __name__ == "__main__":
    if len(sys.argv) == 7 and sys.argv[1] == "--helper":
        _helper(*(int(value) for value in sys.argv[2:]))
    elif len(sys.argv) > 2 and sys.argv[1] == "--transport":
        _limits()
        os.execvp(sys.argv[2], sys.argv[2:])
    else:
        raise SystemExit("private network helper; launch through NetworkBackend")
