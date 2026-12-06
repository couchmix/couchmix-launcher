#!/usr/bin/env python3
"""URL normalization and game IDs, table-driven.

  python3 tests/test_library_urls.py -v        (from console/; stdlib only)
"""

import hashlib
import unittest

import test_library_kit  # noqa: F401 -- puts console/ on the path

from library import urls

SAME = [
    # (as typed, normalized)
    ("https://example.com/game.cmx", "https://example.com/game.cmx"),
    ("  https://example.com/game.cmx \n", "https://example.com/game.cmx"),
    ("HTTPS://EXAMPLE.COM/Game.cmx", "https://example.com/Game.cmx"),  # path case kept
    ("Http://Example.com", "http://example.com/"),
    ("https://example.com", "https://example.com/"),
    ("https://example.com?x=1", "https://example.com/?x=1"),
    ("https://example.com:443/a", "https://example.com/a"),
    ("http://example.com:80/a", "http://example.com/a"),
    ("https://example.com:80/a", "https://example.com:80/a"),
    ("http://example.com:443/a", "http://example.com:443/a"),
    ("https://example.com:8443/a", "https://example.com:8443/a"),
    ("https://example.com:/a", "https://example.com/a"),  # empty port
    ("https://example.com/a#frag", "https://example.com/a"),
    ("https://example.com/a?b=1#frag", "https://example.com/a?b=1"),
    ("https://example.com/a?", "https://example.com/a?"),  # an empty query is kept
    ("https://example.com/a?B=1&a=2", "https://example.com/a?B=1&a=2"),  # order and case kept
    ("https://example.com/a?x=%2F", "https://example.com/a?x=%2F"),
    ("https://example.com/a%20b", "https://example.com/a%20b"),
    ("https://example.com/a b", "https://example.com/a%20b"),
    ("https://example.com/ü.cmx", "https://example.com/%C3%BC.cmx"),
    ("https://example.com/a?q=ü", "https://example.com/a?q=%C3%BC"),
    ("https://example.com/a|b", "https://example.com/a%7Cb"),
    ("https://example.com/~me/x", "https://example.com/~me/x"),
    ("https://bücher.de/x", "https://xn--bcher-kva.de/x"),
    ("https://BÜCHER.de/x", "https://xn--bcher-kva.de/x"),
    ("https://xn--bcher-kva.de/x", "https://xn--bcher-kva.de/x"),
    ("https://example.com./x", "https://example.com./x"),
    ("http://127.0.0.1:8000/x.cmx", "http://127.0.0.1:8000/x.cmx"),
    ("http://[::1]:8000/x", "http://[::1]:8000/x"),
    ("http://[0:0:0:0:0:0:0:1]/x", "http://[::1]/x"),
    ("http://[::1]:80/x", "http://[::1]/x"),
    ("https://my_host.lan/x", "https://my_host.lan/x"),
    ("https://github.com/o/r/releases/download/v1.0/game.cmx",
     "https://github.com/o/r/releases/download/v1.0/game.cmx"),
]

