"""Native (couchmix-1) carts: a game's own aarch64 program, from any
engine, in the same jail as a Godot cart (docs/DEVELOPING.md, "Native
carts"). The manifest's rules, the validator's ELF checks, the packer, the
runner's unpack, the jail's command line, and the test carts in carts/out.

The programs here are built by test_library_kit.elf(): an aarch64 ELF as
far as the checks read one, never run. Running a native cart needs an
aarch64 console or the sim (console/sim), where test_library_supervisor
plays the carts in carts/out for real."""

import json
import os
import stat
import struct
import sys
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from test_library_kit import (CARTS, DEFAULT_MANIFEST, EM_X86_64, NATIVE_MANIFEST, cart, elf,  # noqa: E402
                              native_cart, static_program, write, x86_program)
from library import validate  # noqa: E402
from runner import jail, manifest, pack, run  # noqa: E402


def man(**over):
    return manifest.Manifest({**NATIVE_MANIFEST, **over})


def refused(obj):
    with unittest.TestCase().assertRaises(manifest.Refused) as cm:
        manifest.Manifest(obj)
    return cm.exception.reason


def unaligned_program():
    """An ELF whose PT_LOAD is aligned for 4 KiB pages only: what a linker
    without -z max-page-size=16384 makes on some toolchains."""
    data = bytearray(elf())
    phoff = struct.unpack_from("<Q", data, 32)[0]
    for i in range(struct.unpack_from("<H", data, 56)[0]):
        off = phoff + i * 56
        if struct.unpack_from("<I", data, off)[0] == 1:  # PT_LOAD
            struct.pack_into("<Q", data, off + 48, 0x1000)
            struct.pack_into("<Q", data, off + 16, 0x11000)  # p_vaddr - p_offset no longer 16 KiB aligned
    return bytes(data)


class Manifest(unittest.TestCase):
    def test_the_default_runtime_is_native(self):
        m = man()
        self.assertEqual((m.runtime, m.is_native), (manifest.NATIVE, True))
        self.assertEqual((m.exec, m.env, m.program), (["bin/game"], {}, "bin/game"))
        self.assertIsNone(m.renderer)

    def test_exec_and_env(self):
        m = man(exec=["bin/game", "--fullscreen"], env={"GAME_DATA": "/app/assets"})
        self.assertEqual(m.host_exec(), ["/app/bin/game", "--fullscreen"])
        self.assertEqual(m.env, {"GAME_DATA": "/app/assets"})

    def test_exec_refused(self):
        for exe in (None, [], "bin/game", ["/bin/sh"], ["../game"], ["bin/./game"], [1],
                    ["bin/game"] * (manifest.MAX_ARGS + 1), ["bin/game", "x" * (manifest.MAX_ARG_LEN + 1)]):
            with self.subTest(exe=exe):
                self.assertEqual(refused({**NATIVE_MANIFEST, "exec": exe}), "bad_exec")

    def test_env_the_console_owns_is_refused(self):
        for key in ("LD_PRELOAD", "LD_LIBRARY_PATH", "COUCHMIX_SAVE_DIR", "XDG_RUNTIME_DIR", "WAYLAND_DISPLAY",
                    "HOME", "PATH", "SDL_VIDEODRIVER", "PULSE_SERVER", "MESA_SHADER_CACHE_DIR", "1X", "A-B", ""):
            with self.subTest(key=key):
                self.assertEqual(refused({**NATIVE_MANIFEST, "env": {key: "x"}}), "bad_env")
        self.assertEqual(refused({**NATIVE_MANIFEST, "env": {"OK": 1}}), "bad_env")
        self.assertEqual(refused({**NATIVE_MANIFEST, "env": []}), "bad_env")

    def test_godot_fields_are_refused(self):
        for key, value in (("adapter", "godot-4"), ("payload", "payload/game.pck"), ("renderer", "mobile")):
            with self.subTest(key=key):
                self.assertEqual(refused({**NATIVE_MANIFEST, key: value}), "manifest_damaged")

    def test_a_godot_cart_still_cant_bring_a_program(self):
        self.assertEqual(refused({**DEFAULT_MANIFEST, "exec": ["bin/game"]}), "bad_exec")
        self.assertEqual(refused({**DEFAULT_MANIFEST, "env": {"A": "b"}}), "bad_env")

    def test_no_cart_names_the_network(self):
        net = {"endpoints": [{"host": "example.com", "port": 443, "proto": "tcp"}]}
        for obj in (NATIVE_MANIFEST, DEFAULT_MANIFEST):
            with self.subTest(runtime=obj.get("runtime", manifest.NATIVE)):
                self.assertEqual(refused({**obj, "net": net}), "manifest_damaged")
        man(net={"endpoints": []})

    def test_another_runtime_is_refused(self):
        self.assertEqual(refused({**NATIVE_MANIFEST, "runtime": "couchmix-2"}), "runtime_unsupported")
        self.assertEqual(refused({**NATIVE_MANIFEST, "runtime": 1}), "manifest_damaged")

    def test_check_files(self):
        m = man()
        self.assertEqual(m.check_files([("manifest.json", 10), ("bin/game", 100), ("assets/a.png", 5)]), 115)
        with self.assertRaises(manifest.Refused) as cm:
            m.check_files([("manifest.json", 10)])
        self.assertEqual(cm.exception.reason, "bad_exec")
        with self.assertRaises(manifest.Refused) as cm:
            m.check_files([("bin/game", 0)])
        self.assertEqual(cm.exception.reason, "bad_exec")


