# Milestone 003: Cart library and saves

Prove that a household can add a game by its URL, see its page, download it,
play it offline, uninstall it, and never lose a save, all from a controller.
This covers most of the [MVP](mvp.md)'s C, E, F and L, and the storage part
of P. Unlike milestones 001 and 002, none of it needs a person at the Pi:
it's file handling, HTTP and the runner, all of which can be driven and
broken on purpose by tests. Spike code is throwaway; the output is a working
library in the spike, measurements, and decisions.

## Known going in

From the code and the spec:

- **Saves were fragile.** The runner wrote the save in place with no fsync,
  so a power cut mid-write left an empty file it then read as "no save". It
  never wrote periodically, it wrote all-zero saves for carts that never
  saved, and it always put the save next to the cart, so uninstalling a cart
  would delete its saves. Fixed on the fork's `atomic-save` branch while
  planning this:
  - temp file, fsync, rename, fsync the directory;
  - `--save PATH` and `--save-every SECONDS`;
  - the never-saved guard;
  - no rewrite when nothing changed.
- **The runner doesn't check the save region.** `save_ptr + save_size` comes
  from the cart and isn't bounds-checked against wasm memory. A save file of
  the wrong size is loaded anyway. A cart that moves its save region during
  `wc_init` has its save written but never loaded. The save is persisted
  after a trap, when it may be half-updated, and after the GL and SDL
  teardown, which a crash or the supervisor's 3 s kill can cut off.
- **The runner never checks the ABI version.** A v4 cart (which the current
  upstream builds) loads on our v3 runner and reads garbage input. Only the
  manifest's `abi` says so before launch, and it's optional.
- **The manifest has no creator, description or cover.** ABI v3 defines
  name, version, abi, entry, players, net and controls. Every game page will
  say "Not provided" for the other three, as the MVP expects.
- **The supervisor's precheck can be stalled by a zip bomb**: it inflates
  `cart.wasm` whole, under its lock, with only the compressed size capped.
  It also misdetects GL carts, and doesn't catch imports the runner can't
  satisfy (`wc_frame_yield`, imported or shared memory, unknown modules).
- **Python's zipfile and the runner's miniz can disagree about an archive**
  (prepended data, duplicate or case-colliding names), so validation must
  refuse anything ambiguous.
- **`urllib` reads `file://` and follows redirects to `ftp://`,** and
  `http.client` reports a body cut short as an ordinary end. Downloads need
  their own opener and must compare bytes with `Content-Length`.
- **Disk:** one ext4 partition on a 128 GB SD card, default options. A power
  cut is a normal way to turn this box off.

## Design under test

