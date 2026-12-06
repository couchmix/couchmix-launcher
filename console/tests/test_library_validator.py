#!/usr/bin/env python3
"""The install-time validator and the unpacking: one test per rule, with
carts built here around programs written byte by byte, and real programs
from gcc when it's there (the sim image has it).

  python3 tests/test_library_validator.py -v        (from console/; stdlib only)
"""

import glob
import io
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import tracemalloc
import unittest
import zipfile
import zlib

from test_library_kit import (ADDON_MANIFEST, DEFAULT_MANIFEST, EM_X86_64, MiB, PNG, SDL2, CARTS, CONSOLE, big_zip,
                              bomb_cart, cart, deflate, elf, no_present_program, patch_declared_size, raw_zip,
                              console_cart, static_program, with_manifest, write, write_cart, x86_program)

from library import validate

URL = "https://example.com/games/space-race.cmx.json"
SMALLFS = os.environ.get("COUCHMIX_TEST_SMALLFS")


def manifest(**kw):
    """DEFAULT_MANIFEST with kw; a value of None takes the key out."""
    m = {**DEFAULT_MANIFEST, **kw}
    return {k: v for k, v in m.items() if v is not None}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="cmx-library-val-")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def path(self, data, name="c.cmx", manifest_data=DEFAULT_MANIFEST):
        p = os.path.join(self.dir, name)
        mpath = p + ".json"
        if os.path.lexists(mpath):
            os.unlink(mpath)
        if isinstance(manifest_data, dict) and manifest_data != DEFAULT_MANIFEST:
            data = with_manifest(data, manifest_data)
        return write_cart(p, data, manifest=manifest_data)

    def check(self, data, url=URL, manifest_data=DEFAULT_MANIFEST, **kw):
        return validate.validate(self.path(data, manifest_data=manifest_data), url=url, **kw)

    def refused(self, data, reason, manifest_data=DEFAULT_MANIFEST, **kw):
        r = self.check(data, manifest_data=manifest_data, **kw)
        self.assertFalse(r["ok"], r)
        self.assertEqual(r["reason"], reason, r["detail"])
        self.assertTrue(r["detail"])
        return r

    def accepted(self, data, manifest_data=DEFAULT_MANIFEST, **kw):
        r = self.check(data, manifest_data=manifest_data, **kw)
        self.assertTrue(r["ok"], (r["reason"], r["detail"]))
        return r


class ZipRules(Base):
    def test_minimal_cart_is_accepted(self):
        r = self.accepted(cart())
        self.assertEqual(r["meta"]["name"], "Test Cart")
        self.assertEqual(r["program"]["exec"], ["bin/game"])
        self.assertEqual(r["program"]["path"], "bin/game")
        self.assertEqual(r["program"]["bytes"], len(elf()))
        self.assertEqual(r["program"]["interp"], validate.mf.INTERP)
        self.assertEqual(r["program"]["needed"], [SDL2, "libc.so.6"])
        self.assertEqual((r["save_max"], r["meta"]["save_max"]), (64 * MiB, 64 * MiB))
        self.assertEqual((r["files"], r["unpacked_total"]),
                         (1, len(elf())))
        self.assertTrue(r["full"])
        self.assertEqual(json.loads(json.dumps(r)), r)

    def test_not_a_zip(self):
        self.refused(elf(), "not_a_zip")
        self.refused(b"<!doctype html><html></html>", "not_a_zip")
        self.refused(b"", "not_a_zip")

    def test_prepended_data(self):
        # Junk in front: no magic at offset 0.
        self.refused(b"MZ junk" + cart(), "not_a_zip")
        # A whole zip in front of another: the magic is there, but the
        # archive Python finds (through the last central directory) doesn't
        # start at 0, and another reader might read it differently.
        self.refused(cart(files=[("decoy", b"decoy")]) + cart(), "zip_ambiguous")
        # Same, built by hand with relative offsets.
        inner = raw_zip([{"name": "bin/game", "data": elf()}], prefix=b"PK\x03\x04" + b"\0" * 60)
        self.refused(inner, "zip_ambiguous")

    def test_truncated_zip(self):
        data = cart()
        self.refused(data[:len(data) - 30], "zip_damaged")

    def test_duplicate_names(self):
        self.refused(cart(files=[("bin/game", elf())]), "zip_ambiguous")
        self.refused(cart(files=[("assets/a.png", b"1"), ("assets/a.png", b"2")]), "zip_ambiguous")

    def test_case_colliding_names(self):
        self.refused(cart(files=[("BIN/GAME", elf())]), "zip_ambiguous")
        self.refused(cart(files=[("a/B.png", b"1"), ("a/b.png", b"2")]), "zip_ambiguous")

    def test_compression_methods(self):
        self.accepted(cart(compression=zipfile.ZIP_STORED))
        self.accepted(cart(compression=zipfile.ZIP_DEFLATED))
        self.refused(cart(compression=zipfile.ZIP_BZIP2), "zip_unsupported")
        self.refused(cart(compression=zipfile.ZIP_LZMA), "zip_unsupported")

    def test_encrypted_entry(self):
        data = raw_zip([{"name": "assets/a.txt", "data": b"hi"},
                        {"name": "bin/game", "data": elf(), "flags": 0x1}])
        self.refused(data, "zip_unsupported")

    def test_cart_size_cap(self):
        data = cart()
        self.accepted(data, caps={"cart_bytes": len(data)})
        r = self.refused(data, "too_large", caps={"cart_bytes": len(data) - 1})
        self.assertTrue(r["detail"].startswith("the cartridge is "))

    def test_the_caps(self):
        # The archive and its total; one file; the program's own cap; the
        # manifest's, runner/manifest.py's.
        GiB = 1 << 30
        self.assertEqual(validate.CAPS, {"cart_bytes": 16 * GiB, "program_bytes": 256 * MiB,
                                         "entry_bytes": 512 * MiB, "total_bytes": 64 * GiB,
                                         "entries": 100_000, "directory_bytes": 64 * MiB,
                                         "manifest_bytes": 64 * 1024})

    def test_single_entry_cap(self):
        data = cart(files=[("assets/big.bin", b"x")], compression=zipfile.ZIP_STORED)
        # One file over its cap: file_too_large, which the launcher says
        # apart from a game that's too big.
        r = self.refused(patch_declared_size(data, "assets/big.bin", 513 * MiB), "file_too_large")
        self.assertEqual(r["detail"], "'assets/big.bin' unpacks to 513 MiB; the limit is 512 MiB")
        self.accepted(patch_declared_size(data, "assets/big.bin", 512 * MiB), full=False)
        # Past 2 GiB too, where the cap allows it.
        caps = {"entry_bytes": 4 << 30}
        self.accepted(patch_declared_size(data, "assets/big.bin", 1 << 31), caps=caps, full=False)

    def test_total_unpacked_cap(self):
        # 255 assets of 256 MiB are 63.75 GiB: in. 257 are over 64 GiB.
        def assets(n):
            return raw_zip([{"name": "bin/game", "data": elf()}]
                           + [{"name": f"assets/{i}.bin", "data": b"x", "usize": 256 * MiB} for i in range(n)])
        r = self.accepted(assets(255), full=False)
        self.assertEqual(r["unpacked_total"] >> 20, 255 * 256)
        self.assertEqual(r["files"], 256)
        r = self.refused(assets(257), "too_large")
        self.assertIn("unpacks to 64.3 GiB; the limit is 64 GiB", r["detail"])
        self.refused(assets(255), "too_large", caps={"total_bytes": 1 << 30})

    def test_entry_count_cap(self):
        self.assertEqual(validate.CAPS["entries"], 100_000)
        files = [(f"a/{i}", b"") for i in range(50)]
        r = self.refused(cart(files=files, compression=zipfile.ZIP_STORED), "too_large", caps={"entries": 50})
        self.assertIn("files", r["detail"])
        self.accepted(cart(files=files[:20]), caps={"entries": 50})

    def test_entry_count_counted_before_parsing(self):
        # The end record claims 2 entries; the directory holds 60. zipfile
        # would build all 60 (or millions) before anyone could count them.
        entries = [{"name": "bin/game", "data": elf()}]
        entries += [{"name": f"a/{i}", "data": b""} for i in range(59)]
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
        self.assertEqual(self.accepted(data)["files"], 70_001)
        self.refused(data, "too_large", caps={"entries": 69_999})
        self.refused(b"PK\x03\x04" + b"\0" * 60 + data, "zip_ambiguous")

    def test_directory_size_cap(self):
        # Entries with 64 KiB comments: zipfile reads the directory whole
        # and keeps every comment, so it's the directory's size that the
        # check costs, whatever the entry count.
        def commented(n):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr("manifest.json", json.dumps(DEFAULT_MANIFEST).encode())
                z.writestr("bin/game", elf())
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
        path = self.path(commented(1100))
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
        # 300 MiB of zeros that packs to ~300 KB: refused from the central
        # directory, without inflating. The program's cap...
        data = bomb_cart(300 * MiB)
        asset_data = bomb_cart(600 * MiB, name="assets/zeros.bin")
        self.assertLess(len(data), 2 * MiB)
        self.assertLess(len(asset_data), 4 * MiB)
        t = time.monotonic()
        r = self.refused(data, "file_too_large")
        self.assertEqual(r["detail"], "the program 'bin/game' unpacks to 300 MiB; the limit is 256 MiB")
        # ... and any file's.
        r = self.refused(asset_data, "file_too_large")
        self.assertEqual(r["detail"], "'assets/zeros.bin' unpacks to 600 MiB; the limit is 512 MiB")
        self.assertLess(time.monotonic() - t, 2.0)

    def test_zip_bomb_lying_about_its_size(self):
        # Declares 4 KiB and really holds 300 MiB: zipfile stops at the
        # declared size, so it's cheap either way. The full check finds the
        # CRC wrong; so does the quick one here, whose reads of the program
        # buffer all 4 KiB of it.
        data = bomb_cart(300 * MiB, declared=4096)
        t = time.monotonic()
        self.refused(data, "zip_damaged")
        r = self.refused(data, "zip_damaged", full=False)
        self.assertIn("Bad CRC", r["detail"])
        self.assertLess(time.monotonic() - t, 1.0)
        # Lying about an asset, the quick check doesn't read it at all.
        data = bomb_cart(300 * MiB, declared=4096, name="assets/zeros.bin")
        self.assertTrue(self.check(data, full=False)["ok"])
        self.refused(data, "zip_damaged")

    def test_crc_of_every_entry(self):
        # One flipped byte in an asset (stored, so it stays readable): only
        # inflating every entry notices, as the game would mid-level.
        good = cart(files=[("assets/level.bin", b"level data " * 100)], compression=zipfile.ZIP_STORED)
        bad = bytearray(good)
        bad[bad.find(b"level data ") + 3] ^= 0x01
        r = self.refused(bytes(bad), "zip_damaged")
        self.assertIn("assets/level.bin", r["detail"])
        self.assertTrue(r["full"])
        self.assertTrue(self.check(bytes(bad), full=False)["ok"])
        self.accepted(good)

    def test_deflate_helper_roundtrip(self):
        # The hand-built zips use raw deflate; make sure zipfile agrees.
        p = elf()
        data = raw_zip([{"name": "assets/a.txt", "data": b"hello"},
                        {"name": "bin/game", "data": deflate(p), "method": 8, "crc": zlib.crc32(p), "usize": len(p)}])
        self.accepted(data)


