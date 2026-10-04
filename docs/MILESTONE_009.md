# Milestone 009: ABI v4

Move Couchmix to wasmcart ABI v4 and drop v3. The user decided this on
2026-10-03: v3 games don't need to keep working.

## Known going in

- **Our runner is v3.** The fork's `couchmix` branch is upstream from
  before v4 (`6f0581e`) plus our fixes and Couchmix's hooks. Upstream's
  `main` is v4 and refuses v1-v3.
- **The released carts, read on 2026-10-03:** 15 are v4, all of them Defold
  examples. 37 are v3: the Godot, pygame, Lua, mruby, JS and Zig SDKs'
  examples, and OpenTyrian. Chromium B.S.U.'s manifest has no `abi` at all.
  blocks4-wat and columns-wat have v4 builds on their `main` branches.
- **What v4 changes for us:**
  - pads are 20 bytes, with u32 buttons and int16 triggers (v3: 16);
  - a version gate that actually runs (upstream `2adcb95`).
- **A trial merge of upstream `main` into `couchmix`:**
  - 10 of our topic branches apply cleanly: open-pads-once,
    controller-db-platform, atomic-save, peer-host-check, no-net, both
    Wayland/KMS EGL branches, and others.
  - These conflict: v3-pad-struct, abi-gate, save-region-checks,
    info-bounds and import-bounds, all in `cart_host.cpp` or the host
    header; plus the EGL fix, the v3 lifecycle and rumble (a README
    conflict).
- **Our own carts are all v3:**
  - the bench's probe, crash, hang, memhog, hello_gl and probe4, built from
    `spike/carts/src` with v3 Zig bindings;
  - the bench's generated carts (stall, malformed);
  - the test fixtures, and couchmix-dev's scratch project;
  - the Godot platformer we use as a slow-loading cart.

## Tasks

1. **The runner on v4.**
   - Merge upstream `main` into the fork's `couchmix` branch, keeping every
     fix upstream doesn't have.
   - Port Couchmix's hooks to v4's pads: sticky slots, the keyboard pad,
     rumble, the stale-input mask, the heartbeat and the silence watchdog.
   - Pass upstream's tests and ours (saves, pad slots, hotplug, audio flow,
     no-net).
   - Push it as fork branch `couchmix-v4`. `couchmix` is fast-forwarded to
     it once Couchmix passes on it, so no history is rewritten.
   - Where it's cheap, also redo each fix upstream lacks as a topic branch
     off `main` (`v4-<name>`), for a later PR.
2. **Couchmix on v4.**
   - The pin moves, and the sim image is rebuilt.
   - The validator and library accept v4 only. A v1-v3 cart gets a sentence
     saying it was built for an older wasmcart.
   - Every cart of ours is rebuilt for v4: the bench carts, the generated
     ones, the fixtures and couchmix-dev's scratch project.
   - A Defold cart replaces the Godot platformer as the slow-loading cart.
3. **Every suite and bench** in the sim, and the v4 carts swept: each one
   loads, reaches its first frame, makes sound, takes input, and saves on
   Quit. The sweep is a reusable tool, with the cart list as a fixture.
4. **The Pi:**
   - `setup.sh` builds the new runner;
   - the full bench;
   - the v4 carts swept on the Pi;
   - couchmix-dev's Pi checks.

## Success criteria

- Every bench check that passed on v3 passes on v4, in the sim and on the
  Pi.
- The v4 Defold carts play on the Pi, or each has a written reason.
- A v3 cart is refused with a clear sentence, never a crash.

## Out of scope

- v3 carts.
- Porting SDKs or games to v4.
