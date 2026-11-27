"""Builds console/toybox/assets from the downloaded packs.

Usage: python3 -I build.py <dl_dir> <out_assets_dir> <godot> <work_dir>
<dl_dir> is what fetch.py downloaded. Writes <out>/_files.json (each output
file's pack and path inside the pack) for update_sources.py; then run
textures.py, update_sources.py, gen_licenses.py and gen_manifest.py. Godot
(the editor, headless) converts the FBX creatures (fbx2glb.py) and the skies
and materials (images.py); ffmpeg re-encodes music and sounds (audio.py).
Shaders are written in this repo (tools/shaders/) and copied."""
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import glbtool  # noqa: E402

import audio  # noqa: E402
import fbx2glb  # noqa: E402
import images  # noqa: E402
import retarget  # noqa: E402

DL, OUT = sys.argv[1], sys.argv[2]
GODOT = sys.argv[3] if len(sys.argv) > 3 else os.path.expanduser("~/.local/bin/godot-4.7.2")
WORK = sys.argv[4] if len(sys.argv) > 4 else os.path.join(OUT + ".work")
os.makedirs(WORK, exist_ok=True)
files = {}  # rel out path -> {"pack": id, "from": path in pack}


def pack_root(pack):
    x = os.path.join(DL, pack, "x")
    if not os.path.isdir(x):
        return os.path.join(DL, pack)  # single files, not an archive
    subs = os.listdir(x)
    # GitHub zips have one top-level dir.
    if len(subs) == 1 and os.path.isdir(os.path.join(x, subs[0])) and pack.startswith("KayKit"):
        return os.path.join(x, subs[0])
    return x


def record(rel, pack, src):
    root = pack_root(pack)
    if not os.path.realpath(src).startswith(os.path.realpath(root) + os.sep):
        root = os.path.join(DL, pack)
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
# the Skeletons-only clips and the KayKit Character Animations 1.1 clips
# (Rig_Medium: the same 23 deform bones and rest pose as this rig, checked
# by retarget_check below) are merged in by bone name; dance, swim, drive,
# climb and a few more are retargeted from Quaternius's Universal Animation
# Library (retarget.py). Only the 23 bones the skins use are keyed: the 1.0
# rig's IK/control bones deform nothing, and the 2.0 characters (ranger)
# don't have them.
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
    "Hit_B": "hit_b", "Death_A": "die", "Death_B": "die_b", "Cheer": "cheer",
    "Sit_Chair_Idle": "sit_chair", "Sit_Floor_Idle": "sit", "PickUp": "pickup",
    "Interact": "interact", "Use_Item": "use_item",
}
ANIMS_SKL = {"Idle_Combat": "idle_combat", "Taunt": "taunt", "Spawn_Ground": "spawn"}
KKA = "kaykit-character-animations"
KKA_DIR = "KayKit_Character_Animations_1.1/Animations/gltf/Rig_Medium"
ANIMS_KKA = {
    "MovementAdvanced": {"Crouching": "crouch", "Sneaking": "sneak", "Crawling": "crawl"},
    "MovementBasic": {"Jump_Full_Long": "jump_long"},
    "CombatMelee": {"Melee_1H_Attack_Jump_Chop": "jump_attack", "Melee_1H_Attack_Slice_Horizontal": "slash_b",
                    "Melee_Block_Attack": "shield_bash"},
    "CombatRanged": {"Ranged_2H_Aiming": "aim", "Ranged_2H_Reload": "reload", "Ranged_Bow_Draw": "bow_draw",
                     "Ranged_Bow_Release": "bow_release", "Ranged_Bow_Aiming_Idle": "bow_aim",
                     "Ranged_Magic_Summon": "summon", "Ranged_Magic_Spellcasting": "cast_loop"},
    "Simulation": {"Waving": "wave", "Sit_Floor_Down": "sit_down", "Sit_Floor_StandUp": "stand_up",
                   "Lie_Down": "lie_down", "Lie_Idle": "lie", "Push_Ups": "push_ups"},
    "Tools": {"Digging": "dig", "Hammering": "hammer", "Chopping": "chop_wood", "Pickaxing": "pickaxe",
              "Fishing_Idle": "fish", "Fishing_Cast": "fish_cast", "Working_A": "work"},
    "Special": {"Skeletons_Awaken_Floor": "rise"},
}
UAL1 = ("quaternius-ual-1", "Universal Animation Library[Standard]/Unreal-Godot/UAL1_Standard.glb")
UAL2 = ("quaternius-ual-2", "Universal Animation Library 2[Standard]/Unreal-Godot/UAL2_Standard.glb")
ANIMS_UAL = {
    UAL1: {"Dance_Loop": "dance", "Swim_Fwd_Loop": "swim", "Swim_Idle_Loop": "swim_idle", "Driving_Loop": "drive",
           "Idle_Talking_Loop": "talk", "Push_Loop": "push", "Roll": "roll", "Sprint_Loop": "sprint"},
    UAL2: {"ClimbUp_1m": "climb", "Walk_Carry_Loop": "carry", "Zombie_Walk_Fwd_Loop": "zombie_walk",
           "Slide_Loop": "slide", "Idle_FoldArms_Loop": "fold_arms", "Yes": "yes", "Idle_No_Loop": "no"},
}
RIG_BONES = ("root hips spine chest head upperarm.l lowerarm.l wrist.l hand.l handslot.l "
             "upperarm.r lowerarm.r wrist.r hand.r handslot.r upperleg.l lowerleg.l foot.l toes.l "
             "upperleg.r lowerleg.r foot.r toes.r").split()