class Zip64(Base):
    """Carts over 4 GiB, which are zip64, built as files of holes so they
    cost nothing on disk. Assets are 256 MiB."""

    def big(self, n, **kw):
        return big_zip(os.path.join(self.dir, "big.cmx"), [(f"assets/{i:02}.bin", 256 * MiB) for i in range(n)],
                       **kw)

    def test_over_4_gib(self):
        # 20 x 256 MiB: 5 GiB, its last entries and its directory past 4 GiB.
        path = self.big(20)
        self.assertGreater(os.path.getsize(path), 5 << 30)
        with zipfile.ZipFile(path) as z:
            self.assertGreater(z.getinfo("late.txt").header_offset, 1 << 32)
        r = validate.validate(path, full=False)
        self.assertTrue(r["ok"], r["detail"])
        self.assertEqual(r["unpacked_total"] >> 20, 20 * 256)
        r = validate.validate(path)
        self.assertTrue((r["ok"], r["full"]), r["detail"])

    def test_zip64_offsets_from_2_gib(self):
        # 11 x 256 MiB: 2.75 GiB. Python's zipfile gives the offsets past
        # 2 GiB only in their zip64 field; so do Info-ZIP, Go and Java, only
        # where a field can't hold the value.
        path = self.big(11)
        with zipfile.ZipFile(path) as z:
            self.assertGreater(z.getinfo("assets/08.bin").header_offset, 1 << 31)
        self.assertTrue(validate.validate(path, full=False)["ok"])
        r = validate.validate(self.big(11, zip64_limit=0xFFFFFFFE), full=False)
        self.assertTrue(r["ok"], r["detail"])

    def test_a_small_cart_with_a_zip64_offset(self):
        path = big_zip(os.path.join(self.dir, "z.cmx"), [("assets/a.bin", 100)], zip64_limit=150, late=False)
        with zipfile.ZipFile(path) as z:
            self.assertGreater(z.getinfo("assets/a.bin").header_offset, 150)
        r = validate.validate(path)
        self.assertTrue((r["ok"], r["full"]), r["detail"])

    def test_an_offset_past_the_end_is_damage(self):
        data = bytearray(cart(files=[("assets/a.bin", b"a" * 50)], compression=zipfile.ZIP_STORED))
        cd = data.rfind(b"PK\x01\x02")
        data[cd + 42:cd + 46] = (len(data) - 40).to_bytes(4, "little")
        r = self.refused(bytes(data), "zip_damaged")
        self.assertIn("past its end", r["detail"])


