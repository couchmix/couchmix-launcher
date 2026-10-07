# Milestone 019: big games, safe to play

On 2026-10-07 the cart caps went up: 16 GiB to download, 64 GiB unpacked
(MILESTONE_003's Decisions). A 6.17 GB cart installs, launches and plays on
the Pi. But what a game does with that size can still end it. The games
being planned load lots of baked art, so this comes first.

## What goes wrong today (measured on 2026-10-07)

- **A long load looks like a hang.** The runner reports each frame on its
  heartbeat fd ("F <frame> <us>"), and the supervisor ends a running game
  that goes 2 s without one (`--heartbeat-deadline`; the launch deadline
  covers only the first `--warmup` seconds after the first frame).
  `wc_load_asset` runs on the cart's main thread and extracts the whole
  entry before it returns. On the Pi, from a cold card:
  - a deflated 150 MiB asset takes about 2 s;
  - a stored 256 MiB asset about 4 s.

  Any load past that mid-game is a kill, with the game's progress since its
  last save lost. Home also waits for the load to end.
- **Loads from a worker thread cost 2-3.7 times the asset.** A WASI-threads
  cart that loads from a spawned thread goes through
  `thread_worker_js.h`:
  - it reads the compressed bytes into one Node Buffer;
  - it inflates them into a second;
  - it copies that into the cart's memory;
  - it skips the CRC check.

  A stored 600 MiB asset peaked at 1264 MiB, and a deflated one at
  2266 MiB. Both were OOM-killed in the game's 1 GiB scope.
- **`cart.wasm` is held twice for the game's whole life.** The extracted
  bytes (`host->wasm_bytes`) are freed only when the archive closes, and V8
  keeps its own copy. A 100 MiB module costs 200 MiB before the game
  allocates anything.
- **A threaded cart with many assets pays per worker.** `build_thread_cfg`
  makes one V8 object per entry, and each worker gets a structured clone of
  the index:
  - 70,000 entries cost about 290 ms and 40 MiB before `wc_init`;
  - each worker then adds about 60 MiB.

## The work

1. **A load that's making progress isn't a hang.**
   - `wc_load_asset` extracts in chunks (miniz's iterative reader) and
     writes a progress line on the heartbeat fd between chunks, at most a
     few times a second. It needs a new letter, since "L" is the slots'.
   - The supervisor takes progress as life while the bytes keep moving. A
     cart stuck in its own code is still ended at 2 s, exactly as now.
   - A load that stalls (no new bytes) is still a hang.
   - Home during a long load: say what happens and keep it bounded. It
     pauses between chunks or right after the load, whichever the runner
     can do safely.
2. **Worker loads at the asset's size.**
   - A worker's `wc_load_asset` writes straight into the shared memory:
     - stored entries are read in chunks into a view of it;
     - deflated ones are inflated in chunks.

     No whole-entry intermediate buffers.
   - The CRC is checked, as on the main thread.
   - Peak memory is about the asset plus a few MiB.
3. **`cart.wasm` freed once compiled,** unless something still needs the
   bytes (workers get the compiled module, not the bytes).
4. **A threaded cart's asset index isn't copied per worker:** a shared
   lookup, or a lazy one.
5. **Tests:**
   - the runner's own tests for each (chunked loads with progress lines, a
     stalled load still a hang, worker loads' peak memory and CRC, the
     freed module);
   - Couchmix's supervisor tests for the new heartbeat line;
   - a bench check on the Pi: a cart that loads 256 MiB and 600 MiB assets
     mid-game, from a cold cache (`drop_caches`), on the main thread and
     from a worker, staying alive and under the memory limit, with Home
     during a load.

   A synthetic cart like 2026-10-07's (`bigcart.py`) is enough.
6. **Fixes on the fork:** each on its own topic branch, then into
   `couchmix` and the pin, as before. Nothing goes upstream without asking.

## Success criteria

- A 600 MiB asset loaded mid-game from a cold card, on the main thread or a
  worker, doesn't end the game, and the game stays under its 1 GiB limit.
- A cart that hangs in its own code is still ended within the deadline.
- `cart.wasm` costs its size once.
- Everything that passed before still passes: the runner's tests, the
  library suite, the bench, and a short soak on the Pi.
