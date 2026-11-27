"""runner/godot_pck.py: source carts become packs the official template loads.

The official Godot export templates are built without path overrides and
refuse --main-pack; they load only game.pck beside the executable. These
tests check the pack format, the script class cache and the launch cache,
and (when the official template is here) boot real carts from the packs.
"""

import glob
import hashlib
import io
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
CONSOLE = os.path.dirname(HERE)
sys.path.insert(0, CONSOLE)
from runner import godot_pck  # noqa: E402


def _zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def read_pck(path):
    """{name: bytes} and the header of a format-4 pack, checking its MD5s."""
    with open(path, "rb") as f:
        d = f.read()
    magic, fmt, major, minor, patch, flags, base, dir_off = struct.unpack_from("<4sIIIIIQQ", d, 0)
    assert magic == b"GDPC" and fmt == 4, (magic, fmt)
    off = dir_off
    (n,) = struct.unpack_from("<I", d, off)
    off += 4
    files = {}
    for _ in range(n):
        (ln,) = struct.unpack_from("<I", d, off)
        off += 4
        assert ln % 4 == 0
        name = d[off:off + ln].rstrip(b"\0").decode()
        off += ln
        rel, size = struct.unpack_from("<QQ", d, off)
        off += 16
        md5 = d[off:off + 16]
        off += 20
        assert rel % godot_pck.ALIGN == 0
        data = d[base + rel:base + rel + size]
        assert hashlib.md5(data).digest() == md5, name
        files[name] = data
    assert off == len(d)
    return files, (major, minor, patch, flags, base)


def official_template():
    for p in (os.environ.get("COUCHMIX_GODOT_TEMPLATE"),
              os.path.expanduser("~/.local/share/godot/export_templates/4.7.2.stable/linux_release.x86_64")):
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


class PackFormat(unittest.TestCase):
    def test_round_trip_and_header(self):
        with tempfile.TemporaryDirectory() as d:
            files = {"project.godot": b"config_version=5\n", "main.gd": b"extends Node\n",
                     "sub/dir/data.json": b"{}" * 1000, "a.bin": bytes(range(256)) * 9}
            z = os.path.join(d, "g.zip")
            with open(z, "wb") as f:
                f.write(_zip(files))
            godot_pck.to_pck(z, os.path.join(d, "g.pck"))
            got, (major, minor, patch, flags, base) = read_pck(os.path.join(d, "g.pck"))
            self.assertEqual((major, minor, patch), godot_pck.ENGINE_VERSION)
            self.assertEqual((flags, base), (godot_pck.PACK_REL_FILEBASE, 128))
            self.assertEqual({k: v for k, v in got.items() if k != godot_pck.CLASS_CACHE}, files)
            self.assertIn(godot_pck.CLASS_CACHE, got)

    def test_matches_what_godots_pckpacker_writes(self):
        """The layout PCKPacker wrote for these files (Godot 4.7.2,
        alignment 32), recorded from the real engine."""
        with tempfile.TemporaryDirectory() as d:
            z = os.path.join(d, "g.zip")
            with open(z, "wb") as f:
                f.write(_zip({godot_pck.CLASS_CACHE: b"list=[]\n", "a.gd": b"x" * 662, "b.tscn": b"y" * 151}))
            godot_pck.to_pck(z, os.path.join(d, "g.pck"))
            with open(os.path.join(d, "g.pck"), "rb") as f:
                raw = f.read()
            # A cache the zip brings is kept as it is, not regenerated.
            got, _ = read_pck(os.path.join(d, "g.pck"))
            self.assertEqual(got[godot_pck.CLASS_CACHE], b"list=[]\n")
            # Sorted: .godot/..., a.gd at 32, b.tscn at 32 + 672.
            self.assertEqual(raw[128 + 32:128 + 32 + 662], b"x" * 662)
            self.assertEqual(raw[128 + 704:128 + 704 + 151], b"y" * 151)

    def test_class_cache_lists_class_names(self):
        cache = godot_pck.class_cache({
            "res://sub/player.gd": "class_name Player\nextends CharacterBody3D\n",
            "res://util.gd": "@tool\nclass_name Util extends RefCounted\n",
            "res://base.gd": "@abstract class_name Base\nextends Node\n",
            "res://plain.gd": "extends Node\nfunc f():\n\tpass\n",
            "res://by_path.gd": 'class_name ByPath\nextends "res://util.gd"\n',
        })
        # What Godot 4.7.2's editor writes for the same scripts.
        self.assertEqual(cache, 'list=[{\n"base": &"Node",\n"class": &"Base",\n"icon": "",\n"is_abstract": true,\n'
                         '"is_tool": false,\n"language": &"GDScript",\n"path": "res://base.gd"\n}, {\n'
                         '"base": &"RefCounted",\n"class": &"ByPath",\n"icon": "",\n"is_abstract": false,\n'
                         '"is_tool": false,\n"language": &"GDScript",\n"path": "res://by_path.gd"\n}, {\n'
                         '"base": &"CharacterBody3D",\n"class": &"Player",\n"icon": "",\n"is_abstract": false,\n'
                         '"is_tool": false,\n"language": &"GDScript",\n"path": "res://sub/player.gd"\n}, {\n'
                         '"base": &"RefCounted",\n"class": &"Util",\n"icon": "",\n"is_abstract": false,\n'
                         '"is_tool": true,\n"language": &"GDScript",\n"path": "res://util.gd"\n}]\n')
        self.assertEqual(godot_pck.class_cache({"res://a.gd": "extends Node\n"}), "list=[]\n")


