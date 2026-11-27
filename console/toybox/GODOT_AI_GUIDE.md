# Couchmix Godot 4.7 Authoring Guide (AI Agents)

Follow these rules strictly so every generated or remixed game boots cleanly on Raspberry Pi 5 and Radxa ROCK 5C at 60 FPS with 1-4 controllers.

## Hard Rules
1. **Code-first GDScript only:** Keep `main.tscn` minimal (a single root node with `main.gd` attached). Build all meshes, sprites, cameras, lights, collision shapes, particles, and HUD controls in `.gd` code. Never hand-edit complex `.tscn` / `uid://` files.
2. **Godot 4.7 APIs only (never Godot 3):**
   - Use `CharacterBody2D` / `CharacterBody3D` (never `KinematicBody`).
   - Call `move_and_slide()` with zero arguments (assign `velocity` first).
   - Use `@export var` (never `export var`), `instantiate()` (never `.instance()`), `await` (never `yield`), `create_tween()`, `Color(...)`, `Vector2`/`Vector3`.
   - Never infer a type (`:=`) from a Variant: a Variant value fails to parse and the whole script won't load. `max`/`min`/`clamp`/`lerp`/`abs`, untyped `dict["k"]` and `array[i]` all return Variant. Use `maxf`/`mini`/`clampf`/`lerpf`/`absf`, or declare the type: `var d: float = dict["k"]`.
   - Add a node to the tree before `look_at()` or reading global transforms: `add_child(cam)` then `cam.look_at_from_position(pos, target, Vector3.UP)`.
3. **CouchmixSDK autoload (`Couchmix`):**
   - Always drive players via `Couchmix.get_move_vector(p)` and `Couchmix.is_action_pressed(p, "a"|"b"|"x"|"y"|"start")`. `Couchmix.is_action_just_pressed(p, ...)` is true only in the frame the button went down, however many times you check it.
   - Use `Couchmix.rumble(p)`, `Couchmix.play_sfx("jump"|"hit"|"score"|"explosion"|"click"|"win")`, `Couchmix.shake_camera(cam)` and `Couchmix.save_json(...)`.
   - Keep HUD elements inside `Couchmix.make_hud_layer(48)` (TV safe area, readable `>= 28px` text).
4. **Toybox assets (CC0, read-only, listed in the manifest):** load them only through the SDK, by path relative to `assets/`; never `load()`/`preload()` them or put them in a `.tscn` (no import step). Loaders return null without the Toybox, so keep a fallback (`build_character_rig()`, primitives, `_draw()`):
   ```gdscript
   var hero := Couchmix.load_character("knight")  # rig + every shared clip, plays "idle"
   if hero:
       hero.scale = Vector3.ONE * 0.7
       Couchmix.attach_to_socket(hero, "hand_r", Couchmix.load_model("props/weapons/sword.glb"))
       Couchmix.play_anim(hero, "slash", "idle")  # one-shot, then idle
   else:
       hero = Couchmix.build_character_rig(Couchmix.player_color(0))
   add_child(hero)
   var coin := Sprite2D.new()
   coin.texture = Couchmix.load_texture("sprites/platformer/tiles/coin_gold.png")
   Couchmix.play_sfx("sfx/game/coin.ogg")
   Couchmix.play_music("music/party.ogg")
   ```
   - All characters share one rig, so every clip works on each; `play_anim()` keeps looping clips going. Sockets `hand_r`, `hand_l`, `head`, `back`: Toybox props fit with no offset.
   - `load_model()` caches files, so many copies are cheap; recolor with `Couchmix.tint_model(node, color)`. Fonts: `make_label(text, size, color, Couchmix.load_font("fonts/future.ttf"))`.
   - Pixel art (`tilesets/`, `atlas_tile()`): `texture_filter = CanvasItem.TEXTURE_FILTER_NEAREST`.
5. **Performance & Renderer:**
   - The console picks the renderer at launch: `mobile` (Vulkan) on ROCK 5C, `compatibility` (GLES 3) on Raspberry Pi 5 and unknown boards, so write code that runs on both. A cart may ask in manifest.json with `"renderer": "compatibility"` (lighter, good for 2D) or `"mobile"`; `forward_plus` is only granted on 4 GB+ Vulkan boards.
   - Keep draw calls low; prefer `MultiMeshInstance3D` / simple materials / directional + 1-2 lights. At most ~4 animated characters and a few dozen props.
6. **Offline & Sandboxed:**
   - Never open network sockets or read files outside `res://`, `user://`, or `COUCHMIX_TOYBOX`.
   - Every game runs inside a bubblewrap jail; save only via `Couchmix.save_json()` (`user://` -> `/save`).
7. **Verify Before Finishing:**
   - Ensure `manifest.json` has `"couchmix": 1`, `"runtime": "couchmix-godot"`, `"adapter": "godot-4"`, `"payload": "payload/game.zip"`, and accurate `"name"`, `"description"`, `"players"` (1-4).
   - Run `couchmix-verify` in the workspace and fix every reported error before completing.
