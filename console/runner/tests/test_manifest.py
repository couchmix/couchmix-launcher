"""The platform-independent directory contract shared by the console and developer CLI."""

import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from runner import architecture, manifest


def elf(machine=manifest.EM_AARCH64, interp=True, needed=("libSDL2-2.0.so.0",), elf_type=3,
        align=0x10000, vaddr_skew=0):
    """A minimal ELF64: a PT_LOAD covering the file, PT_INTERP, PT_DYNAMIC
    with DT_NEEDED entries and their string table."""
    strtab = b"\0" + b"".join(n.encode() + b"\0" for n in needed)
    loader = interp if isinstance(interp, str) else manifest.INTERP
    interp_s = loader.encode() + b"\0"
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


def info_of(b):
    return manifest.elf_info(lambda off, n: b[off:off + n], len(b), arch="arm64")


class Manifest(unittest.TestCase):
    def ok(self, **kw):
        obj = {"exec": ["bin/game"]}
        obj.update(kw)
        return manifest.Manifest(obj)

    def refused(self, reason, obj):
        with self.assertRaises(manifest.Refused) as c:
            manifest.Manifest(obj)
        self.assertEqual(c.exception.reason, reason, c.exception.detail)

    def test_exec(self):
        for bad in ([], ["/bin/sh"], ["../x"], ["a//b"], ["./a"], ["a/"], [1], "bin/game", ["x"] * 33, [r"C:\game"], [r"bin\game"], ["C:game"],
                    ["bin/game", "\ud800"], ["bin/game", "x" * (manifest.MAX_ARG_LEN + 1)]):
            self.refused("bad_exec", {"exec": bad})

    def test_html_entry(self):
        for bad in (None, [], 42, "", "main.js", "file:///index.html", "/app/game.html",
                    "../game.html", "sub/../game.html", "sub//game.html", "x\x00.html", r"folder\game.html"):
            with self.subTest(bad=bad):
                self.refused("bad_exec", {"entry": bad})
        self.refused("bad_exec", {"entry": "index.html", "exec": ["bin/game"]})
        for env in ({}, {"NODE_OPTIONS": "--require /app/script.js"}):
            self.refused("bad_env", {"entry": "index.html", "env": env})

    def test_env(self):
        self.assertEqual(self.ok(env={"GAME_DATA": "/app/assets"}).env, {"GAME_DATA": "/app/assets"})
        for k in ("LD_PRELOAD", "COUCHMIX_HEARTBEAT_FD", "COUCHMIX_VRAM_BUDGET", "HOME", "PATH",
                  "SDL_VIDEODRIVER", "XDG_RUNTIME_DIR", "WAYLAND_DISPLAY", "MESA_SHADER_CACHE_DIR",
                  "MESA_SHADER_CACHE_MAX_SIZE", "MESA_DISK_CACHE_MULTI_FILE", "MESA_GLSL_CACHE_DISABLE",
                  "1X", "A-B", ""):
            self.refused("bad_env", {"exec": ["bin/game"], "env": {k: "x"}})
        self.refused("bad_env", {"exec": ["bin/game"], "env": {"A": 1}})

    def test_native_scale(self):
        self.assertFalse(self.ok().native_scale)
        self.assertTrue(self.ok(native_scale=True).native_scale)
        self.refused("manifest_damaged", {"exec": ["bin/game"], "native_scale": 1})
        self.refused("manifest_damaged", {"exec": ["bin/game"], "native_scale": "yes"})

    def test_legacy_save_limits_are_ignored(self):
        for value in (0, 64 << 20, 257 << 20):
            self.ok(save={"max_bytes": value})

    def test_loads(self):
        self.assertEqual(manifest.loads(b'{"a": 1}'), {"a": 1})
        for bad in (b"[]", b"{", b'{"a": 1, "a": 2}', b'{"x": NaN}', b"\xff", b" " * (65 * 1024)):
            with self.assertRaises(manifest.Refused):
                manifest.loads(bad)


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
        self.refused("bad_elf", elf()[:80])

    def test_absent_and_malformed_elf_interpreters(self):
        self.assertIsNone(info_of(elf(interp=False, needed=()))["interp"])
        self.refused("bad_elf", elf(interp="x" * 300))
        self.refused("bad_elf", elf(interp="/lib/broken\0name"))
        self.refused("bad_elf", elf(interp=False, align=4096))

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


