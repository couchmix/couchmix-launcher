#!/usr/bin/env python3
"""The install-time validator: one test per rule, with carts built here.

  python3 tests/test_library_validator.py -v        (from spike/; stdlib only)
"""

import io
import json
import os
import shutil
import tempfile
import time
import tracemalloc
import unittest
import zipfile

from test_library_kit import (DEFAULT_MANIFEST, MiB, big_zip, bomb_cart, cart, deflate, fixture, imp_func,
                              imp_global, imp_mem, imp_table, imp_tag, name, patch_declared_size,
                              raw_zip, section, spike_cart, thread_cart, wasm, write)

from library import validate

URL = "https://example.com/games/space-race.wasc"


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="m3lib-val-")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def check(self, data, url=URL, **kw):
        path = write(os.path.join(self.dir, "c.wasc"), data)
        return validate.validate(path, url=url, **kw)

    def refused(self, data, reason, **kw):
        r = self.check(data, **kw)
        self.assertFalse(r["ok"], r)
        self.assertEqual(r["reason"], reason, r["detail"])
        self.assertTrue(r["detail"])
        return r

    def accepted(self, data, **kw):
        r = self.check(data, **kw)
        self.assertTrue(r["ok"], (r["reason"], r["detail"]))
        return r


class ZipRules(Base):
    def test_minimal_cart_is_accepted(self):
        r = self.accepted(cart())
        self.assertEqual(r["meta"]["name"], "Test Cart")
        self.assertEqual(r["wasm"]["entry"], "cart.wasm")
        self.assertEqual(r["wasm"]["mem_min_bytes"], 64 * 1024)

    def test_not_a_zip(self):
        self.refused(b"\0asm\x01\x00\x00\x00" + b"x" * 100, "not_a_zip")
        self.refused(b"<!doctype html><html></html>", "not_a_zip")
        self.refused(b"", "not_a_zip")

    def test_prepended_data(self):
        # Junk in front: no magic at offset 0.
        self.refused(b"MZ junk" + cart(), "not_a_zip")
        # A whole zip in front of another: the magic is there, but the
        # archive Python finds (through the last central directory) doesn't
        # start at 0, and miniz might read it differently.
        self.refused(cart(manifest={"name": "decoy"}) + cart(), "zip_ambiguous")
        # Same, built by hand with relative offsets.
        inner = raw_zip([{"name": "cart.wasm", "data": wasm()}], prefix=b"PK\x03\x04" + b"\0" * 60)
        self.refused(inner, "zip_ambiguous")

    def test_truncated_zip(self):
        data = cart()
        self.refused(data[:len(data) - 30], "zip_damaged")

    def test_duplicate_names(self):
        self.refused(cart(files=[("cart.wasm", wasm())]), "zip_ambiguous")
        self.refused(cart(files=[("assets/a.png", b"1"), ("assets/a.png", b"2")]), "zip_ambiguous")

    def test_case_colliding_names(self):
        self.refused(cart(files=[("CART.WASM", wasm())]), "zip_ambiguous")
        self.refused(cart(files=[("Manifest.json", b"{}")]), "zip_ambiguous")
        self.refused(cart(files=[("a/B.png", b"1"), ("a/b.png", b"2")]), "zip_ambiguous")

    def test_compression_methods(self):
        self.accepted(cart(compression=zipfile.ZIP_STORED))
        self.accepted(cart(compression=zipfile.ZIP_DEFLATED))
        self.refused(cart(compression=zipfile.ZIP_BZIP2), "zip_unsupported")
        self.refused(cart(compression=zipfile.ZIP_LZMA), "zip_unsupported")

    def test_encrypted_entry(self):
        data = raw_zip([{"name": "manifest.json", "data": b"{}"},
                        {"name": "cart.wasm", "data": wasm(), "flags": 0x1}])
        self.refused(data, "zip_unsupported")

    def test_wasc_size_cap(self):
        data = cart()
        self.accepted(data, caps={"wasc_bytes": len(data)})
        self.refused(data, "too_large", caps={"wasc_bytes": len(data) - 1})

    def test_the_caps(self):
        # Raised on 2026-10-07 for much bigger games (docs/MILESTONE_003.md):
        # the archive and its total, not what cart.wasm may be. One entry
        # went from 256 MiB to 512 MiB on 2026-10-08.
        GiB = 1 << 30
        self.assertEqual(validate.CAPS, {"wasc_bytes": 16 * GiB, "wasm_bytes": 128 * MiB,
                                         "entry_bytes": 512 * MiB, "total_bytes": 64 * GiB,
                                         "entries": 100_000, "directory_bytes": 64 * MiB,
                                         "manifest_bytes": MiB})

    def test_wasm_declared_size_cap(self):
        # Declares 129 MiB, holds a few hundred bytes: refused on the
        # declaration alone, before anything is inflated.
        self.refused(patch_declared_size(cart(compression=zipfile.ZIP_STORED), "cart.wasm", 129 * MiB),
                     "file_too_large")

    def test_single_entry_cap(self):
        data = cart(files=[("assets/big.bin", b"x")], compression=zipfile.ZIP_STORED)
        # One file over its cap: file_too_large, which the launcher says
        # apart from a game that's too big.
        r = self.refused(patch_declared_size(data, "assets/big.bin", 513 * MiB), "file_too_large")
        self.assertEqual(r["detail"], "'assets/big.bin' unpacks to 513 MiB; the limit is 512 MiB")
        self.accepted(patch_declared_size(data, "assets/big.bin", 512 * MiB), full=False)
        self.accepted(patch_declared_size(data, "assets/big.bin", 300 * MiB), full=False)

    def test_no_entry_the_runner_cant_size(self):
        # The runner gives an asset's size as an int32: whatever the caps
        # say, 2 GiB or more is refused.
        data = cart(files=[("assets/big.bin", b"x")], compression=zipfile.ZIP_STORED)
        caps = {"entry_bytes": 4 << 30}
        self.accepted(patch_declared_size(data, "assets/big.bin", (1 << 31) - 1), caps=caps, full=False)
        r = self.refused(patch_declared_size(data, "assets/big.bin", 1 << 31), "file_too_large", caps=caps)
        self.assertIn("the limit is 2 GiB", r["detail"])

    def test_total_unpacked_cap(self):
        # 255 assets of 256 MiB are 63.75 GiB: in. 257 are over 64 GiB.
        def assets(n):
            return raw_zip([{"name": "manifest.json", "data": json.dumps(DEFAULT_MANIFEST).encode()},
                            {"name": "cart.wasm", "data": wasm()}]
                           + [{"name": f"assets/{i}.bin", "data": b"x", "usize": 256 * MiB} for i in range(n)])
        r = self.accepted(assets(255), full=False)
        self.assertEqual(r["wasm"]["unpacked_total"] >> 20, 255 * 256)
        r = self.refused(assets(257), "too_large")
        self.assertIn("unpacks to 64.3 GiB; the limit is 64 GiB", r["detail"])
        self.refused(assets(255), "too_large", caps={"total_bytes": 1 << 30})

    def test_entry_count_cap(self):
        self.assertEqual(validate.CAPS["entries"], 100_000)  # the reference host's limit
        files = [(f"a/{i}", b"") for i in range(50)]
        r = self.refused(cart(files=files, compression=zipfile.ZIP_STORED), "too_large", caps={"entries": 51})
        self.assertIn("files", r["detail"])
        self.accepted(cart(files=files[:20]), caps={"entries": 51})

    def test_entry_count_counted_before_parsing(self):
        # The end record claims 2 entries; the directory holds 60. zipfile
        # would build all 60 (or millions) before anyone could count them.
        entries = [{"name": "manifest.json", "data": b"{}"}, {"name": "cart.wasm", "data": wasm()}]
        entries += [{"name": f"a/{i}", "data": b""} for i in range(58)]
        data = bytearray(raw_zip(entries))
        eocd = data.rfind(b"PK\x05\x06")
        data[eocd + 8:eocd + 12] = b"\x02\x00\x02\x00"
        r = self.refused(bytes(data), "too_large", caps={"entries": 50})
        self.assertIn("more than 50", r["detail"])

    def test_entry_count_with_a_zip64_directory(self):
        # Over 65,535 entries the end record moves to zip64, and the count
        # has to find the directory the same way zipfile does.
        files = [(f"a/{i}", b"") for i in range(70_000)]
        data = cart(files=files, compression=zipfile.ZIP_STORED)
        self.assertIn(b"PK\x06\x06", data[-200:])
        self.accepted(data)
        self.refused(data, "too_large", caps={"entries": 69_999})
        self.refused(b"PK\x03\x04" + b"\0" * 60 + data, "zip_ambiguous")

    def test_directory_size_cap(self):
        # Entries with 64 KiB comments: zipfile reads the directory whole
        # and keeps every comment, so it's the directory's size that the
        # check costs, whatever the entry count. A 125 MiB cart of 2,000
        # took 299 MiB to check, and a bigger one was killed by the fetch
        # worker's 512M MemoryMax, again on every Retry.
        def commented(n):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr("manifest.json", json.dumps(DEFAULT_MANIFEST))
                z.writestr("cart.wasm", wasm())
                for i in range(n):
                    zi = zipfile.ZipInfo(f"a/{i}")
                    zi.comment = b"c" * 65535
                    z.writestr(zi, b"")
            return buf.getvalue()

        data = commented(40)  # 2.5 MiB of directory
        self.accepted(data)
        r = self.refused(data, "too_large", caps={"directory_bytes": MiB})
        self.assertIn("directory is", r["detail"])
        # Over the 64 MiB cap: refused before the directory is read.
        path = write(os.path.join(self.dir, "c.wasc"), commented(1100))
        tracemalloc.start()
        try:
            r = validate.validate(path, url=URL)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertEqual((r["reason"], r["detail"]),
                         ("too_large", "the cartridge's directory is 69 MiB; the limit is 64 MiB"))
        self.assertLess(peak, 4 * MiB)

    def test_progress_follows_the_full_pass(self):
        data = cart(files=[(f"assets/{i}.bin", os.urandom(300_000)) for i in range(4)],
                    compression=zipfile.ZIP_STORED)
        seen = []
        r = self.accepted(data, progress=lambda done, total: seen.append((done, total)))
        total = seen[-1][1]
        self.assertEqual(seen[-1], (total, total))
        self.assertGreater(total, 1_200_000)
        self.assertEqual([d for d, _ in seen], sorted(d for d, _ in seen))
        self.assertGreater(len(seen), 4)
        self.assertTrue(r["full"])
        seen.clear()
        self.accepted(data, full=False, progress=lambda *a: seen.append(a))
        self.assertEqual(seen, [], "the quick check reads no entry")

    def test_zip_bomb_declared_honestly(self):
        # 300 MiB of zeros that packs to ~300 KB: refused from the
        # central directory, without inflating.
        data = bomb_cart(300 * MiB)
        self.assertLess(len(data), 2 * MiB)
        t = time.monotonic()
        self.refused(data, "file_too_large")
        self.assertLess(time.monotonic() - t, 1.0)

    def test_zip_bomb_lying_about_its_size(self):
        # Declares 4 KiB and really holds 300 MiB: zipfile stops at the
        # declared size, so it's cheap either way. The full check finds the
        # CRC wrong; the quick one judges the prefix alone.
        data = bomb_cart(300 * MiB, declared=4096)
        t = time.monotonic()
        self.refused(data, "zip_damaged")
        r = self.check(data, full=False)
        self.assertLess(time.monotonic() - t, 1.0)
        self.assertLessEqual(r["wasm"]["prefix_bytes"] if r["wasm"] else 0, 4096)

    def test_crc_of_every_entry(self):
        # One flipped byte in an asset (stored, so it stays readable): only
        # inflating every entry notices, as the runner would mid-game.
        good = cart(files=[("assets/level.bin", b"level data " * 100)], compression=zipfile.ZIP_STORED)
        bad = bytearray(good)
        bad[bad.find(b"level data ") + 3] ^= 0x01
        r = self.refused(bytes(bad), "zip_damaged")
        self.assertIn("assets/level.bin", r["detail"])
        self.assertTrue(r["full"])
        self.assertTrue(self.check(bytes(bad), full=False)["ok"])
        self.accepted(good)


