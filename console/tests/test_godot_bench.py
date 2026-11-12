"""Unit tests for console/carts/godot_bench (gen_assets.py, build.py, configs)."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

REPO_ROOT = Path(__file__).resolve().parents[2]
GODOT_BENCH_DIR = REPO_ROOT / "console" / "carts" / "godot_bench"
BENCH_DIR = REPO_ROOT / "console" / "bench"
TESTS_DIR = REPO_ROOT / "console" / "tests"
for _p in (str(GODOT_BENCH_DIR), str(BENCH_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import build as godot_bench_build  # noqa: E402
import gen_assets  # noqa: E402
import sbc_bench  # noqa: E402


def _make_synthetic_pck(entries: list[tuple[str, bytes]], pack_version: int = 3) -> bytes:
    """Construct a minimal Godot 4 GDPC v2 or v3 binary for testing list_pck_entries."""
    blob = bytearray()
    offsets: list[tuple[str, int, int, bytes]] = []
    for rel_path, payload in entries:
        offsets.append((rel_path, len(blob), len(payload), hashlib.md5(payload).digest()))
        blob.extend(payload)

    directory = bytearray(struct.pack("<I", len(entries)))
    for rel_path, off, size, md5_raw in offsets:
        raw_name = rel_path.encode("utf-8")
        pad = (4 - (len(raw_name) % 4)) % 4
        raw_name_padded = raw_name + (b"\x00" * pad)
        directory.extend(struct.pack("<I", len(raw_name_padded)))
        directory.extend(raw_name_padded)
        directory.extend(struct.pack("<QQ", off, size))
        directory.extend(md5_raw)
        directory.extend(struct.pack("<I", 0))

    if pack_version >= 3:
        header_size = 4 + 20 + 16 + 64  # magic + 5 uint32 + file_base/dir_base + 16 reserved uint32
        file_base = header_size
        dir_base = header_size + len(blob)
        header = (
            b"GDPC"
            + struct.pack("<IIIII", pack_version, 4, 7, 2, 0)
            + struct.pack("<QQ", file_base, dir_base)
            + (b"\x00" * 64)
        )
        return bytes(header) + bytes(blob) + bytes(directory)

    header = (
        b"GDPC"
        + struct.pack("<IIIII", 2, 4, 7, 2, 0)
        + struct.pack("<Q", 0)
        + (b"\x00" * 56)
    )
    assert len(header) == 88
    return bytes(header) + bytes(directory) + bytes(blob)


class TestGenAssets(unittest.TestCase):
    def test_checker_circle_dimensions_and_pixel_values(self) -> None:
        raw = gen_assets.gen_checker_circle(32)
        self.assertEqual(len(raw), 32 * 32 * 4)

        def px(x: int, y: int) -> tuple[int, int, int, int]:
            i = (y * 32 + x) * 4
            return (raw[i], raw[i + 1], raw[i + 2], raw[i + 3])

        # Corners are well outside max_r + 0.8 -> fully transparent (0, 0, 0, 0)
        for cx, cy in ((0, 0), (31, 0), (0, 31), (31, 31)):
            self.assertEqual(px(cx, cy), (0, 0, 0, 0))

        # Center cells: untinted (r == g == b), alternating 0.96 (245) and 0.58 (148), alpha 255
        self.assertEqual(px(16, 16), (round(0.96 * 255), round(0.96 * 255), round(0.96 * 255), 255))
        self.assertEqual(px(12, 16), (round(0.58 * 255), round(0.58 * 255), round(0.58 * 255), 255))

        # Every pixel is untinted grayscale so Sprite2D/MultiMesh instance colors tint identically
        soft_edge_seen = False
        white_rim_seen = False
        for y in range(32):
            for x in range(32):
                r, g, b, a = px(x, y)
                self.assertEqual(r, g)
                self.assertEqual(g, b)
                if 0 < a < 255:
                    soft_edge_seen = True
                if r == 255 and a == 255:
                    white_rim_seen = True
        self.assertTrue(soft_edge_seen, "expected soft antialiased edge pixels")
        self.assertTrue(white_rim_seen, "expected bright outer rim pixels")

    def test_radial_overdraw_dimensions_and_pixel_values(self) -> None:
        raw = gen_assets.gen_radial_overdraw(256)
        self.assertEqual(len(raw), 256 * 256 * 4)

        def px(x: int, y: int) -> tuple[int, int, int, int]:
            i = (y * 256 + x) * 4
            return (raw[i], raw[i + 1], raw[i + 2], raw[i + 3])

        # Center (~127.5, 127.5): r2 ~ 0 -> core ~ 1.0 (255), alpha ~ 0.18 (46)
        cr, cg, cb, ca = px(128, 128)
        self.assertEqual((cr, cg, cb), (255, 255, 255))
        self.assertEqual(ca, round(0.18 * 255))

        # Corner (0, 0): nx = -1, ny = -1 -> r2 = 2.0 -> core clamped to 0.45 (115), alpha ~ 0.0134 (3)
        er, eg, eb, ea = px(0, 0)
        expected_alpha = gen_assets.clamp(0.168 * math.exp(-2.4 * 2.0) + 0.012, 0.012, 0.18)
        self.assertEqual((er, eg, eb), (round(0.45 * 255),) * 3)
        self.assertEqual(ea, round(expected_alpha * 255))

    def test_generate_all_deterministic_and_matches_checked_in_assets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_a = Path(tmp) / "a"
            out_b = Path(tmp) / "b"
            gen_assets.generate_all(out_a)
            gen_assets.ensure_assets(out_b)

            for name in (
                "sprite_checker.png",
                "sprite_checker.png.import",
                "overdraw_glow.png",
                "overdraw_glow.png.import",
            ):
                self.assertEqual((out_a / name).read_bytes(), (out_b / name).read_bytes())
                checked_in = GODOT_BENCH_DIR / "project" / "assets" / name
                self.assertTrue(checked_in.is_file(), f"missing checked-in asset {checked_in}")
                self.assertEqual((out_a / name).read_bytes(), checked_in.read_bytes())

            w1, h1, b1 = gen_assets.read_rgba_png(out_a / "sprite_checker.png")
            self.assertEqual((w1, h1), (32, 32))
            self.assertEqual(b1, gen_assets.gen_checker_circle(32))

            w2, h2, b2 = gen_assets.read_rgba_png(out_a / "overdraw_glow.png")
            self.assertEqual((w2, h2), (256, 256))
            self.assertEqual(b2, gen_assets.gen_radial_overdraw(256))

            for imp_name, res_path in (
                ("sprite_checker.png.import", "res://assets/sprite_checker.png"),
                ("overdraw_glow.png.import", "res://assets/overdraw_glow.png"),
            ):
                imp = (out_a / imp_name).read_text()
                expected_md5 = hashlib.md5(res_path.encode("utf-8")).hexdigest()
                self.assertIn('importer="texture"', imp)
                self.assertIn('type="CompressedTexture2D"', imp)
                self.assertIn("compress/mode=0", imp)
                self.assertIn("mipmaps/generate=false", imp)
                self.assertIn("process/fix_alpha_border=false", imp)
                self.assertIn("detect_3d/compress_to=0", imp)
                self.assertIn(expected_md5, imp)
                # Godot 4 base-34 ResourceUID alphabet forbids 'l'
                uid_line = [ln for ln in imp.splitlines() if ln.startswith("uid=")][0]
                uid_body = uid_line.split("uid://", 1)[1].rstrip('"')
                self.assertNotIn("l", uid_body)


class TestBuildStagingAndPacking(unittest.TestCase):
    def test_no_scaling_3d_or_gdextension_in_project_or_builder(self) -> None:
        for path in (
            GODOT_BENCH_DIR / "project" / "project.godot",
            GODOT_BENCH_DIR / "project" / "export_presets.cfg",
            GODOT_BENCH_DIR / "build.py",
        ):
            text = path.read_text()
            self.assertNotIn("scaling_3d", text, f"unexpected scaling_3d in {path}")
            self.assertNotIn(".gdextension", text, f"unexpected gdextension in {path}")

    def test_stage_one_rewrites_across_all_profiles_and_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            cases = (
                ("compatibility", "auto", "auto", 1, False, "gl_compatibility", "opengl3_es", "GL Compatibility"),
                ("compatibility_gl", "auto", "on", 1, False, "gl_compatibility", "opengl3", "GL Compatibility"),
                ("mobile", "auto", "auto", 2, True, "mobile", "vulkan", "Mobile"),
                ("forward_plus", "auto", "auto", 2, True, "forward_plus", "vulkan", "Forward Plus"),
                ("mobile", "1", "off", 1, False, "mobile", "vulkan", "Mobile"),
                ("compatibility", "2", "off", 2, False, "gl_compatibility", "opengl3_es", "GL Compatibility"),
            )
            for renderer, tm_arg, sb_arg, exp_tm, exp_sb, exp_method, exp_driver, exp_feat in cases:
                with self.subTest(renderer=renderer, tm=tm_arg, sb=sb_arg):
                    project, tree = godot_bench_build.stage_one(
                        renderer=renderer,
                        lighting="lambert" if renderer == "mobile" else "vertex",
                        out_dir=out_dir,
                        thread_model=tm_arg,
                        shader_baker=sb_arg,
                    )
                    self.assertTrue((tree / "bin").is_dir())
                    for asset_name in (
                        "sprite_checker.png",
                        "sprite_checker.png.import",
                        "overdraw_glow.png",
                        "overdraw_glow.png.import",
                    ):
                        self.assertTrue((project / "assets" / asset_name).is_file())

                    pg = (project / "project.godot").read_text()
                    self.assertIn('window/stretch/mode="disabled"', pg)
                    self.assertNotIn("window/stretch/aspect", pg)
                    self.assertIn("viewport/hdr_2d=false", pg)
                    self.assertIn("gl_compatibility/item_buffer_size=32768", pg)
                    self.assertIn(f"driver/threads/thread_model={exp_tm}", pg)
                    self.assertIn(f'renderer/rendering_method="{exp_method}"', pg)
                    self.assertIn(f'renderer/rendering_method.mobile="{exp_method}"', pg)
                    self.assertIn(f'"{exp_feat}"', pg)
                    self.assertIn(f'bench/driver="{exp_driver}"', pg)
                    self.assertNotIn("scaling_3d", pg)
                    if exp_driver == "opengl3":
                        self.assertIn('gl_compatibility/driver.linuxbsd="opengl3"', pg)

                    ep = (project / "export_presets.cfg").read_text()
                    self.assertIn("texture_format/s3tc_bptc=false", ep)
                    self.assertIn("texture_format/etc2_astc=true", ep)
                    self.assertIn(f"shader_baker/enabled={str(exp_sb).lower()}", ep)

    def test_docker_export_command_uses_baker_on_vulkan_and_headless_on_gl(self) -> None:
        pin = json.loads((GODOT_BENCH_DIR / "pin.json").read_text())
        cache = Path("/tmp/fake-cache")
        proj = Path("/tmp/fake-proj")
        tree = Path("/tmp/fake-tree")

        compat_cmd = godot_bench_build.docker_export_command(
            renderer="compatibility",
            variant="release",
            image="couchmix-sim:m021",
            cache=cache,
            project=proj,
            tree=tree,
            pin=pin,
            shader_baker="auto",
        )
        self.assertIn("--headless", compat_cmd)
        self.assertIn("--network", compat_cmd)
        self.assertEqual(compat_cmd[compat_cmd.index("--network") + 1], "none")

        mobile_cmd = godot_bench_build.docker_export_command(
            renderer="mobile",
            variant="release",
            image="couchmix-sim:m021",
            cache=cache,
            project=proj,
            tree=tree,
            pin=pin,
            shader_baker="auto",
        )
        joined = " ".join(mobile_cmd)
        self.assertIn("start-labwc.sh", joined)
        self.assertIn("--rendering-method mobile", joined)
        self.assertIn("--rendering-driver vulkan", joined)

        mobile_off_cmd = godot_bench_build.docker_export_command(
            renderer="mobile",
            variant="release",
            image="couchmix-sim:m021",
            cache=cache,
            project=proj,
            tree=tree,
            pin=pin,
            shader_baker="off",
        )
        self.assertIn("--headless", mobile_off_cmd)
        self.assertNotIn("sh", mobile_off_cmd)

    def test_pack_one_manifest_exec_ordering_and_metadata(self) -> None:
        pin = json.loads((GODOT_BENCH_DIR / "pin.json").read_text())

        def fake_pack(cmd: list[str], check: bool = True) -> None:
            tree_arg = Path(cmd[2])
            out_arg = Path(cmd[4])
            with zipfile.ZipFile(out_arg, "w") as zf:
                for p in sorted(tree_arg.rglob("*")):
                    if p.is_file():
                        zf.write(p, p.relative_to(tree_arg).as_posix())

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            for renderer, exp_tm, exp_sb in (
                ("compatibility", 1, False),
                ("compatibility_gl", 1, False),
                ("mobile", 2, True),
                ("forward_plus", 2, True),
            ):
                _, tree = godot_bench_build.stage_one(
                    renderer=renderer,
                    lighting="pbr",
                    out_dir=out_dir,
                )
                (tree / "bin" / "godot-bench").write_bytes(b"\x7fELFstub")
                (tree / "bin" / "godot-bench.pck").write_bytes(b"GDPCstub")

                with mock.patch("build.subprocess.run", side_effect=fake_pack):
                    rec = godot_bench_build.pack_one(
                        renderer=renderer,
                        variant="release",
                        lighting="pbr",
                        out_dir=out_dir,
                        explicit_output=None,
                        pin=pin,
                    )

                self.assertEqual(rec["rendering_thread_model"], exp_tm)
                self.assertEqual(rec["shader_baker"], exp_sb)

                retained = Path(rec["tree"])
                manifest = json.loads((retained / "manifest.json").read_text())
                build_meta = json.loads((retained / "gamebox-build.json").read_text())
                exec_args = manifest["exec"]

                self.assertEqual(exec_args[-1], "--")
                sep_idx = exec_args.index("--")
                if exp_tm == 2:
                    self.assertIn("--render-thread", exec_args)
                    rt_idx = exec_args.index("--render-thread")
                    self.assertLess(rt_idx, sep_idx, "--render-thread must precede '--'")
                    self.assertEqual(exec_args[rt_idx + 1], "separate")
                else:
                    self.assertNotIn("--render-thread", exec_args)

                self.assertEqual(build_meta["rendering_thread_model"], exp_tm)
                self.assertEqual(build_meta["shader_baker"], exp_sb)
                self.assertIs(build_meta["fallback_to_opengl3"], False)

                # Ensure sbc_bench.inspect_cart parses the packed .cmx cleanly
                cart_info = sbc_bench.inspect_cart(rec["cart"])
                self.assertEqual(cart_info["engine"], "godot")
                self.assertEqual(cart_info["arg_prefix"], [])

    def test_list_pck_entries_v2_and_v3(self) -> None:
        sample = [
            ("assets/sprite_checker.png.import", b"abc"),
            (".godot/shader_cache/CanvasShaderRD/h/v.vulkan.cache", b"x" * 128),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for ver in (2, 3):
                p = Path(tmp) / f"pack-v{ver}.pck"
                p.write_bytes(_make_synthetic_pck(sample, pack_version=ver))
                parsed = godot_bench_build.list_pck_entries(p)
                self.assertEqual(parsed, [(k, len(v)) for k, v in sample])


if __name__ == "__main__":
    unittest.main()
