"""The renderer presets (docs/AI_FIRST_ARCHITECTURE.md 3.1): which Godot
renderer the jail picks per board, RAM, cart request and override
(runner/renderer.py), the manifest's "renderer" field, couchmix-godot's
--renderer flags, the jail's override.cfg, and the templates' settings."""

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from library import validate  # noqa: E402
from runner import jail, manifest, renderer  # noqa: E402
from runner.renderer import COMPATIBILITY, FORWARD_PLUS, MOBILE  # noqa: E402
from studio import verify  # noqa: E402

MiB = 1 << 20
ADAPTER_SRC = os.path.join(CONSOLE, "runner", "runtimes", "couchmix_godot.c")
TEMPLATES = os.path.join(CONSOLE, "toybox", "templates")
TEMPLATE_NAMES = ("arcade_2d", "arena_3d", "party_4p")
CART = {"couchmix": 1, "runtime": "couchmix-godot", "adapter": "godot-4", "payload": "payload/game.pck"}

ROCK5C = renderer.Board("rk3588", True, "Radxa ROCK 5C")
PI5 = renderer.Board("bcm2712", False, "Raspberry Pi 5 Model B Rev 1.0")
RK3582 = renderer.Board("rk3582", False, "Radxa ROCK 5C Lite")
UNKNOWN = renderer.Board()


def find_godot():
    env = os.environ.get("COUCHMIX_GODOT", "").strip()
    if env:
        return env
    for name in ("godot-4.7.2", "godot4", "godot"):
        path = shutil.which(name)
        if path:
            return path
    return None


