# Milestone 021: a runner of our own

Every game Couchmix plays is a wasmcart cart, run by wasmcart-native: an
external project carried as a fork with some 55 of our commits on it,
built with a 266 MB libnode on every Pi, sim and dev image, and pinned in
three places. The console around it doesn't care what a game is: the
launcher, the supervisor's scopes and watchdog, couchmix-input,
couchmix-bt, couchmix-system and the image stay as they are. Everything
that touches a game does: the runner's hooks, the validator, the cart
corpus, about 11k lines of tests, couchmix-dev's build flow and the docs.

Decided on 2026-10-16: wasmcart goes, and in its place comes a runner of
our own that runs native aarch64 code inside a jail. This milestone builds
the runner, the cart, the jail and the pads, moves every piece of the
console over, and takes wasmcart out. A game's network, today the runner's
domain allowlist, is the next milestone's (Future work, below): in this
one every game is offline.

## Known going in

On the dev Pi (2026-10-16): kernel 6.18 on trixie; unprivileged user
namespaces on; seccomp, with user notification; Landlock not compiled in,
so nothing here plans on it; AppArmor compiled but off. bubblewrap 0.12,
libseccomp 2.6, flatpak, podman and crun are in trixie and none is
installed. labwc 0.20.2 on wlroots 0.20.2, with the security-context
protocol compiled in. SDL 2.32.4, Mesa 26.2, PipeWire 1.4.2. The session's
runtime dir has `wayland-0` and `pipewire-0`; `/dev/dri` has `card0`,
`card1` and `renderD128`; the user is in `input`, `render`, `video` and
`audio`.

What's wasmcart's in the repo:

- the runner itself, outside the tree, and the contract the supervisor
  speaks to it: the heartbeat fd's `F`, `S`, `R`, `L`, `A`, `W`, `E` and
  `I` lines, SIGUSR1 and SIGUSR2, `--save`, `--no-net`, and the
  `wasmcart:` log lines `classify_exit` reads;
- `spike/library/validate.py` wholesale, `fetch.py`'s range precheck of
  the manifest and `cart.wasm`, and `store.py`'s ABI fields;
- the corpus: `spike/carts`, the fixtures, `carts.json`, the bench's
  generated bigload cart;
- the library, validator, fetch, dev-tool and launcher-library tests;
- couchmix-dev's build and push, and its README's "build against";
- `GPU_PROFILING_PROPOSAL.md`, and the wording of `mvp.md` and
  `launcher-features.md`.

What isn't, or barely: couchmix-system reads the runner's stamp for
About; couchmix-input loads SDL's pad mappings from the runner's source
tree; the launcher names wasmcart in a few unplayable strings and the Add
Game hint; the image builds the runner and keeps its libraries.

## The cart

`game.cmx` (the extension is a placeholder), a zip, stored or deflate,
under the validator's zip rules as today:

```
manifest.json
cover.png
bin/game          the entry point: an aarch64 ELF, dynamically linked
lib/*.so          libraries the game ships (optional)
assets/...        anything else
```

The manifest:

```json
{
  "couchmix": 1,
  "name": "Blocks", "version": "1.2.0", "creator": "...", "description": "...",
  "cover": "cover.png", "players": 2,
  "exec": ["bin/game", "--fullscreen"],
  "env": {"GAME_DATA": "/app/assets"},
  "runtime": "couchmix-1",
  "save": {"max_bytes": 16777216}
}
```

The validator's rules: `exec[0]` names a file in the tree; no symlinks
anywhere in the tree, no absolute paths, no `..`. The entry is ELF64
aarch64, dynamically linked with the Pi's `ld-linux-aarch64.so.1` as its
interpreter, and needs libSDL2 or libEGL, since the shim hooks their
present calls. A static binary has no heartbeat and is refused with a
reason that says so. `env` can't set `LD_*` or the `SDL_*` keys the runner
owns. `runtime` names the libraries the game was built against:
`couchmix-1` is Raspberry Pi OS trixie's aarch64 set, which the image pins
(SDL 2.32, Mesa 26, glibc 2.41). `save.max_bytes` defaults to 16 MiB and
is capped at 256 MiB. `net` is reserved for the next milestone: the
validator keeps it in the record as Future work defines it, and nothing
reads it yet.

Install: the library validates the zip as today. Its range precheck reads
the manifest and the entry's ELF header, so an x86 build or a static one
is refused before the download. Then it extracts the archive to
`library/<id>/root/` and deletes it; the record keeps the archive's size
and SHA-256 for identity. The tree is only ever mounted read-only.

## The jail

```
couchmix-run ROOT --save-dir DIR [--fullscreen]
```

The supervisor runs it inside its systemd scope, as it runs the runner
today. It reads the manifest, starts its watchers, and execs bubblewrap
with the game as the only thing inside:

