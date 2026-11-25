"""Unit tests for console/carts/defold_bench (gen_assets.py, materials/atlases, build.py)."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock
import zipfile

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFOLD_BENCH_DIR = REPO_ROOT / "console" / "carts" / "defold_bench"
BENCH_DIR = REPO_ROOT / "console" / "bench"
PI_DIR = REPO_ROOT / "console" / "pi"
TESTS_DIR = REPO_ROOT / "console" / "tests"
for _p in (str(BENCH_DIR), str(PI_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from png_rgba import read_rgba_png  # noqa: E402
import sbc_bench  # noqa: E402


def _load_defold_modules() -> tuple[types.ModuleType, types.ModuleType, types.ModuleType]:
    """Load defold_bench/{fetch,gen_assets,build}.py without polluting sys.modules['build'|'gen_assets']
    so test_defold_bench.py and test_godot_bench.py coexist cleanly in one unittest run."""
    saved = {k: sys.modules.get(k) for k in ("fetch", "gen_assets", "build")}
    try:
        loaded: dict[str, types.ModuleType] = {}
        for mod_name, private_name in (
            ("fetch", "_defold_bench_fetch"),
            ("gen_assets", "_defold_bench_gen_assets"),
            ("build", "_defold_bench_build"),
        ):
            spec = importlib.util.spec_from_file_location(private_name, DEFOLD_BENCH_DIR / f"{mod_name}.py")
            assert spec is not None and spec.loader is not None
            mod = importlib.util.module_from_spec(spec)
            sys.modules[private_name] = mod
            sys.modules[mod_name] = mod
            spec.loader.exec_module(mod)
            loaded[mod_name] = mod
        return loaded["fetch"], loaded["gen_assets"], loaded["build"]
    finally:
        for k, prev in saved.items():
            if prev is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = prev


_, defold_gen_assets, defold_build = _load_defold_modules()


class TestDefoldGenAssets(unittest.TestCase):
    def test_untinted_white_textures_dimensions_and_pixels(self) -> None:
        white = (1.0, 1.0, 1.0)

        sprite_raw = defold_gen_assets.gen_checker_circle(32, white)
        self.assertEqual(len(sprite_raw), 32 * 32 * 4)

        def spx(x: int, y: int) -> tuple[int, int, int, int]:
            i = (y * 32 + x) * 4
            return (sprite_raw[i], sprite_raw[i + 1], sprite_raw[i + 2], sprite_raw[i + 3])

        for cx, cy in ((0, 0), (31, 0), (0, 31), (31, 31)):
            self.assertEqual(spx(cx, cy), (0, 0, 0, 0))
        self.assertEqual(spx(16, 16), (round(0.96 * 255), round(0.96 * 255), round(0.96 * 255), 255))
        self.assertEqual(spx(12, 16), (round(0.58 * 255), round(0.58 * 255), round(0.58 * 255), 255))
        for y in range(32):
            for x in range(32):
                r, g, b, _ = spx(x, y)
                self.assertEqual((r, g), (g, b))

        glow_raw = defold_gen_assets.gen_radial_overdraw(256, white)
        self.assertEqual(len(glow_raw), 256 * 256 * 4)
        center_idx = (128 * 256 + 128) * 4
        self.assertEqual(tuple(glow_raw[center_idx : center_idx + 4]), (255, 255, 255, round(0.18 * 255)))
        expected_corner_alpha = defold_gen_assets.clamp(0.168 * math.exp(-2.4 * 2.0) + 0.012, 0.012, 0.18)
        self.assertEqual(
            tuple(glow_raw[0:4]),
            (round(0.45 * 255), round(0.45 * 255), round(0.45 * 255), round(expected_corner_alpha * 255)),
        )

        pal_raw = defold_gen_assets.gen_solid_rgba(4, white)
        self.assertEqual(len(pal_raw), 4 * 4 * 4)
        self.assertEqual(pal_raw, bytes([255, 255, 255, 255]) * 16)

    def test_gltf_meshes_geometry(self) -> None:
        sphere = defold_gen_assets.gen_sphere_gltf()
        self.assertEqual(sphere["asset"]["version"], "2.0")
        # 16 radial segments x 9 lat rings x 2 tris x 3 indices = 864 indices (288 tris)
        self.assertEqual(sphere["accessors"][3]["count"], 864)
        uri = sphere["buffers"][0]["uri"]
        self.assertTrue(uri.startswith("data:application/octet-stream;base64,"))
        raw_blob = base64.b64decode(uri.split(",", 1)[1])
        self.assertEqual(len(raw_blob), sphere["buffers"][0]["byteLength"])

        quad = defold_gen_assets.gen_postfx_quad_gltf()
        self.assertEqual(quad["accessors"][0]["count"], 4)
        self.assertEqual(quad["accessors"][3]["count"], 6)

    def test_generate_all_deterministic_and_matches_checked_in_assets(self) -> None:
        expected_files = [
            "sprite_white.png",
            "glow_white.png",
            "pal_white.png",
            "sphere.gltf",
            "postfx_quad.gltf",
        ]
        for i in range(6):
            expected_files.extend([f"sprite_{i}.png", f"glow_{i}.png", f"pal_{i}.png"])

        with tempfile.TemporaryDirectory() as tmp:
            out_a = Path(tmp) / "a"
            out_b = Path(tmp) / "b"
            defold_gen_assets.generate_all(out_a)
            defold_gen_assets.generate_all(out_b)

            for name in expected_files:
                self.assertEqual((out_a / name).read_bytes(), (out_b / name).read_bytes(), name)
                checked_in = DEFOLD_BENCH_DIR / "project" / "assets" / name
                self.assertTrue(checked_in.is_file(), f"missing checked-in asset {checked_in}")
                self.assertEqual((out_a / name).read_bytes(), checked_in.read_bytes(), name)

            w_sp, h_sp, b_sp = read_rgba_png(out_a / "sprite_white.png")
            self.assertEqual((w_sp, h_sp), (32, 32))
            self.assertEqual(b_sp, defold_gen_assets.gen_checker_circle(32, (1.0, 1.0, 1.0)))

            w_gl, h_gl, b_gl = read_rgba_png(out_a / "glow_white.png")
            self.assertEqual((w_gl, h_gl), (256, 256))
            self.assertEqual(b_gl, defold_gen_assets.gen_radial_overdraw(256, (1.0, 1.0, 1.0)))

            w_pl, h_pl, b_pl = read_rgba_png(out_a / "pal_white.png")
            self.assertEqual((w_pl, h_pl), (4, 4))
            self.assertEqual(b_pl, defold_gen_assets.gen_solid_rgba(4, (1.0, 1.0, 1.0)))


class TestMaterialsAtlasesAndProjectConfig(unittest.TestCase):
    def test_stock_pin_untouched(self) -> None:
        pin = json.loads((DEFOLD_BENCH_DIR / "pin.json").read_text())
        self.assertEqual(pin["version"], "1.14.1")
        self.assertEqual(
            pin["dmengine_release"]["sha256"],
            "8420cb21bf28279a7aec6e178a725a0bacde4c0f9364f378d616aaa480b88fa8",
        )
        self.assertEqual(
            pin["bob"]["sha256"],
            "f47e0d21fee84c3c1f56adfe5feb1c328f83df9e4fe26f2616a5392b9b710b45",
        )

    def test_atlases_trim_mode(self) -> None:
        sprites_atlas = (DEFOLD_BENCH_DIR / "project" / "assets" / "sprites.atlas").read_text()
        self.assertEqual(sprites_atlas.count("sprite_trim_mode: SPRITE_TRIM_MODE_8"), 6)
        for i in range(6):
            self.assertIn(f'image: "/assets/sprite_{i}.png"', sprites_atlas)

        overdraw_atlas = (DEFOLD_BENCH_DIR / "project" / "assets" / "overdraw.atlas").read_text()
        self.assertNotIn("sprite_trim_mode", overdraw_atlas)
        for i in range(6):
            self.assertIn(f'image: "/assets/glow_{i}.png"', overdraw_atlas)

    def test_batch2d_material_and_shaders(self) -> None:
        mat_dir = DEFOLD_BENCH_DIR / "project" / "materials"
        mat = (mat_dir / "batch2d.material").read_text()
        self.assertIn('name: "batch2d"', mat)
        self.assertIn('tags: "tile"', mat)
        self.assertIn("vertex_space: VERTEX_SPACE_WORLD", mat)
        self.assertIn('vertex_program: "/materials/batch2d.vp"', mat)
        self.assertIn('fragment_program: "/materials/batch2d.fp"', mat)
        self.assertIn('name: "mtx_viewproj"', mat)
        self.assertIn("type: CONSTANT_TYPE_VIEWPROJ", mat)
        self.assertIn('name: "tex0"', mat)
        self.assertIn("WRAP_MODE_CLAMP_TO_EDGE", mat)
        self.assertIn("FILTER_MODE_MIN_LINEAR", mat)
        self.assertIn("FILTER_MODE_MAG_LINEAR", mat)

        vp = (mat_dir / "batch2d.vp").read_text()
        self.assertIn("#version 140", vp)
        self.assertIn("in highp vec3 position;", vp)
        self.assertIn("in mediump vec2 texcoord0;", vp)
        self.assertIn("in mediump vec4 color;", vp)
        self.assertIn("gl_Position = mtx_viewproj * vec4(position, 1.0);", vp)

        fp = (mat_dir / "batch2d.fp").read_text()
        self.assertIn("#version 140", fp)
        self.assertIn("uniform mediump sampler2D tex0;", fp)
        self.assertIn("vec4(t.rgb * var_color.rgb, t.a * var_color.a)", fp)

    def test_lit3d_instancing_material_and_shader_optimizations(self) -> None:
        mat_dir = DEFOLD_BENCH_DIR / "project" / "materials"
        mat = (mat_dir / "lit3d.material").read_text()
        self.assertIn("vertex_space: VERTEX_SPACE_LOCAL", mat)
        self.assertIn('name: "mtx_viewproj"', mat)
        self.assertIn("type: CONSTANT_TYPE_VIEWPROJ", mat)
        self.assertNotIn("CONSTANT_TYPE_WORLD", mat)
        self.assertNotIn("CONSTANT_TYPE_VIEW\n", mat)
        self.assertNotIn("CONSTANT_TYPE_PROJECTION", mat)
        self.assertIn('name: "inst_color"', mat)
        self.assertIn("step_function: VERTEX_STEP_FUNCTION_INSTANCE", mat)

        vp = (mat_dir / "lit3d.vp").read_text()
        self.assertIn("in highp mat4 mtx_world;", vp)
        self.assertIn("in mediump vec4 inst_color;", vp)
        self.assertIn("out mediump vec3 var_inst_color;", vp)
        self.assertIn("gl_Position = mtx_viewproj * wp;", vp)

        fp = (mat_dir / "lit3d.fp").read_text()
        self.assertIn("in mediump vec3 var_inst_color;", fp)
        self.assertIn("texture(tex0, var_texcoord0).rgb * var_inst_color", fp)
        self.assertIn("omv2 * omv2 * omv", fp)
        self.assertNotIn("pow(1.0 - VdotH", fp)

    def test_render_script_and_game_project_trims(self) -> None:
        rs = (DEFOLD_BENCH_DIR / "project" / "render" / "bench.render_script").read_text()
        self.assertNotIn("BUFFER_TYPE_STENCIL_BIT", rs)
        self.assertNotIn("set_stencil_mask", rs)
        # Only 3 render.clear calls remain: clear_rt (overdraw pass 1), clear_3d (lit3d), clear_2d (sprite2d)
        self.assertEqual(rs.count("render.clear("), 3)

        gp = (DEFOLD_BENCH_DIR / "project" / "game.project").read_text()
        self.assertIn("[mesh]\nmax_count = 16", gp)
        self.assertIn("[particle_fx]\nmax_count = 0", gp)
        self.assertIn("[sound]\nmax_sound_instances = 0", gp)
        self.assertIn("[physics]\nmax_collisions = 0\nmax_contacts = 0", gp)


class TestDefoldBuildStagingAndPacking(unittest.TestCase):
    def test_stage_and_pack_all_renderers_and_sbc_bench_uncapped_args(self) -> None:
        pin = json.loads((DEFOLD_BENCH_DIR / "pin.json").read_text())

        def fake_pack(cmd: list[str], check: bool = True) -> None:
            tree_arg = Path(cmd[2])
            out_arg = Path(cmd[4])
            out_arg.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(out_arg, "w") as zf:
                for p in sorted(tree_arg.rglob("*")):
                    if p.is_file():
                        zf.write(p, p.relative_to(tree_arg).as_posix())

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_cache = root / "cache"
            fake_cache.mkdir(parents=True, exist_ok=True)
            fake_engine = b"\x7fELFstub-dmengine-release"
            (fake_cache / pin["dmengine_release"]["file"]).write_bytes(fake_engine)
            expected_bin_sha = hashlib.sha256(fake_engine).hexdigest()

            work_root = root / "out" / "work"
            cases = (
                ("opengl", "opengles", "opengl_es", "opengles"),
                ("opengles", "opengles", "opengl_es", "opengles"),
                ("vulkan", "vulkan", "vulkan", "vulkan"),
            )
            for renderer, exp_adapter, exp_reported, exp_api in cases:
                with self.subTest(renderer=renderer):
                    staged = defold_build.stage_renderer(work_root, fake_cache, pin, renderer, "release")
                    gp_staged = (staged["project"] / "game.project").read_text()
                    self.assertIn(f"expected_family = {exp_adapter}", gp_staged)
                    self.assertIn(f"configured_renderer = {exp_reported}", gp_staged)
                    self.assertTrue((staged["project"] / "materials" / "batch2d.material").is_file())
                    self.assertTrue((staged["project"] / "assets" / "sprite_white.png").is_file())
                    self.assertTrue((staged["project"] / "assets" / "glow_white.png").is_file())
                    self.assertTrue((staged["project"] / "assets" / "pal_white.png").is_file())

                    app_bundle = staged["bundle"] / "Couchmix Defold Bench"
                    app_bundle.mkdir(parents=True, exist_ok=True)
                    (app_bundle / "CouchmixDefoldBench.arm64").write_bytes(fake_engine)
                    for arc_name in ("game.projectc", "game.arci", "game.arcd", "game.dmanifest"):
                        (app_bundle / arc_name).write_bytes(f"stub-{arc_name}".encode("utf-8"))

                    out_cmx = root / "out" / renderer / "defold-bench.cmx"
                    with mock.patch.object(defold_build.subprocess, "run", side_effect=fake_pack):
                        rec = defold_build.pack_renderer(
                            staged=staged,
                            pin=pin,
                            renderer=renderer,
                            variant="release",
                            output=out_cmx,
                        )

                    self.assertEqual(rec["renderer"], exp_reported)
                    self.assertEqual(rec["graphics_api"], exp_api)

                    retained = Path(rec["tree"])
                    manifest = json.loads((retained / "manifest.json").read_text())
                    build_meta = json.loads((retained / "gamebox-build.json").read_text())
                    self.assertEqual(
                        manifest["exec"],
                        ["bin/defold-bench", f"--graphics-adapter={exp_adapter}"],
                    )
                    self.assertEqual(build_meta["binary_sha256"], expected_bin_sha)
                    self.assertEqual(build_meta["arg_prefix"], [])

                    cart_info = sbc_bench.inspect_cart(str(out_cmx))
                    self.assertEqual(cart_info["engine"], "defold")
                    self.assertEqual(cart_info["renderer"], exp_reported)
                    self.assertEqual(cart_info["graphics_api"], exp_api)
                    self.assertEqual(cart_info["arg_prefix"], [])

                    uncapped_args = sbc_bench.build_cart_args(cart_info, "lit3d", "warm_uncapped", fixed_seconds=8.0)
                    self.assertEqual(
                        uncapped_args,
                        [
                            "--workload=lit3d",
                            "--mode=fixed",
                            "--vsync=off",
                            "--config=display.vsync=0",
                            "--config=display.swap_interval=0",
                            "--duration=8",
                        ],
                    )


if __name__ == "__main__":
    unittest.main()
