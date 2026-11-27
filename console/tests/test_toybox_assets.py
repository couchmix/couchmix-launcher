"""Toybox asset library checks that need no Godot: every asset is accounted
for in sources.json (pack, CC0 license, checksum) and in the manifest the
agent reads, every manifest path exists, the .glb files are self-contained,
and the library stays under its size cap."""

import hashlib
import json
import os
import re
import struct
import unittest

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOYBOX = os.path.join(CONSOLE, "toybox")
ASSETS = os.path.join(TOYBOX, "assets")
SDK = os.path.join(TOYBOX, "sdk", "couchmix_sdk.gd")
TEMPLATES = os.path.join(TOYBOX, "templates")
CAP_BYTES = 60 * 1024 * 1024
DOCS = {"LICENSES.md", "sources.json"}
EXTENSIONS = {".glb", ".png", ".ogg", ".ttf"}
# Assets the SDK uses itself rather than the agent loading them by path.
INTERNAL = {"animations/humanoid.glb"}
ASSET_PATH_RE = re.compile(r'"([\w./-]+\.(?:glb|gltf|png|ogg|wav|mp3|ttf|otf))"')


def expand(pattern):
    """Brace expansion as the manifest uses it: a_{x,y} -> a_x a_y."""
    m = re.search(r"\{([^{}]*)\}", pattern)
    if not m:
        return [pattern]
    out = []
    for alt in m.group(1).split(","):
        out += expand(pattern[:m.start()] + alt + pattern[m.end():])
    return out


def manifest_paths(manifest):
    """Every asset path the manifest promises, relative to assets/."""
    paths = []

    def walk(node):
        for key, val in node.items():
            m = re.fullmatch(r"([\w/]+)/\*\.(\w+)", key)
            if m:
                files = val["files"] if isinstance(val, dict) else val
                for stem in files.split():
                    paths.extend(f"{m.group(1)}/{s}.{m.group(2)}" for s in expand(stem))
            elif isinstance(val, dict):
                walk(val)

    walk(manifest["assets"])
    for name in manifest["assets"]["characters"]["names"].split():
        paths.extend(f"characters/{n}.glb" for n in expand(name))
    return paths


def shipped_assets():
    out = []
    for root, _, files in os.walk(ASSETS):
        for f in files:
            rel = os.path.relpath(os.path.join(root, f), ASSETS).replace(os.sep, "/")
            if rel not in DOCS:
                out.append(rel)
    return sorted(out)


def read_glb(path):
    with open(path, "rb") as f:
        data = f.read()
    magic, version, length = struct.unpack_from("<4sII", data, 0)
    if magic != b"glTF" or version != 2 or length != len(data):
        raise ValueError(f"{path}: not a glTF 2 .glb")
    clen, ctype = struct.unpack_from("<II", data, 12)
    if ctype != 0x4E4F534A:
        raise ValueError(f"{path}: first chunk isn't JSON")
    return json.loads(data[20:20 + clen])


class ToyboxAssetTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ASSETS, "sources.json"), encoding="utf-8") as f:
            cls.sources = json.load(f)
        with open(os.path.join(TOYBOX, "manifest.json"), encoding="utf-8") as f:
            cls.manifest = json.load(f)
        with open(os.path.join(ASSETS, "LICENSES.md"), encoding="utf-8") as f:
            cls.licenses = f.read()
        with open(SDK, encoding="utf-8") as f:
            cls.sdk = f.read()
        cls.assets = shipped_assets()

    def test_library_is_not_empty_and_covers_every_category(self):
        tops = {a.split("/", 1)[0] for a in self.assets}
        for cat in ("characters", "animations", "props", "env", "vehicles", "sprites", "tilesets",
                    "ui", "particles", "fonts", "sfx", "music"):
            self.assertIn(cat, tops)
        self.assertGreater(len(self.assets), 300)

    def test_total_size_is_under_the_cap(self):
        total = sum(os.path.getsize(os.path.join(ASSETS, a)) for a in self.assets)
        self.assertLess(total, CAP_BYTES, f"{total / 1e6:.1f} MB")

    def test_file_types_and_names(self):
        for rel in self.assets:
            with self.subTest(asset=rel):
                self.assertIn(os.path.splitext(rel)[1], EXTENSIONS)
                self.assertRegex(rel, r"^[a-z0-9_/]+\.[a-z0-9]+$")

    def test_every_asset_has_a_cc0_source_and_matching_checksum(self):
        packs = self.sources["packs"]
        files = self.sources["files"]
        self.assertEqual(sorted(files), self.assets)
        for rel in self.assets:
            with self.subTest(asset=rel):
                info = files[rel]
                with open(os.path.join(ASSETS, rel), "rb") as f:
                    self.assertEqual(hashlib.sha256(f.read()).hexdigest(), info["sha256"])
                for pid in [info["pack"]] + ([info["also"]["pack"]] if "also" in info else []):
                    self.assertIn(pid, packs)
                self.assertTrue(info["from"])

    def test_every_pack_is_cc0_with_provenance_and_credited(self):
        for pid, pack in self.sources["packs"].items():
            with self.subTest(pack=pid):
                self.assertEqual(pack["license"], "CC0-1.0")
                self.assertIn("CC0", pack["license_evidence"])
                self.assertRegex(pack["archive_sha256"], r"^[0-9a-f]{64}$")
                self.assertTrue(pack["page"].startswith("https://"))
                for key in ("title", "author", "version", "download", "retrieved"):
                    self.assertTrue(pack[key], key)
                self.assertIn(pack["page"], self.licenses)
        used = {f["pack"] for f in self.sources["files"].values()}
        self.assertEqual(used | {f["also"]["pack"] for f in self.sources["files"].values() if "also" in f},
                         set(self.sources["packs"]))

    def test_every_manifest_path_exists(self):
        paths = manifest_paths(self.manifest)
        self.assertGreater(len(paths), 300)
        for rel in paths:
            with self.subTest(path=rel):
                self.assertTrue(os.path.isfile(os.path.join(ASSETS, rel)), rel)

    def test_every_asset_is_in_the_manifest(self):
        listed = set(manifest_paths(self.manifest)) | INTERNAL
        self.assertEqual([a for a in self.assets if a not in listed], [])

    def test_sdk_and_template_asset_paths_exist(self):
        texts = [self.sdk]
        with open(os.path.join(TOYBOX, "GODOT_AI_GUIDE.md"), encoding="utf-8") as f:
            texts.append(f.read())
        for name in sorted(os.listdir(TEMPLATES)):
            with open(os.path.join(TEMPLATES, name, "main.gd"), encoding="utf-8") as f:
                texts.append(f.read())
        found = []
        for text in texts:
            found += ASSET_PATH_RE.findall(text)
            # load_character("knight") and the like.
            found += [f"characters/{n}.glb" for n in re.findall(r'load_character\("(\w+)"', text)]
        self.assertGreater(len(found), 10)
        for rel in found:
            rel = rel[len("assets/"):] if rel.startswith("assets/") else rel  # the loaders accept both
            with self.subTest(path=rel):
                self.assertTrue(os.path.isfile(os.path.join(ASSETS, rel)), rel)

    def test_manifest_characters_and_sockets_match_the_sdk(self):
        chars = self.manifest["assets"]["characters"]
        names = sorted(n for pat in chars["names"].split() for n in expand(pat))
        sdk_names = sorted(re.findall(r'"(\w+)"', self.sdk.split("const CHARACTERS :=", 1)[1].split("]", 1)[0]))
        self.assertEqual(names, sdk_names)
        self.assertEqual(sorted(os.path.splitext(f)[0] for f in os.listdir(os.path.join(ASSETS, "characters"))), names)
        for sock, bone in chars["sockets"].items():
            self.assertIn(f'"{sock}": "{bone}"', self.sdk)
        loops = self.sdk.split("const LOOPING_ANIMS :=", 1)[1].split("]", 1)[0]
        self.assertEqual(sorted(chars["looping"].split()), sorted(re.findall(r'"(\w+)"', loops)))
        for anim in chars["looping"].split():
            self.assertIn(anim, chars["animations"].split())
        for spec in ("idle", "run", "jump", "slash", "punch", "dodge", "dance", "hit", "die", "drive"):
            self.assertIn(spec, chars["animations"].split())

    def test_glbs_are_self_contained(self):
        # No editor import on the console: a .glb must carry its buffers and
        # textures, since GLTFDocument loads it straight from the Toybox.
        for rel in self.assets:
            if not rel.endswith(".glb"):
                continue
            with self.subTest(asset=rel):
                j = read_glb(os.path.join(ASSETS, rel))
                self.assertEqual(len(j.get("buffers", [])), 1)
                self.assertNotIn("uri", j["buffers"][0])
                for img in j.get("images", []):
                    self.assertNotIn("uri", img)
                if rel.startswith("animations/"):
                    self.assertGreater(len(j.get("animations", [])), 30)
                else:
                    self.assertTrue(j.get("meshes"), "no meshes")
                if rel.startswith("characters/"):
                    self.assertNotIn("animations", j)
                    self.assertEqual(len(j["skins"]), 1)
                    self.assertEqual(len(j["skins"][0]["joints"]), 41)


if __name__ == "__main__":
    unittest.main()