class TreeRules(Base):
    """What the zip is unpacked to: files and directories at paths inside
    it, and nothing else (docs/DEVELOPING.md, "The cart")."""

    def test_paths_out_of_the_tree(self):
        for name in ("../evil", "/etc/passwd", "assets/../../x", "a//b", "./a", "a/./b", "assets/..", "."):
            r = self.refused(cart(files=[(name, b"x")]), "bad_tree")
            self.assertIn("isn't a path inside", r["detail"], name)
        # By hand too, where zipfile writes the name as given.
        data = raw_zip([{"name": "bin/game", "data": elf()}, {"name": "../../.bashrc", "data": b"x"}])
        self.refused(data, "bad_tree")

    def test_manifest_json_reserved_for_the_first_entry(self):
        for bad_name in ("manifest.json", "MANIFEST.JSON"):
            self.refused(cart(files=[(bad_name, b"{}")]), "zip_ambiguous")
        self.refused(cart(files=[("manifest.json/extra", b"{}")]), "bad_tree")
        self.refused(cart(cover=PNG, files=[("COVER.PNG/extra", b"{}")]), "bad_tree")

    def test_symlinks(self):
        link = stat.S_IFLNK | 0o777
        r = self.refused(cart(files=[("assets/data", b"/etc/passwd", link)]), "bad_tree")
        self.assertIn("symlink", r["detail"])
        # The program itself, and a directory.
        self.refused(cart(program=False, files=[("bin/game", b"/usr/bin/true", link)]), "bad_tree")
        self.refused(cart(files=[("assets/", b"/home", link)]), "bad_tree")
        # As another zip tool writes one.
        data = raw_zip([{"name": "bin/game", "data": elf(), "mode": stat.S_IFREG | 0o755},
                        {"name": "lib/libSDL2-2.0.so.0", "data": b"/usr/lib/x", "mode": link}])
        self.refused(data, "bad_tree")

    def test_special_files(self):
        for kind in (stat.S_IFIFO, stat.S_IFCHR, stat.S_IFBLK, stat.S_IFSOCK):
            r = self.refused(cart(files=[("assets/dev", b"", kind | 0o644)]), "bad_tree")
            self.assertIn("isn't a file or a directory", r["detail"])

    def test_a_path_both_a_file_and_a_directory(self):
        for files in ([("assets", b"x"), ("assets/a.png", b"y")],
                      [("assets/", b""), ("assets", b"x")],
                      [("bin/game/", b"")],
                      [("bin/game/x", b"")]):
            r = self.refused(cart(files=files), "bad_tree")
            self.assertIn("both a file and a directory", r["detail"], files)

    def test_a_mode_that_says_otherwise(self):
        self.refused(cart(files=[("assets/a", b"x", stat.S_IFDIR | 0o755)]), "bad_tree")
        self.refused(cart(files=[("assets/d/", b"", stat.S_IFREG | 0o644)]), "bad_tree")
        r = self.refused(cart(files=[("assets/d/", b"data")]), "bad_tree")
        self.assertIn("directory with data", r["detail"])

    def test_directories_given_or_not(self):
        r = self.accepted(cart(files=[("assets/", b""), ("assets/a.png", b"y"), ("assets/empty/", b"")]))
        self.assertEqual(r["files"], 2)
        self.accepted(cart(files=[("assets/deep/er/a.png", b"y")]))

    def test_no_modes_at_all(self):
        # A zip from a tool that keeps no unix modes: files and directories
        # by their names.
        data = raw_zip([{"name": "bin/", "data": b""}, {"name": "bin/game", "data": elf()}])
        self.accepted(data)

    def test_names_too_long_for_the_card(self):
        self.refused(cart(files=[("a" * 256, b"")]), "bad_tree")
        self.refused(cart(files=[("/".join(["d" * 200] * 21), b"")]), "bad_tree")
        self.accepted(cart(files=[("a" * 255, b"")]))


