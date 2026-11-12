#!/usr/bin/env python3
"""Build stock Defold 1.14.1 ARM64 Couchmix benchmark carts (.cmx)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import uuid

from fetch import fetch, sha256
from gen_assets import generate_all

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
DEFAULT_OUT_ROOT = Path(os.environ.get("COUCHMIX_DEFOLD_BENCH_OUT", "/tmp/couchmix-defold-bench"))

# Stock Defold 1.14.1 on arm64-linux ships OpenGL ES (GraphicsAdapterOpenGLES,
# libgraphics_opengles.a -> libEGL.so.1 + libGLESv2.so.2) and Vulkan
# (GraphicsAdapterVulkan, libgraphics_vulkan.a -> libvulkan.so.1) linked into
# the same unmodified dmengine_release binary. Desktop libGL is not shipped for
# arm64-linux in Defold SDK (verified in defoldsdk/extender/build.yml).
# Both "opengl" and "opengles" target GraphicsAdapterOpenGLES and report
# renderer="opengl_es" / graphics_api="opengles" in gamebox-build.json and
# ENGINE_BENCH ready telemetry.
RENDERERS: dict[str, dict[str, object]] = {
    "opengl": {
        "adapter_flag": "opengles",
        "expected_family": "opengles",
        "reported_renderer": "opengl_es",
        "graphics_api": "opengles",
        "glsl": "true",
        "spirv": "false",
        "label": "OpenGL ES 3.x (stock arm64-linux GLES)",
    },
    "opengles": {
        "adapter_flag": "opengles",
        "expected_family": "opengles",
        "reported_renderer": "opengl_es",
        "graphics_api": "opengles",
        "glsl": "true",
        "spirv": "false",
        "label": "OpenGL ES 3.x (stock arm64-linux GLES)",
    },
    "vulkan": {
        "adapter_flag": "vulkan",
        "expected_family": "vulkan",
        "reported_renderer": "vulkan",
        "graphics_api": "vulkan",
        "glsl": "false",
        "spirv": "true",
        "label": "Vulkan 1.x (stock arm64-linux Vulkan)",
    },
}


def ensure_assets() -> None:
    assets_dir = HERE / "project" / "assets"
    required = [
        assets_dir / "sphere.gltf",
        assets_dir / "postfx_quad.gltf",
        assets_dir / "sprite_0.png",
        assets_dir / "glow_0.png",
        assets_dir / "pal_0.png",
    ]
    if not all(p.is_file() for p in required):
        generate_all(assets_dir)


def stage_renderer(
    work_root: Path,
    cache: Path,
    pin: dict,
    renderer: str,
    variant: str,
) -> dict[str, Path]:
    spec = RENDERERS[renderer]
    rdir = work_root / renderer / variant
    if rdir.exists():
        shutil.rmtree(rdir)
    project_dir = rdir / "project"
    bin_cache_dir = rdir / "bin_cache" / "arm64-linux"
    bundle_dir = rdir / "bundle"
    tree_dir = rdir / "tree"

    shutil.copytree(
        HERE / "project",
        project_dir,
        ignore=shutil.ignore_patterns("build", ".internal"),
    )
    gp_path = project_dir / "game.project"
    gp_text = gp_path.read_text()
    gp_text += (
        "\n[bench]\n"
        f"expected_family = {spec['expected_family']}\n"
        f"configured_renderer = {spec['reported_renderer']}\n"
    )
    gp_path.write_text(gp_text)

    bin_cache_dir.mkdir(parents=True, exist_ok=True)
    bundle_dir.mkdir(parents=True, exist_ok=True)
    (tree_dir / "bin").mkdir(parents=True, exist_ok=True)

    engine_key = "dmengine_release" if variant == "release" else "dmengine_debug"
    cached_engine = cache / pin[engine_key]["file"]
    staged_engine = bin_cache_dir / "dmengine"
    shutil.copy2(cached_engine, staged_engine)
    staged_engine.chmod(0o755)
    if variant == "debug":
        unstripped = bin_cache_dir / "dmengine_unstripped"
        shutil.copy2(cached_engine, unstripped)
        unstripped.chmod(0o755)

    return {
        "rdir": rdir,
        "project": project_dir,
        "bin_cache": rdir / "bin_cache",
        "bundle": bundle_dir,
        "tree": tree_dir,
        "cached_engine": cached_engine,
    }


DEFAULT_BUILD_IMAGE = "couchmix-defold-bob:25"


def ensure_builder_image(image: str) -> None:
    res = subprocess.run(
        ["docker", "image", "inspect", image],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if res.returncode == 0:
        return
    if image == DEFAULT_BUILD_IMAGE and (HERE / "Dockerfile").is_file():
        subprocess.run(
            [
                "docker",
                "build",
                "--platform",
                "linux/arm64",
                "-t",
                image,
                str(HERE),
            ],
            check=True,
        )


def run_bob_docker(
    *,
    image: str,
    cache: Path,
    staged: dict[str, Path],
    renderer: str,
    variant: str,
) -> None:
    ensure_builder_image(image)
    spec = RENDERERS[renderer]
    cmd = [
        "docker",
        "run",
        "--rm",
        "--name",
        f"couchmix-defold-bob-{renderer}-{uuid.uuid4().hex[:10]}",
        "--platform",
        "linux/arm64",
        "--network",
        "none",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "--env",
        "HOME=/tmp",
        "--env",
        "JAVA_TOOL_OPTIONS=-Xmx2g",
        "--mount",
        f"type=bind,source={cache},target=/cache,readonly",
        "--mount",
        f"type=bind,source={staged['project']},target=/project",
        "--mount",
        f"type=bind,source={staged['bin_cache']},target=/bin-cache,readonly",
        "--mount",
        f"type=bind,source={staged['bundle']},target=/bundle",
        "--workdir",
        "/project",
        image,
        "java",
        "-jar",
        "/cache/bob.jar",
        "--platform=arm64-linux",
        "--architectures=arm64-linux",
        f"--variant={variant}",
        "--archive",
        f"--debug-output-glsl={spec['glsl']}",
        f"--debug-output-spirv={spec['spirv']}",
        "--binary-output=/bin-cache",
        "--bundle-output=/bundle",
        "clean",
        "build",
        "bundle",
    ]
    subprocess.run(cmd, check=True)


def pack_renderer(
    *,
    staged: dict[str, Path],
    pin: dict,
    renderer: str,
    variant: str,
    output: Path,
) -> dict[str, object]:
    spec = RENDERERS[renderer]
    bundle_dir = staged["bundle"]
    projectc_matches = sorted(bundle_dir.rglob("game.projectc"))
    if not projectc_matches:
        raise RuntimeError(f"bob.jar bundle produced no game.projectc under {bundle_dir}")
    app_bundle_dir = projectc_matches[0].parent

    tree_dir = staged["tree"]
    bin_dir = tree_dir / "bin"
    if bin_dir.exists():
        shutil.rmtree(bin_dir)
    bin_dir.mkdir(parents=True, exist_ok=True)

    exe_candidates = sorted(app_bundle_dir.glob("*.arm64"))
    if not exe_candidates:
        raise RuntimeError(f"No .arm64 binary found in {app_bundle_dir}")
    bundled_exe = exe_candidates[0]

    target_bin = bin_dir / "defold-bench"
    shutil.copy2(bundled_exe, target_bin)
    target_bin.chmod(0o755)

    for item in sorted(app_bundle_dir.iterdir()):
        if item == bundled_exe:
            continue
        if item.is_file():
            dst = bin_dir / item.name
            shutil.copy2(item, dst)
            dst.chmod(0o644)

    for req in ("game.projectc", "game.arci", "game.arcd", "game.dmanifest"):
        if not (bin_dir / req).is_file():
            raise RuntimeError(f"Missing required Defold archive file in bundle: {req}")

    manifest = {
        "couchmix": 1,
        "name": f"Defold Bench ({spec['reported_renderer']})",
        "version": "0.1.0",
        "creator": "Couchmix",
        "description": (
            f"Stock Defold {pin['version']} ARM64 benchmark cart: "
            f"{spec['label']}, sprite2d / overdraw / lit3d workloads."
        ),
        "players": 1,
        "runtime": "couchmix-1",
        "save": {"max_bytes": 33554432},
        "exec": [
            "bin/defold-bench",
            f"--graphics-adapter={spec['adapter_flag']}",
        ],
    }
    (tree_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")

    engine_key = "dmengine_release" if variant == "release" else "dmengine_debug"
    build_meta = {
        "builder": "console/carts/defold_bench/build.py",
        "engine": "defold",
        "defold": pin["version"],
        "release": pin["release"],
        "defold_sha1": pin["sha1"],
        "variant": variant,
        "platform": "arm64-linux",
        "requested_renderer": renderer,
        "renderer": spec["reported_renderer"],
        "graphics_api": spec["graphics_api"],
        "graphics_adapter_flag": f"--graphics-adapter={spec['adapter_flag']}",
        "arg_prefix": [],
        "bob_sha256": pin["bob"]["sha256"],
        "pinned_dmengine_sha256": pin[engine_key]["sha256"],
        "binary_sha256": sha256(target_bin),
        "arcd_sha256": sha256(bin_dir / "game.arcd"),
        "arci_sha256": sha256(bin_dir / "game.arci"),
    }
    (tree_dir / "gamebox-build.json").write_text(json.dumps(build_meta, indent=2) + "\n")

    output.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["python3", str(REPO / "dev" / "couchmix-pack"), str(tree_dir), "-o", str(output)],
        check=True,
    )

    retained_tree = output.parent / "tree"
    if retained_tree.exists():
        shutil.rmtree(retained_tree)
    shutil.copytree(tree_dir, retained_tree)

    return {
        "cart": str(output),
        "tree": str(retained_tree),
        "binary": str(retained_tree / "bin" / "defold-bench"),
        "engine": "defold",
        "version": pin["version"],
        "requested_renderer": renderer,
        "renderer": spec["reported_renderer"],
        "graphics_api": spec["graphics_api"],
        "variant": variant,
        "size_bytes": output.stat().st_size,
        "sha256": sha256(output),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--renderer",
        choices=tuple(RENDERERS.keys()),
        default="opengl",
        help="Graphics backend cart to build (opengl/opengles -> GLES, vulkan -> Vulkan).",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Build opengl, opengles, and vulkan carts under OUT_ROOT/<renderer>/defold-bench.cmx.",
    )
    parser.add_argument(
        "--variant",
        choices=("release", "debug"),
        default="release",
        help="Defold dmengine variant (default: release).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Output .cmx path (single-renderer mode; default: /tmp/couchmix-defold-bench/<renderer>/defold-bench.cmx).",
    )
    parser.add_argument(
        "--out-root",
        type=Path,
        default=DEFAULT_OUT_ROOT,
        help=f"Root directory for built carts and staging (default: {DEFAULT_OUT_ROOT}).",
    )
    parser.add_argument(
        "--image",
        default=os.environ.get("DEFOLD_BUILD_IMAGE", DEFAULT_BUILD_IMAGE),
        help="ARM64 Linux Docker image with Java 25 + X11 libs for Defold 1.14+ bob.jar.",
    )
    parser.add_argument(
        "--stage-only",
        action="store_true",
        help="Stage project and cached binaries into <out-root>/work without running Docker.",
    )
    parser.add_argument(
        "--pack-only",
        action="store_true",
        help="Pack already-bundled <out-root>/work/<renderer>/<variant>/bundle into .cmx without running Docker.",
    )
    args = parser.parse_args()

    if args.all and args.output is not None:
        parser.error("--output cannot be combined with --all")
    if args.stage_only and args.pack_only:
        parser.error("--stage-only and --pack-only are mutually exclusive")

    ensure_assets()
    pin = json.loads((HERE / "pin.json").read_text())
    cache = fetch(variant=args.variant).resolve()
    out_root = args.out_root.resolve()
    work_root = out_root / "work"

    target_renderers = ["opengl", "opengles", "vulkan"] if args.all else [args.renderer]
    results = []

    for renderer in target_renderers:
        out_cmx = (
            args.output.resolve()
            if (args.output is not None and not args.all)
            else (out_root / renderer / "defold-bench.cmx")
        )
        if args.pack_only:
            rdir = work_root / renderer / args.variant
            staged = {
                "rdir": rdir,
                "project": rdir / "project",
                "bin_cache": rdir / "bin_cache",
                "bundle": rdir / "bundle",
                "tree": rdir / "tree",
            }
        else:
            staged = stage_renderer(work_root, cache, pin, renderer, args.variant)
            if args.stage_only:
                results.append(
                    {
                        "staged": str(staged["rdir"]),
                        "renderer": renderer,
                        "variant": args.variant,
                        "cache": str(cache),
                    }
                )
                continue
            # Reuse opengl bundle for opengles when building --all since both use identical GLSL ES shaders & expected_family=opengles
            if args.all and renderer == "opengles":
                gl_bundle = work_root / "opengl" / args.variant / "bundle"
                if any(gl_bundle.rglob("game.projectc")):
                    shutil.rmtree(staged["bundle"])
                    shutil.copytree(gl_bundle, staged["bundle"])
                else:
                    run_bob_docker(
                        image=args.image,
                        cache=cache,
                        staged=staged,
                        renderer=renderer,
                        variant=args.variant,
                    )
            else:
                run_bob_docker(
                    image=args.image,
                    cache=cache,
                    staged=staged,
                    renderer=renderer,
                    variant=args.variant,
                )

        res = pack_renderer(
            staged=staged,
            pin=pin,
            renderer=renderer,
            variant=args.variant,
            output=out_cmx,
        )
        results.append(res)

    print(json.dumps(results if args.all else results[0], indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
