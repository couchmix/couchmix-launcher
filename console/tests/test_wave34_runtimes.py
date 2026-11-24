"""Unit & integration tests for Milestone 024 Wave 3 & Wave 4 built-in runtimes.

Covers:
  - Manifest specs, per-adapter payload caps, default save caps, hw_render flags,
    badge labels, network_mode, offline-only enforcement, and host_exec
  - Jail check_program() per-adapter payload cap + symlink refusal
  - Jail strict network isolation: untrusted couchmix-1 carts and offline
    built-in runtimes stay strictly isolated; only console-owned couchmix-chiaki
    (lan_stream) and couchmix-cloud (cloud_stream) may opt into streaming network
  - Compiled C runtimes (couchmix-libretro with & without HAVE_GLES2,
    couchmix-chiaki, couchmix-cloud): zero-warning compilation (-Wall -Wextra -Werror),
    bad arg / traversal / symlink / disallowed cloud origin refusal (exit 2),
    secret redaction (never logged to stderr), and missing system engine handling (exit 127).
"""

import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
import zlib

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
CONSOLE = os.path.dirname(TESTS_DIR)
RUNTIMES_SRC = os.path.join(CONSOLE, "runner", "runtimes")
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from library import validate  # noqa: E402
from runner import jail  # noqa: E402
from runner import manifest as mf  # noqa: E402


def _make_manifest(runtime, adapter, payload, **extra):
    obj = {
        "couchmix": 1,
        "name": "Wave 34 Test",
        "runtime": runtime,
        "adapter": adapter,
        "payload": payload,
    }
    obj.update(extra)
    return obj