**Identity and layout.** A game is its URL (the MVP's stopgap), normalized:
- http or https only;
- lowercase scheme and host, IDNA host;
- no default port, no fragment, no userinfo;
- an empty path becomes `/`;
- the query is kept as is.

Its ID is the first 16 hex digits of the normalized URL's SHA-256.

Under `~/couchmix`:

| Path | What |
|---|---|
| `library/<id>/game.json` | The record: URL as entered and normalized, state, manifest, size, sha256, ETag, validation result, timestamps. Exists from the moment the game is added. |
| `library/<id>/cart.wasc` | The installed cart, read-only. Only ever renamed into place. |
| `downloads/<id>.part`, `.json` | A download in progress and what's needed to resume it |
| `saves/<profile>/<id>.sav` | The save. Outside `library/`, so uninstalling or removing a game never touches it. |

The profile is `default` until there are profiles.

**Downloads** run one at a time, each in a worker subprocess
(`couchmix_fetch.py`) that the supervisor starts in a systemd scope with a
low CPU weight and a memory cap. The worker prints JSON progress lines. It
uses only the standard library:
- an opener that allows http and https only, on every redirect hop, with at
  most 5 hops;
- a whole-download stall deadline, which also covers DNS;
- byte counts checked against `Content-Length`;
- resume with `Range` and `If-Range`, always against the original URL;
- the first bytes sniffed for `PK\x03\x04`, so a web page fails fast with
  "this address is a web page, not a cartridge";
- free space (`statvfs`'s `f_bavail`) checked against the size plus a
  256 MiB reserve, before and during the download.

Then it validates, fsyncs and renames into the library. Cancel is SIGTERM,
and keeps what was downloaded, for Resume; Discard download deletes it.
A failed download ends as one of a short list of kinds the launcher can
explain:
- `offline`, `host_not_found`, `publisher_unavailable`;
- `not_found`, `access_denied`, `secure_connection_failed`;
- `too_many_redirects`, `not_a_cart`, `too_large`;
- `no_space`, `interrupted` (resumable), `invalid_cart`.

**Validation** happens once, at install, with the result stored in
`game.json`. A launch only checks that the file is the one installed: its
size and identity (inode, mtime, ctime), without reading it. A copy that
kept its times (a new inode and ctime) is taken as it is; only a cart from
before identities were kept, or one whose mtime changed, is hashed, once,
under the lock. Validation is standard library only and never inflates
more than the wasm prefix up to the code section.
- **The zip:**
  - `PK\x03\x04` at offset 0;
  - no duplicate or case-colliding names;
  - stored or deflate only, no encryption;
  - declared sizes under the caps before anything is read: `.wasc` 16 GiB,
    64 GiB unpacked, one entry 512 MiB, `cart.wasm` 128 MiB, 100,000
    entries, a 64 MiB central directory (see the caps under Decisions).
    One file over its cap is `file_too_large` ("A file in this game is too
    big for this console to load."), the whole cart `too_large`.
- **The manifest:** absent is fine (defaults apply); present but not a JSON
  object means a damaged cart. An `abi` above 3 is refused: "made for a newer
  wasmcart".
- **The wasm:**
  - exports `wc_get_info`, `wc_render` and `memory` (or imports its
    memory instead);
  - imports only from `env`, `gl`, `wasi_snapshot_preview1` and
    `wasi_unstable`, and `wasi.thread-spawn`; an imported memory may come
    from anywhere (Decisions);
  - no `wc_frame_yield` with asyncify, no 64-bit memory, no memory limits
    V8 won't compile, and one memory if it's imported;
  - initial memory within the budget, and an imported memory's maximum
    too.

  GL functions the runner only stubs are noted on the game page, not
  rejected.
- **Network domains** are checked against the spec: no wildcards, raw IPs,
  localhost, ports or schemes, and at most 8.

**The runner** (fork):
- refuses an ABI version outside 1-3, with a line the supervisor maps to
  `abi_unsupported`;
- bounds-checks the save region and caps it at 4 MiB (`save_too_large`);
- moves a save of the wrong size aside as `<save>.invalid-<n>` and starts
  fresh;
- doesn't persist after a trap;
- writes the final save before teardown;
- reports on the heartbeat fd: `W` when a save is on disk, `E` when a write
  failed, and `I <abi> <save_size>` after load.

The supervisor runs every game with `--save saves/<profile>/<id>.sav
--save-every 10`.

**The protocol.** The supervisor's socket gets library commands (the
launcher stays a thin client):

| Command | Reply / effect |
|---|---|
| `add {url}` | `{id, duplicate}`; starts the download unless it's a duplicate |
| `library` | every game: id, name, state, size, has_save, last_played |
| `game {id}` | the full record for the game page |
| `download {id}` | download, retry or resume |
| `cancel_download {id}` | stops it; what it got is kept, and Resume picks it up |
| `discard_download {id}` | deletes what a stopped download kept; `{freed}` |
| `uninstall {id}` | removes the cart, keeps the record and the saves |
| `remove {id}` | removes the record too; still keeps the saves |
| `clear_save {id}` | moves the save aside (never deletes it outright) |
| `storage` | free space, reserve, total used by carts and saves |
| `launch {game: id}` | as before; `{cart}` still works for dev carts in `carts/` |

Events:
- `download {id, state, got, total, rate, error}`, where state is one of
  connecting, downloading, verifying, installed, failed, cancelled or
  interrupted, and error is `{kind, retryable, detail}`. At most about 4 a
  second.
- `library_changed`.
- `saved {id}`, from the runner's `W` lines.

Game states: `downloading`, `installed`, `failed`, `not_installed`
(uninstalled, or added while offline), `unplayable` (refused at validation
or by the runner, with the reason).

**The launcher:**
- **Library:** all added games, the recently played ones first, then
  **Add a game** and **Controllers**.
- **Game page:**
  - name, version, size, players, network domains, and save status (none
    yet / saved at … / cleared);
  - "Not provided" for creator, description and cover, with a placeholder
    tile;
  - Play, Download/Retry/Cancel, Uninstall, Remove, Clear save.
- **Add a game:** an on-screen keyboard prefilled with `https://`, with
  shortcut keys (`github.com/`, `/releases/download/`, `.wasc`) and paste
  from a keyboard when there is one.
- **Errors:** a sentence per error kind, with Retry and Back.

## Setup

- The Docker sim for everything except the last two tasks.
- The Pi for:
  - fsync latency on the SD card;
  - frame times with a download running;
  - the end-to-end run with real carts served from the Mac or GitHub.
- A fault-injecting HTTP server in `spike/tests/` (Python's `http.server`
  has no Range or ETag support). It serves carts with:
  - delays, stalls and a body cut short;
  - wrong `Content-Length`, redirect chains and loops, a redirect to ftp;
  - 404, 403, 500 and 429;
  - an HTML page, a zip bomb, a v4 cart;
  - ETag changes between requests.

## Tasks

1. **Runner:** the ABI gate, save bounds and cap, the wrong-size quarantine,
   no persist after a trap, the final save before teardown, the `W`/`E`/`I`
   lines. Tests in the runner repo.
2. **Validator** module and its unit tests, one per rule, with generated
   zips.
3. **URL normalization** and IDs, table-driven tests.
4. **Fetch worker** and the fault server: progress, cancel, resume, every
   error kind, the size cap, a full disk (a small tmpfs), the zip bomb.
5. **Library in the supervisor:** the protocol above, `game.json` written
   atomically, reconcile on start (a `downloading` record whose worker is
   gone becomes `interrupted`; stale temp files go; a cart the record
   doesn't know is revalidated), launch by ID with the save path.
6. **Crash injection:**
   - SIGKILL the worker at random byte offsets, and the supervisor in the
     middle of an install, then check the invariants after a restart: no cart
     that isn't valid, no record pointing at a missing cart, no lost save;
   - SIGKILL the runner at random times with a save changing every frame: the
     save is always whole and no older than one interval.
7. **Launcher:** library, game page, Add a game with the on-screen keyboard,
   download progress, errors. A bench check that adds a game from the fault
   server with the uinput pad, plays it, uninstalls it and finds its save
   still there after reinstalling.
8. **On the Pi:**
   - fsync latency on the SD card, idle and while a download writes;
   - the Godot cart's frame times with a download running at low weight;
   - the whole flow with real carts.

## Questions to answer

- **Durability:** after any kill at any moment, is the save always whole,
  and how old can it be? How long does an fsync take on the SD card, and
  does it stall a frame if done on the game's thread?
- **Downloads:** does every failure end in a kind the launcher can explain,
  and does resume work against real hosts (GitHub release assets)?
- **Validation:** which real carts does it refuse, and why? How long does it
  take on the Pi for a 60 MB cart?
- **Gameplay:** does a download in the background cost a running game frames?
- **Typing a URL:** how long does it take with a controller on the
  on-screen keyboard? It's a measure of how badly a better way (phone, QR)
  is needed.

## Success criteria

- Every fault-server case ends in the right error kind, and every retryable
  one succeeds on retry once the fault is gone.
- 500 random kills (worker, supervisor, runner) leave no broken invariant.
- A save is never lost: after any kill the save on disk is whole and at most
  10 s old.
- Uninstall, reinstall and remove keep saves, every time.
- A background download costs the Godot cart under 5% of its frame rate.
- A 60 MB cart validates in under 2 s on the Pi.

## Out of scope

- Game updates, the publishing format, metadata beyond the manifest, URL
  shorthands: all still the MVP's stopgaps.
- Profiles beyond `default`. The layout already has a profile level.
- Per-game network allow/deny (Q) needs a runner switch; the game page shows
  the domains, nothing more.
- Running v4 carts. They're refused, with a clear reason.
- A phone or QR way to add games.
- The real launcher stack.

## Deliverables

- The library, fetch worker and validator in `spike/`, the runner changes on
  the fork's couchmix branch, and the tests.
- A results section in this doc.
- Decisions: the layout, caps and reserve; the periodic save interval; trap
  and wrong-size save policy; whether downloads run during play; v4 policy;
  whether the on-screen keyboard is good enough for the MVP.

## Results

Status: **done**, overnight on 2026-10-03, with nobody at the Pi: in the
Docker sim, then on the Pi. Nothing here needed hands. The one hands-on item
left is to time typing a URL with a real pad.

### What changed

**The runner** is now the fork's couchmix branch at `440d811`. Every fix is
its own branch on the fork. Fork CI passes on all five targets.

| Branch | What |
|---|---|
| `atomic-save` | temp, fsync, rename, fsync the directory; `--save PATH`; `--save-every N`; no file for a cart that never saved; no rewrite when unchanged; periodic and suspend saves on a writer thread |
| `abi-gate` | refuses ABI versions outside 1-3 (upstream's v4 check, v3 range) |
| `save-region-checks` | save region bounds and a 4 MiB cap; a wrong-size save is kept as `.invalid-<n>`; no save after a trap, or from a region moved in `wc_init`; the final save before teardown |
| `peer-host-check` | the network allowlist checks the host a WebSocket really connects to |
| `info-bounds` | every `wc_info_t` region is checked before each access |
| `import-bounds` | every host import with a cart pointer, GL included, checks its range and traps the cart if it's outside memory |
| couchmix commits | `W`, `E` and `I` heartbeat lines; the guard after a set-aside save; never reading an oversized save |

The host fixes matter because a game can now come from any URL. Before them:
- `ws://allowed.com:1@evil.com/` passed the allowlist and connected to
  evil.com;
- a cart could crash the player with a bad pointer in `wc_info_t` (4 of 6
  test carts) or in an import argument (32 of 32).

**The spike:**
- `library/`: URL identity, the install-time validator, the fetch worker,
  and the store inside the supervisor.
- **The supervisor** answers the library commands, launches by ID with
  `--save saves/<profile>/<id>.sav --save-every 10`, and turns the runner's
  lines into save status and "unplayable" reasons.
- **The launcher** has:
  - the library;
  - game pages with every field the manifest allows ("Not provided" for the
    rest);
  - Add a game with the on-screen keyboard;
  - download progress, and a sentence for each error;
  - Play anyway, Uninstall, Remove, and Clear save.
- **Tests:** the fault server and 178 backend tests, 95 launcher tests, an
  end-to-end launcher test against the real supervisor and runner, and a Pi
  test.

### Checks

| Check | Result |
|---|---|
| Fault server: every error kind, each retryable kind succeeding on retry | Pass (52 fetch tests, with a test that every kind is covered) |
| Validator: one test per rule, including zip bombs, case-colliding names, v4, `wc_frame_yield`, imported memory | Pass (51 tests) |
| Crash injection | No broken invariant in about 1,000 worker kills (at random byte offsets), about 700 supervisor kills (mid-install) and 100 runner kills |
| Runner killed with a save changing every frame | The save was always whole, and at most 0.96 s old with `--save-every 1` |
| End to end, launcher against the real stack: type a URL, download, play, Home, quit, uninstall, reinstall, play on from the save, remove, add again, clear save | Pass |
| Milestone 001 and 002 suites, sim and Pi | Pass, except stale input under SIGSTOP, as before |
| On the Pi: a real cart from GitHub, played, quit | Installed; the save landed in `saves/`, outside the library |

### Measurements on the Pi

**A save write** (64 KiB, temp file, fsync, rename, directory fsync):

| Condition | Median | Worst |
|---|---|---|
| Idle | 17 ms | 24 ms |
| While another process writes 1.5 GB with no syncs | 19 ms | **25.8 s** (p99 11.8 s) |
| While a download syncs every 4 MiB | 92 ms | 0.4 s |
| While it syncs every 16 MiB | 0.7 s | 1.1 s |

**Game frames with the writer thread** (savecart, a save every second):
- idle disk: p50 16.7 ms, worst 18.8 ms;
- during a 1.5 GB write: p50 16.7 ms, worst 19.7 ms, none over 50 ms.

On the game's thread the same save would have stalled it for seconds.

**Other numbers:**
- **Godot cart:** 27.0 fps alone, 26.8 fps during a 200 MB download at
  20 MB/s, a 0.7% cost.
- **Validating the 58 MB Godot cart** as an install does, inflating every
  entry for its CRC: 0.29 s.
- **The runner kills during the crash runs:** the save was never more than
  one interval old.

### Findings

- **On an SD card, an fsync waits for everyone else's writes.** In ext4's
  ordered mode a save's sync waited 26 s behind someone else's unflushed
  download. Two rules follow:
  - nothing that must stay responsive syncs on its own thread;
  - big writers (the fetch worker) sync as they go, every 4 MiB, which cost
    the download little.
- **The supervisor itself tripped on this.** The library syncs game records
  on the supervisor's loop. With 400 MB of test data waiting to be flushed,
  one sync outlasted the 5 s systemd watchdog, which killed the supervisor
  and the game with it. The watchdog is now 20 s. The real fix is moving
  those writes off the loop (below).
- **The runner trusted carts more than a URL-installed console can:**
  - the save region;
  - every other `wc_info_t` region;
  - every import pointer;
  - the network allowlist's host parsing.

  Most of it crashed rather than corrupted, thanks to V8's guard pages; the
  allowlist bypass was a real escape. The reference JS host parses with
  `new URL` and wasn't affected.
- **The runner and Python disagree about archives:** names, manifest keys
  and duplicates are case-insensitive and first-wins in the runner,
  case-sensitive and last-wins in Python. The validator now reads them the
  runner's way and refuses anything ambiguous, so a game page shows the
  network grants the runner will use.
- **Validation that stops at the code section is cheap but misses damage
  further in.** The install inflates every entry once (0.29 s for the
  biggest cart); launches don't repeat it.
- **Save status can't be read off the bytes.** Carts write defaults in
  `wc_init`, so a save file appears on the first run. Pages say "save data"
  or "no save data", and "cleared" only for an all-zero file.

### Success criteria

| Criterion | Result |
|---|---|
| Every fault ends in the right kind; retryable ones succeed on retry | Met |
| 500 random kills leave no broken invariant | Met: about 1,800 |
| A save is never lost: whole, at most 10 s old | Met: whole every time, at most one interval old |
| Uninstall, reinstall and remove keep saves | Met |
| A download costs the Godot cart under 5% | Met: 0.7% |
| A 60 MB cart validates in under 2 s on the Pi | Met: 0.29 s |

### Still open

- ~~The library's syncs are on the supervisor's loop.~~ Fixed the same
  night: a writer thread in the store does them, in order, with barriers
  where another process depends on a write (the fetch worker starts only once
  its record is on disk). Through a 10 s fsync stall, 480 commands were
  answered (the slowest in 16 ms) and the watchdog kept being pinged. 300
  supervisor kills with records still queued broke no invariant. The
  trade-off: a reply can now come before its change is durable, so a power
  cut can lose the latest record change, but never tear a record or lose a
  save.
- Uninstalling or removing a game during its download can still wait up to
  5 s on the supervisor's loop for the killed worker.
- **Partial GL checks.** `glDrawElements` with indices in a bound buffer and
  client-side vertex arrays still guesses the vertex count, and unknown pixel
  formats are sized at 16 bytes. Neither can reach outside the cart's memory
  now, but the first can draw garbage.
- **A runner that stops saving** because the cart moved its save region only
  logs it. There's no event and nothing on the game page.
- **The time it takes to type a URL** on the on-screen keyboard with a real
  pad, which is what decides whether a phone or QR code is needed for the MVP.
- The Mac flow.

### Decisions

- **Layout:**
  - `library/<id>/game.json` and `cart.wasc`;
  - `downloads/<id>.part`;
  - `saves/<profile>/<id>.sav`, outside the library.
- **Identity:** the ID is the first 16 hex digits of the SHA-256 of the
  normalized URL.
- **Caps** (`validate.CAPS`), as raised on 2026-10-07 for much bigger
  games:
  - `.wasc` 16 GiB (was 256 MiB), and 64 GiB unpacked (was 1 GiB). The
    runner reads only the central directory to open a cart, and an asset
    only when the cart asks for it: a 6 GiB cart reached its first frame
    as fast as a 17 KB one on the Pi. What a big cart costs is every pass
    over the file, at the SD card's ~90 MiB/s: the install's check (now
    with progress, in the fetch worker). A launch reads it only if the
    file's mtime changed underneath it (one hash, under the lock); a copy
    that kept its times isn't read.
  - `cart.wasm` 128 MiB: the runner and V8 each keep a copy for the
    cart's life, and V8 its compiled code. In the sim under a 1 GiB limit,
    a 128 MiB module (all code, all called, or one data segment) peaked at
    540-620 MiB before the cart did anything, and a 256 MiB one filled the
    game's 1 GiB. V8's own limit is 1 GiB.
  - one entry 512 MiB (256 MiB until 2026-10-08): an asset is loaded
    whole into the cart's memory (the ABI has no offset), under the
    game's 1 GiB `MemoryMax`. At 256 MiB a cold load already stalled the
    cart past the 2 s heartbeat on the Pi, and a WASI thread held two or
    three copies. Milestone 019 fixed both: a load sends progress on the
    heartbeat fd, which the supervisor takes as life up to
    `--load-deadline` (30 s), and a thread's load goes straight into the
    shared memory. So the cap went up: a cold 512 MiB load takes about
    6.5 s on the Pi and leaves about 350 MiB of the game's 1 GiB. The
    reference host drops assets over 256 MiB, so a cart with a bigger one
    plays here and not there; and the runner's int32 sizes stop at 2 GiB
    whatever the caps say. A bigger game is more entries, not bigger
    ones. `--max-entry-bytes` moves the cap.
  - 100,000 entries, the reference host's limit: the quick check under the
    supervisor's lock costs what the entry count does.
  - a 64 MiB central directory. zipfile reads the directory whole and
    keeps each entry's comment and extra field, so the entry count alone
    didn't bound the check's memory: 2,000 entries with 64 KiB comments
    took 299 MiB, and bigger ones were killed by the fetch worker's 512M
    `MemoryMax`, again on every Retry. 100,000 entries with 255-byte names
    and zip64 fields are 33 MiB.
  - One file over its cap is `file_too_large`, with its own sentence: with
    the caps raised it's the usual refusal, and a small cart with one
    300 MB video was told it was "bigger than this console allows".
  - save region 4 MiB;
  - a 256 MiB free-space reserve, on top of what's still to download.
  - Over 4 GiB a cart is zip64. The runner's miniz refused an entry whose
    offset is only in its zip64 field (as Python's zipfile writes past
    2 GiB) unless the archive reached 4 GiB past it. The fork's fix
    (`zip64-local-header-offset`) is in the pinned runner since `02efd2f`,
    and the validator, which refused those carts until then, takes them.
    Info-ZIP, Go, Java and wasmcart's own packer (yazl) use zip64 only
    past 4 GiB.
- **Threaded carts** (2026-10-08): taken, exactly as the runner runs them
  (the fork's `cart_host.cpp`, from upstream `b18d5f4`: each thread a node
  worker on one shared memory). Until then the validator refused any cart
  that imported its memory or anything from `wasi`, so the milestone 019
  worker fixes didn't reach the console. A threaded cart:
  - imports `wasi.thread-spawn` and exports `wasi_thread_start` (one
    without the other is refused, as the runner refuses it);
  - imports its memory, shared, and needn't export it;
  - has a maximum within the budget, as well as its start: a shared memory
    has to declare one, and it's what all the threads may grow it to
    (Rust's wasip1-threads target links with 1 GiB, which fits). A launch
    checks it again under the supervisor's budget.

  A cart without threads may import its memory too, shared or not (a
  wasm32-wasip1-threads build that never spawns a thread does), and its
  maximum, if it has one, counts the same way. The memory may be imported
  under any name: the runner builds it wherever the cart asks, and its
  workers pass it to every memory import. Not from `wasi` in a threaded
  cart, though: the runner gives that one `thread-spawn` alone, so the
  memory isn't there to link.

  Still refused, each a cart the runner can't run (checked against it in
  `ThreadsRealRunner`): a thread memory that isn't shared, a 64-bit one, a
  shared one with no maximum, one that starts past its maximum or goes
  past 4 GiB, and a threaded cart that defines its memory or imports it
  from `wasi`. A second memory beside an imported one is refused too,
  the console's own rule: the runner builds only the first imported
  memory (a second gets a one-page stub), and though it runs one beside
  memories the module defines (V8 has multi-memory), the budget is
  counted for one. No toolchain makes such a cart. Anything from `wasi`
  but `thread-spawn` is refused as imports from any module the runner
  only stubs are.

  The first version of this (`578fd6d`) took only `env.memory`, and only
  in a threaded cart; the review found the runner takes more, and that
  is what the user asked for. A cart that uses the rest plays here and
  not on the reference host (`CartHost.js`), which builds an imported
  memory only for a threaded cart, as `env.memory`.

  Games refused before this for their threads, or for an asset between
  256 and 512 MiB, aren't stuck: at start the supervisor puts a game
  refused by a rule since dropped or a cap since raised back to Download
  (`validate.refusal_lifted`, the way milestone 009 judged ABI refusals
  again), and the download judges it in full. One refused by today's
  rules stays refused.

  A thread's asset load sends no progress lines (milestone 019), so a
  main thread that waits on a long one is a hang at 2 s. Each thread is
  one more task under the game's `TasksMax` (64; a cart without threads
  peaks at 11 on the Pi) and, in the sim, about 9 MiB.
- **Big downloads** (2026-10-07, after the caps):
  - A cart from 32 MiB up, from a server that takes Range requests, is
    checked before its body: the quick check, reading the directory, the
    manifest and `cart.wasm` to its exports from the server, a few
    requests (`fetch.py`'s precheck). A refusal on the cart's own rules
    (a newer ABI, a file over its cap) comes before the download, not after hours of it. Damage, and
    anything odd from the server, is left to the check after.
  - Cancel keeps what was downloaded, and Resume picks it up: it's the
    console's pause. Deleting it made two presses of A on a downloading
    tile throw away up to 16 GiB, and so did a reboot, which stops the
    worker's scope beside the supervisor. Discard download, from Game
    info or the tile's Options, deletes it after a question that says how
    much. Settings > Storage shows unfinished downloads.
  - The worker's sidecar keeps the cart's hash until the supervisor's
    record of the install is on disk, so a crash between the two doesn't
    leave a restart to read the whole cart.
  - While a game launches or plays, the check after a download reads at
    8 MiB/s (a flag in the runtime directory that the worker looks at);
    at Home it goes full speed. On the Pi, cold 64 KiB reads of a
    deflated asset (as miniz inflates one, on the cart's thread):

    | Beside them | 75 MiB | 150 MiB |
    |---|---|---|
    | nothing | 0.96 s | 1.92 s |
    | a verify at full speed (~79 MiB/s) | 6.0 s | 11.9 s |
    | paced to 32 MiB/s | 1.50 s | 3.0 s |
    | paced to 16 MiB/s | 1.16 s | 2.34 s |
    | paced to 8 MiB/s | 1.07 s | 2.12 s |

    A stored 150 MiB asset (one read) took 1.69 s alone and 1.75-1.82 s
    beside any of them. Unpaced, a level's 24 MiB of deflated assets could
    miss the 2 s heartbeat. `IOWeight=` wouldn't help: the Pi's user
    manager has no io controller, and mq-deadline ignores weights. A
    16 GiB cart checked with a game in front the whole time takes ~35
    minutes (twice that after a resume, which reads it twice).
  - On the Pi (2026-10-07, runner `02efd2f`): a 6.17 GB zip64 cart served
    from the Pi itself, through the console's own download.
    - Downloaded in 333 s, at 12-21 MiB/s: the card read and wrote at
      once.
    - Checked in 84 s at full speed. While the probe game was in front
      it went at the paced rate (2% in 20 s).
    - Installed at 417 s. Launch replied in 3 ms and was running at
      3.96 s: its `wc_init` loads a 256 MiB asset cold, checked byte for
      byte.
    - It played at 60 fps with the game's memory peaking at 603 MB of
      1 GiB, and Delete freed 5.75 GiB.
    - A cancel at 1.08 GB kept the part, Download resumed it with Range,
      and Discard freed 1.25 GiB.
    - A cart that wouldn't leave the reserve free was refused in 0.17 s,
      with nothing downloaded.
    - Logs: `results/bigcart-20261007.log` on the Pi.
- **Saves:** written every 10 s if changed, on a writer thread, and on
  suspend and exit. None after a trap. A save of the wrong size is kept
  aside; the cart starts fresh and the player is told.
- **Downloads:** one at a time, in a worker at CPU weight 20 that syncs every
  4 MiB, and allowed while a game plays (0.7% cost).
- **v4 carts:** refused, from the manifest before download when it says so,
  and by the runner otherwise.
- **The on-screen keyboard:** good enough to ship in the MVP, with paste from
  a keyboard. Whether a phone flow is needed waits on timing it with a pad.
