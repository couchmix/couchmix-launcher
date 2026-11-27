"""Writes console/toybox/manifest.json: the asset catalog the agent reads.

Usage: python3 -I gen_manifest.py <toybox_dir> [godot]

The manifest is the full catalog (every file, as stems with a_{x,y}
braces). Its "summary" is the compact part the studio puts in the agent's
prompt (studio/service.py): categories, character, creature, clip, socket,
sky, material and shader names and the SDK, with a pointer to this file for
the rest. With a Godot binary, models' heights are measured (posed, skinned
meshes included); without, the previous manifest's are kept. Keys other
than the generated ones (sdk, sfx, character_rig, palettes, templates) are
kept from the previous manifest.
"""
import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fbx2glb  # noqa: E402
import glbtool  # noqa: E402

TOYBOX = sys.argv[1]
GODOT = sys.argv[2] if len(sys.argv) > 2 else None
A = os.path.abspath(os.path.join(TOYBOX, "assets"))


def compress(names):
    """a_x a_y b -> a_{x,y} b (one level, on the last '_')."""
    groups = {}
    for n in sorted(names):
        key, _, tail = n.rpartition("_")
        groups.setdefault(key if key else n, []).append(tail if key else None)
    out = []
    for key, tails in groups.items():
        if None in tails or len(tails) < 2:
            out += [key if t is None else f"{key}_{t}" for t in tails]
        else:
            out.append(f"{key}_{{{','.join(tails)}}}")
    return " ".join(out)


def names(d, ext, prefix=""):
    return sorted(f[: -len(ext) - 1] for f in os.listdir(os.path.join(A, d))
                  if f.endswith("." + ext) and f.startswith(prefix))


def stems(d, ext, prefix=""):
    return compress(names(d, ext, prefix))


def group(d, ext, note, files=None):
    return {"note": note, "files": files if files is not None else stems(d, ext)}


def clips(rel):
    j, _ = glbtool.load(os.path.join(A, rel))
    return [a["name"] for a in j.get("animations", [])]


old = json.load(open(os.path.join(TOYBOX, "manifest.json")))
MEASURE_GD = """extends SceneTree
func _init() -> void:
	for p in OS.get_cmdline_user_args():
		var d := GLTFDocument.new()
		var s := GLTFState.new()
		d.append_from_file(p, s)
		var sc := d.generate_scene(s) as Node3D
		var box := posed_aabb(sc)
		print("SIZE ", p.get_file().get_basename(), " ", snappedf(box.size.y, 0.1))
		sc.free()
	quit()

""" + fbx2glb.CONVERT_GD[fbx2glb.CONVERT_GD.index("# The model's bounds"):]


def measure(rels):
    if not GODOT:
        return old.get("assets", {}).get("heights", {})
    with tempfile.TemporaryDirectory() as proj:
        with open(os.path.join(proj, "project.godot"), "w") as f:
            f.write('config_version=5\n[application]\nconfig/name="measure"\n')
        with open(os.path.join(proj, "m.gd"), "w") as f:
            f.write(MEASURE_GD)
        r = subprocess.run([GODOT, "--headless", "--path", proj, "--script", "res://m.gd", "--",
                            *[os.path.join(A, r) for r in rels]], capture_output=True, text=True, timeout=600)
    out = {}
    for line in r.stdout.splitlines():
        if line.startswith("SIZE "):
            _, n, h = line.split()
            out[n] = float(h)
    return out


