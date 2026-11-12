#!/usr/bin/env python3
"""Export the stock Godot 4.7.2 benchmark and pack native ARM64 Couchmix carts."""

import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import uuid

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(HERE))
from fetch import fetch, sha256  # noqa: E402

RENDERERS = {
    "compatibility": ("gl_compatibility", "opengl3_es", "GL Compatibility", "compatibility_gles"),
    "compatibility_gl": ("gl_compatibility", "opengl3", "GL Compatibility", "compatibility_gl"),
    "mobile": ("mobile", "vulkan", "Mobile", "mobile"),
    "forward_plus": ("forward_plus", "vulkan", "Forward Plus", "forward_plus"),
}

SAVE_MAX_BYTES = 33554432  # 32 MiB so Godot's shader cache under user:// never hits quota


def stage_one(
    *,
    renderer: str,
    lighting: str,
    out_dir: Path,
) -> tuple[Path, Path]:
    method, driver, feature, renderer_label = RENDERERS[renderer]
    force_vertex_shading = lighting == "vertex"
    profile_dir = (out_dir / renderer).resolve()
    stage_dir = profile_dir / "stage"
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    project = stage_dir / "project"
    tree = stage_dir / "tree"
    shutil.copytree(HERE / "project", project, ignore=shutil.ignore_patterns(".godot"))
    (tree / "bin").mkdir(parents=True, exist_ok=True)

    settings_path = project / "project.godot"
    settings = settings_path.read_text()
    settings = settings.replace('"GL Compatibility"', json.dumps(feature))
    for key in ("renderer/rendering_method", "renderer/rendering_method.mobile"):
        settings = settings.replace(f'{key}="gl_compatibility"', f'{key}="{method}"')
    if driver == "opengl3":
        settings = settings.replace(
            'gl_compatibility/driver.linuxbsd="opengl3_es"',
            'gl_compatibility/driver.linuxbsd="opengl3"',
        )
    settings = settings.replace(
        "[rendering]\n",
        "[rendering]\n"
        f"shading/overrides/force_vertex_shading={str(force_vertex_shading).lower()}\n",
    )
    settings += (
        f'\n[couchmix]\n'
        f'bench/renderer="{renderer_label}"\n'
        f'bench/driver="{driver}"\n'
        f'bench/lighting="{lighting}"\n'
    )
    settings_path.write_text(settings)
    return project, tree


def docker_export_command(
    *,
    renderer: str,
    variant: str,
    image: str,
    cache: Path,
    project: Path,
    tree: Path,
    pin: dict,
) -> list[str]:
    editor = f'Godot_v{pin["version"]}-stable_linux.arm64'
    container_name = f"couchmix-godot-bench-export-{renderer.replace('_', '-')}-{uuid.uuid4().hex[:10]}"
    return [
        "docker",
        "run",
        "--rm",
        "--name",
        container_name,
        "--platform",
        "linux/arm64",
        "--network",
        "none",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "--env",
        "HOME=/tmp",
        "--env",
        "XDG_DATA_HOME=/tmp/godot-data",
        "--mount",
        f"type=bind,source={cache},target=/cache,readonly",
        "--mount",
        f"type=bind,source={project},target=/project",
        "--mount",
        f"type=bind,source={tree},target=/out",
        "--workdir",
        "/project",
        image,
        f"/cache/{editor}",
        "--headless",
        "--path",
        "/project",
        f"--export-{variant}",
        "Couchmix ARM64",
        "/out/bin/godot-bench",
    ]