class Validator(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def check(self, data, **kw):
        path = os.path.join(self.tmp.name, "game.cmx")
        write(path, data)
        return validate.validate(path, **kw)

    def test_a_native_cart(self):
        res = self.check(native_cart(files=[("lib/libengine.so.1", elf()), ("assets/level.dat", b"x" * 100)]))
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["runtime"], manifest.NATIVE)
        prog = res["program"]
        self.assertEqual((prog["exec"], prog["path"], prog["interp"]), (["bin/game"], "bin/game", manifest.INTERP))
        self.assertEqual(prog["needed"], ["libSDL2-2.0.so.0", "libc.so.6"])

    def test_refusals(self):
        for name, data, reason in (
                ("x86", native_cart(program=x86_program()), "bad_elf"),
                ("static", native_cart(program=static_program()), "static_binary"),
                ("not an ELF", native_cart(program=b"#!/bin/sh\necho hi\n"), "bad_elf"),
                ("another loader", native_cart(program=elf(interp="/lib/ld-musl-aarch64.so.1")), "bad_elf"),
                ("4 KiB pages", native_cart(program=unaligned_program()), "bad_elf"),
                ("no program", native_cart(program=False), "bad_exec"),
                ("an x86 library", native_cart(files=[("lib/libfoo.so", elf(machine=EM_X86_64, interp=None))]),
                 "bad_elf"),
                ("a symlink", native_cart(files=[("lib/link.so", b"libfoo.so", stat.S_IFLNK | 0o777)]), "bad_tree"),
        ):
            with self.subTest(name):
                res = self.check(data)
                self.assertFalse(res["ok"], res)
                self.assertEqual(res["reason"], reason, res)

    def test_a_program_over_its_cap(self):
        res = self.check(native_cart(), caps={"program_bytes": 64})
        self.assertEqual(res["reason"], "file_too_large", res)
        self.assertIn("the program", res["detail"])

    def test_a_native_cart_may_have_files_anywhere(self):
        # A Godot cart is its payload/; a native cart's tree is its own.
        res = self.check(native_cart(files=[("data/x.bin", b"x"), ("README.txt", b"hi")]))
        self.assertTrue(res["ok"], res)
        res = self.check(cart(files=[("data/x.bin", b"x")]))
        self.assertEqual(res["reason"], "bad_tree", res)

    def test_extract_keeps_the_program_executable(self):
        path = os.path.join(self.tmp.name, "game.cmx")
        write(path, native_cart(files=[("bin/helper", elf(), stat.S_IFREG | 0o755),
                                       ("assets/a.dat", b"a", stat.S_IFREG | 0o755 & ~0o111)]))
        self.assertTrue(validate.validate(path)["ok"])
        dest = os.path.join(self.tmp.name, "root")
        validate.extract(path, dest)
        mode = lambda rel: stat.S_IMODE(os.stat(os.path.join(dest, rel)).st_mode)  # noqa: E731
        self.assertEqual((mode("bin/game"), mode("bin/helper"), mode("assets/a.dat"), mode("manifest.json")),
                         (0o755, 0o755, 0o644, 0o644))

    def test_a_godot_cart_extracts_without_exec_bits(self):
        path = os.path.join(self.tmp.name, "game.cmx")
        write(path, cart())  # its pack is 0755 in the zip
        dest = os.path.join(self.tmp.name, "root")
        validate.extract(path, dest)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(dest, "payload/game.pck")).st_mode), 0o644)


class TestCarts(unittest.TestCase):
    """The native test carts (carts/Makefile, built in the sim), as the
    library sees them."""

    def test_every_test_cart_validates(self):
        names = sorted(n for n in os.listdir(CARTS) if n.endswith(".cmx"))
        self.assertIn("probe.cmx", names)
        for name in names:
            with self.subTest(name):
                res = validate.validate(os.path.join(CARTS, name))
                if name == "static.cmx":
                    self.assertEqual(res["reason"], "static_binary", res)
                else:
                    self.assertTrue(res["ok"], res)
                    self.assertEqual(res["program"]["machine"], manifest.EM_AARCH64)