# A retargeted clip is refused if a limb ends up pointing further than this
# from the source's (beyond their rest-pose difference), in degrees.
RETARGET_MAX_DEG, RETARGET_MEAN_DEG = 20.0, 3.0
anim_src = os.path.join(pack_root(ADV), f"{ADV_CH}/Knight.glb")
skl_src = os.path.join(pack_root(SKL), f"{SKL_CH}/Skeleton_Minion.glb")
extras = [(skl_src, ANIMS_SKL)]
for group, clips in ANIMS_KKA.items():
    extras.append((os.path.join(pack_root(KKA), f"{KKA_DIR}/Rig_Medium_{group}.glb"), clips))
# The 1.1 clips are moved over unchanged: check that their rig matches ours.
_ours, _theirs = retarget.Rig(anim_src), retarget.Rig(extras[1][0])
for bone in RIG_BONES:
    a, b = _ours.rest[_ours.index[bone]], _theirs.rest[_theirs.index[bone]]
    same_rot = abs(sum(x * y for x, y in zip(a.r, b.r))) > 0.9999  # q and -q are one rotation
    assert same_rot and max(abs(x - y) for x, y in zip(a.t, b.t)) < 1e-3, ("rest pose differs", bone)
retargeted, RETARGET_REPORT = [], {}
for (pack, rel), clips in ANIMS_UAL.items():
    src_rig = retarget.Rig(os.path.join(pack_root(pack), rel))
    for src_name, new in clips.items():
        times, chans, rep = retarget.retarget(src_rig, _ours, src_name, keyed=RIG_BONES)
        assert rep["max_deg"] <= RETARGET_MAX_DEG and rep["mean_deg"] <= RETARGET_MEAN_DEG, (new, rep)
        RETARGET_REPORT[new] = rep
        retargeted.append((new, times, chans))
missing = glbtool.build_anim_library(anim_src, ANIMS_ADV, extras, out("animations/humanoid.glb"),
                                     keep_nodes=RIG_BONES, retargeted=retargeted)
assert not missing, missing
files["animations/humanoid.glb"] = {
    "pack": ADV, "from": os.path.relpath(anim_src, pack_root(ADV)),
    "also": {"pack": SKL, "from": os.path.relpath(skl_src, pack_root(SKL))},
    "more": [{"pack": KKA, "from": f"{KKA_DIR}/Rig_Medium_{g}.glb"} for g in ANIMS_KKA]
    + [{"pack": p, "from": r} for p, r in ANIMS_UAL]}
print("retargeted:", {k: (round(v["mean_deg"], 2), round(v["max_deg"], 2)) for k, v in RETARGET_REPORT.items()})

