"""One endpoint identity at install, launch, consent and DNS lookup."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from runner import manifest, network_policy as policy


class NetworkPolicy(unittest.TestCase):
    def endpoints(self, *hosts):
        return [{"host": host, "port": 443, "proto": "tcp"} for host in hosts]

    def test_identity_is_order_case_root_dot_and_idna_independent(self):
        a = self.endpoints("Scores.Example.com.", "bücher.de", "scores.example.com")
        b = self.endpoints("xn--bcher-kva.de", "scores.example.com")
        self.assertEqual(policy.policy_hash(a), policy.policy_hash(b))
        self.assertEqual(policy.canonical_endpoints({"net": {"endpoints": a}}),
                         self.endpoints("scores.example.com", "xn--bcher-kva.de"))
        self.assertNotEqual(policy.policy_hash(a), policy.policy_hash(b[:1]))
        self.assertNotEqual(policy.policy_hash(a), policy.policy_hash([{**b[0], "proto": "udp"}, b[1]]))

    def test_rejects_local_aliases_ambiguous_numbers_and_invalid_labels(self):
        for host in ("nas", "nas.local", "LOCALHOST.", "x.localhost", "127.1", "2130706433",
                     "0x7f000001", "0177.0.0.1", "[::1]", "a._tcp.example", "a..example.com",
                     "*.example.com", "https://example.com", "user@example.com", "xn--.example.com"):
            with self.subTest(host=host), self.assertRaises(policy.PolicyError):
                policy.canonical_host(host)

    def test_endpoint_fields_and_numbers_are_strict(self):
        ep = self.endpoints("scores.example.com")[0]
        for bad in ({**ep, "port": True}, {**ep, "port": 443.0}, {**ep, "port": 0},
                    {**ep, "proto": "TCP"}, {**ep, "scope": "lan"}, {"host": ep["host"]}):
            with self.subTest(endpoint=bad), self.assertRaises(policy.PolicyError):
                policy.canonical_endpoints({"net": {"endpoints": [bad]}})
        with self.assertRaises(policy.PolicyError):
            policy.canonical_endpoints({"net": {"endpoints": [ep] * 17}})

    def test_manifest_launch_checks_the_same_contract(self):
        obj = {"couchmix": 1, "exec": ["bin/game"], "net": {"endpoints": self.endpoints("Scores.Example.com.")}}
        m = manifest.Manifest(obj)
        self.assertEqual(m.endpoints, self.endpoints("scores.example.com"))
        self.assertEqual(m.network_policy_hash, policy.policy_hash(m.endpoints))
        obj["net"]["endpoints"][0]["host"] = "router.local"
        with self.assertRaises(manifest.Refused) as error:
            manifest.Manifest(obj)
        self.assertEqual(error.exception.reason, "manifest_damaged")

    def test_unbound_or_changed_grants_never_allow(self):
        digest = policy.policy_hash(self.endpoints("scores.example.com"))
        record = {"network": "allow", "network_policy_hash": digest}
        self.assertFalse(policy.grant_matches(record, digest))
        record["network_grant_hash"] = digest
        self.assertTrue(policy.grant_matches(record, digest))
        self.assertFalse(policy.grant_matches(record, policy.policy_hash([])))
        record["network"] = "deny"
        self.assertFalse(policy.grant_matches(record, digest))


if __name__ == "__main__":
    unittest.main()