BAD = [
    # (as typed, reason)
    ("", "empty"),
    ("   ", "empty"),
    (None, "empty"),
    ("github.com/o/r", "bad_scheme"),
    ("example.com:8000/x", "bad_scheme"),
    ("ftp://example.com/x", "bad_scheme"),
    ("file:///etc/passwd", "bad_scheme"),
    ("data:text/plain,hi", "bad_scheme"),
    ("javascript:alert(1)", "bad_scheme"),
    ("ws://example.com/x", "bad_scheme"),
    ("http:/example.com", "bad_scheme"),
    ("https:example.com", "bad_scheme"),
    ("https://user:pw@example.com/x", "userinfo"),
    ("https://user@example.com/x", "userinfo"),
    ("https://", "bad_host"),
    ("https:///x", "bad_host"),
    ("https://exa mple.com/", "bad_host"),
    ("https://a..b/", "bad_host"),
    ("https://-a.com/", "bad_host"),
    ("https://" + "a" * 64 + ".com/", "bad_host"),
    ("https://[::1/", "bad_host"),
    ("https://[nope]/", "bad_host"),
    ("https://ex\\ample.com/", "bad_host"),
    ("https://example.com:http/", "bad_port"),
    ("https://example.com:0/", "bad_port"),
    ("https://example.com:65536/", "bad_port"),
    ("https://example.com/\x00", "bad_chars"),
    ("https://exam\tple.com/", "bad_chars"),
    # Digits that aren't ASCII: "²".isdigit() is true and int() refuses it.
    ("https://example.com:²/", "bad_port"),
    ("https://example.com:١٢/", "bad_port"),
    # A lone surrogate, which JSON can carry and UTF-8 can't encode.
    ("https://example.com/\ud800", "bad_chars"),
    ("https://example.com/?q=\udcff", "bad_chars"),
    ("http://[fe80::1%25eth0]/x", "bad_host"),
    # Numeric, hex, and octal IPv4 shorthand hostnames and localhost names.
    ("http://2130706433/", "bad_host"),
    ("http://0x7f000001/", "bad_host"),
    ("http://0177.0.0.1/", "bad_host"),
    ("http://127.0.0.01/", "bad_host"),
    ("http://127.1/", "bad_host"),
    ("http://127.0.1/", "bad_host"),
    ("http://0x7f.0.0.1/", "bad_host"),
    ("http://256.0.0.1/", "bad_host"),
    ("http://127.0.0.1./", "bad_host"),
    ("http://localhost/game.cmx", "bad_host"),
    ("http://LOCALHOST:8000/game.cmx", "bad_host"),
    ("http://localhost./game.cmx", "bad_host"),
    ("https://sub.localhost/game.cmx", "bad_host"),
    ("https://sub.localhost./game.cmx", "bad_host"),
]


class Normalize(unittest.TestCase):
    def test_same(self):
        for typed, want in SAME:
            with self.subTest(typed=typed):
                self.assertEqual(urls.normalize(typed), want)
                # Normalizing is idempotent.
                self.assertEqual(urls.normalize(want), want)

    def test_bad(self):
        for typed, reason in BAD:
            with self.subTest(typed=typed):
                with self.assertRaises(urls.BadURL) as cm:
                    urls.normalize(typed)
                self.assertEqual(cm.exception.reason, reason, cm.exception.detail)
                self.assertTrue(cm.exception.detail)

    def test_different_games(self):
        distinct = ["https://example.com/a", "http://example.com/a", "https://example.com/a/",
                    "https://example.com/A", "https://example.com/a?", "https://example.com/a?x",
                    "https://example.com:8443/a", "https://www.example.com/a", "https://example.com/%7E",
                    "https://example.com/~"]
        ids = {urls.game_id(urls.normalize(u)) for u in distinct}
        self.assertEqual(len(ids), len(distinct))