class Zip64(Base):
    """Carts over 4 GiB, which are zip64, built as files of holes so they
    cost nothing on disk. Assets are 256 MiB."""

    def big(self, n, **kw):
        return big_zip(os.path.join(self.dir, "big.wasc"), [(f"assets/{i:02}.bin", 256 * MiB) for i in range(n)],
                       **kw)

    def test_over_4_gib(self):
        # 20 x 256 MiB: 5 GiB, its last entries and its directory past
        # 4 GiB, written by Python's zipfile (zip64 offsets from 2 GiB on,
        # but in an archive big enough for miniz's check of them).
        path = self.big(20)
        self.assertGreater(os.path.getsize(path), 5 << 30)
        with zipfile.ZipFile(path) as z:
            self.assertGreater(z.getinfo("late.txt").header_offset, 1 << 32)
        r = validate.validate(path, full=False)
        self.assertTrue(r["ok"], r["detail"])
        self.assertEqual(r["wasm"]["unpacked_total"] >> 20, 20 * 256)
        r = validate.validate(path)
        self.assertTrue((r["ok"], r["full"]), r["detail"])

    def test_zip64_offsets_from_2_gib(self):
        # 11 x 256 MiB: 2.75 GiB. Python's zipfile gives the offsets past
        # 2 GiB only in their zip64 field, which the runner reads since the
        # fork's zip64-local-header-offset fix; so does this.
        path = self.big(11)
        with zipfile.ZipFile(path) as z:
            self.assertGreater(z.getinfo("assets/08.bin").header_offset, 1 << 31)
        r = validate.validate(path, full=False)
        self.assertTrue(r["ok"], r["detail"])
        # As with zip64 only where a field can't hold the value (Info-ZIP,
        # Go, Java).
        r = validate.validate(self.big(11, zip64_limit=0xFFFFFFFE), full=False)
        self.assertTrue(r["ok"], r["detail"])

    def test_a_small_cart_with_a_zip64_offset(self):
        # The same, small: one entry's offset only in its zip64 field, with
        # 32-bit sizes, in an archive of a few hundred bytes (checked
        # against the runner itself in test_library_supervisor).
        path = big_zip(os.path.join(self.dir, "z.wasc"), [("assets/a.bin", 100)], zip64_limit=150, late=False)
        with zipfile.ZipFile(path) as z:
            self.assertGreater(z.getinfo("assets/a.bin").header_offset, 150)
        r = validate.validate(path)
        self.assertTrue((r["ok"], r["full"]), r["detail"])
        self.assertTrue(validate.validate(big_zip(path, [("assets/a.bin", 100)]))["ok"])

    def test_an_offset_past_the_end_is_damage(self):
        data = bytearray(cart(files=[("assets/a.bin", b"a" * 50)], compression=zipfile.ZIP_STORED))
        cd = data.rfind(b"PK\x01\x02")
        data[cd + 42:cd + 46] = (len(data) - 40).to_bytes(4, "little")
        r = self.refused(bytes(data), "zip_damaged")
        self.assertIn("past its end", r["detail"])


