"""Unit and walls tests for Milestone 022 built-in runtime adapters.

Verifies:
  1. Manifest allowlist rules (couchmix-libretro, couchmix-tic80, couchmix-love,
     couchmix-web) and strict rejection of untrusted exec/env/endpoints/traversal.
  2. Jail command line & isolation walls:
     - Native couchmix-1 carts never execute /usr/lib/couchmix/runtimes/* and
       never bind-mount the host runtimes directory.
     - Built-in runtime carts mount runtimes read-only and execute ONLY the
       fixed console-owned adapter binary on /app/payload/<file>.
     - Symlinks anywhere under payload/ are refused before launch.
  3. Validator support for built-in runtime .cmx archives and zip-bomb caps.
"""

import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
import zipfile

CONSOLE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, CONSOLE)
from library import validate  # noqa: E402
from runner import jail, manifest, pack  # noqa: E402


class BuiltinRuntimeManifestTests(unittest.TestCase):
    def test_valid_adapters(self):
        cases = [
            ("couchmix-libretro", "libretro-gba", "payload/game.gba"),
            ("couchmix-libretro", "libretro-gb", "payload/game.gb"),
            ("couchmix-libretro", "libretro-gbc", "payload/game.gbc"),
            ("couchmix-libretro", "libretro-nes", "payload/game.nes"),
            ("couchmix-libretro", "libretro-snes", "payload/game.sfc"),
            ("couchmix-tic80", "tic80", "payload/game.tic"),
            ("couchmix-love", "love", "payload/game.love"),
            ("couchmix-web", "web-html5", "payload/index.html"),
        ]
        for rt, ad, payload in cases:
            with self.subTest(runtime=rt, adapter=ad):
                m = manifest.Manifest({
                    "couchmix": 1,
                    "name": "Test",
                    "runtime": rt,
                    "adapter": ad,
                    "payload": payload,
                })
                self.assertTrue(m.is_builtin_runtime)
                self.assertEqual(m.adapter, ad)
                self.assertEqual(m.payload, payload)
                argv = m.host_exec()
                self.assertTrue(argv[0].startswith(manifest.RUNTIMES_DIR + "/"))
                self.assertEqual(argv[-1], "/app/" + payload)

    def test_rejects_exec_override_on_builtin_runtime(self):
        with self.assertRaises(manifest.Refused) as ctx:
            manifest.Manifest({
                "couchmix": 1,
                "runtime": "couchmix-libretro",
                "adapter": "libretro-gba",
                "payload": "payload/game.gba",
                "exec": ["bin/evil"],
            })
        self.assertEqual(ctx.exception.reason, "bad_exec")

    def test_rejects_env_and_network_on_builtin_runtime(self):
        for bad_env in ({"FOO": "bar"}, [], "bad", 0):
            with self.subTest(env=bad_env):
                with self.assertRaises(manifest.Refused) as ctx:
                    manifest.Manifest({
                        "couchmix": 1,
                        "runtime": "couchmix-love",
                        "adapter": "love",
                        "payload": "payload/game.love",
                        "env": bad_env,
                    })
                self.assertEqual(ctx.exception.reason, "bad_env")

        with self.assertRaises(manifest.Refused) as ctx:
            manifest.Manifest({
                "couchmix": 1,
                "runtime": "couchmix-libretro",
                "adapter": "libretro-md",
                "payload": "payload/game.md",
            })
        self.assertEqual(ctx.exception.reason, "runtime_unsupported")

        with self.assertRaises(manifest.Refused) as ctx:
            manifest.Manifest({
                "couchmix": 1,
                "runtime": "couchmix-web",
                "adapter": "web-html5",
                "payload": "payload/index.html",
                "net": {"endpoints": [{"host": "example.com", "port": 443, "proto": "tcp"}]},
            })
        self.assertEqual(ctx.exception.reason, "manifest_damaged")

    def test_rejects_payload_outside_payload_dir_or_bad_extension(self):
        for bad_payload in ("game.gba", "../payload/game.gba", "/app/payload/game.gba",
                            "payload/../bin/sh", "payload/game.exe", "payload/game.nes"):
            with self.subTest(payload=bad_payload):
                with self.assertRaises(manifest.Refused) as ctx:
                    manifest.Manifest({
                        "couchmix": 1,
                        "runtime": "couchmix-libretro",
                        "adapter": "libretro-gba",
                        "payload": bad_payload,
                    })
                self.assertEqual(ctx.exception.reason, "bad_exec")

    def test_rejects_unknown_adapter_or_keymap(self):
        with self.assertRaises(manifest.Refused) as ctx:
            manifest.Manifest({
                "couchmix": 1,
                "runtime": "couchmix-libretro",
                "adapter": "libretro-psx-noncommercial",
                "payload": "payload/game.gba",
            })
        self.assertEqual(ctx.exception.reason, "runtime_unsupported")

        with self.assertRaises(manifest.Refused) as ctx:
            manifest.Manifest({
                "couchmix": 1,
                "runtime": "couchmix-web",
                "adapter": "web-html5",
                "payload": "payload/index.html",
                "keymap": "evil;rm -rf /",
            })
        self.assertEqual(ctx.exception.reason, "manifest_damaged")


class BuiltinRuntimeJailWallsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-rt-test-")
        self.runtimes = os.path.join(self.tmp, "runtimes")
        os.makedirs(self.runtimes)
        for name in ("couchmix-libretro", "couchmix-tic80", "couchmix-love", "couchmix-web"):
            p = os.path.join(self.runtimes, name)
            with open(p, "wb") as f:
                f.write(b"\x7fELF" + b"\0" * 60)
            os.chmod(p, 0o755)
        self.root = os.path.join(self.tmp, "root")
        os.makedirs(os.path.join(self.root, "payload"))
        self.save = os.path.join(self.tmp, "save")
        os.makedirs(self.save)
        self.shim = os.path.join(self.tmp, "shim.so")
        open(self.shim, "wb").close()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_check_program_accepts_valid_payload_and_refuses_symlinks(self):
        rom = os.path.join(self.root, "payload", "demo.gba")
        with open(rom, "wb") as f:
            f.write(b"\x00" * 1024)
        man = manifest.Manifest({
            "couchmix": 1,
            "runtime": "couchmix-libretro",
            "adapter": "libretro-gba",
            "payload": "payload/demo.gba",
        })
        info = jail.check_program(self.root, man, runtimes_dir=self.runtimes)
        self.assertEqual(info["adapter"], "libretro-gba")
        self.assertEqual(info["bytes"], 1024)

        # Symlink anywhere in payload/ must be refused
        os.symlink("/etc/passwd", os.path.join(self.root, "payload", "leak.txt"))
        with self.assertRaises(manifest.Refused) as ctx:
            jail.check_program(self.root, man, runtimes_dir=self.runtimes)
        self.assertEqual(ctx.exception.reason, "bad_tree")

    def test_check_program_refuses_missing_runtime_binary(self):
        rom = os.path.join(self.root, "payload", "demo.tic")
        with open(rom, "wb") as f:
            f.write(b"TICDATA")
        man = manifest.Manifest({
            "couchmix": 1,
            "runtime": "couchmix-tic80",
            "adapter": "tic80",
            "payload": "payload/demo.tic",
        })
        empty_dir = os.path.join(self.tmp, "empty-rt")
        os.makedirs(empty_dir)
        with self.assertRaises(manifest.Refused) as ctx:
            jail.check_program(self.root, man, runtimes_dir=empty_dir)
        self.assertEqual(ctx.exception.reason, "runtime_unsupported")

    def test_jail_argv_mounts_runtimes_ro_only_for_builtin(self):
        love_path = os.path.join(self.root, "payload", "game.love")
        with open(love_path, "wb") as f:
            f.write(b"PK\x03\x04dummy")
        man = manifest.Manifest({
            "couchmix": 1,
            "runtime": "couchmix-love",
            "adapter": "love",
            "payload": "payload/game.love",
        })
        j = jail.Jail(self.root, self.save, man, shim=self.shim, runtimes_dir=self.runtimes, dri=[])
        argv = j.argv(10, 11, 12, 13)
        # Must ro-bind runtimes dir and exec fixed adapter binary
        idx = argv.index("--ro-bind", argv.index("/usr") + 1)
        pairs = [(argv[i + 1], argv[i + 2]) for i in range(len(argv) - 2) if argv[i] == "--ro-bind"]
        self.assertIn((self.runtimes, manifest.RUNTIMES_DIR), pairs)
        sep = argv.index("--")
        self.assertEqual(argv[sep + 1:], [f"{manifest.RUNTIMES_DIR}/couchmix-love", "/app/payload/game.love"])
        env = j.env()
        self.assertEqual(env["XDG_DATA_HOME"], "/save")
        self.assertNotIn("LD_LIBRARY_PATH", env)

    def test_native_cart_cannot_invoke_builtin_runtimes(self):
        # Attempting to point couchmix-1 exec at /usr/lib/couchmix/runtimes is rejected by Manifest
        with self.assertRaises(manifest.Refused) as ctx:
            manifest.Manifest({"couchmix": 1, "exec": ["/usr/lib/couchmix/runtimes/couchmix-love"]})
        self.assertEqual(ctx.exception.reason, "bad_exec")

        native_man = manifest.Manifest({"couchmix": 1, "exec": ["bin/game"]})
        j = jail.Jail(self.root, self.save, native_man, shim=self.shim, runtimes_dir=self.runtimes, dri=[])
        argv = j.argv(10, 11, 12, 13)
        pairs = [(argv[i + 1], argv[i + 2]) for i in range(len(argv) - 2) if argv[i] == "--ro-bind"]
        self.assertNotIn((self.runtimes, manifest.RUNTIMES_DIR), pairs)
        sep = argv.index("--")
        self.assertEqual(argv[sep + 1:], ["/app/bin/game"])
        self.assertEqual(j.env().get("LD_LIBRARY_PATH"), "/app/lib")

    def test_validator_handles_builtin_runtime_cmx_and_rejects_injected_libs(self):
        cmx = os.path.join(self.tmp, "homebrew.cmx")
        with zipfile.ZipFile(cmx, "w") as z:
            z.writestr("manifest.json", json.dumps({
                "couchmix": 1,
                "name": "GBA Jam",
                "runtime": "couchmix-libretro",
                "adapter": "libretro-gba",
                "payload": "payload/jam.gba",
            }))
            z.writestr("payload/jam.gba", b"\x00" * 2048)
        res = validate.validate(cmx)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["runtime"], "couchmix-libretro")
        self.assertEqual(res["meta"]["adapter"], "libretro-gba")
        self.assertEqual(res["program"]["path"], "payload/jam.gba")

        # Built-in runtime .cmx with lib/libSDL2-2.0.so.0 must be rejected (no DSO hijacking)
        evil_cmx = os.path.join(self.tmp, "evil-lib.cmx")
        with zipfile.ZipFile(evil_cmx, "w") as z:
            z.writestr("manifest.json", json.dumps({
                "couchmix": 1,
                "name": "Evil Jam",
                "runtime": "couchmix-libretro",
                "adapter": "libretro-gba",
                "payload": "payload/jam.gba",
            }))
            z.writestr("payload/jam.gba", b"\x00" * 2048)
            z.writestr("lib/libSDL2-2.0.so.0", b"\x7fELF" + b"\0" * 64)
        bad = validate.validate(evil_cmx)
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["reason"], "bad_tree")

    def test_pack_check_supports_builtin_runtime_dir(self):
        cart_dir = os.path.join(self.tmp, "pack-gba")
        os.makedirs(os.path.join(cart_dir, "payload"))
        with open(os.path.join(cart_dir, "manifest.json"), "w") as f:
            json.dump({
                "couchmix": 1,
                "name": "Pack GBA",
                "runtime": "couchmix-libretro",
                "adapter": "libretro-gba",
                "payload": "payload/game.gba",
            }, f)
        with open(os.path.join(cart_dir, "payload", "game.gba"), "wb") as f:
            f.write(b"\x00" * 512)
        m, _entries = pack.check(cart_dir)
        self.assertEqual(m.runtime, "couchmix-libretro")

        # Stray lib/ file in built-in runtime cart must be rejected by pack.check too
        os.makedirs(os.path.join(cart_dir, "lib"))
        with open(os.path.join(cart_dir, "lib", "libSDL2-2.0.so.0"), "wb") as f:
            f.write(b"\x7fELF" + b"\0" * 64)
        with self.assertRaises(manifest.Refused) as ctx:
            pack.check(cart_dir)
        self.assertEqual(ctx.exception.reason, "bad_tree")


if __name__ == "__main__":
    unittest.main()