class Detection(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cmx-renderer-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def file(self, name, data):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def board(self, compatible=None, model=None, release=None):
        missing = os.path.join(self.tmp, "missing")
        return renderer.detect_board(
            self.file("compatible", compatible) if compatible is not None else missing,
            self.file("model", model) if model is not None else missing,
            self.file("release", release) if release is not None else missing)

    def test_boards_from_the_device_tree(self):
        b = self.board(b"radxa,rock-5c\0rockchip,rk3588s\0", b"Radxa ROCK 5C\0")
        self.assertEqual((b.kind, b.vulkan, b.model), ("rk3588", True, "Radxa ROCK 5C"))
        b = self.board(b"radxa,rock-5b\0rockchip,rk3588\0")
        self.assertEqual((b.kind, b.vulkan), ("rk3588", True))
        b = self.board(b"raspberrypi,5-model-b\0brcm,bcm2712\0", b"Raspberry Pi 5 Model B Rev 1.0\0")
        self.assertEqual((b.kind, b.vulkan, b.model), ("bcm2712", False, "Raspberry Pi 5 Model B Rev 1.0"))
        # The ROCK 5C Lite: Mali fused off.
        b = self.board(b"radxa,rock-5c\0rockchip,rk3582\0")
        self.assertEqual((b.kind, b.vulkan), ("rk3582", False))
        # Another board's device tree wins over a release file that says rock5c.
        b = self.board(b"raspberrypi,4-model-b\0brcm,bcm2711\0", release=b"BOARD=rock5c\n")
        self.assertEqual((b.kind, b.vulkan), ("unknown", False))

    def test_release_file_when_there_is_no_device_tree(self):
        self.assertEqual(self.board(release=b"NAME=x\nBOARD=rock5c\n").kind, "rk3588")
        self.assertTrue(self.board(release=b'BOARD="rock5c"\n').vulkan)
        self.assertEqual(self.board(release=b"BOARD=pi5\n").kind, "bcm2712")
        self.assertEqual(self.board(release=b"BOARD=other\n").kind, "unknown")
        # A PC: nothing to read.
        b = self.board()
        self.assertEqual((b.kind, b.vulkan), ("unknown", False))

    def test_mem_total(self):
        self.assertEqual(renderer.mem_total(self.file("m", b"MemTotal:        2014652 kB\nMemFree: 1 kB\n")),
                         2014652 * 1024)
        self.assertEqual(renderer.mem_total(self.file("m", b"MemFree: 1 kB\n")), None)
        self.assertEqual(renderer.mem_total(self.file("m", b"MemTotal: lots kB\n")), None)
        self.assertEqual(renderer.mem_total(os.path.join(self.tmp, "missing")), None)

    def test_decide_reads_this_board(self):
        compatible = self.file("compatible", b"radxa,rock-5c\0rockchip,rk3588s\0")
        missing = os.path.join(self.tmp, "missing")
        two = self.file("meminfo2", b"MemTotal: %d kB\n" % (1967 * 1024))
        four = self.file("meminfo4", b"MemTotal: %d kB\n" % (3788 * 1024))
        kw = {"compatible": compatible, "model": missing, "release": missing}
        self.assertEqual(renderer.decide(None, {}, meminfo=two, **kw)[0], MOBILE)
        self.assertEqual(renderer.decide(FORWARD_PLUS, {}, meminfo=two, **kw)[0], MOBILE)
        self.assertEqual(renderer.decide(FORWARD_PLUS, {}, meminfo=four, **kw)[0], FORWARD_PLUS)
        self.assertEqual(renderer.decide(COMPATIBILITY, {}, meminfo=four, **kw)[0], COMPATIBILITY)
        # The environment names it outright, board and cart aside.
        self.assertEqual(renderer.decide(MOBILE, {"COUCHMIX_RENDERER": "compatibility"}, meminfo=four, **kw),
                         (COMPATIBILITY, "COUCHMIX_RENDERER=compatibility"))
        self.assertEqual(renderer.decide(None, {"COUCHMIX_RENDERER": "forward_plus"}, meminfo=two, **kw)[0],
                         FORWARD_PLUS)
        # Anything else there is ignored.
        for junk in ("", "auto", "vulkan", "fast"):
            with self.subTest(env=junk):
                self.assertEqual(renderer.decide(None, {"COUCHMIX_RENDERER": junk}, meminfo=two, **kw)[0], MOBILE)


class Policy(unittest.TestCase):
    def test_matrix(self):
        cases = [
            # board, MemTotal MiB, cart's request, preset
            (ROCK5C, 1967, None, MOBILE),
            (ROCK5C, 1967, MOBILE, MOBILE),
            (ROCK5C, 1967, COMPATIBILITY, COMPATIBILITY),
            (ROCK5C, 1967, FORWARD_PLUS, MOBILE),  # never forward_plus on a 2 GB board
            (ROCK5C, 3788, None, MOBILE),  # forward_plus only when asked
            (ROCK5C, 3788, FORWARD_PLUS, FORWARD_PLUS),
            (ROCK5C, 7930, FORWARD_PLUS, FORWARD_PLUS),
            (ROCK5C, 1024, None, COMPATIBILITY),  # low RAM
            (ROCK5C, 1024, MOBILE, COMPATIBILITY),
            (ROCK5C, 1024, FORWARD_PLUS, COMPATIBILITY),
            (ROCK5C, None, None, MOBILE),  # RAM unknown: no forward_plus
            (ROCK5C, None, FORWARD_PLUS, MOBILE),
            (PI5, 4045, None, COMPATIBILITY),
            (PI5, 8059, MOBILE, COMPATIBILITY),
            (PI5, 16000, FORWARD_PLUS, COMPATIBILITY),
            (PI5, 1967, COMPATIBILITY, COMPATIBILITY),
            (RK3582, 3788, MOBILE, COMPATIBILITY),
            (UNKNOWN, 128000, None, COMPATIBILITY),
            (UNKNOWN, 128000, FORWARD_PLUS, COMPATIBILITY),
        ]
        for board, mib, want, preset in cases:
            with self.subTest(board=board.kind, mib=mib, want=want):
                got, why = renderer.choose(board, None if mib is None else mib * MiB, want)
                self.assertEqual(got, preset, why)
                self.assertTrue(why)

    def test_why(self):
        self.assertEqual(renderer.choose(ROCK5C, 1967 * MiB, MOBILE)[1], "the cart's request")
        self.assertEqual(renderer.choose(ROCK5C, 1967 * MiB)[1], "the default for this rk3588 board (1967 MiB RAM)")
        self.assertEqual(renderer.choose(ROCK5C, 1967 * MiB, FORWARD_PLUS)[1],
                         "the cart asked for forward_plus; this rk3588 board (1967 MiB RAM) allows mobile")

    def test_override_wins_everywhere(self):
        for board in (ROCK5C, PI5, UNKNOWN):
            for preset in renderer.PRESETS:
                with self.subTest(board=board.kind, preset=preset):
                    self.assertEqual(renderer.choose(board, 512 * MiB, FORWARD_PLUS, preset)[0], preset)

    def test_godot_flags(self):
        self.assertEqual(renderer.godot_args(MOBILE),
                         ["--rendering-method", "mobile", "--rendering-driver", "vulkan"])
        self.assertEqual(renderer.godot_args(COMPATIBILITY),
                         ["--rendering-method", "gl_compatibility", "--rendering-driver", "opengl3_es"])
        self.assertEqual(renderer.godot_args(FORWARD_PLUS),
                         ["--rendering-method", "forward_plus", "--rendering-driver", "vulkan"])


class ManifestField(unittest.TestCase):
    def test_accepted(self):
        self.assertIsNone(manifest.Manifest(dict(CART)).renderer)
        self.assertIsNone(manifest.Manifest({**CART, "renderer": None}).renderer)
        for value, preset in (("mobile", MOBILE), ("compatibility", COMPATIBILITY), ("forward_plus", FORWARD_PLUS),
                              ("gl_compatibility", COMPATIBILITY), ("Mobile", MOBILE)):
            with self.subTest(value=value):
                self.assertEqual(manifest.Manifest({**CART, "renderer": value}).renderer, preset)

    def test_refused(self):
        for value in ("vulkan", "opengl3", "", "auto", 1, True, ["mobile"], {"name": "mobile"}):
            with self.subTest(value=value), self.assertRaises(manifest.Refused) as caught:
                manifest.Manifest({**CART, "renderer": value})
            self.assertEqual(caught.exception.reason, "manifest_damaged")

    def test_host_exec(self):
        m = manifest.Manifest(dict(CART))
        self.assertEqual(m.host_exec(), [f"{manifest.JAIL_RUNTIMES}/couchmix-godot", "--adapter", "godot-4",
                                         "/app/payload/game.pck"])
        self.assertEqual(m.host_exec(MOBILE)[-2:], ["--renderer", "mobile"])

    def cmx(self, d, man):
        path = os.path.join(d, "game.cmx")
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("manifest.json", json.dumps(man))
            z.writestr("payload/game.pck", b"GDPC" + b"\0" * 64)
        return path

    def test_validator(self):
        with tempfile.TemporaryDirectory() as d:
            res = validate.validate(self.cmx(d, {**CART, "renderer": "mobile"}), full=True)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["program"]["renderer"], MOBILE)
            res = validate.validate(self.cmx(d, dict(CART)), full=True)
            self.assertTrue(res["ok"], res)
            self.assertIsNone(res["program"]["renderer"])
            res = validate.validate(self.cmx(d, {**CART, "renderer": "vulkan"}), full=True)
            self.assertFalse(res["ok"])
            self.assertEqual(res["reason"], "manifest_damaged", res)