class ManifestRules(Base):
    def test_no_manifest_uses_defaults(self):
        r = self.accepted(cart(manifest=None))
        m = r["meta"]
        self.assertEqual(m["name"], "space-race")
        self.assertEqual(m["name_source"], "url")
        self.assertIsNone(m["version"])
        self.assertEqual(m["players"], 1)
        self.assertEqual(m["domains"], [])
        self.assertIsNone(r["manifest"])

    def test_not_json(self):
        self.refused(cart(manifest="{not json"), "manifest_damaged")
        self.refused(cart(manifest=b"\xff\xfe\x00"), "manifest_damaged")

    def test_not_an_object(self):
        self.refused(cart(manifest="[1, 2]"), "manifest_damaged")
        self.refused(cart(manifest='"name"'), "manifest_damaged")
        self.refused(cart(manifest="null"), "manifest_damaged")

    def test_manifest_size_cap(self):
        big = {"name": "x", "pad": "y" * (validate.CAPS["manifest_bytes"] + 1)}
        self.refused(cart(manifest=big), "manifest_damaged")

    def test_abi_4_is_accepted(self):
        for abi in (4, 4.0):
            self.assertEqual(self.accepted(cart(manifest={**DEFAULT_MANIFEST, "abi": abi}))["meta"]["abi"], 4)

    def test_abi_1_to_3_is_refused_as_older(self):
        for abi in (1, 2, 3, 3.0):
            r = self.refused(cart(manifest={**DEFAULT_MANIFEST, "abi": abi}), "abi_unsupported")
            self.assertEqual(r["detail"], f"built for wasmcart ABI {int(abi)}; this console plays ABI 4")
            self.assertEqual(r["meta"]["abi"], int(abi))
            # What the game page shows comes from the manifest all the same.
            self.assertEqual(r["meta"]["name"], "Test Cart")

    def test_abi_above_4_is_refused_as_newer(self):
        for abi in (5, 99):
            r = self.refused(cart(manifest={**DEFAULT_MANIFEST, "abi": abi}), "abi_too_new")
            self.assertEqual(r["detail"], f"built for wasmcart ABI {abi}; this console plays ABI 4")

    def test_abi_that_isnt_a_version(self):
        for abi in (0, -1):
            r = self.refused(cart(manifest={**DEFAULT_MANIFEST, "abi": abi}), "abi_unsupported")
            self.assertIn("isn't a wasmcart version", r["detail"])

    def test_no_abi_is_the_runners_to_judge(self):
        # The manifest is optional, and so is its abi (wasmcart 0.31.0's
        # SPEC.md): the runner checks the version the cart reports, and
        # refuses a wrong one (test_library_supervisor's old carts). An abi
        # that isn't a number is no abi, as cJSON reads it.
        for abi in ("3", "4", None, True, [3]):
            r = self.accepted(cart(manifest=dict(DEFAULT_MANIFEST, abi=abi)))
            self.assertIsNone(r["meta"]["abi"])
        m = dict(DEFAULT_MANIFEST)
        del m["abi"]
        self.assertIsNone(self.accepted(cart(manifest=m))["meta"]["abi"])
        self.assertIsNone(self.accepted(cart(manifest=None))["meta"]["abi"])

    def test_abi_refusal(self):
        self.assertIsNone(validate.abi_refusal(None))
        self.assertIsNone(validate.abi_refusal(validate.ABI))
        self.assertEqual(validate.abi_refusal(3)[0], "abi_unsupported")
        self.assertEqual(validate.abi_refusal(5)[0], "abi_too_new")

    def test_v4_fixture(self):
        # Upstream's hello.wasc at v0.31.0, the first ABI 4 release.
        r = self.accepted(fixture("hello-v4.wasc"))
        self.assertEqual((r["meta"]["name"], r["meta"]["abi"]), ("hello", 4))

    def test_name_fallbacks(self):
        self.assertEqual(self.accepted(cart(manifest={"name": "  Moon   Lander "}))["meta"]["name"], "Moon Lander")
        for bad in ("", "   ", 7, None, ["x"]):
            r = self.accepted(cart(manifest={"name": bad}))
            self.assertEqual((r["meta"]["name"], r["meta"]["name_source"]), ("space-race", "url"))
        r = self.accepted(cart(manifest={}), url="https://example.com/")
        self.assertEqual((r["meta"]["name"], r["meta"]["name_source"]), ("Untitled game", "default"))
        r = self.accepted(cart(manifest={}), url=None)
        self.assertEqual(r["meta"]["name"], "Untitled game")
        self.assertEqual(len(self.accepted(cart(manifest={"name": "x" * 500}))["meta"]["name"]), 100)

    def test_name_and_version_are_one_line_of_text(self):
        m = self.accepted(cart(manifest={"name": "Moon\nLander\x00\x1b[2J", "version": "1.0\r\n\t"}))["meta"]
        self.assertEqual((m["name"], m["version"]), ("Moon Lander [2J", "1.0"))
        m = self.accepted(cart(manifest={"name": "\x00\n", "version": "\x07"}))["meta"]
        self.assertEqual((m["name"], m["name_source"], m["version"]), ("space-race", "url", None))

    def test_version(self):
        self.assertEqual(self.accepted(cart(manifest={"version": "0.9 beta"}))["meta"]["version"], "0.9 beta")
        self.assertIsNone(self.accepted(cart(manifest={"version": 2}))["meta"]["version"])
        self.assertIsNone(self.accepted(cart(manifest={}))["meta"]["version"])

    def test_players(self):
        for given, shown in ((None, 1), (1, 1), (2, 2), (4, 4), (0, None), (5, None), ("2", None),
                             (True, None), (2.5, None)):
            m = {} if given is None else {"players": given}
            r = self.accepted(cart(manifest=m))
            self.assertEqual(r["meta"]["players"], shown, given)
            if shown is None:
                self.assertTrue(r["meta"]["notes"])
        # The runner reads 0 as 1, but 5 or -1 as a slot count it can't use.
        notes = lambda p: self.accepted(cart(manifest={"players": p}))["meta"]["notes"][0]  # noqa: E731
        self.assertIn("treats it as 1", notes(0))
        self.assertIn("treats it as 1", notes("2"))
        self.assertNotIn("treats it as 1", notes(5))
        self.assertNotIn("treats it as 1", notes(-1))

    def test_not_provided_fields(self):
        m = self.accepted(cart(manifest={**DEFAULT_MANIFEST, "creator": "someone"}))["meta"]
        self.assertEqual((m["creator"], m["description"], m["cover"]), (None, None, None))

    def test_custom_entry(self):
        r = self.accepted(cart(manifest={"entry": "game/main.wasm"}, wasm_name="game/main.wasm"))
        self.assertEqual(r["wasm"]["entry"], "game/main.wasm")
        self.refused(cart(manifest={"entry": "missing.wasm"}), "no_wasm")
        # A non-string entry means the default, as in the runner.
        self.accepted(cart(manifest={"entry": 5}))

    def test_entry_found_case_insensitively(self):
        # miniz looks names up ignoring case, so the runner would find it.
        self.accepted(cart(wasm_name="CART.WASM"))

    def test_entry_names_the_runner_cant_look_up(self):
        # It keeps 255 bytes of the name and compares raw bytes.
        long = "a" * 252 + ".wasm"
        for entry in (long, "ca\x00rt.wasm", "spiel/über.wasm"):
            self.refused(cart(manifest={"entry": entry}, wasm_name=entry), "manifest_damaged")
        ok = "a" * 250 + ".wasm"
        self.accepted(cart(manifest={"entry": ok}, wasm_name=ok))

    def test_keys_are_read_as_the_runner_reads_them(self):
        # cJSON ignores case in keys.
        r = self.accepted(cart(manifest={"Name": "Shouty", "PLAYERS": 2, "Net": {"Domains": ["a.example.com"]}}))
        self.assertEqual((r["meta"]["name"], r["meta"]["players"], r["meta"]["domains"]),
                         ("Shouty", 2, ["a.example.com"]))
        self.refused(cart(manifest={"ABI": 3}), "abi_unsupported")
        # Two keys the same but for case: cJSON takes the first, json the
        # last, so the domains checked here wouldn't be the ones it uses.
        raw = '{"NET": {"domains": ["127.0.0.1"]}, "net": {"domains": ["ok.example.com"]}}'
        r = self.refused(cart(manifest=raw), "manifest_damaged")
        self.assertIn("twice", r["detail"])
        self.refused(cart(manifest='{"abi": 4, "abi": 3}'), "manifest_damaged")
        self.refused(cart(manifest='{"net": {"domains": ["a.com"], "Domains": ["b.com"]}}'), "manifest_damaged")

    def test_utf8_only(self):
        # json.loads would read UTF-16; cJSON wouldn't.
        raw = json.dumps({"name": "x", "abi": 4}).encode("utf-16")
        self.refused(cart(manifest=raw), "manifest_damaged")
        self.refused(cart(manifest=b"\xef\xbb\xbf" + b'{"name": "x"}'), "manifest_damaged")

    def test_no_wasm(self):
        self.refused(cart(wasm_bytes=False), "no_wasm")


