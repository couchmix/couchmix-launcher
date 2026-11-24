"""Unit & integration tests for Milestone 023 Wave 1 & Wave 2 built-in runtimes.

Covers:
  - Manifest parsing, adapter specs, badge labels, keymap presets, caps, and host_exec
  - detect_godot_pck_version() header parsing (Godot 3, Godot 4, malformed inputs)
  - Jail check_program(), argv(), and env() isolation (no host leaks, no symlinks, offline-only)
  - Compiled C runtime adapters (couchmix-godot, couchmix-ruffle, couchmix-portmaster,
    couchmix-libretro): zero-warning compilation, traversal/bad-arg refusal (exit 2),
    and missing engine/entrypoint handling (exit 127 / 1).
"""

import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
CONSOLE = os.path.dirname(TESTS_DIR)
RUNTIMES_SRC = os.path.join(CONSOLE, "runner", "runtimes")
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from runner import jail  # noqa: E402
from runner import manifest as mf  # noqa: E402


def _make_manifest(runtime, adapter, payload, **extra):
    obj = {
        "couchmix": 1,
        "name": "Test Game",
        "runtime": runtime,
        "adapter": adapter,
        "payload": payload,
    }
    obj.update(extra)
    return obj


class TestWave12Manifest(unittest.TestCase):
    def test_libretro_genesis_and_arcade_specs_and_manifests(self):
        rt, ad_gen = mf.adapter_spec("couchmix-libretro", "libretro-genesis")
        self.assertIsNotNone(rt)
        self.assertEqual(ad_gen["core"], "genesis_plus_gx_libretro.so")
        self.assertEqual(ad_gen["fallback_cores"], ("picodrive_libretro.so",))
        self.assertEqual(ad_gen["extensions"], (".md", ".gen", ".bin", ".smd"))
        self.assertEqual(mf.adapter_label("couchmix-libretro", "libretro-genesis"), "Genesis")

        _, ad_arc = mf.adapter_spec("couchmix-libretro", "libretro-arcade")
        self.assertEqual(ad_arc["core"], "fbneo_libretro.so")
        self.assertEqual(ad_arc["fallback_cores"], ())
        self.assertEqual(ad_arc["extensions"], (".zip", ".fba"))
        self.assertEqual(mf.adapter_label("couchmix-libretro", "libretro-arcade"), "Arcade")

        for ext in (".md", ".gen", ".bin", ".smd", ".MD"):
            m = mf.Manifest(_make_manifest("couchmix-libretro", "libretro-genesis", f"payload/sonic{ext}"))
            self.assertTrue(m.is_builtin_runtime)
            self.assertEqual(m.save_max, 16 * mf.MiB)
            self.assertEqual(
                m.host_exec("/usr/lib/couchmix/runtimes"),
                ["/usr/lib/couchmix/runtimes/couchmix-libretro", "--adapter", "libretro-genesis",
                 f"/app/payload/sonic{ext}"],
            )

        for ext in (".zip", ".fba"):
            m = mf.Manifest(_make_manifest("couchmix-libretro", "libretro-arcade", f"payload/shmups{ext}"))
            self.assertEqual(
                m.host_exec("/usr/lib/couchmix/runtimes"),
                ["/usr/lib/couchmix/runtimes/couchmix-libretro", "--adapter", "libretro-arcade",
                 f"/app/payload/shmups{ext}"],
            )

        with self.assertRaises(mf.Refused) as ctx:
            mf.Manifest(_make_manifest("couchmix-libretro", "libretro-arcade", "payload/game.md"))
        self.assertEqual(ctx.exception.reason, "bad_exec")

    def test_godot_manifest_caps_labels_and_host_exec(self):
        self.assertIn("couchmix-godot", mf.ALL_RUNTIMES)
        rt = mf.RUNTIME_ADAPTERS["couchmix-godot"]
        self.assertEqual(rt["max_payload_bytes"], 1024 * mf.MiB)
        self.assertEqual(rt["default_save_bytes"], 64 * mf.MiB)
        self.assertEqual(rt["env"], {"HOME": "/save", "XDG_DATA_HOME": "/save", "XDG_CONFIG_HOME": "/save"})
        self.assertEqual(mf.adapter_label("couchmix-godot", "godot-3"), "Godot 3")
        self.assertEqual(mf.adapter_label("couchmix-godot", "godot-4"), "Godot 4")
        self.assertEqual(mf.adapter_label("couchmix-godot"), "Godot")

        for ad in ("godot-3", "godot-4"):
            m = mf.Manifest(_make_manifest("couchmix-godot", ad, "payload/game.pck"))
            self.assertTrue(m.is_builtin_runtime)
            self.assertEqual(m.adapter, ad)
            self.assertEqual(m.save_max, 64 * mf.MiB)
            self.assertEqual(
                m.host_exec("/usr/lib/couchmix/runtimes"),
                ["/usr/lib/couchmix/runtimes/couchmix-godot", "--adapter", ad, "/app/payload/game.pck"],
            )

        # Rejects wrong extension, keymap, custom exec, env, and network endpoints
        with self.assertRaises(mf.Refused) as ctx:
            mf.Manifest(_make_manifest("couchmix-godot", "godot-4", "payload/game.exe"))
        self.assertEqual(ctx.exception.reason, "bad_exec")

        with self.assertRaises(mf.Refused) as ctx:
            mf.Manifest(_make_manifest("couchmix-godot", "godot-4", "payload/game.pck", keymap="arrows-zx"))
        self.assertEqual(ctx.exception.reason, "manifest_damaged")

        with self.assertRaises(mf.Refused) as ctx:
            mf.Manifest(_make_manifest("couchmix-godot", "godot-4", "payload/game.pck", exec=["bin/x"]))
        self.assertEqual(ctx.exception.reason, "bad_exec")

        with self.assertRaises(mf.Refused) as ctx:
            mf.Manifest(_make_manifest("couchmix-godot", "godot-4", "payload/game.pck", env={"FOO": "1"}))
        self.assertEqual(ctx.exception.reason, "bad_env")

        with self.assertRaises(mf.Refused) as ctx:
            mf.Manifest(_make_manifest(
                "couchmix-godot", "godot-4", "payload/game.pck",
                net={"endpoints": [{"host": "example.com", "port": 443, "proto": "tcp"}]},
            ))
        self.assertEqual(ctx.exception.reason, "manifest_damaged")

    def test_ruffle_manifest_keymap_and_host_exec(self):
        self.assertIn("couchmix-ruffle", mf.ALL_RUNTIMES)
        rt = mf.RUNTIME_ADAPTERS["couchmix-ruffle"]
        self.assertEqual(rt["max_payload_bytes"], 256 * mf.MiB)
        self.assertEqual(rt["default_save_bytes"], 64 * mf.MiB)
        self.assertEqual(rt["env"], {"XDG_DATA_HOME": "/save", "XDG_CONFIG_HOME": "/save"})
        self.assertEqual(mf.adapter_label("couchmix-ruffle", "ruffle-swf"), "Flash")
        self.assertEqual(mf.adapter_label("couchmix-ruffle"), "Flash")

        m_default = mf.Manifest(_make_manifest("couchmix-ruffle", "ruffle-swf", "payload/movie.swf"))
        self.assertIsNone(m_default.keymap)
        self.assertEqual(
            m_default.host_exec("/usr/lib/couchmix/runtimes"),
            ["/usr/lib/couchmix/runtimes/couchmix-ruffle", "--keymap", "none", "/app/payload/movie.swf"],
        )

        for preset in mf.WEB_KEYMAP_PRESETS:
            m = mf.Manifest(_make_manifest("couchmix-ruffle", "ruffle-swf", "payload/movie.swf", keymap=preset))
            self.assertEqual(m.keymap, preset)
            self.assertEqual(
                m.host_exec("/usr/lib/couchmix/runtimes"),
                ["/usr/lib/couchmix/runtimes/couchmix-ruffle", "--keymap", preset, "/app/payload/movie.swf"],
            )

        with self.assertRaises(mf.Refused) as ctx:
            mf.Manifest(_make_manifest("couchmix-ruffle", "ruffle-swf", "payload/movie.swf", keymap="bogus"))
        self.assertEqual(ctx.exception.reason, "manifest_damaged")

        with self.assertRaises(mf.Refused) as ctx:
            mf.Manifest(_make_manifest("couchmix-ruffle", "ruffle-swf", "payload/movie.html"))
        self.assertEqual(ctx.exception.reason, "bad_exec")

    def test_portmaster_manifest_and_host_exec(self):
        self.assertIn("couchmix-portmaster", mf.ALL_RUNTIMES)
        rt = mf.RUNTIME_ADAPTERS["couchmix-portmaster"]
        self.assertEqual(rt["max_payload_bytes"], 2048 * mf.MiB)
        self.assertEqual(rt["default_save_bytes"], 128 * mf.MiB)
        self.assertEqual(rt["env"], {"XDG_DATA_HOME": "/save", "XDG_CONFIG_HOME": "/save"})
        self.assertEqual(mf.adapter_label("couchmix-portmaster", "portmaster"), "PortMaster")
        self.assertEqual(mf.adapter_label("couchmix-portmaster"), "PortMaster")

        for payload in ("payload/game.sh", "payload/port.json", "payload/sub/launch.SH"):
            m = mf.Manifest(_make_manifest("couchmix-portmaster", "portmaster", payload))
            self.assertEqual(m.save_max, 128 * mf.MiB)
            self.assertEqual(
                m.host_exec("/usr/lib/couchmix/runtimes"),
                ["/usr/lib/couchmix/runtimes/couchmix-portmaster", f"/app/{payload}"],
            )

        with self.assertRaises(mf.Refused) as ctx:
            mf.Manifest(_make_manifest("couchmix-portmaster", "portmaster", "payload/../escape.sh"))
        self.assertEqual(ctx.exception.reason, "bad_exec")

        with self.assertRaises(mf.Refused) as ctx:
            mf.Manifest(_make_manifest("couchmix-portmaster", "portmaster", "payload/game.pck"))
        self.assertEqual(ctx.exception.reason, "bad_exec")

        with self.assertRaises(mf.Refused) as ctx:
            mf.Manifest(_make_manifest("couchmix-portmaster", "portmaster", "payload/game.sh", keymap="arrows-zx"))
        self.assertEqual(ctx.exception.reason, "manifest_damaged")