# KayKit Adventurers 2.0 adds the ranger (the 23-bone rig, same rest pose)
# and a bow and arrows for the hand sockets.
ADV2 = "kaykit-adventurers-2"
ADV2_DIR = "KayKit_Adventurers_2.0_FREE"
# Its armature node is Rig_Medium; the clips' tracks name Rig/Skeleton3D.
glb(ADV2, f"{ADV2_DIR}/Characters/gltf/Ranger.glb", "characters/ranger.glb", keep_anims=None,
    rename={"Rig_Medium": "Rig"})
for src, dst in [("bow_withString", "bow_offhand"), ("arrow_bow", "arrow"), ("arrow_bow_bundle", "arrow_bundle"),
                 ("dagger", "dagger"), ("smokebomb", "smokebomb")]:
    glb(ADV2, f"{ADV2_DIR}/Assets/gltf/{src}.gltf", f"props/weapons/{dst}.glb")
glb(ADV2, f"{ADV2_DIR}/Assets/gltf/quiver.gltf", "props/capes/quiver.glb")

# Kenney Mini Characters: a second, casual rig family (7 bones, 2.0 m
# chibis): the characters without clips, and one shared clip set.
MINI = "mini-characters"
MINI_DIR = "Models/GLB format"
MINI_CHARS = stems("""female-a female-b female-c female-d male-a male-b male-c male-d
        knight robot zombie alien soldier worker raider""")
for n in MINI_CHARS:
    # One root node name for the family, so the shared clips' tracks resolve.
    glb(MINI, f"{MINI_DIR}/character-{n}.glb", f"characters/mini_{snake(n)}.glb", keep_anims=None,
        rename={f"character-{n}": "character"})
ANIMS_MINI = {"idle": "idle", "walk": "walk", "sprint": "run", "jump": "jump", "fall": "jump_air",
              "crouch": "crouch", "sit": "sit", "drive": "drive", "die": "die", "pick-up": "pickup",
              "emote-yes": "yes", "emote-no": "no", "holding-right": "hold", "holding-both": "hold_2h",
              "holding-right-shoot": "shoot", "holding-both-shoot": "shoot_2h", "attack-melee-right": "slash",
              "attack-melee-left": "punch", "attack-kick-right": "kick", "interact-right": "interact",
              "wheelchair-sit": "wheelchair", "wheelchair-move-forward": "wheelchair_move"}
mini_src = os.path.join(pack_root(MINI), f"{MINI_DIR}/character-male-a.glb")
assert not glbtool.build_anim_library(mini_src, ANIMS_MINI, [], out("animations/mini.glb"),
                                     rename={"character-male-a": "character"})
record("animations/mini.glb", MINI, mini_src)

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