def pack_one(
    *,
    renderer: str,
    variant: str,
    lighting: str,
    out_dir: Path,
    explicit_output: Path | None,
    pin: dict,
) -> dict:
    method, driver, feature, renderer_label = RENDERERS[renderer]
    force_vertex_shading = lighting == "vertex"
    profile_dir = (out_dir / renderer).resolve()
    stage_dir = profile_dir / "stage"
    tree = stage_dir / "tree"
    output = (explicit_output or (profile_dir / "godot-bench.cmx")).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)

    binary = tree / "bin/godot-bench"
    packed_content = tree / "bin/godot-bench.pck"
    if not binary.is_file() or not packed_content.is_file():
        raise RuntimeError(f"Godot export ({renderer}) did not produce both executable and PCK in {tree}")
    binary.chmod(0o755)
    packed_content.chmod(0o644)

    name_suffix = f"{feature} / {driver}" if method == "gl_compatibility" else feature
    manifest = {
        "couchmix": 1,
        "name": f"Godot Bench ({name_suffix})",
        "version": "1.0.0",
        "creator": "Couchmix",
        "description": f"Stock Godot 4.7.2 benchmark: Wayland, {feature} ({driver}), sprite2d, overdraw, lit3d.",
        "players": 1,
        "runtime": "couchmix-1",
        "save": {"max_bytes": SAVE_MAX_BYTES},
        "exec": [
            "bin/godot-bench",
            "--display-driver",
            "wayland",
            "--rendering-method",
            method,
            "--rendering-driver",
            driver,
            "--audio-driver",
            "PulseAudio",
            "--fullscreen",
            "--",
        ],
    }
    (tree / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")

    build_meta = {
        "builder": "console/carts/godot_bench/build.py",
        "engine": "godot",
        "godot": pin["version"],
        "release": pin["release"],
        "variant": variant,
        "platform": "arm64-linux",
        "profile": renderer,
        "renderer": renderer_label,
        "graphics_api": driver,
        "graphics": f"{method}/{driver}",
        "rendering_thread_model": 1,
        "fallback_to_opengl3": False,
        "default_lighting": lighting,
        "force_vertex_shading": force_vertex_shading,
        "engine_sha256": sha256(binary),
        "pck_sha256": sha256(packed_content),
        "editor_archive_sha256": pin["editor"]["sha256"],
        "templates_archive_sha256": pin["templates"]["sha256"],
    }
    (tree / "gamebox-build.json").write_text(json.dumps(build_meta, indent=2) + "\n")

    subprocess.run(
        ["python3", str(REPO / "dev/couchmix-pack"), str(tree), "-o", str(output)],
        check=True,
    )

    retained = profile_dir / "tree"
    if retained.exists():
        shutil.rmtree(retained)
    shutil.copytree(tree, retained)
    shutil.rmtree(stage_dir, ignore_errors=True)

    record = {
        "cart": str(output),
        "tree": str(retained),
        "binary": str(retained / "bin/godot-bench"),
        "version": pin["version"],
        "profile": renderer,
        "renderer": renderer_label,
        "graphics_api": driver,
        "variant": variant,
        "lighting": lighting,
        "size_bytes": output.stat().st_size,
        "sha256": sha256(output),
    }
    print(json.dumps(record, sort_keys=True))
    return record


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--renderer",
        choices=tuple(RENDERERS),
        default="compatibility",
        help="renderer profile to build when --all is not set (default: compatibility = GLES3; compatibility_gl = Desktop OpenGL 3.3)",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="build all 4 profiles (compatibility, compatibility_gl, mobile, forward_plus) into --out-dir/<profile>/godot-bench.cmx",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(os.environ.get("COUCHMIX_GODOT_BENCH_OUT", "/tmp/couchmix-godot-bench")),
        help="base output directory (default: /tmp/couchmix-godot-bench)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="override output .cmx path (single-renderer mode only)",
    )
    parser.add_argument(
        "--image",
        default=os.environ.get("GODOT_BUILD_IMAGE", "couchmix-sim:m021"),
        help="ARM64 Linux Docker image used to run the stock Godot headless exporter",
    )
    parser.add_argument("--variant", choices=("release", "debug"), default="release")
    parser.add_argument(
        "--lighting",
        choices=("pbr", "lambert", "vertex"),
        default="pbr",
        help="default lit3d material profile baked into project settings (overridable via --lighting=... at runtime)",
    )
    parser.add_argument("--stage-only", action="store_true", help="stage project directories only")
    parser.add_argument("--pack-only", action="store_true", help="pack already-exported stage directories only")
    args = parser.parse_args()
    if args.all and args.output is not None:
        parser.error("--output cannot be combined with --all; use --out-dir instead")
    if args.stage_only and args.pack_only:
        parser.error("--stage-only and --pack-only are mutually exclusive")

    pin = json.loads((HERE / "pin.json").read_text())
    targets = tuple(RENDERERS) if args.all else (args.renderer,)

    if args.pack_only:
        for renderer in targets:
            pack_one(
                renderer=renderer,
                variant=args.variant,
                lighting=args.lighting,
                out_dir=args.out_dir,
                explicit_output=args.output,
                pin=pin,
            )
        return

    cache = fetch().resolve()
    for renderer in targets:
        project, tree = stage_one(renderer=renderer, lighting=args.lighting, out_dir=args.out_dir)
        cmd = docker_export_command(
            renderer=renderer,
            variant=args.variant,
            image=args.image,
            cache=cache,
            project=project,
            tree=tree,
            pin=pin,
        )
        if args.stage_only:
            print(shlex.join(cmd))
            continue
        subprocess.run(cmd, check=True)
        pack_one(
            renderer=renderer,
            variant=args.variant,
            lighting=args.lighting,
            out_dir=args.out_dir,
            explicit_output=args.output,
            pin=pin,
        )


if __name__ == "__main__":
    main()