class LaunchCache(unittest.TestCase):
    def test_made_once_per_version_of_the_zip_and_pruned(self):
        with tempfile.TemporaryDirectory() as d:
            cache = os.path.join(d, "cache")
            z = os.path.join(d, "g.zip")
            with open(z, "wb") as f:
                f.write(_zip({"project.godot": b"config_version=5\n"}))
            a = godot_pck.cached_pck(z, cache)
            self.assertEqual(godot_pck.cached_pck(z, cache), a)
            st = os.stat(a)
            with open(z, "wb") as f:
                f.write(_zip({"project.godot": b"config_version=5\n", "x.gd": b"extends Node\n"}))
            os.utime(z, ns=(st.st_mtime_ns + 10**9, st.st_mtime_ns + 10**9))
            b = godot_pck.cached_pck(z, cache)
            self.assertNotEqual(a, b)
            self.assertIn("x.gd", read_pck(b)[0])
            for i in range(5):
                zi = os.path.join(d, f"g{i}.zip")
                shutil.copyfile(z, zi)
                godot_pck.cached_pck(zi, cache, keep=3)
            self.assertEqual(len(glob.glob(os.path.join(cache, "*.pck"))), 3)
            self.assertEqual(glob.glob(os.path.join(cache, ".pck-*")), [])

    def test_a_broken_zip_leaves_nothing_behind(self):
        with tempfile.TemporaryDirectory() as d:
            z = os.path.join(d, "g.zip")
            with open(z, "wb") as f:
                f.write(b"PK\x03\x04 not a zip")
            with self.assertRaises(zipfile.BadZipFile):
                godot_pck.cached_pck(z, os.path.join(d, "cache"))
            self.assertEqual(os.listdir(os.path.join(d, "cache")), [])


@unittest.skipUnless(official_template(), "needs the official Godot 4.7.2 export template "
                                          "(~/.local/share/godot/export_templates or COUCHMIX_GODOT_TEMPLATE)")
class OfficialTemplate(unittest.TestCase):
    """The real export template: refuses --main-pack, boots the packs."""

    def boot(self, files, *args, toybox=None):
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "game")
            shutil.copyfile(official_template(), exe)
            os.chmod(exe, 0o755)
            z = os.path.join(d, "g.zip")
            with open(z, "wb") as f:
                f.write(_zip(files))
            godot_pck.to_pck(z, os.path.join(d, "game.pck"))
            env = dict(os.environ, HOME=d, XDG_DATA_HOME=d, XDG_CONFIG_HOME=d)
            env["COUCHMIX_TOYBOX"] = toybox or os.path.join(d, "no-toybox")
            return subprocess.run([exe, "--headless", *args], cwd=d, env=env, capture_output=True,
                                  text=True, timeout=120)

    def test_main_pack_is_refused_so_the_pack_must_sit_beside_it(self):
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run([official_template(), "--headless", "--main-pack", os.path.join(d, "x.zip")],
                               capture_output=True, text=True, timeout=60)
            self.assertIn("compiled without support for path overrides", r.stdout + r.stderr)

    def test_class_names_resolve(self):
        r = self.boot({
            "project.godot": 'config_version=5\n[application]\nrun/main_scene="res://main.tscn"\n',
            "main.tscn": '[gd_scene format=3]\n\n[ext_resource type="Script" path="res://main.gd" id="1"]\n\n'
                         '[node name="Main" type="Node"]\nscript = ExtResource("1")\n',
            "main.gd": 'extends Node\nfunc _ready() -> void:\n\tprint("CLASS_OK ", Player.new().hp, " ", '
                       'Util.twice(21))\n\tget_tree().quit()\n',
            "sub/player.gd": "class_name Player\nextends RefCounted\nvar hp := 7\n",
            "util.gd": "@tool\nclass_name Util extends RefCounted\nstatic func twice(x: int) -> int:\n\treturn x * 2\n",
        })
        self.assertIn("CLASS_OK 7 42", r.stdout, r.stdout + r.stderr)
        self.assertNotIn("ERROR", r.stdout + r.stderr)

    def test_the_toybox_templates_boot(self):
        sys.path.insert(0, CONSOLE)
        from studio import verify
        for name in ("arcade_2d", "arena_3d", "party_4p"):
            for toybox in (os.path.join(CONSOLE, "toybox"), None):
                with self.subTest(template=name, toybox=bool(toybox)), tempfile.TemporaryDirectory() as d:
                    ws = os.path.join(d, name)
                    shutil.copytree(os.path.join(CONSOLE, "toybox", "templates", name), ws)
                    out = os.path.join(d, "o.cmx")
                    rep = verify.verify_workspace(ws, out, run_sandbox=False, parse_scripts=False)
                    self.assertTrue(rep["ok"], rep)
                    with zipfile.ZipFile(out) as outer, outer.open("payload/game.zip") as gz:
                        inner = zipfile.ZipFile(io.BytesIO(gz.read()))
                        files = {n: inner.read(n) for n in inner.namelist() if not n.endswith("/")}
                    r = self.boot(files, "--quit-after", "180", toybox=toybox)
                    log = r.stdout + r.stderr
                    self.assertEqual(r.returncode, 0, log)
                    self.assertNotIn("ERROR", log)


if __name__ == "__main__":
    unittest.main()