class ManifestRules(Base):
    def test_sidecar_overrides_display_but_must_match_the_execution_contract(self):
        path = self.path(cart(cover=PNG), manifest_data=None)
        sidecar = {**DEFAULT_MANIFEST, "name": "Renamed", "players": 4, "cover": "cdn/art.jpg"}
        result = validate.validate(path, manifest_obj=sidecar)
        self.assertTrue(result["ok"], result["detail"])
        self.assertEqual((result["meta"]["name"], result["meta"]["players"]), ("Renamed", 4))
        for change in ({"id": "com.example.other"}, {"release": 2}, {"exec": ["bin/game", "--extra"]},
                       {"env": {"FLAGS": "2"}}, {"save": {"max_bytes": 42}}, {"native_scale": True},
                       {"hardware": {"graphics": {"vulkan": "1.2"}}}):
            with self.subTest(change=change):
                result = validate.validate(path, manifest_obj={**sidecar, **change})
                self.assertEqual(result["reason"], "manifest_mismatch")
        self.assertEqual(validate.validate(path, manifest_obj=sidecar, embedded_only=True)["reason"],
                         "manifest_mismatch")
        dest = os.path.join(self.dir, "unpacked")
        validate.extract(path, dest, manifest_obj=sidecar)
        self.assertEqual(os.listdir(dest), ["bin"])

    def test_directory_must_describe_the_prefix_seen_by_preview(self):
        data = bytearray(cart(cover=PNG))
        pos = data.index(b"PK\x01\x02")
        data[pos + 16] ^= 1  # Central manifest CRC differs from the one in the local header.
        self.refused(data, "zip_ambiguous", manifest_data=None)

    def test_standalone_updates_compare_the_embedded_manifest_and_release(self):
        remote = {"cart": {"sha256": None}, "release": None, "manifest_sha256": "a" * 64}

        def compare(installed_release=None):
            return validate.mf.compare_update("b" * 64, installed_release, remote, installed_manifest_sha256="a" * 64)

        self.assertEqual(compare(), "up_to_date")
        remote["release"] = 3
        self.assertEqual(compare(2), "update_available")
        self.assertEqual(compare(4), "rollback")
        remote["manifest_sha256"] = "c" * 64
        self.assertEqual(compare(3), "update_available")

    def test_no_manifest(self):
        self.accepted(cart(), manifest_data=None)
        r = self.refused(cart(manifest=None), "zip_ambiguous", manifest_data=None)
        # What the page says comes from the URL, then.
        self.assertEqual((r["meta"]["name"], r["meta"]["name_source"]), ("space-race", "url"))

    def test_not_json(self):
        self.refused(cart(), "manifest_damaged", manifest_data="{not json")
        self.refused(cart(), "manifest_damaged", manifest_data=b"\xff\xfe\x00")
        self.refused(cart(), "manifest_damaged", manifest_data=json.dumps(DEFAULT_MANIFEST).encode("utf-16"))
        # UTF-8 BOM is accepted for web-hosted .cmx.json files.
        self.accepted(cart(), manifest_data=b"\xef\xbb\xbf" + json.dumps(DEFAULT_MANIFEST).encode())
        # Nested past json's own limit: not damage to the zip.
        r = self.refused(cart(), "manifest_damaged", manifest_data="[" * 60000)
        if sys.version_info < (3, 15):
            self.assertIn("nested too deeply", r["detail"])
        else:
            self.assertIn("manifest", r["detail"])

    def test_not_an_object(self):
        for raw in ("[1, 2]", '"name"', "null"):
            self.refused(cart(), "manifest_damaged", manifest_data=raw)

    def test_manifest_size_cap(self):
        big = manifest(pad="y" * (64 * 1024))
        r = self.refused(cart(), "manifest_damaged", manifest_data=big)
        self.assertIn("the limit is 65536 bytes", r["detail"])
        r = self.refused(cart(manifest=big), "manifest_damaged", manifest_data=None)
        self.assertIsNone(r["manifest"])

    def test_refused_bare_manifest_keeps_page_metadata(self):
        for fields, reason in [({"runtime": "couchmix-2"}, "runtime_unsupported"),
                               ({"couchmix": 2}, "format_unsupported"),
                               ({"exec": []}, "bad_exec"), ({"env": []}, "bad_env"),
                               ({"save": {"max_bytes": 257 * MiB}}, "save_too_large")]:
            with self.subTest(reason=reason):
                obj = manifest(creator="A Studio", description="A future game", **fields)
                r = self.refused(cart(manifest=obj), reason, manifest_data=None)
                self.assertEqual(r["manifest"], obj)
                self.assertEqual(r["meta"], validate.page_meta(obj, URL))

    def test_a_key_twice(self):
        raw = json.dumps(DEFAULT_MANIFEST)[:-1] + ', "name": "Other"}'
        r = self.refused(cart(), "manifest_damaged", manifest_data=raw)
        self.assertIn("twice", r["detail"])

    def test_keys_are_read_as_written(self):
        # As the runner reads them: "Name" isn't "name".
        r = self.accepted(cart(), manifest_data=manifest(name=None, Name="Shouty"))
        self.assertEqual((r["meta"]["name"], r["meta"]["name_source"]), ("space-race", "url"))

    def test_the_format(self):
        r = self.refused(cart(), "format_unsupported", manifest_data=manifest(couchmix=2))
        self.assertEqual(r["detail"], "made for cart format 2; this console plays format 1")
        self.assertEqual(r["meta"]["name"], "Test Cart", "the page's name all the same")
        for bad in (None, "1", True, [1]):
            self.refused(cart(), "manifest_damaged", manifest_data=manifest(couchmix=bad))
        self.accepted(cart(), manifest_data=manifest(couchmix=1.0))

    def test_the_runtime(self):
        r = self.refused(cart(), "runtime_unsupported", manifest_data=manifest(runtime="couchmix-2"))
        self.assertEqual(r["detail"], "built for runtime couchmix-2; this console has couchmix-1")
        self.refused(cart(), "manifest_damaged", manifest_data=manifest(runtime=2))
        # Left out, it's this console's.
        self.accepted(cart(), manifest_data=manifest(runtime=None))

    def test_exec(self):
        r = self.accepted(cart(), manifest_data=manifest(exec=["bin/game", "--fullscreen", ""]))
        self.assertEqual(r["program"]["exec"], ["bin/game", "--fullscreen", ""])
        for bad in (None, [], "bin/game", [5], ["/usr/bin/sh"], ["../bin/sh"], ["bin/../game"], ["bin//game"],
                    ["bin/game", 5], ["bin/game"] + ["x"] * 32, ["bin/game", "x" * 4097], ["bin/game\0"]):
            self.refused(cart(), "bad_exec", manifest_data=manifest(exec=bad))
        self.accepted(cart(), manifest_data=manifest(exec=["bin/game"] + ["x"] * 31))

    def test_the_program_is_in_the_cart(self):
        r = self.refused(cart(program=False, files=[("assets/a.txt", b"x")]), "bad_exec")
        self.assertIn("has no bin/game", r["detail"])
        self.refused(cart(), "bad_exec", manifest_data=manifest(exec=["bin/other"]))
        r = self.refused(cart(), "bad_exec", manifest_data=manifest(exec=["bin"]))
        self.assertIn("is a directory", r["detail"])
        # Names are exact: the jail's /app is a case-sensitive filesystem.
        self.refused(cart(program_name="bin/Game"), "bad_exec")
        r = self.accepted(cart(program_name="game.bin"), manifest_data=manifest(exec=["game.bin"]))
        self.assertEqual(r["program"]["path"], "game.bin")

    def test_env(self):
        self.accepted(cart(), manifest_data=manifest(env={"GAME_DATA": "/app/assets", "SDL_RENDER_DRIVER": "opengles2",
                                                          "_x": ""}))
        for bad in ({"LD_PRELOAD": "/app/x.so"}, {"LD_LIBRARY_PATH": "/app"}, {"SDL_VIDEODRIVER": "x11"},
                    {"COUCHMIX_SAVE_DIR": "/tmp"}, {"HOME": "/app"}, {"XDG_RUNTIME_DIR": "/tmp"},
                    {"1BAD": "x"}, {"A-B": "x"}, {"": "x"}, {"OK": 5}, {"OK": "a\0b"},
                    {f"K{i}": "v" for i in range(33)}):
            self.refused(cart(), "bad_env", manifest_data=manifest(env=bad))
        self.refused(cart(), "bad_env", manifest_data=manifest(env=["A=1"]))

    def test_saves(self):
        self.assertEqual(self.accepted(cart())["save_max"], 64 * MiB)
        self.assertEqual(self.accepted(cart(), manifest_data=manifest(save={"max_bytes": 1024}))["save_max"], 1024)
        self.assertEqual(self.accepted(cart(), manifest_data=manifest(save={"max_bytes": 256 * MiB}))["save_max"], 256 * MiB)
        r = self.refused(cart(), "save_too_large", manifest_data=manifest(save={"max_bytes": 256 * MiB + 1}))
        self.assertIn("256 MiB", r["detail"])
        for bad in ({"max_bytes": -1}, {"max_bytes": "1"}, {"max_bytes": 1.5}, [1]):
            self.refused(cart(), "manifest_damaged", manifest_data=manifest(save=bad))


class GamePage(Base):
    def test_remote_manifest_hash_covers_the_whole_manifest(self):
        base = "https://cdn.example.com/games/play.cmx.json"
        obj = manifest(cart={"sha256": "b" * 64})
        remote = validate.mf.parse_remote(obj, base)
        self.assertEqual(remote["manifest_sha256"], validate.mf.manifest_sha256(obj))
        extended = validate.mf.parse_remote({**obj, "future": {"anything": 1}}, base)
        self.assertNotEqual(extended["manifest_sha256"], remote["manifest_sha256"])

    def test_name_fallbacks(self):
        self.assertEqual(self.accepted(cart(), manifest_data=manifest(name="  Moon   Lander "))["meta"]["name"],
                         "Moon Lander")
        for bad in ("", "   ", 7, ["x"], "\x00\n"):
            r = self.accepted(cart(), manifest_data=manifest(name=bad))
            self.assertEqual((r["meta"]["name"], r["meta"]["name_source"]), ("space-race", "url"))
        r = self.accepted(cart(), manifest_data=manifest(name=None), url="https://example.com/")
        self.assertEqual((r["meta"]["name"], r["meta"]["name_source"]), ("Untitled game", "default"))
        self.assertEqual(self.accepted(cart(), manifest_data=manifest(name=None), url=None)["meta"]["name"], "Untitled game")
        self.assertEqual(len(self.accepted(cart(), manifest_data=manifest(name="x" * 500))["meta"]["name"]), 100)

    def test_text_is_text_for_the_tv(self):
        m = self.accepted(cart(), manifest_data=manifest(name="Moon\nLander\x00\x1b[2J", version="1.0\r\n\t",
                                                         creator="Some\tOne", description="Line one.\n\n\x07Line\ttwo."))["meta"]
        self.assertEqual((m["name"], m["version"], m["creator"]), ("Moon Lander [2J", "1.0", "Some One"))
        self.assertEqual(m["description"], "Line one.\nLine two.")
        m = self.accepted(cart(), manifest_data=manifest(version="\x07", creator=5, description=["x"]))["meta"]
        self.assertEqual((m["version"], m["creator"], m["description"]), (None, None, None))
        m = self.accepted(cart(), manifest_data=manifest(description="d" * 5000, version="v" * 100))["meta"]
        self.assertEqual((len(m["description"]), len(m["version"])), (1000, 40))

    def test_players(self):
        for given, shown in ((None, 1), (1, 1), (2, 2), (4, 4), (8, 8), (2.0, 2), (0, None), (9, None),
                             ("2", None), (True, None), (2.5, None)):
            r = self.accepted(cart(), manifest_data=manifest(players=given))
            self.assertEqual(r["meta"]["players"], shown, given)
            if shown is None:
                self.assertIn("treats it as 1", r["meta"]["notes"][0])
            else:
                self.assertEqual(r["meta"]["notes"], [])

    def test_remote_manifest_cart_and_cover_urls(self):
        sha = "a" * 64
        obj = manifest(cover="art/blocks-cover.png", cart={"url": "blocks-1.2.cmx", "sha256": sha, "size": 1234})
        rem = validate.mf.parse_remote(obj, "https://cdn.example.com/games/blocks.cmx.json")
        self.assertEqual(rem["cart"]["url"], "https://cdn.example.com/games/blocks-1.2.cmx")
        self.assertEqual(rem["cart"]["sha256"], sha)
        self.assertEqual(rem["cover_url"], "https://cdn.example.com/games/art/blocks-cover.png")
        self.assertIsNone(rem["cover_note"])

        # Absolute CDN cover URL works too; cart.url defaults to sibling .cmx when omitted
        obj2 = manifest(cover="https://img.cdn.example.com/c.png", cart={"sha256": sha})
        rem2 = validate.mf.parse_remote(obj2, "https://example.com/games/blocks.cmx.json")
        self.assertEqual(rem2["cart"]["url"], "https://example.com/games/blocks.cmx")
        self.assertEqual(rem2["cover_url"], "https://img.cdn.example.com/c.png")

        # Missing or invalid cart.sha256 is refused
        with self.assertRaises(validate.Refused) as cm:
            validate.mf.parse_remote(manifest(cart={"url": "blocks.cmx"}), "https://example.com/blocks.cmx.json")
        self.assertEqual(cm.exception.reason, "manifest_damaged")

        # Plain http cover on an https manifest is a non-fatal note, not a refusal
        rem3 = validate.mf.parse_remote(
            manifest(cover="http://insecure.example.com/c.png", cart={"sha256": sha}),
            "https://example.com/blocks.cmx.json",
        )
        self.assertIsNone(rem3["cover_url"])
        self.assertIn("http", rem3["cover_note"])