# --- more 3D kits (party games) ----------------------------------------------
KENNEY_3D_MORE = {
    ("food-kit", "Models/GLB format", "env/food"): """
        apple banana burger cake-birthday carrot cheese cherries cookie croissant cupcake donut-sprinkles egg
        fries hot-dog ice-cream pizza sandwich soda-can strawberry taco watermelon pie plate-dinner""",
    ("minigolf-kit", "Models/GLB format", "env/minigolf"): """
        ball-red ball-blue ball-green club-red flag-red start end hole-round straight corner round-corner-a
        inner-corner side open gap ramp ramp-low hill-round bump split-t obstacle-block obstacle-triangle
        windmill castle tunnel-narrow""",
    ("racing-kit", "Models/GLTF format", "env/racing"): """
        roadStraight roadStraightLong roadCornerLarge roadCornerSmall roadCurved roadStart roadStartPositions
        roadRamp roadSplit roadEnd roadStraightArrow barrierRed barrierWhite fenceStraight flagCheckers
        grandStand overhead pylon pitsGarage raceCarRed raceCarGreen lightPostModern tent treeLarge""",
    ("furniture-kit", "Models/GLTF format", "env/furniture"): """
        chair table tableRound bedSingle loungeSofa loungeChair bookcaseOpen desk computerScreen
        televisionModern lampRoundFloor kitchenFridge kitchenStove kitchenCabinet pottedPlant rugRound
        toilet bathtub cardboardBoxClosed stoolBar""",
    ("city-kit-roads", "Models/GLB format", "env/city"): """
        road-straight road-bend road-crossroad road-intersection road-end road-roundabout road-curve
        road-crossing road-straight-barrier road-bridge bridge-pillar tile-low construction-cone
        construction-barrier traffic-light light-square road-sign-stop dumpster""",
    ("pirate-kit", "Models/GLB format", "env/pirate"): """
        ship-pirate-small ship-pirate-large ship-wreck boat-row-small cannon cannon-ball barrel chest crate
        flag-pirate palm-straight rocks-sand-a patch-sand structure-platform-dock tower-complete-small
        bottle mast tool-shovel""",
    ("castle-kit", "Models/GLB format", "env/castle"): """
        tower-square tower-hexagon-base tower-hexagon-mid tower-hexagon-roof wall wall-corner wall-doorway
        gate door bridge-draw flag flag-banner-long siege-catapult siege-ballista siege-trebuchet
        tree-large rocks-small stairs-stone ground""",
    ("holiday-kit", "Models/GLB format", "env/holiday"): """
        tree-decorated present-a-cube present-b-round snowman snowman-hat candy-cane-red gingerbread-man
        reindeer sled lantern lights-colored train-locomotive train-wagon trainset-rail-straight
        wreath-decorated snowflake-a""",
    ("graveyard-kit", "Models/GLB format", "env/graveyard"): """
        gravestone-round gravestone-cross gravestone-bevel coffin crypt fence iron-fence iron-fence-border-gate
        pumpkin-carved lantern-candle lightpost-single candle-multiple pine-crooked bench-damaged
        altar-stone shovel""",
    ("watercraft-kit", "Models/GLB format", "vehicles/boats"): """
        boat-speed-a boat-speed-b boat-sail-a boat-row-small boat-fishing-small boat-tug-a ship-small
        ship-large buoy buoy-flag gate-finish ramp""",
}
for (pack, sub, dst), names in KENNEY_3D_MORE.items():
    for n in stems(names):
        glb(pack, f"{sub}/{n}.glb", f"{dst}/{snake(n)}.glb")

BOARD = ("kaykit-board-game-bits", "KayKit_BoardGameBits_1.0_FREE/Assets/gltf")
for src, dst in [("D4_red", "d4"), ("D6_A", "d6"), ("D6_B_red", "d6_red"), ("D8_blue", "d8"), ("D20_green", "d20"),
                 ("pawn_A_red", "pawn_red"), ("pawn_A_blue", "pawn_blue"), ("pawn_A_green", "pawn_green"),
                 ("pawn_A_yellow", "pawn_yellow"), ("meeple_red", "meeple_red"), ("meeple_blue", "meeple_blue"),
                 ("meeple_green", "meeple_green"), ("meeple_yellow", "meeple_yellow"), ("coin_gold", "coin_gold"),
                 ("coin_silver", "coin_silver"), ("coin_copper", "coin_copper"), ("hourglass", "hourglass"),
                 ("flag_A_red", "flag_red"), ("token_red", "token_red"), ("cube_gold", "cube_gold"),
                 ("domino_tile_6-6", "domino_6_6"), ("domino_tile_3-5", "domino_3_5"), ("playerstand", "player_stand"),
                 ("building_red", "house_red"), ("container_A", "box")]:
    glb(BOARD[0], f"{BOARD[1]}/{src}.gltf", f"props/board/{dst}.glb")

# --- creatures: animated animals, monsters and robots, each with its own clips --
CREATURE_ANIMS_PETS = {"idle": "idle", "walk": "walk", "run": "run", "eat": "eat", "dance": "dance",
                       "gesture-positive": "yes", "gesture-negative": "no"}
for n in stems("cat dog bunny chick cow pig penguin fox lion panda elephant monkey"):
    glb("cube-pets", f"Models/GLB format/animal-{n}.glb", f"creatures/{n}.glb", keep_anims=CREATURE_ANIMS_PETS)
CREATURE_ANIMS_GRAVE = {"idle": "idle", "walk": "walk", "sprint": "run", "jump": "jump", "die": "die",
                        "attack-melee-right": "attack", "emote-yes": "yes", "emote-no": "no"}
for n in stems("ghost zombie vampire"):
    glb("graveyard-kit", f"Models/GLB format/character-{n}.glb", f"creatures/{n}.glb", keep_anims=CREATURE_ANIMS_GRAVE)

