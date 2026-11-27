"""Godot adapter, fixed launch arguments and read-only runtime tests."""

import json
import subprocess
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

CONSOLE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, CONSOLE)
from library import validate  # noqa: E402
from runner import jail, manifest, pack  # noqa: E402


class BuiltinRuntimeJailWallsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-rt-test-")
        self.runtimes = os.path.join(self.tmp, "runtimes")
        os.makedirs(self.runtimes)
        adapter = os.path.join(self.runtimes, manifest.RUNTIME)
        open(adapter, "wb").close()
        os.chmod(adapter, 0o755)
        self.root = os.path.join(self.tmp, "root")
        os.makedirs(os.path.join(self.root, "payload"))
        self.save = os.path.join(self.tmp, "save")
        os.makedirs(self.save)
        self.shim = os.path.join(self.tmp, "shim.so")
        open(self.shim, "wb").close()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_check_program_accepts_valid_payload_and_refuses_symlinks(self):
        pck = os.path.join(self.root, "payload", "demo.pck")
        with open(pck, "wb") as f:
            f.write(b"\x00" * 1024)
        man = manifest.Manifest({
            "couchmix": 1,
            "runtime": "couchmix-godot",
            "adapter": "godot-4",
            "payload": "payload/demo.pck",
        })
        info = jail.check_program(self.root, man, runtimes_dir=self.runtimes)
        self.assertEqual(info["adapter"], "godot-4")
        self.assertEqual(info["bytes"], 1024)

        # Symlink anywhere in payload/ must be refused
        os.symlink("/etc/passwd", os.path.join(self.root, "payload", "leak.txt"))
        with self.assertRaises(manifest.Refused) as ctx:
            jail.check_program(self.root, man, runtimes_dir=self.runtimes)
        self.assertEqual(ctx.exception.reason, "bad_tree")

    def test_check_program_refuses_missing_runtime_binary(self):
        pck = os.path.join(self.root, "payload", "demo.pck")
        with open(pck, "wb") as f:
            f.write(b"GDPC")
        man = manifest.Manifest({
            "couchmix": 1,
            "runtime": "couchmix-godot",
            "adapter": "godot-4",
            "payload": "payload/demo.pck",
        })
        empty_dir = os.path.join(self.tmp, "empty-rt")
        os.makedirs(empty_dir)
        with self.assertRaises(manifest.Refused) as ctx:
            jail.check_program(self.root, man, runtimes_dir=empty_dir)
        self.assertEqual(ctx.exception.reason, "runtime_unsupported")

    def test_jail_argv_mounts_console_engine_and_pack_read_only(self):
        pck_path = os.path.join(self.root, "payload", "game.pck")
        with open(pck_path, "wb") as f:
            f.write(b"PK\x03\x04dummy")
        man = manifest.Manifest({
            "couchmix": 1,
            "runtime": "couchmix-godot",
            "adapter": "godot-4",
            "payload": "payload/game.pck",
        })
        j = jail.Jail(self.root, self.save, man, shim=self.shim, runtimes_dir=self.runtimes, dri=[],
                      environ={"COUCHMIX_RENDERER": "mobile"})
        argv = j.argv(10, 11, 12, 13)
        # Must ro-bind runtimes dir and exec fixed adapter binary
        pairs = [(argv[i + 1], argv[i + 2]) for i in range(len(argv) - 2) if argv[i] == "--ro-bind"]
        self.assertIn((os.path.join(self.runtimes, manifest.RUNTIME), man.host_exec()[0]), pairs)
        self.assertIn((os.path.join(self.runtimes, "bin/godot4-template"), "/run/couchmix/game/game"), pairs)
        self.assertIn("--symlink /app/payload/game.pck /run/couchmix/game/game.pck", " ".join(argv))
        sep = argv.index("--")
        self.assertEqual(argv[sep + 1:], [f"{manifest.JAIL_RUNTIMES}/couchmix-godot", "--adapter", "godot-4",
                                          "/app/payload/game.pck", "--renderer", "mobile"])
        env = j.env()
        self.assertEqual(env["XDG_DATA_HOME"], "/save")
        self.assertNotIn("LD_LIBRARY_PATH", env)

    def test_native_cart_refused(self):
        with self.assertRaises(manifest.Refused) as caught:
            manifest.Manifest({"couchmix": 1, "runtime": "couchmix-1", "exec": ["bin/game"]})
        self.assertEqual(caught.exception.reason, "runtime_unsupported")

    def test_validator_handles_builtin_runtime_cmx_and_rejects_injected_libs(self):
        cmx = os.path.join(self.tmp, "homebrew.cmx")
        with zipfile.ZipFile(cmx, "w") as z:
            z.writestr("manifest.json", json.dumps({
                "couchmix": 1,
                "name": "Godot Jam",
                "runtime": "couchmix-godot",
                "adapter": "godot-4",
                "payload": "payload/jam.pck",
            }))
            z.writestr("payload/jam.pck", b"\x00" * 2048)
        res = validate.validate(cmx)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["runtime"], "couchmix-godot")
        self.assertEqual(res["meta"]["adapter"], "godot-4")
        self.assertEqual(res["program"]["path"], "payload/jam.pck")

        # Built-in runtime .cmx with lib/libSDL2-2.0.so.0 must be rejected (no DSO hijacking)
        evil_cmx = os.path.join(self.tmp, "evil-lib.cmx")
        with zipfile.ZipFile(evil_cmx, "w") as z:
            z.writestr("manifest.json", json.dumps({
                "couchmix": 1,
                "name": "Evil Jam",
                "runtime": "couchmix-godot",
                "adapter": "godot-4",
                "payload": "payload/jam.pck",
            }))
            z.writestr("payload/jam.pck", b"\x00" * 2048)
            z.writestr("lib/libSDL2-2.0.so.0", b"\x7fELF" + b"\0" * 64)
        bad = validate.validate(evil_cmx)
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["reason"], "bad_tree")

    def test_pack_check_supports_builtin_runtime_dir(self):
        cart_dir = os.path.join(self.tmp, "pack-godot")
        os.makedirs(os.path.join(cart_dir, "payload"))
        with open(os.path.join(cart_dir, "manifest.json"), "w") as f:
            json.dump({
                "couchmix": 1,
                "name": "Pack Godot",
                "runtime": "couchmix-godot",
                "adapter": "godot-4",
                "payload": "payload/game.pck",
            }, f)
        with open(os.path.join(cart_dir, "payload", "game.pck"), "wb") as f:
            f.write(b"\x00" * 512)
        m, _entries = pack.check(cart_dir)
        self.assertEqual(m.runtime, "couchmix-godot")

        # Stray lib/ file in built-in runtime cart must be rejected by pack.check too
        os.makedirs(os.path.join(cart_dir, "lib"))
        with open(os.path.join(cart_dir, "lib", "libSDL2-2.0.so.0"), "wb") as f:
            f.write(b"\x7fELF" + b"\0" * 64)
        with self.assertRaises(manifest.Refused) as ctx:
            pack.check(cart_dir)
        self.assertEqual(ctx.exception.reason, "bad_tree")

    def test_couchmix_godot_arg_validation_wayland_flags_and_dotdot_filename(self):
        payload = os.path.join(self.root, "payload")
        binary = os.path.join(self.tmp, "couchmix-godot")
        subprocess.run(["cc", "-Wall", "-Werror", f'-DCOUCHMIX_PAYLOAD_ROOT="{payload}"',
                        '-DCOUCHMIX_GODOT4_BIN="/bin/echo"',
                        os.path.join(CONSOLE, "runner", "runtimes", "couchmix_godot.c"), "-o", binary], check=True)
        bad_invocations = [
            (),
            (f"{payload}/game.pck",),
            ("--adapter", "godot-4"),
            ("--wrong", "godot-4", f"{payload}/game.pck"),
            ("--adapter", "godot-3", f"{payload}/game.pck"),
            ("--adapter", "godot-2", f"{payload}/game.pck"),
            ("--adapter", "godot-5", f"{payload}/game.pck"),
            ("--adapter", "godot-4", f"{payload}/../etc/passwd.pck"),
            ("--adapter", "godot-4", f"{payload}/./game.pck"),
            ("--adapter", "godot-4", f"{payload}//game.pck"),
            ("--adapter", "godot-4", f"{payload}/"),
            ("--adapter", "godot-4", "/tmp/game.pck"),
            ("--adapter", "godot-4", f"{payload}/game.exe"),
            ("--adapter", "godot-4", f"{payload}/sub\\game.pck"),
            ("--adapter", "godot-4", f"{payload}/game.pck", "--extra"),
            ("--adapter", "godot-4", f"{payload}/game.pck", "--renderer"),
            ("--adapter", "godot-4", f"{payload}/game.pck", "--renderer", "vulkan"),
            ("--adapter", "godot-4", f"{payload}/game.pck", "--renderer", "gl_compatibility"),
            ("--adapter", "godot-4", f"{payload}/game.pck", "--renderer", ""),
            ("--adapter", "godot-4", f"{payload}/game.pck", "--extra", "mobile"),
            ("--adapter", "godot-4", f"{payload}/game.pck", "--renderer", "mobile", "--fullscreen"),
            ("--renderer", "mobile", "--adapter", "godot-4", f"{payload}/game.pck"),
        ]
        for args in bad_invocations:
            with self.subTest(args=args):
                res = subprocess.run([binary, *args], capture_output=True, text=True)
                self.assertEqual(res.returncode, 2, res.stderr)

        # Accepts legitimate filename containing '..' substring (not a '..' path segment)
        # and passes --display-driver wayland, the renderer's flags (without
        # --renderer, compatibility's) and --fullscreen.
        pck_path = os.path.join(payload, "foo..bar.pck")
        with open(pck_path, "wb") as f:
            f.write(b"GDPC")
        for extra, method, driver in (((), "gl_compatibility", "opengl3_es"),
                                      (("--renderer", "compatibility"), "gl_compatibility", "opengl3_es"),
                                      (("--renderer", "mobile"), "mobile", "vulkan"),
                                      (("--renderer", "forward_plus"), "forward_plus", "vulkan")):
            with self.subTest(extra=extra):
                res = subprocess.run([binary, "--adapter", "godot-4", pck_path, *extra], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(res.stdout.strip().split(), [
                    "--display-driver", "wayland", "--rendering-method", method, "--rendering-driver", driver,
                    "--fullscreen"])


if __name__ == "__main__":
    unittest.main()
