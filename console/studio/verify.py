"""Automated verification and source-cart packing for Couchmix Godot workspaces
(the `couchmix-verify` tool).

Packs a Godot 4.7 source workspace into a source-included .cmx cartridge
(manifest.json + payload/game.zip + cover.png), runs Godot 4 static checks,
validates the archive through library.validate.validate(), and then:

  - parses every .gd script with Godot itself (`--check-only`, inside a
    small bubblewrap jail) when a Godot binary is on this box
    (COUCHMIX_GODOT_BIN, or godot4/godot on PATH);
  - boots the packed cart headless inside the real game jail
    (runner.jail.Jail) when the console's Godot runtime is installed,
    drives it with a scripted virtual pad (input/virtualpad.py) where this
    box can make one, reads Godot's FPS readout, and fails the build on
    SCRIPT ERROR / Parse Error / an early exit.

What couldn't run is reported as skipped (never as passed): the report's
"boot" and "parse" entries say which, and why.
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
import threading
import time
import zipfile
import zlib

CONSOLE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CONSOLE_DIR not in sys.path:
    sys.path.insert(0, CONSOLE_DIR)

from library import validate  # noqa: E402
from runner import jail, manifest as mf, pack  # noqa: E402

try:
    from library.validate import is_agent_control_path  # noqa: E402
except ImportError:  # an older validate.py: the same list, kept here
    _AGENT_CONTROL_NAMES = frozenset(n.casefold() for n in (
        "CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", "AGENT.md", "GEMINI.md", ".mcp.json"))
    _AGENT_CONTROL_DIRS = frozenset(n.casefold() for n in (
        ".claude", ".codex", ".agents", ".cursor", ".gemini", ".github", ".vscode", ".git"))

    def is_agent_control_path(relpath):
        parts = [p.casefold() for p in str(relpath).replace("\\", "/").split("/") if p not in ("", ".")]
        return any(p in _AGENT_CONTROL_DIRS or p in _AGENT_CONTROL_NAMES for p in parts)

DATE = (2026, 1, 1, 0, 0, 0)
SKIP_DIRS = frozenset((".git", ".godot", "__pycache__", ".import", ".couchmix-build"))
SKIP_FILES = frozenset(("manifest.json", "cover.png", ".DS_Store"))

# The headless boot test.
BOOT_SECONDS = 6.0
MIN_FPS_ERROR = 15     # median headless FPS below this fails the build
MIN_FPS_WARN = 45      # ... and below this warns
# Godot output lines that fail the build, and ones only reported.
_BOOT_FATAL = ("SCRIPT ERROR", "Parse Error", "Failed to load script", "couchmix-godot:")
_FPS_RE = re.compile(r"Project FPS:\s*(\d+)")
# The GDScript parse step.
PARSE_TIMEOUT_S = 20.0
MAX_PARSED_SCRIPTS = 40
_CLASS_NAME_RE = re.compile(r"(?m)^\s*class_name\s+([A-Za-z_][A-Za-z0-9_]*)")
_EXTENDS_RE = re.compile(r"(?m)^\s*extends\s+([A-Za-z_][A-Za-z0-9_]*)")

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


_TOKEN_RE = re.compile(r'"""(?:\\.|[^\\])*?"""|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|#[^\n]*')


def _strip_strings_and_comments(src):
    """GDScript with its strings emptied and comments dropped, scanned left
    to right so a '#' inside "#FF5A2C" isn't taken for a comment."""
    return _TOKEN_RE.sub(lambda m: "" if m.group(0).startswith("#") else '""', src)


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
        cleaned = _strip_strings_and_comments(src)
        for open_ch, close_ch in (("(", ")"), ("[", "]"), ("{", "}")):
            if cleaned.count(open_ch) != cleaned.count(close_ch):
                warnings.append(f"{rel}: unbalanced {open_ch}{close_ch} count")
    return errors, warnings