class NetRules(Base):
    def net(self, domains, key="domains"):
        return cart(manifest={**DEFAULT_MANIFEST, "net": {key: domains}})

    def test_good_domains_are_listed(self):
        good = ["api.mygame.com", "Leaderboard.Example.com", "nas", "bücher.de", "1.2.3.4.example",
                "3d.games.io"]
        r = self.accepted(self.net(good))
        self.assertEqual(r["meta"]["domains"], good)

    def test_websocket_spelling(self):
        r = self.accepted(self.net(["ws.example.com"], key="websocket"))
        self.assertEqual(r["meta"]["domains"], ["ws.example.com"])
        self.refused(self.net(["*.example.com"], key="websocket"), "bad_net_domains")

    def test_domains_win_over_websocket(self):
        m = {**DEFAULT_MANIFEST, "net": {"domains": ["a.example.com"], "websocket": ["*.bad"]}}
        self.assertEqual(self.accepted(cart(manifest=m))["meta"]["domains"], ["a.example.com"])

    def test_no_net(self):
        self.assertEqual(self.accepted(cart())["meta"]["domains"], [])
        self.assertEqual(self.accepted(cart(manifest={"net": {}}))["meta"]["domains"], [])

    def test_refused_domains(self):
        cases = {
            "*.example.com": "wildcard", "*": "wildcard",
            "127.0.0.1": "raw IP", "10.0.0.7": "raw IP", "::1": "raw IP", "[2001:db8::1]": "raw IP",
            "localhost": "localhost", "game.localhost": "localhost", "LOCALHOST.": "localhost",
            "example.com:8080": "port",
            "https://example.com": "scheme", "wss://example.com": "scheme",
            "example.com/path": "path",
            "": "not a domain", "exa mple.com": "not a domain", "-bad-.com": "not a domain",
            # What inet_aton and the URL parser read as an IPv4 address.
            "127.1": "raw IP", "2130706433": "raw IP", "0x7f.1": "raw IP", "0x7f000001": "raw IP",
            "0177.0.0.1": "raw IP", "10.0.0.7.": "raw IP",
            "a" * 64 + ".com": "not a domain", ("a" * 60 + ".") * 5 + "com": "not a domain",
        }
        for d, why in cases.items():
            r = self.refused(self.net(["ok.example.com", d]), "bad_net_domains")
            self.assertIn(why, r["detail"], d)
        self.refused(self.net([7]), "bad_net_domains")

    def test_at_most_8(self):
        doms = [f"h{i}.example.com" for i in range(8)]
        self.accepted(self.net(doms))
        r = self.refused(self.net(doms + ["h8.example.com"]), "bad_net_domains")
        self.assertIn("at most 8", r["detail"])


