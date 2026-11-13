"""Pure network policy checks; no DNS queries or Linux namespaces required."""

import copy
import ipaddress
import json
import os
import selectors
import signal
import struct
import subprocess
import sys
import unittest
from unittest import mock

CONSOLE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, CONSOLE)
from runner import network  # noqa: E402
from runner.network_policy import canonical_host  # noqa: E402

try:
    import dns.flags
    import dns.message
    import dns.rcode
    import dns.rdataclass
    import dns.rdatatype
    import dns.rrset
except ImportError:
    dns = None


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def endpoint(host="scores.example.com", port=443, proto="tcp"):
    return {"host": host, "port": port, "proto": proto}


class PublicIPv4(unittest.TestCase):
    def test_public_destinations(self):
        for address in ("1.1.1.1", "8.8.8.8", "9.9.9.9", "93.184.216.34"):
            with self.subTest(address=address):
                self.assertTrue(network.public_ipv4(address))

    def test_nonpublic_and_special_destinations(self):
        for address in (
            "0.0.0.0", "0.1.2.3", "10.0.0.1", "100.64.0.1", "100.127.255.254",
            "127.0.0.1", "169.254.169.254", "172.16.0.1", "172.31.255.254",
            "192.0.0.1", "192.0.2.1", "192.168.0.1", "198.18.0.1",
            "198.19.255.254", "198.51.100.1", "203.0.113.1", "224.0.0.1",
            "239.255.255.254", "240.0.0.1", "255.255.255.255",
        ):
            with self.subTest(address=address):
                self.assertFalse(network.public_ipv4(address))

    def test_ipv6_and_malformed_addresses_are_not_ipv4_grants(self):
        for address in ("::1", "::ffff:8.8.8.8", "2606:4700:4700::1111",
                        "8.8.8.999", "not-an-address", "8.8.8.8/24", ""):
            with self.subTest(address=address):
                self.assertFalse(network.public_ipv4(address))

    def test_public_host_and_connected_subnet_are_excluded(self):
        blocked = (ipaddress.ip_network("1.1.1.0/24"), ipaddress.ip_network("8.8.8.8/32"))
        self.assertFalse(network.public_ipv4("1.1.1.1", blocked))
        self.assertFalse(network.public_ipv4("1.1.1.254", blocked))
        self.assertFalse(network.public_ipv4("8.8.8.8", blocked))
        self.assertTrue(network.public_ipv4("1.1.2.1", blocked))
        self.assertTrue(network.public_ipv4("8.8.4.4", blocked))


