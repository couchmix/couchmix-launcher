"""Builds console/toybox/assets from the downloaded CC0 packs.

Usage: python3 -I build.py <dl_dir> <out_assets_dir>
<dl_dir> is what fetch.py downloaded. Writes <out>/_files.json (each output
file's pack and path inside the pack) for update_sources.py; then run
textures.py, update_sources.py, gen_licenses.py and gen_manifest.py."""
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import glbtool  # noqa: E402

DL, OUT = sys.argv[1], sys.argv[2]
files = {}  # rel out path -> {"pack": id, "from": path in pack}


def pack_root(pack):
    x = os.path.join(DL, pack, "x")
    subs = os.listdir(x)
    # GitHub zips have one top-level dir.
    if len(subs) == 1 and os.path.isdir(os.path.join(x, subs[0])) and pack.startswith("KayKit"):
        return os.path.join(x, subs[0])
    return x


def record(rel, pack, src):
    root = pack_root(pack) if not pack.startswith("oga-") else os.path.join(DL, pack)
    files[rel] = {"pack": pack, "from": os.path.relpath(src, root)}


def out(rel):
    p = os.path.join(OUT, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    return p


MISSING = []


def copy(pack, src_rel, dst_rel):
    src = os.path.join(pack_root(pack), src_rel)
    if not os.path.exists(src):
        MISSING.append(src_rel)
        return
    shutil.copyfile(src, out(dst_rel))
    record(dst_rel, pack, src)


def glb(pack, src_rel, dst_rel, **kw):
    src = os.path.join(pack_root(pack), src_rel)
    if not os.path.exists(src):
        MISSING.append(src_rel)
        return
    glbtool.convert(src, out(dst_rel), **kw)
    record(dst_rel, pack, src)


def stems(s):
    return s.split()


def snake(name):
    """flower_purpleA -> flower_purple_a, block-grass -> block_grass."""
    out = []
    for i, ch in enumerate(name):
        if ch.isupper() and i and (name[i - 1].islower() or name[i - 1].isdigit()):
            out.append("_")
        out.append(ch)
    return "".join(out).lower().replace("-", "_").replace("__", "_")


# --- characters + shared animations (KayKit, one 41-bone humanoid rig) ------
ADV = "KayKit-Character-Pack-Adventures-1.0"
SKL = "KayKit-Character-Pack-Skeletons-1.0"
ADV_CH = "addons/kaykit_character_pack_adventures/Characters/gltf"
SKL_CH = "addons/kaykit_character_pack_skeletons/Characters/gltf"
HAND_GEAR = {
    "Knight": "1H_Sword_Offhand Badge_Shield Rectangle_Shield Round_Shield Spike_Shield 1H_Sword 2H_Sword",
    "Barbarian": "1H_Axe_Offhand Barbarian_Round_Shield 1H_Axe 2H_Axe Mug",
    "Mage": "Spellbook Spellbook_open 1H_Wand 2H_Staff",
    "Rogue": "Knife_Offhand 1H_Crossbow 2H_Crossbow Knife Throwable",
    "Rogue_Hooded": "Knife_Offhand 1H_Crossbow 2H_Crossbow Knife Throwable",
}
for name in ["Knight", "Barbarian", "Mage", "Rogue", "Rogue_Hooded"]:
    glb(ADV, f"{ADV_CH}/{name}.glb", f"characters/{name.lower()}.glb",
        keep_anims=None, drop_mesh_nodes=stems(HAND_GEAR[name]))
for name in ["Skeleton_Minion", "Skeleton_Warrior", "Skeleton_Mage", "Skeleton_Rogue"]:
    glb(SKL, f"{SKL_CH}/{name}.glb", f"characters/{name.lower()}.glb", keep_anims=None)

# Socket props cut out of the characters, so each keeps its exact offset from
# the bone it was modelled on (hand_r = handslot.r, hand_l = handslot.l,
# head = head, back = chest).
GEAR = [
    (ADV, "Knight", "1H_Sword", "props/weapons/sword.glb"),
    (ADV, "Knight", "2H_Sword", "props/weapons/sword_2h.glb"),
    (ADV, "Knight", "1H_Sword_Offhand", "props/weapons/sword_offhand.glb"),
    (ADV, "Barbarian", "1H_Axe", "props/weapons/axe.glb"),
    (ADV, "Barbarian", "2H_Axe", "props/weapons/axe_2h.glb"),
    (ADV, "Barbarian", "1H_Axe_Offhand", "props/weapons/axe_offhand.glb"),
    (ADV, "Barbarian", "Mug", "props/weapons/mug.glb"),
    (ADV, "Mage", "1H_Wand", "props/weapons/wand.glb"),
    (ADV, "Mage", "2H_Staff", "props/weapons/staff.glb"),
    (ADV, "Mage", "Spellbook", "props/weapons/spellbook_offhand.glb"),
    (ADV, "Mage", "Spellbook_open", "props/weapons/spellbook_open_offhand.glb"),
    (ADV, "Rogue", "1H_Crossbow", "props/weapons/crossbow.glb"),
    (ADV, "Rogue", "2H_Crossbow", "props/weapons/crossbow_2h.glb"),
    (ADV, "Rogue", "Knife", "props/weapons/knife.glb"),
    (ADV, "Rogue", "Knife_Offhand", "props/weapons/knife_offhand.glb"),
    (ADV, "Rogue", "Throwable", "props/weapons/bomb.glb"),
    (ADV, "Knight", "Round_Shield", "props/shields/round_offhand.glb"),
    (ADV, "Knight", "Rectangle_Shield", "props/shields/rectangle_offhand.glb"),
    (ADV, "Knight", "Spike_Shield", "props/shields/spike_offhand.glb"),
    (ADV, "Knight", "Badge_Shield", "props/shields/badge_offhand.glb"),
    (ADV, "Barbarian", "Barbarian_Round_Shield", "props/shields/barbarian_offhand.glb"),
    (ADV, "Knight", "Knight_Helmet", "props/hats/knight_helmet.glb"),
    (ADV, "Barbarian", "Barbarian_Hat", "props/hats/barbarian_hat.glb"),
    (ADV, "Mage", "Mage_Hat", "props/hats/mage_hat.glb"),
    (SKL, "Skeleton_Warrior", "Skeleton_Warrior_Helmet", "props/hats/skeleton_helmet.glb"),
    (SKL, "Skeleton_Mage", "Skeleton_Mage_Hat", "props/hats/skeleton_mage_hat.glb"),
    (SKL, "Skeleton_Rogue", "Skeleton_Rogue_Hood", "props/hats/skeleton_hood.glb"),
    (ADV, "Knight", "Knight_Cape", "props/capes/knight_cape.glb"),
    (ADV, "Barbarian", "Barbarian_Cape", "props/capes/barbarian_cape.glb"),
    (ADV, "Mage", "Mage_Cape", "props/capes/mage_cape.glb"),
    (ADV, "Rogue", "Rogue_Cape", "props/capes/rogue_cape.glb"),
]
for pack, ch, node, dst in GEAR:
    chdir = ADV_CH if pack == ADV else SKL_CH
    src = os.path.join(pack_root(pack), f"{chdir}/{ch}.glb")
    glbtool.extract_node(src, node, out(dst))
    record(dst, pack, src)

# Shared AnimationLibrary: spec name -> KayKit clip. Adventurers clips first;
# the few Skeletons-only clips are merged in by bone name (same rig).
ANIMS_ADV = {
    "Idle": "idle", "Walking_A": "walk", "Walking_Backwards": "walk_back",
    "Running_A": "run", "Running_Strafe_Left": "strafe_left",
    "Running_Strafe_Right": "strafe_right", "Jump_Full_Short": "jump",
    "Jump_Start": "jump_start", "Jump_Idle": "jump_air", "Jump_Land": "jump_land",
    "1H_Melee_Attack_Slice_Diagonal": "slash", "1H_Melee_Attack_Chop": "chop",
    "1H_Melee_Attack_Stab": "stab", "2H_Melee_Attack_Slice": "slash_2h",
    "2H_Melee_Attack_Spin": "spin", "Unarmed_Melee_Attack_Punch_A": "punch",
    "Unarmed_Melee_Attack_Punch_B": "punch_b", "Unarmed_Melee_Attack_Kick": "kick",
    "Blocking": "block", "Block_Hit": "block_hit", "1H_Ranged_Shoot": "shoot",
    "2H_Ranged_Shoot": "shoot_2h", "Spellcast_Shoot": "cast", "Throw": "throw",
    "Dodge_Forward": "dodge", "Dodge_Backward": "dodge_back",
    "Dodge_Left": "dodge_left", "Dodge_Right": "dodge_right", "Hit_A": "hit",
    "Hit_B": "hit_b", "Death_A": "die", "Death_B": "die_b", "Cheer": "dance",
    "Sit_Chair_Idle": "drive", "Sit_Floor_Idle": "sit", "PickUp": "pickup",
    "Interact": "interact", "Use_Item": "use_item",
}
ANIMS_SKL = {"Idle_Combat": "idle_combat", "Taunt": "taunt", "Spawn_Ground": "spawn"}
anim_src = os.path.join(pack_root(ADV), f"{ADV_CH}/Knight.glb")
skl_src = os.path.join(pack_root(SKL), f"{SKL_CH}/Skeleton_Minion.glb")
missing = glbtool.build_anim_library(anim_src, ANIMS_ADV, skl_src, ANIMS_SKL,
                                     out("animations/humanoid.glb"))
assert not missing, missing
files["animations/humanoid.glb"] = {"pack": ADV, "from": os.path.relpath(anim_src, pack_root(ADV)),
                                    "also": {"pack": SKL, "from": os.path.relpath(skl_src, pack_root(SKL))}}

# --- 3D environment kits ----------------------------------------------------
KENNEY_3D = {
    ("platformer-kit", "Models/GLB format", "env/platformer"): """
        block-grass block-grass-large block-grass-large-tall block-grass-low block-grass-corner block-grass-edge
        block-grass-large-slope block-snow block-snow-large block-moving platform platform-ramp
        coin-gold coin-silver star heart jewel key chest crate crate-strong barrel
        flag spring saw spike-block trap-spikes bomb lever conveyor-belt door-open ladder fence-straight sign pipe
        tree tree-pine tree-snow flowers grass mushrooms rocks""",
    ("nature-kit", "Models/GLTF format", "env/nature"): """
        ground_grass ground_pathStraight ground_pathCorner ground_pathCross ground_riverStraight
        platform_grass platform_stone cliff_block_rock cliff_blockSlope_rock cliff_top_rock
        tree_default tree_oak tree_pineDefaultA tree_pineRoundA tree_palm plant_bush plant_bushLarge grass grass_large
        flower_redA flower_yellowA mushroom_red rock_largeA rock_smallA log log_stack stump_round
        tent_detailedOpen campfire_stones bridge_wood fence_simple fence_gate sign cactus_tall""",
    ("mini-arena", "Models/GLB format", "env/arena"): """
        banner block border-corner border-straight bricks column column-damaged floor floor-detail
        stairs stairs-corner stairs-corner-inner statue tree trophy wall wall-corner wall-gate weapon-rack weapon-spear weapon-sword""",
    ("space-kit", "Models/GLTF format", "env/space"): """
        terrain terrain_ramp terrain_side terrain_roadStraight terrain_roadCorner
        platform_large platform_center platform_corner
        craft_speederA craft_racer craft_cargoA craft_miner rover alien astronautA astronautB
        rocket_baseA rocket_fuelA rocket_topA hangar_roundA
        crater craterLarge meteor rock rock_crystals satelliteDish turret_single turret_double barrels weapon_gun weapon_rifle""",
    ("tower-defense-kit", "Models/GLB format", "env/towers"): """
        tile tile-straight tile-corner-round tile-crossing tile-spawn tile-river-straight tile-river-bridge
        tile-tree tile-rock tile-crystal detail-tree detail-rocks
        tower-round-base tower-round-bottom-a tower-round-middle-a tower-round-top-a tower-round-roof-a
        tower-square-bottom-a tower-square-middle-a tower-square-roof-a
        weapon-ballista weapon-cannon weapon-catapult weapon-turret weapon-ammo-cannonball
        enemy-ufo-a enemy-ufo-b enemy-ufo-beam""",
    ("car-kit", "Models/GLB format", "vehicles"): """
        race race-future sedan sedan-sports hatchback-sports police taxi suv van truck
        firetruck ambulance garbage-truck tractor
        kart-oobi kart-oodi kart-ooli kart-oopi kart-oozi
        cone box wheel-default debris-tire""",
    ("blaster-kit", "Models/GLB format", "props/blasters"): """
        blaster-a blaster-b blaster-c blaster-d grenade-a target-large crate-medium bullet-foam""",
}
for (pack, sub, dst), names in KENNEY_3D.items():
    for n in stems(names):
        glb(pack, f"{sub}/{n}.glb", f"{dst}/{snake(n)}.glb")

DUNGEON = ("KayKit-Dungeon-Remastered-1.0", "addons/kaykit_dungeon_remastered/Assets/gltf")
for n in stems("""
        floor_tile_large floor_tile_small floor_tile_big_grate floor_tile_big_spikes floor_wood_large
        wall wall_corner wall_doorway wall_arched wall_window_open wall_broken
        pillar column stairs stairs_wide barrier rubble_large
        barrel_large barrel_small box_large box_small crates_stacked keg chest chest_gold
        coin coin_stack_large key torch_lit torch_mounted
        banner_red banner_blue banner_green banner_yellow table_medium table_long chair sword_shield"""):
    p = os.path.join(pack_root(DUNGEON[0]), DUNGEON[1])
    src = f"{n}.gltf.glb" if os.path.exists(os.path.join(p, f"{n}.gltf.glb")) else f"{n}.glb"
    glb(DUNGEON[0], f"{DUNGEON[1]}/{src}", f"env/dungeon/{snake(n)}.glb")

PROTO = ("KayKit-Prototype-Bits-1.0", "addons/kaykit_prototype_bits/Assets/gltf")
for n in stems("""
        Floor Floor_Prototype Wall Wall_Half Wall_Doorway Wall_Target Pillar_A
        Primitive_Cube Primitive_Slope Primitive_Stairs Primitive_Wall
        Cube_Prototype_Large_A Box_A Barrel_A Coin_A Dummy_Base target target_small target_stand_A"""):
    glb(PROTO[0], f"{PROTO[1]}/{n}.gltf", f"env/prototype/{snake(n)}.glb")

# --- 2D sprites, tilesets, UI, particles -------------------------------------
NPP = "new-platformer-pack"
for color in "beige green pink purple yellow".split():
    for pose in "idle walk_a walk_b jump hit duck front climb_a climb_b".split():
        copy(NPP, f"Sprites/Characters/Default/character_{color}_{pose}.png",
             f"sprites/platformer/characters/{color}_{pose}.png")
for n in stems("""slime_normal_walk_a slime_normal_walk_b slime_normal_flat slime_spike_walk_a slime_spike_walk_b
        bee_a bee_b fly_a fly_b frog_idle frog_jump ladybug_walk_a ladybug_walk_b
        snail_walk_a snail_walk_b fish_blue_swim_a fish_blue_swim_b saw_a saw_b"""):
    copy(NPP, f"Sprites/Enemies/Default/{n}.png", f"sprites/platformer/enemies/{n}.png")
for n in stems("""terrain_grass_block terrain_grass_block_top terrain_grass_block_center
        terrain_grass_horizontal_left terrain_grass_horizontal_middle terrain_grass_horizontal_right terrain_grass_cloud
        terrain_dirt_block terrain_stone_block terrain_snow_block
        block_coin block_empty block_exclamation block_planks bricks_brown bridge_logs
        spikes spring spring_out lava lava_top water water_top ladder_middle ladder_top
        coin_gold coin_silver gem_blue gem_green gem_red gem_yellow heart star key_yellow lock_yellow
        flag_red_a flag_red_b flag_blue_a flag_blue_b bomb fireball door_closed door_closed_top sign_exit
        switch_red switch_red_pressed bush grass rock saw torch_on_a torch_on_b
        hud_heart hud_heart_empty hud_coin"""):
    copy(NPP, f"Sprites/Tiles/Default/{n}.png", f"sprites/platformer/tiles/{n}.png")
for n in stems("""background_clouds background_color_hills background_color_trees background_color_desert
        background_solid_sky"""):
    copy(NPP, f"Sprites/Backgrounds/Default/{n}.png", f"sprites/platformer/backgrounds/{n}.png")

TDS = "top-down-shooter"
for folder, prefix, out_name in [("Man Blue", "manBlue", "man_blue"), ("Woman Green", "womanGreen", "woman_green"),
                                 ("Robot 1", "robot1", "robot"), ("Soldier 1", "soldier1", "soldier"),
                                 ("Zombie 1", "zoimbie1", "zombie"), ("Survivor 1", "survivor1", "survivor")]:
    for pose in "stand hold gun machine reload".split():
        copy(TDS, f"PNG/{folder}/{prefix}_{pose}.png", f"sprites/topdown/{out_name}_{pose}.png")

copy("pixel-platformer", "Tilemap/tilemap_packed.png", "tilesets/pixel_platformer_tiles.png")
copy("pixel-platformer", "Tilemap/tilemap-characters_packed.png", "tilesets/pixel_platformer_characters.png")
copy("pixel-platformer", "Tilemap/tilemap-backgrounds_packed.png", "tilesets/pixel_platformer_backgrounds.png")
copy("tiny-dungeon", "Tilemap/tilemap_packed.png", "tilesets/tiny_dungeon.png")
copy("tiny-town", "Tilemap/tilemap_packed.png", "tilesets/tiny_town.png")
copy(TDS, "Tilesheet/tilesheet_complete.png", "tilesets/topdown_tiles.png")

for color in "blue red green yellow grey".split():
    for n in stems("button_rectangle_depth_flat button_rectangle_flat button_round_depth_flat button_square_depth_flat"):
        copy("ui-pack", f"PNG/{color.capitalize()}/Default/{n}.png", f"ui/{color}_{n.replace('button_', 'button_').replace('_depth_flat', '').replace('_flat', '_pressed')}.png")
for n in stems("""check_square_color check_square_color_checkmark slide_horizontal_color slide_horizontal_grey slide_hangle
        arrow_basic_e arrow_basic_w star star_outline icon_checkmark icon_cross"""):
    copy("ui-pack", f"PNG/Blue/Default/{n}.png", f"ui/{n}.png")
for n in stems("divider icon_play_light icon_repeat_light"):
    copy("ui-pack", f"PNG/Extra/Default/{n}.png", f"ui/{n}.png")
for n in stems("""xbox_button_color_a xbox_button_color_b xbox_button_color_x xbox_button_color_y xbox_button_start xbox_button_menu
        xbox_dpad xbox_dpad_up xbox_dpad_down xbox_dpad_left xbox_dpad_right xbox_stick_l xbox_stick_r xbox_lb xbox_rb xbox_lt xbox_rt"""):
    copy("input-prompts", f"Xbox Series/Default/{n}.png", f"ui/prompts/{n.replace('xbox_', '').replace('button_color_', 'button_')}.png")

for n in stems("""circle_05 dirt_01 fire_01 flame_01 flare_01 light_01 magic_01 magic_03 muzzle_01 scorch_01 slash_01
        smoke_01 smoke_04 spark_01 spark_04 star_01 star_06 symbol_01 trace_01 twirl_01 window_01"""):
    copy("particle-pack", f"PNG (Transparent)/{n}.png", f"particles/{n}.png")

# --- fonts -------------------------------------------------------------------
for src, dst in [("Kenney Future.ttf", "future"), ("Kenney Future Narrow.ttf", "future_narrow"),
                 ("Kenney Pixel.ttf", "pixel"), ("Kenney Mini.ttf", "mini"), ("Kenney Blocks.ttf", "blocks"),
                 ("Kenney High.ttf", "high"), ("Kenney Rocket.ttf", "rocket")]:
    copy("kenney-fonts", f"Fonts/{src}", f"fonts/{dst}.ttf")

# --- audio -------------------------------------------------------------------
SFX = [
    ("interface-sounds", "Audio/click_001.ogg", "sfx/ui/click"),
    ("interface-sounds", "Audio/select_001.ogg", "sfx/ui/select"),
    ("interface-sounds", "Audio/confirmation_001.ogg", "sfx/ui/confirm"),
    ("interface-sounds", "Audio/back_001.ogg", "sfx/ui/back"),
    ("interface-sounds", "Audio/error_001.ogg", "sfx/ui/error"),
    ("interface-sounds", "Audio/toggle_001.ogg", "sfx/ui/toggle"),
    ("interface-sounds", "Audio/open_001.ogg", "sfx/ui/open"),
    ("interface-sounds", "Audio/close_001.ogg", "sfx/ui/close"),
    ("interface-sounds", "Audio/tick_001.ogg", "sfx/ui/tick"),
    ("interface-sounds", "Audio/drop_001.ogg", "sfx/ui/drop"),
    ("impact-sounds", "Audio/impactPunch_medium_000.ogg", "sfx/impact/punch"),
    ("impact-sounds", "Audio/impactPunch_heavy_000.ogg", "sfx/impact/punch_heavy"),
    ("impact-sounds", "Audio/impactMetal_medium_000.ogg", "sfx/impact/metal"),
    ("impact-sounds", "Audio/impactWood_medium_000.ogg", "sfx/impact/wood"),
    ("impact-sounds", "Audio/impactSoft_medium_000.ogg", "sfx/impact/soft"),
    ("impact-sounds", "Audio/impactGlass_medium_000.ogg", "sfx/impact/glass"),
    ("impact-sounds", "Audio/impactPlate_medium_000.ogg", "sfx/impact/plate"),
    ("impact-sounds", "Audio/impactBell_heavy_000.ogg", "sfx/impact/bell"),
    ("impact-sounds", "Audio/impactGeneric_light_000.ogg", "sfx/impact/tap"),
    ("impact-sounds", "Audio/footstep_grass_000.ogg", "sfx/impact/step_grass"),
    ("impact-sounds", "Audio/footstep_concrete_000.ogg", "sfx/impact/step"),
    ("digital-audio", "Audio/phaseJump1.ogg", "sfx/game/jump"),
    ("digital-audio", "Audio/phaseJump3.ogg", "sfx/game/jump_b"),
    ("digital-audio", "Audio/pepSound1.ogg", "sfx/game/pickup"),
    ("digital-audio", "Audio/powerUp1.ogg", "sfx/game/powerup"),
    ("digital-audio", "Audio/powerUp7.ogg", "sfx/game/powerup_b"),
    ("digital-audio", "Audio/highUp.ogg", "sfx/game/rise"),
    ("digital-audio", "Audio/lowDown.ogg", "sfx/game/fall"),
    ("digital-audio", "Audio/laser1.ogg", "sfx/game/laser"),
    ("digital-audio", "Audio/zap1.ogg", "sfx/game/zap"),
    ("digital-audio", "Audio/threeTone1.ogg", "sfx/game/score"),
    ("digital-audio", "Audio/twoTone1.ogg", "sfx/game/blip"),
    ("digital-audio", "Audio/spaceTrash1.ogg", "sfx/game/crash"),
    ("rpg-audio", "Audio/handleCoins.ogg", "sfx/game/coin"),
    ("rpg-audio", "Audio/knifeSlice.ogg", "sfx/game/slash"),
    ("rpg-audio", "Audio/drawKnife1.ogg", "sfx/game/draw_blade"),
    ("rpg-audio", "Audio/doorOpen_1.ogg", "sfx/game/door"),
    ("sci-fi-sounds", "Audio/explosionCrunch_000.ogg", "sfx/game/explosion"),
    ("sci-fi-sounds", "Audio/lowFrequency_explosion_000.ogg", "sfx/game/explosion_big"),
    ("sci-fi-sounds", "Audio/laserRetro_000.ogg", "sfx/game/shoot"),
    ("sci-fi-sounds", "Audio/forceField_000.ogg", "sfx/game/shield"),
    ("sci-fi-sounds", "Audio/thrusterFire_000.ogg", "sfx/game/thruster"),
    ("sci-fi-sounds", "Audio/engineCircular_000.ogg", "sfx/game/engine_loop"),
]
for pack, src, dst in SFX:
    copy(pack, src, dst + ".ogg")
for n in stems("ready set go round final_round game_over you_win you_lose its_a_tie time_over hurry_up congratulations new_highscore power_up level_up 1 2 3"):
    copy("voiceover-pack", f"Female/{n}.ogg", f"sfx/voice/{n}.ogg")
for folder, prefix, out_prefix, idx in [("8-Bit jingles", "NES", "nes", "00 01 03 05 09"),
                                        ("Pizzicato jingles", "PIZZI", "pizzi", "00 02 05"),
                                        ("Sax jingles", "SAX", "sax", "00 04"),
                                        ("Hit jingles", "HIT", "hit", "00 03")]:
    for i in idx.split():
        copy("music-jingles", f"Audio/{folder}/jingles_{prefix}{i}.ogg", f"music/jingles/{out_prefix}_{i}.ogg")

for key in "party gameover battle fight menu action adventure arcade".split():
    src = os.path.join(DL, f"oga-{key}", "file.ogg")
    shutil.copyfile(src, out(f"music/{key}.ogg"))
    files[f"music/{key}.ogg"] = {"pack": f"oga-{key}", "from": "file.ogg"}

# --- sources.json --------------------------------------------------------------
with open(os.path.join(OUT, "_files.json"), "w") as f:
    json.dump(files, f, indent=1, sort_keys=True)
print("files:", len(files))
print("MISSING:", MISSING)