class JailRenderer(unittest.TestCase):
    def jail(self, man=None, environ=None, **kw):
        m = manifest.Manifest(man or dict(CART))
        return jail.Jail("/carts/x", "/saves/x", m, environ=environ or {}, dri=[], shim="/opt/shim.so",
                         runtimes_dir=CONSOLE, **kw)

    def test_the_jail_hands_couchmix_godot_its_choice(self):
        with mock.patch.object(renderer, "detect_board", return_value=ROCK5C), \
                mock.patch.object(renderer, "mem_total", return_value=1967 * MiB):
            j = self.jail({**CART, "renderer": "forward_plus"})
            self.assertEqual(j.renderer, MOBILE)
            self.assertIn("allows mobile", j.renderer_why)
            a = j.argv(10, 11, 12, 13)
            self.assertEqual(a[a.index("--") + 1:], [f"{manifest.JAIL_RUNTIMES}/couchmix-godot", "--adapter",
                                                     "godot-4", "/app/payload/game.pck", "--renderer", "mobile"])
            self.assertEqual(self.jail().renderer, MOBILE)
            self.assertEqual(self.jail({**CART, "renderer": "compatibility"}).renderer, COMPATIBILITY)
        with mock.patch.object(renderer, "detect_board", return_value=PI5), \
                mock.patch.object(renderer, "mem_total", return_value=8059 * MiB):
            self.assertEqual(self.jail({**CART, "renderer": "mobile"}).renderer, COMPATIBILITY)
            self.assertEqual(self.jail(environ={"COUCHMIX_RENDERER": "mobile"}).renderer, MOBILE)
        # The supervisor's own variable doesn't reach the game.
        self.assertNotIn("COUCHMIX_RENDERER", self.jail(environ={"COUCHMIX_RENDERER": "mobile"}).env())

    def test_explicit_renderer(self):
        self.assertEqual(self.jail(environ={"COUCHMIX_RENDERER": "mobile"}, renderer=COMPATIBILITY).renderer,
                         COMPATIBILITY)
        with self.assertRaises(ValueError):
            self.jail(renderer="vulkan")

    def test_build_puts_override_cfg_beside_the_template(self):
        j = self.jail(environ={"COUCHMIX_RENDERER": "mobile"})
        sec_r, sec_w = os.pipe()
        os.close(sec_w)
        try:
            with mock.patch.object(jail, "seccomp_filter_fd", return_value=sec_r):
                argv, fds = j.build()
            at = next(i for i in range(len(argv) - 2)
                      if argv[i] == "--file" and argv[i + 2] == jail.JAIL_GODOT_OVERRIDE)
            fd = int(argv[at + 1])
            self.assertIn(fd, fds)
            self.assertEqual(os.pread(fd, 4096, 0), jail.GODOT_OVERRIDE)
            # In /run/couchmix/game before it's made read-only.
            self.assertEqual(argv[at + 3:at + 5], ["--remount-ro", "/run/couchmix/game"])
            self.assertLess(argv.index("/run/couchmix/game/game"), at)
        finally:
            j.release()
        self.assertIsNone(j.godot_override_fd)
        text = jail.GODOT_OVERRIDE.decode()
        self.assertIn("[rendering]\n", text)
        self.assertIn("rendering_device/fallback_to_opengl3=true\n", text)
        self.assertIn("gl_compatibility/fallback_to_gles=true\n", text)