class ProgramRules(Base):
    """The program: an aarch64 ELF64, dynamically linked with the Pi's
    loader. Its graphics libraries may be loaded later with dlopen."""

    def test_another_machine(self):
        r = self.refused(cart(program=x86_program()), "bad_elf")
        self.assertIn(f"ELF machine {EM_X86_64}", r["detail"])
        self.assertIsNone(r["program"])

    def test_static(self):
        r = self.refused(cart(program=static_program()), "static_binary")
        self.assertIn("statically linked", r["detail"])
        # A static PIE: a dynamic section, but no loader.
        self.refused(cart(program=elf(interp=None)), "static_binary")

    def test_graphics_libraries_can_be_loaded_at_runtime(self):
        r = self.accepted(cart(program=no_present_program()))
        self.assertEqual(r["program"]["needed"], ["libc.so.6", "libm.so.6"])
        # The dependencies alone prove neither that a frame will be drawn
        # nor that it cannot be: the supervisor checks for a real present.
        for needed in (("libc.so.6",), (), ("libSDL3.so.0",), ("libEGL.so.1", "libGLESv2.so.2"),
                       ("libSDL2_mixer-2.0.so.0", "libSDL2.so")):
            with self.subTest(needed=needed):
                r = self.accepted(cart(program=elf(needed=needed)))
                self.assertEqual(r["program"]["needed"], list(needed))

    def test_another_loader(self):
        r = self.refused(cart(program=elf(interp="/lib/ld-musl-aarch64.so.1")), "bad_elf")
        self.assertIn("/lib/ld-musl-aarch64.so.1", r["detail"])
        self.assertIn(validate.mf.INTERP, r["detail"])
        self.refused(cart(program=elf(interp="/lib64/ld-linux-aarch64.so.1")), "bad_elf")

    def test_not_a_program(self):
        for data in (b"#!/bin/sh\nexec ./real\n", b"", elf()[:40], elf(elfclass=1), elf(etype=1),
                     b"\x7fELF" + bytes(60)):
            self.refused(cart(program=data), "bad_elf")
        # Program headers past the end of the file.
        p = bytearray(elf())
        p[56:58] = (200).to_bytes(2, "little")
        r = self.refused(cart(program=bytes(p)), "bad_elf")
        self.assertIn("damaged header", r["detail"])

    def test_executable_and_pie(self):
        self.assertEqual(self.accepted(cart(program=elf(etype=2)))["program"]["machine"], 183)
        self.accepted(cart(program=elf(etype=3)))

    def test_the_dynamic_section_far_in(self):
        # gcc puts .dynamic after the code: a big program's is megabytes in.
        # Stored, it's a seek; deflated, the check inflates up to it.
        p = elf(pad=20 * MiB)
        for compression in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            t = time.monotonic()
            r = self.accepted(cart(program=p, compression=compression), full=False)
            self.assertEqual(r["program"]["needed"], [SDL2, "libc.so.6"])
            self.assertLess(time.monotonic() - t, 5.0)

    def test_the_programs_cap(self):
        data = cart(compression=zipfile.ZIP_STORED)
        r = self.refused(patch_declared_size(data, "bin/game", 256 * MiB + 1), "file_too_large")
        self.assertEqual(r["detail"], "the program 'bin/game' unpacks to 256 MiB; the limit is 256 MiB")
        self.refused(patch_declared_size(data, "bin/game", 1024), "file_too_large",
                     caps={"program_bytes": 1000})
        self.accepted(patch_declared_size(data, "bin/game", 256 * MiB), full=False)

    @staticmethod
    def _with_pt_load(raw, align, vaddr=None):
        import struct
        buf = bytearray(raw)
        e_phoff, = struct.unpack_from("<Q", buf, 32)
        e_phentsize, e_phnum = struct.unpack_from("<HH", buf, 54)
        for i in range(e_phnum):
            off = e_phoff + i * e_phentsize
            p_type, p_flags, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, _ = struct.unpack_from("<IIQQQQQQ", buf, off)
            if p_type == 1:
                va = p_vaddr if vaddr is None else vaddr
                struct.pack_into("<IIQQQQQQ", buf, off, p_type, p_flags, p_offset, va, va, p_filesz, p_memsz, align)
        return bytes(buf)

    def test_16kib_page_alignment(self):
        # 16 KiB and 64 KiB PT_LOAD alignments run on both Pi 5 (16 KiB) and ROCK 5C (4 KiB).
        self.accepted(cart(program=self._with_pt_load(elf(), 0x4000)))
        self.accepted(cart(program=self._with_pt_load(elf(), 0x10000)))
        # 4 KiB-only binaries (e.g. built with -z max-page-size=4096 on ROCK 5C) fail on Pi 5.
        r = self.refused(cart(program=self._with_pt_load(elf(), 0x1000)), "bad_elf")
        self.assertIn("16 KiB", r["detail"])
        r = self.refused(cart(program=self._with_pt_load(elf(), 0x4000, vaddr=0x11000)), "bad_elf")
        self.assertIn("16 KiB", r["detail"])

    def test_libraries_it_ships(self):
        # Valid 16 KiB/64 KiB aarch64 shared libraries in lib/ (including ET_DYN without PT_INTERP) are accepted;
        # 4 KiB-only or foreign-architecture ELF shared libraries in lib/ are refused as bad_elf.
        r = self.accepted(cart(files=[("lib/libfoo.so.1", elf(etype=3, interp=None, needed=("libc.so.6",)), 0o100755),
                                      ("lib/libbar.so", self._with_pt_load(elf(etype=3, interp=None), 0x4000), 0o100755)]))
        self.assertEqual(r["files"], 3)
        bad_4k = self._with_pt_load(elf(etype=3, interp=None, needed=("libc.so.6",)), 0x1000)
        r = self.refused(cart(files=[("lib/libfoo.so.1", bad_4k, 0o100755)]), "bad_elf")
        self.assertIn("lib/libfoo.so.1", r["detail"])
        self.assertIn("16 KiB", r["detail"])
        r = self.refused(cart(files=[("lib/libx86.so", x86_program(), 0o100755)]), "bad_elf")
        self.assertIn("lib/libx86.so", r["detail"])


