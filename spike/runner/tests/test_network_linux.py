"""Host-independent checks for the Linux backend's trusted control boundary."""

import os
import socket
import unittest

from runner.network_linux import (NetworkBackend, NetworkError, _endpoints,
                                  _initial_rules, _receive, _replace_rules, _send)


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


if __name__ == "__main__":
    unittest.main()