class TestDetectGodotPckVersion(unittest.TestCase):
    def test_godot4_and_godot3_headers(self):
        g4_v2 = struct.pack("<4s4I", b"GDPC", 2, 4, 3, 0) + b"\x00" * 16
        self.assertEqual(mf.detect_godot_pck_version(g4_v2), ("godot-4", (4, 3, 0)))

        g4_v3 = struct.pack("<4s4I", b"GDPC", 3, 4, 5, 1)
        self.assertEqual(mf.detect_godot_pck_version(g4_v3), ("godot-4", (4, 5, 1)))

        g3_v1 = struct.pack("<4s4I", b"GDPC", 1, 3, 5, 3)
        self.assertEqual(mf.detect_godot_pck_version(g3_v1), ("godot-3", (3, 5, 3)))

        # bytearray / memoryview accepted too
        self.assertEqual(mf.detect_godot_pck_version(bytearray(g4_v2)), ("godot-4", (4, 3, 0)))
        self.assertEqual(mf.detect_godot_pck_version(memoryview(g3_v1)), ("godot-3", (3, 5, 3)))

    def test_invalid_or_unsupported_pck_headers(self):
        self.assertEqual(mf.detect_godot_pck_version(b""), (None, None))
        self.assertEqual(mf.detect_godot_pck_version(b"GDPC" + b"\x00" * 12), (None, None))
        self.assertEqual(mf.detect_godot_pck_version(b"NOTP" + b"\x00" * 16), (None, None))
        self.assertEqual(mf.detect_godot_pck_version(struct.pack("<4s4I", b"GDPC", 1, 2, 1, 6)), (None, None))
        self.assertEqual(mf.detect_godot_pck_version(struct.pack("<4s4I", b"GDPC", 2, 5, 0, 0)), (None, None))
        self.assertEqual(mf.detect_godot_pck_version(struct.pack("<4s4I", b"GDPC", 999, 4, 2, 0)), (None, None))
        self.assertEqual(mf.detect_godot_pck_version(None), (None, None))
        self.assertEqual(mf.detect_godot_pck_version("GDPC" + "0" * 20), (None, None))