class Addons(Base):
    """An add-on's cart: data for a game, so no program to check, and the
    zip's and the tree's rules all the same."""

    def data(self, **kw):
        return cart(program=False, files=[("levels/", b""), ("levels/1.json", b"{}"),
                                          ("tools/run.sh", b"#!/bin/sh\n", 0o100755),
                                          ("bin/game", b"not an ELF", 0o100755)], **kw)

    def test_accepted_with_no_program(self):
        r = self.accepted(self.data(), manifest_data=ADDON_MANIFEST)
        self.assertEqual((r["kind"], r["id"], r["addon_for"]),
                         ("addon", "com.example.winter-levels", "com.example.game"))
        self.assertEqual((r["program"], r["save_max"], r["meta"]["save_max"], r["meta"]["players"]),
                         (None, None, None, None))
        self.assertEqual((r["meta"]["name"], r["meta"]["notes"]), ("Winter Levels", []))
        self.assertEqual(r["files"], 3)

    def test_a_game_says_what_it_is(self):
        r = self.accepted(cart())
        self.assertEqual((r["kind"], r["id"], r["addon_for"]), ("game", "com.example.game", None))

    def test_game_only_fields_are_ignored(self):
        r = self.accepted(self.data(), manifest_data={**ADDON_MANIFEST, "players": 99, "runtime": "x",
                                                       "save": {"max_bytes": -1}, "env": {"LD_X": "1"}})
        self.assertEqual((r["save_max"], r["meta"]["players"], r["meta"]["notes"]), (None, None, []))

    def test_tree_and_zip_rules_still_apply(self):
        self.refused(cart(program=False, files=[("a/link", b"/etc", stat.S_IFLNK | 0o777)]), "bad_tree",
                     manifest_data=ADDON_MANIFEST)
        self.refused(cart(program=False, files=[("A.txt", b"1"), ("a.txt", b"2")]), "zip_ambiguous",
                     manifest_data=ADDON_MANIFEST)
        self.refused(cart(program=False, files=[("big", b"x" * 100)]), "file_too_large",
                     manifest_data=ADDON_MANIFEST, caps={"entry_bytes": 10})
        self.refused(cart(program=False, files=[("../x", b"")]), "bad_tree", manifest_data=ADDON_MANIFEST)
        # Directories alone: no files, as the packer says.
        r = self.refused(cart(program=False, files=[("levels/", b"")]), "bad_tree", manifest_data=ADDON_MANIFEST)
        self.assertIn("no files", r["detail"])

    def test_refusals(self):
        r = self.refused(self.data(), "bad_id", manifest_data={**ADDON_MANIFEST, "id": None})
        self.assertEqual(r["meta"]["name"], "Winter Levels")
        self.refused(cart(), "bad_id", manifest_data=manifest(id="Blocks"))
        self.refused(cart(), "bad_addon", manifest_data={**DEFAULT_MANIFEST, "addon": {"for": "com.example.x"}})
        self.refused(self.data(), "bad_addon", manifest_data={**ADDON_MANIFEST, "addon": {"for": "nope"}})
        self.assertEqual(validate.page_meta({"addon": {"for": "a.b"}}, None)["name"], "Untitled add-on")

    def test_extract_makes_no_file_executable(self):
        F, D = stat.S_IFREG, stat.S_IFDIR
        want = {"levels": (D, 0o755), "levels/1.json": (F, 0o644), "tools": (D, 0o755),
                "tools/run.sh": (F, 0o644), "bin": (D, 0o755), "bin/game": (F, 0o644)}
        dest = os.path.join(self.dir, "root")
        # Taken from the manifest...
        validate.extract(self.path(self.data(), manifest_data=ADDON_MANIFEST), dest)
        self.assertEqual(Extract.tree(None, dest), want)
        shutil.rmtree(dest)
        # ...or asked for, whatever the manifest says.
        validate.extract(self.path(self.data()), dest, data_only=True)
        self.assertEqual(Extract.tree(None, dest), want)
        shutil.rmtree(dest)
        validate.extract(self.path(self.data(), manifest_data=ADDON_MANIFEST), dest, data_only=False)
        self.assertEqual(Extract.tree(None, dest)["tools/run.sh"], (F, 0o755))


class RuntimeRefusal(unittest.TestCase):
    """validate.runtime_refusal: what the store judges again at a start."""

    def test_it(self):
        self.assertIsNone(validate.runtime_refusal(dict(DEFAULT_MANIFEST)))
        self.assertEqual(validate.runtime_refusal(manifest(runtime="couchmix-2")),
                         ("runtime_unsupported", "built for runtime couchmix-2; this console has couchmix-1"))
        self.assertEqual(validate.runtime_refusal(manifest(couchmix=3))[0], "format_unsupported")
        # Anything else isn't a refusal for what the console has.
        for obj in (manifest(exec=None), manifest(couchmix=None), None, [], "x"):
            self.assertIsNone(validate.runtime_refusal(obj))
        # Installed before ids were required: still judged for its runtime.
        self.assertEqual(validate.runtime_refusal(manifest(id=None, runtime="couchmix-2"))[0], "runtime_unsupported")
        self.assertIsNone(validate.runtime_refusal(manifest(id=None)))
        # An add-on has no runtime to refuse.
        self.assertIsNone(validate.runtime_refusal({**ADDON_MANIFEST, "runtime": "couchmix-2"}))


