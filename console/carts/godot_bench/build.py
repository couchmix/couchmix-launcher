#!/usr/bin/env python3
"""Export the stock Godot 4.7.2 benchmark and pack native ARM64 Couchmix carts."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import struct
import subprocess
import sys
import uuid

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(HERE))
from fetch import fetch, sha256  # noqa: E402
from gen_assets import ensure_assets  # noqa: E402

RENDERERS = {
    "compatibility": ("gl_compatibility", "opengl3_es", "GL Compatibility", "compatibility_gles"),
    "compatibility_gl": ("gl_compatibility", "opengl3", "GL Compatibility", "compatibility_gl"),
    "mobile": ("mobile", "vulkan", "Mobile", "mobile"),
    "forward_plus": ("forward_plus", "vulkan", "Forward Plus", "forward_plus"),
}

SAVE_MAX_BYTES = 33554432  # 32 MiB so Godot's shader cache under user:// never hits quota


def resolve_thread_model(renderer: str, thread_model: str | int = "auto") -> int:
    """Resolve rendering thread model: 2 (separate) for Vulkan, 1 (safe/main) for GL/GLES."""
    if renderer not in RENDERERS:
        raise ValueError(f"unknown renderer profile: {renderer!r}")
    if thread_model == "auto":
        _, driver, _, _ = RENDERERS[renderer]
        return 2 if driver == "vulkan" else 1
    resolved = int(thread_model)
    if resolved not in (1, 2):
        raise ValueError(f"unsupported thread_model: {thread_model!r}")
    return resolved


def resolve_shader_baker(renderer: str, shader_baker: str | bool = "auto") -> bool:
    """Resolve Godot 4.7 Shader Baker state (supported on Vulkan RD profiles only)."""
    if renderer not in RENDERERS:
        raise ValueError(f"unknown renderer profile: {renderer!r}")
    _, driver, _, _ = RENDERERS[renderer]
    if isinstance(shader_baker, bool):
        return shader_baker and driver == "vulkan"
    if shader_baker in ("auto", "on"):
        return driver == "vulkan"
    if shader_baker == "off":
        return False
    raise ValueError(f"unsupported shader_baker mode: {shader_baker!r}")


def list_pck_entries(pck_path: Path) -> list[tuple[str, int]]:
    """Return (path, byte_size) entries from a Godot 4 GDPC pack file."""
    data = pck_path.read_bytes()
    if data[:4] != b"GDPC":
        raise ValueError(f"invalid GDPC magic in {pck_path}")
    pack_version = struct.unpack_from("<I", data, 4)[0]
    _, dir_base = struct.unpack_from("<QQ", data, 24)
    offset = dir_base if pack_version >= 3 else 88
    count = struct.unpack_from("<I", data, offset)[0]
    offset += 4
    entries: list[tuple[str, int]] = []
    for _ in range(count):
        path_len = struct.unpack_from("<I", data, offset)[0]
        offset += 4
        entry_path = data[offset : offset + path_len].rstrip(b"\x00").decode("utf-8", "replace")
        offset += path_len
        _, file_size = struct.unpack_from("<QQ", data, offset)
        offset += 36  # offset (8) + size (8) + md5 (16) + flags (4)
        entries.append((entry_path, file_size))
    return entries


def stage_one(
    *,
    renderer: str,
    lighting: str,
    out_dir: Path,
    thread_model: str | int = "auto",
    shader_baker: str | bool = "auto",
) -> tuple[Path, Path]:
    ensure_assets()
    method, driver, feature, renderer_label = RENDERERS[renderer]
    resolved_thread_model = resolve_thread_model(renderer, thread_model)
    resolved_shader_baker = resolve_shader_baker(renderer, shader_baker)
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
    settings = settings.replace(
        "driver/threads/thread_model=1",
        f"driver/threads/thread_model={resolved_thread_model}",
    )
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

    presets_path = project / "export_presets.cfg"
    presets = presets_path.read_text()
    presets = presets.replace("texture_format/s3tc_bptc=true", "texture_format/s3tc_bptc=false")
    baker_line = f"shader_baker/enabled={str(resolved_shader_baker).lower()}"
    if "shader_baker/enabled=" in presets:
        presets = presets.replace("shader_baker/enabled=false", baker_line)
        presets = presets.replace("shader_baker/enabled=true", baker_line)
    else:
        presets = presets.rstrip("\n") + f"\n{baker_line}\n"
    presets_path.write_text(presets)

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
    shader_baker: str | bool = "auto",
) -> list[str]:
    method, _, _, _ = RENDERERS[renderer]
    resolved_shader_baker = resolve_shader_baker(renderer, shader_baker)
    editor = f'Godot_v{pin["version"]}-stable_linux.arm64'
    container_name = f"couchmix-godot-bench-export-{renderer.replace('_', '-')}-{uuid.uuid4().hex[:10]}"
    base_cmd = [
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
    ]
    if not resolved_shader_baker:
        return base_cmd + [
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

    # Godot 4.7's ShaderBakerExportPluginPlatformVulkan only bakes core RD shaders
    # (.godot/shader_cache/*/*.vulkan.cache) when the editor initializes the matching
    # RD renderer (mobile / forward_plus) rather than --headless's dummy rasterizer.
    # Start headless wlroots (labwc) + Mesa Lavapipe inside couchmix-sim:m021 when
    # available, falling back cleanly to --headless otherwise.
    console_dir = (REPO / "console").resolve()
    bake_script = (
        "if command -v labwc >/dev/null 2>&1 && [ -f /usr/share/vulkan/icd.d/lvp_icd.json ] "
        "&& [ -f /console/sim/start-labwc.sh ]; then "
        "CONSOLE=/console . /console/sim/start-labwc.sh >/dev/null && unset DISPLAY && "
        "export VK_ICD_FILENAMES=/usr/share/vulkan/icd.d/lvp_icd.json && "
        f"/cache/{shlex.quote(editor)} --display-driver wayland --audio-driver Dummy "
        f"--rendering-method {shlex.quote(method)} --rendering-driver vulkan "
        f"--path /project --export-{shlex.quote(variant)} 'Couchmix ARM64' /out/bin/godot-bench; "
        "RC=$?; pkill -u \"$(id -u)\" labwc 2>/dev/null || true; exit $RC; "
        "else "
        f"exec /cache/{shlex.quote(editor)} --headless --path /project "
        f"--export-{shlex.quote(variant)} 'Couchmix ARM64' /out/bin/godot-bench; "
        "fi"
    )
    return base_cmd + [
        "--mount",
        f"type=bind,source={console_dir},target=/console,readonly",
        "--workdir",
        "/project",
        image,
        "sh",
        "-c",
        bake_script,
    ]


def pack_one(
    *,
    renderer: str,
    variant: str,
    lighting: str,
    out_dir: Path,
    explicit_output: Path | None,
    pin: dict,
    thread_model: str | int = "auto",
    shader_baker: str | bool = "auto",
) -> dict:
    method, driver, feature, renderer_label = RENDERERS[renderer]
    resolved_thread_model = resolve_thread_model(renderer, thread_model)
    resolved_shader_baker = resolve_shader_baker(renderer, shader_baker)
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

    exec_args = [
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
    ]
    if resolved_thread_model == 2:
        exec_args.extend(["--render-thread", "separate"])
    exec_args.append("--")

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
        "exec": exec_args,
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
        "rendering_thread_model": resolved_thread_model,
        "shader_baker": resolved_shader_baker,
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
        "rendering_thread_model": resolved_thread_model,
        "shader_baker": resolved_shader_baker,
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
    parser.add_argument(
        "--thread-model",
        choices=("auto", "1", "2"),
        default="auto",
        help="rendering thread model: auto = 2 (separate) for Vulkan and 1 (main) for GL/GLES (default: auto)",
    )
    parser.add_argument(
        "--shader-baker",
        choices=("auto", "on", "off"),
        default="auto",
        help="Godot 4.7 SPIR-V shader baker for Vulkan RD profiles (default: auto = enabled on mobile/forward_plus, disabled on compatibility)",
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
                thread_model=args.thread_model,
                shader_baker=args.shader_baker,
            )
        return

    ensure_assets()
    cache = fetch().resolve()
    for renderer in targets:
        project, tree = stage_one(
            renderer=renderer,
            lighting=args.lighting,
            out_dir=args.out_dir,
            thread_model=args.thread_model,
            shader_baker=args.shader_baker,
        )
        cmd = docker_export_command(
            renderer=renderer,
            variant=args.variant,
            image=args.image,
            cache=cache,
            project=project,
            tree=tree,
            pin=pin,
            shader_baker=args.shader_baker,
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
            thread_model=args.thread_model,
            shader_baker=args.shader_baker,
        )


if __name__ == "__main__":
    main()
