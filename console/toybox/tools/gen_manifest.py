"""Writes console/toybox/manifest.json: the compact catalog the agent reads."""
import json
import os
import sys

TOYBOX = sys.argv[1]
A = os.path.join(TOYBOX, "assets")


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


def stems(d, ext):
    return compress(f[: -len(ext) - 1] for f in os.listdir(os.path.join(A, d)) if f.endswith("." + ext))


def group(d, ext, note, files=None):
    return {"note": note, "files": files if files is not None else stems(d, ext)}


old = json.load(open(os.path.join(TOYBOX, "manifest.json")))

models = {
    "props/weapons/*.glb": group("props/weapons", "glb", "hand_r; *_offhand -> hand_l"),
    "props/shields/*.glb": group("props/shields", "glb", "hand_l"),
    "props/hats/*.glb": group("props/hats", "glb", "head; load_character(n, false) removes the own hat"),
    "props/capes/*.glb": group("props/capes", "glb", "back"),
    "props/blasters/*.glb": group("props/blasters", "glb", "toy guns 0.4-0.9 m, long axis Z: position/rotate them yourself in hand_r"),
    "env/platformer/*.glb": group("env/platformer", "glb", "bright platformer kit, 1 m grid"),
    "env/nature/*.glb": group("env/nature", "glb", "low-poly nature, 1 m grid"),
    "env/dungeon/*.glb": group("env/dungeon", "glb", "dungeon/arena, 4 m tiles, same style as characters"),
    "env/arena/*.glb": group("env/arena", "glb", "small stone arena, 1 m grid"),
    "env/prototype/*.glb": group("env/prototype", "glb", "grid-textured blockout, 4 m"),
    "env/space/*.glb": group("env/space", "glb", "space/sci-fi, ~1 m"),
    "env/towers/*.glb": group("env/towers", "glb", "tower-defense tiles 1 m, stackable tower parts, UFOs"),
    "vehicles/*.glb": group("vehicles", "glb", "face +Z, cars ~3 m; wheels are child nodes wheel-front-left etc.; kart_* carry a driver node 'character'"),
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
    "tilesets/*.png": {"note": "packed grids, no spacing, atlas_tile(path, Vector2i(col,row), Vector2i(px,px)). "
                               "px cols x rows: pixel_platformer_tiles 18 20x9, pixel_platformer_characters 24 9x3, "
                               "pixel_platformer_backgrounds 24 8x3, tiny_dungeon / tiny_town (top-down) 16 12x11, "
                               "topdown_tiles 64 27x20",
                       "files": stems("tilesets", "png")},
    "ui/*.png": {"note": "buttons 192x64 / 64px (NinePatchRect or TextureRect), icons 32px",
                 "files": "{blue,green,grey,red,yellow}_button_{rectangle,rectangle_pressed,round,square} "
                          "arrow_basic_{e,w} check_square_color check_square_color_checkmark divider "
                          "icon_{checkmark,cross} icon_play_light icon_repeat_light slide_hangle "
                          "slide_horizontal_{color,grey} star star_outline"},
    "ui/prompts/*.png": group("ui/prompts", "png", "64px pad glyphs"),
    "particles/*.png": group("particles", "png", "128px white on alpha: tint via modulate/color"),
}
fonts = stems("fonts", "ttf")
audio = {
    "sfx/ui/*.ogg": stems("sfx/ui", "ogg"),
    "sfx/impact/*.ogg": stems("sfx/impact", "ogg"),
    "sfx/game/*.ogg": stems("sfx/game", "ogg"),
    "sfx/voice/*.ogg": stems("sfx/voice", "ogg"),
    "music/*.ogg": stems("music", "ogg"),
    "music/jingles/*.ogg": stems("music/jingles", "ogg"),
}
loop = "idle idle_combat walk walk_back run strafe_left strafe_right jump_air block dance drive sit taunt"
anims = ("idle idle_combat walk walk_back run strafe_left strafe_right jump jump_start jump_air jump_land "
         "slash chop stab slash_2h spin punch punch_b kick block block_hit shoot shoot_2h cast throw "
         "dodge dodge_back dodge_left dodge_right hit hit_b die die_b dance taunt drive sit pickup interact use_item spawn")

manifest = {
    "godot_version": old["godot_version"],
    "mount_path": old["mount_path"],
    "assets": {
        "status": "CC0 library. Paths are relative to assets/; files are stems, a_{x,y} = a_x a_y",
        "fallback": "loaders return null without the Toybox: keep a primitive/_draw() fallback",
        "characters": {
            "names": stems("characters", "glb"),
            "rig": "one shared 41-bone humanoid Skeleton3D; ~2.4 m tall (scale 0.7), faces +Z",
            "animations": anims,
            "looping": loop,
            "gaps": "dance = cheer; drive = seated; no swim/climb",
            "sockets": {"hand_r": "handslot.r", "hand_l": "handslot.l", "head": "head", "back": "chest"},
        },
        "models": models,
        "images": images,
        "fonts/*.ttf": fonts,
        "audio": audio,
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
    "play_anim(character, anim: String, then := '', blend := 0.15, speed := 1.0) -> bool",
    "get_anim_player(character) -> AnimationPlayer",
    "attach_to_socket(character, socket: String, prop: Node3D) -> Node3D",
    "clear_socket(character, socket: String)",
    "tint_model(model: Node, color: Color)",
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
def dump(obj, depth=0):
    # One line per leaf group: readable, but no wasted whitespace.
    leaf = isinstance(obj, dict) and all(isinstance(v, (str, int, list)) for v in obj.values())
    if isinstance(obj, dict) and depth < 3 and not (leaf and depth >= 2):
        pad = " " * (depth + 1)
        items = [f"{pad}{json.dumps(k)}: {dump(v, depth + 1)}" for k, v in obj.items()]
        return "{\n" + ",\n".join(items) + "\n" + " " * depth + "}"
    return json.dumps(obj, ensure_ascii=False, separators=(", ", ": "))


raw = dump(manifest) + "\n"
assert json.loads(raw) == manifest
with open(os.path.join(TOYBOX, "manifest.json"), "w", encoding="utf-8") as f:
    f.write(raw)
print("manifest chars:", len(raw), "compact:", len(json.dumps(manifest, separators=(",", ":"))))