class Tree(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = os.path.join(self.tmp.name, "src")
        os.makedirs(os.path.join(self.src, "bin"))
        os.makedirs(os.path.join(self.src, "lib"))
        write(os.path.join(self.src, "manifest.json"), json.dumps(NATIVE_MANIFEST).encode())
        write(os.path.join(self.src, "bin", "game"), elf())
        os.chmod(os.path.join(self.src, "bin", "game"), 0o755)
        write(os.path.join(self.src, "lib", "libengine.so"), elf(interp=None))
        write(os.path.join(self.src, "data.bin"), b"data")

    def test_pack_then_unpack(self):
        out = os.path.join(self.tmp.name, "game.cmx")
        m = pack.pack(self.src, out)
        self.assertTrue(m.is_native)
        with zipfile.ZipFile(out) as z:
            modes = {i.filename: stat.S_IMODE(i.external_attr >> 16) for i in z.infolist()}
        self.assertEqual(modes, {"bin/game": 0o755, "data.bin": 0o644, "lib/libengine.so": 0o644,
                                 "manifest.json": 0o644})
        self.assertTrue(validate.validate(out)["ok"])
        root = os.path.join(self.tmp.name, "root")
        os.makedirs(root)
        self.assertTrue(run.unpack(out, root).is_native)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(root, "bin", "game")).st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(root, "data.bin")).st_mode), 0o644)

    def test_pack_refuses_what_the_validator_would(self):
        write(os.path.join(self.src, "bin", "game"), x86_program())
        with self.assertRaises(manifest.Refused) as cm:
            pack.pack(self.src, os.path.join(self.tmp.name, "game.cmx"))
        self.assertEqual(cm.exception.reason, "bad_elf")
        # ... unless told to leave the program be (a cart built for tests).
        pack.pack(self.src, os.path.join(self.tmp.name, "game.cmx"), check_program=False)

    def test_check_program(self):
        info = jail.check_program(self.src, man(), runtimes_dir=self.tmp.name)  # no runtime needed
        self.assertEqual((info["runtime"], info["interp"]), (manifest.NATIVE, manifest.INTERP))
        write(os.path.join(self.src, "lib", "libengine.so"), elf(machine=EM_X86_64, interp=None))
        with self.assertRaises(manifest.Refused) as cm:
            jail.check_program(self.src, man())
        self.assertEqual(cm.exception.reason, "bad_elf")

    def test_check_program_refuses_a_symlinked_program(self):
        os.replace(os.path.join(self.src, "bin", "game"), os.path.join(self.src, "real"))
        os.symlink("../real", os.path.join(self.src, "bin", "game"))
        with self.assertRaises(manifest.Refused) as cm:
            jail.check_program(self.src, man())
        self.assertIn(cm.exception.reason, ("bad_exec", "bad_tree"))


class Jail(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "root")
        os.makedirs(self.root)
        self.save = os.path.join(self.tmp.name, "save")
        os.makedirs(self.save)
        self.runtimes = os.path.join(self.tmp.name, "runtimes")
        os.makedirs(self.runtimes)

    def jail(self, m, **kw):
        return jail.Jail(self.root, self.save, m, dri=[], shim="/opt/shim.so", runtimes_dir=self.runtimes,
                         environ={"COUCHMIX_RENDERER": "mobile"}, **kw)

    def test_the_command_is_the_carts_own(self):
        j = self.jail(man(exec=["bin/game", "--level", "1"]))
        a = j.argv(10, 11, 12, 13)
        self.assertEqual(a[a.index("--") + 1:], ["/app/bin/game", "--level", "1"])
        self.assertIsNone(j.renderer)
        joined = " ".join(a)
        self.assertNotIn("godot4-template", joined)
        self.assertNotIn(manifest.JAIL_RUNTIMES, joined)
        self.assertNotIn(jail.JAIL_GODOT_OVERRIDE, joined)
        self.assertIn(f"--ro-bind {self.root} /app", joined)
        self.assertIn("--unshare-net", a)

    def test_the_runtimes_are_hidden_from_a_native_cart(self):
        a = self.jail(man()).argv(10, 11, 12, 13)
        if os.path.isdir(manifest.RUNTIMES_DIR):
            self.assertIn(f"--tmpfs {manifest.RUNTIMES_DIR}", " ".join(a))
        else:
            self.assertNotIn(manifest.RUNTIMES_DIR, " ".join(a))

    def test_environment(self):
        env = self.jail(man(env={"GAME_DATA": "/app/assets"})).env()
        self.assertEqual(env["LD_LIBRARY_PATH"], "/app/lib")
        self.assertEqual(env["GAME_DATA"], "/app/assets")
        self.assertEqual(env["HOME"], "/save")
        self.assertEqual(env["LD_PRELOAD"], jail.JAIL_SHIM)
        self.assertNotIn("XDG_DATA_HOME", env)

    def test_build_passes_no_godot_override(self):
        j = self.jail(man())
        try:
            j.build()
        except RuntimeError:  # no seccomp in this interpreter
            self.skipTest("needs python3-seccomp")
        try:
            self.assertIsNone(j.godot_override_fd)
            self.assertEqual(len(j.fds), 4)  # seccomp, passwd, group, info
        finally:
            j.release()


if __name__ == "__main__":
    unittest.main()