class HostSnapshot(unittest.TestCase):
    def setUp(self):
        self.addresses = [
            {"ifindex": 1, "ifname": "lo", "addr_info": [
                {"family": "inet", "local": "127.0.0.1", "prefixlen": 8,
                 "scope": "host", "valid_life_time": 4294967295},
            ]},
            {"ifindex": 2, "ifname": "eth0", "addr_info": [
                {"family": "inet", "local": "1.1.1.17", "prefixlen": 24,
                 "scope": "global", "valid_life_time": 3600,
                 "preferred_life_time": 1800},
                {"family": "inet6", "local": "2001:db8::17", "prefixlen": 64,
                 "scope": "global"},
            ]},
        ]
        self.routes = [
            {"dst": "default", "gateway": "1.1.1.1", "dev": "eth0"},
            {"dst": "1.1.1.0/24", "dev": "eth0", "protocol": "kernel",
             "scope": "link", "prefsrc": "1.1.1.17"},
            {"dst": "9.9.9.0/24", "dev": "eth1", "scope": "link"},
            {"dst": "8.8.8.0/24", "gateway": "1.1.1.1", "dev": "eth0"},
        ]

    def snapshot(self, addresses=None, routes=None):
        return network.HostSnapshot.from_data(
            self.addresses if addresses is None else addresses,
            self.routes if routes is None else routes,
        )

    def test_public_local_addresses_and_direct_routes_are_blocked(self):
        snapshot = self.snapshot()
        self.assertIsInstance(snapshot.blocked, tuple)
        self.assertTrue(all(isinstance(prefix, ipaddress.IPv4Network)
                            for prefix in snapshot.blocked))
        self.assertFalse(network.public_ipv4("1.1.1.17", snapshot.blocked))
        self.assertFalse(network.public_ipv4("1.1.1.99", snapshot.blocked))
        self.assertFalse(network.public_ipv4("9.9.9.9", snapshot.blocked))

    def test_default_and_gateway_routes_do_not_block_remote_networks(self):
        snapshot = self.snapshot()
        self.assertTrue(network.public_ipv4("8.8.8.8", snapshot.blocked))
        self.assertTrue(network.public_ipv4("93.184.216.34", snapshot.blocked))
        self.assertNotIn(ipaddress.ip_network("0.0.0.0/0"), snapshot.blocked)

    def test_signature_ignores_order_and_address_lifetime_countdown(self):
        addresses = copy.deepcopy(list(reversed(self.addresses)))
        routes = copy.deepcopy(list(reversed(self.routes)))
        for interface in addresses:
            interface["addr_info"].reverse()
            for address in interface["addr_info"]:
                if "valid_life_time" in address:
                    address["valid_life_time"] -= 10
                if "preferred_life_time" in address:
                    address["preferred_life_time"] -= 10
        self.assertEqual(self.snapshot().signature, self.snapshot(addresses, routes).signature)

    def test_connected_public_subnet_change_changes_signature_and_exclusions(self):
        routes = copy.deepcopy(self.routes)
        routes[2]["dst"] = "9.9.10.0/24"
        before, after = self.snapshot(), self.snapshot(routes=routes)
        self.assertNotEqual(before.signature, after.signature)
        self.assertFalse(network.public_ipv4("9.9.9.9", before.blocked))
        self.assertTrue(network.public_ipv4("9.9.9.9", after.blocked))
        self.assertFalse(network.public_ipv4("9.9.10.9", after.blocked))

    def test_host_address_change_changes_signature(self):
        addresses = copy.deepcopy(self.addresses)
        addresses[1]["addr_info"][0]["local"] = "1.1.1.18"
        self.assertNotEqual(self.snapshot().signature, self.snapshot(addresses=addresses).signature)