models = {
    "props/weapons/*.glb": group("props/weapons", "glb", "hand_r; *_offhand -> hand_l"),
    "props/shields/*.glb": group("props/shields", "glb", "hand_l"),
    "props/hats/*.glb": group("props/hats", "glb", "head; load_character(n, false) removes the own hat"),
    "props/capes/*.glb": group("props/capes", "glb", "back"),
    "props/blasters/*.glb": group("props/blasters", "glb", "toy guns 0.4-0.9 m, long axis Z: position/rotate them yourself in hand_r"),
    "props/board/*.glb": group("props/board", "glb", "3D board game bits (KayKit): dice ~0.75 m, pawns, meeples, coins, dominoes; tint_model() to recolor"),
    "env/platformer/*.glb": group("env/platformer", "glb", "bright platformer kit, 1 m grid"),
    "env/nature/*.glb": group("env/nature", "glb", "low-poly nature, 1 m grid"),
    "env/dungeon/*.glb": group("env/dungeon", "glb", "dungeon/arena, 4 m tiles, same style as characters"),
    "env/arena/*.glb": group("env/arena", "glb", "small stone arena, 1 m grid"),
    "env/prototype/*.glb": group("env/prototype", "glb", "grid-textured blockout, 4 m"),
    "env/space/*.glb": group("env/space", "glb", "space/sci-fi, ~1 m"),
    "env/towers/*.glb": group("env/towers", "glb", "tower-defense tiles 1 m, stackable tower parts, UFOs"),
    "env/food/*.glb": group("env/food", "glb", "food, real-ish size (apple ~0.2 m): scale up for party games"),
    "env/minigolf/*.glb": group("env/minigolf", "glb", "minigolf course tiles 1 m, balls, clubs, obstacles"),
    "env/racing/*.glb": group("env/racing", "glb", "race track pieces (roads ~10 m), barriers, stands, race cars"),
    "env/furniture/*.glb": group("env/furniture", "glb", "home furniture, ~1 m"),
    "env/city/*.glb": group("env/city", "glb", "city road tiles 1 m, signs, lights, cones"),
    "env/pirate/*.glb": group("env/pirate", "glb", "pirate ships, docks, cannons, palms, treasure"),
    "env/castle/*.glb": group("env/castle", "glb", "modular castle walls/towers, siege engines"),
    "env/holiday/*.glb": group("env/holiday", "glb", "winter holiday: trees, presents, snowmen, toy train"),
    "env/graveyard/*.glb": group("env/graveyard", "glb", "spooky graveyard: graves, crypts, fences, pumpkins"),
    "vehicles/*.glb": group("vehicles", "glb", "face +Z, cars ~3 m; wheels are child nodes wheel-front-left etc.; kart_* carry a driver node 'character'"),
    "vehicles/boats/*.glb": group("vehicles/boats", "glb", "boats and ships, face +Z, ~3 m (ships larger)"),
}

