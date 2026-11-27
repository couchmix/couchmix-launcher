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
   - Use `Couchmix.rumble(p)`, `Couchmix.play_sfx("jump"|"hit"|"score"|"explosion"|"click"|"win")`, `Couchmix.shake_camera(cam)`, `Couchmix.save_json(...)`, and `Couchmix.build_character_rig(...)`.
   - Keep HUD elements inside `Couchmix.make_hud_layer(48)` (TV safe area, readable `>= 28px` text).
4. **No asset files yet:** the toybox ships no 3D kits, `.glb`, sprites, fonts, audio files, `Skeleton3D` or `AnimationLibrary`. Make everything in code: primitive meshes (`BoxMesh`, `CapsuleMesh`, ...), `_draw()`, `CPUParticles2D/3D`, and `play_sfx`.
   - `build_character_rig()` returns primitive meshes (`Torso`, `Head`, `Visor`) plus `Node3D` sockets. It has no `AnimationPlayer`: animate the rig or its parts with `create_tween()`.
   - `Couchmix.load_toybox_glb()` only finds a `.glb` the game ships under `res://`. It returns null otherwise: check before using it.
5. **Performance & Renderer:**
   - Target `gl_compatibility` or `mobile` renderer (never `forward_plus` on 2 GB ROCK 5C).
   - Keep draw calls low; prefer `MultiMeshInstance3D` / simple materials / directional + 1-2 lights.
6. **Offline & Sandboxed:**
   - Never open network sockets or read files outside `res://`, `user://`, or `COUCHMIX_TOYBOX`.
   - Every game runs inside a bubblewrap jail; save only via `Couchmix.save_json()` (`user://` -> `/save`).
7. **Verify Before Finishing:**
   - Ensure `manifest.json` has `"couchmix": 1`, `"runtime": "couchmix-godot"`, `"adapter": "godot-4"`, `"payload": "payload/game.zip"`, and accurate `"name"`, `"description"`, `"players"` (1-4).
   - Run `couchmix-verify` in the workspace and fix every reported error before completing.