class TestWave12Jail(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-wave12-jail-")
        self.save_dir = os.path.join(self.tmp, "save")
        self.runtimes_dir = os.path.join(self.tmp, "runtimes")
        self.shim_path = os.path.join(self.tmp, "couchmix-shim.so")
        os.makedirs(self.save_dir)
        os.makedirs(self.runtimes_dir)
        with open(self.shim_path, "wb") as f:
            f.write(b"\x7fELF")
        for binary in (
            "couchmix-libretro",
            "couchmix-godot",
            "couchmix-ruffle",
            "couchmix-portmaster",
        ):
            p = os.path.join(self.runtimes_dir, binary)
            with open(p, "wb") as f:
                f.write(b"#!/bin/sh\n")
            os.chmod(p, 0o755)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_cart_tree(self, name, payload_rel, content=b"DATA"):
        root = os.path.join(self.tmp, name)
        full = os.path.join(root, *payload_rel.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(content)
        return root

    def test_check_program_argv_and_env_for_all_new_runtimes(self):
        cases = [
            ("couchmix-libretro", "libretro-genesis", "payload/game.md", {},
             ["/usr/lib/couchmix/runtimes/couchmix-libretro", "--adapter", "libretro-genesis", "/app/payload/game.md"]),
            ("couchmix-libretro", "libretro-arcade", "payload/game.zip", {},
             ["/usr/lib/couchmix/runtimes/couchmix-libretro", "--adapter", "libretro-arcade", "/app/payload/game.zip"]),
            ("couchmix-godot", "godot-3", "payload/g3.pck", {},
             ["/usr/lib/couchmix/runtimes/couchmix-godot", "--adapter", "godot-3", "/app/payload/g3.pck"]),
            ("couchmix-godot", "godot-4", "payload/g4.pck", {},
             ["/usr/lib/couchmix/runtimes/couchmix-godot", "--adapter", "godot-4", "/app/payload/g4.pck"]),
            ("couchmix-ruffle", "ruffle-swf", "payload/flash.swf", {"keymap": "wasd-space"},
             ["/usr/lib/couchmix/runtimes/couchmix-ruffle", "--keymap", "wasd-space", "/app/payload/flash.swf"]),
            ("couchmix-portmaster", "portmaster", "payload/port.sh", {},
             ["/usr/lib/couchmix/runtimes/couchmix-portmaster", "/app/payload/port.sh"]),
            ("couchmix-portmaster", "portmaster", "payload/port.json", {},
             ["/usr/lib/couchmix/runtimes/couchmix-portmaster", "/app/payload/port.json"]),
        ]
        dirty_host_env = {
            "HOME": "/home/secretuser",
            "AWS_SECRET_ACCESS_KEY": "super-secret",
            "SSH_AUTH_SOCK": "/tmp/ssh-agent.sock",
            "GITHUB_TOKEN": "ghp_leak",
            "SDL_GAMECONTROLLERCONFIG": "03000000,TestPad,a:b0,",
            "LANG": "en_US.UTF-8",
        }
        for idx, (rt, ad, payload, extra, expected_cmd) in enumerate(cases):
            with self.subTest(runtime=rt, adapter=ad, payload=payload):
                root = self._make_cart_tree(f"cart-{idx}", payload)
                man = mf.Manifest(_make_manifest(rt, ad, payload, **extra))
                info = jail.check_program(root, man, runtimes_dir=self.runtimes_dir)
                self.assertEqual(info["runtime"], rt)
                self.assertEqual(info["adapter"], ad)
                self.assertEqual(info["payload"], payload)

                j = jail.Jail(
                    root, self.save_dir, man,
                    environ=dirty_host_env,
                    input_dir="",
                    dri=[],
                    shim=self.shim_path,
                    runtimes_dir=self.runtimes_dir,
                    network=True,  # built-in runtimes must remain offline-only
                )
                self.assertFalse(j.network)
                env = j.env()
                self.assertEqual(env["HOME"], "/save")
                self.assertEqual(env["LD_PRELOAD"], jail.JAIL_SHIM)
                self.assertNotIn("LD_LIBRARY_PATH", env)
                self.assertNotIn("AWS_SECRET_ACCESS_KEY", env)
                self.assertNotIn("SSH_AUTH_SOCK", env)
                self.assertNotIn("GITHUB_TOKEN", env)
                self.assertEqual(env["SDL_GAMECONTROLLERCONFIG"], "03000000,TestPad,a:b0,")
                if rt in ("couchmix-godot", "couchmix-ruffle", "couchmix-portmaster"):
                    self.assertEqual(env["XDG_DATA_HOME"], "/save")
                    self.assertEqual(env["XDG_CONFIG_HOME"], "/save")

                argv = j.argv(seccomp_fd=10, passwd_fd=11, group_fd=12, info_fd=13)
                self.assertIn("--clearenv", argv)
                self.assertIn("--unshare-net", argv)
                self.assertNotIn("/etc/resolv.conf", argv)
                self.assertIn("--remount-ro", argv)
                # Runtimes dir bound read-only at /usr/lib/couchmix/runtimes
                ro_idx = [i for i in range(len(argv) - 2)
                          if argv[i] == "--ro-bind" and argv[i + 2] == mf.RUNTIMES_DIR]
                self.assertEqual(len(ro_idx), 1)
                self.assertEqual(argv[ro_idx[0] + 1], self.runtimes_dir)
                # Final command matches host_exec
                sep = argv.index("--")
                self.assertEqual(argv[sep + 1:], expected_cmd)

    def test_check_program_refuses_symlinks_and_missing_binary(self):
        root = self._make_cart_tree("cart-sym", "payload/game.pck")
        os.symlink("/etc/passwd", os.path.join(root, "payload", "leak.txt"))
        man = mf.Manifest(_make_manifest("couchmix-godot", "godot-4", "payload/game.pck"))
        with self.assertRaises(mf.Refused) as ctx:
            jail.check_program(root, man, runtimes_dir=self.runtimes_dir)
        self.assertEqual(ctx.exception.reason, "bad_tree")

        empty_rdir = os.path.join(self.tmp, "empty-runtimes")
        os.makedirs(empty_rdir)
        root2 = self._make_cart_tree("cart-ok", "payload/game.swf")
        man2 = mf.Manifest(_make_manifest("couchmix-ruffle", "ruffle-swf", "payload/game.swf"))
        with self.assertRaises(mf.Refused) as ctx:
            jail.check_program(root2, man2, runtimes_dir=empty_rdir)
        self.assertEqual(ctx.exception.reason, "runtime_unsupported")


class TestWave12CompiledRuntimes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build_dir = tempfile.mkdtemp(prefix="cm-wave12-bins-")
        # Compile new C adapters with -Werror to guarantee zero compiler warnings.
        cls.bins = {}
        for name, src in (
            ("couchmix-godot", "couchmix_godot.c"),
            ("couchmix-ruffle", "couchmix_ruffle.c"),
            ("couchmix-portmaster", "couchmix_portmaster.c"),
        ):
            out = os.path.join(cls.build_dir, name)
            comp = subprocess.run(
                ["gcc", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
                 os.path.join(RUNTIMES_SRC, src), "-o", out],
                capture_output=True, text=True,
            )
            if comp.returncode != 0:
                raise AssertionError(f"failed to compile {src}: {comp.stderr}")
            cls.bins[name] = out

        # Also compile couchmix-libretro if SDL2 dev headers are installed.
        sdl_chk = subprocess.run(["pkg-config", "--cflags", "--libs", "sdl2"], capture_output=True, text=True)
        if sdl_chk.returncode == 0:
            sdl_flags = sdl_chk.stdout.split()
            out = os.path.join(cls.build_dir, "couchmix-libretro")
            comp = subprocess.run(
                ["gcc", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
                 os.path.join(RUNTIMES_SRC, "couchmix_libretro.c"), "-o", out, *sdl_flags, "-ldl", "-lm"],
                capture_output=True, text=True,
            )
            if comp.returncode != 0:
                raise AssertionError(f"failed to compile couchmix_libretro.c: {comp.stderr}")
            cls.bins["couchmix-libretro"] = out

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.build_dir, ignore_errors=True)

    def _run(self, name, *args):
        return subprocess.run([self.bins[name], *args], capture_output=True, text=True, timeout=5)

    def test_couchmix_godot_arg_validation_and_missing_template(self):
        bad_invocations = [
            (),
            ("/app/payload/game.pck",),
            ("--adapter", "godot-4"),
            ("--wrong", "godot-4", "/app/payload/game.pck"),
            ("--adapter", "godot-2", "/app/payload/game.pck"),
            ("--adapter", "godot-5", "/app/payload/game.pck"),
            ("--adapter", "godot-4", "/app/payload/../etc/passwd.pck"),
            ("--adapter", "godot-4", "/app/payload/./game.pck"),
            ("--adapter", "godot-4", "/app/payload//game.pck"),
            ("--adapter", "godot-4", "/app/payload/"),
            ("--adapter", "godot-4", "/tmp/game.pck"),
            ("--adapter", "godot-4", "/app/payload/game.exe"),
            ("--adapter", "godot-4", "/app/payload/sub\\game.pck"),
            ("--adapter", "godot-4", "/app/payload/game.pck", "--extra"),
        ]
        for args in bad_invocations:
            with self.subTest(args=args):
                res = self._run("couchmix-godot", *args)
                self.assertEqual(res.returncode, 2, res.stderr)

        for adapter, tpl in (("godot-4", "godot4-template"), ("godot-3", "godot3-template")):
            installed = any(
                os.access(p, os.X_OK)
                for p in (f"/usr/lib/couchmix/runtimes/bin/{tpl}", f"/usr/bin/{tpl}", f"/usr/local/bin/{tpl}")
            )
            if not installed or not os.path.exists("/app/payload/game.pck"):
                res = self._run("couchmix-godot", "--adapter", adapter, "/app/payload/game.pck")
                self.assertEqual(res.returncode, 127, res.stderr)

    def test_couchmix_ruffle_arg_validation_and_missing_engine(self):
        bad_invocations = [
            (),
            ("--keymap",),
            ("--keymap", "arrows-zx"),
            ("--keymap", "evil-preset", "/app/payload/game.swf"),
            ("--unknown", "/app/payload/game.swf"),
            ("--keymap", "none", "--keymap", "arrows-zx", "/app/payload/game.swf"),
            ("/app/payload/../escape.swf",),
            ("/app/payload/./game.swf",),
            ("/app/payload//game.swf",),
            ("/app/payload/",),
            ("/etc/passwd.swf",),
            ("/app/payload/game.exe",),
            ("/app/payload/a\\b.swf",),
            ("/app/payload/a.swf", "/app/payload/b.swf"),
        ]
        for args in bad_invocations:
            with self.subTest(args=args):
                res = self._run("couchmix-ruffle", *args)
                self.assertEqual(res.returncode, 2, res.stderr)

        installed = any(
            os.access(p, os.X_OK)
            for p in ("/usr/lib/couchmix/runtimes/bin/ruffle", "/usr/bin/ruffle", "/usr/local/bin/ruffle")
        )
        if not installed or not os.path.exists("/app/payload/game.swf"):
            for args in (
                ("/app/payload/game.swf",),
                ("--keymap", "none", "/app/payload/game.swf"),
                ("--keymap", "arrows-zx", "/app/payload/game.swf"),
                ("--keymap", "wasd-jk", "/app/payload/sub/game.SWF"),
            ):
                with self.subTest(args=args):
                    res = self._run("couchmix-ruffle", *args)
                    self.assertEqual(res.returncode, 127, res.stderr)

    def test_godot_and_ruffle_enforce_nofollow_and_regular_file(self):
        for src_name in ("couchmix_godot.c", "couchmix_ruffle.c"):
            with open(os.path.join(RUNTIMES_SRC, src_name), encoding="utf-8") as f:
                src = f.read()
            self.assertIn("O_NOFOLLOW", src, src_name)
            self.assertIn("S_ISREG", src, src_name)
            self.assertIn("fstat(", src, src_name)

    def test_couchmix_portmaster_arg_validation_and_missing_entry(self):
        bad_invocations = [
            (),
            ("/app/payload/a.sh", "extra"),
            ("/app/payload/../escape.sh",),
            ("/app/payload/./game.sh",),
            ("/app/payload//game.sh",),
            ("/etc/passwd.sh",),
            ("/app/payload/sub\\game.sh",),
            ("/app/payload/game.bin",),
            ("/app/payload/game.pck",),
            ("/app/payload/",),
        ]
        for args in bad_invocations:
            with self.subTest(args=args):
                res = self._run("couchmix-portmaster", *args)
                self.assertEqual(res.returncode, 2, res.stderr)

        if not os.path.exists("/app/payload/nonexistent.sh"):
            res_sh = self._run("couchmix-portmaster", "/app/payload/nonexistent.sh")
            self.assertEqual(res_sh.returncode, 127, res_sh.stderr)
        if not os.path.exists("/app/payload/nonexistent.json"):
            res_json = self._run("couchmix-portmaster", "/app/payload/nonexistent.json")
            self.assertEqual(res_json.returncode, 127, res_json.stderr)

    def test_couchmix_libretro_recognizes_genesis_and_arcade_adapters(self):
        if "couchmix-libretro" not in self.bins:
            self.skipTest("libsdl2-dev not installed")
        res_bad = self._run("couchmix-libretro", "--adapter", "libretro-genesis", "/app/payload/../etc/passwd")
        self.assertEqual(res_bad.returncode, 2, res_bad.stderr)

        for adapter, rom in (
            ("libretro-genesis", "/app/payload/sonic.md"),
            ("libretro-arcade", "/app/payload/arcade.zip"),
        ):
            res = self._run("couchmix-libretro", "--adapter", adapter, rom)
            # Adapter must be recognized (never "unknown adapter"); exits 1 if core or ROM missing.
            self.assertNotIn("unknown adapter", res.stderr)
            self.assertNotEqual(res.returncode, 2, res.stderr)


if __name__ == "__main__":
    unittest.main()
