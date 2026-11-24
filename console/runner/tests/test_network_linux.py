"""Host-independent checks for the Linux backend's trusted control boundary."""

import ctypes
import fcntl
import json
import os
import resource
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from runner import network as network_mod
from runner import network_linux
from runner.network_linux import (GATEWAY, PASTA_ENV, PASTA_RLIMIT_AS,
                                  PASTA_RLIMIT_NOFILE, TAP_ADDRESS, TAP_MTU,
                                  TAP_NAME, TAP_NETMASK, NetworkBackend,
                                  NetworkError, _endpoints, _initial_rules,
                                  _pasta_command, _receive, _replace_rules,
                                  _send, _stop, _wait_for_pidfile)


def _read_all(fd, limit=65536):
    chunks = []
    total = 0
    while total < limit:
        chunk = os.read(fd, min(4096, limit - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)


def _kill_process_group(proc):
    if proc is None:
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass


class NetworkBackendProtocolTests(unittest.TestCase):
    def test_forbidden_and_malformed_destinations(self):
        for address in ("127.0.0.1", "10.0.0.1", "100.64.0.1", "169.254.169.254",
                        "0.0.0.0", "224.1.2.3", "::1", "example.com", "1.1.1.1; accept"):
            with self.subTest(address=address), self.assertRaises(NetworkError):
                _endpoints([(address, "tcp", 443, 30)])
        for value in (("1.1.1.1", "icmp", 443, 30), ("1.1.1.1", "tcp", True, 30),
                      ("1.1.1.1", "tcp", 443, float("nan")), ("1.1.1.1", "tcp", 443, 61),
                      ("1.1.1.1", "tcp", 443, 0)):
            with self.subTest(value=value), self.assertRaises(NetworkError):
                _endpoints([value])

    def test_tuple_dedup_and_expiry_never_rounds_up(self):
        self.assertEqual(_endpoints([("1.1.1.1", "tcp", 443, 1.2349),
                                     ("1.1.1.1", "tcp", 443, 0.4)]),
                         [("1.1.1.1", "tcp", 443, 1234)])
        self.assertEqual(_endpoints([("1.1.1.1", "tcp", 443, 0.0001)]), [])
        with self.assertRaises(NetworkError):
            _endpoints([("1.1.1.1", "tcp", 443, 30)] * 1025)

    def test_refresh_preserves_gate_and_connection_accounting(self):
        rules = _replace_rules([("1.1.1.1", "tcp", 443, 1.2349)])
        self.assertIn("1.1.1.1 . 443 timeout 1234ms", rules)
        self.assertIn("flush set inet couchmix udp4", rules)
        self.assertNotIn("active", rules)
        self.assertNotIn("chain", rules)
        initial = _initial_rules(123)
        # Local DNS and game IPC must not allocate unbounded conntrack records.
        self.assertIn('raw_output oifname "lo" notrack', initial)
        self.assertIn('raw_input iifname "lo" notrack', initial)
        self.assertEqual(initial.count("ct count over 64 drop"), 1)
        self.assertLess(initial.index("output jump gate"), initial.index("output ct mark 123"))
        self.assertLess(initial.index("input jump gate"), initial.index("input ct mark 123"))

    def test_descriptor_handoff_and_excess_descriptors_are_closed(self):
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        readfd, writefd = os.pipe()
        try:
            _send(left, {"ready": 7}, [readfd])
            message, fds = _receive(right, 1)
            self.assertEqual(message, {"ready": 7})
            self.assertFalse(os.get_inheritable(fds[0]))
            os.write(writefd, b"x")
            self.assertEqual(os.read(fds[0], 1), b"x")
            os.close(fds[0])
            _send(left, {"ready": 7}, [readfd])
            with self.assertRaises(NetworkError):
                _receive(right, 0)
        finally:
            left.close()
            right.close()
            os.close(readfd)
            os.close(writefd)

    def test_identity_and_generation_validation(self):
        for pid in (0, -1, "12", True):
            with self.assertRaises(ValueError):
                NetworkBackend(pid)
        for generation in (0, -1, 2**32, True):
            with self.assertRaises(ValueError):
                NetworkBackend(1, generation=generation)
        backend = NetworkBackend(1)
        backend.close()
        backend.close()
        with self.assertRaises(NetworkError):
            backend.start()

    def test_delayed_publication_cannot_renew_address_lifetime(self):
        values = [("1.1.1.1", "tcp", 443, 1.5)]
        rules = _replace_rules(values, published_at=10, now=11)
        self.assertIn("timeout 500ms", rules)
        self.assertNotIn("add element", _replace_rules(values, published_at=10, now=12))
        with self.assertRaises(NetworkError):
            _replace_rules(values, published_at=13, now=12)

    def test_pasta_command_locks_down_forwarding_and_host_mapping(self):
        cmd = _pasta_command(4242, "/tmp/pasta.pid")
        self.assertEqual(cmd[0], "pasta")
        self.assertEqual(cmd[-1], "4242")
        self.assertEqual(TAP_MTU, 65520)
        for flag in ("--foreground", "--quiet", "--ipv4-only", "--config-net",
                     "--no-map-gw", "--no-splice", "--no-netns-quit",
                     "--no-dhcp", "--no-ndp", "--no-dhcpv6", "--no-ra", "--no-icmp"):
            self.assertIn(flag, cmd)
        pairs = list(zip(cmd, cmd[1:]))
        for pair in (("--interface", "lo"),
                     ("--ns-ifname", TAP_NAME),
                     ("--address", TAP_ADDRESS),
                     ("--netmask", TAP_NETMASK),
                     ("--gateway", GATEWAY),
                     ("--mtu", str(TAP_MTU)),
                     ("--tcp-ports", "none"),
                     ("--tcp-ns", "none"),
                     ("--udp-ports", "none"),
                     ("--udp-ns", "none"),
                     ("--map-host-loopback", "none"),
                     ("--map-guest-addr", "none"),
                     ("--pid", "/tmp/pasta.pid")):
            self.assertIn(pair, pairs)
        for bad_pid in (0, -1, "42", True):
            with self.assertRaises(ValueError):
                _pasta_command(bad_pid, "/tmp/pasta.pid")
        for bad_path in ("", None, 123):
            with self.assertRaises(ValueError):
                _pasta_command(42, bad_path)

    def test_wait_for_pidfile_readiness_and_failures(self):
        with tempfile.TemporaryDirectory() as td:
            pidfile = os.path.join(td, "pasta.pid")
            stderr_path = os.path.join(td, "pasta.stderr")
            sleeper = subprocess.Popen(["sleep", "5"], start_new_session=True)
            try:
                # Partial write without trailing newline is not ready yet.
                with open(pidfile, "wb") as f:
                    f.write(b"123")
                with open(stderr_path, "wb") as f:
                    f.write(b"startup detail line\n")
                with self.assertRaises(NetworkError) as ctx:
                    _wait_for_pidfile(sleeper, pidfile, 0.03, poll_interval=0.005,
                                      stderr_path=stderr_path)
                self.assertIn("startup detail line", str(ctx.exception))
                with open(pidfile, "wb") as f:
                    f.write(f"{sleeper.pid}\n".encode())
                self.assertEqual(_wait_for_pidfile(sleeper, pidfile, 0.2, poll_interval=0.005),
                                 sleeper.pid)
            finally:
                _kill_process_group(sleeper)
            exited = subprocess.Popen(["false"])
            exited.wait()
            with self.assertRaises(NetworkError) as ctx:
                _wait_for_pidfile(exited, os.path.join(td, "missing.pid"), 1.0,
                                  poll_interval=0.005, stderr_path=stderr_path)
            self.assertIn("exit 1", str(ctx.exception))
            self.assertIn("startup detail line", str(ctx.exception))

    def test_stop_handles_permission_error_from_apparmor(self):
        proc = mock.Mock()
        proc.pid = 999999
        proc.poll.return_value = None
        proc.wait.side_effect = subprocess.TimeoutExpired(["pasta"], 0.05)
        with mock.patch("runner.network_linux.os.killpg", side_effect=PermissionError("denied")):
            # Must not raise PermissionError or TimeoutExpired when signaling is denied.
            _stop(proc)

    @unittest.skipUnless(sys.platform == "linux", "Linux only")
    def test_start_transport_reports_missing_binary_stderr(self):
        backend = NetworkBackend(1, setup_timeout=1.0)
        with mock.patch("runner.network_linux._pasta_command",
                        return_value=["couchmix-nonexistent-pasta-binary"]):
            with self.assertRaises(NetworkError) as ctx:
                backend._start_transport(1)
        self.assertIn("couchmix-nonexistent-pasta-binary", str(ctx.exception))
        backend.close()

    @unittest.skipUnless(sys.platform == "linux", "Linux only")
    def test_worker_limits_preserve_transport_headroom_and_clamp_resolvers(self):
        self.assertEqual(network_mod.TRANSPORT_RLIMIT_AS, PASTA_RLIMIT_AS)
        self.assertEqual(network_mod.TRANSPORT_RLIMIT_NOFILE, PASTA_RLIMIT_NOFILE)
        probe = (
            "import json, os, resource, subprocess, sys; "
            "from runner import network, network_linux; "
            "network._limits(preserve_transport_hard=True); "
            "worker_as = resource.getrlimit(resource.RLIMIT_AS); "
            "worker_nofile = resource.getrlimit(resource.RLIMIT_NOFILE); "
            "worker_core = resource.getrlimit(resource.RLIMIT_CORE); "
            "t_out = subprocess.check_output([sys.executable, network_linux.__file__, "
            "'--transport', str(os.getpid()), sys.executable, '-c', "
            "'import json, os, resource; print(json.dumps({"
            "\"as\": list(resource.getrlimit(resource.RLIMIT_AS)), "
            "\"nofile\": list(resource.getrlimit(resource.RLIMIT_NOFILE)), "
            "\"core\": list(resource.getrlimit(resource.RLIMIT_CORE)), "
            "\"env\": dict(os.environ)}))'], text=True); "
            "r_out = subprocess.check_output([sys.executable, '-c', "
            "'import json, resource; from runner import network; network._limits(); "
            "print(json.dumps({"
            "\"as\": list(resource.getrlimit(resource.RLIMIT_AS)), "
            "\"nofile\": list(resource.getrlimit(resource.RLIMIT_NOFILE))}))'], text=True); "
            "print(json.dumps({'worker': {'as': list(worker_as), 'nofile': list(worker_nofile), "
            "'core': list(worker_core)}, 'transport': json.loads(t_out), 'resolver': json.loads(r_out)}))"
        )
        env = dict(os.environ,
                   COUCHMIX_SECRET_ENV="must-not-leak",
                   PYTHONPATH=os.path.dirname(os.path.dirname(os.path.abspath(network_linux.__file__))))
        result = json.loads(subprocess.check_output([sys.executable, "-c", probe], env=env, text=True))
        self.assertEqual(result["worker"]["as"][0], 128 << 20)
        self.assertEqual(result["worker"]["nofile"][0], 256)
        self.assertEqual(result["worker"]["core"], [0, 0])
        _, outer_as_hard = resource.getrlimit(resource.RLIMIT_AS)
        expected_as = PASTA_RLIMIT_AS if outer_as_hard == resource.RLIM_INFINITY else min(PASTA_RLIMIT_AS, outer_as_hard)
        _, outer_nf_hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        expected_nf = PASTA_RLIMIT_NOFILE if outer_nf_hard == resource.RLIM_INFINITY else min(PASTA_RLIMIT_NOFILE, outer_nf_hard)
        self.assertEqual(result["worker"]["as"][1], expected_as)
        self.assertEqual(result["worker"]["nofile"][1], expected_nf)
        self.assertEqual(result["transport"]["as"], [expected_as, expected_as])
        self.assertEqual(result["transport"]["nofile"], [expected_nf, expected_nf])
        self.assertEqual(result["transport"]["core"], [0, 0])
        for k, v in PASTA_ENV.items():
            self.assertEqual(result["transport"]["env"].get(k), v)
        self.assertNotIn("COUCHMIX_SECRET_ENV", result["transport"]["env"])
        # Python PEP 538 may inject LC_CTYPE=C.UTF-8 when LANG=C is passed to a Python child.
        self.assertLessEqual(set(result["transport"]["env"]) - set(PASTA_ENV), {"LC_CTYPE"})
        self.assertEqual(result["resolver"]["as"], [128 << 20, 128 << 20])
        self.assertEqual(result["resolver"]["nofile"], [256, 256])

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("pasta"), "requires Linux and pasta")
    def test_pasta_runs_through_transport_wrapper_under_worker_limits(self):
        """Regression for P0: pasta must exec cleanly through --transport after worker _limits()."""
        probe = (
            "import os, subprocess, sys; "
            "from runner import network, network_linux; "
            "network._limits(preserve_transport_hard=True); "
            "p = subprocess.run([sys.executable, network_linux.__file__, "
            "'--transport', str(os.getpid()), 'pasta', '--help'], "
            "capture_output=True, text=True, timeout=5); "
            "sys.stdout.write(p.stdout); sys.stderr.write(p.stderr); sys.exit(p.returncode)"
        )
        env = dict(os.environ, PYTHONPATH=os.path.dirname(os.path.dirname(os.path.abspath(network_linux.__file__))))
        proc = subprocess.run([sys.executable, "-c", probe], env=env, capture_output=True, text=True, timeout=5)
        self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr!r}")
        self.assertIn("Usage: pasta", proc.stdout)

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("pasta") and shutil.which("bwrap"),
                         "requires Linux, pasta, and bwrap")
    def test_pasta_accepts_command_and_enters_helper_owner_userns(self):
        """Verify Debian's pasta runs through --transport under worker limits and enters the helper's owning userns."""
        ns_get_userns = 0xB701
        libc = ctypes.CDLL(None, use_errno=True)
        r, w = os.pipe()
        br, bw = os.pipe()
        os.set_inheritable(w, True)
        os.set_inheritable(br, True)
        game = subprocess.Popen(
            ["bwrap", "--die-with-parent", "--unshare-user", "--unshare-pid", "--unshare-net",
             "--disable-userns", "--assert-userns-disabled", "--info-fd", str(w),
             "--block-fd", str(br), "--ro-bind", "/", "/", "--", "sleep", "10"],
            pass_fds=(w, br), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True,
        )
        os.close(w)
        os.close(br)
        netfd = ownerfd = hpid = None
        try:
            raw_info = _read_all(r)
            os.close(r)
            r = None
            info = json.loads(raw_info)
            cpid = info["child-pid"]
            ns_ids = {k: v for k, v in info.items() if k.endswith("-namespace")}
            time.sleep(0.05)
            if os.path.exists("/dev/net/tun"):
                # Full NetworkBackend lifecycle check when TUN is available.
                backend = NetworkBackend(cpid, namespace_ids=ns_ids, setup_timeout=5.0)
                try:
                    backend.start()
                    self.assertTrue(backend.alive())
                    self.assertIsNone(backend.poll())
                    # Verify cmx0 was created inside the game netns with the expected IP and MTU.
                    os.write(bw, b"1")
                    os.close(bw)
                    bw = None
                    out = subprocess.check_output(
                        ["nsenter", "--preserve-credentials",
                         f"--user=/proc/{backend._helper.pid}/ns/user",
                         f"--net=/proc/{backend._helper.pid}/ns/net",
                         "ip", "-j", "addr", "show", "dev", TAP_NAME],
                        text=True, timeout=3,
                    )
                    iface = json.loads(out)[0]
                    self.assertEqual(iface["ifname"], TAP_NAME)
                    self.assertEqual(iface["mtu"], TAP_MTU)
                    addrs = [a["local"] for a in iface.get("addr_info", []) if a.get("family") == "inet"]
                    self.assertIn(TAP_ADDRESS, addrs)
                finally:
                    backend.close()
                self.assertFalse(backend.alive())
            else:
                # Without /dev/net/tun, verify pasta execs through --transport under worker
                # limits, accepts all flags, and enters the helper's owning user+net namespaces
                # before failing on /dev/net/tun.
                netfd = os.open(f"/proc/{cpid}/ns/net", os.O_RDONLY)
                ownerfd = fcntl.ioctl(netfd, ns_get_userns)
                hr, hw = os.pipe()
                hpid = os.fork()
                if hpid == 0:
                    os.close(hr)
                    if libc.setns(ownerfd, 0x10000000) != 0 or libc.setns(netfd, 0x40000000) != 0:
                        os._exit(2)
                    os.write(hw, b"1")
                    time.sleep(10)
                    os._exit(0)
                os.close(hw)
                self.assertEqual(os.read(hr, 1), b"1")
                os.close(hr)
                with tempfile.TemporaryDirectory() as td:
                    pidfile = os.path.join(td, "pasta.pid")
                    cmd = _pasta_command(hpid, pidfile)
                    env = dict(os.environ, PYTHONPATH=os.path.dirname(os.path.dirname(os.path.abspath(network_linux.__file__))))
                    probe = (
                        "import os, subprocess, sys; "
                        "from runner import network, network_linux; "
                        "network._limits(preserve_transport_hard=True); "
                        "p = subprocess.run([sys.executable, network_linux.__file__, "
                        "'--transport', str(os.getpid()), *sys.argv[1:]], "
                        "capture_output=True, text=True, timeout=5); "
                        "sys.stdout.write(p.stdout); sys.stderr.write(p.stderr); sys.exit(p.returncode)"
                    )
                    proc = subprocess.run([sys.executable, "-c", probe, *cmd], env=env,
                                          capture_output=True, text=True, timeout=5)
                    self.assertGreater(proc.returncode, 0, f"terminated by signal {-proc.returncode}")
                    self.assertIn("/dev/net/tun", proc.stderr)
        finally:
            if r is not None:
                os.close(r)
            if hpid:
                try:
                    os.kill(hpid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                os.waitpid(hpid, 0)
            for fd in (ownerfd, netfd, bw):
                if fd is not None:
                    os.close(fd)
            _kill_process_group(game)


if __name__ == "__main__":
    unittest.main()