class WasmRules(Base):
    def test_missing_exports(self):
        self.refused(cart(wasm_bytes=wasm(funcs=("wc_render",))), "wasm_missing_export")
        self.refused(cart(wasm_bytes=wasm(funcs=("wc_get_info",))), "wasm_missing_export")
        self.refused(cart(wasm_bytes=wasm(export_memory=False)), "wasm_missing_export")
        # Exported, but not as a function.
        w = wasm(funcs=("wc_get_info",), imports=[imp_global("env", "g")], exports=[("wc_render", 3, 0)])
        self.refused(cart(wasm_bytes=w), "wasm_missing_export")

    def test_import_modules(self):
        ok = [imp_func("env", "wc_log"), imp_func("gl", "glClear"),
              imp_func("wasi_snapshot_preview1", "fd_write"), imp_func("wasi_unstable", "proc_exit")]
        self.accepted(cart(wasm_bytes=wasm(imports=ok)))
        for mod in ("wasi", "js", "GL", "env2", ""):
            self.refused(cart(wasm_bytes=wasm(imports=[imp_func(mod, "x")])), "wasm_bad_import")
        # From "wasi", thread-spawn only (Threads).
        r = self.refused(cart(wasm_bytes=wasm(imports=[imp_func("wasi", "thread_spawn")])), "wasm_bad_import")
        self.assertIn("only the function thread-spawn", r["detail"])

    def test_frame_yield(self):
        # Refused only with asyncify, where the stub never resumes the cart.
        yielding = [imp_func("env", "wc_frame_yield")]
        for asyncify in ("wc_yield_buffer", "asyncify_start_unwind"):
            w = wasm(imports=yielding, exports=[(asyncify, 0, 1)])
            self.refused(cart(wasm_bytes=w), "wasm_frame_yield")
        # Needs m009-carts' v4 yieldcart.wasc: the v3 one is refused for its ABI first.
        self.refused(fixture("yieldcart.wasc"), "wasm_frame_yield")
        # Without it, the stub is a no-op and the cart runs.
        self.accepted(cart(wasm_bytes=wasm(imports=yielding)))

    def test_imported_memory(self):
        # Since 2026-10-08, as the runner takes it, with threads or
        # without (Threads).
        r = self.accepted(cart(wasm_bytes=wasm(imports=[imp_mem()], memory=None, export_memory=True)))
        self.assertEqual((r["wasm"]["mem_imported"], r["wasm"]["threads"]), (True, False))

    def test_shared_and_64bit_memory(self):
        # Shared memory the cart defines loads; 64-bit memory doesn't.
        r = self.accepted(cart(wasm_bytes=wasm(memory=(1, 10, 0x02))))
        self.assertTrue(r["wasm"]["mem_shared"])
        self.assertFalse(r["wasm"]["mem_imported"])
        self.assertFalse(r["wasm"]["threads"])
        r = self.refused(cart(wasm_bytes=wasm(memory=(1, None, 0x04))), "wasm_memory")
        self.assertIn("64-bit", r["detail"])

    def test_limits_v8_wont_compile(self):
        # The runner's compile errors, checked against it in
        # test_library_supervisor's ThreadsRealRunner.
        for memory, why in (((1, None, 0x02), "shared but has no maximum"),
                            ((17, 16, 0), "starts at 17 pages, more than its maximum of 16"),
                            ((1, 65537, 0), "goes up to 65537 pages; WebAssembly's limit is 65536 (4 GiB)"),
                            ((65537, None, 0), "goes up to 65537 pages")):
            r = self.refused(cart(wasm_bytes=wasm(memory=memory)), "wasm_memory", memory_budget=8 << 30)
            self.assertIn(why, r["detail"])
        self.accepted(cart(wasm_bytes=wasm(memory=(16, 16, 0x02))))

    def test_sjlj_fixture(self):
        # A real cart with a shared memory of its own and wasm exceptions.
        # Needs m009-carts' v4 sjlj.wasc: the v3 one is refused for its ABI.
        self.accepted(fixture("sjlj.wasc"))

    def test_invoke_imports(self):
        # Stubbed to return 0: every call made through one is skipped.
        r = self.refused(cart(wasm_bytes=wasm(imports=[imp_func("env", "invoke_vii")])), "wasm_bad_import")
        self.assertIn("invoke_vii", r["detail"])

    def test_imports_the_stubs_cant_satisfy(self):
        # The runner stubs a missing table as an empty funcref table with no
        # maximum, and a missing global as a mutable i32: anything else is
        # a LinkError at instantiate.
        self.accepted(cart(wasm_bytes=wasm(imports=[imp_table("env", "t", 0)])))
        self.accepted(cart(wasm_bytes=wasm(imports=[imp_global("env", "g", 0x7F, mutable=True)])))
        for imp in (imp_table("env", "t", 1), imp_table("env", "t", 0, 10), imp_table("env", "t", 0, elem=0x6F),
                    imp_global("env", "g", 0x7F, mutable=False), imp_global("env", "g", 0x7E, mutable=True),
                    imp_global("env", "g", 0x7C, mutable=True), imp_tag("env", "e")):
            self.refused(cart(wasm_bytes=wasm(imports=[imp])), "wasm_bad_import")

    def test_no_memory(self):
        self.refused(cart(wasm_bytes=wasm(memory=None, export_memory=False)), "wasm_missing_export")
        self.refused(cart(wasm_bytes=wasm(memory=None, export_memory=True)), "wasm_memory")

    def test_memory_budget(self):
        pages = 1024 * MiB // (64 * 1024)  # exactly 1 GiB
        r = self.accepted(cart(wasm_bytes=wasm(memory=(pages, None, 0))))
        self.assertEqual(r["wasm"]["mem_min_bytes"], 1024 * MiB)
        self.assertIsNone(r["wasm"]["mem_max_bytes"])
        self.refused(cart(wasm_bytes=wasm(memory=(pages + 1, None, 0))), "memory_over_budget")
        self.refused(cart(wasm_bytes=wasm(memory=(100, None, 0))), "memory_over_budget",
                     memory_budget=99 * 64 * 1024)
        # A declared maximum over the budget is fine: most carts declare 4 GiB.
        self.accepted(cart(wasm_bytes=wasm(memory=(1, 65536, 0))))

    def test_damaged_wasm(self):
        self.refused(cart(wasm_bytes=b"this is not wasm"), "wasm_damaged")
        self.refused(cart(wasm_bytes=b"\0asm\x02\x00\x00\x00"), "wasm_damaged")
        good = wasm()
        self.refused(cart(wasm_bytes=good[:22]), "wasm_damaged")  # inside the memory section
        self.refused(cart(wasm_bytes=b"\0asm\x01\x00\x00\x00" + b"\x2a\x01\x00"), "wasm_damaged")

    def test_stops_at_the_code_section(self):
        # 8 MiB of garbage where the function bodies should be, then more
        # garbage: the structural checks never parse it.
        junk = os.urandom(1024) * (8 * 1024)
        w = wasm(code=junk, tail=b"\xff" * 1000)
        r = self.accepted(cart(wasm_bytes=w))
        self.assertLess(r["wasm"]["prefix_bytes"], 400)
        self.assertGreater(r["wasm"]["bytes"], 8 * MiB)

    def test_stops_at_the_export_section(self):
        # Custom sections after the exports aren't read at all.
        w = wasm(customs=[("producers", b"x" * (3 * MiB))])
        r = self.accepted(cart(wasm_bytes=w))
        self.assertLess(r["wasm"]["prefix_bytes"], 400)

    def test_skips_custom_sections_before_the_imports(self):
        early = section(0, name("name") + b"x" * (3 * MiB))
        r = self.accepted(cart(wasm_bytes=wasm(imports=[imp_func("env", "wc_log")], early=early)))
        self.assertGreater(r["wasm"]["prefix_bytes"], 3 * MiB)
        self.assertEqual(r["wasm"]["imports"], 1)

    def test_empty_sections_dont_spin(self):
        # 16 MiB of zeros is 8 million empty custom sections, which took
        # Python 3.5 s on the Pi. Thousands of sections aren't a cart.
        t = time.monotonic()
        r = self.refused(cart(wasm_bytes=wasm(early=bytes(16 * MiB))), "wasm_damaged", full=False)
        self.assertIn("sections", r["detail"])
        self.assertLess(time.monotonic() - t, 1.0)
        # A few hundred are fine.
        self.accepted(cart(wasm_bytes=wasm(early=bytes(600))))

    def test_parsed_section_cap(self):
        imports = [imp_func("env", "wc_" + "x" * 1000 + str(i)) for i in range(17 * 1024)]
        r = self.refused(cart(wasm_bytes=wasm(imports=imports)), "wasm_damaged", full=False)
        self.assertIn("limit", r["detail"])

    def test_gl_detection_and_stubs(self):
        r = self.accepted(cart(wasm_bytes=wasm()))
        self.assertFalse(r["meta"]["gl"])
        r = self.accepted(cart(wasm_bytes=wasm(imports=[imp_func("gl", "glClear")])))
        self.assertTrue(r["meta"]["gl"])
        self.assertEqual(r["meta"]["stubbed_gl"], [])
        # The runner registers GL functions in env too, and treats an env
        # gl<Capital> import as GL.
        self.assertTrue(self.accepted(cart(wasm_bytes=wasm(imports=[imp_func("env", "glViewport")])))["meta"]["gl"])
        self.assertFalse(self.accepted(cart(wasm_bytes=wasm(imports=[imp_func("env", "global_x")])))["meta"]["gl"])
        r = self.accepted(cart(wasm_bytes=wasm(imports=[imp_func("gl", "glClear"), imp_func("gl", "glVertexAttrib4f"),
                                                        imp_func("gl", "glGetShaderSource")])))
        self.assertEqual(r["meta"]["stubbed_gl"], ["glGetShaderSource", "glVertexAttrib4f"])
        self.assertTrue(any("stubs" in n for n in r["meta"]["notes"]))

    def test_timer_query_core_and_ext_import_routes(self):
        # The complete guest query interface in the pinned native gl_table.
        # Both import modules reach the same callbacks; install metadata must
        # not describe those calls as fallback stubs. Runtime capabilities
        # remain the driver's decision, not the validator's.
        queries = ["glGenQueries", "glDeleteQueries", "glIsQuery",
                   "glBeginQuery", "glEndQuery", "glQueryCounter",
                   "glGetQueryiv", "glGetQueryObjectiv", "glGetQueryObjectuiv",
                   "glGetQueryObjecti64v", "glGetQueryObjectui64v", "glGetInteger64v"]
        for module in ("gl", "env"):
            with self.subTest(module=module):
                names = [alias for query in queries for alias in (query, query + "EXT")]
                r = self.accepted(cart(wasm_bytes=wasm(imports=[imp_func(module, n) for n in names])))
                self.assertTrue(r["meta"]["gl"])
                self.assertEqual(r["meta"]["stubbed_gl"], [])

    def test_query_imports_outside_pinned_interface_remain_stubs(self):
        # Do not broaden this to every GL query variant: these functions
        # have no callback in the pinned native table.
        names = ["glBeginQueryIndexed", "glQueryCounterARB", "glGetQueryObjectui64vNV"]
        for module in ("gl", "env"):
            with self.subTest(module=module):
                r = self.accepted(cart(wasm_bytes=wasm(imports=[imp_func(module, n) for n in names])))
                self.assertEqual(r["meta"]["stubbed_gl"], sorted(names))
                self.assertTrue(any("stubs" in note for note in r["meta"]["notes"]))