@unittest.skipUnless(shutil.which("cc"), "no C compiler")
class Adapter(unittest.TestCase):
    """couchmix-godot's flags for each preset, and the whole command for a
    template's cart, from the jail's argv to the template's."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="cmx-renderer-adapter-")
        cls.payload = os.path.join(cls.tmp, "payload")
        os.makedirs(cls.payload)
        fake = os.path.join(cls.tmp, "fake-godot")
        with open(fake, "w") as f:
            f.write("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
        os.chmod(fake, 0o755)
        cls.adapter = os.path.join(cls.tmp, "couchmix-godot")
        subprocess.run(["cc", "-O2", "-Wall", "-Wextra", "-Werror", f'-DCOUCHMIX_PAYLOAD_ROOT="{cls.payload}"',
                        f'-DCOUCHMIX_GODOT4_BIN="{fake}"', ADAPTER_SRC, "-o", cls.adapter], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_adapter(self, *args):
        return subprocess.run([self.adapter, *args], capture_output=True, text=True, timeout=10)

    def test_every_preset_matches_the_python_table(self):
        pck = os.path.join(self.payload, "game.pck")
        with open(pck, "wb") as f:
            f.write(b"GDPC")
        for preset in renderer.PRESETS:
            with self.subTest(preset=preset):
                r = self.run_adapter("--adapter", "godot-4", pck, "--renderer", preset)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(r.stdout.split(), ["--display-driver", "wayland", *renderer.godot_args(preset),
                                                    "--fullscreen"])
        r = self.run_adapter("--adapter", "godot-4", pck, "--renderer", "vulkan")
        self.assertEqual(r.returncode, 2)
        self.assertIn("unknown renderer", r.stderr)

    def test_a_template_cart_end_to_end(self):
        name = "arena_3d"
        with tempfile.TemporaryDirectory() as d:
            ws = os.path.join(d, name)
            shutil.copytree(os.path.join(TEMPLATES, name), ws)
            shutil.copyfile(os.path.join(CONSOLE, "toybox", "sdk", "couchmix_sdk.gd"),
                            os.path.join(ws, "couchmix_sdk.gd"))
            out = os.path.join(d, f"{name}.cmx")
            rep = verify.verify_workspace(ws, out, run_sandbox=False, parse_scripts=False)
            self.assertTrue(rep["ok"], rep)
            with zipfile.ZipFile(out) as z:
                man = manifest.Manifest(manifest.loads(z.read("manifest.json")))
                payload = z.read(man.payload)
            self.assertTrue(man.is_source_zip)
            j = jail.Jail("/carts/x", "/saves/x", man, environ={"COUCHMIX_RENDERER": "mobile"}, dri=[],
                          shim="/opt/shim.so", runtimes_dir=CONSOLE)
            a = j.argv(10, 11, 12, 13)
            cmd = a[a.index("--") + 1:]
            self.assertEqual(cmd, [f"{manifest.JAIL_RUNTIMES}/couchmix-godot", "--adapter", "godot-4",
                                   "/app/" + man.payload, "--renderer", "mobile"])
        # The adapter, given that command (its payload root here, not /app/payload).
        rel = man.payload[len("payload/"):]
        os.makedirs(os.path.dirname(os.path.join(self.payload, rel)), exist_ok=True)
        with open(os.path.join(self.payload, rel), "wb") as f:
            f.write(payload)
        r = self.run_adapter("--adapter", "godot-4", os.path.join(self.payload, rel), *cmd[4:])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.split(), [
            "--display-driver", "wayland", "--rendering-method", "mobile", "--rendering-driver", "vulkan",
            "--fullscreen"])


def _rendering(text):
    """project.godot's [rendering] section as {key: raw value}."""
    out, section = {}, None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(";"):
            continue
        m = re.fullmatch(r"\[(.+)\]", line)
        if m:
            section = m.group(1)
        elif section == "rendering" and "=" in line:
            k, _, v = line.partition("=")
            out[k] = v
    return out