# Quaternius's older animated packs ship only FBX: Godot converts them
# (fbx2glb.py), sized to a height in m, then their clips get Couchmix names.
QUAT = [  # pack, path in the pack, creature, height (m)
    ("quaternius-monsters", "FBX/Slime.fbx", "slime", 0.8),
    ("quaternius-monsters", "FBX/Bat.fbx", "bat", 1.0),
    ("quaternius-monsters", "FBX/Dragon.fbx", "dragon", 2.5),
    ("quaternius-robot", "FBX/Robot.fbx", "robot", 1.8),
    ("quaternius-easy-enemies", "Easy Animated Enemy Pack - Jan 2019/FBX/Frog.fbx", "frog", 0.6),
    ("quaternius-easy-enemies", "Easy Animated Enemy Pack - Jan 2019/FBX/Rat.fbx", "rat", 0.6),
    ("quaternius-easy-enemies", "Easy Animated Enemy Pack - Jan 2019/FBX/Spider.fbx", "spider", 1.0),
    ("quaternius-easy-enemies", "Easy Animated Enemy Pack - Jan 2019/FBX/Wasp.fbx", "wasp", 1.0),
    ("quaternius-easy-enemies", "Easy Animated Enemy Pack - Jan 2019/FBX/Snake.fbx", "snake", 0.8),
    ("quaternius-dinosaurs", "Dinosaur Animated Pack - Dec 2018/FBX/Trex.fbx", "trex", 4.0),
    ("quaternius-dinosaurs", "Dinosaur Animated Pack - Dec 2018/FBX/Triceratops.fbx", "triceratops", 2.5),
    ("quaternius-dinosaurs", "Dinosaur Animated Pack - Dec 2018/FBX/Velociraptor.fbx", "velociraptor", 1.6),
]
CLIP_WORDS = {"death": "die", "flying": "fly", "running": "run", "attack2": "attack_b", "walkslow": "walk_slow",
              "thumbsup": "thumbs_up", "wave": "wave", "sitting": "sit", "standing": "stand_up", "walking": "walk"}


def creature_clip(raw, creature):
    """'Armature|Frog_Attack' -> 'attack', 'RobotArmature|Robot_ThumbsUp' -> 'thumbs_up'."""
    name = raw.split("|")[-1]
    parts = name.split("_", 1)
    if len(parts) == 2 and parts[0].lower() in (creature.lower(), creature.lower().replace("trex", "trex")):
        name = parts[1]
    key = name.replace("_", "").lower()
    return CLIP_WORDS.get(key, snake(name))


jobs = [(os.path.join(pack_root(p), rel), os.path.join(WORK, "fbx", f"{c}.glb"), h) for p, rel, c, h in QUAT]
fbx2glb.convert(GODOT, WORK, jobs)
for (pack, rel, c, h), (src, tmp, _) in zip(QUAT, jobs):
    j, _ = glbtool.load(tmp)
    names = [a["name"] for a in j.get("animations", [])]
    keep = {n: creature_clip(n, c) for n in names}
    assert len(set(keep.values())) == len(keep), (c, keep)
    glbtool.convert(tmp, out(f"creatures/{c}.glb"), keep_anims=keep)
    record(f"creatures/{c}.glb", pack, src)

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

# --- more 2D: animals, emotes, sports, top-down racing, space shooter, cards --
for n in stems("bear chick cow dog duck elephant frog giraffe monkey panda penguin pig rabbit snake whale zebra"):
    copy("animal-pack-remastered", f"PNG/Round/{n}.png", f"sprites/animals/{n}.png")
for n in stems("""alert anger cash cloud cross dots3 drop exclamation faceAngry faceHappy faceSad heart heartBroken
        hearts idea laugh music question sleeps star stars swirl"""):
    copy("emotes-pack", f"PNG/Vector/Style 1/emote_{n}.png", f"sprites/emotes/{snake(n)}.png")
for n in stems("""ball_soccer1 ball_basket1 ball_football ball_tennis1 ball_volley1 ball_golf ball_puck ball_bowling1
        flag_checkered boxing_glove golf_club racket_metal bat_wood"""):
    copy("sports-pack", f"PNG/Equipment/{n}.png", f"sprites/sports/{n.replace('1', '')}.png")