class Threads(Base):
    """WASI threads, as wasm32-wasip1-threads builds them: wasi.thread-spawn
    imported, wasi_thread_start exported, and env.memory imported, shared;
    and an imported memory without threads. Taken since 2026-10-08, as the
    runner runs them (cart_host.cpp, 3b). Each refusal is a cart the runner
    can't run either, but for a second memory beside an imported one,
    which is the console's own rule; test_library_supervisor's
    ThreadsRealRunner runs the runner on each, and on what's taken."""

    def threaded(self, mem_imports, memory=None):
        """A threaded module with these memory imports, and memory defined."""
        return cart(wasm_bytes=wasm(imports=[imp_func("wasi", "thread-spawn")] + mem_imports, memory=memory,
                                    export_memory=False, exports=[("wasi_thread_start", 0, 1)]))

    def test_a_threaded_cart(self):
        w = self.accepted(thread_cart())["wasm"]
        self.assertEqual((w["threads"], w["mem_imported"], w["mem_shared"]), (True, True, True))
        self.assertEqual((w["mem_min_bytes"], w["mem_max_bytes"]), (64 * 1024, MiB))
        # The memory needn't be exported too: the runner takes the import.
        self.assertTrue(self.accepted(thread_cart(export_memory=False))["wasm"]["threads"])
        self.accepted(self.threaded([imp_mem(1, 16, 0x02)]))

    def test_spawn_and_start_come_in_pairs(self):
        r = self.refused(thread_cart(start=False), "wasm_missing_export")
        self.assertIn("doesn't export wasi_thread_start", r["detail"])
        r = self.refused(thread_cart(spawn=False), "wasm_bad_import")
        self.assertIn("doesn't import wasi.thread-spawn", r["detail"])
        # A thread-spawn that isn't a function, or a wasi_thread_start.
        w = wasm(imports=[imp_global("wasi", "thread-spawn", mutable=True), imp_mem(1, 16, 0x02)], memory=None,
                 export_memory=False, exports=[("wasi_thread_start", 0, 0)])
        self.refused(cart(wasm_bytes=w), "wasm_bad_import")
        w = wasm(imports=[imp_func("wasi", "thread-spawn"), imp_mem(1, 16, 0x02)], memory=None,
                 export_memory=False, exports=[("wasi_thread_start", 2, 0)])
        self.refused(cart(wasm_bytes=w), "wasm_missing_export")

    def test_its_memory_is_imported(self):
        r = self.refused(thread_cart(imported=False), "wasm_memory")
        self.assertIn("uses WASI threads but defines its memory", r["detail"])

    def test_its_memory_is_shared(self):
        r = self.refused(thread_cart(memory=(1, 16, 0)), "wasm_memory")
        self.assertIn("isn't shared", r["detail"])

    def test_a_cart_without_threads_may_import_its_memory(self):
        # The runner builds any imported memory to its limits, threads or
        # not: a wasm32-wasip1-threads build that never spawns a thread is
        # one of these.
        for memory in ((1, 16, 0), (1, 16, 0x02), (1, None, 0)):
            for export_memory in (True, False):
                w = self.accepted(thread_cart(memory=memory, spawn=False, start=False,
                                              export_memory=export_memory))["wasm"]
                self.assertEqual((w["threads"], w["mem_imported"], w["mem_shared"]),
                                 (False, True, bool(memory[2])))
        # Its maximum counts against the budget too, when it has one.
        r = self.refused(thread_cart(memory=(1, 32768, 0), spawn=False, start=False), "memory_over_budget")
        self.assertIn("can grow to 2048 MiB", r["detail"])
        self.assertIsNone(self.accepted(thread_cart(memory=(1, None, 0), spawn=False, start=False))
                          ["wasm"]["mem_max_bytes"])

    def test_no_64_bit_memory(self):
        r = self.refused(thread_cart(memory=(1, 16, 0x06)), "wasm_memory")
        self.assertIn("64-bit", r["detail"])

    def test_limits_v8_wont_compile(self):
        for memory, why in (((1, None, 0x02), "shared but has no maximum"),
                            ((17, 16, 0x02), "starts at 17 pages, more than its maximum of 16"),
                            ((1, 65537, 0x02), "goes up to 65537 pages")):
            r = self.refused(thread_cart(memory=memory), "wasm_memory", memory_budget=8 << 30)
            self.assertIn(why, r["detail"])
        # 4 GiB is the most there is, and in under a budget that big.
        self.accepted(thread_cart(memory=(1, 65536, 0x02)), memory_budget=4 << 30)

    def test_its_memory_under_any_name(self):
        # The runner builds it wherever the cart imports it (wasm-ld's
        # --import-memory=MODULE,NAME), and the workers pass it to every
        # memory import.
        for where in (("env", "mem"), ("wasi_snapshot_preview1", "memory"), ("js", "mem")):
            self.assertTrue(self.accepted(thread_cart(memory_import=where))["wasm"]["threads"], where)
        # From "gl" it's a GL cart, as for the runner.
        self.assertTrue(self.accepted(thread_cart(memory_import=("gl", "memory")))["meta"]["gl"])
        self.assertFalse(self.accepted(thread_cart())["meta"]["gl"])
        # But not from "wasi": a threaded cart's "wasi" is the runner's
        # thread-spawn alone. Without threads, it's there.
        r = self.refused(thread_cart(memory_import=("wasi", "memory")), "wasm_memory")
        self.assertIn("imports its memory as wasi.memory", r["detail"])
        self.accepted(thread_cart(memory=(1, 16, 0), spawn=False, start=False, memory_import=("wasi", "memory")))

    def test_one_memory(self):
        r = self.refused(self.threaded([imp_mem(1, 16, 0x02), imp_mem(1, 16, 0x02)]), "wasm_memory")
        self.assertIn("more than one memory", r["detail"])
        r = self.refused(self.threaded([imp_mem(1, 16, 0x02)], memory=(1, 16, 0x02)), "wasm_memory")
        self.assertIn("more than one memory", r["detail"])
        self.refused(thread_cart(also_define=(1, 16, 0x02)), "wasm_memory")
        self.refused(thread_cart(memory=(1, 16, 0), spawn=False, start=False, also_define=(1, 16, 0)),
                     "wasm_memory")

    def test_the_budget_counts_its_maximum(self):
        gib = 16384  # pages: 1 GiB, Rust's wasip1-threads default
        r = self.accepted(thread_cart(memory=(1, gib, 0x02)))
        self.assertEqual(r["wasm"]["mem_max_bytes"], 1 << 30)
        r = self.refused(thread_cart(memory=(1, gib + 1, 0x02)), "memory_over_budget")
        self.assertEqual(r["detail"], "the cart's memory can grow to 1025 MiB; the limit is 1024 MiB")
        r = self.refused(thread_cart(memory=(1, 65536, 0x02)), "memory_over_budget")
        self.assertIn("can grow to 4096 MiB", r["detail"])
        self.refused(thread_cart(memory=(1, 16, 0x02)), "memory_over_budget", memory_budget=512 * 1024)
        # Its start, as for any cart.
        r = self.refused(thread_cart(memory=(gib + 1, gib + 1, 0x02)), "memory_over_budget")
        self.assertIn("to start", r["detail"])
        # A maximum the cart defines for itself still isn't counted.
        self.accepted(cart(wasm_bytes=wasm(memory=(1, 65536, 0x02))))