class Extract(Base):
    """validate.extract: the tree, as the jail mounts it read-only at /app."""

    def tree(self, dest):
        out = {}
        for d, dirs, files in os.walk(dest):
            for n in dirs + files:
                p = os.path.join(d, n)
                st = os.lstat(p)
                rel = os.path.relpath(p, dest)
                out[rel] = (stat.S_IFMT(st.st_mode), stat.S_IMODE(st.st_mode))
        return out

    def test_the_tree(self):
        data = cart(files=[("assets/", b""), ("assets/a.png", b"A" * 5000), ("assets/deep/er/b.txt", b"B"),
                           ("lib/libfoo.so.1", b"so", 0o100755), ("tools/run.sh", b"#!/bin/sh\n", 0o100700),
                           ("empty/", b""), ("readme.txt", b"hi", 0o100600)])
        dest = os.path.join(self.dir, "root")
        out = validate.extract(self.path(data), dest)
        F, D = stat.S_IFREG, stat.S_IFDIR
        self.assertEqual(self.tree(dest), {
            "bin": (D, 0o755), "bin/game": (F, 0o755),
            "assets": (D, 0o755), "assets/a.png": (F, 0o644), "assets/deep": (D, 0o755),
            "assets/deep/er": (D, 0o755), "assets/deep/er/b.txt": (F, 0o644),
            "lib": (D, 0o755), "lib/libfoo.so.1": (F, 0o755), "tools": (D, 0o755), "tools/run.sh": (F, 0o755),
            "empty": (D, 0o755), "readme.txt": (F, 0o644)})
        self.assertEqual(stat.S_IMODE(os.stat(dest).st_mode), 0o755)
        with open(os.path.join(dest, "bin", "game"), "rb") as f:
            self.assertEqual(f.read(), elf())
        with open(os.path.join(dest, "assets", "a.png"), "rb") as f:
            self.assertEqual(f.read(), b"A" * 5000)
        self.assertEqual(out["files"], 6)
        self.assertEqual(out["dirs"], 7)
        self.assertEqual(out["bytes"], validate.validate(self.path(data))["unpacked_total"])

    def test_the_program_is_executable_whatever_its_mode(self):
        data = raw_zip([{"name": "game", "data": elf(), "mode": 0o100600}, {"name": "data.bin", "data": b"x"}])
        dest = os.path.join(self.dir, "root")
        validate.extract(self.path(data, manifest_data=manifest(exec=["game"])), dest)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(dest, "game")).st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(dest, "data.bin")).st_mode), 0o644)

    def test_dest_must_not_exist(self):
        dest = os.path.join(self.dir, "root")
        os.mkdir(dest)
        write(os.path.join(dest, "keep"), b"mine")
        with self.assertRaises(FileExistsError):
            validate.extract(self.path(cart()), dest)
        self.assertEqual(os.listdir(dest), ["keep"])
        with self.assertRaises(FileNotFoundError):
            validate.extract(self.path(cart()), os.path.join(self.dir, "no", "root"))

    def test_a_cart_it_shouldnt_have_been_given(self):
        # The tree's rules are checked again: nothing is made.
        dest = os.path.join(self.dir, "root")
        for data, mdata, reason in ((cart(files=[("a/link", b"/etc", stat.S_IFLNK | 0o777)]), DEFAULT_MANIFEST, "bad_tree"),
                                    (cart(files=[("../x", b"")]), DEFAULT_MANIFEST, "bad_tree"),
                                    (cart(), manifest(exec=["/bin/sh"]), "bad_exec"),
                                    (cart(manifest=None), None, "zip_ambiguous")):
            with self.assertRaises(validate.Refused) as cm:
                validate.extract(self.path(data, manifest_data=mdata), dest)
            self.assertEqual(cm.exception.reason, reason)
            self.assertFalse(os.path.lexists(dest))

    def test_damage_leaves_nothing(self):
        good = cart(files=[("assets/a.bin", b"a" * 1000), ("assets/level.bin", b"level data " * 100)],
                    compression=zipfile.ZIP_STORED)
        bad = bytearray(good)
        bad[bad.find(b"level data ") + 3] ^= 0x01
        dest = os.path.join(self.dir, "root")
        with self.assertRaises(validate.Refused) as cm:
            validate.extract(self.path(bytes(bad)), dest)
        self.assertEqual(cm.exception.reason, "zip_damaged")
        self.assertIn("assets/level.bin", cm.exception.detail)
        self.assertFalse(os.path.lexists(dest))

    def test_progress_and_a_cancel(self):
        data = cart(files=[(f"assets/{i}.bin", os.urandom(600_000)) for i in range(4)])
        dest = os.path.join(self.dir, "root")
        seen = []
        validate.extract(self.path(data), dest, progress=lambda d, t: seen.append((d, t)))
        total = seen[-1][1]
        self.assertEqual(seen[-1], (total, total))
        self.assertEqual([d for d, _ in seen], sorted(d for d, _ in seen))
        shutil.rmtree(dest)

        class Cancel(BaseException):
            pass

        def cancel(done, total):
            if done > 1_000_000:
                raise Cancel()

        with self.assertRaises(Cancel):
            validate.extract(self.path(data), dest, progress=cancel)
        self.assertFalse(os.path.lexists(dest), "a cancel takes what it made away")

    def test_everything_is_synced(self):
        data = cart(files=[(f"assets/{i // 10}/{i}.bin", os.urandom(100)) for i in range(40)]
                    + [("assets/big.bin", os.urandom(9 * MiB))])
        dest = os.path.join(self.dir, "root")
        synced = set()
        real = os.fsync, validate.fdatasync

        def note(fd):
            st = os.fstat(fd)
            synced.add((st.st_dev, st.st_ino))
            return real[0](fd)

        os.fsync = note
        validate.fdatasync = note
        try:
            validate.extract(self.path(data), dest)
        finally:
            os.fsync, validate.fdatasync = real
        made = {(os.lstat(dest).st_dev, os.lstat(dest).st_ino)}
        for d, dirs, files in os.walk(dest):
            for n in dirs + files:
                st = os.lstat(os.path.join(d, n))
                made.add((st.st_dev, st.st_ino))
        self.assertEqual(made - synced, set())

    @unittest.skipUnless(sys.platform == "linux" and validate._sync_file_range_raw is not None,
                         "requires Linux sync_file_range")
    def test_linux_extract_pipelines_writeback_without_midfile_fdatasync(self):
        data = cart(files=[(f"assets/{i // 10}/{i}.bin", os.urandom(100)) for i in range(40)]
                    + [("assets/big.bin", os.urandom(9 * MiB))])
        dest = os.path.join(self.dir, "root")
        events = []
        fdatasync_calls = []
        real_wb = validate._writeback_fd
        real_fsync_path = validate._fsync_path
        real_fdatasync = validate.fdatasync

        def track_wb(fd, offset=0, nbytes=0, wait=False):
            events.append(("wait" if wait else "write", offset, nbytes))
            return real_wb(fd, offset, nbytes, wait)

        def track_fsync_path(path):
            events.append(("fsync", path))
            return real_fsync_path(path)

        def track_fdatasync(fd):
            fdatasync_calls.append(fd)
            return real_fdatasync(fd)

        validate._writeback_fd = track_wb
        validate._fsync_path = track_fsync_path
        validate.fdatasync = track_fdatasync
        try:
            validate.extract(self.path(data), dest)
        finally:
            validate._writeback_fd = real_wb
            validate._fsync_path = real_fsync_path
            validate.fdatasync = real_fdatasync

        self.assertEqual(fdatasync_calls, [], "Linux extract should use sync_file_range instead of mid-file fdatasync")
        first_fsync = next(i for i, e in enumerate(events) if e[0] == "fsync")
        writes_before = [e for e in events[:first_fsync] if e[0] == "write"]
        waits_before = [e for e in events[:first_fsync] if e[0] == "wait"]
        self.assertGreaterEqual(len(writes_before), 40, "writeback kicked for files before batch fsync")
        self.assertGreaterEqual(len(waits_before), 40, "batch writeback awaited before first journal fsync")

    @unittest.skipUnless(sys.platform == "linux" and validate._sync_file_range_raw is not None,
                         "requires Linux sync_file_range")
    def test_linux_extract_bounds_writeback_across_many_medium_files(self):
        # 12 x 2 MiB = 24 MiB > WRITEBACK_WINDOW (16 MiB), with each file under
        # SYNC_BYTES (4 MiB): writeback must still be drained before all files finish.
        chunk = b"M" * (2 * MiB)
        data = cart(files=[(f"assets/part_{i:02d}.bin", chunk) for i in range(12)],
                    compression=zipfile.ZIP_STORED)
        dest = os.path.join(self.dir, "root")
        events = []
        fdatasync_calls = []
        real_wb = validate._writeback_fd
        real_wait_path = validate._wait_writeback_path
        real_fsync_path = validate._fsync_path
        real_fdatasync = validate.fdatasync

        def track_wb(fd, offset=0, nbytes=0, wait=False):
            events.append(("wait_fd" if wait else "write_fd", offset, nbytes))
            return real_wb(fd, offset, nbytes, wait)

        def track_wait_path(path):
            events.append(("wait_path", path))
            return real_wait_path(path)

        def track_fsync_path(path):
            events.append(("fsync", path))
            return real_fsync_path(path)

        def track_fdatasync(fd):
            fdatasync_calls.append(fd)
            return real_fdatasync(fd)

        validate._writeback_fd = track_wb
        validate._wait_writeback_path = track_wait_path
        validate._fsync_path = track_fsync_path
        validate.fdatasync = track_fdatasync
        try:
            validate.extract(self.path(data), dest)
        finally:
            validate._writeback_fd = real_wb
            validate._wait_writeback_path = real_wait_path
            validate._fsync_path = real_fsync_path
            validate.fdatasync = real_fdatasync

        self.assertEqual(fdatasync_calls, [])
        # Confirm waits were interleaved BEFORE the final file's writeback kick.
        write_indices = [i for i, e in enumerate(events) if e[0] == "write_fd"]
        wait_indices = [i for i, e in enumerate(events) if e[0] == "wait_path"]
        first_fsync = next(i for i, e in enumerate(events) if e[0] == "fsync")
        self.assertTrue(wait_indices, "expected cross-file writeback waits")
        self.assertLess(wait_indices[0], write_indices[-1],
                        "must drain older files once cross-file dirty bytes reach WRITEBACK_WINDOW")
        self.assertLess(wait_indices[-1], first_fsync,
                        "all batch writeback waits must finish before the first fsync")

    def test_extract_falls_back_to_fdatasync_without_sync_file_range(self):
        data = cart(files=[("assets/big.bin", os.urandom(9 * MiB))])
        dest = os.path.join(self.dir, "root")
        fdatasync_calls = []
        real_raw = validate._sync_file_range_raw
        real_fdatasync = validate.fdatasync

        def track_fdatasync(fd):
            fdatasync_calls.append(fd)
            return real_fdatasync(fd)

        validate._sync_file_range_raw = None
        validate.fdatasync = track_fdatasync
        try:
            validate.extract(self.path(data), dest)
        finally:
            validate._sync_file_range_raw = real_raw
            validate.fdatasync = real_fdatasync

        self.assertGreaterEqual(len(fdatasync_calls), 2)

    @unittest.skipUnless(SMALLFS, "needs a small tmpfs (COUCHMIX_TEST_SMALLFS)")
    def test_a_full_disk_leaves_nothing(self):
        data = cart(files=[("assets/big.bin", os.urandom(20 * MiB))], compression=zipfile.ZIP_STORED)
        path = self.path(data)
        d = tempfile.mkdtemp(dir=SMALLFS)
        try:
            dest = os.path.join(d, "root")
            with self.assertRaises(OSError) as cm:
                validate.extract(path, dest)
            self.assertNotIsInstance(cm.exception, validate.Refused)
            self.assertFalse(os.path.lexists(dest))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_from_the_command_line(self):
        dest = os.path.join(self.dir, "root")
        p = subprocess.run([sys.executable, os.path.join(CONSOLE, "library", "validate.py"), self.path(cart()),
                            "--extract", dest], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["extracted"]["files"], 1)
        self.assertTrue(os.path.isfile(os.path.join(dest, "bin", "game")))