class TestWave34Manifest(unittest.TestCase):
    def test_libretro_wave3_adapters_specs_caps_hw_render_and_labels(self):
        expected = [
            (
                "libretro-ps1",
                "swanstation_libretro.so",
                ("pcsx_rearmed_libretro.so",),
                (".chd", ".cue", ".pbp", ".m3u", ".iso"),
                "PS1",
                True,
                2048 * mf.MiB,
                32 * mf.MiB,
                "payload/crash.chd",
            ),
            (
                "libretro-n64",
                "mupen64plus_next_libretro.so",
                ("parallel_n64_libretro.so",),
                (".z64", ".n64", ".v64"),
                "N64",
                True,
                256 * mf.MiB,
                32 * mf.MiB,
                "payload/mario64.z64",
            ),
            (
                "libretro-dreamcast",
                "flycast_libretro.so",
                (),
                (".chd", ".cdi", ".gdi"),
                "Dreamcast",
                True,
                2048 * mf.MiB,
                64 * mf.MiB,
                "payload/crazytaxi.gdi",
            ),
            (
                "libretro-scummvm",
                "scummvm_libretro.so",
                (),
                (".scummvm",),
                "ScummVM",
                False,
                4096 * mf.MiB,
                64 * mf.MiB,
                "payload/sky.scummvm",
            ),
            (
                "libretro-dosbox",
                "dosbox_pure_libretro.so",
                (),
                (".dosz", ".zip", ".conf"),
                "DOS",
                False,
                2048 * mf.MiB,
                64 * mf.MiB,
                "payload/tyrian.dosz",
            ),
        ]
        for adapter, core, fallback, exts, label, hw_render, max_p, def_s, sample in expected:
            with self.subTest(adapter=adapter):
                rt, ad = mf.adapter_spec("couchmix-libretro", adapter)
                self.assertIsNotNone(rt)
                self.assertIsNotNone(ad)
                self.assertEqual(ad["core"], core)
                self.assertEqual(ad["fallback_cores"], fallback)
                self.assertEqual(ad["extensions"], exts)
                self.assertEqual(ad["label"], label)
                self.assertEqual(bool(ad.get("hw_render", False)), hw_render)
                self.assertEqual(ad["max_payload_bytes"], max_p)
                self.assertEqual(mf.max_payload_bytes("couchmix-libretro", adapter), max_p)
                self.assertEqual(mf.adapter_label("couchmix-libretro", adapter), label)

                m = mf.Manifest(_make_manifest("couchmix-libretro", adapter, sample))
                self.assertTrue(m.is_builtin_runtime)
                self.assertEqual(m.network_mode, "offline")
                self.assertEqual(m.hw_render, hw_render)
                self.assertEqual(m.save_max, def_s)
                self.assertEqual(
                    m.host_exec("/usr/lib/couchmix/runtimes"),
                    ["/usr/lib/couchmix/runtimes/couchmix-libretro", "--adapter", adapter, f"/app/{sample}"],
                )

                # Offline-only enforcement stays strict on all libretro adapters
                with self.assertRaises(mf.Refused) as ctx:
                    mf.Manifest(_make_manifest(
                        "couchmix-libretro", adapter, sample,
                        net={"endpoints": [{"host": "example.com", "port": 443, "proto": "tcp"}]},
                    ))
                self.assertEqual(ctx.exception.reason, "manifest_damaged")

                # Reject wrong extension
                with self.assertRaises(mf.Refused) as ctx:
                    mf.Manifest(_make_manifest("couchmix-libretro", adapter, "payload/game.exe"))
                self.assertEqual(ctx.exception.reason, "bad_exec")

        # Legacy 2D adapters keep the 128 MiB runtime cap and 16 MiB default save
        self.assertEqual(mf.max_payload_bytes("couchmix-libretro", "libretro-nes"), 128 * mf.MiB)
        m_nes = mf.Manifest(_make_manifest("couchmix-libretro", "libretro-nes", "payload/game.nes"))
        self.assertEqual(m_nes.save_max, 16 * mf.MiB)
        self.assertFalse(m_nes.hw_render)
        self.assertEqual(m_nes.network_mode, "offline")

    def test_chiaki_manifest_and_host_exec(self):
        self.assertIn("couchmix-chiaki", mf.ALL_RUNTIMES)
        rt = mf.RUNTIME_ADAPTERS["couchmix-chiaki"]
        self.assertEqual(rt["binary"], "couchmix-chiaki")
        self.assertEqual(rt["max_payload_bytes"], 1 * mf.MiB)
        self.assertEqual(rt["default_save_bytes"], 0)
        self.assertEqual(rt["network_mode"], "lan_stream")
        self.assertEqual(rt["env"], {"QT_QPA_PLATFORM": "wayland", "SDL_VIDEODRIVER": "wayland"})
        self.assertEqual(mf.adapter_label("couchmix-chiaki", "chiaki-ps"), "PS Remote")
        self.assertEqual(mf.adapter_label("couchmix-chiaki"), "PS Remote")

        m = mf.Manifest(_make_manifest("couchmix-chiaki", "chiaki-ps", "payload/ps5.json"))
        self.assertTrue(m.is_builtin_runtime)
        self.assertEqual(m.network_mode, "lan_stream")
        self.assertEqual(m.save_max, 0)
        self.assertEqual(
            m.host_exec("/usr/lib/couchmix/runtimes"),
            ["/usr/lib/couchmix/runtimes/couchmix-chiaki", "/app/payload/ps5.json"],
        )

        with self.assertRaises(mf.Refused) as ctx:
            mf.Manifest(_make_manifest("couchmix-chiaki", "chiaki-ps", "payload/ps5.txt"))
        self.assertEqual(ctx.exception.reason, "bad_exec")

        with self.assertRaises(mf.Refused) as ctx:
            mf.Manifest(_make_manifest("couchmix-chiaki", "chiaki-ps", "payload/ps5.json", exec=["bin/evil"]))
        self.assertEqual(ctx.exception.reason, "bad_exec")

        with self.assertRaises(mf.Refused) as ctx:
            mf.Manifest(_make_manifest("couchmix-chiaki", "chiaki-ps", "payload/ps5.json", env={"FOO": "1"}))
        self.assertEqual(ctx.exception.reason, "bad_env")

    def test_cloud_manifest_and_host_exec(self):
        self.assertIn("couchmix-cloud", mf.ALL_RUNTIMES)
        rt = mf.RUNTIME_ADAPTERS["couchmix-cloud"]
        self.assertEqual(rt["binary"], "couchmix-cloud")
        self.assertEqual(rt["max_payload_bytes"], 1 * mf.MiB)
        self.assertEqual(rt["default_save_bytes"], 64 * mf.MiB)
        self.assertEqual(rt["network_mode"], "cloud_stream")
        self.assertEqual(rt["env"], {"XDG_DATA_HOME": "/save/cloud", "XDG_CONFIG_HOME": "/save/cloud"})
        self.assertEqual(mf.adapter_label("couchmix-cloud", "cloud-xcloud"), "xCloud")
        self.assertEqual(mf.adapter_label("couchmix-cloud", "cloud-gfn"), "GeForce NOW")
        self.assertEqual(mf.adapter_label("couchmix-cloud"), "Cloud")

        for adapter in ("cloud-xcloud", "cloud-gfn"):
            m = mf.Manifest(_make_manifest("couchmix-cloud", adapter, "payload/stream.json"))
            self.assertTrue(m.is_builtin_runtime)
            self.assertEqual(m.network_mode, "cloud_stream")
            self.assertEqual(m.save_max, 64 * mf.MiB)
            self.assertEqual(
                m.host_exec("/usr/lib/couchmix/runtimes"),
                ["/usr/lib/couchmix/runtimes/couchmix-cloud", "--adapter", adapter, "/app/payload/stream.json"],
            )

        with self.assertRaises(mf.Refused) as ctx:
            mf.Manifest(_make_manifest("couchmix-cloud", "cloud-bogus", "payload/stream.json"))
        self.assertEqual(ctx.exception.reason, "runtime_unsupported")