| Inside | From | How |
|---|---|---|
| `/usr`, `/lib`, a short list of `/etc` files (`ld.so.cache`, `drirc`, `fonts`) | the host | read-only |
| `/app` | `library/<id>/root/` | read-only; the working directory |
| `/save` | `saves/<profile>/<id>/` | read-write; `HOME=/save` |
| `/tmp` | tmpfs | 256 MiB |
| `/dev` | a minimal devtmpfs | plus `/dev/dri/renderD128` only: no card node, so no KMS |
| `/dev/input` | the host | the pads; see Pads |
| `/run/user/UID/wayland-0`, `pipewire-0` | the session | the two sockets, on a fresh tmpfs runtime dir |
| `/proc` | new | its own PID namespace |
| the network | a new namespace | loopback only, and nothing on it |

User, PID, network, IPC, UTS and cgroup namespaces are all new. No
capabilities. `--die-with-parent`, `--new-session`, and a cleared
environment with only what the runner sets. A seccomp filter, built with
libseccomp and handed to bwrap as an fd, denies io_uring, ptrace, mount,
pivot_root, keyctl, userfaultfd, personality, bpf, the module calls, and
the rest of Flatpak's list.

Inside, the runner's inner half is bwrap's command: it forks the game,
relays what comes over the control pipe as signals, reaps, and exits with
the game's status.

What the runner sets: `SDL_VIDEODRIVER=wayland`;
`SDL_VIDEO_WAYLAND_WMCLASS=couchmix-game`, which is what wlrctl focuses;
`SDL_APP_NAME=couchmix-game`, which is what couchmix-system finds in
PipeWire; `SDL_JOYSTICK_HIDAPI=0`, `SDL_GAMECONTROLLER_USE_BUTTON_LABELS=0`
and `SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS=1` as today;
`SDL_JOYSTICK_DISABLE_UDEV=1` (see Pads); `LD_LIBRARY_PATH=/app/lib`;
`LD_PRELOAD=couchmix-shim.so`; `COUCHMIX_HEARTBEAT_FD`; `COUCHMIX_PLAYERS`.

The residual surface is the same as for any sandbox on this hardware: the
v3d kernel driver and Mesa behind the render node, labwc behind the
Wayland socket, PipeWire behind its socket. labwc has the security-context
protocol compiled in: the runner connects the game through a
security-context socket, so labwc hides the privileged globals (layer
shell, output management, screencopy) from it. To verify on the Pi; the
fallback is a filtering Wayland proxy.

## The runner contract

The supervisor's protocol is kept nearly line for line, moved into the
shim and the runner.