@unittest.skipUnless(shutil.which("gcc") and os.path.exists("/usr/include/SDL2/SDL.h")
                     and platform.machine() in ("aarch64", "arm64"),
                     "needs gcc and libsdl2-dev on aarch64 (the sim image)")
class RealPrograms(Base):
    """Programs gcc builds, so the synthetic ones aren't the only kind the
    rules have seen: trixie's loader path, and what DT_NEEDED really says."""

    def build(self, source, *flags):
        src = os.path.join(self.dir, "game.c")
        out = os.path.join(self.dir, "game")
        write(src, source.encode())
        p = subprocess.run(["gcc", "-O1", src, "-o", out, *flags], capture_output=True, text=True, timeout=120)
        if p.returncode:
            self.fail(p.stderr)
        with open(out, "rb") as f:
            return f.read()

    def test_an_sdl2_program(self):
        prog = self.build("#include <SDL2/SDL.h>\nint main(int c, char **v) { return SDL_Init(0); }\n", "-lSDL2")
        r = self.accepted(cart(program=prog))
        self.assertEqual(r["program"]["interp"], validate.mf.INTERP)
        self.assertIn(SDL2, r["program"]["needed"])
        self.assertIn("libc.so.6", r["program"]["needed"])

    def test_an_egl_program(self):
        prog = self.build("#include <EGL/egl.h>\nint main(void) { return eglGetDisplay(EGL_DEFAULT_DISPLAY) != 0; }\n",
                          "-lEGL")
        self.assertIn("libEGL.so.1", self.accepted(cart(program=prog))["program"]["needed"])

    def test_a_program_that_loads_egl_at_runtime(self):
        prog = self.build("#include <dlfcn.h>\nint main(void) {\n"
                          "  void *egl = dlopen(\"libEGL.so.1\", RTLD_LAZY);\n"
                          "  if (egl) dlclose(egl);\n  return !egl;\n}\n", "-ldl")
        r = self.accepted(cart(program=prog))
        self.assertIn("libc.so.6", r["program"]["needed"])
        self.assertNotIn("libEGL.so.1", r["program"]["needed"])

    def test_a_static_program(self):
        prog = self.build("#include <stdio.h>\nint main(void) { puts(\"hi\"); return 0; }\n", "-static")
        self.refused(cart(program=prog), "static_binary")
        prog = self.build("#include <stdio.h>\nint main(void) { puts(\"hi\"); return 0; }\n", "-static-pie")
        self.refused(cart(program=prog), "static_binary")


class RealCarts(Base):
    """The carts in console/carts/out, once they're built as .cmx."""

    def carts(self):
        found = sorted(glob.glob(os.path.join(CARTS, "*.cmx")))
        if not found:
            self.skipTest("no .cmx carts built yet")
        return found

    def test_them(self):
        for path in self.carts():
            with self.subTest(cart=os.path.basename(path)):
                r = validate.validate(path)
                self.assertTrue(r["ok"], (r["reason"], r["detail"]))
                dest = os.path.join(self.dir, os.path.basename(path))
                validate.extract(path, dest)
                self.assertTrue(os.path.isfile(os.path.join(dest, *r["program"]["path"].split("/"))))

    def test_console_cart_reader(self):
        names = [os.path.basename(p) for p in glob.glob(os.path.join(CARTS, "*.cmx"))]
        if not names:
            self.skipTest("no .cmx carts built yet")
        self.assertTrue(console_cart(names[0]).startswith(b"PK\x03\x04"))

    def test_missing_file(self):
        r = validate.validate(os.path.join(self.dir, "nope.cmx"))
        self.assertEqual(r["reason"], "missing")
        self.assertEqual(r["meta"]["name"], "Untitled game")


if __name__ == "__main__":
    unittest.main()
