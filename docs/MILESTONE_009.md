# Milestone 009: Real games

The MVP is built (see [MVP_STATUS.md](MVP_STATUS.md)), but the console has
only played our own probe carts, the Godot platformer and blocks4-wat. This
milestone plays every published wasmcart cart on the Pi, fixes what breaks,
and decides what to do about ABI v4.

## Known going in

The wasmcart org publishes 53 carts as release assets across 9 repos. Their
manifests, read on 2026-10-03:

| Repo | Carts | ABI | Size |
|---|---|---|---|
| wasmcart-godot-examples | 5 (hello, kenney_platformer, roboblast, shiny_orbits, warring_lords) | 3 | 9.5-80 MB |
| wasmcart-pygame | 8 (3d_engine, bench, boom_py, spaceshooter, threepy, hellos) | 3 | 7-12.6 MB |
| wasmcart-lua | 8 (breakout, cavern, platformer, shmup, ...) | 3 | 1.5-5.7 MB |
| wasmcart-jsgame | 8 (adventure-ai, space, space3d, threejs, hellos) | 3 | 2.5-35 MB |
| wasmcart-mruby | 4 (blocks, flappy-wyvern, showcase) | 3 | 1.2-1.7 MB |
| wasmcart-zig | 3 | 3 | tiny |
| opentyrian | 1 | 3 | 6.4 MB |
| chromium-bsu | 1 | none: an older manifest (`gpu_api`, no `abi`) | 1.3 MB |
| wasmcart-defold-examples | 15 (breakout, exolon, mansion, planetoid, ...) | **4** | 2.9-9.6 MB |

- **37 carts are ABI v3,** which our runner plays.
- **The Defold carts are ABI v4,** released today. Our runner refuses them
  by design: the fork's `couchmix` branch is based on upstream from before
  v4, and upstream v4 refuses v1-v3. New SDK releases will likely move to
  v4 too.
- roboblast (80 MB) is under the 256 MiB size cap, but it's the biggest
  cart and the likeliest to find memory limits.

## Tasks

1. **Every v3 cart on the Pi,** added through the library from its release
   URL, so downloading is exercised too. For each:
   - validates, loads, and reaches its first frame (time);
   - frame rate and frame time over 30 s of its attract mode or menu;
   - memory peak against the 1 GiB limit;
   - sound: the HDMI recording method from milestone 006;
   - input from the uinput pad;
   - a save that survives Quit, if the cart saves;
   - Home and Resume.
2. **Fix what breaks.**
   - Runner bugs go on fork topic branches, merged into `couchmix`.
   - SDK bugs go on forks in the criccomini org, with the same strategy.
   - Cart bugs are written down, not fixed.
3. **Chromium B.S.U.:** what the validator and runner say about a manifest
   with no `abi`. Then decide whether it's v1/v2 (unplayable, with a
   sentence saying why) or something to accept.
4. **ABI v4: a decision, with evidence.**
   - Diff upstream's SPEC.md and wasmcart-native between the v3 base
     (`6f0581e`) and v4.
   - List what changed, and what our fork branches would need to rebase.
   - Then choose: move the console to v4; play both v3 and v4 (two runners,
     or one runner with both ABIs); or stay on v3 for now.
   - Prototype the choice on a branch if it's cheap.
5. **A compatibility table** in this doc, and the cart list as a bench
   fixture, so later milestones can rerun it.

## Success criteria

- Every v3 cart is in the table, playable or with a reason.
- Every runner bug found is fixed on the fork, or written down with a
  reason it isn't.
- The v4 decision is made and written down.

## Out of scope

- Fixing games themselves.
- A store or catalog in the launcher: adding by URL stays the way in.
