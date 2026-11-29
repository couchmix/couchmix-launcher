#!/usr/bin/env python3
"""Export the stock Godot probe and pack it as a Couchmix cart.

A Godot game ships as any engine's does: its own program. Here that's the
official Godot export template for linux arm64, as bin/probe, with the
exported pack beside it as bin/probe.pck, where the template looks for it.
The renderer is the game's choice: its project settings, and the
--rendering-method and --rendering-driver in the manifest's "exec"."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import uuid

from fetch import fetch, sha256

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
RENDERERS = {
    "compatibility": ("gl_compatibility", "opengl3_es", "GL Compatibility"),
    "mobile": ("mobile", "vulkan", "Mobile"),
    "forward_plus": ("forward_plus", "vulkan", "Forward Plus"),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path,
                        help="default: CACHE/VERSION/RENDERER/VARIANT[/SCENE/LIGHTING]/probe.cmx")
    parser.add_argument("--image", default=os.environ.get("GODOT_BUILD_IMAGE", "couchmix-sim:m021"))
    parser.add_argument("--renderer", choices=tuple(RENDERERS), default="compatibility")
    parser.add_argument("--scene", choices=("unshaded", "lit"), default="unshaded")
    parser.add_argument("--lighting", choices=("pbr", "vertex", "lambert"), default="pbr")
    parser.add_argument("--thread-model", type=int, choices=(1, 2), default=1)
    args = parser.parse_args()
    if args.lighting != "pbr" and args.scene != "lit":
        parser.error("--lighting vertex and --lighting lambert require --scene lit")
    pin = json.loads((HERE / "pin.json").read_text())
    cache = fetch(("editor", "templates")).resolve()
    profile_cache = cache / args.renderer / "release"
    if args.scene != "unshaded" or args.lighting != "pbr":
        profile_cache = profile_cache / args.scene / args.lighting
    if args.thread_model != 1:
        profile_cache = profile_cache / f"threads-{args.thread_model}"
    profile_cache.mkdir(parents=True, exist_ok=True)
    method, driver, feature = RENDERERS[args.renderer]
    force_vertex_shading = args.lighting == "vertex"
    output = (args.output or profile_cache / "probe.cmx").resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    editor = f'Godot_v{pin["version"]}-stable_linux.arm64'
    with tempfile.TemporaryDirectory(prefix="export-", dir=profile_cache) as temporary:
        work = Path(temporary)
        project = work / "project"
        shutil.copytree(HERE / "project", project, ignore=shutil.ignore_patterns(".godot"))
        settings_path = project / "project.godot"
        settings = settings_path.read_text()
        settings = settings.replace('"GL Compatibility"', json.dumps(feature))
        for key in ("renderer/rendering_method", "renderer/rendering_method.mobile"):
            settings = settings.replace(f'{key}="gl_compatibility"', f'{key}="{method}"')
        settings = settings.replace("driver/threads/thread_model=1", f"driver/threads/thread_model={args.thread_model}")
        # This override is read during renderer initialization, before _ready().
        settings = settings.replace("[rendering]\n", "[rendering]\n"
                                    f"shading/overrides/force_vertex_shading={str(force_vertex_shading).lower()}\n")
        settings += f'\n[couchmix]\nprobe/lighting="{args.lighting}"\n'
        settings += f'probe/scene="{args.scene}"\n'
        settings_path.write_text(settings)
        tree = work / "tree"
        (tree / "bin").mkdir(parents=True)
        command = ["docker", "run", "--rm", "--name", f"couchmix-godot-export-{uuid.uuid4().hex[:12]}",
                   "--platform", "linux/arm64", "--network", "none", "--user", f"{os.getuid()}:{os.getgid()}",
                   "--env", "HOME=/tmp", "--env", "XDG_DATA_HOME=/tmp/godot-data",
                   "--mount", f"type=bind,source={cache},target=/cache,readonly",
                   "--mount", f"type=bind,source={project},target=/project",
                   "--mount", f"type=bind,source={tree},target=/out",
                   "--workdir", "/project", args.image, f"/cache/{editor}", "--headless",
                   "--path", "/project", "--export-pack", "Couchmix ARM64", "/out/bin/probe.pck"]
        subprocess.run(command, check=True)
        packed_content = tree / "bin/probe.pck"
        # The unmodified release template is the game's program.
        shutil.copyfile(cache / "linux_release.arm64", tree / "bin/probe")
        (tree / "bin/probe").chmod(0o755)
        manifest = {
            "couchmix": 1, "name": "Godot Probe", "version": "1.0.0", "creator": "Couchmix",
            "description": f"Stock Godot: native Wayland, {feature} ({driver}), 3D, audio, four pads, rumble and saves.",
            "players": 4,
            "exec": ["bin/probe", "--display-driver", "wayland", "--rendering-method", method,
                     "--rendering-driver", driver, "--fullscreen"],
            "save": {"max_bytes": 16777216},
        }
        (tree / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        build = {"builder": "console/carts/godot/build.py", "godot": pin["version"], "release": pin["release"],
                 "variant": "release", "platform": "arm64-linux", "renderer": args.renderer,
                 "graphics": f"{method}/{driver}", "rendering_thread_model": args.thread_model, "fallback_to_opengl3": False,
                 "default_scene": args.scene, "scene": args.scene, "lighting": args.lighting,
                 "force_vertex_shading": force_vertex_shading,
                 "pck_sha256": sha256(packed_content), "template_sha256": sha256(tree / "bin/probe"),
                 "editor_archive_sha256": pin["editor"]["sha256"], "templates_archive_sha256": pin["templates"]["sha256"]}
        (tree / "gamebox-build.json").write_text(json.dumps(build, indent=2) + "\n")
        subprocess.run(["python3", str(REPO / "dev/couchmix-pack"), str(tree), "-o", str(output)], check=True)
        retained = profile_cache / "tree"
        if retained.exists():
            shutil.rmtree(retained)
        shutil.copytree(tree, retained)
    print(json.dumps({"cart": str(output), "tree": str(retained),
                      "version": pin["version"], "renderer": args.renderer, "variant": "release",
                      "scene": args.scene, "lighting": args.lighting, "force_vertex_shading": force_vertex_shading,
                      "sha256": sha256(output)}, sort_keys=True))


if __name__ == "__main__":
    main()