for team, color in [("Blue", "blue"), ("Red", "red"), ("Green", "green"), ("White", "white")]:
    copy("sports-pack", f"PNG/{team}/character{team} (1).png", f"sprites/sports/player_{color}.png")
for c in "black blue green red yellow".split():
    copy("racing-pack", f"PNG/Cars/car_{c}_1.png", f"sprites/racing/car_{c}.png")
    copy("racing-pack", f"PNG/Motorcycles/motorcycle_{c}.png", f"sprites/racing/motorcycle_{c}.png")
for n in stems("""barrel_red barrier_red barrier_white cone_straight oil rock1 tires_red tires_white tree_large
        tree_small tribune_full skidmark_short_1 arrow_white lights"""):
    copy("racing-pack", f"PNG/Objects/{n}.png", f"sprites/racing/{n.replace('_1', '').replace('1', '')}.png")
for i, n in [(1, "straight"), (2, "corner"), (3, "corner_b"), (5, "cross"), (13, "t_junction"),
             (21, "straight_b"), (39, "start"), (43, "finish"), (85, "grass_edge"), (89, "plain")]:
    copy("racing-pack", f"PNG/Tiles/Asphalt road/road_asphalt{i:02d}.png", f"sprites/racing/road_{n}.png")
copy("racing-pack", "PNG/Tiles/Grass/land_grass04.png", "sprites/racing/grass.png")
SPACE = "space-shooter-remastered"
for n in stems("playerShip1_blue playerShip1_red playerShip2_green playerShip3_orange ufoRed ufoYellow"):
    copy(SPACE, f"PNG/{n}.png", f"sprites/space/{snake(n)}.png")
for n in stems("enemyBlack1 enemyBlue2 enemyGreen3 enemyRed4"):
    copy(SPACE, f"PNG/Enemies/{n}.png", f"sprites/space/{snake(n)}.png")
for n in stems("laserBlue01 laserRed01 laserGreen10 laserBlue08"):
    copy(SPACE, f"PNG/Lasers/{n}.png", f"sprites/space/{snake(n)}.png")
for n in stems("meteorBrown_big1 meteorBrown_med1 meteorBrown_small1 meteorGrey_big1 meteorGrey_med1 meteorGrey_tiny1"):
    copy(SPACE, f"PNG/Meteors/{n}.png", f"sprites/space/{snake(n)}.png")
for n in stems("powerupBlue_bolt powerupGreen_shield powerupRed_star pill_yellow star_gold shield_gold"):
    copy(SPACE, f"PNG/Power-ups/{n}.png", f"sprites/space/{snake(n)}.png")
for n in stems("fire00 fire01 shield1 speed star1"):
    copy(SPACE, f"PNG/Effects/{n}.png", f"sprites/space/{snake(n)}.png")
for n in stems("black blue darkPurple purple"):
    copy(SPACE, f"Backgrounds/{n}.png", f"sprites/space/bg_{snake(n)}.png")
BG = "boardgame-pack"
for suit in "Clubs Diamonds Hearts Spades".split():
    for r in "A 2 3 4 5 6 7 8 9 10 J Q K".split():
        copy(BG, f"PNG/Cards/card{suit}{r}.png", f"sprites/cards/{suit.lower()}_{r.lower()}.png")
for n, dst in [("cardBack_blue1", "back_blue"), ("cardBack_red1", "back_red"), ("cardBack_green1", "back_green"),
               ("cardJoker", "joker")]:
    copy(BG, f"PNG/Cards/{n}.png", f"sprites/cards/{dst}.png")
for i in range(1, 7):
    copy(BG, f"PNG/Dice/dieWhite{i}.png", f"sprites/board/die_{i}.png")
for c in "Red Blue Green Yellow".split():
    copy(BG, f"PNG/Pieces ({c})/piece{c}_single00.png", f"sprites/board/piece_{c.lower()}.png")
for src, dst in [("chipRedWhite", "red"), ("chipBlue", "blue"), ("chipGreen", "green"), ("chipWhite", "white")]:
    copy(BG, f"PNG/Chips/{src}.png", f"sprites/board/chip_{dst}.png")
copy("1-bit-pack", "Tilesheet/colored-transparent_packed.png", "tilesets/one_bit_colored.png")
copy("1-bit-pack", "Tilesheet/monochrome-transparent_packed.png", "tilesets/one_bit_mono.png")