cols = "{beige,green,pink,purple,yellow}"
poses = "{idle,walk_a,walk_b,jump,hit,duck,front,climb_a,climb_b}"
td = "{man_blue,woman_green,robot,soldier,zombie,survivor}_{stand,hold,gun,machine,reload}"
images = {
    "sprites/platformer/characters/*.png": group("", "", "128px side view", f"{cols}_{poses}"),
    "sprites/platformer/enemies/*.png": group("sprites/platformer/enemies", "png", "64px, *_a/*_b = 2-frame walk"),
    "sprites/platformer/tiles/*.png": group("sprites/platformer/tiles", "png", "64px tiles, items, hud_*"),
    "sprites/platformer/backgrounds/*.png": group("sprites/platformer/backgrounds", "png", "256px, tile them"),
    "sprites/topdown/*.png": group("", "", "top-down ~50x43, facing +X (rotation 0)", td),
    "sprites/animals/*.png": group("sprites/animals", "png", "round animal heads ~150px"),
    "sprites/emotes/*.png": group("sprites/emotes", "png", "speech-bubble emotes 32px: pop them over players' heads"),
    "sprites/sports/*.png": group("sprites/sports", "png", "top-down balls/equipment ~20-60px, player_* 21x31 top-down"),
    "sprites/racing/*.png": group("sprites/racing", "png", "top-down racing: cars 71x131 facing up, road_* 128px tiles, track objects"),
    "sprites/space/*.png": group("sprites/space", "png", "space shooter: ships face up ~100px, enemies, lasers, meteors, power-ups, bg_* 256px tiles"),
    "sprites/cards/*.png": group("sprites/cards", "png", "playing cards 140x190: {clubs,diamonds,hearts,spades}_{a,2..10,j,q,k}, back_*, joker"),
    "sprites/board/*.png": group("sprites/board", "png", "board game: die_1..6 64px, pieces, chips"),
    "tilesets/*.png": {"note": "packed grids, no spacing, atlas_tile(path, Vector2i(col,row), Vector2i(px,px)). "
                               "px cols x rows: pixel_platformer_tiles 18 20x9, pixel_platformer_characters 24 9x3, "
                               "pixel_platformer_backgrounds 24 8x3, tiny_dungeon / tiny_town (top-down) 16 12x11, "
                               "topdown_tiles 64 27x20, one_bit_colored / one_bit_mono (1-bit everything) 16 49x22",
                       "files": stems("tilesets", "png")},
    "ui/*.png": {"note": "buttons 192x64 / 64px (NinePatchRect or TextureRect), icons 32px",
                 "files": "{blue,green,grey,red,yellow}_button_{rectangle,rectangle_pressed,round,square} "
                          "arrow_basic_{e,w} check_square_color check_square_color_checkmark divider "
                          "icon_{checkmark,cross} icon_play_light icon_repeat_light slide_hangle "
                          "slide_horizontal_{color,grey} star star_outline"},
    "ui/prompts/*.png": group("ui/prompts", "png", "64px pad glyphs"),
    "particles/*.png": group("particles", "png", "128px white on alpha: tint via modulate/color"),
}
audio = {d + "/*.ogg": stems(d, "ogg") for d in
         ("sfx/ui", "sfx/impact", "sfx/game", "sfx/crowd", "sfx/board", "sfx/voice", "music", "music/jingles")}

HUMANOID_LOOP = ("idle idle_combat walk walk_back run strafe_left strafe_right jump_air block dance drive sit "
                 "sit_chair taunt cheer crouch sneak crawl aim bow_aim cast_loop lie push_ups dig hammer chop_wood "
                 "pickaxe fish work swim swim_idle talk push sprint carry zombie_walk slide fold_arms")
MINI_LOOP = "idle walk run jump_air crouch sit drive hold hold_2h wheelchair wheelchair_move"
CREATURE_LOOP = "idle walk walk_slow run fly eat dance"  # = the SDK's CREATURE_LOOPING_ANIMS
humanoid_clips = clips("animations/humanoid.glb")
mini_clips = clips("animations/mini.glb")
humans = names("characters", "glb")
minis = [n for n in humans if n.startswith("mini_")]
humans = [n for n in humans if not n.startswith("mini_")]
creature_names = names("creatures", "glb")
by_clips = {}
for c in creature_names:
    by_clips.setdefault(" ".join(clips(f"creatures/{c}.glb")), []).append(c)
heights = measure([f"creatures/{c}.glb" for c in creature_names] + ["characters/knight.glb", "characters/mini_male_a.glb"])
skies = names("skies", "jpg")
mats = sorted(os.listdir(os.path.join(A, "materials")))
shaders = names("shaders", "gdshader")
shader_kind = {}
for s in shaders:
    with open(os.path.join(A, "shaders", s + ".gdshader"), encoding="utf-8") as f:
        kind = next(ln.split()[1].rstrip(";") for ln in f if ln.startswith("shader_type"))
    shader_kind.setdefault(kind, []).append(s)