def _collect_source_files(workspace_dir):
    """The workspace's files that go into payload/game.zip. Build leftovers
    and coding-agent control files (CLAUDE.md, AGENTS.md, .claude/ and the
    like, which the validator refuses in a source cart) stay out."""
    out = []
    for dirpath, dirnames, filenames in os.walk(workspace_dir, followlinks=False):
        rel_dir = os.path.relpath(dirpath, workspace_dir).replace(os.sep, "/")
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in SKIP_DIRS and not is_agent_control_path(d if rel_dir == "." else f"{rel_dir}/{d}")
        )
        for d in dirnames:
            full_d = os.path.join(dirpath, d)
            if os.path.islink(full_d):
                raise mf.Refused("bad_tree", f"{os.path.relpath(full_d, workspace_dir)} is a symlink")
        for fn in sorted(filenames):
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, workspace_dir).replace(os.sep, "/")
            if rel in SKIP_FILES or fn.endswith(".cmx") or fn.endswith(".part"):
                continue
            if is_agent_control_path(rel):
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
        if not isinstance(base_manifest, dict):
            raise ValueError("manifest.json must be a JSON object ({...}), not "
                             f"a {type(base_manifest).__name__}")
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


# ── GDScript parse step (Godot's own parser, when a Godot binary is here) ──


def find_godot_binary(environ=None):
    """A Godot 4 binary that can parse scripts (`--check-only`): the
    COUCHMIX_GODOT_BIN override, else godot4 or godot on PATH, or None.
    The console's export template isn't one (it's booted instead)."""
    env = os.environ if environ is None else environ
    for cand in (env.get("COUCHMIX_GODOT_BIN") or "", shutil.which("godot4") or "", shutil.which("godot") or ""):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return os.path.realpath(cand)
    return None


def _write_class_cache(project_dir, gd_rels):
    """Godot resolves `class_name` types through .godot/global_script_class_cache.cfg,
    which only the editor's import writes. Write it from the scripts, so a
    script using another script's class_name parses as it will in the game."""
    entries = []
    for rel in gd_rels:
        try:
            with open(os.path.join(project_dir, *rel.split("/")), encoding="utf-8", errors="replace") as f:
                src = f.read(256 * 1024)
        except OSError:
            continue
        m = _CLASS_NAME_RE.search(src)
        if not m:
            continue
        base = _EXTENDS_RE.search(src)
        entries.append(
            "{\n"
            f'"base": &"{base.group(1) if base else "RefCounted"}",\n'
            f'"class": &"{m.group(1)}",\n'
            '"icon": "",\n"is_abstract": false,\n"is_tool": false,\n'
            '"language": &"GDScript",\n'
            f'"path": "res://{rel}"\n'
            "}"
        )
    os.makedirs(os.path.join(project_dir, ".godot"), exist_ok=True)
    with open(os.path.join(project_dir, ".godot", "global_script_class_cache.cfg"), "w", encoding="utf-8") as f:
        f.write("list=[" + ", ".join(entries) + "]\n")


def _tool_jail_argv(binary, project_dir):
    """A small bubblewrap jail for running Godot over the workspace's copy:
    no network, no home, nothing writable but the copy and a private /tmp."""
    a = [jail.BWRAP, "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
         "--ro-bind", "/usr", "/usr",
         "--symlink", "usr/lib", "/lib", "--symlink", "usr/bin", "/bin", "--symlink", "usr/sbin", "/sbin"]
    if os.path.isdir("/usr/lib64"):
        a += ["--symlink", "usr/lib64", "/lib64"]
    for p in ("/etc/ld.so.cache", "/etc/fonts", "/etc/localtime"):
        a += ["--ro-bind-try", p, p]
    a += ["--ro-bind", binary, "/run/couchmix/godot",
          "--bind", project_dir, "/project",
          "--tmpfs", "/tmp", "--proc", "/proc", "--dev", "/dev",
          "--setenv", "HOME", "/tmp", "--setenv", "PATH", "/usr/bin:/bin",
          "--chdir", "/project", "--", "/run/couchmix/godot"]
    return a


def _fatal_godot_lines(text, limit=10):
    """Godot's SCRIPT ERROR / Parse Error lines, each with the `at:` line
    after it (where it was), as the agent needs them."""
    out = []
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        if not any(tok in ln for tok in _BOOT_FATAL):
            continue
        msg = ln.strip()
        nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
        if nxt.startswith("at:"):
            msg += f" ({nxt})"
        if msg not in out:
            out.append(msg[:400])
        if len(out) >= limit:
            break
    return out


