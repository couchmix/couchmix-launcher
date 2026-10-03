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

Then it validates, fsyncs and renames into the library. Cancel is SIGTERM.
A failed download ends as one of a short list of kinds the launcher can
explain:
- `offline`, `host_not_found`, `publisher_unavailable`;
- `not_found`, `access_denied`, `secure_connection_failed`;
- `too_many_redirects`, `not_a_cart`, `too_large`;
- `no_space`, `interrupted` (resumable), `invalid_cart`.

**Validation** happens once, at install, with the result stored in
`game.json`; launch only checks the file's size and hash. It is standard
library only and never inflates more than the wasm prefix up to the code
section.
- **The zip:**
  - `PK\x03\x04` at offset 0;
  - no duplicate or case-colliding names;
  - stored or deflate only, no encryption;
  - declared sizes under the caps before anything is read: `.wasc` 256 MiB,
    `cart.wasm` 128 MiB, total 1 GiB, 10,000 entries.
- **The manifest:** absent is fine (defaults apply); present but not a JSON
  object means a damaged cart. An `abi` above 3 is refused: "made for a newer
  wasmcart".
- **The wasm:**
  - exports `wc_get_info`, `wc_render` and `memory`;
  - imports only from `env`, `gl`, `wasi_snapshot_preview1` and
    `wasi_unstable`;
  - no `wc_frame_yield`, no imported, shared or 64-bit memory;
  - initial memory within the budget.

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
| `cancel_download {id}` | |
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