class RefusalLifted(Base):
    """validate.refusal_lifted: a cart refused by a rule since dropped, or
    a cap since raised, may be taken now (the store's reconcile offers it
    for download again). One refused by today's rules never is, so a game
    refused again stays refused."""

    def lifted(self, reason, detail, **caps):
        return validate.refusal_lifted(reason, detail, caps or None)

    def test_a_file_over_the_old_cap(self):
        self.assertTrue(self.lifted("file_too_large", "'video.bin' unpacks to 300 MiB; the limit is 256 MiB"))
        self.assertTrue(self.lifted("file_too_large", "'video.bin' unpacks to 512 MiB; the limit is 256 MiB"))
        # A name with a ' in it, as repr() quotes it.
        self.assertTrue(self.lifted("file_too_large", '"it\'s.bin" unpacks to 400 MiB; the limit is 256 MiB'))
        # Over today's cap too, or refused by it.
        for detail in ("'video.bin' unpacks to 600 MiB; the limit is 256 MiB",
                       "'video.bin' unpacks to 1.5 GiB; the limit is 256 MiB",
                       "'video.bin' unpacks to 513 MiB; the limit is 512 MiB",
                       "'video.bin' unpacks to 300 MiB; the limit is 512 MiB"):
            self.assertFalse(self.lifted("file_too_large", detail), detail)
        # The supervisor's own cap (--max-entry-bytes).
        self.assertTrue(self.lifted("file_too_large", "'video.bin' unpacks to 600 MiB; the limit is 512 MiB",
                                    entry_bytes=1 << 30))
        self.assertFalse(self.lifted("file_too_large", "'video.bin' unpacks to 300 MiB; the limit is 256 MiB",
                                     entry_bytes=256 * MiB))
        # cart.wasm's cap hasn't moved.
        self.assertFalse(self.lifted("file_too_large", "cart.wasm unpacks to 130 MiB; the limit is 128 MiB"))

    def test_the_cart_over_an_old_cap(self):
        self.assertTrue(self.lifted("too_large", "the cartridge unpacks to 40 GiB; the limit is 32 GiB"))
        self.assertTrue(self.lifted("too_large", "the cartridge is 6.2 GiB; the limit is 4 GiB"))
        self.assertFalse(self.lifted("too_large", "the cartridge is 20 GiB; the limit is 4 GiB"))
        # The directory's cap, the entry count: unchanged, and not sizes of the cart.
        self.assertFalse(self.lifted("too_large", "the cartridge's directory is 70 MiB; the limit is 64 MiB"))
        self.assertFalse(self.lifted("too_large", "the cartridge has 100001 files; the limit is 100000"))

    def test_the_old_memory_and_threads_rules(self):
        for reason, detail in (
                ("wasm_memory", "cart.wasm imports its memory instead of defining it"),
                ("wasm_bad_import", "cart.wasm imports from 'wasi', which this console doesn't provide"),
                ("wasm_memory", "cart.wasm imports its memory instead of defining it, "
                                "and only a threaded cart (WASI threads) may"),
                ("wasm_memory", "cart.wasm imports its memory as env.mem; a threaded cart's is env.memory")):
            self.assertTrue(self.lifted(reason, detail), detail)
        for reason, detail in (
                ("wasm_bad_import", "cart.wasm imports from 'foo', which this console doesn't provide"),
                ("wasm_memory", "cart.wasm uses 64-bit memory"),
                ("wasm_memory", "cart.wasm imports its memory instead of defining it"[:20]),
                ("wasm_missing_export", "cart.wasm doesn't export its memory"),
                ("abi_unsupported", "built for wasmcart ABI 3; this console plays ABI 4"),
                ("wasm_memory", None)):
            self.assertFalse(self.lifted(reason, detail), detail)

    def test_todays_refusals_stay(self):
        # Each of these, refused again after a download, isn't offered
        # again at the next start.
        refusals = [self.refused(data, reason) for data, reason in (
            (thread_cart(memory=(1, 16, 0)), "wasm_memory"),
            (thread_cart(memory=(1, 16, 0x06)), "wasm_memory"),
            (thread_cart(memory_import=("wasi", "memory")), "wasm_memory"),
            (thread_cart(also_define=(1, 16, 0x02)), "wasm_memory"),
            (thread_cart(imported=False), "wasm_memory"),
            (thread_cart(start=False), "wasm_missing_export"),
            (thread_cart(spawn=False), "wasm_bad_import"),
            (thread_cart(memory=(1, 65536, 0x02)), "memory_over_budget"),
            (cart(wasm_bytes=wasm(imports=[imp_func("wasi", "fd_write")])), "wasm_bad_import"),
            (cart(wasm_bytes=wasm(imports=[imp_func("foo", "bar")])), "wasm_bad_import"),
            (cart(wasm_bytes=wasm(export_memory=False)), "wasm_missing_export"),
            (patch_declared_size(cart(files=[("assets/big.bin", b"x")]), "assets/big.bin", 512 * MiB + 1),
             "file_too_large"),
            (patch_declared_size(cart(), "cart.wasm", 128 * MiB + 1), "file_too_large"),
        )]
        for r in refusals:
            self.assertFalse(validate.refusal_lifted(r["reason"], r["detail"]), r["detail"])


