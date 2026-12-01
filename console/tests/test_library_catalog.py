"""Catalog v1 parsing, game identity and network bounds."""

import json
import unittest
from unittest.mock import patch

import test_library_kit  # noqa: F401 -- puts console/ on the path
from fault_server import FaultServer
from library import catalog, fetch, urls

SOURCE = "https://example.org/releases/latest/download/catalog.json"


def document(games, **fields):
    return json.dumps({"couchmix_catalog": 1, "name": "  Friday\nNight  ", "games": games, **fields}).encode()


class CatalogFormat(unittest.TestCase):
    def test_order_and_identity(self):
        data = document([
            {"manifest": "moon rally.cmx.json", "note": "Our pick"},
            {"manifest": "https://another.example/blocks.cmx.json", "extra": True},
            {"manifest": "https://EXAMPLE.ORG:443/releases/latest/download/moon%20rally.cmx#alias",
             "note": "duplicate"},
            {"manifest": "../common/game.cmx.json"},
        ], description="Two player games", unknown=[])
        result = catalog.parse_catalog(data, SOURCE)
        self.assertEqual(result, {
            "couchmix_catalog": 1, "name": "Friday Night", "description": "Two player games",
            "games": [
                {"manifest": "https://example.org/releases/latest/download/moon%20rally.cmx.json", "note": "Our pick"},
                {"manifest": "https://another.example/blocks.cmx.json", "note": ""},
                {"manifest": "https://example.org/releases/latest/common/game.cmx.json", "note": ""},
            ],
        })

    def test_preserves_empty_query_like_direct_add(self):
        url = "https://example.org/releases/latest/download/a.cmx.json?"
        entries = [{"manifest": s} for s in ["a.cmx.json?#alias", url, "a.cmx.json"]]
        games = catalog.parse_catalog(document(entries), SOURCE)["games"]
        self.assertEqual([g["manifest"] for g in games], [urls.normalize(url), urls.normalize(url[:-1])])

    def test_bad_entries_and_insecure_links_do_not_hide_neighbors(self):
        entries = [None, {}, "game.cmx.json", {"manifest": []}, {"manifest": "   "}]
        for bad in ["file:///cart", "https:/bad", "https://localhost/x", "https://user@host/x",
                    "http://another.example/game.cmx.json", "\nlink", "\udfff"]:
            entries.append({"manifest": bad})
        entries.append({"manifest": "working.cmx.json", "note": 7})
        self.assertEqual(catalog.parse_catalog(document(entries), SOURCE)["games"],
                         [{"manifest": SOURCE.replace("catalog.json", "working.cmx.json"), "note": ""}])
        self.assertEqual(catalog.parse_catalog(document([{"manifest": "http://another.example/game.cmx.json"}]),
                                               SOURCE.replace("https:", "http:"))["games"][0]["manifest"],
                         "http://another.example/game.cmx.json")

    def test_empty_catalog_and_large_aggregator(self):
        self.assertEqual(catalog.parse_catalog(document([]), SOURCE)["games"], [])
        count = 10_001
        games = catalog.parse_catalog(document([{"manifest": f"game{i}.cmx.json"} for i in range(count)]),
                                      SOURCE)["games"]
        self.assertEqual(len(games), count)
        self.assertTrue(games[-1]["manifest"].endswith("/game10000.cmx.json"))

    def test_invalid_envelope_or_bytes(self):
        for raw in [b"<html>", b"{}", b"[]", b"\xff", b'{"name":"one","name":"two"}',
                    b"[" * 1200 + b"]" * 1200, document([], name="\x01 "),
                    document([], couchmix_catalog=True), document([], couchmix_catalog=1.0),
                    document([], couchmix_catalog=2), document([], extra=float("nan")), document("games")]:
            with self.subTest(raw=raw[:100]), self.assertRaises(fetch.Fail) as raised:
                catalog.parse_catalog(raw, SOURCE)
            self.assertEqual(raised.exception.kind, "invalid_catalog")

    def test_byte_cap(self):
        with self.assertRaises(fetch.Fail) as raised:
            catalog.parse_catalog(b" " * (catalog.CATALOG_MAX + 1), SOURCE)
        self.assertEqual(raised.exception.kind, "too_large")

    def test_relative_url_expansion_is_bounded(self):
        entries = [{"manifest": "a.cmx.json"}, {"manifest": "b.cmx.json"}]
        base = "https://example.org/" + "a" * 100 + "/catalog.json"
        with patch.object(catalog, "RESOLVED_URLS_MAX", 200), self.assertRaises(fetch.Fail) as raised:
            catalog.parse_catalog(document(entries), base)
        self.assertEqual(raised.exception.kind, "too_large")
        long_name = "ü" * 1000 + ".cmx.json"
        self.assertEqual(catalog.parse_catalog(document([{"manifest": long_name}]), SOURCE)["games"], [])


class CatalogNetwork(unittest.TestCase):
    def setUp(self):
        self.server = FaultServer().start()
        self.addCleanup(self.server.stop)
        self.url = self.server.url("/latest/catalog.json")
        self.server.put("/v2/catalog.json", document([{"manifest": "game.cmx.json"}]))
        self.server.always("/latest/catalog.json", {"kind": "redirect", "to": "/v2/catalog.json"})

    def test_identity_uses_requested_url_before_redirect(self):
        doc, raw = catalog.fetch_catalog(self.url, allow_private=True)
        self.assertEqual(doc, catalog.parse_catalog(raw, self.url))
        self.assertEqual(doc["games"][0]["manifest"], self.server.url("/latest/game.cmx.json"))
        self.assertEqual([r["path"] for r in self.server.requests()], ["/latest/catalog.json", "/v2/catalog.json"])

    def test_network_policy_applies(self):
        with self.assertRaises(fetch.Fail) as raised:
            catalog.fetch_catalog(self.url)
        self.assertEqual(raised.exception.kind, "access_denied")
        self.assertEqual(self.server.requests(), [])

    def test_http_errors(self):
        with self.assertRaises(fetch.Fail) as raised:
            catalog.fetch_catalog(self.server.url("/absent"), allow_private=True)
        self.assertEqual(raised.exception.kind, "not_found")

    def test_bounded_stream_and_truncation(self):
        self.server.put("/large", b"x" * (catalog.CATALOG_MAX + 1))
        for fault in [{"kind": "ok"}, {"kind": "chunked"}]:
            self.server.script("/large", fault)
            with self.subTest(fault=fault), self.assertRaises(fetch.Fail) as raised:
                catalog.fetch_catalog(self.server.url("/large"), allow_private=True)
            self.assertEqual(raised.exception.kind, "too_large")
        self.server.script("/v2/catalog.json", {"kind": "short", "after": 20})
        with self.assertRaises(fetch.Fail) as raised:
            catalog.fetch_catalog(self.url, allow_private=True)
        self.assertEqual(raised.exception.kind, "interrupted")


if __name__ == "__main__":
    unittest.main()