characters = {
    "names": compress(humans),
    "rig": "shared KayKit humanoid Skeleton3D (23 deform bones; the 1.0 characters carry 18 extra IK bones), "
           f"~{heights.get('knight', 2.5)} m tall (scale 0.7), faces +Z",
    "animations": " ".join(humanoid_clips),
    "looping": HUMANOID_LOOP,
    "clip_notes": "swim, swim_idle: put the character's origin at the water line; swim lies flat at y~0, "
                  "swim_idle treads water (feet ~0.6 m below the origin, head ~0.7 m above)",
    "sockets": {"hand_r": "handslot.r", "hand_l": "handslot.l", "head": "head", "back": "chest"},
    "mini": {
        "names": compress(minis),
        "rig": f"Kenney Mini Characters: 7-bone casual rig, ~{heights.get('mini_male_a', 0.7)} m chibis (scale ~2.5 next to knights at 0.7), faces +Z; no hand bones",
        "animations": " ".join(mini_clips),
        "looping": MINI_LOOP,
        "sockets": {"hand_r": "arm-right", "hand_l": "arm-left", "head": "head", "back": "torso"},
    },
}
creatures = {
    "note": "load_creature(name) -> Node3D with its own AnimationPlayer playing idle (or fly); play_anim(c, clip). "
            "Faces +Z, feet at y=0. Heights in m: " + " ".join(f"{c} {heights[c]}" for c in creature_names if c in heights),
    "clips": {k: compress(v) for k, v in sorted(by_clips.items(), key=lambda kv: kv[1])},
    "looping": CREATURE_LOOP,
}

manifest = {
    "godot_version": old["godot_version"],
    "mount_path": old["mount_path"],
    "summary": {},
    "assets": {
        "status": "Toybox library (CC0 / CC-BY / OFL, credited on the console). Paths are relative to assets/; files are stems, a_{x,y} = a_x a_y",
        "fallback": "loaders return null without the Toybox: keep a primitive/_draw() fallback",
        "characters": characters,
        "creatures/*.glb": creatures,
        "models": models,
        "images": images,
        "skies/*.jpg": {"note": "2048x1024 equirect panoramas: set_sky(name) (also lights the scene); 'clouds' = the sky_clouds shader",
                        "files": " ".join(skies)},
        "materials": {"note": "PBR sets, 512px maps: load_material(name, uv_scale) -> StandardMaterial3D (triplanar by default)",
                      "names": " ".join(mats),
                      "maps": {m: " ".join(sorted(f[:-4] for f in os.listdir(os.path.join(A, "materials", m)))) for m in mats}},
        "shaders/*.gdshader": {"note": "apply_shader(node, name, params) (spatial: every mesh under node; canvas_item: the CanvasItem); "
                                       "sky: set_sky('clouds')",
                               "files": " ".join(shaders),
                               "kinds": {k: " ".join(v) for k, v in sorted(shader_kind.items())}},
        "fonts/*.ttf": stems("fonts", "ttf"),
        "audio": audio,
        "heights": heights,
    },
    "sdk": old["sdk"],
    "sfx": old["sfx"],
    "character_rig": old["character_rig"],
    "palettes": old["palettes"],
    "templates": old["templates"],
}
manifest["sdk"]["methods"] = [
    "player_color(p: int) -> Color",
    "connected_player_count(minimum := 1, maximum := 4) -> int",
    "get_move_vector(p: int, deadzone := 0.22) -> Vector2",
    "is_action_pressed(p: int, action: String) -> bool",
    "is_action_just_pressed(p: int, action: String) -> bool",
    "rumble(p: int, weak := 0.35, strong := 0.55, duration := 0.14)",
    "shake_camera(cam: Camera2D|Camera3D, strength := 0.25, duration := 0.18)",
    "make_hud_layer(margin := 48) -> {layer: CanvasLayer, root: MarginContainer}",
    "make_label(text, font_size := 32, color := WHITE, font: Font = null) -> Label",
    "save_json(filename: String, data: Variant) -> bool",
    "load_json(filename: String, default_value := {}) -> Variant",
    "play_sfx(kind_or_path: String, volume_db := -8.0)",
    "build_character_rig(body: Color, accent := WHITE, style := 'hero') -> Node3D",
    "has_toybox() -> bool",
    "toybox_files(dir: String, ext := '') -> PackedStringArray",
    "load_model(path: String) -> Node3D",
    "load_character(name: String, gear := true) -> Node3D",
    "load_creature(name: String) -> Node3D",
    "play_anim(character_or_creature, anim: String, then := '', blend := 0.15, speed := 1.0) -> bool",
    "get_anim_player(character) -> AnimationPlayer",
    "attach_to_socket(character, socket: String, prop: Node3D) -> Node3D",
    "clear_socket(character, socket: String)",
    "tint_model(model: Node, color: Color)",
    "set_sky(name: String, energy := 1.0) -> WorldEnvironment",
    "load_material(name: String, uv_scale := 1.0, triplanar := true) -> StandardMaterial3D",
    "apply_shader(node: Node, name: String, params := {}) -> ShaderMaterial",
    "set_shader_param(node: Node, param: String, value: Variant)",
    "flash_model(model: Node, color := WHITE, duration := 0.15)",
    "load_texture(path: String) -> Texture2D",
    "atlas_tile(path: String, cell: Vector2i, tile_size: Vector2i) -> AtlasTexture",
    "load_sfx(path: String) -> AudioStream",
    "play_music(path: String, volume_db := -14.0, loop := true) -> AudioStreamPlayer",
    "stop_music()",
    "load_font(path: String) -> Font",
]
manifest["character_rig"] = {
    "kind": "build_character_rig(): primitive meshes, no skeleton (fallback); tween it",
    "styles": old["character_rig"]["styles"],
    "parts": old["character_rig"]["parts"],
    "sockets": old["character_rig"]["sockets"],
}