def gdscript_parse_check(workspace_dir, *, godot_bin=None, timeout_s=PARSE_TIMEOUT_S):
    """Parse each .gd script with Godot (`--headless --check-only --script`),
    inside _tool_jail_argv. Returns {"status": "passed"|"failed"|"skipped",
    "reason", "errors", "warnings", "checked"}. Errors are only what Godot
    itself reports as a parse or script error; a Godot that won't run here
    makes the step skipped, not failed."""
    godot = godot_bin or find_godot_binary()
    if not godot:
        return {"status": "skipped", "reason": "no Godot binary on this box (set COUCHMIX_GODOT_BIN)",
                "errors": [], "warnings": [], "checked": 0}
    if not shutil.which(jail.BWRAP):
        return {"status": "skipped", "reason": "bubblewrap isn't installed", "errors": [], "warnings": [],
                "checked": 0}
    tmp = tempfile.mkdtemp(prefix="couchmix-verify-parse-")
    errors, warnings, checked = [], [], 0
    try:
        project = os.path.join(tmp, "project")
        shutil.copytree(
            workspace_dir, project, symlinks=True,
            ignore=lambda d, names: [n for n in names if n in SKIP_DIRS or n.endswith((".cmx", ".part"))],
        )
        gd_rels = [rel for rel, _ in _collect_source_files(project) if rel.endswith(".gd")]
        _write_class_cache(project, gd_rels)
        if len(gd_rels) > MAX_PARSED_SCRIPTS:
            warnings.append(f"parse: only the first {MAX_PARSED_SCRIPTS} of {len(gd_rels)} scripts were parsed")
        for rel in gd_rels[:MAX_PARSED_SCRIPTS]:
            argv = _tool_jail_argv(godot, project) + [
                "--headless", "--path", "/project", "--check-only", "--script", f"res://{rel}"]
            try:
                r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, timeout=timeout_s)
            except subprocess.TimeoutExpired:
                warnings.append(f"parse: {rel}: Godot took longer than {timeout_s:.0f}s")
                continue
            except OSError as e:
                return {"status": "skipped", "reason": f"Godot didn't run: {e}", "errors": [],
                        "warnings": warnings, "checked": checked}
            text = r.stdout[-65536:].decode("utf-8", errors="replace")
            found = _fatal_godot_lines(text, limit=5)
            if found:
                errors.extend(f"{rel}: {ln}" for ln in found)
            elif r.returncode != 0:
                if checked == 0:
                    first = (text.strip().splitlines() or [f"exit code {r.returncode}"])[0][:200]
                    return {"status": "skipped", "reason": f"Godot didn't run here: {first}", "errors": [],
                            "warnings": warnings, "checked": 0}
                warnings.append(f"parse: {rel}: Godot exited with code {r.returncode}")
            checked += 1
    except (OSError, mf.Refused) as e:
        return {"status": "skipped", "reason": f"couldn't stage the scripts: {e}", "errors": [],
                "warnings": warnings, "checked": checked}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {"status": "failed" if errors else "passed", "reason": "", "errors": errors,
            "warnings": warnings, "checked": checked}


# ── The boot test: the packed cart, headless, in the real game jail ──

JAIL_TEMPLATE = "/run/couchmix/game/game"


class _HeadlessJail(jail.Jail):
    """The game's own jail (runner.jail.Jail: same binds, namespaces and
    seccomp filter), but it runs the console's Godot template headless with
    its FPS readout, rather than through the adapter's fullscreen Wayland
    launch: nothing shows on the TV, audio is Godot's Dummy driver."""

    def argv(self, seccomp_fd, passwd_fd, group_fd, info_fd):
        a = super().argv(seccomp_fd, passwd_fd, group_fd, info_fd)
        cut = a.index("--info-fd") + 3  # [..., "--info-fd", fd, "--"] + the adapter's command
        if a[cut - 1] != "--":
            raise RuntimeError("unexpected jail command line")
        cmd = [JAIL_TEMPLATE, "--headless", "--print-fps"]
        if getattr(self.man, "is_source_zip", False):
            cmd += ["--main-pack", "/run/couchmix/game/game.zip"]
        return a[:cut] + cmd


