"""Toybox asset library checks that need no Godot: every asset is accounted
for in sources.json (pack, an allowed license, checksum) and in the manifest
the agent reads, credits.json credits every pack, every manifest path
exists, the .glb files are self-contained, and the library stays under its
size cap."""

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
CAP_BYTES = 80 * 1024 * 1024
DOCS = {"LICENSES.md", "sources.json", "credits.json"}
EXTENSIONS = {".glb", ".png", ".jpg", ".ogg", ".ttf", ".gdshader"}
# Assets the SDK uses itself rather than the agent loading them by path.
INTERNAL = {"animations/humanoid.glb", "animations/mini.glb"}
ASSET_PATH_RE = re.compile(r'"([\w./-]+\.(?:glb|gltf|png|jpg|ogg|wav|mp3|ttf|otf|gdshader))"')
# The user's rule: any free/open license; nothing ShareAlike, NonCommercial,
# NoDerivatives, "personal use" or custom.
ALLOWED_LICENSES = {"CC0-1.0", "Unlicense", "CC-BY-3.0", "CC-BY-4.0", "MIT", "Apache-2.0", "BSD-2-Clause",
                    "BSD-3-Clause", "Zlib", "ISC", "OFL-1.1"}
# Licenses whose full text must ship with the work (credits.json license_texts).
NEEDS_TEXT = {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "Zlib", "ISC", "OFL-1.1"}
# The packs a shipped file came from (a clip library draws on several).
def file_packs(info):
    return [info["pack"]] + ([info["also"]["pack"]] if "also" in info else []) + [m["pack"] for m in info.get("more", [])]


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

    assets = manifest["assets"]
    walk({k: v for k, v in assets.items() if k != "creatures/*.glb"})
    chars = assets["characters"]
    for name in (chars["names"] + " " + chars["mini"]["names"]).split():
        paths.extend(f"characters/{n}.glb" for n in expand(name))
    for names in assets["creatures/*.glb"]["clips"].values():
        paths.extend(f"creatures/{n}.glb" for pat in names.split() for n in expand(pat))
    for mat, maps in assets["materials"]["maps"].items():
        paths.extend(f"materials/{mat}/{m}.jpg" for m in maps.split())
    return paths