def count(d, ext):
    return len([f for f in os.listdir(os.path.join(A, d)) if f.endswith("." + ext)])


manifest["summary"] = {
    "toybox": "read-only asset library; the full catalog (every file name, notes, sizes) is the manifest.json "
              "named in the prompt: read it before picking files. Load only via the Couchmix SDK by path relative to assets/; "
              "loaders return null without the Toybox, so keep a primitive fallback",
    "characters": f"load_character(name): {compress(humans)} (humanoid rig, sockets hand_r hand_l head back, "
                  f"scale 0.7; swim clips: origin = water surface); casual minis {compress(minis)} (~0.7 m)",
    "animations": " ".join(humanoid_clips),
    "mini_animations": " ".join(mini_clips),
    "creatures": "load_creature(name): " + " ".join(creature_names) + " (own clips: idle walk run attack die jump fly eat dance ...)",
    "models": " ".join(f"{k[:-6]}({count(k[:-6], 'glb')})" for k in models),
    "images": "load_texture(path) / atlas_tile(): " + " ".join(k[:-6] for k in images),
    "skies": "set_sky(name): " + " ".join(skies) + " clouds",
    "materials": "load_material(name): " + " ".join(mats),
    "shaders": "apply_shader(node, name, params): " + " ".join(s for s in shaders if not s.startswith("sky_")),
    "fonts": "fonts/" + stems("fonts", "ttf").replace(" ", " fonts/") + " (.ttf)",
    "music": "music/*.ogg: " + stems("music", "ogg") + "; music/jingles/*",
    "sfx": "play_sfx(kind): " + " ".join(old["sfx"]) + "; or a path: " + " ".join(k[:-6] for k in audio if k.startswith("sfx")),
    "sdk": manifest["sdk"]["methods"],
}


def dump(obj, depth=0):
    # One line per leaf group: readable, but no wasted whitespace.
    leaf = isinstance(obj, dict) and all(isinstance(v, (str, int, float, list)) for v in obj.values())
    if isinstance(obj, dict) and depth < 3 and not (leaf and depth >= 2):
        pad = " " * (depth + 1)
        items = [f"{pad}{json.dumps(k)}: {dump(v, depth + 1)}" for k, v in obj.items()]
        return "{\n" + ",\n".join(items) + "\n" + " " * depth + "}"
    return json.dumps(obj, ensure_ascii=False, separators=(", ", ": "))


raw = dump(manifest) + "\n"
assert json.loads(raw) == manifest
with open(os.path.join(TOYBOX, "manifest.json"), "w", encoding="utf-8") as f:
    f.write(raw)
summary = json.dumps(manifest["summary"], ensure_ascii=False, separators=(",", ":"))
print("manifest chars:", len(raw), "summary chars:", len(summary))