def boot_runtime(runtimes_dir=None):
    """(runtimes_dir, "") when the boot test can run here, else (None, why)."""
    rdir = runtimes_dir or jail.find_runtimes_dir()
    if not rdir or not os.path.isfile(os.path.join(rdir, mf.RUNTIME)):
        return None, "runtime unavailable (the couchmix-godot runtime isn't installed)"
    if not os.path.isfile(os.path.join(rdir, "bin", "godot4-template")):
        return None, "runtime unavailable (the Godot 4 template isn't installed)"
    if not shutil.which(jail.BWRAP):
        return None, "runtime unavailable (bubblewrap isn't installed)"
    if jail.seccomp is None:
        return None, "runtime unavailable (python3-seccomp isn't installed)"
    return rdir, ""


# A generic Xbox-360-style pad: SDL maps these ids without a hint.
_PAD_IDS = {"vendor": 0x045E, "product": 0x028E, "version": 0x0110, "bustype": 0x03}
_BTN = {"a": 0x130, "b": 0x131, "x": 0x133, "y": 0x134, "lb": 0x136, "rb": 0x137,
        "select": 0x13A, "start": 0x13B, "mode": 0x13C, "thumbl": 0x13D, "thumbr": 0x13E}
_EV_SYN, _EV_KEY, _EV_ABS = 0, 1, 3
_ABS_X, _ABS_Y, _ABS_RX, _ABS_RY = 0x00, 0x01, 0x03, 0x04

# What the scripted pad plays, over and over: (events, seconds held).
PAD_SCRIPT = (
    ([(_EV_KEY, _BTN["start"], 1)], 0.1), ([(_EV_KEY, _BTN["start"], 0)], 0.3),
    ([(_EV_ABS, _ABS_X, 32767)], 0.5), ([(_EV_ABS, _ABS_X, -32767)], 0.5), ([(_EV_ABS, _ABS_X, 0)], 0.1),
    ([(_EV_ABS, _ABS_Y, -32767)], 0.4), ([(_EV_ABS, _ABS_Y, 32767)], 0.4), ([(_EV_ABS, _ABS_Y, 0)], 0.1),
    ([(_EV_KEY, _BTN["a"], 1)], 0.1), ([(_EV_KEY, _BTN["a"], 0)], 0.2),
    ([(_EV_KEY, _BTN["b"], 1)], 0.1), ([(_EV_KEY, _BTN["b"], 0)], 0.2),
    ([(_EV_KEY, _BTN["x"], 1), (_EV_ABS, _ABS_RX, 20000)], 0.2),
    ([(_EV_KEY, _BTN["x"], 0), (_EV_ABS, _ABS_RX, 0)], 0.2),
)


class ScriptedPad:
    """A virtual pad (input/virtualpad.VirtualPad) the boot test plays
    PAD_SCRIPT on while the game runs. `vpad` is anything with forward(),
    zero() and close() (a VirtualPad, or a test's fake)."""

    def __init__(self, vpad, script=PAD_SCRIPT):
        self.vpad = vpad
        self.script = script
        self._stop = threading.Event()
        self._thread = None
        self.steps = 0

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True, name="verify-pad")
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            for events, hold in self.script:
                if self._stop.is_set():
                    break
                try:
                    self.vpad.forward(list(events) + [(_EV_SYN, 0, 0)])
                except OSError:
                    return
                self.steps += 1
                self._stop.wait(hold)

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        try:
            self.vpad.zero()
        except OSError:
            pass
        try:
            self.vpad.close()
        except OSError:
            pass