class RealCarts(Base):
    # These need m009-carts' v4 builds of the spike carts and the savecart
    # fixture: the v3 ones are refused for their ABI.
    def test_spike_carts(self):
        for name, gl in (("probe.wasc", False), ("crash.wasc", False), ("hang.wasc", False),
                         ("memhog.wasc", False), ("hello_gl.wasc", True)):
            r = self.accepted(spike_cart(name))
            self.assertEqual(r["meta"]["gl"], gl, name)

    def test_savecart(self):
        r = self.accepted(fixture("savecart.wasc"))
        self.assertEqual((r["meta"]["name"], r["meta"]["version"], r["meta"]["abi"]), ("savecart", "1.0.0", 4))

    def test_a_real_v3_cart(self):
        # m009-carts' probe-v3.wasc: the spike's probe from before v4.
        r = self.refused(fixture("probe-v3.wasc"), "abi_unsupported")
        self.assertEqual((r["meta"]["name"], r["meta"]["abi"]), ("probe", 3))
        self.assertEqual(r["detail"], "built for wasmcart ABI 3; this console plays ABI 4")

    def test_result_is_json(self):
        r = self.accepted(spike_cart("probe.wasc"))
        self.assertEqual(json.loads(json.dumps(r)), r)

    def test_missing_file(self):
        r = validate.validate(os.path.join(self.dir, "nope.wasc"))
        self.assertEqual(r["reason"], "missing")

    def test_deflate_helper_roundtrip(self):
        # The hand-built zips use raw deflate; make sure zipfile agrees.
        w = wasm()
        data = raw_zip([{"name": "cart.wasm", "data": deflate(w), "method": 8,
                         "crc": __import__("zlib").crc32(w), "usize": len(w)}])
        self.accepted(data)


if __name__ == "__main__":
    unittest.main()
