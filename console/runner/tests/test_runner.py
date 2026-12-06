"""The runner's Python side: the manifest, the ELF reader, the jail's
command line and environment, and (where bwrap and a user namespace work,
as in the sim image with --privileged) the walls cart in a real jail, and
under the sim's labwc a window made as GLFW makes one (Toplevel), and what
a game is told of a 4K output (Density, which needs wlr-randr).

  python3 -m unittest discover -s console/runner/tests       (the Mac: the walls test skips)
  docker run --rm --privileged -v "$PWD":/repo -w /repo/console couchmix-sim \\
    sh -c 'make -s -C runner couchmix-shim.so walls toplevel density && export CONSOLE=$PWD \\
           && . sim/start-labwc.sh && python3 -m unittest discover -s runner/tests -v'
"""

import errno
import io
import json
import os
import re
import select
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from unittest import mock

CONSOLE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, CONSOLE)
from runner.tests import harness as run
from runner import cart_prefix, jail, manifest, pack, saves, wayland  # noqa: E402

WALLS = os.path.join(CONSOLE, "runner", "tests", "walls")
TOPLEVEL = os.path.join(CONSOLE, "runner", "tests", "toplevel", "bin", "toplevel")
DENSITY = os.path.join(CONSOLE, "runner", "tests", "density", "bin", "density")


def elf(machine=manifest.EM_AARCH64, interp=True, needed=("libSDL2-2.0.so.0",), elf_type=3,
        align=0x10000, vaddr_skew=0):
    """A minimal ELF64: a PT_LOAD covering the file, PT_INTERP, PT_DYNAMIC
    with DT_NEEDED entries and their string table."""
    strtab = b"\0" + b"".join(n.encode() + b"\0" for n in needed)
    interp_s = b"/lib/ld-linux-aarch64.so.1\0"
    phnum = 3 if interp else 2
    phoff = 64
    data = phoff + phnum * 56
    interp_off = data
    str_off = interp_off + len(interp_s)
    dyn_off = (str_off + len(strtab) + 7) & ~7
    offs, o = [], 1
    for n in needed:
        offs.append(o)
        o += len(n) + 1
    dyn = b"".join(struct.pack("<qQ", 1, x) for x in offs)
    dyn += struct.pack("<qQ", 5, str_off + vaddr_skew) + struct.pack("<qQ", 10, len(strtab)) + struct.pack("<qQ", 0, 0)
    size = dyn_off + len(dyn)
    head = b"\x7fELF" + bytes([2, 1, 1, 0]) + bytes(8)
    head += struct.pack("<HHIQQQIHHHHHH", elf_type, machine, 1, 0, phoff, 0, 0, 64, 56, phnum, 64, 0, 0)
    ph = struct.pack("<IIQQQQQQ", 1, 5, 0, vaddr_skew, vaddr_skew, size, size, align)
    if interp:
        ph += struct.pack("<IIQQQQQQ", 3, 4, interp_off, interp_off + vaddr_skew, interp_off + vaddr_skew,
                          len(interp_s), len(interp_s), 1)
    ph += struct.pack("<IIQQQQQQ", 2, 6, dyn_off, dyn_off + vaddr_skew, dyn_off + vaddr_skew, len(dyn), len(dyn), 8)
    out = bytearray(size)
    out[:64] = head
    out[64:64 + len(ph)] = ph
    out[interp_off:interp_off + len(interp_s)] = interp_s
    out[str_off:str_off + len(strtab)] = strtab
    out[dyn_off:dyn_off + len(dyn)] = dyn
    return bytes(out)


# What every manifest has: the format and an id.
GAME = {"couchmix": 1, "id": "com.example.game"}


def info_of(b):
    return manifest.elf_info(lambda off, n: b[off:off + n], len(b))


class Manifest(unittest.TestCase):
    def ok(self, **kw):
        obj = {**GAME, "exec": ["bin/game"]}
        obj.update(kw)
        return manifest.Manifest(obj)

    def refused(self, reason, obj):
        with self.assertRaises(manifest.Refused) as c:
            manifest.Manifest(obj)
        self.assertEqual(c.exception.reason, reason, c.exception.detail)

    def test_defaults(self):
        m = self.ok()
        self.assertEqual((m.exec, m.env, m.runtime, m.save_max),
                         (["bin/game"], {}, "couchmix-1", 64 << 20))

    def test_format(self):
        self.refused("manifest_damaged", {"exec": ["bin/game"]})
        self.refused("manifest_damaged", {"couchmix": True, "exec": ["bin/game"]})
        self.refused("format_unsupported", {"couchmix": 2, "exec": ["bin/game"]})

    def test_runtime(self):
        self.refused("runtime_unsupported", {**GAME, "exec": ["bin/game"], "runtime": "couchmix-2"})

    def test_exec(self):
        for bad in ([], ["/bin/sh"], ["../x"], ["a//b"], ["./a"], ["a/"], [1], "bin/game", ["x"] * 33):
            self.refused("bad_exec", {**GAME, "exec": bad})

    def test_env(self):
        self.assertEqual(self.ok(env={"GAME_DATA": "/app/assets"}).env, {"GAME_DATA": "/app/assets"})
        for k in ("LD_PRELOAD", "COUCHMIX_HEARTBEAT_FD", "COUCHMIX_VRAM_BUDGET", "HOME", "PATH",
                  "SDL_VIDEODRIVER", "XDG_RUNTIME_DIR", "WAYLAND_DISPLAY", "MESA_SHADER_CACHE_DIR",
                  "MESA_SHADER_CACHE_MAX_SIZE", "MESA_DISK_CACHE_MULTI_FILE", "MESA_GLSL_CACHE_DISABLE",
                  "1X", "A-B", ""):
            self.refused("bad_env", {**GAME, "exec": ["bin/game"], "env": {k: "x"}})
        self.refused("bad_env", {**GAME, "exec": ["bin/game"], "env": {"A": 1}})

    def test_native_scale(self):
        self.assertFalse(self.ok().native_scale)
        self.assertTrue(self.ok(native_scale=True).native_scale)
        self.refused("manifest_damaged", {**GAME, "exec": ["bin/game"], "native_scale": 1})
        self.refused("manifest_damaged", {**GAME, "exec": ["bin/game"], "native_scale": "yes"})

    def test_save(self):
        self.assertEqual(self.ok(save={"max_bytes": 1024}).save_max, 1024)
        self.refused("save_too_large", {**GAME, "exec": ["bin/game"], "save": {"max_bytes": 257 << 20}})
        self.refused("manifest_damaged", {**GAME, "exec": ["bin/game"], "save": {"max_bytes": -1}})

    def test_loads(self):
        self.assertEqual(manifest.loads(b'{"a": 1}'), {"a": 1})
        for bad in (b"[]", b"{", b'{"a": 1, "a": 2}', b"\xff", b" " * (65 * 1024)):
            with self.assertRaises(manifest.Refused):
                manifest.loads(bad)


ADDON = {"couchmix": 1, "id": "com.example.winter-levels", "name": "Winter Levels",
         "addon": {"for": "com.example.game"}}


class Ids(unittest.TestCase):
    def reason(self, obj, **kw):
        with self.assertRaises(manifest.Refused) as c:
            manifest.Manifest(obj, **kw)
        return c.exception.reason, c.exception.detail

    def test_good_ids(self):
        for ident in ("com.example.blocks", "alice.hard-mode", "a.b", "0.9", "x-1.y-2.z", "a." + "b" * 126):
            with self.subTest(ident=ident):
                self.assertEqual(manifest.Manifest({**GAME, "id": ident, "exec": ["bin/game"]}).id, ident)
                self.assertTrue(manifest.valid_id(ident))

    def test_missing_id_refused(self):
        reason, detail = self.reason({"couchmix": 1, "exec": ["bin/game"]})
        self.assertEqual(reason, "bad_id")
        self.assertIn('no "id"', detail)

    def test_bad_ids_refused(self):
        for ident in ("blocks", "Com.example.blocks", "com..blocks", ".com.blocks", "com.blocks.", "com.-blocks",
                      "-com.blocks", "com.ex_ample", "com.example blocks", "com/example", "a." + "b" * 127,
                      "", 7, None, ["a.b"], {"a": "b"}, "com.blocks\n", "cöm.blocks"):
            with self.subTest(ident=ident):
                obj = {"couchmix": 1, "exec": ["bin/game"]}
                if ident is not None:
                    obj["id"] = ident
                self.assertEqual(self.reason(obj)[0], "bad_id")
                self.assertFalse(manifest.valid_id(ident))
        self.assertIn("over 128", self.reason({**GAME, "id": "a." + "b" * 127, "exec": ["bin/game"]})[1])

    def test_format_is_judged_before_the_id(self):
        self.assertEqual(self.reason({"couchmix": 2, "exec": ["bin/game"]})[0], "format_unsupported")

    def test_an_installed_manifest_may_predate_the_id(self):
        # require_id=False: what the console reads back from its own library.
        for ident in (None, "blocks", 7):
            obj = {"couchmix": 1, "exec": ["bin/game"]}
            if ident is not None:
                obj["id"] = ident
            self.assertIsNone(manifest.Manifest(obj, require_id=False).id)
        self.assertEqual(manifest.Manifest({**GAME, "exec": ["bin/game"]}, require_id=False).id, "com.example.game")
        # The runtime is still judged.
        self.assertEqual(self.reason({"couchmix": 1, "exec": ["bin/game"], "runtime": "x"}, require_id=False)[0],
                         "runtime_unsupported")