class Templates(unittest.TestCase):
    def test_settings_follow_the_policy(self):
        for name in TEMPLATE_NAMES:
            with self.subTest(template=name):
                with open(os.path.join(TEMPLATES, name, "project.godot"), encoding="utf-8") as f:
                    text = f.read()
                r = _rendering(text)
                # Mobile (the ROCK 5C default; the console's flags decide on
                # the TV), with the GL fallback, and never Forward+.
                self.assertEqual(r.get("renderer/rendering_method"), '"mobile"')
                self.assertEqual(r.get("rendering_device/fallback_to_opengl3"), "true")
                self.assertEqual(r.get("gl_compatibility/fallback_to_gles"), "true")
                self.assertEqual(r.get("gl_compatibility/driver.linuxbsd"), '"opengl3_es"')
                self.assertNotIn("forward_plus", text)
                self.assertIn('config/features=PackedStringArray("4.7", "Mobile")', text)

    @unittest.skipUnless(find_godot(), "no Godot 4.7 binary (set COUCHMIX_GODOT)")
    def test_templates_load_headless_with_the_renderer_flags(self):
        """Studio verify boots headless; the flags couchmix-godot passes
        don't stop a headless Godot (it renders with its dummy driver)."""
        godot = find_godot()
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ, XDG_DATA_HOME=os.path.join(d, "data"),
                       XDG_CONFIG_HOME=os.path.join(d, "config"), XDG_CACHE_HOME=os.path.join(d, "cache"))
            for name in TEMPLATE_NAMES:
                ws = os.path.join(d, name)
                shutil.copytree(os.path.join(TEMPLATES, name), ws)
                shutil.copyfile(os.path.join(CONSOLE, "toybox", "sdk", "couchmix_sdk.gd"),
                                os.path.join(ws, "couchmix_sdk.gd"))
                for preset in renderer.PRESETS:
                    with self.subTest(template=name, preset=preset):
                        r = subprocess.run([godot, "--headless", *renderer.godot_args(preset), "--path", ws,
                                            "--quit-after", "5"],
                                           capture_output=True, text=True, timeout=120, env=env)
                        out = r.stdout + r.stderr
                        self.assertEqual(r.returncode, 0, out)
                        self.assertNotRegex(out, r"SCRIPT ERROR|Parse Error|ERROR:", out)


if __name__ == "__main__":
    unittest.main()