**Heartbeat.** The shim is preloaded into the game and wraps
`eglSwapBuffers`, `SDL_GL_SwapWindow`, `SDL_RenderPresent` and
`SDL_UpdateWindowSurface`. After each it writes `F <frame> <us>` to the
heartbeat fd. A game that presents nothing dies at the heartbeat deadline,
as a cart that doesn't render does today. Loading: `couchmix_loading(done,
total)` in the SDK writes the `A` line; without it the launch deadline
applies.

**Pause.** The supervisor sends SIGUSR1 to the runner. The runner writes
`S` on the control pipe; the inner half sends the game SIGUSR1; the shim's
handler sets a flag, and the game's next present call writes `S` to the
heartbeat and blocks. On SIGUSR2 it flushes SDL's event queue (the resume
input guard), writes `R`, and returns. The game's audio thread keeps
running while the frame loop is stopped, so couchmix-system fades the
`couchmix-game` node in PipeWire on `runner_suspended` and back on
`runner_resumed`; that's where the old runner's fade moves to. SIGSTOP
mode becomes `systemctl --user freeze` of the scope.

**Quit.** SIGTERM to the runner: `Q` on the control pipe; the inner half
sends the game SIGTERM; the shim's handler pushes SDL_QUIT, so the game
saves and exits as it would on a closed window. The supervisor's
`--quit-grace` and SIGKILL are unchanged. force_quit is SIGKILL to the
scope.

**Saves.** Files in `/save`. The runner watches the directory with
inotify: a close-write writes `W` on the heartbeat (a save is on disk),
and a total over `save.max_bytes` ends the game as `save_too_large`, with
an `E` line. No `--save-every`, no save region.

**Pads.** The `L` slot lines go: couchmix-input tells the supervisor about
slots itself.

**Exit.** The game's status passes through. The runner's own refusals are
a line, `couchmix-run: refused <reason>: <detail>`, and exit code 64:
`bad_elf`, `save_too_large`, `no_display`. A missing library is the
loader's message in the run log. `classify_exit` reads these in place of
the `wasmcart:` lines.

## Pads

Binding the pads' event nodes one by one keeps everything else out of the
jail, but a sealed mount namespace can't take a pad that connects
mid-game, and Home would reach the game.

So couchmix-input becomes the only reader of real pads: it grabs each one
exclusively (EVIOCGRAB) and mirrors it as a virtual uinput gamepad,
"Couchmix Pad N" for slot N, created when a pad takes the slot and removed
when it leaves. The jail gets `/dev/input`; the real nodes are there but
grabbed, so a game reads only the virtual ones. SDL inside the jail can't
get udev's hotplug events (uevents don't cross the user namespace), and
with `SDL_JOYSTICK_DISABLE_UDEV=1` it watches `/dev/input` with inotify
instead, so a pad that arrives shows up. Home never reaches the virtual
pad. Rumble comes back the other way: uinput's force-feedback upload goes
to couchmix-input, which plays it on the real pad through what it has
today (SDL, or hidraw for a Switch pad). The launcher already takes its
input from couchmix-input's socket, so it doesn't notice. Keyboards reach
the focused game through labwc, as they do today.

Task 1 binds the slotted pads' nodes directly, with no hotplug and Home
dropped in the shim's `SDL_PollEvent`; the virtual pads are task 3.

## The runtime and the SDK

Games build against trixie aarch64. The sim image is debian:trixie, so
`couchmix-dev` builds in it, and Docker on Apple silicon runs it natively;
an Intel Mac gets QEMU's speed. The image pins the libraries; a
`couchmix-2` runtime is a new image and a new manifest value.

`libcouchmix` is a convenience, not a requirement: `couchmix_loading`,
`couchmix_save_dir()`, `couchmix_players()`. A header and a small `.so`
under `/usr/lib/couchmix`, with Zig and Rust bindings of a few lines each.
Everything it does can be done with the environment alone. The network
calls come with the door.

## Tooling and the corpus

`couchmix-pack DIR -o game.cmx` writes the zip from a tree with a manifest.
`couchmix-dev init --cart` takes a `.cmx` and `push` copies one over. The
test carts in `spike/carts` become SDL2 programs in C: probe (renders,
logs input, saves a counter), hang (stops presenting), crash (segfaults on
frame 60), memhog (allocates until the cap), hello_gl (a GL ES triangle),
and a static binary for the validator to refuse. The bench's bigload cart
becomes a tree with big assets. The sweep's corpus: ports of open SDL2
games built as carts, OpenTyrian, Chromium B.S.U. and Neverball to start;
the Defold and wat carts go.

## Tasks

1. **The runner, the shim and the jail, in the sim.**
   - `runner/`, new at the top of the repo, in C with CMake: `couchmix-run`,
     outer and inner halves; `couchmix-shim.so`; the seccomp filter;
     `libcouchmix`. Built in seconds on the Pi, in the sim and in the dev
     image. No libnode.
   - probe, hang, crash, memhog and hello_gl as native carts.
   - The supervisor: `--runner couchmix-run`, a tree instead of a file,
     `--save-dir` in place of `--save` and `--save-every`, `classify_exit`
     on the runner's lines, freeze for SIGSTOP mode. The wasmcart path
     keeps working behind the old flags until task 4.
   - `spike/sim/Dockerfile` builds `runner/` and installs bubblewrap and
     libseccomp, beside the wasmcart build for now.
   - The bench's checks for first frame, pause and resume, quit with a
     save, the hang kill, the crash and the OOM kill pass against it.
   - Pads bound directly from `/dev/input`.
2. **The library and the tools.**
   - Install by extraction; the range precheck reads the ELF header.
   - `validate.py` rewritten for the tree, the ELF and the manifest; the
     zip half stays. `store.py`'s ABI fields become `runtime`; the
     unplayable reasons and the launcher's strings follow.
   - `couchmix-pack`; `couchmix-dev` on `.cmx`; the README's "build
     against".
   - The fixtures; `carts.json` rebuilt with the first ports; the sweep on
     them.
3. **Virtual pads in couchmix-input:** grab, mirror, hotplug, Home, rumble
   back; the supervisor's slots from couchmix-input; the shim's Home filter
   out.
4. **The console, and wasmcart out.**
   - The security-context socket for labwc, or the proxy if it doesn't
     hide the privileged globals.
   - couchmix-system: the pause fade in PipeWire; the runner's revision
     in About from `runner/REVISION`.
   - `setup.sh`'s runner step builds `runner/`; the image builds it at
     image time, with bubblewrap in the packages and the check updated;
     the "keep the runner's libraries" step goes, since they're the host's.
   - wasmcart out of every pin, Dockerfile, step, check, test and doc;
     `GPU_PROFILING_PROPOSAL.md` removed; `mvp.md` and
     `launcher-features.md` say cart, not wasmcart. The fork stays on
     GitHub as it is.
5. **Every suite and bench** in the sim, then on the Pi: the full bench,
   the sweep, couchmix-dev's Pi checks, a short soak. `MVP_STATUS.md`
   updated.

## Tests

- **The runner's own** (ctest): manifest parsing and its refusals, the
  bwrap argument list for a given manifest, the seccomp list, the shim's
  hooks against a stub SDL, the save watcher's cap.
- **The supervisor's:** the new lines, `--save-dir`, `classify_exit`'s
  cases, freeze.
- **The library's:** the validator and fetch suites rewritten against the
  native fixtures, including the static binary, an x86 build, a symlink in
  the tree and an `exec` outside it.
- **The walls:** a cart that tries each one and reports: reading `$HOME`
  and the library, writing outside `/save`, opening `card1`, a socket to
  anywhere, ptrace, io_uring, a keyboard's node, another slot's pad.
- **The bench** in the sim and on the Pi; the sweep; couchmix-input's
  virtual pads with the bench's uinput pad behind them, including a pad
  that arrives mid-game and rumble; a soak.

## Success criteria

- Every bench check that passes today passes against `couchmix-run`, in
  the sim and on the Pi.
- A GL program's frame rate through the jail is the same as outside it,
  on the Pi.
- A game sees nothing but `/app`, `/save`, `/tmp`, the render node, the
  two sockets and its pads: the walls test proves each one.
- A pad plugged in mid-game reaches the game; Home never does; rumble
  works.
- No wasmcart in the repo, the image or the Pi: no pin, no libnode, no
  fork build.

## Out of scope

- A game's network: Future work, below. Every game runs offline.
- Any format but ours: no Flatpak, no libretro.
- Keyboard input for games, as decided 2026-10-06.
- Intel Macs: the sim is aarch64 only.

## Future work: the network door

Kept here so the design isn't lost. The manifest declares endpoints:

```json
"net": {"endpoints": [
  {"host": "scores.example.com", "port": 443, "proto": "tcp"},
  {"host": "relay.example.com", "port": 7777, "proto": "udp"}
]}
```

Hostnames only, no wildcards, no IP literals, no localhost; port 1 to
65535; proto `tcp` or `udp`; at most 16. The consent screen lists host and
port, the store resets its answer when the list changes, and the
supervisor passes `--endpoint HOST:PORT/PROTO` only when the record's
`network` is `allow`, as it passes `--no-net` today.

With endpoints, the inner half listens on `127.0.0.1:1080` inside the jail
and speaks SOCKS5 with hostnames (`socks5h`) and HTTP CONNECT, plus the
absolute-form request `http_proxy` implies. For each request it sends
`{proto, host, port}` over a socketpair to the outer half, the gate. The
gate checks the triple against the approved list, resolves the name with
the host's resolver, connects with a timeout, and passes the connected
socket back with SCM_RIGHTS; the door relays bytes between the game's
loopback connection and it. A refusal is SOCKS5's "not allowed by ruleset"
or an HTTP 403, and a `couchmix-run: net deny` line in the run log. TLS is
the game's own, end to end. UDP is SOCKS5's UDP ASSOCIATE on the same
port, one connected host-side socket per host and port. The game gets
`ALL_PROXY=socks5h://127.0.0.1:1080` and the `http_proxy` and
`https_proxy` pair, which libcurl and most HTTP stacks honor unprompted,
and `COUCHMIX_NET` for the SDK's `couchmix_connect` and `couchmix_udp`,
which return a plain fd. A game that opens its own raw sockets reaches
nothing. Enforcement is by name: the game names the host and the gate
resolves it, so an approved CDN name doesn't open its neighbours on the
same address. With no endpoints approved there is no door, no proxy
variable and no route, which is this milestone's state for every game.

## Decided (2026-10-16)

- The runner is ours, in `runner/`, in C. No wasm.
- The jail is bubblewrap with a libseccomp filter. Landlock isn't in the
  Pi's kernel, so nothing depends on it; AppArmor can come later as a
  second layer.
- Games are ordinary SDL2 or EGL programs; the shim supplies the
  supervisor's contract; a static binary is refused.
- Pads come through couchmix-input's virtual pads. Direct binding is task
  1's stopgap only.
- Network is the next milestone. Until then every game is offline.
- `.cmx` is a placeholder name.

## To verify first

- labwc 0.20 hides the privileged globals from a security-context client.
- SDL 2.32's inotify path sees a uinput pad appear inside the jail.
- bubblewrap passes inherited fds (the heartbeat and the control pipe)
  through to its command.
- A force-feedback upload from inside the jail reaches couchmix-input.
- hello_gl's frame rate through the jail matches the same program outside
  it. Nothing in the jail should cost frames, but measure.
