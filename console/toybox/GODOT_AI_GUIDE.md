# Couchmix Godot 4.7 Authoring Guide (AI Agents)

Follow these rules strictly so every generated or remixed game boots cleanly on Raspberry Pi 5 and Radxa ROCK 5C at 60 FPS with 1-4 controllers.

## Hard Rules
1. **Code-first GDScript only:** Keep `main.tscn` minimal (a single root node with `main.gd` attached). Build all meshes, sprites, cameras, lights, collision shapes, particles, and HUD controls in `.gd` code. Never hand-edit complex `.tscn` / `uid://` files.
2. **Godot 4.7 APIs only (never Godot 3):**
   - Use `CharacterBody2D` / `CharacterBody3D` (never `KinematicBody`).
   - Call `move_and_slide()` with zero arguments (assign `velocity` first).
   - Use `@export var` (never `export var`), `instantiate()` (never `.instance()`), `await` (never `yield`), `create_tween()`, `Color(...)`, `Vector2`/`Vector3`.
3. **CouchmixSDK autoload (`Couchmix`):**
   - Always drive players via `Couchmix.get_move_vector(p)` and `Couchmix.is_action_pressed(p, "a"|"b"|"x"|"y"|"start")`.
   - Use `Couchmix.rumble(p)`, `Couchmix.play_sfx("jump"|"hit"|"score"|"explosion"|"click"|"win")`, `Couchmix.shake_camera(cam)`, `Couchmix.save_json(...)`, and `Couchmix.build_character_rig(...)`.
   - Keep HUD elements inside `Couchmix.make_hud_layer(48)` (TV safe area, readable `>= 28px` text).
4. **Performance & Renderer:**
   - Target `gl_compatibility` or `mobile` renderer (never `forward_plus` on 2 GB ROCK 5C).
   - Keep draw calls low; prefer `MultiMeshInstance3D` / simple materials / directional + 1-2 lights.
5. **Offline & Sandboxed:**
   - Never open network sockets or read files outside `res://`, `user://`, or `COUCHMIX_TOYBOX`.
   - Every game runs inside a bubblewrap jail; save only via `Couchmix.save_json()` (`user://` -> `/save`).
6. **Verify Before Finishing:**
   - Ensure `manifest.json` has `"couchmix": 1`, `"runtime": "couchmix-godot"`, `"adapter": "godot-4"`, `"payload": "payload/game.zip"`, and accurate `"name"`, `"description"`, `"players"` (1-4).
   - Run `python3 -m studio.cli verify .` and fix every reported error before completing.