class Addons(unittest.TestCase):
    def reason(self, obj):
        with self.assertRaises(manifest.Refused) as c:
            manifest.Manifest(obj)
        return c.exception.reason, c.exception.detail

    def test_an_addon(self):
        m = manifest.Manifest(ADDON)
        self.assertEqual((m.kind, m.is_addon, m.id, m.addon_for, m.name),
                         ("addon", True, "com.example.winter-levels", "com.example.game", "Winter Levels"))
        self.assertEqual((m.exec, m.program, m.runtime, m.env, m.save_max, m.native_scale, m.ignored),
                         (None, None, None, {}, None, False, []))
        self.assertEqual(manifest.manifest_kind(ADDON), "addon")
        g = manifest.Manifest({**GAME, "exec": ["bin/game"]})
        self.assertEqual((g.kind, g.is_addon, g.addon_for, g.program), ("game", False, None, "bin/game"))
        self.assertEqual(manifest.manifest_kind({**GAME, "exec": ["bin/game"]}), "game")

    def test_game_only_fields_are_ignored(self):
        # Not read, so not refused, however wrong they'd be on a game.
        extra = {"runtime": "couchmix-9", "env": {"LD_PRELOAD": "x"}, "save": {"max_bytes": 1 << 40},
                 "players": "lots", "native_scale": "yes"}
        m = manifest.Manifest({**ADDON, **extra})
        self.assertEqual(m.ignored, ["runtime", "env", "save", "players", "native_scale"])
        self.assertEqual((m.runtime, m.env, m.save_max, m.native_scale), (None, {}, None, False))

    def test_shared_fields_are_checked_as_for_a_game(self):
        self.assertEqual(manifest.Manifest({**ADDON, "release": 3, "cover": "c.png"}).release, 3)
        self.assertEqual(self.reason({**ADDON, "release": 0})[0], "manifest_damaged")
        self.assertEqual(self.reason({**ADDON, "id": None})[0], "bad_id")
        self.assertEqual(self.reason({**ADDON, "couchmix": 2})[0], "format_unsupported")

    def test_exec_or_addon_not_both(self):
        reason, detail = self.reason({**ADDON, "exec": ["bin/game"]})
        self.assertEqual(reason, "bad_addon")
        self.assertIn("not both", detail)
        # Neither is a game without its exec, as before.
        self.assertEqual(self.reason({**GAME})[0], "bad_exec")
        # A null either way is the same as leaving it out.
        self.assertTrue(manifest.Manifest({**ADDON, "exec": None}).is_addon)
        self.assertFalse(manifest.Manifest({**GAME, "exec": ["bin/game"], "addon": None}).is_addon)

    def test_bad_addon_object(self):
        for addon in ([], "com.example.game", 1, True, {}, {"for": None}, {"for": "game"}, {"for": "Com.Game"},
                      {"for": 7}, {"for": "a." + "b" * 127}):
            with self.subTest(addon=addon):
                self.assertEqual(self.reason({**ADDON, "addon": addon})[0], "bad_addon")

    def test_unknown_addon_keys_are_ignored(self):
        m = manifest.Manifest({**ADDON, "addon": {"for": "com.example.game", "min_release": 4, "x": [1]}})
        self.assertEqual(m.addon_for, "com.example.game")

    def test_files_and_running(self):
        m = manifest.Manifest(ADDON)
        self.assertEqual(m.check_files([("levels/1.json", 10), ("cover.png", 5)]), 15)
        with self.assertRaises(manifest.Refused) as c:
            m.check_files([])
        self.assertEqual(c.exception.reason, "bad_tree")
        with self.assertRaises(manifest.Refused) as c:
            m.host_exec()
        self.assertEqual(c.exception.reason, "bad_addon")
        self.assertIn("com.example.game", c.exception.detail)
        with self.assertRaises(manifest.Refused) as c:
            jail.Jail("/nonexistent", None, m)
        self.assertEqual(c.exception.reason, "bad_addon")

    def test_parse_remote(self):
        sha = "a" * 64
        r = manifest.parse_remote({**ADDON, "cart": {"sha256": sha}}, "https://example.com/w.cmx.json")
        self.assertEqual((r["kind"], r["id"], r["addon_for"], r["save_max"]),
                         ("addon", "com.example.winter-levels", "com.example.game", None))
        self.assertEqual(r["cart"]["url"], "https://example.com/w.cmx")
        r = manifest.parse_remote({**GAME, "exec": ["bin/game"], "cart": {"sha256": sha}}, "https://e.com/g.cmx.json")
        self.assertEqual((r["kind"], r["id"], r["addon_for"]), ("game", "com.example.game", None))
        with self.assertRaises(manifest.Refused) as c:
            manifest.parse_remote({"couchmix": 1, "exec": ["bin/game"], "cart": {"sha256": sha}},
                                  "https://e.com/g.cmx.json")
        self.assertEqual(c.exception.reason, "bad_id")
        r = manifest.parse_remote({"couchmix": 1, "exec": ["bin/game"], "cart": {"sha256": sha}},
                                  "https://e.com/g.cmx.json", require_id=False)
        self.assertEqual((r["kind"], r["id"]), ("game", None))

    def test_identity_change(self):
        game = {**GAME, "exec": ["bin/game"]}
        self.assertIsNone(manifest.identity_change(game, game))
        self.assertIsNone(manifest.identity_change(ADDON, {**ADDON, "version": "2"}))
        # An installed manifest from before ids may gain one.
        self.assertIsNone(manifest.identity_change({"couchmix": 1, "exec": ["bin/game"]}, game))
        self.assertIsNone(manifest.identity_change(None, game))
        for old, new in ((game, {**game, "id": "com.example.other"}),
                         (game, {**ADDON, "id": "com.example.game"}),
                         (ADDON, {**GAME, "id": ADDON["id"], "exec": ["bin/game"]}),
                         (ADDON, {**ADDON, "addon": {"for": "com.example.other"}}),
                         (ADDON, {**ADDON, "id": "com.example.spring-levels"}),
                         ({"couchmix": 1, "id": ADDON["id"], "addon": "bad"}, ADDON)):
            with self.subTest(old=old, new=new):
                self.assertTrue(manifest.identity_change(old, new))


