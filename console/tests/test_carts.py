"""Carts (couchmix-1): a game's own aarch64 program, from any engine
(docs/DEVELOPING.md, "The cart"). The manifest's rules, the validator's ELF
checks, the packer, extraction, the jail's command line, and the
test carts in carts/out.

The programs here are built by test_library_kit.elf(): an aarch64 ELF as
far as the checks read one, never run. Running a native cart needs an
aarch64 console or the sim (console/sim)."""

import hashlib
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

from test_library_kit import (CARTS, EM_X86_64, NATIVE_MANIFEST, elf, native_cart,  # noqa: E402
                              static_program, write, write_cart, x86_program)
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
        self.assertEqual(manifest.Manifest({k: v for k, v in NATIVE_MANIFEST.items() if k != "runtime"}).runtime,
                         manifest.NATIVE)
        self.assertEqual((m.runtime, m.exec, m.env, m.program), (manifest.NATIVE, ["bin/game"], {}, "bin/game"))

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

    def check(self, data, manifest_obj=NATIVE_MANIFEST, **kw):
        path = os.path.join(self.tmp.name, "game.cmx")
        write_cart(path, data, manifest=manifest_obj)
        return validate.validate(path, **kw)

    def test_a_native_cart(self):
        res = self.check(native_cart(files=[("lib/libengine.so.1", elf()), ("assets/level.dat", b"x" * 100)]))
        self.assertTrue(res["ok"], res)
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
                ("no program", native_cart(program=False, files=[("assets/a.txt", b"hi")]), "bad_exec"),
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

    def test_a_cart_may_have_files_anywhere(self):
        res = self.check(native_cart(files=[("data/x.bin", b"x"), ("README.txt", b"hi")]))
        self.assertTrue(res["ok"], res)

    def test_extract_keeps_the_program_executable(self):
        path = os.path.join(self.tmp.name, "game.cmx")
        write_cart(path, native_cart(files=[("bin/helper", elf(), stat.S_IFREG | 0o755),
                                            ("assets/a.dat", b"a", stat.S_IFREG | 0o755 & ~0o111)]))
        self.assertTrue(validate.validate(path)["ok"])
        dest = os.path.join(self.tmp.name, "root")
        validate.extract(path, dest)
        mode = lambda rel: stat.S_IMODE(os.stat(os.path.join(dest, rel)).st_mode)  # noqa: E731
        self.assertEqual((mode("bin/game"), mode("bin/helper"), mode("assets/a.dat")),
                         (0o755, 0o755, 0o644))
        self.assertFalse(os.path.exists(os.path.join(dest, "manifest.json")))


class TestCarts(unittest.TestCase):
    """The native test carts (carts/Makefile, built in the sim), as the
    library sees them."""

    def test_every_test_cart_validates(self):
        names = sorted(n for n in os.listdir(CARTS) if n.endswith(".cmx"))
        self.assertIn("probe.cmx", names)
        for name in names:
            with self.subTest(name):
                res = validate.validate(os.path.join(CARTS, name))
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

    def test_local_packs_ship_beside_the_cart(self):
        # The file can be anything, including an ELF the base validator would refuse.
        payload = x86_program()
        rel = "lib/optional.so"
        write(os.path.join(self.src, rel), payload)
        item = {"id": "one", "url": rel, "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
        obj = {**NATIVE_MANIFEST, "packs": {"items": [item, {**item, "id": "two", "url": "elsewhere.pck"}]}}
        write(os.path.join(self.src, "manifest.json"), json.dumps(obj).encode())
        out = os.path.join(self.tmp.name, "dist", "game.cmx")
        pack.pack(self.src, out)
        with zipfile.ZipFile(out) as z:
            self.assertNotIn(rel, z.namelist())
        output_pack = os.path.join(os.path.dirname(out), rel)
        with open(output_pack, "rb") as f:
            self.assertEqual(f.read(), payload)
        with open(out + ".json") as f:
            self.assertEqual(json.load(f)["packs"], obj["packs"])
        pack.pack(self.src, out)
        write(output_pack, b"unrelated")
        with self.assertRaises(manifest.Refused):
            pack.pack(self.src, out)
        with open(output_pack, "rb") as f:
            self.assertEqual(f.read(), b"unrelated")

    def test_pack_then_extract(self):
        out = os.path.join(self.tmp.name, "game.cmx")
        m = pack.pack(self.src, out)
        self.assertEqual(m.exec, ["bin/game"])
        with zipfile.ZipFile(out) as z:
            modes = {i.filename: stat.S_IMODE(i.external_attr >> 16) for i in z.infolist()}
        self.assertEqual(modes, {"bin/game": 0o755, "data.bin": 0o644, "lib/libengine.so": 0o644})
        sidecar = out + ".json"
        self.assertTrue(os.path.isfile(sidecar))
        with open(sidecar) as f:
            sc = json.load(f)
        self.assertEqual(sc["cart"]["url"], "game.cmx")
        self.assertEqual(sc["cart"]["size"], os.path.getsize(out))
        self.assertEqual(len(sc["cart"]["sha256"]), 64)
        self.assertTrue(validate.validate(out)["ok"])
        root = os.path.join(self.tmp.name, "root")
        validate.extract(out, root)
        self.assertEqual(run.read_manifest(root, manifest_path=sidecar).exec, ["bin/game"])
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(root, "bin", "game")).st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(root, "data.bin")).st_mode), 0o644)

    def test_pack_refuses_what_the_validator_would(self):
        write(os.path.join(self.src, "bin", "game"), x86_program())
        with self.assertRaises(manifest.Refused) as cm:
            pack.pack(self.src, os.path.join(self.tmp.name, "game.cmx"))
        self.assertEqual(cm.exception.reason, "bad_elf")

    def test_check_program(self):
        info = jail.check_program(self.src, man())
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

    def jail(self, m, **kw):
        return jail.Jail(self.root, self.save, m, dri=[], shim="/opt/shim.so", environ={}, **kw)

    def test_the_command_is_the_carts_own(self):
        j = self.jail(man(exec=["bin/game", "--level", "1"]))
        a = j.argv(10, 11, 12, 13)
        self.assertEqual(a[a.index("--") + 1:], ["/app/bin/game", "--level", "1"])
        self.assertIn(f"--ro-bind {self.root} /app", " ".join(a))
        self.assertIn("--unshare-net", a)

    def test_environment(self):
        env = self.jail(man(env={"GAME_DATA": "/app/assets"})).env()
        self.assertEqual(env["LD_LIBRARY_PATH"], "/app/lib")
        self.assertEqual(env["GAME_DATA"], "/app/assets")
        self.assertEqual(env["HOME"], "/save")
        self.assertEqual(env["LD_PRELOAD"], jail.JAIL_SHIM)

    def test_build_passes_its_fds(self):
        j = self.jail(man())
        try:
            j.build()
        except RuntimeError:  # no seccomp in this interpreter
            self.skipTest("needs python3-seccomp")
        try:
            self.assertEqual(len(j.fds), 4)  # seccomp, passwd, group, info
        finally:
            j.release()


if __name__ == "__main__":
    unittest.main()