class TestWave34Jail(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-wave34-jail-")
        self.save_dir = os.path.join(self.tmp, "save")
        self.runtimes_dir = os.path.join(self.tmp, "runtimes")
        self.shim_path = os.path.join(self.tmp, "couchmix-shim.so")
        os.makedirs(self.save_dir)
        os.makedirs(self.runtimes_dir)
        with open(self.shim_path, "wb") as f:
            f.write(b"\x7fELF")
        for binary in ("couchmix-libretro", "couchmix-chiaki", "couchmix-cloud"):
            p = os.path.join(self.runtimes_dir, binary)
            with open(p, "wb") as f:
                f.write(b"#!/bin/sh\n")
            os.chmod(p, 0o755)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_cart(self, name, payload_rel, content=b"DATA", sparse_size=None):
        root = os.path.join(self.tmp, name)
        full = os.path.join(root, *payload_rel.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            if sparse_size is not None:
                f.truncate(sparse_size)
            else:
                f.write(content)
        return root

    def test_per_adapter_payload_caps_in_check_program(self):
        # 150 MiB sparse ROM: rejected by libretro-gb (128 MiB cap), accepted by libretro-n64 (256 MiB cap)
        root_gb = self._make_cart("cart-gb-big", "payload/big.gb", sparse_size=150 * mf.MiB)
        man_gb = mf.Manifest(_make_manifest("couchmix-libretro", "libretro-gb", "payload/big.gb"))
        with self.assertRaises(mf.Refused) as ctx:
            jail.check_program(root_gb, man_gb, runtimes_dir=self.runtimes_dir)
        self.assertEqual(ctx.exception.reason, "file_too_large")

        root_n64_ok = self._make_cart("cart-n64-ok", "payload/game.z64", sparse_size=150 * mf.MiB)
        man_n64 = mf.Manifest(_make_manifest("couchmix-libretro", "libretro-n64", "payload/game.z64"))
        info = jail.check_program(root_n64_ok, man_n64, runtimes_dir=self.runtimes_dir)
        self.assertEqual(info["bytes"], 150 * mf.MiB)

        root_n64_big = self._make_cart("cart-n64-big", "payload/too-big.z64", sparse_size=257 * mf.MiB)
        man_n64_big = mf.Manifest(_make_manifest("couchmix-libretro", "libretro-n64", "payload/too-big.z64"))
        with self.assertRaises(mf.Refused) as ctx:
            jail.check_program(root_n64_big, man_n64_big, runtimes_dir=self.runtimes_dir)
        self.assertEqual(ctx.exception.reason, "file_too_large")

        # Streaming descriptor capped at 1 MiB
        root_chiaki_big = self._make_cart("cart-chiaki-big", "payload/ps5.json", sparse_size=2 * mf.MiB)
        man_chiaki = mf.Manifest(_make_manifest("couchmix-chiaki", "chiaki-ps", "payload/ps5.json"))
        with self.assertRaises(mf.Refused) as ctx:
            jail.check_program(root_chiaki_big, man_chiaki, runtimes_dir=self.runtimes_dir)
        self.assertEqual(ctx.exception.reason, "file_too_large")

    def test_network_isolation_offline_vs_streaming_vs_untrusted_cart(self):
        dirty_env = {
            "HOME": "/home/secret",
            "AWS_SECRET_ACCESS_KEY": "do-not-leak",
            "SSH_AUTH_SOCK": "/tmp/ssh.sock",
            "LANG": "en_US.UTF-8",
        }

        # 1. Offline built-in runtime (libretro-ps1) can NEVER opt into streaming or host network
        root_ps1 = self._make_cart("cart-ps1", "payload/game.chd")
        man_ps1 = mf.Manifest(_make_manifest("couchmix-libretro", "libretro-ps1", "payload/game.chd"))
        j_ps1 = jail.Jail(
            root_ps1, self.save_dir, man_ps1,
            environ=dirty_env, input_dir="", dri=[], shim=self.shim_path,
            runtimes_dir=self.runtimes_dir, network=True, stream_network=True,
        )
        self.assertFalse(j_ps1.network)
        self.assertFalse(j_ps1.stream_network)
        self.assertEqual(j_ps1.network_mode, "offline")
        argv_ps1 = j_ps1.argv(10, 11, 12, 13)
        self.assertIn("--unshare-net", argv_ps1)
        self.assertNotIn("/etc/resolv.conf", argv_ps1)
        self.assertNotIn("/etc/ssl/certs", argv_ps1)

        # 2. Untrusted couchmix-1 cart can NEVER opt into stream_network even if requested
        root_native = self._make_cart("cart-native", "bin/game", content=b"\x7fELF")
        man_native = mf.Manifest({"couchmix": 1, "name": "Untrusted", "exec": ["bin/game"]})
        j_native = jail.Jail(
            root_native, self.save_dir, man_native,
            environ=dirty_env, input_dir="", dri=[], shim=self.shim_path,
            runtimes_dir=self.runtimes_dir, network=False, stream_network=True,
        )
        self.assertFalse(j_native.stream_network)
        self.assertFalse(j_native.network)
        self.assertEqual(j_native.network_mode, "offline")
        argv_native = j_native.argv(10, 11, 12, 13)
        self.assertIn("--unshare-net", argv_native)
        self.assertNotIn("/etc/resolv.conf", argv_native)
        self.assertNotIn("/etc/ssl/certs", argv_native)
        # Never ro-binds runtimes_dir into an untrusted couchmix-1 cart
        ro_rt = [i for i in range(len(argv_native) - 2)
                 if argv_native[i] == "--ro-bind" and argv_native[i + 2] == mf.RUNTIMES_DIR]
        self.assertEqual(ro_rt, [])

        # 3. Console-owned streaming runtimes: couchmix-chiaki & couchmix-cloud
        for rt, ad, payload, expected_mode, expected_env in (
            (
                "couchmix-chiaki", "chiaki-ps", "payload/ps5.json", "lan_stream",
                {"QT_QPA_PLATFORM": "wayland", "SDL_VIDEODRIVER": "wayland"},
            ),
            (
                "couchmix-cloud", "cloud-xcloud", "payload/xcloud.json", "cloud_stream",
                {"XDG_DATA_HOME": "/save/cloud", "XDG_CONFIG_HOME": "/save/cloud"},
            ),
            (
                "couchmix-cloud", "cloud-gfn", "payload/gfn.json", "cloud_stream",
                {"XDG_DATA_HOME": "/save/cloud", "XDG_CONFIG_HOME": "/save/cloud"},
            ),
        ):
            with self.subTest(runtime=rt, adapter=ad):
                root = self._make_cart(f"cart-{ad}", payload, content=b"{}")
                man = mf.Manifest(_make_manifest(rt, ad, payload))
                info = jail.check_program(root, man, runtimes_dir=self.runtimes_dir)
                self.assertEqual(info["runtime"], rt)

                # Enabled by default for streaming runtimes
                j = jail.Jail(
                    root, self.save_dir, man,
                    environ=dirty_env, input_dir="", dri=[], shim=self.shim_path,
                    runtimes_dir=self.runtimes_dir,
                )
                self.assertTrue(j.stream_network)
                self.assertFalse(j.network)
                self.assertEqual(j.network_mode, expected_mode)
                env = j.env()
                self.assertEqual(env["LD_PRELOAD"], jail.JAIL_SHIM)
                self.assertNotIn("AWS_SECRET_ACCESS_KEY", env)
                self.assertNotIn("SSH_AUTH_SOCK", env)
                self.assertNotIn("LD_LIBRARY_PATH", env)
                for k, v in expected_env.items():
                    self.assertEqual(env[k], v)

                argv = j.argv(10, 11, 12, 13)
                self.assertNotIn("--unshare-net", argv)
                self.assertIn("--unshare-user", argv)
                self.assertIn("--unshare-pid", argv)
                self.assertIn("--unshare-ipc", argv)
                self.assertIn("--unshare-uts", argv)
                self.assertIn("--seccomp", argv)
                self.assertIn("--remount-ro", argv)
                self.assertIn("--clearenv", argv)
                self.assertIn("/etc/resolv.conf", argv)
                self.assertIn("/etc/ssl/certs", argv)
                # Never bind all of /etc
                self.assertNotIn("/etc", argv)

                # Explicitly disabled via stream_network=False
                j_off = jail.Jail(
                    root, self.save_dir, man,
                    environ=dirty_env, input_dir="", dri=[], shim=self.shim_path,
                    runtimes_dir=self.runtimes_dir, stream_network=False,
                )
                self.assertFalse(j_off.stream_network)
                self.assertEqual(j_off.network_mode, "offline")
                argv_off = j_off.argv(10, 11, 12, 13)
                self.assertIn("--unshare-net", argv_off)
                self.assertNotIn("/etc/resolv.conf", argv_off)

    def test_symlink_refused_in_streaming_payload(self):
        root = self._make_cart("cart-cloud-sym", "payload/ok.json", content=b"{}")
        os.symlink("/etc/passwd", os.path.join(root, "payload", "evil.json"))
        man = mf.Manifest(_make_manifest("couchmix-cloud", "cloud-xcloud", "payload/ok.json"))
        with self.assertRaises(mf.Refused) as ctx:
            jail.check_program(root, man, runtimes_dir=self.runtimes_dir)
        self.assertEqual(ctx.exception.reason, "bad_tree")


class TestWave34CompiledRuntimes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build_dir = tempfile.mkdtemp(prefix="cm-wave34-bins-")
        cls.payload_dir = os.path.join(cls.build_dir, "payload")
        os.makedirs(cls.payload_dir)
        cls.bins = {}

        # 1. Production builds (default /app/payload root) with -Wall -Wextra -Werror
        for name, src in (
            ("couchmix-chiaki", "couchmix_chiaki.c"),
            ("couchmix-cloud", "couchmix_cloud.c"),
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

            # Test-rooted build so we can test real on-disk JSON files & symlinks without root
            out_t = os.path.join(cls.build_dir, f"{name}-rooted")
            comp_t = subprocess.run(
                ["gcc", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
                 f'-DCOUCHMIX_PAYLOAD_ROOT="{cls.payload_dir}"',
                 os.path.join(RUNTIMES_SRC, src), "-o", out_t],
                capture_output=True, text=True,
            )
            if comp_t.returncode != 0:
                raise AssertionError(f"failed to compile rooted {src}: {comp_t.stderr}")
            cls.bins[f"{name}-rooted"] = out_t

        # 2. Compile couchmix-libretro (both without and with HAVE_GLES2 when headers exist)
        sdl_chk = subprocess.run(["pkg-config", "--cflags", "--libs", "sdl2"], capture_output=True, text=True)
        if sdl_chk.returncode == 0:
            sdl_flags = sdl_chk.stdout.split()
            out_sw = os.path.join(cls.build_dir, "couchmix-libretro-sw")
            comp_sw = subprocess.run(
                ["gcc", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
                 os.path.join(RUNTIMES_SRC, "couchmix_libretro.c"), "-o", out_sw, *sdl_flags, "-ldl", "-lm"],
                capture_output=True, text=True,
            )
            if comp_sw.returncode != 0:
                raise AssertionError(f"failed to compile couchmix_libretro.c (SW): {comp_sw.stderr}")
            cls.bins["couchmix-libretro"] = out_sw

            gles_chk = subprocess.run(["pkg-config", "--cflags", "--libs", "glesv2"], capture_output=True, text=True)
            if gles_chk.returncode == 0:
                gles_flags = gles_chk.stdout.split()
                out_hw = os.path.join(cls.build_dir, "couchmix-libretro-hw")
                comp_hw = subprocess.run(
                    ["gcc", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
                     "-DHAVE_GLES2", os.path.join(RUNTIMES_SRC, "couchmix_libretro.c"),
                     "-o", out_hw, *sdl_flags, *gles_flags, "-ldl", "-lm"],
                    capture_output=True, text=True,
                )
                if comp_hw.returncode != 0:
                    raise AssertionError(f"failed to compile couchmix_libretro.c (GLES2): {comp_hw.stderr}")
                cls.bins["couchmix-libretro"] = out_hw

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.build_dir, ignore_errors=True)

    def _run(self, name, *args):
        return subprocess.run([self.bins[name], *args], capture_output=True, text=True, timeout=5)

    def _write_payload(self, rel, data):
        path = os.path.join(self.payload_dir, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            if isinstance(data, str):
                f.write(data)
            else:
                json.dump(data, f)
        return path

    def test_libretro_abi_and_wave3_adapters_and_ra_ram_out(self):
        with open(os.path.join(RUNTIMES_SRC, "libretro_abi.h"), encoding="utf-8") as f:
            abi = f.read()
        for sym in (
            "RETRO_DEVICE_ANALOG",
            "RETRO_DEVICE_INDEX_ANALOG_LEFT",
            "RETRO_DEVICE_INDEX_ANALOG_RIGHT",
            "RETRO_DEVICE_ID_ANALOG_X",
            "RETRO_DEVICE_ID_ANALOG_Y",
            "RETRO_MEMORY_SYSTEM_RAM",
            "RETRO_ENVIRONMENT_SET_HW_RENDER",
            "RETRO_HW_FRAME_BUFFER_VALID",
            "RETRO_HW_CONTEXT_OPENGLES3",
            "struct retro_hw_render_callback",
        ):
            self.assertIn(sym, abi)

        with open(os.path.join(RUNTIMES_SRC, "couchmix_libretro.c"), encoding="utf-8") as f:
            libretro_src = f.read()
        self.assertNotIn("fopen(rom_path", libretro_src)
        self.assertIn("open(rom_path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC)", libretro_src)
        self.assertGreaterEqual(libretro_src.count("S_ISREG("), 4)

        if "couchmix-libretro" not in self.bins:
            self.skipTest("libsdl2-dev not installed")

        # Bad --ra-ram-out invocations must exit 2
        bad_args = [
            ("--adapter", "libretro-ps1", "--ra-ram-out", "/etc/passwd", "/app/payload/game.chd"),
            ("--adapter", "libretro-ps1", "--ra-ram-out", "/tmp/ram.bin", "/app/payload/game.chd"),
            ("--adapter", "libretro-ps1", "--ra-ram-out", "/save/../etc/ram.bin", "/app/payload/game.chd"),
            ("--adapter", "libretro-ps1", "--ra-ram-out", "/save/", "/app/payload/game.chd"),
            ("--adapter", "libretro-ps1", "--ra-ram-out", "/run/./ram.bin", "/app/payload/game.chd"),
            ("--adapter", "libretro-ps1", "--ra-ram-out"),
            ("--adapter", "libretro-ps1", "--unknown-flag", "/app/payload/game.chd"),
        ]
        for args in bad_args:
            with self.subTest(args=args):
                res = self._run("couchmix-libretro", *args)
                self.assertEqual(res.returncode, 2, res.stderr)

        # All 5 Wave 3 adapters are recognized (never "unknown adapter", never exit 2)
        for adapter, rom in (
            ("libretro-ps1", "/app/payload/crash.chd"),
            ("libretro-n64", "/app/payload/mario64.z64"),
            ("libretro-dreamcast", "/app/payload/sonic.gdi"),
            ("libretro-scummvm", "/app/payload/sky.scummvm"),
            ("libretro-dosbox", "/app/payload/tyrian.dosz"),
        ):
            with self.subTest(adapter=adapter):
                res = self._run("couchmix-libretro", "--adapter", adapter, "--ra-ram-out", "/save/ra_ram.bin", rom)
                self.assertNotIn("unknown adapter", res.stderr)
                self.assertNotEqual(res.returncode, 2, res.stderr)

    def test_couchmix_chiaki_validation_symlinks_redaction_and_missing_binary(self):
        # Production binary rejects bad args & traversal with exit 2
        for args in (
            (),
            ("/app/payload/ps5.json", "extra"),
            ("/app/payload/../etc/passwd.json",),
            ("/app/payload/./ps5.json",),
            ("/app/payload//ps5.json",),
            ("/tmp/ps5.json",),
            ("/app/payload/ps5.txt",),
            ("/app/payload/sub\\ps5.json",),
        ):
            with self.subTest(args=args):
                res = self._run("couchmix-chiaki", *args)
                self.assertEqual(res.returncode, 2, res.stderr)

        # Symlink inside payload dir -> exit 2
        sym_path = os.path.join(self.payload_dir, "sym_chiaki.json")
        if os.path.lexists(sym_path):
            os.unlink(sym_path)
        os.symlink("/etc/passwd", sym_path)
        res_sym = self._run("couchmix-chiaki-rooted", sym_path)
        self.assertEqual(res_sym.returncode, 2, res_sym.stderr)

        # Invalid JSON descriptors -> exit 2, and secrets NEVER appear in stderr
        secret_reg = "DEAD BEEF INVALID SECRET 9999"
        secret_rp = "SUPER_SECRET_RP_KEY_XYZ123"
        bad_descriptors = [
            "not json",
            {},
            {"host_type": "ps5"},
            {"host": "192.168.1.50"},
            {"host": "-evil-flag", "host_type": "ps5"},
            {"host": "192.168.1.50; rm -rf /", "host_type": "ps5"},
            {"host": "192.168.1.50", "host_type": "xbox"},
            {"host": "192.168.1.50", "host_type": "ps5", "resolution": "4k"},
            {"host": "192.168.1.50", "host_type": "ps5", "fps": 45},
            {"host": "192.168.1.50", "host_type": "ps5", "bitrate": 100},
            {"host": "192.168.1.50", "host_type": "ps5", "bitrate": 99999},
            {"host": "192.168.1.50", "host_type": "ps5", "codec": "vp9"},
            {"host": "192.168.1.50", "host_type": "ps5", "regist_key": secret_reg},
            {"host": "192.168.1.50", "host_type": "ps5", "rp_key": "bad key with spaces"},
            {"host": "192.168.1.50", "host_type": "ps5", "regist_key": "abcdef01", "rp_key": "bad\nkey"},
        ]
        for idx, desc in enumerate(bad_descriptors):
            with self.subTest(bad_idx=idx, desc=desc):
                p = self._write_payload(f"chiaki_bad_{idx}.json", desc)
                res = self._run("couchmix-chiaki-rooted", p)
                self.assertEqual(res.returncode, 2, res.stderr)
                self.assertNotIn(secret_reg, res.stderr)
                self.assertNotIn(secret_rp, res.stderr)

        # Valid descriptor -> exit 127 when chiaki-ng is absent, and secrets NEVER appear in stderr
        valid_p = self._write_payload("chiaki_ok.json", {
            "host": "192.168.1.50",
            "host_type": "ps5",
            "resolution": "1080p",
            "fps": 60,
            "bitrate": 20000,
            "codec": "h265",
            "regist_key": "0123456789abcdef",
            "rp_key": secret_rp,
            "host_id": "ps5-living-room",
            "stream_only": True,
        })
        chiaki_installed = any(
            os.access(p, os.X_OK)
            for p in ("/usr/lib/couchmix/runtimes/bin/chiaki-ng", "/usr/bin/chiaki-ng", "/usr/local/bin/chiaki-ng")
        )
        if not chiaki_installed:
            res_ok = self._run("couchmix-chiaki-rooted", valid_p)
            self.assertEqual(res_ok.returncode, 127, res_ok.stderr)
            self.assertNotIn("0123456789abcdef", res_ok.stderr)
            self.assertNotIn(secret_rp, res_ok.stderr)

    def test_couchmix_cloud_origin_allowlist_symlinks_and_missing_binary(self):
        # Production binary rejects bad args & traversal with exit 2
        for args in (
            (),
            ("--adapter", "cloud-xcloud"),
            ("--adapter", "cloud-other", "/app/payload/game.json"),
            ("--wrong", "cloud-xcloud", "/app/payload/game.json"),
            ("--adapter", "cloud-xcloud", "/app/payload/../etc/passwd.json"),
            ("--adapter", "cloud-xcloud", "/app/payload/./game.json"),
            ("--adapter", "cloud-xcloud", "/tmp/game.json"),
            ("--adapter", "cloud-gfn", "/app/payload/game.html"),
            ("--adapter", "cloud-xcloud", "/app/payload/game.json", "--extra"),
        ):
            with self.subTest(args=args):
                res = self._run("couchmix-cloud", *args)
                self.assertEqual(res.returncode, 2, res.stderr)

        # Symlink inside payload dir -> exit 2
        sym_path = os.path.join(self.payload_dir, "sym_cloud.json")
        if os.path.lexists(sym_path):
            os.unlink(sym_path)
        os.symlink("/etc/passwd", sym_path)
        res_sym = self._run("couchmix-cloud-rooted", "--adapter", "cloud-xcloud", sym_path)
        self.assertEqual(res_sym.returncode, 2, res_sym.stderr)

        # Strict URL origin allowlist & preset checks -> exit 2
        bad_cases = [
            ("cloud-xcloud", {"url": "https://evil.com/play"}),
            ("cloud-xcloud", {"url": "http://www.xbox.com/en-US/play"}),
            ("cloud-xcloud", {"url": "https://www.xbox.com.evil.com/play"}),
            ("cloud-xcloud", {"url": "https://www.xbox.com@evil.com/play"}),
            ("cloud-xcloud", {"url": "https://www.xbox.com/play@evil.com"}),
            ("cloud-xcloud", {"url": "https://www.xbox.com/play with space"}),
            ("cloud-xcloud", {"url": "https://www.xbox.com/play\nnewline"}),
            ("cloud-xcloud", {"url": "https://www.xbox.com/play\\back"}),
            ("cloud-xcloud", {"url": "https://play.geforcenow.com/games"}),
            ("cloud-gfn", {"url": "https://www.xbox.com/en-US/play"}),
            ("cloud-gfn", {"url": "http://play.geforcenow.com/games"}),
            ("cloud-gfn", {"url": "https://play.geforcenow.com@evil.com/games"}),
            ("cloud-gfn", {"url": "https://play.geforcenow.com/games", "preset": "4k120"}),
            ("cloud-gfn", {"preset": "1080p60"}),
            ("cloud-xcloud", "not valid json"),
        ]
        for idx, (adapter, desc) in enumerate(bad_cases):
            with self.subTest(bad_idx=idx, adapter=adapter, desc=desc):
                p = self._write_payload(f"cloud_bad_{idx}.json", desc)
                res = self._run("couchmix-cloud-rooted", "--adapter", adapter, p)
                self.assertEqual(res.returncode, 2, res.stderr)

        # Valid cloud descriptors -> exit 127 when system cloud browser is absent
        browser_installed = any(
            os.access(p, os.X_OK)
            for p in (
                "/usr/lib/couchmix/runtimes/bin/couchmix-cloud-browser",
                "/usr/bin/cog",
                "/usr/bin/chromium",
            )
        )
        if not browser_installed:
            valid_cases = [
                ("cloud-xcloud", {
                    "url": "https://www.xbox.com/en-US/play/games/halo-infinite/9NP1P1WFS0LB",
                    "preset": "1080p60",
                    "stream_only": True,
                }),
                ("cloud-gfn", {
                    "url": "https://play.geforcenow.com/games?game-id=12345",
                    "preset": "720p60",
                    "stream_only": True,
                }),
            ]
            for idx, (adapter, desc) in enumerate(valid_cases):
                with self.subTest(valid_idx=idx, adapter=adapter):
                    p = self._write_payload(f"cloud_ok_{idx}.json", desc)
                    res = self._run("couchmix-cloud-rooted", "--adapter", adapter, p)
                    self.assertEqual(res.returncode, 127, res.stderr)


class TestWave34ValidatorCapsAndStreamingRefusal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-wave34-val-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def _raw_cmx(entries):
        local, central = b"", b""
        for e in entries:
            nm = e["name"].encode("utf-8")
            data = e["data"]
            crc = zlib.crc32(data) & 0xFFFFFFFF
            usize = e.get("usize", len(data))
            off = len(local)
            local += struct.pack("<IHHHHHIIIHH", 0x04034B50, 20, 0, 0, 0, 0x21,
                                 crc, len(data), usize, len(nm), 0) + nm + data
            central += struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, 20, 20, 0, 0, 0, 0x21,
                                   crc, len(data), usize, len(nm), 0, 0, 0, 0, 0, off) + nm
        eocd = struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, len(entries), len(entries),
                           len(central), len(local), 0)
        return local + central + eocd

    def _write_cmx(self, name, entries):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as f:
            f.write(self._raw_cmx(entries))
        return path

    def test_untrusted_streaming_cmx_archives_refused(self):
        for rt, ad, payload in (
            ("couchmix-chiaki", "chiaki-ps", "payload/stream.json"),
            ("couchmix-cloud", "cloud-xcloud", "payload/cloud.json"),
            ("couchmix-cloud", "cloud-gfn", "payload/cloud.json"),
        ):
            with self.subTest(runtime=rt, adapter=ad):
                man_obj = _make_manifest(rt, ad, payload)
                cmx_path = self._write_cmx(
                    f"{ad}.cmx",
                    [
                        {"name": "manifest.json", "data": json.dumps(man_obj).encode("utf-8")},
                        {"name": payload, "data": b'{"host":"192.168.1.99"}\n'},
                    ],
                )
                res = validate.validate(cmx_path)
                self.assertFalse(res["ok"], res)
                self.assertEqual(res["reason"], "runtime_unsupported", res)
                self.assertIsNotNone(validate.runtime_refusal(man_obj))
                self.assertEqual(validate.runtime_refusal(man_obj)[0], "runtime_unsupported")
                self.assertIsNone(validate.runtime_refusal(man_obj, allow_streaming=True))
                with self.assertRaises(validate.Refused) as ctx:
                    validate.extract(cmx_path, os.path.join(self.tmp, f"out-{ad}"))
                self.assertEqual(ctx.exception.reason, "runtime_unsupported")

    def test_per_adapter_payload_caps_above_128_and_512_mib(self):
        MiB = validate.MiB
        # Accepted above 128 MiB / 512 MiB according to mf.max_payload_bytes(runtime, adapter)
        accept_cases = [
            ("n64-200m.cmx", "couchmix-libretro", "libretro-n64", "payload/mario64.z64", 200 * MiB),
            ("ps1-700m.cmx", "couchmix-libretro", "libretro-ps1", "payload/crash.chd", 700 * MiB),
            ("dc-900m.cmx", "couchmix-libretro", "libretro-dreamcast", "payload/sonic.chd", 900 * MiB),
            ("dos-800m.cmx", "couchmix-libretro", "libretro-dosbox", "payload/tyrian.dosz", 800 * MiB),
        ]
        for fname, rt, ad, payload, usize in accept_cases:
            with self.subTest(case=fname):
                man_obj = _make_manifest(rt, ad, payload)
                cmx_path = self._write_cmx(
                    fname,
                    [
                        {"name": "manifest.json", "data": json.dumps(man_obj).encode("utf-8")},
                        {"name": payload, "data": b"DATA", "usize": usize},
                    ],
                )
                res = validate.validate(cmx_path, full=False)
                self.assertTrue(res["ok"], (res["reason"], res["detail"]))
                self.assertEqual(res["program"]["bytes"], usize)

        # Multi-file ScummVM with 3000 MiB data file (<= 4096 MiB cap) accepted
        scumm_man = _make_manifest("couchmix-libretro", "libretro-scummvm", "payload/sky.scummvm")
        scumm_cmx = self._write_cmx(
            "scumm-3000m.cmx",
            [
                {"name": "manifest.json", "data": json.dumps(scumm_man).encode("utf-8")},
                {"name": "payload/sky.scummvm", "data": b"sky\n"},
                {"name": "payload/sky.dsk", "data": b"DSK", "usize": 3000 * MiB},
            ],
        )
        res_scumm = validate.validate(scumm_cmx, full=False)
        self.assertTrue(res_scumm["ok"], (res_scumm["reason"], res_scumm["detail"]))

        # Over-cap per-adapter payloads refused as file_too_large
        refuse_cases = [
            ("gb-129m.cmx", "couchmix-libretro", "libretro-gb", "payload/big.gb", 129 * MiB),
            ("n64-257m.cmx", "couchmix-libretro", "libretro-n64", "payload/big.z64", 257 * MiB),
            ("ps1-2049m.cmx", "couchmix-libretro", "libretro-ps1", "payload/big.chd", 2049 * MiB),
            ("dc-2049m.cmx", "couchmix-libretro", "libretro-dreamcast", "payload/big.chd", 2049 * MiB),
            ("dos-2049m.cmx", "couchmix-libretro", "libretro-dosbox", "payload/big.dosz", 2049 * MiB),
        ]
        for fname, rt, ad, payload, usize in refuse_cases:
            with self.subTest(refuse=fname):
                man_obj = _make_manifest(rt, ad, payload)
                cmx_path = self._write_cmx(
                    fname,
                    [
                        {"name": "manifest.json", "data": json.dumps(man_obj).encode("utf-8")},
                        {"name": payload, "data": b"DATA", "usize": usize},
                    ],
                )
                res = validate.validate(cmx_path, full=False)
                self.assertFalse(res["ok"], res)
                self.assertEqual(res["reason"], "file_too_large", res)

        # Standard couchmix-1 cart still enforces 512 MiB cap even for payload/* entries
        native_man = {"couchmix": 1, "name": "Native", "runtime": "couchmix-1", "exec": ["bin/game"]}
        native_cmx = self._write_cmx(
            "native-payload-513m.cmx",
            [
                {"name": "manifest.json", "data": json.dumps(native_man).encode("utf-8")},
                {"name": "bin/game", "data": b"\x7fELF"},
                {"name": "payload/big.bin", "data": b"x", "usize": 513 * MiB},
            ],
        )
        res_native = validate.validate(native_cmx, full=False)
        self.assertFalse(res_native["ok"], res_native)
        self.assertEqual(res_native["reason"], "file_too_large", res_native)
        self.assertEqual(res_native["detail"], "'payload/big.bin' unpacks to 513 MiB; the limit is 512 MiB")


if __name__ == "__main__":
    unittest.main()
