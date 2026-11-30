#!/usr/bin/env python3
"""Unit tests for library.bundle (`game.json` parser, compare_update, pack --write-bundle).

  python3 tests/test_library_bundle.py -v
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from test_library_kit import CONSOLE, DEFAULT_MANIFEST, elf

from library import bundle
from runner import manifest as mf, pack

VALID_SHA = "a" * 64


def raw_bundle(**overrides):
    obj = {
        "couchmix_bundle": 1,
        "release": 3,
        "name": "Blocks",
        "version": "1.2.0",
        "creator": "You",
        "description": "Line 1\r\nLine 2",
        "cart": {
            "url": "blocks-1.2.0.cmx",
            "sha256": VALID_SHA.upper(),
            "size": 123456,
        },
    }
    obj.update(overrides)
    return json.dumps(obj).encode("utf-8")


class BundleParseTests(unittest.TestCase):
    def test_valid_full_and_relative_url(self):
        parsed = bundle.parse(
            raw_bundle(),
            base_url="https://games.example.com/blocks/game.json",
        )
        self.assertEqual(parsed["format"], 1)
        self.assertEqual(parsed["release"], 3)
        self.assertEqual(parsed["name"], "Blocks")
        self.assertEqual(parsed["version"], "1.2.0")
        self.assertEqual(parsed["creator"], "You")
        self.assertEqual(parsed["description"], "Line 1\nLine 2")
        self.assertEqual(
            parsed["cart"],
            {
                "url": "https://games.example.com/blocks/blocks-1.2.0.cmx",
                "sha256": VALID_SHA,
                "size": 123456,
            },
        )

    def test_minimal_required_fields_and_unknown_keys_ignored(self):
        data = json.dumps({
            "couchmix_bundle": 1,
            "cart": {"url": "../v2/game.cmx", "sha256": "0123456789abcdef" * 4},
            "packs": [{"id": "hd", "url": "hd.cmxp"}],
            "future_flag": True,
        }).encode("utf-8")
        parsed = bundle.parse(data, base_url="https://cdn.example.com/sub/dir/index.json")
        self.assertIsNone(parsed["release"])
        self.assertIsNone(parsed["name"])
        self.assertIsNone(parsed["cart"]["size"])
        self.assertEqual(parsed["cart"]["url"], "https://cdn.example.com/sub/v2/game.cmx")

    def test_https_to_http_downgrade_refused_unless_allow_http(self):
        data = json.dumps({
            "couchmix_bundle": 1,
            "cart": {"url": "http://mirror.example.com/game.cmx", "sha256": VALID_SHA},
        }).encode("utf-8")
        with self.assertRaises(mf.Refused) as ctx:
            bundle.parse(data, base_url="https://example.com/game.json", allow_http=False)
        self.assertEqual(ctx.exception.reason, "bundle_damaged")

        allowed = bundle.parse(data, base_url="https://example.com/game.json", allow_http=True)
        self.assertEqual(allowed["cart"]["url"], "http://mirror.example.com/game.cmx")

    def test_duplicate_keys_refused(self):
        raw = b'{"couchmix_bundle": 1, "couchmix_bundle": 1, "cart": {"url": "g.cmx", "sha256": "' + VALID_SHA.encode() + b'"}}'
        with self.assertRaises(mf.Refused) as ctx:
            bundle.parse(raw, base_url="https://example.com/game.json")
        self.assertEqual(ctx.exception.reason, "bundle_damaged")

    def test_oversized_bundle_refused(self):
        big = b'{"couchmix_bundle": 1, "pad": "' + b"a" * (bundle.BUNDLE_MAX + 10) + b'"}'
        with self.assertRaises(mf.Refused) as ctx:
            bundle.parse(big, base_url="https://example.com/game.json")
        self.assertEqual(ctx.exception.reason, "bundle_damaged")

    def test_wrong_format_version_refused(self):
        with self.assertRaises(mf.Refused) as ctx:
            bundle.parse(raw_bundle(couchmix_bundle=2), base_url="https://example.com/game.json")
        self.assertEqual(ctx.exception.reason, "format_unsupported")

    def test_non_bundle_json_raises_not_a_bundle(self):
        with self.assertRaises(bundle.NotABundle):
            bundle.parse(b'{"hello": 1}', base_url="https://example.com/game.json")

    def test_invalid_json_refused(self):
        with self.assertRaises(mf.Refused) as ctx:
            bundle.parse(b"{not json", base_url="https://example.com/game.json")
        self.assertEqual(ctx.exception.reason, "bundle_damaged")

    def test_invalid_fields_refused(self):
        for bad_rel in (0, -1, 1.5, "2", True):
            with self.assertRaises(mf.Refused, msg=f"release={bad_rel!r}") as ctx:
                bundle.parse(raw_bundle(release=bad_rel), base_url="https://example.com/game.json")
            self.assertEqual(ctx.exception.reason, "bundle_damaged")

        for bad_sha in ("abc", "z" * 64, 123, None):
            with self.assertRaises(mf.Refused, msg=f"sha={bad_sha!r}") as ctx:
                bundle.parse(
                    raw_bundle(cart={"url": "g.cmx", "sha256": bad_sha}),
                    base_url="https://example.com/game.json",
                )
            self.assertEqual(ctx.exception.reason, "bundle_damaged")

        for bad_size in (0, -5, 1.25, "100", False):
            with self.assertRaises(mf.Refused, msg=f"size={bad_size!r}") as ctx:
                bundle.parse(
                    raw_bundle(cart={"url": "g.cmx", "sha256": VALID_SHA, "size": bad_size}),
                    base_url="https://example.com/game.json",
                )
            self.assertEqual(ctx.exception.reason, "bundle_damaged")

        for bad_url in ("", "ftp://example.com/g.cmx", "http://user:pw@example.com/g.cmx", "http://[::1/g.cmx"):
            with self.assertRaises(mf.Refused, msg=f"url={bad_url!r}") as ctx:
                bundle.parse(
                    raw_bundle(cart={"url": bad_url, "sha256": VALID_SHA}),
                    base_url="https://example.com/game.json",
                )
            self.assertEqual(ctx.exception.reason, "bundle_damaged")

    def test_size_exceeding_max_cart_bytes_refused(self):
        with self.assertRaises(mf.Refused) as ctx:
            bundle.parse(
                raw_bundle(),
                base_url="https://example.com/game.json",
                max_cart_bytes=1024,
            )
        self.assertEqual(ctx.exception.reason, "too_large")

    def test_compare_update(self):
        info = bundle.parse(raw_bundle(release=5), base_url="https://example.com/game.json")
        self.assertEqual(bundle.compare_update(VALID_SHA.upper(), 1, info), "up_to_date")
        self.assertEqual(bundle.compare_update(VALID_SHA.upper(), 5, info), "up_to_date")
        # Lower release is always a rollback, even if cart SHA-256 matches installed.
        self.assertEqual(bundle.compare_update(VALID_SHA.upper(), 6, info), "rollback")
        self.assertEqual(bundle.compare_update("b" * 64, 6, info), "rollback")
        self.assertEqual(bundle.compare_update("b" * 64, 4, info), "update_available")
        self.assertEqual(bundle.compare_update("b" * 64, 5, info), "update_available")
        no_rel = bundle.parse(raw_bundle(release=None), base_url="https://example.com/game.json")
        self.assertEqual(bundle.compare_update("b" * 64, 99, no_rel), "update_available")

    def test_resolve_base_url(self):
        # 2-hop GitHub Releases chain: picks tag hop without query string.
        self.assertEqual(
            bundle.resolve_base_url(
                [
                    "https://github.com/o/r/releases/latest/download/game.json",
                    "https://github.com/o/r/releases/download/v1.0/game.json",
                    "https://release-assets.githubusercontent.com/1/uuid?sp=r&sig=abc",
                ],
                fallback="https://release-assets.githubusercontent.com/1/uuid?sp=r&sig=abc",
            ),
            "https://github.com/o/r/releases/download/v1.0/game.json",
        )
        # 1-hop direct tag URL -> signed blob URL: picks the initial request URL.
        self.assertEqual(
            bundle.resolve_base_url(
                [
                    "https://github.com/o/r/releases/download/v1.0/game.json",
                    "https://release-assets.githubusercontent.com/1/uuid?sp=r&sig=abc",
                ],
                fallback="https://release-assets.githubusercontent.com/1/uuid?sp=r&sig=abc",
            ),
            "https://github.com/o/r/releases/download/v1.0/game.json",
        )
        # Vanity redirect without query string: picks the final URL.
        self.assertEqual(
            bundle.resolve_base_url(
                [
                    "https://alice.dev/blocks",
                    "https://cdn.alice.dev/games/v2/game.json",
                ],
                fallback="https://cdn.alice.dev/games/v2/game.json",
            ),
            "https://cdn.alice.dev/games/v2/game.json",
        )
        # Combined vanity + GitHub Releases chain: picks the tag hop.
        self.assertEqual(
            bundle.resolve_base_url(
                [
                    "https://alice.dev/blocks.json",
                    "https://github.com/o/r/releases/latest/download/game.json",
                    "https://github.com/o/r/releases/download/v1.0/game.json",
                    "https://release-assets.githubusercontent.com/1/uuid?sp=r&sig=abc",
                ],
                fallback="https://release-assets.githubusercontent.com/1/uuid?sp=r&sig=abc",
            ),
            "https://github.com/o/r/releases/download/v1.0/game.json",
        )
        # All-query chain: falls back to final_url.
        self.assertEqual(
            bundle.resolve_base_url(
                ["https://example.com/sub/game.json?v=1"],
                fallback="https://example.com/sub/game.json?v=1",
            ),
            "https://example.com/sub/game.json?v=1",
        )
        self.assertEqual(
            bundle.resolve_base_url(
                [
                    "https://a.example.com/game.json?ref=1",
                    "https://b.example.com/v2/game.json?sig=2",
                ],
                fallback="https://b.example.com/v2/game.json?sig=2",
            ),
            "https://b.example.com/v2/game.json?sig=2",
        )


class PackBundleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bundle-pack-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_build_index_and_cli_write_bundle(self):
        src = os.path.join(self.tmp, "src")
        os.makedirs(os.path.join(src, "bin"))
        with open(os.path.join(src, "bin", "game"), "wb") as f:
            f.write(elf())
        with open(os.path.join(src, "manifest.json"), "w") as f:
            json.dump({**DEFAULT_MANIFEST, "name": "PackBundle", "version": "2.1.0"}, f)

        cmx_path = os.path.join(self.tmp, "dist", "pack-2.1.0.cmx")
        json_path = os.path.join(self.tmp, "dist", "game.json")
        os.makedirs(os.path.dirname(cmx_path), exist_ok=True)
        pack_py = os.path.join(CONSOLE, "runner", "pack.py")
        p = subprocess.run(
            [
                sys.executable,
                pack_py,
                src,
                "-o",
                cmx_path,
                "--write-bundle",
                json_path,
                "--release",
                "4",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        with open(cmx_path, "rb") as f:
            cmx_bytes = f.read()
        with open(json_path, "rb") as f:
            raw = f.read()
        parsed = bundle.parse(raw, base_url="https://example.com/dist/game.json")
        self.assertEqual(parsed["release"], 4)
        self.assertEqual(parsed["name"], "PackBundle")
        self.assertEqual(parsed["version"], "2.1.0")
        self.assertEqual(parsed["cart"]["url"], "https://example.com/dist/pack-2.1.0.cmx")
        self.assertEqual(parsed["cart"]["sha256"], hashlib.sha256(cmx_bytes).hexdigest())
        self.assertEqual(parsed["cart"]["size"], len(cmx_bytes))

        # Explicit --cart-url override and direct build_index call
        json_cdn = os.path.join(self.tmp, "dist", "cdn.json")
        p2 = subprocess.run(
            [
                sys.executable,
                pack_py,
                src,
                "-o",
                cmx_path,
                "--write-bundle",
                json_cdn,
                "--cart-url",
                "https://cdn.example.com/pack-2.1.0.cmx",
                "--release",
                "5",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(p2.returncode, 0, p2.stderr)
        with open(json_cdn, "rb") as f:
            parsed2 = bundle.parse(f.read(), base_url="https://example.com/dist/cdn.json")
        self.assertEqual(parsed2["cart"]["url"], "https://cdn.example.com/pack-2.1.0.cmx")
        self.assertEqual(parsed2["release"], 5)

        idx = bundle.build_index(cmx_path, "https://cdn.example.com/pack-2.1.0.cmx", release=6)
        self.assertEqual(idx["release"], 6)
        self.assertEqual(idx["cart"]["sha256"], hashlib.sha256(cmx_bytes).hexdigest())

    def test_pack_refuses_same_output_and_bundle_path(self):
        src = os.path.join(self.tmp, "src2")
        os.makedirs(os.path.join(src, "bin"))
        with open(os.path.join(src, "bin", "game"), "wb") as f:
            f.write(elf())
        with open(os.path.join(src, "manifest.json"), "w") as f:
            json.dump(DEFAULT_MANIFEST, f)
        out = os.path.join(self.tmp, "same.cmx")
        pack_py = os.path.join(CONSOLE, "runner", "pack.py")
        p = subprocess.run(
            [sys.executable, pack_py, src, "-o", out, "--write-bundle", out],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(p.returncode, 0)
        self.assertFalse(os.path.exists(out))

    def test_pack_encodes_special_filename_and_bounds_large_description(self):
        src = os.path.join(self.tmp, "src3")
        os.makedirs(os.path.join(src, "bin"))
        with open(os.path.join(src, "bin", "game"), "wb") as f:
            f.write(elf())
        with open(os.path.join(src, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(
                {**DEFAULT_MANIFEST, "name": "Special", "description": "é" * 12000},
                f,
                ensure_ascii=False,
            )
        cmx_path = os.path.join(self.tmp, "Chapter #1.cmx")
        json_path = os.path.join(self.tmp, "game.json")
        pack_py = os.path.join(CONSOLE, "runner", "pack.py")
        p = subprocess.run(
            [sys.executable, pack_py, src, "-o", cmx_path, "--write-bundle", json_path],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        with open(json_path, "rb") as f:
            raw = f.read()
        self.assertLessEqual(len(raw), bundle.BUNDLE_MAX)
        parsed = bundle.parse(raw, base_url="https://example.com/dir/game.json")
        self.assertEqual(parsed["cart"]["url"], "https://example.com/dir/Chapter%20%231.cmx")
        self.assertLessEqual(len(parsed["description"]), 1000)


if __name__ == "__main__":
    unittest.main()