class DirectoryGame(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "Blocks"
        self.root.mkdir()
        self.metadata = self.root / "couchmix.json"

    def file(self, rel, data, mode=0o644):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(mode)
        return path

    def configure(self, **obj):
        self.metadata.write_text(json.dumps(obj), encoding="utf-8")

    def test_zero_configuration_and_covers(self):
        self.file("bin/blocks", elf(), 0o755)
        self.file("README", b"Blocks\n")
        self.file("lib/libengine.so.1", elf(interp=False), 0o755)
        self.file("assets/tools/utility", elf(), 0o755)
        game = manifest.load_tree(self.root, arch="arm64")
        self.assertEqual((game.name, game.description, game.players), ("Blocks", "", 1))
        self.assertEqual((game.exec, game.host_exec()), (["bin/blocks"], ["/app/bin/blocks"]))
        self.assertEqual((game.env, game.hardware), ({}, None))
        self.assertFalse(game.static_elf)
        self.assertEqual((game.internet, game.native_scale, game.cover), (False, False, None))
        self.assertEqual(manifest.load_tree(self.root, arch="arm64", title="Repo name").name, "Repo name")
        for cover in ("cover.jpeg", "cover.jpg", "cover.png"):
            self.file(cover, b"cover")
            self.assertEqual(manifest.load_tree(self.root, arch="arm64").cover, cover)

    def test_web_entry_is_portable_and_resolves_inside_the_jail(self):
        self.file("index.html", b"<script src='main.js'></script>")
        self.file("assets/module.wasm", b"\x00asm")
        for arch in (None, "arm64", "amd64", "web", "auto"):
            with self.subTest(arch=arch):
                game = manifest.load_tree(self.root, arch=arch)
                self.assertEqual((game.arch, game.entry, game.program), ("web", "index.html", "index.html"))
                self.assertEqual((game.exec, game.candidates, game.env), ([], (), {}))
                self.assertEqual(game.host_exec(), ["/runtime/couchmix-web", "/app/index.html"])
        self.file("demo/Intro page.html", b"")
        self.file("cover.jpg", b"")
        self.configure(entry="demo/Intro page.html", title="Test", players=3, internet=True,
                       hardware={"tier": "light"}, native_scale=True)
        game = manifest.load_tree(self.root)
        self.assertEqual(game.host_exec(), ["/runtime/couchmix-web", "/app/demo/Intro page.html"])
        self.assertEqual((game.name, game.cover, game.players, game.hardware), ("Test", "cover.jpg", 3, {"tier": "light"}))
        self.assertTrue(game.internet and game.native_scale)
        self.configure(entry="demo/missing.html")
        with self.assertRaisesRegex(manifest.Refused, "missing"):
            manifest.load_tree(self.root)

    def test_web_and_native_entry_conflicts(self):
        self.file("index.html", b"")
        program = self.file("bin/game", elf(), 0o755)
        for arch in ("auto", "web", "amd64", "arm64"):
            with self.assertRaisesRegex(manifest.Refused, "exec.*entry") as c:
                manifest.load_tree(self.root, arch=arch)
            self.assertFalse(c.exception.candidates)
        self.configure(exec=["bin/game"])
        native = manifest.load_tree(self.root, arch="auto")
        self.assertIsNone(native.entry)
        self.assertEqual(native.arch, "arm64")
        with self.assertRaisesRegex(manifest.Refused, "web game"):
            manifest.load_tree(self.root, arch="web")
        self.configure(entry="index.html")
        with self.assertRaisesRegex(manifest.Refused, "ELF"):
            manifest.load_tree(self.root)
        program.unlink()
        self.file("assets/hidden.dat", elf(interp=False))
        with self.assertRaisesRegex(manifest.Refused, "ELF.*assets/hidden.dat"):
            manifest.load_tree(self.root)

    @unittest.skipIf(os.name == "nt", "creating Windows symlinks requires a host privilege")
    def test_web_entry_never_follows_a_link(self):
        self.file("page.html", b"")
        alias = self.root / "index.html"
        alias.symlink_to("page.html")
        for selection in (None, {"index.html": alias}):
            with self.assertRaisesRegex(manifest.Refused, "link"):
                manifest.load_tree(self.root, source_files=selection)

    def test_explicit_program_anywhere_and_launch_options(self):
        self.file("scripts/go", b"#!/usr/bin/env python3\n", 0o755)
        hardware = {"graphics": {"gles": "3.1"}, "memory_mb": 512, "tier": "light"}
        argv = ["scripts/go", "--level", "two words"]
        self.configure(title="A Game", description="Local multiplayer", players=4, exec=argv,
                       env={"MODE": "ranked"}, hardware=hardware, internet=True, native_scale=True,
                       save={"max_bytes": 1024})
        game = manifest.load_tree(self.root, arch="arm64", title="Repo fallback")
        self.assertEqual((game.name, game.description, game.players), ("A Game", "Local multiplayer", 4))
        self.assertEqual((game.exec, game.host_exec()), (argv, ["/app/scripts/go", "--level", "two words"]))
        self.assertEqual((game.env, game.hardware), ({"MODE": "ranked"}, hardware))
        self.assertTrue(game.internet and game.native_scale)
        self.assertFalse(game.static_elf)

    def test_static_program_detected_and_selected_explicitly(self):
        self.file("game", elf(interp=False, needed=(), elf_type=2), 0o755)
        game = manifest.load_tree(self.root, arch="arm64")
        self.assertEqual(game.program, "game")
        self.assertTrue(game.static_elf)
        self.configure(exec=["game", "--play"])
        game = manifest.load_tree(self.root, arch="arm64")
        self.assertEqual(game.host_exec(), ["/app/game", "--play"])
        self.assertTrue(game.static_elf)

    def test_discovery_selects_only_compatible_executables(self):
        self.configure(title="Blocks 2")
        self.file("blocks", b"#!/bin/sh\n", 0o755)
        self.file("bin/other-platform", elf(machine=62), 0o755)
        self.file("bin/resource", b"data", 0o755)
        self.file("bin/libengine.so.1", elf(interp=False), 0o755)
        with self.assertRaisesRegex(manifest.Refused, "bin/other-platform.*another machine"):
            manifest.load_tree(self.root, arch="arm64")
        self.file("bin/helper", elf(), 0o755)
        with self.assertRaisesRegex(manifest.Refused, "multiple.*bin/helper.*blocks.*couchmix.json") as refused:
            manifest.load_tree(self.root, arch="arm64")
        self.assertEqual(refused.exception.candidates, ("bin/helper", "blocks"))
        picked = manifest.load_tree(self.root, arch="arm64", program="bin/helper")
        self.assertEqual((picked.program, picked.candidates, picked.explicit_exec),
                         ("bin/helper", ("bin/helper", "blocks"), False))
        with self.assertRaises(manifest.Refused) as bad_pick:
            manifest.load_tree(self.root, arch="arm64", program="bin/other-platform")
        self.assertEqual(bad_pick.exception.candidates, ("bin/helper", "blocks"))
        with self.assertRaisesRegex(manifest.Refused, "relative path"):
            manifest.load_tree(self.root, arch="arm64", program="../outside")
        self.configure(exec=["bin/helper"])
        explicit = manifest.load_tree(self.root, arch="arm64", program="blocks")
        self.assertEqual((explicit.program, explicit.candidates, explicit.explicit_exec), ("bin/helper", (), True))

    def test_metadata_and_bundled_libs_fail_before_offering_program_candidates(self):
        self.file("bin/play", elf(), 0o755)
        self.file("bin/editor", elf(), 0o755)
        self.file("lib/libbad.so.1", elf(machine=62))
        with self.assertRaisesRegex(manifest.Refused, "lib/libbad.so.1.*aarch64") as bad_lib:
            manifest.load_tree(self.root, arch="arm64")
        self.assertEqual(bad_lib.exception.candidates, ())
        (self.root / "lib/libbad.so.1").unlink()
        self.configure(title=123)
        with self.assertRaisesRegex(manifest.Refused, '"title"') as bad_meta:
            manifest.load_tree(self.root, arch="arm64")
        self.assertEqual(bad_meta.exception.candidates, ())

    def test_invalid_candidate_paths_are_filtered_and_candidate_count_is_capped(self):
        # An executable with a colon fails path_inside and must neither block
        # a valid sibling nor appear in offered candidates.
        self.file("bin/debug:legacy", b"#!/bin/sh\n", 0o755)
        with self.assertRaisesRegex(manifest.Refused, "relative path"):
            manifest.load_tree(self.root, arch="arm64")
        self.file("bin/play", elf(), 0o755)
        self.assertEqual(manifest.load_tree(self.root, arch="arm64").program, "bin/play")
        self.file("bin/editor", elf(), 0o755)
        with self.assertRaises(manifest.Refused) as multi:
            manifest.load_tree(self.root, arch="arm64")
        self.assertEqual(multi.exception.candidates, ("bin/editor", "bin/play"))
        (self.root / "bin/debug:legacy").unlink()

        for i in range(manifest.MAX_CANDIDATES + 1):
            self.file(f"bin/prog-{i:03d}", b"#!/bin/sh\n", 0o755)
        with self.assertRaisesRegex(manifest.Refused, "too many launch programs") as capped:
            manifest.load_tree(self.root, arch="arm64")
        self.assertEqual(capped.exception.candidates, ())

    def test_actionable_errors_for_missing_or_unsupported_program(self):
        with self.assertRaisesRegex(manifest.Refused, "aarch64.*bin/"):
            manifest.load_tree(self.root, arch="arm64")
        self.configure(exec=["missing"])
        with self.assertRaisesRegex(manifest.Refused, "missing"):
            manifest.load_tree(self.root, arch="arm64")
        self.metadata.unlink()
        for content, message in ((elf(machine=62), "aarch64"), (elf(align=4096), "16 KiB"),
                                 (elf(interp="/lib/ld-musl-aarch64.so.1"), "loader /lib/ld-musl"),
                                 (b"#!/bin/sh\r\n", "Unix-style")):
            with self.subTest(message=message):
                self.file("blocks", content, 0o755)
                with self.assertRaisesRegex(manifest.Refused, message):
                    manifest.load_tree(self.root, arch="arm64")
        self.configure(exec=["blocks"])
        self.file("blocks", b"ordinary data", 0o755)
        with self.assertRaisesRegex(manifest.Refused, "ELF.*#!"):
            manifest.load_tree(self.root, arch="arm64")

    def test_bundled_libraries_checked_for_both_script_and_elf_games(self):
        for game in (b"#!/bin/sh\n", elf()):
            self.file("bin/go", game, 0o755)
            for lib, message in ((elf(interp=False, align=4096), "16 KiB"), (elf(machine=62), "aarch64"),
                                 (b"\x7fELF", "ELF")):
                self.file("lib/engine/libblocks.so.1", lib)
                with self.assertRaisesRegex(manifest.Refused, "lib/engine/libblocks.so.1.*" + message):
                    manifest.load_tree(self.root, arch="arm64")
            self.file("lib/engine/libblocks.so.1", elf(interp=False))
            self.assertEqual(manifest.load_tree(self.root, arch="arm64").program, "bin/go")

    def test_file_modes(self):
        self.file("play", b"#!/bin/sh\n")
        self.configure(exec=["play"])
        if os.name == "nt":
            self.assertEqual(manifest.load_tree(self.root, arch="arm64").program, "play")
        else:
            with self.assertRaisesRegex(manifest.Refused, "chmod"):
                manifest.load_tree(self.root, arch="arm64")
            self.metadata.unlink()
            with self.assertRaisesRegex(manifest.Refused, "executable"):
                manifest.load_tree(self.root, arch="arm64")

    def test_amd64_uses_x86_loader_and_4k_pages(self):
        loader = architecture.PROFILES["amd64"].interp
        self.file("game", elf(machine=62, interp=loader, align=4096), 0o755)
        self.file("lib/libsound.so", elf(machine=62, interp=False, align=4096))
        self.assertEqual(manifest.load_tree(self.root, arch="amd64").arch, "amd64")
        self.assertEqual(manifest.load_tree(self.root, arch="auto").arch, "amd64")
        with patch.object(architecture.platform, "machine", return_value="aarch64"):
            with self.assertRaisesRegex(manifest.Refused, "another machine"):
                manifest.load_tree(self.root)
        for entry in (elf(machine=62, interp=loader, align=2048),
                      elf(machine=62, interp=loader, align=4096, vaddr_skew=512),
                      elf(machine=62, align=4096)):
            self.file("game", entry, 0o755)
            with self.assertRaises(manifest.Refused):
                manifest.load_tree(self.root, arch="amd64")

    def test_auto_requires_a_single_abi_for_entry_and_libraries(self):
        self.file("go", b"#!/bin/sh\n", 0o755)
        self.configure(exec=["go"])
        with patch.dict(os.environ, COUCHMIX_ARCH="aarch64"):
            self.assertEqual(manifest.load_tree(self.root, arch="auto").arch, "arm64")
            self.file("lib/engine.so", elf(machine=62, interp=False, align=4096))
            self.assertEqual(manifest.load_tree(self.root, arch="auto").arch, "amd64")
            self.file("lib/decode.so.1", elf(interp=False))
            with self.assertRaisesRegex(manifest.Refused, "another machine"):
                manifest.load_tree(self.root, arch="auto")
        self.file("go", elf(), 0o755)
        with self.assertRaisesRegex(manifest.Refused, "another machine"):
            manifest.load_tree(self.root, arch="auto")

    def test_script_wrapper_uses_companion_binary_even_when_host_differs(self):
        self.file("launch", b"#!/bin/sh\nexec /app/bin/game\n", 0o755)
        self.file("bin/game", elf(), 0o755)
        with patch.object(architecture.platform, "machine", return_value="x86_64"):
            self.configure(exec=["launch"])
            self.assertEqual(manifest.load_tree(self.root, arch="auto").arch, "arm64")
            self.metadata.unlink()
            game = manifest.load_tree(self.root, arch="auto", program="launch")
            self.assertEqual((game.arch, game.program), ("arm64", "launch"))

    def test_wrapped_foreign_and_misaligned_executable_refused_at_pack_time(self):
        script = self.file("launch", b"#!/bin/sh\nexec /app/bin/game\n", 0o755)
        helper = self.file("bin/game", elf(machine=62, interp=architecture.PROFILES["amd64"].interp), 0o755)
        sources = {"launch": script, "bin/game": helper}
        for explicit in (False, True):
            if explicit:
                self.configure(exec=["launch"])
                sources["couchmix.json"] = self.metadata
            helper.write_bytes(elf(machine=62, interp=architecture.PROFILES["amd64"].interp))
            with self.assertRaisesRegex(manifest.Refused, "bin/game.*another machine"):
                manifest.load_tree(self.root, arch="arm64", source_files=sources)
            with self.assertRaisesRegex(manifest.Refused, "bin/game.*another machine"):
                manifest.load_tree(self.root, arch="arm64")
            helper.write_bytes(elf(align=4096))
            with self.assertRaisesRegex(manifest.Refused, "bin/game.*16 KiB"):
                manifest.load_tree(self.root, arch="auto", source_files=sources)
            helper.write_bytes(b"\x7fELF12")
            with self.assertRaisesRegex(manifest.Refused, "bin/game.*ELF"):
                manifest.load_tree(self.root, arch="auto", source_files=sources)

    def test_wrappers_check_nested_elf_for_each_launch_path(self):
        self.file("launch", b"#!/bin/sh\nexec /app/usr/bin/game\n", 0o755)
        foreign = self.file("usr/bin/game", elf(machine=62, interp=architecture.PROFILES["amd64"].interp), 0o755)
        for selected in ({}, {"program": "launch"}):
            self.assertEqual(manifest.load_tree(self.root, arch="auto", **selected).arch, "amd64")
            with self.assertRaisesRegex(manifest.Refused, "usr/bin/game.*another machine"):
                manifest.load_tree(self.root, arch="arm64", **selected)
        self.file("bin/native", elf(), 0o755)
        with self.assertRaisesRegex(manifest.Refused, "usr/bin/game.*another machine"):
            manifest.load_tree(self.root, arch="arm64", program="launch")
        self.configure(exec=["launch"])
        with self.assertRaisesRegex(manifest.Refused, "usr/bin/game.*another machine"):
            manifest.load_tree(self.root, arch="arm64")
        foreign.chmod(0o644)
        self.assertEqual(manifest.load_tree(self.root, arch="arm64").arch, "arm64")

    def test_auto_with_mixed_discovery_needs_a_target(self):
        self.file("a", elf(), 0o755)
        self.file("b", elf(machine=62, interp=architecture.PROFILES["amd64"].interp), 0o755)
        with self.assertRaisesRegex(manifest.Refused, "multiple game architectures"):
            manifest.load_tree(self.root, arch="auto")
        self.assertEqual(manifest.load_tree(self.root, arch="amd64").program, "b")

    def test_bounded_metadata(self):
        self.file("play", b"#!/bin/sh\n", 0o755)
        self.metadata.write_bytes(b"{}".ljust(manifest.MANIFEST_MAX))
        self.assertEqual(manifest.load_tree(self.root, arch="arm64").program, "play")
        with self.metadata.open("ab") as stream:
            stream.write(b" ")
        with self.assertRaisesRegex(manifest.Refused, "64 KiB"):
            manifest.load_tree(self.root, arch="arm64")
        for obj in ({"internet": 1}, {"internet": None}, {"title": 7}, {"description": False},
                    {"players": 0}, {"players": True}, {"players": 9}, {"hardware": {"graphics": []}},
                    {"hardware": {"tier": "fast"}}, {"hardware": {"graphics": {"gl": 4}}}):
            self.configure(**obj)
            with self.subTest(obj=obj), self.assertRaises(manifest.Refused):
                manifest.load_tree(self.root, arch="arm64")

    @unittest.skipIf(os.name == "nt", "creating Windows symlinks requires a host privilege")
    def test_tree_only_contains_ordinary_files_and_directories(self):
        self.file("play", b"#!/bin/sh\n", 0o755)
        (self.root / "shortcut").symlink_to("play")
        with self.assertRaisesRegex(manifest.Refused, "shortcut.*link"):
            manifest.load_tree(self.root, arch="arm64")
        (self.root / "shortcut").unlink()
        os.mkfifo(self.metadata)
        with self.assertRaisesRegex(manifest.Refused, "couchmix.json.*regular file"):
            manifest.load_tree(self.root, arch="arm64")


class Architecture(unittest.TestCase):
    def test_web_is_an_archive_target_only(self):
        self.assertNotIn("web", architecture.PROFILES)
        with self.assertRaises(ValueError):
            architecture.normalize_arch("web")
        for suffix in ("-web.tar.gz", "-web.zip", "-HTML5.zip", "-html5.TAR.GZ"):
            self.assertEqual(architecture.asset_target("game" + suffix), "web")
            self.assertIsNone(architecture.asset_arch("game" + suffix))
        for name in (None, "game-webpage.zip", "web-game.zip", "game-web.exe", "game-web.zip.sig",
                     "game-macos-web.tar.gz", "game-windows-html5.zip", "game-linux-arm64-web.zip"):
            self.assertIsNone(architecture.asset_target(name))
        self.assertEqual(architecture.asset_target("game-web-linux-amd64.tar.gz"), "amd64")

    def test_platform_tokens_and_both_arches(self):
        for name, expected in (("linux-arm64", "arm64"), ("aarch64", "arm64"), ("arm64-linux", "arm64"),
                               ("linux-X64", "amd64"), ("x86_64", None), ("amd64-linux", "amd64"),
                               ("linux_arm64-x86_64", None), ("linux-amd64.arm64", None),
                               ("macos-linux-arm64", None), ("msvc-x86_64", None),
                               ("linux-arm64be", None), ("win64-amd64", None), ("x64", None)):
            with self.subTest(name=name):
                self.assertEqual(architecture.asset_arch("mygame-" + name + ".tar.gz"), expected)

    def test_image_profiles_match_release_abi(self):
        boards = Path(__file__).resolve().parents[3] / "image/boards"
        for path in boards.glob("*/device.json"):
            profile = json.loads(path.read_text())
            abi = architecture.PROFILES[profile["arch"]]
            self.assertEqual(profile["elf"], {"machine": abi.machine, "interp": abi.interp,
                                              "page_size_min": abi.page_size}, path)