class PackAddon(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cmx-pack-addon-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.src = os.path.join(self.tmp, "tree")
        os.makedirs(os.path.join(self.src, "levels"))
        with open(os.path.join(self.src, "levels", "1.json"), "w") as f:
            f.write("{}")
        tool = os.path.join(self.src, "levels", "tool.sh")
        with open(tool, "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(tool, 0o755)

    def write_manifest(self, obj):
        with open(os.path.join(self.src, "manifest.json"), "w") as f:
            json.dump(obj, f)

    def run_pack(self, out):
        err = io.StringIO()
        with mock.patch.object(sys, "stderr", err), mock.patch.object(sys, "stdout", io.StringIO()):
            rc = pack.main([self.src, "-o", out])
        return rc, err.getvalue()

    def test_an_addon_packs_with_no_program_and_no_exec_bits(self):
        self.write_manifest(ADDON)
        out = os.path.join(self.tmp, "out", "winter.cmx")
        rc, err = self.run_pack(out)
        self.assertEqual(rc, 0)
        self.assertIn("set release", err)
        with zipfile.ZipFile(out) as z:
            modes = {i.filename: stat.S_IMODE(i.external_attr >> 16) for i in z.infolist()}
        self.assertEqual(modes, {"manifest.json": 0o644, "levels/1.json": 0o644, "levels/tool.sh": 0o644})
        with open(out + ".json") as f:
            side = json.load(f)
        self.assertEqual((side["id"], side["addon"], side["cart"]["url"]),
                         ("com.example.winter-levels", {"for": "com.example.game"}, "winter.cmx"))
        self.assertTrue(pack.check(self.src).is_addon)

    def test_pack_writes_a_bounded_prefix_and_the_sibling_assets(self):
        art = b"\x89PNG\r\n\x1a\nart"
        obj = {**ADDON, "cover": "levels/art.png", "cart": {"url": "old.cmx"}}
        self.write_manifest(obj)
        with open(os.path.join(self.src, "levels", "art.png"), "wb") as f:
            f.write(art)
        out = os.path.join(self.tmp, "public", "winter.cmx")
        pack.pack(self.src, out, release=4)
        with zipfile.ZipFile(out) as z:
            members = z.infolist()
            self.assertEqual([i.filename for i in members[:2]], ["manifest.json", "cover.png"])
            self.assertEqual([i.compress_type for i in members[:2]], [zipfile.ZIP_STORED] * 2)
            self.assertEqual(members[2].compress_type, zipfile.ZIP_DEFLATED)
            with open(out, "rb") as f:
                # Use short reads, as on a stream. Checks stop before the artwork.
                read = lambda n: f.read(min(n, 5))
                embedded, cover = cart_prefix.read_prefix(read, include_cover=False)
                self.assertEqual(f.tell(), members[1].header_offset)
                self.assertIsNone(cover)
                f.seek(0)
                self.assertEqual(cart_prefix.read_prefix(read), (embedded, art))
                self.assertEqual(f.tell(), members[2].header_offset)
            self.assertEqual(embedded, {**ADDON, "release": 4, "cover": "cover.png"})
        with open(out + ".json") as f:
            sidecar = json.load(f)
        self.assertEqual((sidecar["cover"], sidecar["release"]), ("levels/art.png", 4))
        with open(os.path.join(self.tmp, "public", "levels", "art.png"), "rb") as f:
            self.assertEqual(f.read(), art)

    def test_rejects_noncanonical_or_damaged_prefix_before_payload(self):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as z:
            pack.write_prefix(z, ADDON)
        raw = archive.getvalue()
        for pos, value, reason in [(6, 8, "zip_ambiguous"), (8, 8, "zip_ambiguous"),
                                   (14, raw[14] ^ 1, "zip_damaged")]:
            with self.subTest(pos=pos), self.assertRaises(manifest.Refused) as refused:
                edited = bytearray(raw)
                edited[pos] = value
                cart_prefix.read_prefix(io.BytesIO(edited).read)
            self.assertEqual(refused.exception.reason, reason)
        with self.assertRaises(manifest.Refused) as refused:
            cart_prefix.read_prefix(io.BytesIO(raw).read, manifest_limit=1)
        self.assertEqual(refused.exception.reason, "manifest_damaged")

    def test_game_only_fields_are_warned_about(self):
        self.write_manifest({**ADDON, "players": 2, "save": {"max_bytes": 1}})
        rc, err = self.run_pack(os.path.join(self.tmp, "w.cmx"))
        self.assertEqual(rc, 0)
        self.assertIn('warning: "save" is only for a game', err)
        self.assertIn('warning: "players" is only for a game', err)

    def test_the_id_is_required(self):
        self.write_manifest({k: v for k, v in ADDON.items() if k != "id"})
        rc, err = self.run_pack(os.path.join(self.tmp, "w.cmx"))
        self.assertEqual(rc, 1)
        self.assertIn("refused bad_id", err)
        self.write_manifest({**ADDON, "exec": ["bin/game"]})
        rc, err = self.run_pack(os.path.join(self.tmp, "w.cmx"))
        self.assertEqual(rc, 1)
        self.assertIn("refused bad_addon", err)


class Elf(unittest.TestCase):
    def test_good(self):
        i = info_of(elf(needed=("libSDL2-2.0.so.0", "libm.so.6")))
        self.assertEqual(i["needed"], ["libSDL2-2.0.so.0", "libm.so.6"])
        self.assertEqual(i["interp"], "/lib/ld-linux-aarch64.so.1")
        manifest.check_interp(i)

    def refused(self, reason, b):
        with self.assertRaises(manifest.Refused) as c:
            manifest.check_interp(info_of(b))
        self.assertEqual(c.exception.reason, reason, c.exception.detail)

    def test_refusals(self):
        self.refused("bad_elf", b"#!/bin/sh\n" + bytes(100))
        self.refused("bad_elf", elf(machine=62))
        self.refused("bad_elf", elf(elf_type=1))
        self.refused("static_binary", elf(interp=False))
        self.refused("bad_elf", elf()[:80])

    def test_graphics_dependencies_are_diagnostic_only(self):
        for needed in (("libc.so.6",), (), ("libEGL.so.1",), ("libSDL3.so.0",), ("libvulkan.so.1",)):
            with self.subTest(needed=needed):
                info = info_of(elf(needed=needed))
                manifest.check_interp(info)
                self.assertEqual(info["needed"], list(needed))

    def test_16kib_page_alignment_enforced_for_pi5_and_rock5c_portability(self):
        for align in (0x4000, 0x10000):
            with self.subTest(align=hex(align)):
                manifest.check_interp(info_of(elf(align=align)))
        for bad in (elf(align=0x1000), elf(align=0x2000), elf(align=0x4000, vaddr_skew=0x1000)):
            with self.assertRaises(manifest.Refused) as c:
                info_of(bad)
            self.assertEqual(c.exception.reason, "bad_elf")
            self.assertIn("16 KiB", c.exception.detail)

    def test_pack_enforces_16kib_alignment_on_program_and_bundled_libs(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "tree")
            os.makedirs(os.path.join(src, "bin"))
            os.makedirs(os.path.join(src, "lib"))
            with open(os.path.join(src, "manifest.json"), "w") as f:
                json.dump({**GAME, "name": "PackTest", "exec": ["bin/game"]}, f)
            with open(os.path.join(src, "bin", "game"), "wb") as f:
                f.write(elf(align=0x4000))
            with open(os.path.join(src, "lib", "libhelper.so.1"), "wb") as f:
                f.write(elf(interp=False, align=0x10000))
            out = os.path.join(tmp, "ok.cmx")
            pack.pack(src, out)
            self.assertTrue(os.path.isfile(out))

            with open(os.path.join(src, "lib", "libhelper.so.1"), "wb") as f:
                f.write(elf(interp=False, align=0x1000))
            with self.assertRaises(manifest.Refused) as c:
                pack.pack(src, os.path.join(tmp, "badlib.cmx"))
            self.assertEqual(c.exception.reason, "bad_elf")
            self.assertIn("lib/libhelper.so.1", c.exception.detail)
            self.assertIn("16 KiB", c.exception.detail)

            os.remove(os.path.join(src, "lib", "libhelper.so.1"))
            with open(os.path.join(src, "bin", "game"), "wb") as f:
                f.write(elf(align=0x1000))
            with self.assertRaises(manifest.Refused) as c:
                pack.pack(src, os.path.join(tmp, "badprog.cmx"))
            self.assertEqual(c.exception.reason, "bad_elf")
            self.assertIn("bin/game", c.exception.detail)


class Saves(unittest.TestCase):
    """SaveWatch.sync: what changed since the last sync fsynced, file then
    directories, opened with no symlink followed (the game owns the tree),
    and nothing but files and directories."""

    def setUp(self):
        self.top = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.top)
        self.save = os.path.join(self.top, "profile", "game")
        os.makedirs(self.save)
        self.synced = []
        real = os.fsync

        def fsync(fd):
            self.synced.append(os.path.relpath(os.readlink(f"/proc/self/fd/{fd}"), self.top))
            real(fd)
        os.fsync = fsync
        self.addCleanup(setattr, os, "fsync", real)

    def write(self, rel, data=b"x"):
        p = os.path.join(self.save, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)

    def settle(self, w):
        w.poll()
        saved, over = w.poll()
        self.assertEqual((saved, over), (True, None))

    @unittest.skipUnless(os.path.isdir("/proc/self/fd"), "reads fds' paths from /proc")
    def test_changed_files_then_their_directories(self):
        self.write("old.bin")
        w = saves.SaveWatch(self.save, 1 << 20)
        self.write("slot1/deep/progress.json")
        self.settle(w)
        self.assertEqual(w.sync(), (1, 4))
        self.assertEqual(self.synced, ["profile/game/slot1/deep/progress.json", "profile/game/slot1/deep",
                                       "profile/game/slot1", "profile/game", "profile"])
        self.assertEqual(w.sync(), (0, 0), "nothing new")
        del self.synced[:]
        os.remove(os.path.join(self.save, "old.bin"))
        self.write("slot1/deep/progress.json", b"more")
        self.settle(w)
        self.assertEqual(w.sync(), (1, 3), "the profile's directory only the first time")
        self.assertEqual(self.synced, ["profile/game/slot1/deep/progress.json", "profile/game/slot1/deep",
                                       "profile/game/slot1", "profile/game"])

    @unittest.skipUnless(os.path.isdir("/proc/self/fd"), "reads fds' paths from /proc")
    def test_no_symlink_is_followed_and_a_fifo_is_let_be(self):
        w = saves.SaveWatch(self.save, 1 << 20)
        self.write("d/save.bin")
        outside = os.path.join(self.top, "outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "save.bin"), "wb") as f:
            f.write(b"x")
        os.mkfifo(os.path.join(self.save, "pipe"))
        self.settle(w)
        # Between the scan and the sync, the game swaps its directory for
        # a symlink out of its saves.
        shutil.rmtree(os.path.join(self.save, "d"))
        os.symlink(outside, os.path.join(self.save, "d"))
        files, _ = w.sync()
        self.assertEqual(files, 0)
        self.assertFalse([p for p in self.synced if p.startswith("outside")], self.synced)
        self.assertNotIn("profile/game/pipe", self.synced)

    @unittest.skipUnless(os.path.isdir("/proc/self/fd"), "reads fds' paths from /proc")
    def test_the_cards_failure_is_raised_once_the_rest_is_synced(self):
        w = saves.SaveWatch(self.save, 1 << 20)
        self.write("a.bin")
        self.write("b.bin")
        self.settle(w)
        recorded = os.fsync

        def failing(fd):
            if os.readlink(f"/proc/self/fd/{fd}").endswith("a.bin"):
                raise OSError(errno.EIO, "Input/output error")
            recorded(fd)
        os.fsync = failing
        with self.assertRaises(OSError) as cm:
            w.sync()
        self.assertEqual(cm.exception.errno, errno.EIO)
        self.assertEqual(self.synced, ["profile/game/b.bin", "profile/game", "profile"], "the rest synced")
        os.fsync = recorded
        self.assertEqual(w.sync(), (2, 1), "both files again, and their directory")
        self.assertEqual(w.sync(), (0, 0))

    def test_directories_count_toward_the_file_cap(self):
        """Empty directories have no size, but each takes the card's space:
        without a count a game could make them without end."""
        for n in range(3):
            os.makedirs(os.path.join(self.save, f"d{n}"))
        self.assertEqual(saves.scan(self.save, max_files=3), (0, 0, ()), "files only, under the cap")
        w = saves.SaveWatch(self.save, 1 << 20, max_files=3)
        os.makedirs(os.path.join(self.save, "d3"))
        self.assertEqual(saves.scan(self.save, max_files=3), (0, 4, None), "past it")
        self.assertEqual(w.poll(), (False, "its saves are over 3 files and directories"))
        self.assertEqual(saves.cache_over(self.save, 1 << 20, max_files=3),
                         "its shader cache is over 3 files and directories")
        self.assertIsNone(saves.cache_over(self.save, 1 << 20, max_files=4))

    def test_downloaded_data_quota_and_low_space_only_after_growth(self):
        self.write("levels", b"")
        self.write("dlc/receipt", b"paid")
        initial = saves.data_usage(self.save)
        self.assertEqual((initial.bytes, initial.entries, initial.has_data), (4, 3, True))
        with mock.patch("os.statvfs", return_value=mock.Mock(f_bavail=0, f_frsize=4096)) as space:
            self.assertIsNone(saves.data_over(self.save, initial, initial))
            space.assert_not_called()
            self.write("dlc/receipt", b"paid-more")
            self.assertIn("grew", saves.data_over(self.save, saves.data_usage(self.save), initial))
        with mock.patch.object(saves, "DATA_FILES_CAP", 1):
            usage = saves.data_usage(self.save)
            self.assertIn("files and directories", saves.data_over(self.save, usage, initial))
        with mock.patch.object(saves, "DATA_CAP", 1):
            self.assertIn("downloaded data is over", saves.data_over(self.save, initial, initial))
        os.chmod(os.path.join(self.save, "dlc"), 0o300)
        self.addCleanup(os.chmod, os.path.join(self.save, "dlc"), 0o700)
        usage = saves.data_usage(self.save)
        self.assertTrue(usage.has_data)
        self.assertIn("unreadable", saves.data_over(self.save, usage, initial))
        self.assertEqual(self.synced, [])

    def test_unreadable_directories_caught_by_quota_checks(self):
        for mode in (0o000, 0o400, 0o200):
            with self.subTest(mode=oct(mode)):
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                save_dir = os.path.join(tmp.name, "save")
                hidden = os.path.join(save_dir, "hidden")
                os.makedirs(hidden)
                with open(os.path.join(hidden, "secret.bin"), "wb") as f:
                    f.write(b"x" * 1024)
                w = saves.SaveWatch(save_dir, 1 << 20, max_files=10)
                os.chmod(hidden, mode)
                self.addCleanup(os.chmod, hidden, 0o700)
                self.assertEqual(saves.scan(save_dir, max_files=10), (0, 11, None))
                self.assertEqual(saves._scan(save_dir, max_files=10), (0, 1, None, True))
                self.assertEqual(w.poll(), (False, "its saves contain an unreadable directory or file"))
                self.assertEqual(saves.cache_over(save_dir, 1 << 20, max_files=10),
                                 "its shader cache contains an unreadable directory or file")

        root_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(root_tmp.cleanup)
        save_root = os.path.join(root_tmp.name, "save")
        os.makedirs(save_root)
        w = saves.SaveWatch(save_root, 1 << 20, max_files=10)
        os.chmod(save_root, 0o000)
        self.addCleanup(os.chmod, save_root, 0o700)
        self.assertEqual(saves.scan(save_root, max_files=10), (0, 11, None))
        self.assertEqual(saves._scan(save_root, max_files=10), (0, 0, None, True))
        self.assertEqual(w.poll(), (False, "its saves contain an unreadable directory or file"))
        self.assertEqual(saves.cache_over(save_root, 1 << 20, max_files=10),
                         "its shader cache contains an unreadable directory or file")

    def test_chmod_dirs_nofollow_restores_nested_and_skips_symlinks(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        outside = os.path.join(tmp.name, "outside")
        os.makedirs(outside)
        os.chmod(outside, 0o000)
        self.addCleanup(os.chmod, outside, 0o700)

        root = os.path.join(tmp.name, "save")
        a = os.path.join(root, "a")
        b = os.path.join(a, "b")
        c = os.path.join(b, "c")
        os.makedirs(c)
        with open(os.path.join(c, "file.bin"), "wb") as f:
            f.write(b"ok")
        os.symlink(outside, os.path.join(root, "link_out"))
        os.symlink(outside, os.path.join(a, "link_nested"))

        self.addCleanup(saves.chmod_dirs_nofollow, root)
        os.chmod(c, 0o000)
        os.chmod(b, 0o200)
        os.chmod(a, 0o400)
        os.chmod(root, 0o000)

        saves.chmod_dirs_nofollow(root)

        for d in (root, a, b, c):
            self.assertEqual(stat.S_IMODE(os.stat(d).st_mode) & 0o700, 0o700, d)
        self.assertEqual(os.listdir(c), ["file.bin"])
        self.assertEqual(stat.S_IMODE(os.stat(outside).st_mode), 0o000)

    def test_symlink_root_and_trailing_slash_rejected(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        outside = os.path.join(tmp.name, "outside")
        os.makedirs(outside)
        os.chmod(outside, 0o000)
        self.addCleanup(os.chmod, outside, 0o700)

        link = os.path.join(tmp.name, "save_link")
        os.symlink(outside, link)
        for target in (link, link + os.sep):
            with self.subTest(target=target):
                saves.chmod_dirs_nofollow(target)
                self.assertEqual(stat.S_IMODE(os.stat(outside).st_mode), 0o000)
                self.assertEqual(saves._scan(target, max_files=10), (0, 0, None, True))
                self.assertEqual(saves.scan(target, max_files=10), (0, 11, None))

    def test_wide_sibling_tree_under_tight_rlimit_nofile(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = os.path.join(tmp.name, "wide")
        os.makedirs(root)
        self.addCleanup(saves.chmod_dirs_nofollow, root)
        for i in range(150):
            d = os.path.join(root, f"d{i:03d}")
            os.makedirs(d)
            os.chmod(d, 0o000)

        code = (
            "import os, resource, stat, sys\n"
            "from runner import saves\n"
            "root = sys.argv[1]\n"
            "soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)\n"
            "resource.setrlimit(resource.RLIMIT_NOFILE, (min(100, hard), hard))\n"
            "before_fds = len(os.listdir('/proc/self/fd'))\n"
            "saves.chmod_dirs_nofollow(root)\n"
            "after_chmod_fds = len(os.listdir('/proc/self/fd'))\n"
            "assert after_chmod_fds <= before_fds + 1, (before_fds, after_chmod_fds)\n"
            "for i in range(150):\n"
            "    mode = stat.S_IMODE(os.stat(os.path.join(root, f'd{i:03d}')).st_mode)\n"
            "    assert (mode & 0o700) == 0o700, (i, oct(mode))\n"
            "total, files, fp, unreadable = saves._scan(root, max_files=1000)\n"
            "assert not unreadable and files == 0 and fp == (), (total, files, fp, unreadable)\n"
            "after_scan_fds = len(os.listdir('/proc/self/fd'))\n"
            "assert after_scan_fds <= before_fds + 1, (before_fds, after_scan_fds)\n"
        )
        env = os.environ.copy()
        env["PYTHONPATH"] = CONSOLE
        r = subprocess.run([sys.executable, "-c", code, root], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)

    def test_0500_dir_restored_and_preexisting_unreadable_savewatch_safe(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = os.path.join(tmp.name, "save")
        ro_dir = os.path.join(root, "ro")
        os.makedirs(ro_dir)
        secret = os.path.join(ro_dir, "data.bin")
        with open(secret, "wb") as f:
            f.write(b"abc")
        self.addCleanup(saves.chmod_dirs_nofollow, root)
        os.chmod(ro_dir, 0o500)
        saves.chmod_dirs_nofollow(root)
        self.assertEqual(stat.S_IMODE(os.stat(ro_dir).st_mode) & 0o700, 0o700)
        os.unlink(secret)

        locked = os.path.join(root, "locked")
        os.makedirs(locked)
        os.chmod(locked, 0o000)
        w = saves.SaveWatch(root, 1 << 20, max_files=10)
        self.assertIsNone(w.reported)
        self.assertEqual(w.poll(), (False, "its saves contain an unreadable directory or file"))
        self.assertIsNone(w.reported)
        self.assertEqual(w.sync(), (0, 0))


class SaveProgress(unittest.TestCase):
    def setUp(self):
        self.top = tempfile.TemporaryDirectory()
        self.addCleanup(self.top.cleanup)
        self.save = os.path.join(self.top.name, "save")
        os.mkdir(self.save)

    def write(self, name="slot.bin", data=b"one"):
        path = os.path.join(self.save, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as stream:
            stream.write(data)
        return path

    def settled(self, watch):
        watch.poll()
        self.assertEqual(watch.poll(), (True, None))

    def test_atomic_replacement_with_same_size_and_mtime_is_synced(self):
        path = self.write()
        prior = os.stat(path)
        watch = saves.SaveWatch(self.save, 1 << 20)
        replacement = os.path.join(self.top.name, "replacement")
        with open(replacement, "wb") as stream:
            stream.write(b"two")
        os.utime(replacement, ns=(prior.st_atime_ns, prior.st_mtime_ns))
        os.replace(replacement, path)
        self.settled(watch)
        with mock.patch.object(saves, "_fsync", return_value=True):
            self.assertEqual(watch.sync()[0], 1)
        self.assertEqual(watch.sync_progress()["current"]["event"], "end")

    def test_in_progress_sync_remains_observable_without_waiting(self):
        watch = saves.SaveWatch(self.save, 1 << 20)
        self.write()
        self.settled(watch)
        entered, release = threading.Event(), threading.Event()
        errors, records = [], []

        def blocked(_fd):
            if not entered.is_set():
                entered.set()
                release.wait()
            return True

        def sync():
            try:
                watch.sync(observer=records.append)
            except Exception as error:
                errors.append(error)

        with mock.patch.object(saves, "_fsync", side_effect=blocked):
            thread = threading.Thread(target=sync, daemon=True)
            thread.start()
            try:
                self.assertTrue(entered.wait(1.0))
                progress = watch.sync_progress()
                current = progress["current"]
                self.assertEqual((current["phase"], current["event"]), ("file_sync", "start"))
                self.assertEqual(current["path"], "slot.bin")
                self.assertGreater(current["thread_id"], 0)
                self.assertEqual(watch.poll(), (False, None))
            finally:
                release.set()
                thread.join(1.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(watch.sync_progress()["current"]["event"], "end")
        start = next(record for record in records if record["phase"] == "file_sync")
        end = next(record for record in records
                   if record["phase"] == "file_sync" and record["event"] == "end")
        self.assertEqual(start["operation_id"], end["operation_id"])
        self.assertGreaterEqual(end["monotonic_ns"], start["monotonic_ns"])

    def test_error_preserves_unsynced_snapshot_and_retry_identity(self):
        watch = saves.SaveWatch(self.save, 1 << 20)
        self.write()
        self.settled(watch)
        prior = watch.synced
        with mock.patch.object(saves, "_fsync", side_effect=[OSError(errno.EIO, "fault"), True, True]):
            with self.assertRaises(OSError):
                watch.sync()
        self.assertEqual(watch.synced, prior)
        failed = watch.sync_progress()["current"]
        self.assertEqual((failed["event"], failed["errno"]), ("error", errno.EIO))
        with mock.patch.object(saves, "_fsync", return_value=True):
            self.assertEqual(watch.sync()[0], 1)
        current = watch.sync_progress()["current"]
        self.assertGreater(current["sync_id"], failed["sync_id"])
        self.assertEqual(current["event"], "end")

    def test_diagnostic_bounds_and_observer_failure_preserve_sync(self):
        watch = saves.SaveWatch(self.save, 1 << 20)
        directory = "a" * 200 + "/" + "b" * 100
        for index in range(80):
            self.write(f"{directory}/item{index:03}")
        self.settled(watch)
        observer = mock.Mock(side_effect=RuntimeError("lost diagnostics"))
        with mock.patch.object(saves, "_fsync", return_value=True):
            self.assertEqual(watch.sync(observer=observer)[0], 80)
        progress = watch.sync_progress()
        self.assertLessEqual(observer.call_count, saves.SYNC_EVENT_LIMIT)
        self.assertLessEqual(len(progress["recent"]), saves.SYNC_HISTORY_LIMIT)
        self.assertGreater(progress["history_dropped"], 0)
        self.assertGreater(progress["event_dropped"], 0)
        self.assertEqual(progress["observer_failed"], observer.call_count)
        self.assertTrue(any(record["path_truncated"] for record in progress["recent"]))
        self.assertTrue(all(len(record["path"]) <= saves.SYNC_PATH_LIMIT for record in progress["recent"]))
        self.assertEqual(progress["current"]["event"], "end")

    def test_missing_save_root_is_a_visible_sync_failure(self):
        watch = saves.SaveWatch(self.save, 1 << 20)
        self.write()
        self.settled(watch)
        os.rename(self.save, self.save + "-removed")
        with self.assertRaises(OSError) as error:
            watch.sync()
        self.assertEqual(error.exception.errno, errno.ENOENT)
        self.assertEqual(watch.sync_progress()["current"]["errno"], errno.ENOENT)


class Command(unittest.TestCase):
    def jail(self, **kw):
        m = manifest.Manifest({**GAME, "exec": ["bin/game", "--level", "1"], "env": {"GAME_X": "y"},
                               "save": {"max_bytes": 4096}})
        env = {"WAYLAND_DISPLAY": "wayland-9", "XDG_RUNTIME_DIR": "/nonexistent", "SDL_AUDIODRIVER": "dummy",
               "LIBGL_ALWAYS_SOFTWARE": "1", "LD_PRELOAD": "/evil.so", "HOME": "/home/x", "SECRET": "s"}
        return jail.Jail("/carts/x", "/saves/x", m, heartbeat_fd=7, control_fd=8, environ=env,
                         dri=["/dev/dri/card1", "/dev/dri/renderD128"], shim="/opt/shim.so", **kw)

    def test_the_scale_is_hidden_unless_the_cart_says(self):
        """A 4K TV is a 1920x1080 screen to a game (the shim's
        COUCHMIX_HIDE_SCALE), unless its manifest says native_scale."""
        self.assertEqual(self.jail().env()["COUCHMIX_HIDE_SCALE"], "1")
        m = manifest.Manifest({**GAME, "exec": ["bin/game"], "native_scale": True})
        e = jail.Jail("/carts/x", "/saves/x", m, environ={}, dri=[], shim="/opt/shim.so").env()
        self.assertNotIn("COUCHMIX_HIDE_SCALE", e)

    def test_env(self):
        e = self.jail(fullscreen=True).env()
        self.assertEqual(e["HOME"], "/save")
        self.assertEqual(e["LD_PRELOAD"], jail.JAIL_SHIM)
        self.assertEqual(e["LD_LIBRARY_PATH"], "/app/lib")
        self.assertEqual((e["COUCHMIX_HEARTBEAT_FD"], e["COUCHMIX_CONTROL_FD"]), ("7", "8"))
        self.assertEqual(e["COUCHMIX_SAVE_MAX"], "4096")
        self.assertEqual(e["COUCHMIX_FULLSCREEN"], "1")
        self.assertEqual((e["SDL_AUDIODRIVER"], e["LIBGL_ALWAYS_SOFTWARE"], e["GAME_X"]), ("dummy", "1", "y"))
        self.assertNotIn("SECRET", e)
        self.assertNotIn("WAYLAND_DISPLAY", e)  # its socket doesn't exist here
        self.assertEqual(e["SDL_VIDEO_WAYLAND_WMCLASS"], "couchmix-game")
        self.assertEqual(e["COUCHMIX_APP_ID"], "couchmix-game")  # the shim's, for every window
        self.assertEqual(e["COUCHMIX_HIDE_CURSOR"], "1")  # the shim's: no pointer over the game
        self.assertEqual(e["COUCHMIX_HIDE_SHADER_CACHE"], "1")  # Mesa owns driver shader/pipeline caches
        self.assertNotIn("MESA_SHADER_CACHE_DIR", e)  # no cache given: Mesa's is in /tmp, with XDG_CACHE_HOME
        self.assertEqual(e["XDG_CACHE_HOME"], "/tmp/.cache")

    def test_shader_cache(self):
        j = self.jail(cache_dir="/caches/x")
        e = j.env()
        self.assertEqual((e["MESA_SHADER_CACHE_DIR"], e["MESA_SHADER_CACHE_MAX_SIZE"]), ("/var/cache/mesa", "128M"))
        self.assertEqual(e["XDG_CACHE_HOME"], "/var/cache/xdg")
        s = " ".join(j.argv(10, 11, 12, 13))
        self.assertIn("--bind /caches/x/mesa /var/cache/mesa", s)
        self.assertIn("--bind /caches/x/xdg /var/cache/xdg", s)
        no_cache = " ".join(self.jail().argv(10, 11, 12, 13))
        self.assertNotIn("/var/cache/mesa", no_cache)
        self.assertNotIn("/var/cache/xdg", no_cache)

    def test_prepare_cache_dir_creates_mesa_and_xdg(self):
        with tempfile.TemporaryDirectory() as d:
            mesa_dir, xdg_dir = jail.prepare_cache_dir(d)
            self.assertEqual((mesa_dir, xdg_dir), (os.path.join(d, "mesa"), os.path.join(d, "xdg")))
            self.assertTrue(os.path.isdir(mesa_dir))
            self.assertTrue(os.path.isdir(xdg_dir))
            # A second call is idempotent and leaves existing xdg/ untouched.
            with open(os.path.join(xdg_dir, "app.cache"), "wb") as f:
                f.write(b"xdg")
            jail.prepare_cache_dir(d)
            self.assertTrue(os.path.isfile(os.path.join(xdg_dir, "app.cache")))

    def test_vram_budget_passthrough_and_supervisor_override(self):
        m = manifest.Manifest({**GAME, "exec": ["bin/game"]})
        unset_jail = jail.Jail("/carts/x", "/saves/x", m, environ={}, dri=[], shim="/opt/shim.so")
        self.assertNotIn("COUCHMIX_VRAM_BUDGET", unset_jail.env())

        forwarded_jail = jail.Jail(
            "/carts/x", "/saves/x", m,
            environ={"COUCHMIX_VRAM_BUDGET": "1073741824", "UNRELATED": "x"},
            dri=[], shim="/opt/shim.so",
        )
        self.assertEqual(forwarded_jail.env()["COUCHMIX_VRAM_BUDGET"], "1073741824")
        self.assertNotIn("UNRELATED", forwarded_jail.env())
        self.assertIn("--setenv COUCHMIX_VRAM_BUDGET 1073741824", " ".join(forwarded_jail.argv(10, 11, 12, 13)))

        overridden_jail = jail.Jail(
            "/carts/x", "/saves/x", m,
            environ={"COUCHMIX_VRAM_BUDGET": "1073741824"},
            extra_env={"COUCHMIX_VRAM_BUDGET": "1415577600"},
            dri=[], shim="/opt/shim.so",
        )
        self.assertEqual(overridden_jail.env()["COUCHMIX_VRAM_BUDGET"], "1415577600")

    def test_panfrost_and_v3d_env_prefixes_and_etc_vulkan_reach_the_jail(self):
        j = jail.Jail(
            "/carts/x",
            "/saves/x",
            manifest.Manifest({**GAME, "exec": ["bin/game"]}),
            environ={"V3D_DEBUG": "perf", "PAN_MESA_DEBUG": "sync", "PANFROST_DEBUG": "1", "OTHER_DEBUG": "no"},
            dri=["/dev/dri/card0", "/dev/dri/renderD128"],
            shim="/opt/shim.so",
        )
        e = j.env()
        self.assertEqual((e["V3D_DEBUG"], e["PAN_MESA_DEBUG"], e["PANFROST_DEBUG"]), ("perf", "sync", "1"))
        self.assertNotIn("OTHER_DEBUG", e)
        self.assertIn("--ro-bind-try /etc/vulkan /etc/vulkan", " ".join(j.argv(10, 11, 12, 13)))

    def test_argv(self):
        j = self.jail()
        a = j.argv(10, 11, 12, 13)
        self.assertEqual(a[0], "bwrap")
        for flag in ("--unshare-user", "--unshare-pid", "--unshare-net", "--unshare-ipc", "--disable-userns",
                     "--die-with-parent", "--clearenv"):
            self.assertIn(flag, a)
        s = " ".join(a)
        self.assertIn("--ro-bind /carts/x /app", s)
        self.assertIn("--bind /saves/x /save", s)
        self.assertIn("--dev-bind /dev/dri/renderD128 /dev/dri/renderD128", s)
        self.assertIn("--dev-bind /dev/dri/card1 /dev/dri/card1", s)
        self.assertIn("--ro-bind /opt/shim.so /run/couchmix/couchmix-shim.so", s)
        self.assertIn(f"--size {jail.TMP_BYTES} --tmpfs /tmp", s)
        self.assertIn(f"--size {jail.RUN_BYTES} --tmpfs /run", s)
        self.assertIn(f"--ro-bind-try /nonexistent/pulse/native /run/user/{os.getuid()}/pulse/native", s)
        self.assertNotIn("pipewire-0", s)
        self.assertNotIn("/etc/pipewire", s)
        self.assertIn("--seccomp 10 --info-fd 13", s)
        self.assertIn("--file 11 /etc/passwd --file 12 /etc/group", s)
        self.assertEqual(a[a.index("--") + 1:], ["/app/bin/game", "--level", "1"])
        self.assertNotIn("/home", s)
        # The game's environment is only what --setenv gives it.
        setenv = {a[i + 1]: a[i + 2] for i, x in enumerate(a) if x == "--setenv"}
        self.assertEqual(setenv, j.env())

    def test_missing_shim_fails_closed(self):
        m = manifest.Manifest({**GAME, "exec": ["bin/game"]})
        with tempfile.NamedTemporaryFile(suffix=".so") as custom:
            with mock.patch.object(jail, "SHIM_PLACES", ()):
                self.assertEqual(jail.find_shim({"COUCHMIX_SHIM": custom.name}), custom.name)
                found = jail.Jail("/carts/x", "/saves/x", m, environ={"COUCHMIX_SHIM": custom.name}, dri=[])
                self.assertEqual(found.shim, custom.name)

                missing = jail.Jail("/carts/x", "/saves/x", m, environ={}, dri=[], shim=None)
                self.assertIsNone(missing.shim)
                with self.assertRaisesRegex(RuntimeError, "couchmix-shim.so"):
                    missing.build()

    def test_exit_reason(self):
        self.assertEqual(jail.exit_reason(0), (None, 0))
        self.assertEqual(jail.exit_reason(3), (None, 3))
        self.assertEqual(jail.exit_reason(139), (11, None))
        self.assertEqual(jail.exit_reason(-9), (9, None))

    def test_private_network_namespace(self):
        args = self.jail().argv(10, 11, 12, 13)
        self.assertIn("--unshare-net", args)
        self.assertIn("--disable-userns", args)

    def test_bwraps_info_from_two_threads(self):
        """bwrap's info fd read by two threads at once (the supervisor's
        find_game and anything else that asks game_pid): each gets the pid,
        though bwrap's JSON comes in pieces, and the fd is closed once."""
        import threading
        import time
        j = self.jail()
        j.info_r, w = os.pipe()
        got = []
        readers = [threading.Thread(target=lambda: got.append(j.read_info(5.0))) for _ in range(2)]
        for t in readers:
            t.start()
        os.write(w, b'{\n    "child-pid": 4')
        time.sleep(0.2)
        os.write(w, b'242\n}\n')
        for t in readers:
            t.join(10)
        self.assertEqual(got, [4242, 4242])
        self.assertIsNone(j.info_r)
        self.assertEqual(j.read_info(0.1), 4242)
        os.close(w)

    def test_bwraps_info_slow_then_said(self):
        """A read that times out before bwrap says keeps what it had and the
        fd: a later one gets the pid. One whose bwrap closed the fd without
        a word gets None, and the fd is closed."""
        j = self.jail()
        j.info_r, w = os.pipe()
        os.write(w, b'{"child-pid": ')
        self.assertIsNone(j.read_info(0.1))
        self.assertIsNotNone(j.info_r)
        os.write(w, b'77}')
        self.assertEqual(j.read_info(1.0), 77)
        os.close(w)
        j = self.jail()
        j.info_r, w = os.pipe()
        os.close(w)
        self.assertIsNone(j.read_info(1.0))
        self.assertIsNone(j.info_r)
        j.release()

    def test_the_runner_ends_as_the_game_did(self):
        """A game killed by SIGKILL (the OOM killer) or SIGTERM kills the
        runner with the same signal; an exit code comes back as it was.
        Not SIGSEGV: the Mac files a crash report for every one."""
        for rc, want in ((-9, -9), (137, -9), (143, -15), (-15, -15), (3, 3), (0, 0)):
            r = subprocess.run([sys.executable, "-c", f"import sys; from runner.tests import harness; sys.exit(harness.exit_like({rc}))"],
                               cwd=CONSOLE, capture_output=True, text=True)
            self.assertEqual(r.returncode, want, (rc, r.stderr))


def _bwrap_runs():
    """Whether bwrap can make the jail's namespaces here (and seccomp is
    there to build its filter): enough for a shell script as the game."""
    if not shutil.which("bwrap") or jail.seccomp is None:
        return False
    r = subprocess.run(["bwrap", "--unshare-user", "--unshare-pid", "--unshare-net", "--ro-bind", "/", "/",
                        "--proc", "/proc", "--dev", "/dev", "true"], capture_output=True)
    return r.returncode == 0


class AddonsDir(unittest.TestCase):
    """A game's add-ons in its jail: /addons for every game, each add-on
    read-only at /addons/<id>, COUCHMIX_ADDONS_DIR, and nothing on
    LD_LIBRARY_PATH."""

    ADDONS = [{"id": "com.example.winter-levels", "root": "/library/b/root", "gid": "b"},
              {"id": "alice.hard-mode", "root": "/library/a/root", "gid": "a"}]

    def make(self, **kw):
        m = manifest.Manifest({**GAME, "exec": ["bin/game"]})
        return jail.Jail("/carts/x", "/saves/x", m, environ={}, dri=[], shim="/opt/shim.so", **kw)

    def test_every_game_has_an_empty_one_at_least(self):
        j = self.make()
        a = j.argv(10, 11, 12, 13)
        s = " ".join(a)
        self.assertIn("--dir /addons", s)
        self.assertNotIn("--ro-bind /library", s)
        self.assertNotIn("--ro-bind-try /library", s)
        e = j.env()
        self.assertEqual(e["COUCHMIX_ADDONS_DIR"], "/addons")
        self.assertEqual(e["LD_LIBRARY_PATH"], "/app/lib")
        # Read-only with the rest of the jail's root, which comes after.
        self.assertLess(a.index("/addons"), a.index("--remount-ro"))

    def test_each_add_on_read_only(self):
        j = self.make(addons=self.ADDONS)
        a = j.argv(10, 11, 12, 13)
        # -try: a tree gone since the supervisor picked it is skipped, not
        # bwrap's failure.
        binds = [(a[i + 1], a[i + 2]) for i, x in enumerate(a)
                 if x == "--ro-bind-try" and a[i + 2].startswith("/addons")]
        self.assertEqual(binds, [("/library/a/root", "/addons/alice.hard-mode"),
                                 ("/library/b/root", "/addons/com.example.winter-levels")])
        for i, x in enumerate(a):
            if x == "--bind":
                self.assertFalse(a[i + 2].startswith("/addons"), a[i + 2])
        self.assertLess(a.index("--dir"), a.index("/addons/alice.hard-mode"))
        self.assertNotIn("/addons", j.env()["LD_LIBRARY_PATH"])

    def test_the_manifest_cant_move_it(self):
        with self.assertRaises(manifest.Refused) as r:
            manifest.Manifest({**GAME, "exec": ["bin/game"], "env": {"COUCHMIX_ADDONS_DIR": "/app"}})
        self.assertEqual(r.exception.reason, "bad_env")

    def test_bad_add_ons_are_the_callers_mistake(self):
        good = self.ADDONS[0]
        for bad in ([{**good, "id": "_x.json"}], [{**good, "id": "../x"}], [{**good, "id": None}],
                    [{**good, "root": ""}], [{**good, "root": None}], [good, good], ["x"],
                    [{**good, "id": f"com.example.a{i}"} for i in range(jail.ADDONS_MAX + 1)]):
            with self.assertRaises(ValueError):
                self.make(addons=bad)
        self.assertEqual(len(self.make(addons=[{**good, "id": f"com.example.a{i}"}
                                               for i in range(jail.ADDONS_MAX)]).addons), jail.ADDONS_MAX)
        # A relative root is made absolute, as the game's own is.
        j = self.make(addons=[{**good, "root": "lib/a/root"}])
        self.assertEqual(j.addons[0]["root"], os.path.abspath("lib/a/root"))

    @unittest.skipUnless(_bwrap_runs(), "needs bwrap with user namespaces and python3-seccomp")
    def test_in_a_real_jail(self):
        """bwrap itself: the add-on's files readable and neither they nor
        /addons writable."""
        tmp = tempfile.mkdtemp()
        try:
            root, levels, save = (os.path.join(tmp, d) for d in ("game", "levels", "save"))
            for d in (root, os.path.join(levels, "maps"), save):
                os.makedirs(d)
            with open(os.path.join(levels, "maps", "1.txt"), "w") as f:
                f.write("ice\n")
            script = os.path.join(root, "run.sh")
            with open(script, "w") as f:
                f.write("#!/bin/sh\n"
                        "cat \"$COUCHMIX_ADDONS_DIR/com.example.winter-levels/maps/1.txt\"\n"
                        "touch /addons/x 2>/dev/null && echo WROTE_ADDONS\n"
                        "touch /addons/com.example.winter-levels/x 2>/dev/null && echo WROTE_ADDON\n"
                        "ls /addons\n")
            os.chmod(script, 0o755)
            shim = os.path.join(tmp, "shim.so")
            open(shim, "w").close()
            m = manifest.Manifest({**GAME, "exec": ["run.sh"]})
            j = jail.Jail(root, save, m, environ={}, dri=[], shim=shim,
                          addons=[{**self.ADDONS[0], "root": levels}], network=False)
            argv, fds = j.build()
            try:
                r = subprocess.run(argv, pass_fds=fds, capture_output=True, text=True, timeout=30)
            finally:
                j.release()
            self.assertEqual(r.returncode, 0, r.stderr)
            out = r.stdout
            self.assertNotIn("WROTE", out)
            self.assertIn("ice", out)
            self.assertEqual(out.split("ice\n", 1)[1].split(), ["com.example.winter-levels"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def libwayland_client():
    for d in ("/usr/lib/aarch64-linux-gnu", "/usr/lib/x86_64-linux-gnu", "/usr/lib64", "/usr/lib"):
        p = os.path.join(d, "libwayland-client.so.0")
        if os.path.exists(p):
            return p
    return None


@unittest.skipUnless(libwayland_client() and shutil.which("readelf"), "needs libwayland-client and readelf")
class WaylandRequests(unittest.TestCase):
    def test_every_request_reaches_the_array_call_through_the_plt(self):
        """The shim gives every window the game's app id from
        wl_proxy_marshal_array_flags. A request from the protocol's inline
        functions goes to libwayland-client's own wl_proxy_marshal_flags
        (GLFW takes it by name from its own handle), and only reaches the
        shim if that calls the array call through the PLT, as Debian's
        build does. A build linked -Bsymbolic wouldn't."""
        r = subprocess.run(["readelf", "-rW", libwayland_client()], capture_output=True, text=True)
        self.assertRegex(r.stdout, r"JUMP_SLOT\s+\S+\s+wl_proxy_marshal_array_flags")


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"), "needs Linux ELF toolchain")
class ShimIdle(unittest.TestCase):
    def _run_shim_idle(self, cflags, check_poll_chk=False):
        runner_dir = os.path.join(CONSOLE, "runner")
        with tempfile.TemporaryDirectory() as build:
            shim_so = os.path.join(build, "couchmix-shim.so")
            stub_so = os.path.join(build, "libnative-stub.so")
            idle_bin = os.path.join(build, "shim_idle_test")

            def cc(*args):
                r = subprocess.run(["cc", *cflags, *args], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(r.stderr, "")

            cc("-fvisibility=hidden", "-shared", "-o", shim_so,
               os.path.join(runner_dir, "shim.c"), os.path.join(runner_dir, "shim_pulse.c"),
               "-ldl", "-lpthread")
            cc("-shared", "-o", stub_so, os.path.join(runner_dir, "tests", "native_stub.c"))
            cc("-o", idle_bin, os.path.join(runner_dir, "tests", "shim_idle_test.c"),
               "-lpthread", "-ldl")
            if check_poll_chk and shutil.which("nm"):
                nm = subprocess.run(["nm", "-u", idle_bin], check=True, capture_output=True, text=True)
                self.assertIn("__poll_chk", nm.stdout)
            env = dict(os.environ, LD_PRELOAD=shim_so)
            r = subprocess.run([idle_bin, stub_so], env=env, capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("shim idle test: ok", r.stdout)

    def test_idle_and_separate_render_thread_pause(self):
        """The shim's idle checkpoints and cooperative pause work both when
        the main thread presents directly and when a dedicated render thread
        presents while the initial main thread runs the event/sleep loop."""
        self._run_shim_idle(["-O2", "-g", "-Wall", "-Wextra", "-Wno-unused-parameter", "-fPIC"])

    def test_fortified_poll_chk_checkpoint(self):
        """Under _FORTIFY_SOURCE, poll() lowers to __poll_chk() and must still
        trigger idle checkpoints and cooperative pauses."""
        self._run_shim_idle(
            ["-O1", "-U_FORTIFY_SOURCE", "-D_FORTIFY_SOURCE=2", "-g", "-Wall", "-Wextra",
             "-Wno-unused-parameter", "-Werror", "-fPIC", "-fno-omit-frame-pointer",
             "-fsanitize=undefined", "-fno-sanitize-recover=all"],
            check_poll_chk=True,
        )


class RunTree(unittest.TestCase):
    """What runner.tests.harness refuses in a cart's tree before it builds the jail."""

    def tree(self, tmp):
        cart_dir = os.path.join(tmp, "cart_dir")
        os.makedirs(os.path.join(cart_dir, "bin"))
        os.makedirs(os.path.join(cart_dir, "lib"))
        with open(os.path.join(cart_dir, "manifest.json"), "w") as f:
            json.dump({**GAME, "name": "RunTree", "exec": ["bin/game"]}, f)
        with open(os.path.join(cart_dir, "bin", "game"), "wb") as f:
            f.write(elf())
        return cart_dir

    def test_manifest_max_enforced_before_json_load(self):
        huge = (b'{"couchmix": 1, "id": "com.example.game", "exec": ["bin/game"], "pad": "'
                + (b"x" * manifest.MANIFEST_MAX) + b'"}')
        with tempfile.TemporaryDirectory() as tmp:
            cart_dir = self.tree(tmp)
            with open(os.path.join(cart_dir, "manifest.json"), "wb") as f:
                f.write(huge)
            with self.assertRaises(manifest.Refused) as c:
                run.check_tree(cart_dir)
            self.assertEqual(c.exception.reason, "manifest_damaged")
            self.assertEqual(run.main([cart_dir, "--print"]), 64)

    def test_bundled_shared_libs_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            cart_dir = self.tree(tmp)
            with open(os.path.join(cart_dir, "lib", "libbad.so.1"), "wb") as f:
                f.write(elf(interp=False, align=0x1000))
            with self.assertRaises(manifest.Refused) as c:
                run.check_tree(cart_dir)
            self.assertEqual(c.exception.reason, "bad_elf")
            self.assertEqual(run.main([cart_dir, "--print"]), 64)

    def test_symlinked_bundled_libs_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            cart_dir = self.tree(tmp)
            os.symlink("/etc/passwd", os.path.join(cart_dir, "lib", "libevil.so.1"))
            with self.assertRaises(manifest.Refused) as c:
                run.check_tree(cart_dir)
            self.assertEqual(c.exception.reason, "bad_tree")


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"), "needs Linux ELF toolchain")
class ShimAuditFixes(unittest.TestCase):
    def test_sdl2_sdl3_and_rtld_local_hooks_and_wait_sliced_errors(self):
        """Compiles shim.c and SDL2/SDL3/RTLD_LOCAL tests cleanly without warnings
        and verifies RTLD_LOCAL dlsym hook storage, SDL_WaitEvent error bailout,
        SDL3 _Bool return masking, COUCHMIX_APP_ID strdup anti-spoofing, and
        CLOCK_MONOTONIC pause condvar."""
        runner_dir = os.path.join(CONSOLE, "runner")
        with tempfile.TemporaryDirectory() as build:
            local_dir = os.path.join(build, "local")
            os.mkdir(local_dir)
            shim_so = os.path.join(build, "couchmix-shim.so")
            sdl2_stub = os.path.join(build, "libSDL2-stub.so")
            sdl3_stub = os.path.join(build, "libSDL3-stub.so")
            shim_test = os.path.join(build, "shim_test")
            shim3_test = os.path.join(build, "shim3_test")
            shim_local_test = os.path.join(build, "shim_local_test")
            cflags = ["-O2", "-U_FORTIFY_SOURCE", "-D_FORTIFY_SOURCE=3", "-g", "-Wall", "-Wextra", "-Wno-unused-parameter", "-Werror", "-fPIC"]

            def cc(*args):
                r = subprocess.run(["cc", *cflags, *args], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(r.stderr, "")

            cc("-fvisibility=hidden", "-shared", "-o", shim_so,
               os.path.join(runner_dir, "shim.c"), os.path.join(runner_dir, "shim_pulse.c"),
               "-ldl", "-lpthread")
            cc("-shared", "-o", sdl2_stub, os.path.join(runner_dir, "tests", "sdl_stub.c"))
            cc("-shared", "-o", sdl3_stub, os.path.join(runner_dir, "tests", "sdl3_stub.c"))
            cc("-o", shim_test, os.path.join(runner_dir, "tests", "shim_test.c"),
               f"-L{build}", "-lSDL2-stub", f"-Wl,-rpath,{build}", "-lpthread", "-ldl")
            cc("-o", shim3_test, os.path.join(runner_dir, "tests", "shim3_test.c"),
               f"-L{build}", "-lSDL3-stub", f"-Wl,-rpath,{build}", "-lpthread")
            for soname in ("libwayland-client.so.0", "libopenal.so.1", "libopenal.so.0"):
                cc("-shared", f"-Wl,-soname,{soname}", "-o", os.path.join(local_dir, soname),
                   os.path.join(runner_dir, "tests", "native_stub.c"))
            cc("-shared", "-Wl,-soname,libSDL2-2.0.so.0", "-o", os.path.join(local_dir, "libSDL2-2.0.so.0"),
               os.path.join(runner_dir, "tests", "sdl_stub.c"))
            cc("-shared", "-Wl,-soname,libSDL3.so.0", "-o", os.path.join(local_dir, "libSDL3.so.0"),
               os.path.join(runner_dir, "tests", "sdl3_stub.c"))
            cc("-o", shim_local_test, os.path.join(runner_dir, "tests", "shim_local_test.c"),
               "-lpthread", "-ldl")

            env = dict(os.environ, LD_PRELOAD=shim_so)
            for cmd in (
                [shim_test],
                [shim_test, "quit-playing"],
                [shim3_test],
                [shim3_test, "quit-playing"],
                [shim_local_test, local_dir, "libopenal.so.1"],
                [shim_local_test, local_dir, "libopenal.so.0"],
            ):
                r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, 0, f"{cmd}: {r.stdout}{r.stderr}")


class ShimVram(unittest.TestCase):
    @unittest.skipUnless(shutil.which("cc"), "needs C compiler")
    def test_portable_vram_budget_parsing_and_clamping(self):
        """Exercises shim.c's _Static_assert Vulkan ABI checks, COUCHMIX_VRAM_BUDGET
        parsing, VkPhysicalDeviceMemoryProperties clamping, and
        VkPhysicalDeviceMemoryProperties2 + VK_EXT_memory_budget pNext clamping."""
        runner_dir = os.path.join(CONSOLE, "runner")
        with tempfile.TemporaryDirectory() as build:
            portable_bin = os.path.join(build, "shim_vram_portable")
            subprocess.run(
                ["cc", "-O2", "-g", "-Wall", "-Wextra", "-Wno-unused-parameter",
                 "-DCOUCHMIX_VRAM_PORTABLE_TEST", "-DSHIM_VRAM_PORTABLE_MAIN",
                 "-o", portable_bin,
                 os.path.join(runner_dir, "shim.c"),
                 os.path.join(runner_dir, "tests", "shim_vram_test.c")],
                check=True, capture_output=True, text=True,
            )
            r = subprocess.run([portable_bin], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("shim portable vram test: ok", r.stdout)

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"), "needs Linux ELF toolchain")
    def test_vulkan_loader_preload_vram_clamping(self):
        """Exercises LD_PRELOAD Vulkan heap clamping across unset/0/invalid,
        standalone COUCHMIX_VRAM_BUDGET, heartbeat-active COUCHMIX_VRAM_BUDGET,
        RTLD_LOCAL dlopen, dlsym, vkGetInstanceProcAddr (including hidden KHR),
        direct PLT symbol calls, and layer/ICD pass-through."""
        runner_dir = os.path.join(CONSOLE, "runner")
        test_src = os.path.join(runner_dir, "tests", "shim_vram_test.c")
        with tempfile.TemporaryDirectory() as build:
            shim_so = os.path.join(build, "couchmix-shim.so")
            loader_so = os.path.join(build, "libvulkan.so.1")
            layer_so = os.path.join(build, "layer.so")
            local_bin = os.path.join(build, "shim_vram_test")
            direct_bin = os.path.join(build, "shim_vram_direct_test")
            cflags = ["-O2", "-g", "-Wall", "-Wextra", "-Wno-unused-parameter", "-fPIC"]
            subprocess.run(
                ["cc", *cflags, "-fvisibility=hidden", "-shared", "-o", shim_so,
                 os.path.join(runner_dir, "shim.c"), os.path.join(runner_dir, "shim_pulse.c"),
                 "-ldl", "-lpthread"],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                ["cc", *cflags, "-shared", "-Wl,-soname,libvulkan.so.1", "-Wl,-Bsymbolic-functions",
                 "-DSHIM_VRAM_STUB_LOADER", "-o", loader_so, test_src],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                ["cc", *cflags, "-shared", "-Wl,-Bsymbolic-functions",
                 "-DSHIM_VRAM_STUB_LAYER", "-o", layer_so, test_src],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                ["cc", *cflags, "-o", local_bin, test_src, "-ldl", "-lpthread"],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                ["cc", *cflags, "-DSHIM_VRAM_TEST_DIRECT", "-o", direct_bin, test_src,
                 f"-L{build}", "-l:libvulkan.so.1", "-Wl,-rpath,$ORIGIN", "-ldl", "-lpthread"],
                check=True, capture_output=True, text=True,
            )
            env = dict(os.environ, LD_PRELOAD=shim_so)
            for binary, mode in ((local_bin, "RTLD_LOCAL"), (direct_bin, "linked")):
                with self.subTest(mode=mode):
                    r = subprocess.run([binary, loader_so, layer_so], env=env,
                                       capture_output=True, text=True, timeout=60)
                    self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                    self.assertIn(f"shim vram preload test ({mode}): ok", r.stdout)


class ShimShaderCache(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"), "needs Linux ELF toolchain")
    def test_egl_gl_and_vulkan_shader_cache_ownership(self):
        """Exercises COUCHMIX_HIDE_SHADER_CACHE=1 across EGL_ANDROID_blob_cache,
        GL_NUM_PROGRAM_BINARY_FORMATS / GL_{ARB,OES}_get_program_binary, and
        vkGetPipelineCacheData in both RTLD_LOCAL and linked modes, plus inactive
        pass-through and Vulkan layer/ICD pass-through."""
        runner_dir = os.path.join(CONSOLE, "runner")
        test_src = os.path.join(runner_dir, "tests", "shim_shader_cache_test.c")
        with tempfile.TemporaryDirectory() as build:
            shim_so = os.path.join(build, "couchmix-shim.so")
            egl_so = os.path.join(build, "libegl-gl-stub.so")
            vk_so = os.path.join(build, "libvulkan.so.1")
            layer_so = os.path.join(build, "layer.so")
            local_bin = os.path.join(build, "shim_shader_cache_test")
            direct_bin = os.path.join(build, "shim_shader_cache_direct_test")
            cflags = ["-O2", "-g", "-Wall", "-Wextra", "-Wno-unused-parameter", "-fPIC"]
            c = subprocess.run(
                ["cc", *cflags, "-fvisibility=hidden", "-shared", "-o", shim_so,
                 os.path.join(runner_dir, "shim.c"), os.path.join(runner_dir, "shim_pulse.c"),
                 "-ldl", "-lpthread"],
                check=True, capture_output=True, text=True,
            )
            self.assertEqual(c.stderr, "", f"shim.c warnings:\n{c.stderr}")
            subprocess.run(
                ["cc", *cflags, "-shared", "-Wl,-Bsymbolic-functions",
                 "-DSHIM_SC_STUB_EGL_GL", "-o", egl_so, test_src, "-ldl"],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                ["cc", *cflags, "-shared", "-Wl,-soname,libvulkan.so.1", "-Wl,-Bsymbolic-functions",
                 "-DSHIM_SC_STUB_VK_LOADER", "-o", vk_so, test_src],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                ["cc", *cflags, "-shared", "-Wl,-Bsymbolic-functions",
                 "-DSHIM_SC_STUB_VK_LAYER", "-o", layer_so, test_src],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                ["cc", *cflags, "-o", local_bin, test_src, "-ldl"],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                ["cc", *cflags, "-DSHIM_SC_TEST_DIRECT", "-o", direct_bin, test_src,
                 f"-L{build}", "-l:libegl-gl-stub.so", "-l:libvulkan.so.1",
                 "-Wl,-rpath,$ORIGIN", "-ldl"],
                check=True, capture_output=True, text=True,
            )
            env = dict(os.environ, LD_PRELOAD=shim_so)
            for binary, mode in ((local_bin, "RTLD_LOCAL"), (direct_bin, "linked")):
                for state in ("active", "inactive"):
                    with self.subTest(mode=mode, state=state):
                        r = subprocess.run([binary, egl_so, vk_so, layer_so, state], env=env,
                                           capture_output=True, text=True, timeout=60)
                        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                        self.assertIn(f"shader cache shim test ({mode}, {state}): ok", r.stdout)


@unittest.skipUnless(os.environ.get("WAYLAND_DISPLAY") and os.environ.get("XDG_RUNTIME_DIR"),
                     "needs a compositor (the sim's labwc: . sim/start-labwc.sh)")
class SecurityContext(unittest.TestCase):
    def test_the_game_gets_no_privileged_protocols(self):
        """labwc keeps screen capture, a virtual keyboard and pointer, layer
        shell and the like from a client on a security context's socket."""
        from runner import wayland
        display = os.path.join(os.environ["XDG_RUNTIME_DIR"], os.environ["WAYLAND_DISPLAY"])
        m = manifest.Manifest({**GAME, "exec": ["bin/game"]})
        j = jail.Jail("/tmp", "/tmp", m, shim="/opt/shim.so")
        argv, _ = j.build()
        try:
            self.assertNotEqual(j.wayland_socket(), display)
            self.assertIn(f"--ro-bind {j.wayland_socket()} /run/user/{os.getuid()}/wayland-0", " ".join(argv))
            plain = wayland.globals_of(wayland._Conn(display))
            game = wayland.globals_of(wayland._Conn(j.wayland_socket()))
        finally:
            j.release()
        for privileged in ("zwlr_screencopy_manager_v1", "zwp_virtual_keyboard_manager_v1", "zwlr_layer_shell_v1",
                           "zwlr_virtual_pointer_manager_v1", "zwlr_foreign_toplevel_manager_v1",
                           "zwlr_output_manager_v1", "zwlr_data_control_manager_v1"):
            self.assertIn(privileged, plain)
            self.assertNotIn(privileged, game)
        for needed in ("wl_compositor", "xdg_wm_base", "wl_seat", "wl_output"):
            self.assertIn(needed, game)
        self.assertFalse(os.path.exists(j.wayland.path if j.wayland else "/nonexistent"))


def jail_works():
    if not shutil.which("bwrap") or jail.seccomp is None or not os.path.isfile(os.path.join(WALLS, "bin", "walls")):
        return False
    r = subprocess.run(["bwrap", "--unshare-user", "--ro-bind", "/", "/", "true"], capture_output=True)
    return r.returncode == 0


@unittest.skipUnless(jail_works(), "needs bwrap, user namespaces, python3-seccomp and the walls cart "
                                   "(make -C console/runner walls), as in the sim image with --privileged")
class Walls(unittest.TestCase):
    def test_walls(self):
        save = tempfile.mkdtemp()
        hb_r, hb_w = os.pipe()
        env = dict(os.environ, COUCHMIX_HEARTBEAT_FD=str(hb_w), SDL_VIDEODRIVER="offscreen")
        env.pop("WAYLAND_DISPLAY", None)
        r = subprocess.run([sys.executable, "-m", "runner.tests.harness", WALLS, "--save-dir", save], cwd=CONSOLE, env=env,
                           pass_fds=(hb_w,), capture_output=True, text=True, timeout=60)
        os.close(hb_w)
        beats = os.read(hb_r, 1 << 16).decode().splitlines()
        os.close(hb_r)
        lines = [line.split(" ", 3) for line in r.stdout.splitlines() if line.startswith("walls: ")]
        opened = [" ".join(x[1:]) for x in lines if len(x) > 2 and x[2] == "OPEN" and x[1] != "input"]
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(opened, [], "walls that let it through")
        self.assertIn("walls: done", r.stdout)
        self.assertTrue(beats and beats[0].startswith("I 1 "), beats[:3])
        self.assertTrue(any(b.startswith("F ") for b in beats), beats[:3])
        shutil.rmtree(save)


HELLO_GL = os.path.join(CONSOLE, "carts", "out", "hello_gl.cmx")


@unittest.skipUnless(jail_works() and os.path.isfile(HELLO_GL) and os.environ.get("WAYLAND_DISPLAY"),
                     "needs the jail (as Walls does) and the sim's labwc (. sim/start-labwc.sh)")
class ShaderCache(unittest.TestCase):
    """Mesa's shader cache, kept between runs in the cache directory the
    jail is given (its /var/cache/mesa): hello_gl's shaders compiled the
    first time and found there the second (Mesa says so at exit with
    MESA_SHADER_CACHE_SHOW_STATS, which the jail passes on), and nothing
    of it in the saves."""

    def run_once(self, cart, cache, save):
        env = dict(os.environ, MESA_SHADER_CACHE_SHOW_STATS="true")
        p = subprocess.Popen([sys.executable, "-m", "runner.tests.harness", cart, "--save-dir", save, "--cache-dir", cache],
                             cwd=CONSOLE, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            out, end = "", time.monotonic() + 20
            while "alive" not in out and time.monotonic() < end:  # its 120th frame
                if select.select([p.stdout], [], [], 0.5)[0]:
                    line = p.stdout.readline()
                    if not line:
                        break
                    out += line
            p.terminate()
            out += p.communicate(timeout=20)[0]
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate()
        stats = [line for line in out.splitlines() if line.startswith("disk shader cache:")]
        self.assertTrue(stats, out)
        hits, misses = (int(x.split("=")[1]) for x in stats[-1].split(":", 1)[1].split(","))
        return hits, misses

    def test_compiled_once_found_after(self):
        top = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, top)
        cart, cache, save = os.path.join(top, "cart"), os.path.join(top, "cache"), os.path.join(top, "save")
        with zipfile.ZipFile(HELLO_GL) as z:  # runner.tests.harness takes a cart's tree
            z.extractall(cart)
            for zi in z.infolist():
                if not zi.is_dir():
                    os.chmod(os.path.join(cart, zi.filename), (zi.external_attr >> 16) & 0o777)
        os.makedirs(save)
        hits, misses = self.run_once(cart, cache, save)
        self.assertEqual(hits, 0)
        self.assertGreater(misses, 0)
        self.assertTrue(os.listdir(cache), "Mesa's cache, in the directory given")
        again = self.run_once(cart, cache, save)
        self.assertEqual(again, (misses, 0), "every shader found the second time")
        self.assertEqual(os.listdir(save), [])


class VirtualPointer:
    """A pointer for the sim's labwc, which has none of its own (headless):
    a zwlr_virtual_pointer_v1, plugged in until close()."""

    def __init__(self):
        d = os.environ["WAYLAND_DISPLAY"]
        self.conn = wayland._Conn(d if d.startswith("/") else os.path.join(os.environ["XDG_RUNTIME_DIR"], d))
        name, _ = wayland.globals_of(self.conn)["zwlr_virtual_pointer_manager_v1"]
        iface = "zwlr_virtual_pointer_manager_v1"
        self.conn.send(wayland._message(2, 0, struct.pack("<I", name) + wayland._string(iface) + struct.pack("<II", 1, 4)))
        self.conn.send(wayland._message(4, 0, struct.pack("<II", 0, 5)))  # create_virtual_pointer(no seat, 5)

    def move(self, x, y):
        """To x, y of 1920x1080, whatever the output's size."""
        t = int(time.monotonic() * 1000) & 0xFFFFFFFF
        self.conn.send(wayland._message(5, 1, struct.pack("<IIIII", t, x, y, 1920, 1080)) + wayland._message(5, 4))

    def close(self):
        self.conn.close()


def red_pixels():
    """Pure red pixels on the screen (grim, as PPM)."""
    ppm = subprocess.run(["grim", "-t", "ppm", "-"], capture_output=True, check=True).stdout
    m = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\s", ppm)  # one whitespace byte, then the pixels
    w, h, px = int(m.group(1)), int(m.group(2)), ppm[m.end():]
    return sum(1 for i in range(0, w * h * 3, 3) if px[i] == 255 and px[i + 1] == 0 and px[i + 2] == 0)


@unittest.skipUnless(jail_works() and os.path.isfile(TOPLEVEL) and shutil.which("wlrctl")
                     and os.environ.get("WAYLAND_DISPLAY"),
                     "needs the jail (as Walls does), the toplevel cart (make -C console/runner toplevel), wlrctl "
                     "and the sim's labwc (. sim/start-labwc.sh)")
class Toplevel(unittest.TestCase):
    """A window made as GLFW makes one (Defold's, many a port's: its
    libwayland-client dlopen()ed RTLD_LOCAL, no app id), in the jail under
    labwc. The shim gives it the console's app id, which labwc's rules,
    the supervisor's focus and close, and the bench find the game's window
    by, and so does one that sets its own; WaylandRequests checks only that
    the routing it relies on is there. A close by that app id ends it, as
    Close game does a game without a SIGTERM handler. And no pointer shows
    over it, though it sets a cursor of its own as GLFW does."""

    def run_cart(self, *args):
        cart, save = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, cart)
        self.addCleanup(shutil.rmtree, save)
        os.makedirs(os.path.join(cart, "bin"))
        shutil.copy(TOPLEVEL, os.path.join(cart, "bin", "toplevel"))
        with open(os.path.join(cart, "manifest.json"), "w") as f:
            json.dump({**GAME, "name": "Toplevel", "exec": ["bin/toplevel", *args]}, f)
        p = subprocess.Popen([sys.executable, "-m", "runner.tests.harness", cart, "--save-dir", save], cwd=CONSOLE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            mapped, end = "", time.monotonic() + 20
            while not mapped.startswith("toplevel: mapped") and time.monotonic() < end:
                if select.select([p.stdout], [], [], 0.5)[0]:
                    mapped = p.stdout.readline()
                    if not mapped:
                        break
            listed = subprocess.run(["wlrctl", "toplevel", "list"], capture_output=True, text=True).stdout
            close = subprocess.run(["wlrctl", "toplevel", "close", "app_id:couchmix-game"], capture_output=True)
            if close.returncode != 0:
                p.terminate()  # no window of that app id to close
            out, err = p.communicate(timeout=10)
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate()
        self.assertTrue(mapped.startswith("toplevel: mapped"), (mapped, err))
        return listed.splitlines(), close.returncode, p.returncode, out

    def test_a_window_with_no_app_id_gets_the_consoles(self):
        listed, close_rc, rc, out = self.run_cart()
        self.assertIn("couchmix-game: Toplevel", listed)
        self.assertEqual((close_rc, rc), (0, 0), out)
        self.assertIn("toplevel: closed", out)

    def test_a_window_with_its_own_app_id_gets_the_consoles(self):
        listed, close_rc, rc, out = self.run_cart("its-own")
        self.assertIn("couchmix-game: Toplevel", listed)
        self.assertNotIn("its-own: Toplevel", listed)
        self.assertEqual((close_rc, rc), (0, 0), out)

    def cursor_shown(self, jailed):
        """The cart fullscreen with --cursor, in the jail or not; the
        pointer moved over it; once it has set its cursor (a 16x16 red
        square), the red on the screen."""
        if jailed:
            cart, save = tempfile.mkdtemp(), tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, cart)
            self.addCleanup(shutil.rmtree, save)
            os.makedirs(os.path.join(cart, "bin"))
            shutil.copy(TOPLEVEL, os.path.join(cart, "bin", "toplevel"))
            with open(os.path.join(cart, "manifest.json"), "w") as f:
                json.dump({**GAME, "name": "Toplevel", "exec": ["bin/toplevel", "--cursor"]}, f)
            cmd = [sys.executable, "-m", "runner.tests.harness", cart, "--save-dir", save]
        else:
            cmd = [TOPLEVEL, "--cursor"]
        # Plugged in and moved first: a seat that has never had a pointer
        # refuses get_pointer, and labwc draws no cursor until it moves.
        pointer = VirtualPointer()
        pointer.move(900, 500)
        # Unbuffered: a line select() has seen arrive is read whole, and the
        # next isn't left in a buffer select() can't see.
        p = subprocess.Popen(cmd, cwd=CONSOLE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        seen = []
        said = lambda what: any(x.startswith(what) for x in seen)  # noqa: E731
        try:
            end = time.monotonic() + 20
            while time.monotonic() < end and not (said("toplevel: mapped") and said("toplevel: cursor set")):
                if said("toplevel: mapped"):
                    pointer.move(960, 540)  # over the window it mapped: it has the pointer
                if select.select([p.stdout], [], [], 0.5)[0]:
                    line = p.stdout.readline()
                    if not line:
                        break
                    seen.append(line.decode())
            self.assertTrue(said("toplevel: cursor set"), seen)
            pointer.move(950, 530)
            time.sleep(0.5)
            return red_pixels()
        finally:
            pointer.close()
            p.terminate()
            try:
                p.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.communicate()

    @unittest.skipUnless(shutil.which("grim"), "needs grim")
    def test_no_cursor_over_its_window(self):
        self.assertEqual(self.cursor_shown(jailed=False), 16 * 16, "out of the jail, its cursor shows")
        self.assertEqual(self.cursor_shown(jailed=True), 0, "in it, none")


def output_now():
    """The sim's output: (name, "WxH", scale), from wlr-randr."""
    (h,) = [h for h in json.loads(subprocess.run(["wlr-randr", "--json"], capture_output=True, check=True,
                                                 text=True).stdout) if h["enabled"]]
    m = next(m for m in h["modes"] if m["current"])
    return h["name"], f"{m['width']}x{m['height']}", h["scale"]


@unittest.skipUnless(jail_works() and os.path.isfile(TOPLEVEL) and os.path.isfile(DENSITY)
                     and shutil.which("wlr-randr") and os.environ.get("WAYLAND_DISPLAY"),
                     "needs the jail (as Walls does), the toplevel and density carts (make -C console/runner "
                     "toplevel density), wlr-randr and the sim's labwc (. sim/start-labwc.sh)")
class Density(unittest.TestCase):
    """A 4K output, which couchmix-system puts at scale 2, is a 1920x1080
    screen to a game in the jail: a window made as GLFW makes one is told
    of an output of 1920x1080 at scale 1 and maps at 1920x1080, and so is
    one that takes the output's events through a dispatcher, as winit
    does (wayland-rs's system backend); an SDL2 game that asks for a
    high-density window draws 1920x1080 pixels. Out of the jail the first
    two are told of 3840x2160 at scale 2. A cart that says native_scale is
    told the output as it is, and the SDL2 game draws 3840x2160. At 1080p
    and 720p, scale 1, every game is told the output as it is, as
    before."""

    @classmethod
    def setUpClass(cls):
        cls.name, cls.was_size, cls.was_scale = output_now()

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["wlr-randr", "--output", cls.name, "--custom-mode", f"{cls.was_size}@60Hz",
                        "--scale", f"{cls.was_scale:g}"], check=True)

    def output(self, size, scale):
        subprocess.run(["wlr-randr", "--output", self.name, "--custom-mode", f"{size}@60Hz", "--scale", str(scale)],
                       check=True)
        self.assertEqual(output_now()[1:], (size, scale))

    def run_cart(self, program, until, *args, native=False, jailed=True):
        """The program's lines until one starting with until, run in the
        jail as a cart (fullscreen, as the supervisor runs games) or not;
        then it's told to quit."""
        if jailed:
            cart, save = tempfile.mkdtemp(), tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, cart)
            self.addCleanup(shutil.rmtree, save)
            os.makedirs(os.path.join(cart, "bin"))
            shutil.copy(program, os.path.join(cart, "bin", "game"))
            m = {**GAME, "name": "Density", "exec": ["bin/game", *args]}
            if native:
                m["native_scale"] = True
            with open(os.path.join(cart, "manifest.json"), "w") as f:
                json.dump(m, f)
            cmd = [sys.executable, "-m", "runner.tests.harness", cart, "--save-dir", save, "--fullscreen"]
        else:
            cmd = [program, *args]
        p = subprocess.Popen(cmd, cwd=CONSOLE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        lines = []
        try:
            end = time.monotonic() + 20
            while time.monotonic() < end and not any(x.startswith(until) for x in lines):
                if select.select([p.stdout], [], [], 0.5)[0]:
                    line = p.stdout.readline()
                    if not line:
                        break
                    lines.append(line.strip())
            p.terminate()
            p.communicate(timeout=10)
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate()
        return lines

    def told(self, *, native=False, jailed=True, dispatcher=False):
        """(the output the toplevel cart is told of, the size it maps at),
        its events taken by a listener or a dispatcher."""
        how = "--fullscreen-dispatcher" if dispatcher else "--fullscreen"
        lines = self.run_cart(TOPLEVEL, "toplevel: mapped", how, native=native, jailed=jailed)
        out = [x.removeprefix("toplevel: output ") for x in lines if x.startswith("toplevel: output")]
        mapped = [x.removeprefix("toplevel: mapped ") for x in lines if x.startswith("toplevel: mapped")]
        self.assertTrue(out and mapped, lines)
        return out[0], mapped[0]

    def drawn(self, *, native=False):
        """What the SDL2 game with a high-density window says."""
        lines = self.run_cart(DENSITY, "density:", native=native)
        said = [x.removeprefix("density: ") for x in lines if x.startswith("density:")]
        self.assertTrue(said, lines)
        return said[0]

    def test_4k_is_a_1080p_screen(self):
        self.output("3840x2160", 2)
        self.assertEqual(self.told(jailed=False), ("3840x2160 scale 2", "1920x1080"), "out of the jail: the truth")
        self.assertEqual(self.told(jailed=False, dispatcher=True), ("3840x2160 scale 2", "1920x1080"))
        self.assertEqual(self.told(), ("1920x1080 scale 1", "1920x1080"))
        self.assertEqual(self.told(dispatcher=True), ("1920x1080 scale 1", "1920x1080"))
        self.assertEqual(self.drawn(), "window 1920x1080 pixels 1920x1080")

    def test_a_cart_that_says_native_scale_is_told_the_truth(self):
        self.output("3840x2160", 2)
        self.assertEqual(self.told(native=True), ("3840x2160 scale 2", "1920x1080"))
        self.assertEqual(self.told(native=True, dispatcher=True), ("3840x2160 scale 2", "1920x1080"))
        self.assertEqual(self.drawn(native=True), "window 1920x1080 pixels 3840x2160")

    def test_1080p_and_720p_as_they_are(self):
        for size in ("1920x1080", "1280x720"):
            with self.subTest(size=size):
                self.output(size, 1)
                self.assertEqual(self.told(), (f"{size} scale 1", size))
                self.assertEqual(self.told(dispatcher=True), (f"{size} scale 1", size))
                self.assertEqual(self.drawn(), f"window {size} pixels {size}")


if __name__ == "__main__":
    unittest.main()