class Ids(unittest.TestCase):
    def test_recognize_catalog_sources_only_at_add_time(self):
        self.assertEqual(urls.catalog_source(" team/moon-rally "),
                         "https://github.com/team/moon-rally/releases/latest/download/catalog.json")
        self.assertEqual(urls.catalog_source("https://GAMES.example:443/picks/catalog.json?v=1#top"),
                         "https://games.example/picks/catalog.json?v=1")
        for entered in ["https://studio/game", "https://games.example/a.cmx.json",
                        "team/..", "games.example/game", "team/repo/path", "ftp://studio/catalog.json",
                        "myserver/game.CMX", "myserver/game.cmx.json", "LocalHost/game", "localhost/game.cmx.json"]:
            self.assertIsNone(urls.catalog_source(entered))

    def test_id_is_sha256_prefix(self):
        n = "https://example.com/game.cmx"
        self.assertEqual(urls.game_id(n), hashlib.sha256(n.encode()).hexdigest()[:16])
        self.assertRegex(urls.game_id(n), r"^[0-9a-f]{16}$")

    def test_same_game_same_id(self):
        a = urls.game_id(urls.normalize("HTTPS://Example.com:443/game.cmx#top"))
        b = urls.game_id(urls.normalize("https://example.com/game.cmx"))
        self.assertEqual(a, b)

    def test_file_stem(self):
        for url, stem in (("https://e.com/games/space-race.cmx", "space-race"),
                          ("https://e.com/games/space-race.cmx.json", "space-race"),
                          ("https://e.com/games/space%20race.cmx?dl=1", "space race"),
                          ("https://e.com/games/space%20race.cmx.json?dl=1", "space race"),
                          ("https://e.com/games/", "games"),
                          ("https://e.com/", ""),
                          ("https://e.com/v1.2.3.cmx", "v1.2.3"),
                          ("https://e.com/v1.2.3.cmx.json", "v1.2.3"),
                          ("https://e.com/noext", "noext"),
                          # One line for the TV: no newline, NUL or escape from the URL.
                          ("https://e.com/a%0Ab%00c%1B%5B2J.cmx", "a b c [2J"),
                          ("https://e.com/" + "x" * 300 + ".cmx", "x" * 100)):
            with self.subTest(url=url):
                self.assertEqual(urls.file_stem(url), stem)

    def test_manifest_and_cart_url_derivation(self):
        self.assertEqual(
            urls.manifest_url("https://example.com/games/blocks.cmx"),
            "https://example.com/games/blocks.cmx.json",
        )
        self.assertEqual(
            urls.manifest_url("https://example.com/games/blocks.cmx?v=2"),
            "https://example.com/games/blocks.cmx.json?v=2",
        )
        self.assertEqual(
            urls.manifest_url("https://example.com/games/blocks.cmx.json"),
            "https://example.com/games/blocks.cmx.json",
        )
        self.assertEqual(
            urls.manifest_url("https://example.com/games/latest"),
            "https://example.com/games/latest",
        )
        # Pasting .cmx or .cmx.json lands on the exact same game ID.
        self.assertEqual(
            urls.game_id(urls.manifest_url(urls.normalize("https://example.com/blocks.cmx"))),
            urls.game_id(urls.manifest_url(urls.normalize("https://example.com/blocks.cmx.json"))),
        )
        self.assertEqual(
            urls.cart_url_from_manifest("https://example.com/games/blocks.cmx.json"),
            "https://example.com/games/blocks.cmx",
        )
        self.assertEqual(
            urls.cart_url_from_manifest("https://example.com/games/blocks.cmx.json?v=2"),
            "https://example.com/games/blocks.cmx?v=2",
        )
        self.assertIsNone(urls.cart_url_from_manifest("https://example.com/games/latest"))

    def test_local_urls_and_record_id(self):
        self.assertEqual(urls.local_url("com.example.blocks"), "local:com.example.blocks")
        self.assertTrue(urls.is_local_url("local:com.example.blocks"))
        self.assertTrue(urls.is_local_url("local:a-1.b-2.c"))
        for bad in ("", "blocks", "Com.Example.Blocks", "com..blocks", "com.example.blocks/x",
                    "a." + "b" * 128, None, 123):
            with self.subTest(bad=bad):
                with self.assertRaises(urls.BadURL) as cm:
                    urls.local_url(bad)
                self.assertEqual(cm.exception.reason, "bad_id")
        for non_local in ("", "local:", "local:blocks", "local:Com.Bad", "https://example.com/a.cmx", None):
            self.assertFalse(urls.is_local_url(non_local), non_local)
        self.assertEqual(urls.record_id("local:com.example.blocks"), urls.game_id("local:com.example.blocks"))
        self.assertEqual(
            urls.record_id("https://example.com/blocks.cmx"),
            urls.game_id("https://example.com/blocks.cmx.json"),
        )
        self.assertEqual(urls.file_stem("local:com.example.blocks"), "com.example.blocks")


if __name__ == "__main__":
    unittest.main()