def creature_names(manifest):
    return sorted(n for names in manifest["assets"]["creatures/*.glb"]["clips"].values()
                  for pat in names.split() for n in expand(pat))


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
    maxDiff = None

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
        for cat in ("characters", "animations", "creatures", "props", "env", "vehicles", "sprites", "tilesets",
                    "ui", "particles", "fonts", "sfx", "music", "skies", "materials", "shaders"):
            self.assertIn(cat, tops)
        self.assertGreater(len(self.assets), 1000)

    def test_total_size_is_under_the_cap(self):
        total = sum(os.path.getsize(os.path.join(ASSETS, a)) for a in self.assets)
        self.assertLess(total, CAP_BYTES, f"{total / 1e6:.1f} MB")

    def test_file_types_and_names(self):
        for rel in self.assets:
            with self.subTest(asset=rel):
                self.assertIn(os.path.splitext(rel)[1], EXTENSIONS)
                self.assertRegex(rel, r"^[a-z0-9_/]+\.[a-z0-9]+$")

    def test_every_asset_has_a_source_and_matching_checksum(self):
        packs = self.sources["packs"]
        files = self.sources["files"]
        self.assertEqual(sorted(files), self.assets)
        for rel in self.assets:
            with self.subTest(asset=rel):
                info = files[rel]
                with open(os.path.join(ASSETS, rel), "rb") as f:
                    self.assertEqual(hashlib.sha256(f.read()).hexdigest(), info["sha256"])
                for pid in file_packs(info):
                    self.assertIn(pid, packs)
                self.assertTrue(info["from"])

    def test_every_pack_has_an_allowed_license_with_provenance(self):
        for pid, pack in self.sources["packs"].items():
            with self.subTest(pack=pid):
                self.assertIn(pack["license"], ALLOWED_LICENSES, "not an allowed license")
                self.assertTrue(pack["license_url"].startswith("https://"))
                self.assertGreater(len(pack["license_evidence"]), 20)
                for key in ("title", "author", "version", "retrieved"):
                    self.assertTrue(pack[key], key)
                self.assertTrue(pack.get("download") or pack.get("downloads"))
                if pack.get("origin") == "repository":
                    # Written for the Toybox: it must be in this repository.
                    self.assertTrue(os.path.isdir(os.path.join(CONSOLE, "..", pack["page"])), pack["page"])
                    self.assertEqual(pack["license"], "CC0-1.0")
                else:
                    self.assertTrue(pack["page"].startswith("https://"))
                    shas = list(pack.get("files_sha256", {}).values()) or [pack.get("archive_sha256", "")]
                    for sha in shas:
                        self.assertRegex(sha, r"^[0-9a-f]{64}$")
                if pack["license"] == "CC0-1.0":
                    self.assertTrue("CC0" in pack["license_evidence"] or "public domain" in pack["license_evidence"])
                if pack["license"].startswith("CC-BY"):
                    self.assertIn("Attribution", pack["license_evidence"])
                    self.assertTrue(pack.get("attribution"), "CC-BY needs its credit line")
                if pack["license"] == "OFL-1.1":
                    self.assertIn("Copyright", pack["copyright"])
                self.assertIn(pack["title"], self.licenses)
        used = {p for f in self.sources["files"].values() for p in file_packs(f)}
        self.assertEqual(used, set(self.sources["packs"]))

    def test_credits_json_credits_every_pack(self):
        with open(os.path.join(ASSETS, "credits.json"), encoding="utf-8") as f:
            credits = json.load(f)
        self.assertEqual(credits["version"], 1)
        rows = credits["packs"]
        self.assertEqual([r["name"].casefold() for r in rows], sorted(r["name"].casefold() for r in rows))
        by_key = {(r["name"], r["source_url"]): r for r in rows}
        self.assertEqual(len(rows), len(self.sources["packs"]))
        counts = {}
        for info in self.sources["files"].values():
            for pid in dict.fromkeys(file_packs(info)):
                counts[pid] = counts.get(pid, 0) + 1
        for pid, pack in self.sources["packs"].items():
            with self.subTest(pack=pid):
                row = by_key[(pack["title"], pack["page"])]
                self.assertEqual(set(row), {"name", "author", "license", "license_url", "source_url",
                                            "attribution", "categories", "files"})
                self.assertEqual((row["author"], row["license"], row["license_url"]),
                                 (pack["author"], pack["license"], pack["license_url"]))
                self.assertEqual(row["files"], counts[pid])
                self.assertTrue(row["categories"])
                att = row["attribution"]
                self.assertGreater(len(att), 20)
                if pack["license"].startswith("CC-BY"):
                    # Title, author, license and source, as CC-BY asks.
                    for part in (pack["title"], pack["author"].split(" (")[0], "Attribution", pack["license_url"][8:]):
                        self.assertIn(part, att)
                    self.assertIn(pack["page"], att)
                if pack["license"] == "OFL-1.1":
                    self.assertIn(pack["copyright"].rstrip("."), att)
                    self.assertIn("Open Font License", att)
        for lic in {p["license"] for p in self.sources["packs"].values()} & NEEDS_TEXT:
            self.assertGreater(len(credits["license_texts"].get(lic, "")), 1000, lic)
        if "OFL-1.1" in credits["license_texts"]:
            self.assertIn("SIL OPEN FONT LICENSE Version 1.1", credits["license_texts"]["OFL-1.1"])

    def test_shaders_are_ours_and_cc0(self):
        shaders = [a for a in self.assets if a.startswith("shaders/")]
        self.assertGreaterEqual(len(shaders), 10)
        for rel in shaders:
            with self.subTest(shader=rel):
                with open(os.path.join(ASSETS, rel), encoding="utf-8") as f:
                    text = f.read()
                self.assertIn("CC0 1.0, by Couchmix", text.splitlines()[0])
                self.assertRegex(text, r"(?m)^shader_type (spatial|canvas_item|sky);")
                self.assertEqual(self.sources["files"][rel]["pack"], "couchmix-shaders")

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
            # A bare file name ("albedo.jpg") is a fragment the code joins to a dir.
            found += [p for p in ASSET_PATH_RE.findall(text) if "/" in p]
            # load_character("knight") and the like.
            found += [f"characters/{n}.glb" for n in re.findall(r'load_character\("(\w+)"', text)]
        self.assertGreater(len(found), 10)
        for rel in found:
            rel = rel[len("assets/"):] if rel.startswith("assets/") else rel  # the loaders accept both
            with self.subTest(path=rel):
                self.assertTrue(os.path.isfile(os.path.join(ASSETS, rel)), rel)

    def sdk_list(self, const):
        return sorted(re.findall(r'"(\w+)"', self.sdk.split(f"const {const} :=", 1)[1].split("]", 1)[0]))

    def test_manifest_characters_and_sockets_match_the_sdk(self):
        chars = self.manifest["assets"]["characters"]
        names = sorted(n for pat in chars["names"].split() for n in expand(pat))
        minis = sorted(n for pat in chars["mini"]["names"].split() for n in expand(pat))
        self.assertEqual(names, self.sdk_list("CHARACTERS"))
        self.assertEqual(minis, self.sdk_list("MINI_CHARACTERS"))
        self.assertEqual(sorted(os.path.splitext(f)[0] for f in os.listdir(os.path.join(ASSETS, "characters"))),
                         sorted(names + minis))
        self.assertEqual(creature_names(self.manifest), self.sdk_list("CREATURES"))
        self.assertEqual(sorted(os.path.splitext(f)[0] for f in os.listdir(os.path.join(ASSETS, "creatures"))),
                         self.sdk_list("CREATURES"))
        for sock, bone in chars["sockets"].items():
            self.assertIn(f'"{sock}": "{bone}"', self.sdk)
        for sock, bone in chars["mini"]["sockets"].items():
            self.assertIn(f'"{sock}": "{bone}"', self.sdk)
        self.assertEqual(sorted(chars["looping"].split()), self.sdk_list("LOOPING_ANIMS"))
        self.assertEqual(sorted(chars["mini"]["looping"].split()), self.sdk_list("MINI_LOOPING_ANIMS"))
        for anim in chars["looping"].split():
            self.assertIn(anim, chars["animations"].split())
        for anim in chars["mini"]["looping"].split():
            self.assertIn(anim, chars["mini"]["animations"].split())
        # The spec set, and the gaps the first library had.
        for spec in ("idle", "run", "jump", "slash", "punch", "dodge", "dance", "hit", "die", "drive",
                     "swim", "climb", "crouch", "sneak", "wave", "cheer", "sit", "sit_chair"):
            self.assertIn(spec, chars["animations"].split())
        for alias, clip in re.findall(r'"(\w+)": "(\w+)"', self.sdk.split("const ANIM_ALIASES :=", 1)[1].split("}", 1)[0]):
            self.assertIn(clip, chars["animations"].split(), alias)
            self.assertNotIn(alias, chars["animations"].split(), "an alias hides a real clip")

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
                    self.assertGreater(len(j.get("animations", [])), 20)
                else:
                    self.assertTrue(j.get("meshes"), "no meshes")
                if rel.startswith("characters/"):
                    self.assertNotIn("animations", j)
                    # One skeleton (a mesh may come with its own copy of the skin).
                    skins = [{j["nodes"][i]["name"] for i in sk["joints"]} for sk in j["skins"]]
                    joints = skins[0]
                    self.assertTrue(all(sk == joints for sk in skins))
                    if rel.startswith("characters/mini_"):
                        self.assertEqual(len(joints), 7)
                    else:
                        # The KayKit rig: 23 deform bones (1.0 characters add 18 IK ones).
                        self.assertIn(len(joints), (23, 41))
                        self.assertTrue({"hips", "chest", "head", "handslot.r", "handslot.l", "foot.l"} <= joints)
                if rel.startswith("creatures/"):
                    self.assertGreaterEqual(len(j.get("animations", [])), 3)
                if rel.startswith("animations/"):
                    # Clips key only bones the skins have, so every character can play them.
                    keyed = {j["nodes"][c["target"]["node"]]["name"] for a in j["animations"] for c in a["channels"]}
                    if rel == "animations/humanoid.glb":
                        self.assertEqual(len(keyed), 23, sorted(keyed))


if __name__ == "__main__":
    unittest.main()
