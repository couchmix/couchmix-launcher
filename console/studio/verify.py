"""Automated verification and source-cart packing for Couchmix Godot workspaces.

Packs a Godot 4.7 source workspace into a source-included .cmx cartridge
(manifest.json + payload/game.zip + cover.png), runs Godot 4 static checks,
validates the archive through library.validate.validate(), and optionally runs
a short sandboxed smoke boot inside runner.jail.Jail.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time
import zipfile
import zlib

CONSOLE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CONSOLE_DIR not in sys.path:
    sys.path.insert(0, CONSOLE_DIR)

from library import validate  # noqa: E402
from runner import jail, manifest as mf, pack  # noqa: E402

DATE = (2026, 1, 1, 0, 0, 0)
SKIP_DIRS = frozenset((".git", ".godot", "__pycache__", ".import", ".couchmix-build"))
SKIP_FILES = frozenset(("manifest.json", "cover.png", ".DS_Store"))

# Common Godot 3 -> 4 LLM slip-ups caught statically before booting the engine.
_GODOT3_PATTERNS = (
    (re.compile(r"\bKinematicBody(?:2D|3D)?\b"), "Godot 3 class KinematicBody* (use CharacterBody2D/3D)"),
    (re.compile(r"\bSpatial\b"), "Godot 3 class Spatial (use Node3D)"),
    (re.compile(r"\bmove_and_slide\s*\(\s*[^)\s]"), "Godot 3 move_and_slide(vel) signature (set velocity and call move_and_slide())"),
    (re.compile(r"(?m)^\s*export\s+(?:\([^)]*\)\s*)?var\b"), "Godot 3 'export var' syntax (use '@export var')"),
    (re.compile(r"\byield\s*\("), "Godot 3 yield() syntax (use 'await')"),
    (re.compile(r"\.instance\s*\("), "Godot 3 .instance() method (use .instantiate())"),
)
_RES_SCRIPT_RE = re.compile(r'path="(res://[^"]+)"')
_MAIN_SCENE_RE = re.compile(r'(?m)^run/main_scene\s*=\s*"(res://[^"]+)"')


def _png_chunk(kind, data):
    return (struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))


def generate_cover_png(title, out_path, *, width=512, height=512, accent=None):
    """Render a deterministic stylized Couchmix PNG cover without Pillow."""
    digest = hashlib.sha256((title or "Couchmix").encode("utf-8")).digest()
    if accent is None:
        r0, g0, b0 = 40 + (digest[0] % 180), 40 + (digest[1] % 160), 60 + (digest[2] % 175)
    else:
        r0, g0, b0 = accent
    r1, g1, b1 = 18 + (digest[3] % 24), 21 + (digest[4] % 24), 30 + (digest[5] % 30)

    raw = bytearray()
    cx, cy = width * 0.5, height * 0.48
    rad2 = (min(width, height) * 0.30) ** 2
    ring_outer = (min(width, height) * 0.36) ** 2
    for y in range(height):
        raw.append(0)  # PNG filter type None
        ty = y / max(1, height - 1)
        dy2 = (y - cy) ** 2
        for x in range(width):
            tx = x / max(1, width - 1)
            mix = 0.65 * ty + 0.35 * tx
            r = int(r1 + (r0 - r1) * (1.0 - mix * 0.72))
            g = int(g1 + (g0 - g1) * (1.0 - mix * 0.72))
            b = int(b1 + (b0 - b1) * (1.0 - mix * 0.72))
            d2 = (x - cx) ** 2 + dy2
            if rad2 <= d2 <= ring_outer:
                r = min(255, r + 55)
                g = min(255, g + 45)
                b = min(255, b + 35)
            elif d2 < rad2 * 0.55:
                r = min(255, int(r * 0.55 + 255 * 0.45))
                g = min(255, int(g * 0.55 + 90 * 0.45))
                b = min(255, int(b * 0.55 + 44 * 0.45))
            raw.extend((r, g, b, 255))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    png = (b"\x89PNG\r\n\x1a\n"
           + _png_chunk(b"IHDR", ihdr)
           + _png_chunk(b"IDAT", zlib.compress(bytes(raw), 6))
           + _png_chunk(b"IEND", b""))
    tmp = out_path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(png)
    os.replace(tmp, out_path)
    return out_path


def static_check_godot_workspace(workspace_dir):
    """Run fast Godot 4.7 static checks on a workspace directory.

    Returns (errors, warnings).
    """
    errors, warnings = [], []
    if not os.path.isdir(workspace_dir):
        return [f"workspace directory does not exist: {workspace_dir}"], warnings

    proj_path = os.path.join(workspace_dir, "project.godot")
    if not os.path.isfile(proj_path):
        errors.append("missing project.godot at workspace root")
        return errors, warnings

    try:
        with open(proj_path, encoding="utf-8", errors="replace") as f:
            proj_text = f.read()
    except OSError as e:
        return [f"cannot read project.godot: {e}"], warnings

    m = _MAIN_SCENE_RE.search(proj_text)
    if not m:
        errors.append("project.godot is missing run/main_scene=\"res://...\"")
    else:
        rel_scene = m.group(1)[len("res://"):]
        scene_full = os.path.join(workspace_dir, *rel_scene.split("/"))
        if not os.path.isfile(scene_full):
            errors.append(f"run/main_scene target not found: {m.group(1)}")
        else:
            with open(scene_full, encoding="utf-8", errors="replace") as f:
                scene_text = f.read()
            for ref in _RES_SCRIPT_RE.findall(scene_text):
                ref_rel = ref[len("res://"):]
                if not os.path.isfile(os.path.join(workspace_dir, *ref_rel.split("/"))):
                    errors.append(f"scene {rel_scene} references missing resource {ref}")

    gd_files = []
    for dirpath, dirnames, filenames in os.walk(workspace_dir, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for d in list(dirnames):
            if os.path.islink(os.path.join(dirpath, d)):
                errors.append(f"symlink directory not allowed: {os.path.relpath(os.path.join(dirpath, d), workspace_dir)}")
        for fn in sorted(filenames):
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, workspace_dir).replace(os.sep, "/")
            if os.path.islink(full):
                errors.append(f"symlink file not allowed: {rel}")
                continue
            if fn.endswith(".gd"):
                gd_files.append((rel, full))

    if not gd_files:
        errors.append("workspace has no .gd scripts")

    for rel, full in gd_files:
        try:
            with open(full, encoding="utf-8") as f:
                src = f.read()
        except (OSError, UnicodeDecodeError) as e:
            errors.append(f"{rel}: unreadable ({e})")
            continue
        if not src.strip():
            errors.append(f"{rel}: script is empty")
            continue
        for pat, desc in _GODOT3_PATTERNS:
            if pat.search(src):
                errors.append(f"{rel}: {desc}")
        # Lightweight bracket balance check ignoring comments and strings.
        cleaned = re.sub(r'#[^\n]*', '', src)
        cleaned = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', '""', cleaned)
        for open_ch, close_ch in (("(", ")"), ("[", "]"), ("{", "}")):
            if cleaned.count(open_ch) != cleaned.count(close_ch):
                warnings.append(f"{rel}: unbalanced {open_ch}{close_ch} count")
    return errors, warnings


def _collect_source_files(workspace_dir):
    out = []
    for dirpath, dirnames, filenames in os.walk(workspace_dir, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for d in dirnames:
            full_d = os.path.join(dirpath, d)
            if os.path.islink(full_d):
                raise mf.Refused("bad_tree", f"{os.path.relpath(full_d, workspace_dir)} is a symlink")
        for fn in sorted(filenames):
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, workspace_dir).replace(os.sep, "/")
            if rel in SKIP_FILES or fn.endswith(".cmx") or fn.endswith(".part"):
                continue
            st = os.lstat(full)
            if stat.S_ISLNK(st.st_mode):
                raise mf.Refused("bad_tree", f"{rel} is a symlink")
            if not stat.S_ISREG(st.st_mode):
                raise mf.Refused("bad_tree", f"{rel} isn't a regular file")
            if not mf.path_inside(rel):
                raise mf.Refused("bad_tree", f"{rel} isn't a valid cart path")
            out.append((rel, full))
    return sorted(out)


def pack_source_cart(workspace_dir, out_cmx, *, manifest_overrides=None, cover_path=None):
    """Pack a Godot source workspace into a verified .cmx cartridge."""
    workspace_dir = os.path.abspath(workspace_dir)
    out_cmx = os.path.abspath(out_cmx)
    os.makedirs(os.path.dirname(out_cmx) or ".", exist_ok=True)

    base_manifest = {}
    ws_manifest_path = os.path.join(workspace_dir, "manifest.json")
    if os.path.isfile(ws_manifest_path):
        with open(ws_manifest_path, "rb") as f:
            base_manifest = json.loads(f.read().decode("utf-8"))
    if manifest_overrides:
        base_manifest.update({k: v for k, v in manifest_overrides.items() if v is not None})

    title = str(base_manifest.get("name") or os.path.basename(workspace_dir) or "Untitled Game").strip()[:100]
    players = base_manifest.get("players", 2)
    if not isinstance(players, int) or isinstance(players, bool) or not 1 <= players <= 4:
        players = 2

    cart_manifest = {
        "couchmix": 1,
        "name": title,
        "version": str(base_manifest.get("version") or "0.1.0")[:40],
        "creator": str(base_manifest.get("creator") or "Couchmix")[:100],
        "description": str(base_manifest.get("description") or "")[:1000],
        "players": players,
        "runtime": mf.RUNTIME,
        "adapter": mf.ADAPTER,
        "payload": "payload/game.zip",
        "cover": "cover.png",
        "save": base_manifest.get("save") if isinstance(base_manifest.get("save"), dict) else {"max_bytes": 16 * mf.MiB},
    }
    for opt in ("parent_id", "catalog_id", "prompt", "template", "studio_project"):
        if base_manifest.get(opt):
            cart_manifest[opt] = str(base_manifest[opt])[:500]

    # Ensure CouchmixSDK is present inside the source zip if referenced by project.godot.
    toybox_sdk = os.path.join(CONSOLE_DIR, "toybox", "sdk", "couchmix_sdk.gd")
    source_files = _collect_source_files(workspace_dir)
    rel_names = {r for r, _ in source_files}
    if "couchmix_sdk.gd" not in rel_names and os.path.isfile(toybox_sdk):
        source_files.append(("couchmix_sdk.gd", toybox_sdk))
        source_files.sort()

    stage = tempfile.mkdtemp(prefix="couchmix-pack-src-")
    try:
        payload_dir = os.path.join(stage, "payload")
        os.makedirs(payload_dir, exist_ok=True)
        game_zip = os.path.join(payload_dir, "game.zip")
        with zipfile.ZipFile(game_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for rel, full in source_files:
                zi = zipfile.ZipInfo(rel, DATE)
                zi.compress_type = zipfile.ZIP_DEFLATED
                zi.create_system = 3
                zi.external_attr = (stat.S_IFREG | 0o644) << 16
                with open(full, "rb") as src_f:
                    z.writestr(zi, src_f.read())

        stage_cover = os.path.join(stage, "cover.png")
        ws_cover = cover_path or (os.path.join(workspace_dir, "cover.png")
                                  if os.path.isfile(os.path.join(workspace_dir, "cover.png")) else None)
        if ws_cover and os.path.isfile(ws_cover):
            shutil.copyfile(ws_cover, stage_cover)
        else:
            generate_cover_png(title, stage_cover)
            # Persist fallback cover back into workspace so publish & launcher reuse it.
            try:
                shutil.copyfile(stage_cover, os.path.join(workspace_dir, "cover.png"))
                ws_cover = os.path.join(workspace_dir, "cover.png")
            except OSError:
                ws_cover = None

        with open(os.path.join(stage, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(cart_manifest, f, indent=2)
            f.write("\n")

        pack.pack(stage, out_cmx)
        sha = validate.sha256_file(out_cmx)
        return {
            "cmx_path": out_cmx,
            "sha256": sha,
            "size_bytes": os.path.getsize(out_cmx),
            "manifest": cart_manifest,
            "cover_path": ws_cover,
        }
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _run_sandbox_smoke(cmx_path, *, timeout_s=5.0, runtimes_dir=None):
    """Boot a validated .cmx inside runner.jail.Jail for a brief smoke check."""
    rdir = runtimes_dir or jail.find_runtimes_dir()
    if not rdir or not os.path.isfile(os.path.join(rdir, mf.RUNTIME)):
        return {"ran": False, "reason": "runtime_not_installed", "errors": []}
    if not os.path.isfile(os.path.join(rdir, "bin", "godot4-template")):
        return {"ran": False, "reason": "godot_template_not_installed", "errors": []}

    tmp = tempfile.mkdtemp(prefix="couchmix-verify-jail-")
    try:
        cart_root = os.path.join(tmp, "cart")
        save_dir = os.path.join(tmp, "save")
        os.makedirs(save_dir, exist_ok=True)
        validate.extract(cmx_path, cart_root)
        with open(os.path.join(cart_root, "manifest.json"), "rb") as f:
            man = mf.Manifest(mf.loads(f.read()))
        j = jail.Jail(cart_root, save_dir, man, require_shim=False, runtimes_dir=rdir, input_dir=None)
        argv, fds = j.build()
        proc = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            pass_fds=fds,
        )
        j.close()
        out = b""
        timed_out = False
        try:
            out, _ = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.terminate()
            try:
                out, _ = proc.communicate(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                out, _ = proc.communicate(timeout=2.0)
        finally:
            j.release()

        text = out.decode("utf-8", errors="replace")
        err_lines = [
            ln.strip() for ln in text.splitlines()
            if any(tok in ln for tok in ("SCRIPT ERROR:", "Parse Error:", "ERROR:", "couchmix-godot:"))
        ][:10]
        # Staying alive until timeout (or clean exit 0) with no script errors counts as healthy boot.
        crashed = (not timed_out) and proc.returncode not in (0, None)
        if crashed and not err_lines:
            err_lines.append(f"game exited early with code {proc.returncode}")
        return {
            "ran": True,
            "ok": not err_lines and not crashed,
            "timed_out": timed_out,
            "returncode": proc.returncode,
            "errors": err_lines,
            "log_tail": text[-2000:],
        }
    except Exception as e:  # noqa: BLE001
        return {"ran": True, "ok": False, "errors": [f"sandbox boot failed: {e}"]}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def verify_workspace(workspace_dir, out_cmx, *, manifest_overrides=None, run_sandbox=False,
                     timeout_s=5.0, runtimes_dir=None, cover_path=None):
    """End-to-end static check -> source pack -> validator -> optional sandbox boot."""
    t0 = time.monotonic()
    errors, warnings = static_check_godot_workspace(workspace_dir)
    if errors:
        return {
            "ok": False,
            "errors": errors,
            "warnings": warnings,
            "cart_path": None,
            "sha256": None,
            "size_bytes": 0,
            "cover_path": None,
            "manifest": None,
            "sandbox": None,
            "took_s": round(time.monotonic() - t0, 4),
        }

    try:
        packed = pack_source_cart(
            workspace_dir, out_cmx,
            manifest_overrides=manifest_overrides,
            cover_path=cover_path,
        )
    except (mf.Refused, OSError, ValueError) as e:
        return {
            "ok": False,
            "errors": [str(e)],
            "warnings": warnings,
            "cart_path": None,
            "sha256": None,
            "size_bytes": 0,
            "cover_path": None,
            "manifest": None,
            "sandbox": None,
            "took_s": round(time.monotonic() - t0, 4),
        }

    vres = validate.validate(packed["cmx_path"], full=True)
    if not vres.get("ok"):
        errors.append(f"cart validation refused ({vres.get('reason')}): {vres.get('detail')}")

    sandbox_res = None
    if not errors and run_sandbox:
        sandbox_res = _run_sandbox_smoke(
            packed["cmx_path"], timeout_s=timeout_s, runtimes_dir=runtimes_dir
        )
        if sandbox_res.get("ran") and not sandbox_res.get("ok"):
            errors.extend(sandbox_res.get("errors") or ["sandbox smoke check failed"])

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "cart_path": packed["cmx_path"],
        "sha256": packed["sha256"],
        "size_bytes": packed["size_bytes"],
        "cover_path": packed["cover_path"],
        "manifest": packed["manifest"],
        "sandbox": sandbox_res,
        "took_s": round(time.monotonic() - t0, 4),
    }


def main(argv=None):
    p = argparse.ArgumentParser(description="Verify and pack a Couchmix Godot source workspace.")
    p.add_argument("workspace", help="Godot project workspace directory")
    p.add_argument("-o", "--output", required=True, help="Output .cmx path")
    p.add_argument("--sandbox", action="store_true", help="Run a short sandboxed boot smoke test")
    p.add_argument("--timeout", type=float, default=5.0, help="Sandbox smoke boot timeout in seconds")
    p.add_argument("--json", action="store_true", help="Print JSON report")
    args = p.parse_args(argv)
    rep = verify_workspace(args.workspace, args.output, run_sandbox=args.sandbox, timeout_s=args.timeout)
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        status = "OK" if rep["ok"] else "FAILED"
        print(f"couchmix-verify: {status} ({rep['took_s']}s)")
        for e in rep["errors"]:
            print(f"  ERROR: {e}", file=sys.stderr)
        for w in rep["warnings"]:
            print(f"  WARN: {w}")
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