# --- fonts (OFL, Google Fonts) ------------------------------------------------
for d, src, dst in [("lilitaone", "LilitaOne-Regular.ttf", "lilita_one"), ("fredoka", "Fredoka[wdth,wght].ttf", "fredoka"),
                    ("pressstart2p", "PressStart2P-Regular.ttf", "press_start_2p"),
                    ("nunito", "Nunito[wght].ttf", "nunito"), ("bungee", "Bungee-Regular.ttf", "bungee")]:
    copy(f"google-fonts-{d}", src, f"fonts/{dst}.ttf")

# --- more music and sounds (Ogg Vorbis, re-encoded with ffmpeg) ----------------
def enc(pack, src_rel, dst_rel, **kw):
    src = os.path.join(pack_root(pack), src_rel)
    audio.encode(src, out(dst_rel), **kw)
    record(dst_rel, pack, src)


MUSIC = [  # pack, file in the pack, out name, {start, length}
    ("oga-bossa-nova", "8bit Bossa.mp3", "bossa_nova", {}),
    ("oga-battle-theme-a", "battleThemeA.mp3", "battle_theme", {}),
    ("oga-town-theme", "TownTheme.mp3", "town", {}),
    ("oga-happy-lullaby", "song17.mp3", "lullaby", {}),
    ("oga-enchanted-tiki", "enchanted tiki 86_0.mp3", "tiki", {"length": 100}),
    ("oga-chill-lofi", "ChillLofiR_0.mp3", "chill", {"length": 100}),
    ("oga-creepy", "CrEEP_0.mp3", "spooky", {"length": 100}),
    ("oga-insistent", "Insistent.ogg", "tension", {}),
    ("oga-zombies-march", "ZombiesAreComing.ogg", "zombies", {}),
    ("oga-desert", "caravan.ogg.ogg", "desert", {}),
    ("oga-snowfall", "Snowfall (Looped ver.)_0.ogg", "snowfall", {}),
    ("oga-underwater", "Cleyton RX - Underwater_0.mp3", "underwater", {"length": 100}),
    ("incompetech-monkeys-spinning-monkeys", "Monkeys Spinning Monkeys.mp3", "silly", {}),
    ("incompetech-run-amok", "Run Amok.mp3", "chaos", {}),
    ("incompetech-sneaky-snitch", "Sneaky Snitch.mp3", "sneaky", {}),
    ("incompetech-fluffing-a-duck", "Fluffing a Duck.mp3", "goofy", {}),
    ("incompetech-volatile-reaction", "Volatile Reaction.mp3", "boss", {}),
]
for pack, src, dst, kw in MUSIC:
    enc(pack, src, f"music/{dst}.ogg", quality=0, **kw)
CHIP = "oga-5-chiptunes-action"
for src, dst in [("Level 1", "racing"), ("Level 3", "arcade_action"), ("Ending", "victory")]:
    enc(CHIP, f"Juhani Junkala [Retro Game Music Pack] {src}.wav", f"music/{dst}.ogg", quality=0)
SFX_MORE = [  # pack, file, out, {start, length}
    ("oga-swishes", "swishes/swish-1.wav", "sfx/game/whoosh", {}),
    ("oga-swishes", "swishes/swish-7.wav", "sfx/game/whoosh_b", {}),
    ("oga-air-whoosh", "whoosh2_0.wav", "sfx/game/whoosh_big", {}),
    ("freesound-short-crowd-cheer", "182571_71257-hq.ogg", "sfx/crowd/cheer", {}),
    ("freesound-cheering-crowd", "221567_1282865-hq.ogg", "sfx/crowd/cheer_long", {}),
    ("oga-applause", "applause-clapping-church-crowd-immersive.wav", "sfx/crowd/applause", {"start": 1.0, "length": 5.0}),
    ("oga-race-countdown", "countdown.ogg", "sfx/game/countdown", {}),
    ("oga-engine-loops", "loop_0.wav", "sfx/game/engine_idle", {}),
    ("oga-engine-loops", "loop_3_0.wav", "sfx/game/engine_rev", {}),
    ("oga-car-start", "generic_car_startengine.wav", "sfx/game/engine_start", {}),
    ("oga-water-splash", "splash_01.ogg", "sfx/impact/splash", {}),
    ("oga-water-splash", "splash_06.ogg", "sfx/impact/splash_big", {}),
    ("oga-water-splash", "bubble_01.ogg", "sfx/impact/bubble", {}),
    ("oga-water-splash", "slime_03.ogg", "sfx/impact/slime", {}),
]
for pack, src, dst, kw in SFX_MORE:
    enc(pack, src, dst + ".ogg", quality=3, **kw)