def open_scripted_pad(pads_dir):
    """(ScriptedPad, "") with its node made in pads_dir (the jail's
    /dev/input), or (None, why) where this box can't make one: no
    python-evdev, no /dev/uinput access, or no root to make the node
    (on the console couchmix-input's udev rule only serves the real
    /dev/couchmix-pads)."""
    input_dir = os.path.join(CONSOLE_DIR, "input")
    if input_dir not in sys.path:
        sys.path.insert(0, input_dir)
    try:
        import virtualpad
        from evdev import AbsInfo, UInput
    except ImportError:
        return None, "python-evdev isn't installed"
    if not os.access("/dev/uinput", os.W_OK):
        return None, "no access to /dev/uinput"
    if os.geteuid() != 0:
        return None, "making the pad's device node needs root"
    stick = AbsInfo(value=0, min=-32768, max=32767, fuzz=16, flat=128, resolution=0)
    trig = AbsInfo(value=0, min=0, max=255, fuzz=0, flat=0, resolution=0)
    hat = AbsInfo(value=0, min=-1, max=1, fuzz=0, flat=0, resolution=0)
    caps = {
        _EV_KEY: sorted(_BTN.values()),
        _EV_ABS: [(_ABS_X, stick), (_ABS_Y, stick), (0x02, trig), (_ABS_RX, stick), (_ABS_RY, stick),
                  (0x05, trig), (0x10, hat), (0x11, hat)],
    }
    try:
        ui = UInput(caps, name="Couchmix Verify Pad", phys=f"{virtualpad.PHYS}0", **_PAD_IDS)
    except (OSError, ValueError) as e:
        return None, f"couldn't make a uinput pad: {e}"
    vp = virtualpad.VirtualPad(0, None, uinput=ui, pads_dir=pads_dir)
    vp.abs = {code: (0, 0) for code, _ in caps[_EV_ABS]}
    if not vp.publish():
        vp.close()
        return None, "couldn't make the pad's device node"
    return ScriptedPad(vp), ""


class _Drain(threading.Thread):
    """Reads a pipe to its end, keeping at most `limit` bytes of the head
    and of the tail, so a game that floods its output can't take the RAM."""

    def __init__(self, stream, limit=128 * 1024):
        super().__init__(daemon=True, name="verify-drain")
        self.stream, self.limit = stream, limit
        self.head = bytearray()
        self.tail = bytearray()

    def run(self):
        while True:
            chunk = self.stream.read1(65536) if hasattr(self.stream, "read1") else self.stream.read(65536)
            if not chunk:
                return
            if len(self.head) < self.limit:
                take = self.limit - len(self.head)
                self.head += chunk[:take]
                chunk = chunk[take:]
            if chunk:
                self.tail += chunk
                if len(self.tail) > self.limit:
                    del self.tail[:len(self.tail) - self.limit]

    def text(self):
        return (bytes(self.head) + bytes(self.tail)).decode("utf-8", errors="replace")


def _skipped(reason, **extra):
    return {"ran": False, "ok": None, "status": "skipped", "reason": reason, "errors": [], "warnings": [],
            **extra}


