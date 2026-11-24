# Developing games with Couchmix Launcher on the Mac

`couchmix-dev` runs your game with Couchmix Launcher while you work on it:
the dev console in Docker, which you see and play in Screen Sharing, or a
Raspberry Pi 5 or Radxa ROCK 5C on your network. You need Docker Desktop and
macOS's own `python3`; nothing else gets installed.

This is Launcher's development client. It and `couchmix-pack` stay in this
repository as the client and cartridge packer that Couchmix Studio can use for
its planned AI authoring and game-building workflows. See the
[product boundaries](../README.md#the-couchmix-products).

```
alias couchmix-dev="python3 ~/couchmix-launcher/dev/couchmix-dev"    # wherever your checkout is
couchmix-dev up
```

`up` starts the console and opens it in Screen Sharing. The first time it
builds the images, which takes a few minutes. After that, `up` takes a
couple of seconds, and it rebuilds the console from your checkout each
time, so its code is never older than your checkout. The base image,
`couchmix-sim` (Debian trixie with the libraries games run against), is
built only that first time; if yours is from before the runner's jail,
`up` says how to rebuild it. The images are arm64, as the Pi is: an Apple
silicon Mac. Click into the Screen Sharing window to type:

| Key | Launcher | Game |
|---|---|---|
| Arrows | move | d-pad (WASD too) |
| Enter | choose | Start |
| Escape | back | Home |
| F1 | Home | Home |
| Z / Space, X / Shift, C, V | | A, B, X, Y |
| Q, E | | L, R |
| Backspace | X | Select |
| Ctrl+V | paste into Add a game | |

`couchmix-dev down` stops it. Your carts, saves and logs are kept for the
next `up`. There's no sound, and pads on the Mac don't reach it: the
keyboard is player 1.

## Your game

A game is an ordinary Linux program for the console: an aarch64 executable,
dynamically linked against Debian trixie's libraries (the shared
`couchmix-1` runtime on both Raspberry Pi 5 and Radxa ROCK 5C: SDL 2.32 / SDL3,
Mesa, glibc 2.41), with `/lib/ld-linux-aarch64.so.1` as its interpreter.
Every executable and bundled `lib/*.so` must have 16 KiB-aligned `PT_LOAD`
segments (`p_align >= 16384` and `(p_vaddr - p_offset) % 16384 == 0`, which
Debian's GCC toolchain emits by default) so the same cart runs on both Pi 5's
16 KiB-page kernel and ROCK 5C's 4 KiB-page kernel. It opens one window with
SDL2, SDL3, EGL or Vulkan: the console sees its frames through those libraries'
present calls. The program may load its graphics libraries with `dlopen`;
they need not appear in its link dependencies. Bundling SDL inside an
otherwise dynamically linked engine is supported too. A fully static
executable is refused, since it cannot load the console's shim. A program
that never reaches a supported present call is ended by the launch deadline.
It needs nothing from Couchmix to build: no SDK,
no header. The console makes an SDL2 window fullscreen; with SDL3 or EGL,
ask for fullscreen yourself. Whatever app id the game gives its window
(GLFW gives none), the console makes it `couchmix-game`. No pointer shows
over it: whatever cursor the game sets, a surface or a shape, the console
sets none.

The screen is 1920x1080 on a 1080p TV and on a 4K one. A 4K TV runs at
scale 2, and the console hides the scale from the game: a fullscreen
window is 1920x1080 however the game asks for it, SDL2's and SDL3's
high-density windows, GLFW's framebuffer (Defold's, whatever its
`high_dpi`) and a winit window (Bevy's is one) included, and the TV
shows it scaled up. The console hides it in libwayland-client's calls, so a game that
speaks Wayland some other way (wayland-rs's pure-Rust backend rather
than the system one winit uses) sees the scale. Other screens are
their own size, unscaled: 1280x720 on a 720p TV. Draw at your window's
size in pixels, as SDL and GLFW say it, and the picture fills any of them.
A game that wants a 4K TV's own pixels, at four times the fill and the
memory for each buffer, says `"native_scale": true` in its manifest: it's
told of a 3840x2160 screen at scale 2, and draws at 3840x2160 if it asks
for a high-density window (GLFW does unless told not to), or at 1920x1080
if it doesn't.

A cart is a directory, a tree, with a manifest beside the program:

```
manifest.json
cover.png
bin/game          the program
lib/*.so          libraries the game ships, if any (on LD_LIBRARY_PATH)
assets/...        anything else
```

```json
{
  "couchmix": 1,
  "name": "My Game", "version": "1.0.0", "creator": "...", "description": "...",
  "cover": "cover.png", "players": 2,
  "exec": ["bin/game", "--some-flag"],
  "env": {"GAME_DATA": "/app/assets"},
  "runtime": "couchmix-1",
  "save": {"max_bytes": 67108864}
}
```

`exec` is the program, a path in the tree, then its arguments. `env`
adds environment variables, but none the console sets itself: no `LD_*`,
`COUCHMIX_*`, `XDG_*`, `MESA_SHADER_CACHE_*`, `MESA_DISK_CACHE_*`,
`MESA_GLSL_CACHE_*`, `HOME` or `PATH`, and not the `SDL_*` ones it owns.
No symlinks in the tree, and no paths out of it. The game runs in a jail:
the tree read-only at `/app`, its working directory; its saves at `/save`;
its persistent caches at `/var/cache/mesa` and `XDG_CACHE_HOME`
(`/var/cache/xdg`); a 256 MiB `/tmp`; the GPU, the pads
and sound. It starts offline by default.

To test networking, declare `net.endpoints` in the manifest, then grant
each endpoint explicitly for that launch:

```json
"net": {"endpoints": [{"host": "api.example.com", "port": 443, "proto": "tcp"}]}
```

```sh
couchmix-dev run --allow-network api.example.com:443/tcp
couchmix-dev push mygame.cmx --launch --allow-network api.example.com:443/tcp
```

Repeat `--allow-network` for every declared endpoint. The grant must match
the complete manifest policy; a changed policy requires changing the
command. A `run --watch` invocation keeps its explicit grant for rebuilds,
and a later invocation without the flag launches offline. Grants aren't
saved in the project file. The standalone runner supports the same flag:
`python3 -m runner.run CART --allow-network api.example.com:443/tcp` from
`console/`. Games use normal sockets. See [Game networking](../docs/NETWORK.md)
for DNS handling, public-address restrictions and shared-IP limitations.

The shader cache is Mesa's, kept from one launch to the next so a game
doesn't compile its shaders again at every start (in the dev console,
Defold's hello shows its first frame in 62 ms warm against 85 ms cold;
on the Pi the GPU's compiler costs more). Mesa keeps it under 128 MiB,
and the console shim withholds driver shader/pipeline cache export APIs
(`EGL_ANDROID_blob_cache`, GLES program binaries, and Vulkan
`vkGetPipelineCacheData`) so engines don't duplicate Mesa's compiled
binaries into `/save`. `XDG_CACHE_HOME` (`/var/cache/xdg`) is also
persistent across launches and shared across profiles under the same
per-game cache directory. None of it counts against `save.max_bytes`,
and removing or uninstalling the game clears it. Write nothing into
`/var/cache/mesa` yourself: past 256 MiB across the game's caches the
game is ended (`cache_too_large`) and the cache cleared.

Pads are `/dev/input/event0` to `event3`, each named for its player's
slot, so a game's pad index is the console's player number, as SDL and
GLFW (Defold) number them. The numbers follow the slots that have pads:
with slots 0 and 2 taken, the pads are 0 and 1. A pad plugged in
mid-game comes after the others, whatever its slot (SDL adds it at the
end; GLFW takes the lowest free index, and a pad that drops keeps its
own): with slots 0 and 2 playing, slot 1's pad plugged in is pad 2.

`dev/couchmix-pack DIR -o mygame.cmx` packs a tree into a `.cmx`, the one
file a console downloads. couchmix-dev packs a tree itself, so while you
work you point it at the tree.

Build in the sim image: it's Debian trixie on arm64 with the console's
libraries, and gcc, make, pkg-config and the headers for SDL2, EGL, GLES
and Wayland (`up` builds it as `couchmix-sim`). With a Makefile that
writes `cart/bin/game` from `src/`, in your game's directory:

```
couchmix-dev init --build 'docker run --rm -v "$PWD":/w -w /w couchmix-sim make' \
  --cart cart --watch "src/**/*" --watch Makefile
```

That writes `couchmix-dev.json`. The build runs on your Mac; leave
`--build` out if something else builds the cart, and the cart itself is
watched (every file in it, for a tree). `--cart` names a tree or a
`.cmx`. A tree is packed before each copy. With a build, the tree's
program isn't watched, since the build writes it; the rest of the tree
is, if your `--watch` globs take it in.

Saves: `$HOME` is the game's own save directory, kept per profile and
apart from the cart. Write saves anywhere under it (SDL's
`SDL_GetPrefPath` does). `save.max_bytes` is how much it may keep: 64 MiB
if the manifest doesn't say, 256 MiB at most, and 10,000 files and
directories at most. A
game that goes over is ended. You needn't fsync: once a save has
settled the console syncs it to the card, off the game's time, and what
the game saves as it quits is synced before the console says it ended
(up to 5 s). Write a save whole to a temporary file and rename it over
the last (Defold's `sys.save` does), so a power cut leaves one or the
other. Close game, and `run`'s restarts, send
SIGTERM, which SDL turns into `SDL_QUIT`: save then, and exit within 3
seconds. A game with no SIGTERM handler of its own would die of it on the
spot (GLFW has none: Defold's engine, many a port), so the console closes
its window instead, as a player closing it would: save as the window
closes, and exit within the same 3 seconds, or the game is killed.

Home pauses the game cooperatively in its next present (on a still screen,
its next pump of SDL's events or idle checkpoint) until Resume. If a busy
or frozen game hasn't acknowledged the pause (`S`) within 0.3 s
(`--coop-pause-fallback`), the supervisor automatically falls back to
`SIGSTOP` and mutes controller rumble (`pause_fallback`), so Home always
opens promptly and quietly and Close game recovers control. On a
cooperative pause the game's sound pauses with it: SDL2's
audio callbacks, SDL3's audio devices and OpenAL's fade out and back in,
and after Close game they stay silent while the game saves. A quit while
it plays (`run`'s restarts) fades its sound out first, so the game's own
teardown doesn't cut it off mid-wave. SDL2's queued audio
(`SDL_QueueAudio`) isn't faded: what's queued plays out. PulseAudio's
S16LE playback writes (stock Godot's audio) are faded too; the producer
waits during Home after its fade, so music stops advancing. Queued samples
drain before silence. Other PulseAudio formats and zero-copy writes, and
sound played straight to PipeWire or ALSA, aren't handled by that hook.

An engine with bundled SDL may never call the shared SDL event pump.
After its first present, a nonblocking `poll` or short `nanosleep` (at most
100 ms) called directly by the executable on either its initial main thread
or its presenting thread is also an idle checkpoint. This covers Godot's
low-CPU main loop under both single-thread (`thread_model=1`) and
separate-thread (`thread_model=2`) rendering. Background worker threads,
driver/library waits outside the executable, and long script sleeps do not
trigger cooperative checkpoints.
During a cooperative pause `CLOCK_MONOTONIC_RAW`, Godot's elapsed-time
clock, excludes the pause. Wall time and `CLOCK_MONOTONIC` stay on the
host's clock, as kernel waits and the supervisor require.

## Godot

Use a standard Linux ARM64 export with its `.pck` beside the executable;
no custom Godot or SDL build is needed. Native Wayland works with safe
main-thread rendering (`rendering/driver/threads/thread_model=1`, the
hardware-qualified default) and separate-thread rendering (`thread_model=2`,
`--render-thread separate`).
Godot 4.7.2 supports Compatibility through GLES3 and Mobile/Forward+ through Vulkan.
For example, a cart's `exec` can be:

```json
["bin/game", "--display-driver", "wayland", "--rendering-method", "gl_compatibility",
 "--rendering-driver", "opengl3_es", "--audio-driver", "PulseAudio", "--fullscreen"]
```

For Mobile or Forward+, replace the rendering method with `mobile` or
`forward_plus` and driver with `vulkan`. Disable
`rendering/rendering_device/fallback_to_opengl3` in the project when Vulkan
is required. The shim intercepts the system Vulkan
loader's exported calls and the function pointers returned by
`vkGetInstanceProcAddr` and `vkGetDeviceProcAddr`. Successful and suboptimal
presentations count as frames; failed presentations do not. Queue dispatch
stays with the loader, including when an engine uses multiple devices.

Save through `user://`, which resolves under the jail's `/save` because
`HOME` points there. On Compatibility (GLES3) and Vulkan, the console
shim keeps driver shader and pipeline binaries in Mesa's shared
`/var/cache/mesa` instead of `user://`. For Vulkan exports, enabling
Godot 4.7's Shader Baker (`shader_baker/enabled=true`) also keeps
CPU-compiled SPIR-V read-only in the `.pck` instead of `user://shader_cache`.
Handle Godot's window-close notification to save
before quitting. The console's existing close-window path delivers it.
The probe in [console/carts/godot](../console/carts/godot/README.md) is a small
exported project with graphics, controllers, rumble, audio and saves.

Stock Mobile and the requested Forward+ profile passed Pi 5 hardware checks
with simple unshaded 3D. On this V3D adapter, Godot logs that Forward+ exceeds
the texture-per-stage limit and selects its internal Mobile renderer. The
reported `render_method` remains `forward_plus`, so these runs do not qualify
the clustered Forward+ backend. The requested Forward+ vertex and simplified
per-pixel Lambert profiles also passed the complete Pi acceptance check.
Vertex lighting uses `rendering/shading/overrides/force_vertex_shading=true`,
set before renderer initialization. It changes lighting quality; the Lambert
profile disables specular, ambient light, shadow reception, and fog. See the
[probe profiles](../console/carts/godot/README.md) for reproducible exports and
measured startup behavior.

The original PBR materials still exceed the normal startup allowance on the
Pi's Mesa 26.2.2 V3DV driver. A lit Mobile material also failed to finish
within a 180-second diagnostic allowance. Both original lit scenes pass the
simulator checks. On Radxa ROCK 5C, Godot's Compatibility renderer runs on
Mali-G610 through Mesa `panfrost` (`opengl3_es`) and Mobile / Forward+ run on
`panthor` + Mesa `panvk` (`vulkan`, without proprietary `libmali`). Test each
game's materials and performance on the target hardware. Advanced Forward+
features, window resizing/swapchain recreation, separate-thread rendering on hardware,
custom Vulkan loaders, and .NET exports have not been qualified on hardware. A
separate `.pck` is limited to 512 MiB per archive entry; embedding it in
the executable also counts it against the 256 MiB executable limit.

## Pause notifications and loading

A game that wants to know of the pause, to save or to show its own menu
when it's back, can ask for a frame's notice. The console's shim exports
two functions; find them with `dlsym(RTLD_DEFAULT, ...)`, so the game
links nothing of ours and, run anywhere else, just doesn't find them
(Defold's `couchmix` extension, in the gamebox, calls a Lua listener
from them):

```c
int couchmix_pause_notice(int frames);  /* 1: a frame's notice; 0: none, as at the start */
unsigned couchmix_pause_state(void);    /* (resumes << 1) | paused */
```

With `couchmix_pause_notice(1)` (which returns 1 on the console, 0 where
nothing can pause the game) the present that Home would have stopped
returns, and the next one stops: the game has that one frame, and as
long for it as for any frame (below). More than 1 is taken as 1, so the
pause still takes hold within a frame. Read `couchmix_pause_state()` once
a frame. `paused` is set from the present that sees Home until the game
is let go: a pause is coming, and this frame is the last before it. The
count of resumes going up means a pause came and went, perhaps with no
notice (on a still screen, where it stops in SDL's pump; or from before
the game asked). `paused` cleared with the count the same means the
pause ended with no resume counted: a Resume that came before the pause
stopped the game, or Close game, before or after the stop, which closes
the window or sends SIGTERM next.

Startup and long loads: the console ends a launch (`launch_timeout`) that
shows no first frame within 15 s (`--launch-deadline`), and B cancels on
the starting screen. Once the first frame has been shown, there is no 2 s
runtime frame watchdog—running games can compile shaders or load levels for
more than 2 s without false kills. If a running game freezes, pressing Home
falls back to `SIGSTOP` after 0.3 s (`--coop-pause-fallback`) and Close
game (`SIGTERM` or window close, then `SIGKILL` after `--quit-grace`, 3 s)
recovers control. During initial launch before the first frame (or so a
Close game mid-load waits for active progress), a game that loads for
longer than 15 s can report progress about four times a second on the file
descriptor in `COUCHMIX_HEARTBEAT_FD`, each in one `write` of under 512
bytes:

```
A <load> <us> <done> <total>
```

`<load>` numbers the load, `<us>` is `CLOCK_MONOTONIC` in microseconds,
and `<done>` and `<total>` are bytes. When `<done>` advances, an initial
launch may take up to 30 s (`--load-deadline`) before its first frame. It's
optional: without it, the 15 s first-frame launch deadline applies.

A cart the console can't run doesn't start, and `run` says why.
couchmix-dev checks a tree as it packs it, before anything is copied:

```
13:02:41 can't pack cart: bad_elf (the program bin/game is built for another machine (ELF machine 62, this console is 183, aarch64))
```

The console checks each cart again when it starts it: `mygame.cmx was
refused: runtime_unsupported (built for runtime couchmix-2; this console
has couchmix-1)`, or, for a library neither the cart nor the console has,
`mygame.cmx ended before its first frame: missing_library (...)`, with
the end of the game's log. The reasons:

| Reason | What's wrong |
|---|---|
| `format_unsupported` | the manifest's `couchmix` isn't 1 |
| `runtime_unsupported` | `runtime` isn't `couchmix-1` |
| `bad_exec` | `exec` isn't a list, or its program isn't a file in the tree |
| `bad_env` | `env` sets something the console owns |
| `bad_elf` | the program (or a bundled `.so`) isn't a 16 KiB-page-aligned aarch64 ELF64 binary |
| `static_binary` | the program is statically linked |
| `bad_tree` | a symlink, or a path out of the tree |
| `save_too_large` | `save.max_bytes` is over 256 MiB, or the saves grew past it |
| `cache_too_large` | the game wrote past 256 MiB in its caches (`/var/cache/mesa`, `/var/cache/xdg`) |
| `missing_library` | the loader couldn't find a library the program needs |
| `jail_failed` | the console couldn't start the jail (the log says why) |
| `manifest_damaged`, `not_a_zip`, `zip_damaged`, ... | the manifest or the zip |

Then:

```
couchmix-dev run --watch
```

It builds, copies the cart to the console and starts it, without the
launcher in between. On every save of a watched file it builds again and
restarts the game, which writes its save first, so you carry on where you
were. In the dev console the new build is on screen within about a second
of the build finishing. A failed build prints its errors and leaves the
game running. If the game crashes, the watch says why and carries on,
and your next save starts it again. `--reset-save` starts from no save,
once a build works (the old saves are kept as `dev-<name>.reset` on the
console, in place of any kept before).

The cart is `<name>.cmx` on the console and has a tile in the library,
so you can also start it from there.

## While it runs

- `couchmix-dev logs` follows your game's log: what it prints, and the
  console's own lines about it. It moves on to each new run.
- `couchmix-dev stats` shows frames per second, frame time (p50 and p99),
  memory and the size the game draws at (`drawn at 1920x1080 on a
  3840x2160 screen at scale 2`) every second. In the dev console expect
  52-57 fps where the Pi gives 60: Docker Desktop's timers oversleep.
  Memory there is the game's resident set; on hardware it's the game's
  systemd scope, whose `MemoryMax` scales automatically from system RAM
  (`~1.2 GiB` on 2 GB boards, `~3 GiB` on 4 GB boards, and capped
  at `3.5 GiB` on 8 GB – 32 GB boards). `couchmix-dev up
  --mode 3840x2160` gives the dev console a 4K screen; its labwc scales
  the game up in software, so a game there runs slower at 4K than at
  1080p though it draws 1920x1080 either way.
- `couchmix-dev check` runs the console's own checks: a malformed cart is
  refused, Home pauses and closes a hung game so the library comes back,
  and Home pauses and resumes a game. It quits your game first. On a Pi someone
  has claimed (`console/pi/claim.sh`), the checks wait for the claim;
  `COUCHMIX_WHO=<your name on it>` lets yours through.
- `couchmix-dev push some.cmx [--launch]` copies any cart over, prepares and
  installs it durably on the console before reporting success, and with
  `--launch` starts it afterwards. Give it a tree and it packs it first. An
  identical repeat push skips re-uploading and confirms the existing install.
  A failed update leaves any previous version playable, and pushing while the
  old version is running lets that session finish on its existing tree while
  making the update ready for the next launch. `couchmix-dev run` prepares
  staged updates the same way before restarting the game.

Manually copied dev archives that were not prepared during push still validate
and install in the background on first launch, with up to 120 seconds for
preparation. Status and Cancel stay responsive. Cancellation prevents the
pending request from starting a game.
The installation uses the archive SHA-256 and installation format as its
identity. Validated installations survive supervisor restarts and Pi reboots.
An unchanged archive reuses its installed tree without extracting or hashing
its complete payload again. Packed developer launches verify file and parent
metadata on the preparation worker. Status and Cancel remain available during
that verification. Changed metadata for any installed file requires reinstallation. The game receives a read-only installed tree through
the normal jail. Its launch deadline starts when its process does.

Developer installations reside below `dev-trees/.installed-v1/`. Each archive
identity has a complete `root/`, an `installed.json` validation receipt, and a
`published.json` commit receipt. Publication follows file and parent directory
synchronization. A renamed candidate without its commit receipt requires repair.
Startup snapshots abandoned staging trees and temporary source receipts before
accepting requests. A background worker removes only that snapshot. Source
locators retain the archive digest and freshness fields, including change time.
A cancelled or interrupted request cannot publish an incomplete installation.
Existing installations remain usable if replacement runs out of storage.
Saved player data remains outside these installation directories.

Replacing an archive at the same source path retires its previous installation
after the new source locator becomes durable. Other source references, active
games, and preparation borrowers keep shared content installed. Retirement
uses a guarded trash rename; synchronization and deletion stay off the control
loop. A durable ticket records only that source's previous content identity.
Restart recovery resumes known tickets and reclaims owned abandoned trash.
A failed or cancelled locator commit keeps the previous installation usable.
Candidate ownership tickets also precede publication. Cancellation and restart
recovery reclaim unreferenced candidates through the same guarded trash path.
Referenced candidates retain their content and remove known repair leftovers.
Legacy flat developer trees lack content ownership receipts and remain preserved.
This workflow creates no new flat trees. Confirm their ownership before removal.

Supervisor `dev_install` events separate reuse, required storage, and completed
installation. Completed events record validation, hashing, extraction, file
creation, writes, and synchronization costs. Extraction reports CPU time and
compressed input bytes. These input counts describe archive content, not
physical storage reads. Reused installations report zero asset installation
bytes. The cart packer stores `.cmxbundle` files without outer ZIP compression;
the engine reads their internal chunks directly.

## On a hardware console (Raspberry Pi 5 or Radxa ROCK 5C)

Every command takes `--target console` (or put `"target": "console"` in
`couchmix-dev.json`), and `--console user@host` if it isn't
`couchmix@couchmix.local`. The user is the one the console runs as: the
supervisor's socket is in that user's runtime directory. It uses ssh, so
set up a key first; the console must be deployed (`console/pi/deploy.sh`).
`COUCHMIX_DEV_SSH`
passes ssh options, such as `-F` and a config file. `up` and `down` don't
apply: a hardware console starts at boot.

A console from the Couchmix image has no SSH until you turn on developer
mode: Settings > About, press A on the version line (the first row) 7
times, then Turn on. The TV shows a 6-digit code; with the console on
your network:

```
couchmix-dev enroll 482913
```

It finds the console over mDNS and sends `~/.ssh/id_ed25519.pub` (or
`--key some.pub`) with the code, and prints that key's fingerprint. The
TV then shows the fingerprint of the key it got: if it's the same, choose
Add key there, and the console takes that key and no other. If it isn't,
choose Don't add: something else on your network answered for the console
and has the code (anything on the network can, so the code alone can't be
trusted to bring your key). Then `ssh couchmix@couchmix.local` works, sudo
needs no password, and `console/pi/deploy.sh` works as on the dev Pi; after
a deploy (which installs the test carts) the bench does too. setup.sh
waits for developer mode's extras if they're still installing. A deploy
doesn't keep developer mode on for good there, as it does on a console
set up from Raspberry Pi OS: on a console from the image, setup.sh
leaves the bench's packages, rules and the reboot fallback's dry run to
developer mode, and turning it off still takes them away. If mDNS doesn't
find it, `--host` names it (`couchmix.local`, or its address). A code
works for 5 minutes; three wrong tries bring a new one, and the TV waits
2 minutes for Add key. Turning developer mode off on the console takes
the keys, sudo and SSH away (and the bench's extras, not what setup.sh
built: the runner's build packages stay). A console that can't reach its
screen: put the public key on the card's boot partition as
`couchmix-dev.pub` (`/boot/firmware/couchmix-dev.pub` on Pi 5, or
`/boot/couchmix-dev.pub` on ROCK 5C), and it's on at the next boot.

## Tests

```
python3 -m unittest discover -s dev/tests -v
```

The ones that need Docker skip without it. `test_tool.py` drives
`couchmix-dev` with a scratch project whose build runs in Docker, and
checks the screen over VNC; `COUCHMIX_DEV_PI=user@host` adds its checks
against a real Pi. `test_enroll.py` is `enroll`'s, against the console's
real enrolling listener on this machine and a pretend mDNS responder;
`system/sim/devmode/run.py` runs it against a console in Docker, avahi
and all.