for pack, src, dst in [("casino-audio", "Audio/dice-shake-1.ogg", "sfx/board/dice_shake"),
                       ("casino-audio", "Audio/dice-throw-1.ogg", "sfx/board/dice_throw"),
                       ("casino-audio", "Audio/card-slide-1.ogg", "sfx/board/card_slide"),
                       ("casino-audio", "Audio/card-shuffle.ogg", "sfx/board/card_shuffle"),
                       ("casino-audio", "Audio/card-place-1.ogg", "sfx/board/card_place"),
                       ("casino-audio", "Audio/chips-stack-1.ogg", "sfx/board/chips"),
                       ("ui-audio", "Audio/rollover1.ogg", "sfx/ui/hover"),
                       ("ui-audio", "Audio/switch1.ogg", "sfx/ui/switch")]:
    copy(pack, src, dst + ".ogg")

# --- skies (Poly Haven HDRIs, tonemapped) and PBR materials (ambientCG) ------
SKIES = [("day", "kloofendal_48d_partly_cloudy_puresky", 0.3), ("clear", "kloofendal_43d_clear_puresky", 0.3),
         ("sunset", "belfast_sunset_puresky", 0.2), ("dusk", "qwantani_dusk_2_puresky", 0.18),
         ("overcast", "kloofendal_overcast_puresky", 0.3), ("night", "kloppenheim_02_puresky", 0.06),
         ("studio", "studio_small_09", 0.25)]
MATERIALS = {"grass": "Grass004", "rock": "Rock051", "cobblestone": "PavingStones128", "metal_plate": "DiamondPlate008C",
             "metal": "Metal032", "wood_floor": "WoodFloor051", "planks": "Planks037A", "sand": "Ground080", "ice": "Ice002",
             "lava": "Lava004", "bricks": "Bricks105", "tiles": "Tiles074", "snow": "Snow006", "mud": "Ground049A",
             "fabric": "Fabric026", "plastic": "Plastic010", "concrete": "Concrete034"}
MAPS = {"Color": ("albedo", 0.85), "NormalGL": ("normal", 0.92), "Roughness": ("roughness", 0.85),
        "Metalness": ("metallic", 0.85), "Emission": ("emission", 0.85)}
jobs = []
for name, aid, key in SKIES:
    pack = "polyhaven-" + aid.replace("_", "-")
    src = os.path.join(DL, pack, f"{aid}_2k.hdr")
    jobs.append(("sky", src, out(f"skies/{name}.jpg"), 2048, key))
    record(f"skies/{name}.jpg", pack, src)
AC = "ambientcg-materials"
for name, aid in MATERIALS.items():
    for suffix, (kind, q) in MAPS.items():
        src = os.path.join(DL, AC, "x", f"{aid}_1K-JPG", f"{aid}_1K-JPG_{suffix}.jpg")
        if os.path.exists(src):
            jobs.append(("map", src, out(f"materials/{name}/{kind}.jpg"), 512, q))
            record(f"materials/{name}/{kind}.jpg", AC, src)
images.run(GODOT, WORK, jobs)

# --- shaders (written for the Toybox, CC0, in tools/shaders/) -----------------
SHADERS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "shaders")
for f in sorted(os.listdir(SHADERS)):
    if f.endswith(".gdshader"):
        shutil.copyfile(os.path.join(SHADERS, f), out(f"shaders/{f}"))
        files[f"shaders/{f}"] = {"pack": "couchmix-shaders", "from": f"console/toybox/tools/shaders/{f}"}

# --- sources.json --------------------------------------------------------------
with open(os.path.join(OUT, "_files.json"), "w") as f:
    json.dump(files, f, indent=1, sort_keys=True)
print("files:", len(files))
print("MISSING:", MISSING)