def _run_sandbox_smoke(cmx_path, *, timeout_s=BOOT_SECONDS, runtimes_dir=None, scripted_input=True,
                       pad_opener=None):
    """Boot a validated .cmx headless inside the game jail for timeout_s
    seconds, with the scripted pad where one can be made. Fails on Godot
    script/parse errors, on the game quitting before the time is up, and on
    a headless frame rate too low to play. Returns a dict with "status"
    passed / failed / skipped."""
    rdir, why = boot_runtime(runtimes_dir)
    if not rdir:
        return _skipped(why)

    tmp = tempfile.mkdtemp(prefix="couchmix-verify-jail-")
    pad, input_note = None, "off"
    try:
        cart_root = os.path.join(tmp, "cart")
        save_dir = os.path.join(tmp, "save")
        os.makedirs(save_dir, exist_ok=True)
        try:
            validate.extract(cmx_path, cart_root)
            with open(os.path.join(cart_root, "manifest.json"), "rb") as f:
                man = mf.Manifest(mf.loads(f.read()))
            input_dir = None
            if scripted_input:
                pads_dir = os.path.join(tmp, "pads")
                os.makedirs(pads_dir, exist_ok=True)
                pad, why_not = (pad_opener or open_scripted_pad)(pads_dir)
                input_dir = pads_dir if pad else None
                input_note = "on" if pad else f"off ({why_not})"
            # No compositor, no audio server: the boot is headless.
            environ = {k: v for k, v in os.environ.items()
                       if k not in ("WAYLAND_DISPLAY", "DISPLAY", "SDL_AUDIODRIVER", "SDL_DISKAUDIOFILE")}
            j = _HeadlessJail(cart_root, save_dir, man, require_shim=False, runtimes_dir=rdir,
                              input_dir=input_dir, dri=[], environ=environ)
            argv, fds = j.build()
        except Exception as e:  # noqa: BLE001 - this box can't build the jail: no boot happened
            return _skipped(f"sandbox unavailable ({e})", input=input_note)

        t0 = time.monotonic()
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, pass_fds=fds)
        except OSError as e:
            j.release()
            return _skipped(f"sandbox unavailable ({e})", input=input_note)
        j.close()
        drain = _Drain(proc.stdout)
        drain.start()
        if pad is not None:
            pad.start()
        timed_out = False
        try:
            proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)
        finally:
            elapsed = time.monotonic() - t0
            j.release()
            if pad is not None:
                pad.stop()
                pad = None
        drain.join(timeout=2.0)
        proc.stdout.close()

        text = drain.text()
        lines = text.splitlines()
        if not timed_out and proc.returncode != 0 and any(ln.startswith("bwrap:") for ln in lines):
            first = next(ln for ln in lines if ln.startswith("bwrap:"))
            return _skipped(f"sandbox unavailable ({first.strip()[:200]})", input=input_note)

        errors = _fatal_godot_lines(text)
        warnings = [f"boot: {ln.strip()[:300]}" for ln in lines
                    if "ERROR:" in ln and not any(tok in ln for tok in _BOOT_FATAL)][:5]
        if not timed_out:
            errors.append(f"the game quit after {elapsed:.1f}s (exit code {proc.returncode}) instead of "
                          f"running for the {timeout_s:.0f}s boot test")
        samples = [int(m.group(1)) for m in _FPS_RE.finditer(text)]
        steady = samples[1:] or samples  # the first second is loading
        fps = sorted(steady)[len(steady) // 2] if steady else None
        if fps is not None and timed_out:
            if fps < MIN_FPS_ERROR:
                errors.append(f"the game ran at about {fps} FPS headless (it needs at least {MIN_FPS_ERROR}; "
                              "aim for 60): its scripts do too much each frame")
            elif fps < MIN_FPS_WARN:
                warnings.append(f"boot: the game ran at about {fps} FPS headless; aim for 60")
        elif fps is None and timed_out:
            warnings.append("boot: Godot reported no frame rate")
        return {
            "ran": True,
            "ok": not errors,
            "status": "failed" if errors else "passed",
            "reason": "",
            "timed_out": timed_out,
            "returncode": proc.returncode,
            "seconds": round(elapsed, 2),
            "fps": fps,
            "input": input_note,
            "errors": errors,
            "warnings": warnings,
            "log_tail": text[-2000:],
        }
    finally:
        if pad is not None:
            pad.stop()
        shutil.rmtree(tmp, ignore_errors=True)


def _boot_mode(run_sandbox):
    """run_sandbox: False/"off", "auto" (when the runtime is here), or
    True/"require" (a missing runtime is an error)."""
    if run_sandbox in (True, "require", "required"):
        return "require"
    if run_sandbox in ("auto",):
        return "auto"
    return "off"


def verify_workspace(workspace_dir, out_cmx, *, manifest_overrides=None, run_sandbox=False,
                     timeout_s=BOOT_SECONDS, runtimes_dir=None, cover_path=None,
                     parse_scripts=True, godot_bin=None, scripted_input=True, pad_opener=None):
    """Static check -> GDScript parse (with Godot, when it's here) -> source
    pack -> validator -> boot test in the game jail (see _boot_mode)."""
    t0 = time.monotonic()
    mode = _boot_mode(run_sandbox)
    boot = {"status": "off", "reason": "not requested"} if mode == "off" else None
    parse = None

    def report(errors, warnings, packed=None, sandbox=None):
        return {
            "ok": not errors,
            "errors": errors,
            "warnings": warnings,
            "cart_path": packed["cmx_path"] if packed else None,
            "sha256": packed["sha256"] if packed else None,
            "size_bytes": packed["size_bytes"] if packed else 0,
            "cover_path": packed["cover_path"] if packed else None,
            "manifest": packed["manifest"] if packed else None,
            "sandbox": sandbox,
            "boot": boot or {"status": "not run", "reason": "earlier checks failed"},
            "parse": parse or {"status": "not run", "reason": "earlier checks failed"},
            "took_s": round(time.monotonic() - t0, 4),
        }

    errors, warnings = static_check_godot_workspace(workspace_dir)
    if errors:
        return report(errors, warnings)

    if parse_scripts:
        parse = gdscript_parse_check(workspace_dir, godot_bin=godot_bin)
    else:
        parse = {"status": "off", "reason": "not requested", "errors": [], "warnings": []}
    warnings.extend(parse.get("warnings") or [])
    if parse.get("status") == "skipped":
        warnings.append(f"parse skipped: {parse.get('reason')}")
    if parse.get("errors"):
        return report(list(parse["errors"]), warnings)

    try:
        packed = pack_source_cart(
            workspace_dir, out_cmx,
            manifest_overrides=manifest_overrides,
            cover_path=cover_path,
        )
    except (mf.Refused, OSError, ValueError) as e:
        return report([str(e)], warnings)
    except Exception as e:  # noqa: BLE001 - a report the agent can act on, never a traceback
        return report([f"packing the cart failed: {type(e).__name__}: {e}"], warnings)

    vres = validate.validate(packed["cmx_path"], full=True)
    if not vres.get("ok"):
        errors.append(f"cart validation refused ({vres.get('reason')}): {vres.get('detail')}")

    sandbox_res = None
    if not errors and mode != "off":
        sandbox_res = _run_sandbox_smoke(
            packed["cmx_path"], timeout_s=timeout_s, runtimes_dir=runtimes_dir,
            scripted_input=scripted_input, pad_opener=pad_opener,
        )
        boot = {k: sandbox_res.get(k) for k in ("status", "reason", "seconds", "fps", "input") if k in sandbox_res}
        warnings.extend(sandbox_res.get("warnings") or [])
        if sandbox_res.get("status") == "skipped":
            if mode == "require":
                errors.append(f"boot test couldn't run: {sandbox_res.get('reason')}")
            else:
                warnings.append(f"boot skipped: {sandbox_res.get('reason')}")
        elif not sandbox_res.get("ok"):
            errors.extend(sandbox_res.get("errors") or ["sandbox boot test failed"])
    elif mode != "off":
        boot = {"status": "not run", "reason": "earlier checks failed"}

    return report(errors, warnings, packed=packed, sandbox=sandbox_res)


def format_report(rep):
    """The report as couchmix-verify prints it: what to fix first."""
    out = [f"couchmix-verify: {'OK' if rep.get('ok') else 'FAILED'} ({rep.get('took_s')}s)"]
    if rep.get("errors"):
        out.append("Errors (fix these, then run couchmix-verify again):")
        out += [f"  - {e}" for e in rep["errors"]]
    if rep.get("warnings"):
        out.append("Warnings:")
        out += [f"  - {w}" for w in rep["warnings"]]
    for label, key in (("Script parse", "parse"), ("Boot test", "boot")):
        st = rep.get(key) or {}
        line = f"{label}: {st.get('status', 'not run')}"
        details = []
        if st.get("reason"):
            details.append(str(st["reason"]))
        if st.get("checked"):
            details.append(f"{st['checked']} scripts")
        if st.get("seconds") is not None:
            details.append(f"{st['seconds']}s")
        if st.get("fps") is not None:
            details.append(f"~{st['fps']} FPS headless")
        if st.get("input"):
            details.append(f"scripted pad input {st['input']}")
        if details:
            line += " (" + "; ".join(details) + ")"
        out.append(line)
    if rep.get("cart_path"):
        out.append(f"Cart: {rep['cart_path']}")
    return "\n".join(out)


def main(argv=None):
    p = argparse.ArgumentParser(description="Verify and pack a Couchmix Godot source workspace.")
    p.add_argument("workspace", help="Godot project workspace directory")
    p.add_argument("-o", "--output", required=True, help="Output .cmx path")
    boot = p.add_mutually_exclusive_group()
    boot.add_argument("--sandbox", action="store_true",
                      help="Require the sandboxed boot test (fail when the runtime isn't installed)")
    boot.add_argument("--no-boot", action="store_true", help="Skip the sandboxed boot test")
    p.add_argument("--timeout", type=float, default=BOOT_SECONDS, help="Boot test length in seconds")
    p.add_argument("--json", action="store_true", help="Print JSON report")
    args = p.parse_args(argv)
    mode = "require" if args.sandbox else ("off" if args.no_boot else "auto")
    rep = verify_workspace(args.workspace, args.output, run_sandbox=mode, timeout_s=args.timeout)
    print(json.dumps(rep, indent=2) if args.json else format_report(rep))
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