class NetworkPolicy(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()

    def policy(self, endpoints=None, blocked=()):
        return network.NetworkPolicy(
            [endpoint()] if endpoints is None else endpoints,
            blocked=blocked, clock=self.clock,
        )

    def tuples(self, policy):
        return {(address, proto, port): ttl for address, proto, port, ttl in policy.tuples()}

    def test_unresolved_endpoints_grant_nothing(self):
        policy = self.policy()
        self.assertIsNone(policy.lookup("scores.example.com"))
        self.assertEqual(policy.tuples(), [])

    def test_unknown_hostname_cannot_create_a_grant(self):
        policy = self.policy()
        with self.assertRaises(ValueError):
            policy.store("undeclared.example.com", ["8.8.8.8"], 30)
        self.assertIsNone(policy.lookup("undeclared.example.com"))
        self.assertEqual(policy.tuples(), [])

    def test_answer_permits_only_declared_transports_and_ports(self):
        policy = self.policy([endpoint(), endpoint(port=7777, proto="udp")])
        self.assertTrue(policy.store("scores.example.com", ["8.8.8.8"], 30))
        self.assertEqual(self.tuples(policy), {
            ("8.8.8.8", "tcp", 443): 30,
            ("8.8.8.8", "udp", 7777): 30,
        })

    def test_mixed_dns_answer_grants_only_public_candidates(self):
        policy = self.policy()
        self.assertTrue(policy.store("scores.example.com", [
            "127.0.0.1", "8.8.8.8", "169.254.169.254", "10.0.0.1",
            "::ffff:8.8.8.8", "8.8.8.8",
        ], 30))
        addresses, ttl = policy.lookup("scores.example.com")
        self.assertEqual(addresses, ["8.8.8.8"])
        self.assertEqual(ttl, 30)
        self.assertEqual(self.tuples(policy), {("8.8.8.8", "tcp", 443): 30})

    def test_rebinding_never_grants_private_addresses_or_extends_old_lease(self):
        policy = self.policy()
        self.assertTrue(policy.store("scores.example.com", ["8.8.8.8"], 30))
        self.clock.advance(10)
        self.assertFalse(policy.store("scores.example.com", ["10.0.0.1", "127.0.0.1"], 30))
        self.assertIsNone(policy.lookup("scores.example.com"))
        self.assertEqual(self.tuples(policy), {("8.8.8.8", "tcp", 443): 20})
        self.clock.advance(20)
        self.assertEqual(policy.tuples(), [])

    def test_public_addresses_on_local_network_are_not_granted(self):
        policy = self.policy(blocked=(ipaddress.ip_network("8.8.8.0/24"),))
        self.assertFalse(policy.store("scores.example.com", ["8.8.8.8"], 30))
        self.assertEqual(policy.tuples(), [])

    def test_zero_ttl_does_not_create_a_grant_or_extend_an_existing_lease(self):
        policy = self.policy()
        self.assertFalse(policy.store("scores.example.com", ["8.8.8.8"], 0))
        self.assertEqual(policy.tuples(), [])
        self.assertTrue(policy.store("scores.example.com", ["8.8.8.8"], 30))
        self.clock.advance(10)
        self.assertFalse(policy.store("scores.example.com", ["8.8.4.4"], 0))
        self.assertIsNone(policy.lookup("scores.example.com"))
        self.assertEqual(self.tuples(policy), {("8.8.8.8", "tcp", 443): 20})
        self.clock.advance(20)
        self.assertEqual(policy.tuples(), [])

    def test_ttl_is_capped_and_expires_at_its_deadline(self):
        policy = self.policy()
        self.assertTrue(policy.store("scores.example.com", ["8.8.8.8"], 3600))
        self.assertEqual(policy.lookup("scores.example.com"), (["8.8.8.8"], 60))
        self.clock.advance(59)
        self.assertEqual(self.tuples(policy), {("8.8.8.8", "tcp", 443): 1})
        self.clock.advance(1)
        self.assertIsNone(policy.lookup("scores.example.com"))
        self.assertEqual(policy.tuples(), [])

    def test_shared_address_tuple_survives_one_hostname_expiring(self):
        policy = self.policy([endpoint("first.example.com"), endpoint("second.example.com")])
        self.assertTrue(policy.store("first.example.com", ["8.8.8.8"], 10))
        self.assertTrue(policy.store("second.example.com", ["8.8.8.8"], 30))
        self.assertEqual(self.tuples(policy), {("8.8.8.8", "tcp", 443): 30})
        self.clock.advance(10)
        self.assertIsNone(policy.lookup("first.example.com"))
        self.assertEqual(policy.lookup("second.example.com"), (["8.8.8.8"], 20))
        self.assertEqual(self.tuples(policy), {("8.8.8.8", "tcp", 443): 20})
        self.clock.advance(20)
        self.assertEqual(policy.tuples(), [])

    def test_overlapping_addresses_do_not_share_port_or_transport_permissions(self):
        policy = self.policy([
            endpoint("first.example.com"),
            endpoint("second.example.com", port=7777, proto="udp"),
        ])
        policy.store("first.example.com", ["8.8.8.8"], 10)
        policy.store("second.example.com", ["8.8.8.8"], 30)
        self.clock.advance(10)
        self.assertEqual(self.tuples(policy), {("8.8.8.8", "udp", 7777): 20})

    def test_refresh_preserves_cached_address_until_its_original_ttl(self):
        policy = self.policy()
        policy.store("scores.example.com", ["8.8.8.8"], 30)
        self.clock.advance(5)
        self.assertTrue(policy.store("scores.example.com", ["8.8.4.4"], 20))
        self.assertEqual(policy.lookup("scores.example.com"), (["8.8.4.4"], 20))
        self.assertEqual(self.tuples(policy), {
            ("8.8.4.4", "tcp", 443): 20,
            ("8.8.8.8", "tcp", 443): 25,
        })
        self.clock.advance(20)
        self.assertIsNone(policy.lookup("scores.example.com"))
        self.assertEqual(self.tuples(policy), {("8.8.8.8", "tcp", 443): 5})
        self.clock.advance(5)
        self.assertEqual(policy.tuples(), [])

    def test_submillisecond_lease_is_not_published(self):
        policy = self.policy()
        self.assertTrue(policy.store("scores.example.com", ["8.8.8.8"], .0005))
        self.assertGreater(policy.lookup("scores.example.com")[1], 0)
        self.assertEqual(policy.tuples(), [])

    def test_published_ttl_does_not_exceed_actual_remaining_lifetime(self):
        policy = self.policy()
        policy.store("scores.example.com", ["8.8.8.8"], 30)
        self.clock.advance(.123456789)
        actual = policy.lookup("scores.example.com")[1]
        published = self.tuples(policy)[("8.8.8.8", "tcp", 443)]
        self.assertLessEqual(published, actual)
        self.assertGreater(published, actual - .001)
        self.assertLessEqual(len(str(published).split(".")[-1]), 3)

    def test_maximum_policy_fits_one_helper_update(self):
        endpoints = [endpoint(f"host{n}.example.com", port=65535) for n in range(16)]
        policy = self.policy(endpoints)
        for n, declaration in enumerate(endpoints):
            addresses = [f"223.200.{200 + n}.{100 + index}" for index in range(64)]
            self.assertTrue(policy.store(declaration["host"], addresses, 60))
        self.clock.advance(.123456789)
        tuples = policy.tuples()
        self.assertEqual(len(tuples), 16 * 64)
        message = json.dumps({"cmd": "update", "endpoints": tuples},
                             separators=(",", ":")).encode()
        self.assertLessEqual(len(message), 65536)
        self.assertTrue(all(len(str(ttl).split(".")[-1]) <= 3 for *_, ttl in tuples))


class FakeSelector:
    """Selector registration state without opening OS descriptors."""

    def __init__(self):
        self.entries = {}

    def register(self, client, events, data):
        if client in self.entries:
            raise KeyError(client)
        self.entries[client] = (events, data)

    def modify(self, client, events, data):
        if client not in self.entries:
            raise KeyError(client)
        self.entries[client] = (events, data)

    def unregister(self, client):
        return self.entries.pop(client)


class FakeDNSClient:
    def __init__(self, send_limit=None):
        self.input = bytearray()
        self.output = bytearray()
        self.datagrams = []
        self.send_limit = send_limit
        self.closed = False

    def recv(self, length):
        data = bytes(self.input[:length])
        del self.input[:length]
        return data

    def send(self, data):
        length = len(data) if self.send_limit is None else min(len(data), self.send_limit)
        self.output.extend(data[:length])
        return length

    def sendto(self, data, peer):
        self.datagrams.append((data, peer))
        return len(data)

    def close(self):
        self.closed = True


class SessionClose(unittest.TestCase):
    def session(self, code=0, scope=False):
        session = network.NetworkSession(12345, [endpoint()], scope=scope)
        session.process = mock.Mock(pid=23456, returncode=code)
        session.process.wait.return_value = code
        session.process.poll.return_value = code
        session.channel = mock.Mock()
        return session

    def scope_result(self, status=b"LoadState=loaded\nActiveState=inactive\n",
                     returncode=0, stderr=b""):
        def run(args, **kwargs):
            if "show" in args:
                return subprocess.CompletedProcess(args, returncode, status, stderr)
            return subprocess.CompletedProcess(args, 0, b"", b"")
        return run

    def test_no_scope_accepts_confirmed_clean_exit_codes(self):
        for code in (0, 2):
            with self.subTest(code=code):
                session = self.session(code)
                channel = session.channel
                with mock.patch.object(network.subprocess, "run") as run, \
                        mock.patch.object(network.os, "killpg") as killpg:
                    session.close()
                    session.close()
                self.assertTrue(session._reaped)
                self.assertIsNone(session.channel)
                channel.close.assert_called_once()
                session.process.wait.assert_called_once()
                run.assert_not_called()
                killpg.assert_not_called()

    def test_no_scope_abnormal_exit_does_not_confirm_teardown(self):
        for code in (1, 3, -signal.SIGKILL):
            with self.subTest(code=code):
                session = self.session(code)
                with self.assertRaises(RuntimeError):
                    session.close()
                self.assertTrue(session._closed)
                self.assertFalse(session._reaped)
                with self.assertRaises(RuntimeError):
                    session.close()
                self.assertEqual(session.process.wait.call_count, 2)

    def test_scope_teardown_retries_until_exit_is_confirmed(self):
        session = self.session(scope=True)
        channel = session.channel
        statuses = iter((b"LoadState=loaded\nActiveState=active\n",
                         b"LoadState=loaded\nActiveState=inactive\n"))

        def run(args, **kwargs):
            status = next(statuses) if "show" in args else b""
            return subprocess.CompletedProcess(args, 0, status, b"")

        with mock.patch.object(network.subprocess, "run", side_effect=run) as commands:
            with self.assertRaises(RuntimeError):
                session.close()
            self.assertFalse(session._reaped)
            session.close()
        self.assertTrue(session._reaped)
        self.assertEqual(session.process.wait.call_count, 2)
        self.assertEqual(sum("show" in call.args[0] for call in commands.call_args_list), 2)
        channel.close.assert_called_once()

    def test_scope_missing_from_reachable_manager_confirms_teardown(self):
        session = self.session(scope=True)
        status = b"LoadState=not-found\nActiveState=inactive\n"
        with mock.patch.object(network.subprocess, "run", side_effect=self.scope_result(status)):
            session.close()
        self.assertTrue(session._reaped)

    def test_scope_in_failed_state_confirms_teardown(self):
        session = self.session(scope=True)
        status = b"LoadState=loaded\nActiveState=failed\n"
        with mock.patch.object(network.subprocess, "run", side_effect=self.scope_result(status)):
            session.close()
        self.assertTrue(session._reaped)

    def test_unreachable_manager_does_not_accept_not_found_error_text(self):
        session = self.session(scope=True)
        status = b"LoadState=not-found\nActiveState=inactive\n"
        result = self.scope_result(status, returncode=1,
                                   stderr=b"Failed to connect to bus: manager not found\n")
        with mock.patch.object(network.subprocess, "run", side_effect=result):
            with self.assertRaises(RuntimeError):
                session.close()
        self.assertFalse(session._reaped)

    def test_malformed_scope_properties_do_not_confirm_teardown(self):
        for status in (b"", b"inactive\n", b"ActiveState=inactive\n", b"LoadState=loaded\n",
                       b"LoadState=unknown\nActiveState=inactive\n",
                       b"LoadState=loaded\nActiveState=unknown\n"):
            with self.subTest(status=status):
                session = self.session(scope=True)
                with mock.patch.object(network.subprocess, "run", side_effect=self.scope_result(status)):
                    with self.assertRaises(RuntimeError):
                        session.close()
                self.assertFalse(session._reaped)

    def test_scope_teardown_still_runs_when_worker_wait_times_out(self):
        session = self.session(scope=True)
        session.process.wait.side_effect = subprocess.TimeoutExpired("network-worker", 1)
        with mock.patch.object(network.os, "killpg") as killpg, \
                mock.patch.object(network.subprocess, "run",
                                  side_effect=self.scope_result()) as commands:
            with self.assertRaises((subprocess.TimeoutExpired, RuntimeError)):
                session.close()
        killpg.assert_called_once_with(session.process.pid, signal.SIGKILL)
        self.assertTrue(any("kill" in call.args[0] for call in commands.call_args_list))
        self.assertTrue(any("stop" in call.args[0] for call in commands.call_args_list))
        self.assertTrue(any("show" in call.args[0] for call in commands.call_args_list))
        self.assertFalse(session._reaped)

    def test_scope_shutdown_can_finish_reaping_a_stuck_worker(self):
        session = self.session(scope=True)
        session.process.wait.side_effect = [
            subprocess.TimeoutExpired("network-worker", 2),
            subprocess.TimeoutExpired("network-worker", 1),
            0,
        ]
        with mock.patch.object(network.os, "killpg") as killpg, \
                mock.patch.object(network.subprocess, "run", side_effect=self.scope_result()):
            session.close()
        self.assertTrue(session._reaped)
        self.assertEqual(session.process.wait.call_count, 3)
        killpg.assert_called_once_with(session.process.pid, signal.SIGKILL)


@unittest.skipIf(dns is None, "dnspython is not installed")
class ManagedDNS(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.worker = network._Worker.__new__(network._Worker)
        self.worker.dns = dns
        self.worker.canonical_host = canonical_host
        self.worker.policy = network.NetworkPolicy([endpoint()], clock=self.clock)
        self.worker.backend = mock.Mock()
        self.worker.selector = FakeSelector()
        self.worker.waiters = {}
        self.worker.resolving = {}
        self.worker.retry_at = {}
        self.worker.clients = {}
        self.worker.counts = {"dns_queries": 0, "dns_refused": 0, "dns_failures": 0}
        self.worker._resolve = mock.Mock(return_value=True)

    def query(self, host="scores.example.com", kind="A", query_id=100):
        query = dns.message.make_query(host, kind)
        query.id = query_id
        return query

    def tcp_client(self, send_limit=None):
        client = FakeDNSClient(send_limit)
        self.worker.clients[client] = {"input": bytearray(), "output": bytearray(),
                                       "deadline": self.clock() + network.DNS_CLIENT_TIMEOUT}
        self.worker.selector.register(client, selectors.EVENT_READ, ("client", None))
        return client

    def frame(self, query):
        wire = query.to_wire()
        return struct.pack("!H", len(wire)) + wire

    def tcp_answers(self, wire):
        answers = []
        while wire:
            self.assertGreaterEqual(len(wire), 2)
            length = struct.unpack("!H", wire[:2])[0]
            self.assertGreaterEqual(len(wire), length + 2)
            answers.append(dns.message.from_wire(bytes(wire[2:length + 2])))
            wire = wire[length + 2:]
        return answers

    def test_denied_hostname_never_reaches_upstream_resolver(self):
        client, peer = FakeDNSClient(), ("127.0.0.1", 15000)
        self.worker._query(self.query("undeclared.example.com").to_wire(), client, peer)
        self.worker._resolve.assert_not_called()
        self.assertEqual(self.worker.waiters, {})
        self.assertEqual(self.worker.counts["dns_refused"], 1)
        self.assertEqual(len(client.datagrams), 1)
        wire, destination = client.datagrams[0]
        self.assertEqual(destination, peer)
        self.assertEqual(dns.message.from_wire(wire).rcode(), dns.rcode.REFUSED)

    def test_aaaa_is_empty_without_upstream_resolution(self):
        client, peer = FakeDNSClient(), ("127.0.0.1", 15000)
        self.worker._query(self.query(kind="AAAA").to_wire(), client, peer)
        self.worker._resolve.assert_not_called()
        self.assertEqual(self.worker.waiters, {})
        self.assertEqual(len(client.datagrams), 1)
        response = dns.message.from_wire(client.datagrams[0][0])
        self.assertEqual(response.rcode(), dns.rcode.NOERROR)
        self.assertEqual(response.answer, [])

    def test_unsupported_question_type_never_reaches_upstream_resolver(self):
        client, peer = FakeDNSClient(), ("127.0.0.1", 15000)
        self.worker._query(self.query(kind="TXT").to_wire(), client, peer)
        self.worker._resolve.assert_not_called()
        self.assertEqual(dns.message.from_wire(client.datagrams[0][0]).rcode(), dns.rcode.REFUSED)

    def test_malformed_and_nonquery_packets_are_discarded(self):
        response = self.query()
        response.flags |= dns.flags.QR
        nonquery = self.query()
        nonquery.set_opcode(1)
        no_question = self.query()
        no_question.question.clear()
        multiple_questions = self.query()
        multiple_questions.question.append(self.query("other.example.com").question[0])
        for wire in (b"bad", response.to_wire(), nonquery.to_wire(),
                     no_question.to_wire(), multiple_questions.to_wire()):
            with self.subTest(wire=wire):
                client = FakeDNSClient()
                self.worker._query(wire, client, ("127.0.0.1", 15000))
                self.assertEqual(client.datagrams, [])
                self.assertEqual(self.worker.waiters, {})
                self.worker._resolve.assert_not_called()

    def test_failed_firewall_publication_never_answers_waiters(self):
        host = "scores.example.com"
        for error in (RuntimeError("kernel update failed"), ValueError("update rejected")):
            with self.subTest(error=type(error).__name__):
                process = mock.Mock()
                process.poll.return_value = 0
                self.worker.selector.register(process.stdout, selectors.EVENT_READ,
                                              ("resolver", host))
                result = json.dumps({"addresses": ["8.8.8.8"], "ttl": 30}).encode()
                self.worker.resolving[host] = (process, self.clock() + 1, bytearray(result))
                client, peer = FakeDNSClient(), ("127.0.0.1", 15000)
                self.worker.waiters[host] = [(self.query(), client, peer)]
                self.worker.backend.update_endpoints.side_effect = error
                self.worker._answer = mock.Mock()
                with self.assertRaises(type(error)):
                    self.worker._finish_resolution(host)
                self.worker._answer.assert_not_called()
                self.assertEqual(client.datagrams, [])
                self.assertEqual(len(self.worker.waiters[host]), 1)
                process.stdout.close.assert_called_once()
                process.wait.assert_called_once()

    def test_tcp_accepts_fragmented_query_and_partial_response_writes(self):
        self.worker.policy.store("scores.example.com", ["8.8.8.8"], 30)
        client = self.tcp_client(send_limit=5)
        frame = self.frame(self.query())
        for fragment in (frame[:1], frame[1:10]):
            client.input.extend(fragment)
            self.worker._client_io(client, selectors.EVENT_READ)
            self.assertEqual(self.worker.counts["dns_queries"], 0)
            self.assertEqual(client.output, b"")
        client.input.extend(frame[10:])
        self.worker._client_io(client, selectors.EVENT_READ)
        self.assertEqual(self.worker.counts["dns_queries"], 1)
        while self.worker.clients[client]["output"]:
            self.worker._client_io(client, selectors.EVENT_WRITE)
        answers = self.tcp_answers(client.output)
        self.assertEqual(len(answers), 1)
        self.assertEqual(answers[0].id, 100)
        self.assertEqual([record.address for record in answers[0].answer[0]], ["8.8.8.8"])
        self.assertEqual(self.worker.selector.entries[client][0], selectors.EVENT_READ)
        self.worker._resolve.assert_not_called()

    def test_tcp_preserves_pipelined_queries_and_responses(self):
        self.worker.policy.store("scores.example.com", ["8.8.8.8"], 30)
        client = self.tcp_client()
        client.input.extend(self.frame(self.query(query_id=100)))
        client.input.extend(self.frame(self.query(query_id=101)))
        self.worker._client_io(client, selectors.EVENT_READ)
        self.assertEqual(self.worker.counts["dns_queries"], 1)
        self.worker._client_io(client, selectors.EVENT_WRITE)
        self.assertEqual(self.worker.counts["dns_queries"], 2)
        self.worker._client_io(client, selectors.EVENT_WRITE)
        answers = self.tcp_answers(client.output)
        self.assertEqual([answer.id for answer in answers], [100, 101])
        self.assertTrue(all(answer.rcode() == dns.rcode.NOERROR for answer in answers))
        self.assertTrue(all([record.address for record in answer.answer[0]] == ["8.8.8.8"]
                            for answer in answers))
        self.assertEqual(self.worker.clients[client]["input"], b"")
        self.assertEqual(self.worker.clients[client]["output"], b"")
        self.worker._resolve.assert_not_called()

    def test_tcp_malformed_and_nonquery_packets_drop_client_slot(self):
        response = self.query()
        response.flags |= dns.flags.QR
        nonquery = self.query()
        nonquery.set_opcode(1)
        no_question = self.query()
        no_question.question.clear()
        multiple_questions = self.query()
        multiple_questions.question.append(self.query("other.example.com").question[0])
        for payload in (b"x" * 12, response.to_wire(), nonquery.to_wire(),
                        no_question.to_wire(), multiple_questions.to_wire()):
            with self.subTest(payload=payload):
                client = self.tcp_client()
                client.input.extend(struct.pack("!H", len(payload)) + payload)
                self.worker._client_io(client, selectors.EVENT_READ)
                self.assertTrue(client.closed)
                self.assertNotIn(client, self.worker.clients)
                self.assertNotIn(client, self.worker.selector.entries)


class DNSClientSlotCleanup(unittest.TestCase):
    """Exercises _Worker._query / _dispatch_client TCP slot cleanup without needing dnspython."""

    def setUp(self):
        self.clock = Clock()
        self.worker = network._Worker.__new__(network._Worker)
        self.worker.selector = FakeSelector()
        self.worker.waiters = {}
        self.worker.clients = {}
        self.worker.counts = {"dns_queries": 0, "dns_refused": 0, "dns_failures": 0}

        class StubMessage:
            def __init__(self, flags=0, opcode=0, questions=1):
                self.flags = flags
                self._opcode = opcode
                self.question = [object()] * questions

            def opcode(self):
                return self._opcode

        def from_wire(wire, ignore_trailing=False):
            if wire.startswith(b"BAD"):
                raise ValueError("malformed DNS wire")
            if wire.startswith(b"QR"):
                return StubMessage(flags=0x8000, opcode=0, questions=1)
            if wire.startswith(b"OP1"):
                return StubMessage(flags=0, opcode=1, questions=1)
            if wire.startswith(b"Q0"):
                return StubMessage(flags=0, opcode=0, questions=0)
            if wire.startswith(b"Q2"):
                return StubMessage(flags=0, opcode=0, questions=2)
            raise AssertionError(wire)

        self.worker.dns = mock.Mock()
        self.worker.dns.flags.QR = 0x8000
        self.worker.dns.message.from_wire.side_effect = from_wire

    def test_tcp_early_return_closes_client_and_frees_slot_while_udp_stays_open(self):
        for tag in (b"BAD", b"QR", b"OP1", b"Q0", b"Q2"):
            payload = tag.ljust(12, b"\0")
            with self.subTest(tag=tag):
                tcp_client = FakeDNSClient()
                self.worker.clients[tcp_client] = {
                    "input": bytearray(),
                    "output": bytearray(),
                    "deadline": self.clock() + network.DNS_CLIENT_TIMEOUT,
                }
                self.worker.selector.register(tcp_client, selectors.EVENT_READ, ("client", None))
                tcp_client.input.extend(struct.pack("!H", len(payload)) + payload)
                self.worker._client_io(tcp_client, selectors.EVENT_READ)
                self.assertTrue(tcp_client.closed)
                self.assertNotIn(tcp_client, self.worker.clients)
                self.assertNotIn(tcp_client, self.worker.selector.entries)

                udp_sock = FakeDNSClient()
                self.worker._query(payload, udp_sock, ("127.0.0.1", 53000))
                self.assertFalse(udp_sock.closed)


if __name__ == "__main__":
    unittest.main()
