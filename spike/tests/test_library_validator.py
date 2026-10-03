#!/usr/bin/env python3
"""The install-time validator: one test per rule, with carts built here.

  python3 tests/test_library_validator.py -v        (from spike/; stdlib only)
"""

import json
import os
import shutil
import tempfile
import time
import unittest
import zipfile

from test_library_kit import (DEFAULT_MANIFEST, MiB, bomb_cart, cart, deflate, fixture, imp_func,
                              imp_global, imp_mem, patch_declared_size, raw_zip, spike_cart, wasm,
                              write)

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

    def test_wasm_declared_size_cap(self):
        # Declares 129 MiB, holds a few hundred bytes: refused on the
        # declaration alone, before anything is inflated.
        self.refused(patch_declared_size(cart(compression=zipfile.ZIP_STORED), "cart.wasm", 129 * MiB),
                     "too_large")

    def test_single_entry_cap(self):
        data = cart(files=[("assets/big.bin", b"x")], compression=zipfile.ZIP_STORED)
        self.refused(patch_declared_size(data, "assets/big.bin", 257 * MiB), "too_large")

    def test_total_unpacked_cap(self):
        files = [(f"assets/{i}.bin", b"x") for i in range(5)]
        data = cart(files=files, compression=zipfile.ZIP_STORED)
        for n, _ in files:
            data = patch_declared_size(data, n, 250 * MiB)  # 5 x 250 MiB > 1 GiB
        r = self.refused(data, "too_large")
        self.assertIn("unpacks to", r["detail"])

    def test_entry_count_cap(self):
        files = [(f"a/{i}", b"") for i in range(validate.CAPS["entries"])]
        r = self.refused(cart(files=files, compression=zipfile.ZIP_STORED), "too_large")
        self.assertIn("files", r["detail"])
        self.accepted(cart(files=files[:20]))

    def test_zip_bomb_declared_honestly(self):
        # 300 MiB of zeros that packs to ~300 KB: refused from the
        # central directory, without inflating.
        data = bomb_cart(300 * MiB)
        self.assertLess(len(data), 2 * MiB)
        t = time.monotonic()
        self.refused(data, "too_large")
        self.assertLess(time.monotonic() - t, 1.0)

    def test_zip_bomb_lying_about_its_size(self):
        # Declares 4 KiB and really holds 300 MiB: zipfile stops at the
        # declared size, and the validator never asks for more than the
        # prefix, so it's cheap and the cart (which has a valid prefix) is
        # judged on that prefix alone.
        data = bomb_cart(300 * MiB, declared=4096)
        t = time.monotonic()
        r = self.check(data)
        self.assertLess(time.monotonic() - t, 1.0)
        self.assertLessEqual(r["wasm"]["prefix_bytes"] if r["wasm"] else 0, 4096)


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

    def test_abi_above_3_is_refused(self):
        for abi in (4, 4.0, 99):
            r = self.refused(cart(manifest={**DEFAULT_MANIFEST, "abi": abi}), "abi_unsupported")
            self.assertIn("newer wasmcart", r["detail"])
            self.assertEqual(r["meta"]["abi"], int(abi))

    def test_abi_1_to_3_and_odd_values_are_accepted(self):
        for abi in (1, 2, 3, "4", None, True, [4]):
            m = dict(DEFAULT_MANIFEST, abi=abi)
            r = self.accepted(cart(manifest=m))
            self.assertEqual(r["meta"]["abi"], abi if isinstance(abi, int) and not isinstance(abi, bool) else None)
        m = dict(DEFAULT_MANIFEST)
        del m["abi"]
        self.accepted(cart(manifest=m))

    def test_v4_fixture(self):
        r = self.refused(fixture("hello-v4.wasc"), "abi_unsupported")
        self.assertEqual(r["meta"]["name"], "hello")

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

    def test_no_wasm(self):
        self.refused(cart(wasm_bytes=False), "no_wasm")


class NetRules(Base):
    def net(self, domains, key="domains"):
        return cart(manifest={**DEFAULT_MANIFEST, "net": {key: domains}})

    def test_good_domains_are_listed(self):
        r = self.accepted(self.net(["api.mygame.com", "Leaderboard.Example.com", "nas", "bücher.de"]))
        self.assertEqual(r["meta"]["domains"], ["api.mygame.com", "Leaderboard.Example.com", "nas", "bücher.de"])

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

    def test_frame_yield(self):
        self.refused(cart(wasm_bytes=wasm(imports=[imp_func("env", "wc_frame_yield")])), "wasm_frame_yield")
        self.refused(fixture("yieldcart.wasc"), "wasm_frame_yield")

    def test_imported_memory(self):
        self.refused(cart(wasm_bytes=wasm(imports=[imp_mem()], memory=None, export_memory=True)), "wasm_memory")

    def test_shared_and_64bit_memory(self):
        self.refused(cart(wasm_bytes=wasm(memory=(1, 10, 0x02))), "wasm_memory")
        r = self.refused(cart(wasm_bytes=wasm(memory=(1, None, 0x04))), "wasm_memory")
        self.assertIn("64-bit", r["detail"])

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
        # garbage: the validator never reads it.
        junk = os.urandom(1024) * (8 * 1024)
        w = wasm(code=junk, tail=b"\xff" * 1000)
        r = self.accepted(cart(wasm_bytes=w))
        self.assertLess(r["wasm"]["prefix_bytes"], 400)
        self.assertGreater(r["wasm"]["bytes"], 8 * MiB)

    def test_skips_custom_sections_before_code(self):
        w = wasm(customs=[("producers", b"x" * (3 * MiB))])
        r = self.accepted(cart(wasm_bytes=w))
        self.assertGreater(r["wasm"]["prefix_bytes"], 3 * MiB)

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


class RealCarts(Base):
    def test_spike_carts(self):
        for name, gl in (("probe.wasc", False), ("crash.wasc", False), ("hang.wasc", False),
                         ("memhog.wasc", False), ("hello_gl.wasc", True)):
            r = self.accepted(spike_cart(name))
            self.assertEqual(r["meta"]["gl"], gl, name)

    def test_savecart(self):
        r = self.accepted(fixture("savecart.wasc"))
        self.assertEqual((r["meta"]["name"], r["meta"]["version"], r["meta"]["abi"]), ("savecart", "1.0.0", 3))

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
