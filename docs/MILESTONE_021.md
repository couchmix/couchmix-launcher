# Milestone 021: a runner of our own

Networking follow-up, 2026-10-17 (updated 2026-11-24): the repository now
implements opt-in IPv4 TCP/UDP access through namespace-local nftables and
`pasta` (`passt`, replacing the initial `slirp4netns` transport).
[Game networking](NETWORK.md) describes the current code, permission
model and remaining validation. The results below record the original
native-runner milestone; they do not establish networking test results.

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
console over, and takes wasmcart out. At this milestone's completion every
game was offline; the networking follow-up below replaces the old runner's
domain allowlist with explicit endpoint grants.

## Results

Built on `claude/remove-wasmcart-couchmix-aeb552`. In short:

- Every game is a native aarch64 program in a bubblewrap jail, run by our
  own runner (`spike/runner/`: Python, and the shim in C). wasmcart is gone
  from the repo, the image and the dev Pi: no pin, no libnode, no fork
  build, and nothing on the Pi's root filesystem named wasmcart or libnode. What still names it is history, the checks that it's gone, and
  the library's handling of a wasm install from before.
- On the Pi, every bench check passes: 39 in the full run, and the two it
  skips there (`pairing`, `multi_pair`, which drive couchmix-bt's fake
  backend) in a run with that backend put in for them. probe, hello_gl and hello_sdl3 run at
  60.0 fps with vsync and no frame over 20 ms; uncapped, 624 to 638 fps.
- The cart sweep on the Pi plays all 13 carts in `bench/carts.json` as
  expected, three open SDL2 games ported from Debian among them
  (Chromium B.S.U., OpenTyrian, Neverball): each with its sound, its pad
  where it has pad code, and its saves.
- A pad's rumble from a jailed game reaches the real pad and stops within
  25 ms of a release, a pause, a quit or a SIGKILL. A pad connected
  mid-game is the game's next pad, with the real pad's name, and its
  presses reach the game; its Home pauses the game and never reaches it.
  A pad that drops pauses the game.
- The walls hold, in the sim and on the Pi (`runner/tests`, Walls). A GL
  program runs as fast in the jail as outside it, as the console runs it:
  a full-screen shader at 1920x1080, 33.6 fps launched by the supervisor
  and 33.6 fps outside the jail.

### Found on the Pi, and fixed

- **No sound in the jail.** SDL2 2.32 tries PulseAudio before PipeWire,
  then ALSA, which has no device in the jail: the probe was silent and
  the bench's audio check heard nothing (it now says how long it heard
  the tone). The jail binds PipeWire's PulseAudio socket too, which
  OpenAL (Chromium B.S.U.) needs as well.
- **couchmix-input deadlocked with a game's rumble.** python-evdev's
  `UInput` keeps a handle on the clone's own event node and closes it
  before destroying the clone; a game waiting on a rumble upload holds
  that node's lock until couchmix-input answers it. For the kernel's 30 s
  timeout couchmix-input read no pad and the next game couldn't open its
  pads. couchmix-input keeps no handle of its own; a uinput test closes a
  clone mid-upload (0.1 s, against 30 s before).
- **A stalled SD card got a paused game killed.** Under a large synced
  write an append to a log waited 3 s (9.5 s in a later run). The
  supervisor's heartbeat reader wrote each frame and event inline, so it
  stopped reading, and the watchdog killed a healthy cooperatively paused
  game as hung; couchmix-input logged each press inline, and a Home press
  reached the supervisor 11.6 s late. Both write their logs from a thread
  of their own now. Through stalls of up to 9.5 s the paused game lived
  on; `SlowLog` holds the supervisor's appends for 3 s in a test.
- **Smaller:** the supervisor never made `dev-trees/`, so no `.cmx` dev
  cart launched; the rumble test's SIGKILL reached bwrap, not the game,
  which played on outside the supervisor's sight (the supervisor kills a
  jail whose bwrap dies now); and three bench assumptions: the restart
  check compared the jail's whole command line, the profile checks took
  the console's first profile for the active one, and `couchmix-dev
  check` didn't pass the claim's name to the bench.

### Found by the sweep and the reviews, and fixed

- **Still screens.** OpenTyrian presents only when its picture changes,
  so on a still menu it sent nothing and was ended as a hang, and Home
  couldn't pause it. The shim counts pumping SDL's events as life (the
  `H` line) and pauses a game there (The runner contract).
- **Pads before the game.** Neverball opens a pad only right after
  `SDL_Init`: it started 22 ms before its clone and never had a pad.
  couchmix-input says `pads_ready` once it has made the clones, and the
  supervisor starts bwrap when their nodes are there (Pads).
- **`screen_sleep` failed in the systemd sim** (the launcher at 2.6% of a
  core while dimmed, against 1%; the code before this milestone failed it
  there too, at 1.7%). The sim's stand-in for udev ran `chgrp` and
  `chmod` over `/dev/input` ten times a second, and each fires inotify's
  `IN_ATTRIB`, which couchmix-input wakes on, even when nothing changes.
  It touches only the nodes that need it now, and `screen_sleep` passes
  there (0.0 to 0.8%); on the Pi it always did.
- **A GL program run by hand drew less.** Through `runner.run`, with no
  supervisor, the shader drew 29.5 fps where the supervisor's launch drew
  33.6. labwc maps a `couchmix-game` window below the launcher (its rule
  `Lower`), and the supervisor raises it at the first frame; by hand
  nothing does, and labwc goes on compositing the launcher over it.
  Raised 2 s in, the same run drew 33.2 over its 20 s. Neither the seccomp
  filter nor the shim nor the security context made a difference.
- **Fullscreen.** The shim made a game's own fullscreen desktop
  fullscreen, and a game that sets its viewport once (Chromium B.S.U.)
  drew in a corner; a game's own fullscreen is left alone now.
- **The supervisor's jail:** a game left by a supervisor that died before
  it knew the game's pid, a quit right after a launch (two threads read
  bwrap's info fd), a save written as the game quits (never reported),
  and lines a game could forge on its heartbeat fd (the old runner's slot
  and save lines, junk, a line with no end) are all handled, each with a
  test that failed before.

### Found with Defold, and fixed

A stock Defold 1.13.2 engine (GLFW for its window, OpenAL for its sound)
in the jail turned up three gaps that any game not on SDL has. All three
checked in the sim (`couchmix-sim:m021`, labwc 0.8.3), not yet on the Pi.

- **A GLFW window had no app id.** GLFW sets none unless the game asks,
  so Defold's window's was empty: the supervisor's focus and raise failed
  (`raise_failed`), labwc's rules for `couchmix-game` (Lower as it maps,
  no decorations) missed it, and the bench's checks for the game's window
  in front couldn't find it. The shim gives every `xdg_toplevel` the game
  makes the app id in `COUCHMIX_APP_ID`, through libwayland-client's
  `wl_proxy_marshal_array_flags`, which every request reaches by the
  library's PLT (`runner/tests`, WaylandRequests, checks the runtime's
  libwayland-client does call it so). `wlrctl toplevel list` shows
  `couchmix-game` for Defold's hello (it was empty), probe, hello_gl and
  hello_sdl3, and for probe whose SDL was told another app id.
- **OpenAL played on through a pause.** A Defold cart looping a tone,
  through OpenAL Soft's wave writer, paused 4.0 s of a 10 s run: 9.8 to
  9.9 s of tone, the pause and all. With OpenAL paused too, 5.7 to 6.0 s:
  the pause is a gap, the tone ramps down over about 40 ms to 20 to 30 ms
  of silence before it and back up after, and at the join no step between
  samples is bigger than the tone's own (0.012).
- **SIGTERM killed a GLFW game unsaved.** Close game ended Defold's hello
  40 ms after the quit, with status 143 and no `final()`. Now its window
  is closed: it ran `final()` and saved, while playing, from a Home pause
  and in a restart, ending 0.08 to 0.13 s after the quit, and no SIGTERM
  was needed. savecart (SDL) gets SIGTERM as before and saves as it quits.

A review of these fixes found five more faults, all fixed:

- The shim aborted a game at its first Home pause if it couldn't find
  OpenAL by name (a cart's own, dlopen()ed under another soname). It now
  takes OpenAL's functions from the library that made the contexts, and
  without them skips the fade.
- A pause two threads stopped in (a present on one, SDL's pump on
  another) left OpenAL at gain 0 and SDL3's devices paused after Resume.
  The first thread in fades, and the last one out resumes.
- Close game let a paused GLFW game go before its window was closed, and
  the shim faded its sound back in: 80 to 100 ms of the tone, at full,
  behind the Home menu. Now the close goes first, and a quit's sound
  stays silent: none in two runs. Defold's hello ran `final()` and saved,
  ending 0.05 to 0.08 s after the quit.
- The SIGTERM 2 s after a close killed a GLFW game still saving, where an
  SDL game has 3 s. A closed game now has the whole `--quit-grace`.
- The supervisor closed the control pipe without its lock, so a write
  could reach a closed or reused fd.

Their tests: the shim's against stubs of what a GLFW game links
(`tests/shim_native_test.c`) and of what it dlopen()s
(`tests/shim_local_test.c`), the runner's `Toplevel` (a window made as
GLFW makes one, in the jail under labwc), the supervisor's `CloseFirst`,
`CatchesSigterm` and `ControlPipeClose`. The runner's 24, the shim's five
runs (20 times over), the library's 438 (8 skipped) and the scopes' 22
pass in the sim.

A second review found one more fault and two small ones, fixed: a second
quit while a closed GLFW game saved with its window down (the power
button during Close game, B on a restart's starting screen) found no
window to close and SIGTERMed it mid-save, where now a closed game is
left to finish; the shim asked OpenAL about its contexts holding its own
device lock, which OpenAL Soft's SDL2 backend (not Debian's build) takes
in the other order; and a context destroyed mid-fade had its gain set on
the game's current context. `CloseFirst` and the shim's native test
have a test for each that failed before.

### What the old runner gave games, back

A look at what wasmcart-native's host did for a game and the runner
didn't (the gamebox's optimization review, "Runtime and host") found four
things a game lost. All four are back, checked in the sim
(`couchmix-sim:m021`), not yet on the Pi.

- **The shader cache.** The jail's cache was a fresh tmpfs at every
  launch, so every start compiled every shader. Each game now keeps
  Mesa's cache in `caches/<id>/` (The runner contract, The shader cache).
  Five cold and five warm launches each, first frame from the launch
  (median): Defold's hello 84.7 ms cold, 62.0 ms warm (11 misses, then 14
  hits); hello_gl 164.6 and 103.6 ms (6 misses, then 6 hits). That's
  llvmpipe; on the Pi it's V3D's compiler, not yet measured. The caches
  were 1.3 MiB each.
- **No pointer.** The old runner hid the cursor (`SDL_ShowCursor`); in
  the jail a game showed one. Passing the console's `XCURSOR_SIZE=1` in
  wouldn't do: GLFW draws libwayland-cursor's own arrow when it finds no
  theme, and SDL 2.32 and 3 ask labwc for a cursor shape, which labwc
  draws from its theme. The shim sets every cursor as none, both ways
  (The jail). With a cursor theme in the sim for labwc and the pointer
  moved over each game: a cursor over Defold's hello, probe, hello_sdl3
  and hello_gl before, none after. The runner's `Toplevel` test sets a
  red cursor of its own: 256 red pixels out of the jail, none in it.
- **A pad's index is its slot.** Clone nodes kept the kernel's names, and
  GLFW orders them by name. With eight other devices taking event0 to
  event7, two pads at event8 and event9 (slots 0 and 1) and event3 freed,
  slot 0's clone was event3 and slot 1's event10: Defold's gamepad 0 was
  slot 1's pad, and A's press came as gamepad 1. Named `event<slot>`
  (Pads), gamepads 0, 1 and 2 are slots 0, 1 and 2, the third a pad
  plugged in mid-game, in Defold (a debug cart logging `action.gamepad`)
  and in probe (SDL, which sorted by number, right before too).
- **Durable saves.** Neither SDL games nor Defold's `sys.save` fsync, and
  the old runner did. The supervisor syncs each settled save (The runner
  contract, Saves). Under strace (`-ff`, the fsync calls and execve),
  padlog, a Defold cart saving every second, made no fsync of its own in
  8 s; the supervisor's sync thread made 36 (its 7 saves: 7 files, 29
  directories), 1.9 ms a save (median). Frame intervals over 15 s, twice
  each: without the syncs p50 20.7 and 21.0 ms, p99 28.4 and 27.2; with
  them 20.2 to 20.9, p99 27.3 to 28.5; with each fsync made 0.5 s slower
  (2.5 s a save) 20.4 to 20.8, p99 27.5 to 29.0, and all 14 saves still
  reported (synced in 7: the ones that settled during a sync went in the
  next). With the syncs inline in the watcher, that run reported 6. Defold's hello, closed: its `final.json` settled 72 ms after
  the close, was synced 2 ms later, and then `terminated` went out.

Their tests: the shim's (a cursor set as none, a shape sent as none on
its pointer, forgotten when either goes), the runner's `Saves`,
`ShaderCache` (Mesa's real cache, misses then hits) and `Toplevel`'s
cursor, the supervisor's `SaveSync`, `ShaderCache` and a stale pad node,
couchmix-input's slot-named clones and `couchmix-pad-node` (`PadNodeTest`,
`CloneNodeTest`). The review's fixes added `SaveSync`'s game that quits
itself while its sync waits and its failed sync, `ShaderCache`'s cache
that won't go, the runner's `Saves` with directories and a failed fsync,
the walls' fallocate, and `PadNodeTest`'s lock. In the sim, after them:
the runner's 31, the shim's five runs (3 times over), the library's 451
(8 skipped), the scopes' 22 and `PadNodeTest` as root pass; on the Mac,
couchmix-input's 82 (13 skipped), the launcher's console logic (221) and
its settings (61). couchmix-input's 81 with uinput and the image's
scripts (25) passed before them; the fixes changed neither's code but
`couchmix-pad-node`. setup's calls have the pads' two new files at their
hashes now; they differed from setup.sh before this (the package list
and the pads' tmpfiles line), and still do.

### For the gamebox's Defold extension

The gamebox's `couchmix` extension for stock Defold 1.14.0 (release
logs, stats, rumble, a pause listener; the couchmix-glue prototype)
needed three things of the console. All three are in, checked in the
sim (`couchmix-sim:m021`), not yet on the Pi.

- **A pause notice.** A paused game is stopped inside its present: no
  Lua runs, and under headless labwc GLFW sees no focus change, so an
  extension never learned of a pause. The shim exports
  `couchmix_pause_notice` and `couchmix_pause_state` (The runner
  contract): a game that asks has one frame more after `S`, and can tell
  a pause coming, over, or called off. The prototype's extension,
  unchanged, on its glue cart in the jail: the listener got pause, saved,
  resume; from a second pause, pause, saved, then resume as Close game
  let it go, and `final()` saved. `S` came 40 and 42 ms after the byte.
- **Rumble that can't hold the game.** The review of the prototype found
  GLFW's `EVIOCGABS` waits on a clone's node while an upload to it is
  unanswered. couchmix-input answers uploads on a thread of its own now
  (Pads). With the real service, a stick moving at 1 kHz, uploads every
  16 ms and a second pad plugged in and out: uploads took up to 133 and
  137 ms before, 3.7 and 3.5 ms after; the game's once-a-frame input
  poll, as GLFW 3.4's, up to 9.0 and 23.3 ms before, 1.5 and 3.3 ms
  after. Without the plugging both were under 2.5 ms either way.
- **A quiet quit from play.** Close game from the Home menu was silent
  already (5120355). A quit that finds a Defold game playing (a restart,
  the dev tool's quit) wasn't: Defold deletes its OpenAL sources as it
  closes, and the alhello cart's tone ran at full level (0.216) to the
  device's close, cut off mid-wave, in both runs. The shim fades a
  playing game's sound as the `Q` comes (The runner contract, Quit): in
  three quits from play the tone ramped down over 40 ms and the last 30
  to 50 ms before the close were silent, with no step between samples
  bigger than the tone's own (0.012).

Their tests: the shim's `shim_notice_test` (the notice, the stop a frame
on, a Resume calling it off, a quit, two threads counted once) and a
quit while playing in its SDL2, SDL3 and OpenAL tests;
couchmix-input's service answering a stand-in clone's upload with its
loop not running, and `ForceFeedbackTest`, a real clone's uploads
answered while the main thread spins in Python. The uinput tests' devices
carry a tag unique to the run in their names, and in a container with a
/dev of its own the tests make their nodes, and only theirs. In the sim:
the shim's runs (10 times over), the runner's 31, the library's 453 (8
skipped), the scopes' 22 and couchmix-input's 84 as root with uinput; on
the Mac, couchmix-input's 84 (14 skipped) and the launcher's console
tests (473).

A last review found one small fault and two smaller ones, fixed.
`couchmix-pad-node`'s remove looked only at the slots' names, so a
console set up again while clones with the kernel's names (event17) were
there kept their nodes until a reboot, for the next game's jail to see;
it now takes any node with the removed device's number. A paused game's
frame before its `S` (the notice frame, or the one Home came in) was
judged by the paused 2 s, not the warmup's 15 s, so a slow one early on
was a hang; until its `S` a paused game is held to a running one's
deadline now. And a quit's `within_s` left out `--save-sync-wait`, which
couchmix-system's power-off waits by. `PadNodeTest` and the supervisor's
`PauseNotice` and `SaveSync` have a test for each that failed before.
In the sim, after them: the shim's runs (5 times over), the runner's 31,
the library's 456 (8 skipped), the scopes' 22 and couchmix-input's 85
as root with uinput; on the Mac, couchmix-input's 85 (15 skipped), the
launcher's console tests (473), couchmix-system's 303 (21 skipped) and
the image's scripts (25). setup's calls have the pad script's new hash,
and differ from setup.sh's in the package list and the pads' tmpfiles
line, as before.

### Games at 1080p on a 4K TV

Decided on 2026-10-17: a game draws 1920x1080 on a 4K TV, as the old
runner always drew, where the jail's games drew at the window's size, the
TV's 3840x2160: four times the fill and the memory for every buffer (Hush
Harbor's render scripts draw at the window's size). In couchmix, not per
game, and without a mode change at each launch, which has the TV resync
for seconds. Built on `claude/games-at-1080p`, checked in the sim
(`m5-sim:m021`, labwc 0.8.3, a 3840x2160 headless output), not yet on the
Pi. couchmix-system picks 1080p60 for any TV that has it. A 4K mode comes
from the player's choice, from a TV that lists nothing up to 1080p at
50 Hz or more and prefers 4K (rule 4), or from the dev console's `--mode
3840x2160`, and each is put at scale 2.

**The candidates, tried.** The buffers each game attached
(`WAYLAND_DEBUG`), on a 3840x2160 output:

| Game | Scale 1 (before) | Scale 2 | Scale 2, the scale hidden |
|---|---|---|---|
| SDL2 window; probe, hello_gl | 3840x2160 | 1920x1080 | 1920x1080 |
| SDL2, `SDL_WINDOW_ALLOW_HIGHDPI` | 3840x2160 | 3840x2160 | 1920x1080 |
| SDL2 in its own fullscreen at the desktop's mode; at 1280x720 | 3840x2160; 1280x720 | 1920x1080; 1280x720 | 1920x1080; 1280x720 |
| SDL3 window; hello_sdl3 | 3840x2160 | 1920x1080 | 1920x1080 |
| SDL3, `SDL_WINDOW_HIGH_PIXEL_DENSITY` | 3840x2160 | 3840x2160 | 1920x1080 |
| GLFW 3.4, as it comes | 3840x2160 | 3840x2160 | 1920x1080 |
| GLFW 3.4, `GLFW_SCALE_FRAMEBUFFER` off | 3840x2160 | 1920x1080 | 1920x1080 |
| Defold 1.14's hello, `high_dpi = 0` (GL; Vulkan the same) | 3840x2160 | 3840x2160 | 1920x1080 |
| A window of plain shm, no viewport | 3840x2160 | 1920x1080 | 1920x1080 |

- **(a) The output at scale 2.** Its logical size is 1920x1080, so labwc
  configures a fullscreen window at 1920x1080 and scales its buffer up;
  only the scale changes, so the TV doesn't resync. Alone it isn't
  enough: SDL's high-density windows and GLFW (Defold's engine, whatever
  `high_dpi` says, through wp_fractional_scale_v1) drew 3840x2160 at
  `buffer_scale` 2 or through a viewport. With the shim hiding the scale
  from the game, every one drew 1920x1080. The Qt launcher draws at the
  TV's own pixels at scale 2 as at scale 1: grim shots of home at both
  differ in 0.04% of pixels (3,123, text hinting and edge antialiasing),
  0.07% with a cover, and neither is softer.
- **(b) The shim shrinking the game's surface** (its configure halved,
  its viewport's destination, window geometry and damage doubled, in a
  copy of the shim): SDL2, SDL3, GLFW and Defold drew 1920x1080 and filled
  the screen, since each makes a wp_viewport of its own, but a window
  with none drew in the top-left quarter (lit 100%, 0%, 0%, 0% by
  quarter), and SDL2 asking for a 3840x2160 mode it no longer saw lit
  44% of the screen. Done properly the shim would make viewports itself
  and rewrite every surface coordinate both ways (regions, subsurfaces,
  pointer and touch events, sizes), which is scaling done by the shim
  instead of the compositor. Not taken.
- **(c) labwc** has no scaling of a window; its magnifier zooms the whole
  output around the pointer. Nothing there.
- **(d) A switch to 1080p while a game runs** works for every game, but
  resyncs the TV at every launch and quit, and resizes the launcher
  across each (the hands-on's launcher at 4K on a 1080p screen was that
  path). Not needed.

The cost, in the sim (llvmpipe on the Mac's 12 cores, so the ratios, not
the numbers): a full-screen shader drew 15.3 to 17.1 fps at 3840x2160 and
57 to 61 at 1920x1080. Defold's hello, vsync off: 31 fps at 4K, 64 at 4K
with the scale hidden, 77 on a 1080p output; its resident set 303 MiB at
4K and 184 MiB hidden (llvmpipe's buffers are the game's memory; on the
Pi they're the GPU's). labwc scaling the game up costs something too, and
in the sim a lot: the dev console's labwc draws with pixman, on the CPU,
and there Defold's hello, a light scene, ran 39.0 to 39.3 fps drawing
1920x1080 on the 4K screen, 54.5 drawing 3840x2160 itself (a copy with
`native_scale`, which labwc shows unscaled; 323 MB resident against 197),
and 60 on a 1080p screen. On the Pi labwc scales on the GPU, or the
display's scaler does (Left).

**What it does.**

- couchmix-system puts each output at a scale with its mode: the whole
  number of 1920x1080s the mode holds each way, at least 1 (`scale_for`):
  4K (and 4096x2160) at 2, 8K at 4, and 1080p, 1440p and 720p at 1, as
  before. The scale goes in the same wlr-randr call as the mode, so one
  commit; a mode that stays gets its scale alone (`scale_set`), with no
  modeset: a console updated while at the player's 4K, or the dev
  console's `--mode 3840x2160`, which no rule picks. A whole number,
  since wl_output tells a client a fraction as the next one up, which the
  shim couldn't divide by, and an integer scale stays sharp. Status says
  each output's `scale`.
- The shim, with `COUCHMIX_HIDE_SCALE=1` (the runner's, for every game),
  tells the game every output is at scale 1 at its logical size:
  wl_output's scale as 1 and its mode divided by the scale (held until
  the output's done, by which time the scale has come; sent again when
  only the scale changes), wl_surface's preferred buffer scale as 1,
  wp_fractional_scale_v1's as 120. It does it through the listeners a
  game gives `wl_proxy_add_listener` (by the PLT, or taken by name as
  GLFW and SDL take it) and the dispatchers it gives
  `wl_proxy_add_dispatcher` (wayland-rs's system backend, which winit,
  and so Bevy, uses); `wl_proxy_get_listener` gives the game its own
  table, or its dispatcher's data. At scale 1 it changes nothing. A game
  that speaks Wayland without libwayland-client (wayland-rs's pure-Rust
  backend) is told the truth, and so is one that binds a version whose
  events the shim doesn't know (wl_output above 4, wl_surface above 6,
  wp_fractional_scale_v1 above 1): its listener would have slots the
  shim's table hasn't.
- A cart that says `"native_scale": true` isn't hidden anything: on a 4K
  TV it's told of 3840x2160 at scale 2, and draws at 3840x2160 if it asks
  for density (an SDL2 high-density window: 3840x2160 pixels). A manifest
  field because it's the only thing of a game's the console reads before
  the game connects to the display: GLFW and SDL read the scale as they
  start, before a game's own code could tell the shim anything.
- The shim's `D` line says the size of the game's buffers when it
  changes; the supervisor puts it in status and writes it to events.jsonl
  as `drawn`, once a second at most (a change inside the second goes in
  once the second has passed, or as the game ends), and `couchmix-dev
  stats` says it with the screen from couchmix-system: "drawn at
  1920x1080 on a 3840x2160 screen at scale 2".

In the dev console at 4K: Defold's hello said `window=1920x1080` and
filled the screen (grim, lit 94 to 100% by quarter: its picture's own
dark corners); Home showed the launcher over it, Resume and Close game
worked (`final()` saved, rc 0); probe, hello_gl, hello_sdl3 and Defold's
Vulkan hello each launched, filled the screen, paused, resumed and quit.
With the game running, 4K to 1080p and back (mode and scale together, as
couchmix-system sets them) left it at 1920x1080, with no resize; 720p
made it 1280x720. The bench's checks with the Qt launcher at 4K, scale 2
(`run-checks.sh`, uinput pad): 32 passed and 9 skipped (those that need
systemd, couchmix-system or uhid), the Home and Resume ones among the
passed (`home_resume_coop`: Home to the launcher's focus 5.7 ms at p50,
Resume to the game's frame 22.0 ms).

Their tests: the shim's `shim_scale_test` (a 4K output's events as a
1080p one's, the mode held for the scale, a scale change alone, a
version 1 output and a version 5 surface left alone, a surface's and a
fractional scale, the game's own table back, a second listener refused,
a proxy gone and its address reused, by name, and the D line for shm's
and dmabuf's buffers; and with the scale shown, nothing changed); the
supervisor's `drawn` (a change within a second in status at once, in the
log a second after the last; not a frame); the runner's `Density`, in
the jail under labwc at 3840x2160 and scale 2, where a window made as
GLFW makes one is told of 1920x1080 at scale 1 (3840x2160 at scale 2 out
of the jail, and with the shim before this) and the SDL2 high-density
cart draws 1920x1080, with `native_scale` the truth and 3840x2160, and at
1080p and 720p the output as it is; the manifest's and the jail's
environment's; couchmix-system's scale for each mode, a 4K trial and its
way back in one call each, a scale alone, one put back, one that won't
apply not asked for every poll; and couchmix-dev's stats line and
couchmix-system's screen. In the
sim, after them: the shim's runs (5 times over), the runner's 36 (in
`m5-sim`, which has wlr-randr for `Density`), the library's 457 (8
skipped) and the scopes' 22; on the Mac, couchmix-system's 314 (21
skipped), the launcher's console tests (473) and couchmix-dev's offline
20. couchmix-system's `Power` failed now and then with the Mac loaded by
the sim's containers, `main`'s as well (2 of 6 runs there).

A review of the branch found one fault that mattered, three smaller ones
and a wrong sentence, all fixed:

- `drawn` in events.jsonl kept a stale size. It was written once a
  second at most, and a change inside the second was dropped: hello_sdl3
  draws 1280x720 and then, 58 ms later, 1920x1080, and the log had only
  the first. A change inside the second is now written at the
  heartbeat's first line after the second is up, or as the game ends.
- The shim hid the scale only from listeners. wayland-rs's system
  backend (winit's, and so Bevy's) takes events through
  `wl_proxy_add_dispatcher`, and a winit 0.30 window (softbuffer) in the
  jail at 4K drew 3840x2160. The shim now puts a dispatcher of its own in
  front of the game's, which changes the same events, and the winit
  window draws 1920x1080 (3840x2160 with `native_scale`). A game that
  speaks Wayland without libwayland-client (wayland-rs's pure-Rust
  backend) still sees the scale.
- A proxy at a version newer than the shim knows (wl_output above 4,
  wl_surface above 6, wp_fractional_scale_v1 above 1) got a table with
  too few slots for its events. It's left alone now.
- A proxy destroyed on one thread while another dispatched its event
  freed the shim's table under libwayland-client; ASan finds the use
  after free in `shim_scale_test`'s new case with the old shim. Wraps are
  kept now, as spares for the next proxy of their kind, and the shim's
  functions take what they need of one under its lock.
- "A 4K mode is only ever the player's choice" was wrong: rule 4 and the
  dev console's `--mode` give one too, at scale 2 the same.

New tests, each of which failed before: `shim_scale_test`'s dispatchers,
newer versions and an event of a proxy gone; `Density`'s window that
takes its output through a dispatcher (in the jail at 4K, 1920x1080 at
scale 1, where the old shim told it 3840x2160 at scale 2); and the
supervisor's `test_the_size_the_game_draws_at` and
`test_the_last_size_a_game_draws_at_is_written_as_it_ends`. In the sim,
after them: the shim's runs (5 times over), the runner's 36 (`m5-sim`),
the library's 458 (8 skipped) and the scopes' 22; on the Mac, the
runner's 36 (13 skipped). In the dev console at 4K, scale 2: probe,
hello_gl, hello_sdl3, the density cart, the gamebox's Defold hello (GL
and Vulkan) and Hush Harbor's thief study each drew 1920x1080 and
covered the screen (every quarter of a grim shot changed from the
launcher's), and hello_sdl3's events.jsonl had 1280x720, then 1920x1080.
Mid-game, 4K, 1080p, 4K, 720p, 4K, 4K at scale 1 and the scale alone
back to 2 gave 1920x1080, 1920x1080, 1920x1080, 1280x720, 1920x1080,
3840x2160 and 1920x1080, each change in the log (hello_sdl3, Defold GL
and Vulkan, the density cart). The winit cart presents with shm, so the
supervisor sees no frame and ended it at the launch deadline, but it
said 1920x1080 at scale 1 before that, and so did its `drawn`.

### What ran

In the sim (Docker on the Mac, the `:m021` images) and on the Mac:

| Suite | Where | Result |
|---|---|---|
| The runner: manifest, ELF, the jail's arguments, exits, the security context, the walls | `couchmix-sim` | 21 |
| The shim, against stub SDL2 and SDL3 | `couchmix-sim` | ok, ok |
| Library, whole (`run-library-tests.sh`) | `couchmix-sim`, no network | 426 (8 skipped: TasksMax's, which need a user manager and run in the next row) |
| Scopes (`run-scope-tests.sh`): the TasksMax tests, the real jail at its limit, and boot | `couchmix-sim-systemd` | 22 |
| couchmix-input; with uinput | the Mac; `couchmix-sim`, `/dev` | 78 (9 skipped); 78 |
| couchmix-system | the Mac | 302 (21 skipped) |
| Launcher logic; its UI suites | the Mac; `m5-sim` | 560; 407 |
| The launchers' library end to end, real jail: Qt; stand-in | `m5-sim`; `couchmix-sim` | 11; 8 |
| The bench's tools (soak, sweep, task count, claim) | the Mac | 161 (3 skipped) |
| couchmix-dev: offline; the sim; a fake Pi | the Mac; Docker | 28; 12; 6 |
| The image's pipeline; setup's calls | the Mac; Docker | 26; both as written down |
| The cart sweep, uinput pad | `couchmix-sim` | the 13 carts as expected |
| The bench, uinput pad: Qt launcher; stand-in | `m5-sim`; `couchmix-sim` | 31 (`home_resume_sigstop` failed once, then passed three reruns); 21 |
| The bench under systemd, uinput pad, the Qt launcher and couchmix-system (`systemd-run-checks.sh`) | `m5-sim-systemd` | 39 passed, 2 skipped (no uhid, no nmcli in the sim) |

On the Pi (Raspberry Pi 5, trixie, labwc 0.20.2), the console deployed
from this branch. The bench's `pairing` and `multi_pair` drive couchmix-bt's
fake backend, which the Pi doesn't run (its own is BlueZ's), and so are
skipped in the full run, as in milestones 015 to 018's Pi runs; they
passed in a second run with couchmix-bt on its fake backend for them
(then back on BlueZ), and in the sim with both launchers.

| Check | Result |
|---|---|
| The bench's checks (`pi/run-milestone.sh`, uinput pad) | 39 passed, 2 skipped (pairing, multi_pair) |
| The pairing checks, couchmix-bt on its fake backend | `pairing`, `multi_pair`, `no_discovery`, `pad_lost_pairing`, `pad_silent_pairing` passed |
| Perf, 20 s each, vsync / uncapped | probe 60.0 / 624 fps, hello_gl 60.0 / 632, hello_sdl3 60.0 / 638; no frame over 20 ms |
| Audio over five pauses | cooperative: the tone 9.5 s, five gaps, no pops; SIGSTOP: five gaps, 9 pops (a stopped stream, as before) |
| The cart sweep (`--sound pipewire`, uinput pad) | 13 as expected |
| `rumble_pi_test`, `pad_lost_pi_test`, `slots_more_pi_test`, `switch_rumble_pi_test`, `pad_test_rumble_pi_test` | all passed |
| `library_pi_test` | savecart installed in 0.7 s, its save in its directory; hello_gl 60 fps alone and during a 200 MB download |
| `couchmix-dev`'s Pi tests (`test_tool.OnThePi`) | 4 passed; an edit on screen 1.09 s after the save |
| `pad_midgame_pi_test.py`: a DualShock 4 connected while probe4 plays | the game's pad 1 ("PS4 Controller"); A and B reach it; Home pauses it and never reaches it |
| The walls (`runner/tests`, Walls) | passed |
| A full-screen shader at 1920x1080, vsync off | 33.6 fps outside the jail, 33.6 through the supervisor; by hand through `runner.run`, 29.5 left below the launcher and 33.2 raised 2 s in |
| The soak, 30 min, periodic actions six times as often (`--scale 6`) | 0 failed of 329 actions: 24 launches, 88 Homes (p50 22.6 ms, p95 36.2 ms), 52 resumes, 14 pad replugs in and out of games, 7 cart churns, 4 launcher kills and a supervisor kill with a game running, reaped |

### Left

- **A game's network** was deferred from these runs. The follow-up now
  implements it; see [Game networking](NETWORK.md) for validation status.
- **Games at 1080p on a 4K TV, on the Pi** (above): with the player's 4K
  kept in Settings, `wlr-randr` says scale 2 and system.jsonl has the
  `mode_set` with `scale: 2` (no second modeset, the TV not resyncing
  again); the last `drawn` in events.jsonl is 1920x1080 for probe,
  hello_gl, hello_sdl3, a Defold cart (GL and Vulkan) and a port; frame
  times at 4K, hidden and with `native_scale`, against 1080p, for a light
  game (hello) and a heavy one (Hush Harbor), and whether wlroots 0.20
  scans the 1920x1080 buffer out with the display's scaler or composites
  it (labwc's debug log, or its frame times); the launcher's text and
  covers at scale 2 by eye on the TV, and a trial of 4K and its way back
  from Settings; the same with labwc 0.20.2's wl_compositor version 6
  (preferred buffer scale, which the sim's 0.8.3 doesn't have).
- **The three fixes found with Defold, on the Pi** (above): the app id
  with labwc 0.20.2, OpenAL paused on PipeWire, and the close.
- **The four the old runner gave, on the Pi** (above): the shader cache's
  cold and warm first frames on V3D (GL and Vulkan), no cursor with the
  CEC pointer, `couchmix-pad-node`'s `event<slot>` nodes from udev with
  two real pads and a Defold cart, and the save syncs' cost on the card.
- **Not closed, still SIGTERMed:** a game left running by a supervisor
  that died (the next one's `reap_stale`: a paused one couldn't be let go
  to see a close, its control pipe went with the supervisor), and a game
  ended for `tasks_max`. A GLFW game dies of either unsaved.
- **A game that pauses its own OpenAL device** is resumed by Resume all
  the same (OpenAL can't say a device is paused). None we have does.
- **The bench can't time a Home through a big synced write:** it syncs
  the supervisor's log before it reads events, and that waits for the
  card. The launcher, couchmix-system and couchmix-bt now write their
  logs from a thread of their own too, as the supervisor and
  couchmix-input do, but that came after the Pi's runs above and hasn't
  been on the Pi.
- **A game's writes have no I/O priority:** the user manager isn't given
  the io controller. A save over its cap is caught by polling, a few
  times a second, so a fast burst can overshoot by tens of MB.
- **The ports:** Debian's Chromium B.S.U. has no pad code, and OpenTyrian
  saves while it plays but not as it quits; both are the games' own.
- **The soak's two flags, explained** (in a session of their own).
  Neither is the runner's.
  - **Home under the soak** was 36.2 ms at p95, against the soak's 30 ms
    limit. Of it, couchmix-input, the supervisor's pause and the
    launcher's raise take 2.5 ms (p95 3.5); the rest is the launcher's
    paint. Its first frame waits for labwc's first frame after the raise:
    after the soak's long plays (3 to 71 s) that frame comes 5.4 to 7.5 ms
    late, somewhere in labwc, wlroots or the kernel; and in 12 to 15% of
    Homes the game's frame lands in the raise's 2.5 ms and Home waits a
    refresh more. With short plays, as the bench's, Home is 15.4 ms (p50)
    and 22.4 ms (p95). Finding what makes labwc late, and a resident
    focus helper in place of the wlrctl run per Home, are follow-ups.
  - **The supervisor SIGKILLed as it started** was a kernel bug.
    `systemctl kill -s KILL` writes the unit's `cgroup.kill`, and since
    kernel 6.14 a process systemd starts into that cgroup afterwards is
    killed as it's born; with `RestartMode=direct` systemd sometimes
    restarts into the old cgroup. It's fixed upstream (`8e3599202166`, for
    7.3), not in the Pi's 6.18.50. On the Pi a probe was killed at birth
    after every `cgroup.kill`, and a unit with the supervisor's settings
    lost a start after 1 of 30 kills, none without `RestartMode=direct`.
    Nothing on the console writes `cgroup.kill`, so a real crash can't
    meet it. The soak, the bench and the tests that kill a unit now kill
    its main process only (`--kill-whom=main`), as a crash would.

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
is capped at 256 MiB. `net.endpoints` declares up to 16 exact host, port
and transport entries. Shared validation canonicalizes them and computes
a policy hash. The launcher displays those endpoints and asks for consent;
the supervisor enables networking only for a matching committed grant.
The older `domains` field remains empty. See [Game networking](NETWORK.md)
for the full declaration and consent contract.
`native_scale` (true or false, default false; added 2026-10-17, Results)
says the game is to be told of a 4K TV as it is, not as a 1920x1080 screen.

Install: the library validates the zip as today. Its range precheck reads
the manifest and the entry's ELF header, so an x86 build or a static one
is refused before the download. Then it extracts the archive to
`library/<id>/root/` and deletes it; the record keeps the archive's size
and SHA-256 for identity. The tree is only ever mounted read-only.

## The runner's parts

Decided on 2026-10-16, while building it:

- **`spike/runner/`, in Python**, beside `spike/library/`: `manifest.py`
  (the manifest and the program's ELF header, shared with the validator),
  `jail.py` (the bwrap command line, the seccomp filter from
  `python3-seccomp`, the game's pid) and `run.py` (`couchmix-run`, the same
  jail from a shell, for tests and developers). The supervisor builds the
  jail itself and runs bwrap in the game's scope; there is no runner
  process between them.
- **`couchmix-shim.so`, in C** (`spike/runner/shim.c`), the one compiled
  piece: it has to be loaded into the game's own process.
- **No inner half.** bwrap's `--info-fd` gives the host pid of the jail's
  first process, and the game is its only child, so the supervisor
  signals the game directly.
- **No SDK, no library, no header.** A game needs nothing from Couchmix to
  build. The one thing it may do is report load progress, and, finding
  the shim's two functions by dlsym, ask for a pause notice (The runner
  contract).

## The jail

The supervisor (or `couchmix-run`) runs bubblewrap inside the game's
systemd scope, as it ran the old runner, with the game as the only thing
inside:

| Inside | From | How |
|---|---|---|
| `/usr`, `/lib`, a short list of `/etc` files (`ld.so.cache`, `drirc`, `fonts`) | the host | read-only |
| `/app` | `library/<id>/root/` | read-only; the working directory |
| `/save` | `saves/<profile>/<id>/` | read-write; `HOME=/save` |
| `/var/cache/mesa` | `caches/<id>/` (a dev cart's `caches/dev-<name>/`) | read-write: Mesa's shader cache, kept between launches |
| `/tmp` | tmpfs | 256 MiB |
| `/run` | tmpfs | 16 MiB |
| `/dev` | a minimal devtmpfs | plus the GPU's render nodes and the display's card node (below) |
| `/dev/input` | `/dev/couchmix-pads` | the game's pads alone: clones of the real ones (Pads) |
| `/run/user/UID/wayland-0` | a security context's socket | the game's own, made for it (below) |
| `/run/user/UID/pulse/native` | the session's `pipewire-pulse` | read-only, on the jail's `/run` tmpfs: the sole `couchmix-1` audio socket (below) |
| `/sys/dev/char`, `/sys/devices`, `/sys/class/drm`, `/sys/bus/platform` | the host | read-only: Mesa finds the GPU through them |
| `/proc` | new | its own PID namespace |
| the network | a new namespace | loopback only by default; approved launches add TAP, managed DNS and a destination firewall |
| `/etc/resolv.conf` on approved launches | runner-generated file | read-only; points at the managed resolver on `127.0.0.53` |

User, PID, network, IPC, UTS and cgroup namespaces are all new, and a
nested user namespace is refused (`--disable-userns`). No capabilities, a
cleared environment with only what the runner sets, and the jail's own
root read-only. A seccomp filter (python3-seccomp, handed to bwrap as an
fd) denies io_uring, clone3, ptrace, mount and the new mount calls,
unshare and setns, keyctl, userfaultfd, bpf, perf_event_open, the module
calls, the clock, TIOCSTI, any persona but the default, clone with
CLONE_NEWUSER, and fallocate with `FALLOC_FL_KEEP_SIZE` (blocks past a
file's size, which the save and cache caps wouldn't see). The supervisor's jails don't die with it
(`--die-with-parent` is `couchmix-run`'s alone): as with the old runner,
the next supervisor SIGTERMs a game left behind so it saves, and SIGKILLs
it 3 s later.

**The GPU.** Every render node, and the card nodes that drive a display.
On the Pi 5 Mesa renders on v3d's render node through the display's card
(vc4, its kmsro driver); with the render node alone it fell back to
llvmpipe: 4 fps against 34 on the GPU. labwc is that card's DRM master,
and a client that didn't open it first can't become master, so a game
can't set modes or take the screen. v3d's own card (card0) has no display
and no master, and a game could become it: it's left out.

**Wayland.** The game's `wayland-0` is a socket the runner makes for it
through labwc's `wp_security_context_manager_v1` (`spike/runner/wayland.py`,
a few messages in the wire format), and closes when the game ends. labwc
then keeps the privileged protocols from it: screen capture
(`zwlr_screencopy`, `ext_image_copy_capture`), a virtual keyboard and
pointer, layer shell (drawing over the launcher), other windows'
management, output configuration and power, gamma, the clipboard of
others (data control), session lock, DRM leases and input methods. A
game gets what an app needs: `wl_compositor`, `xdg_wm_base`, `wl_seat`,
`wl_output`, dmabuf and the like. Checked on the Pi and in the sim
(`runner/tests/test_runner.py`). A compositor that won't make one is a
`jail_failed` launch, not a plain socket.

**Audio.** `pulse/native` (served by the session's `pipewire-pulse`) is
the sole supported audio socket in `couchmix-1`: SDL2, SDL3, OpenAL Soft
and `libpulse` clients all connect through `pulse/native`. Raw
`pipewire-0` (and `/etc/pipewire`) is omitted from the jail for PipeWire
graph isolation and so every audio path stays under the shim's Home-menu
pause and fade (`shim.c` and `shim_pulse.c`). `libpipewire-0.3-0t64`
remains installed in the host runtime image so `libsdl3-0` and
`libopenal1` resolve their `DT_NEEDED` symbols at load time before
falling back cleanly to `pulse/native`.

The shim is bound at `/run/couchmix/couchmix-shim.so`. What the runner
sets: `SDL_VIDEODRIVER=wayland`;
`SDL_VIDEO_WAYLAND_WMCLASS=couchmix-game`, which is what wlrctl focuses,
and `COUCHMIX_APP_ID=couchmix-game`, which the shim gives every window
the game makes, SDL's or not (GLFW sets no app id), so labwc's rules and
wlrctl find a GLFW game's window too; `COUCHMIX_HIDE_CURSOR=1`, for
which the shim sets every cursor the game sets as none;
`COUCHMIX_HIDE_SCALE=1`, unless the manifest says `native_scale`, for
which the shim tells the game every output is at scale 1, at its logical
size (a 4K TV at scale 2 is a 1920x1080 screen: Results, Games at 1080p on
a 4K TV);
`MESA_SHADER_CACHE_DIR=/var/cache/mesa` and
`MESA_SHADER_CACHE_MAX_SIZE=128M` (the game's shader cache, below);
`SDL_APP_NAME=couchmix-game`, which is what couchmix-system finds in
PipeWire; `SDL_JOYSTICK_HIDAPI=0`, `SDL_GAMECONTROLLER_USE_BUTTON_LABELS=0`
and `SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS=1` as today;
`SDL_JOYSTICK_DISABLE_UDEV=1` (see Pads); `LD_LIBRARY_PATH=/app/lib`;
`LD_PRELOAD` the shim; `COUCHMIX_HEARTBEAT_FD`, `COUCHMIX_CONTROL_FD`,
`COUCHMIX_SAVE_DIR`, `COUCHMIX_SAVE_MAX`; `COUCHMIX_FULLSCREEN=1` with
`--fullscreen` (a window the game opens is made desktop fullscreen, unless
it asked for fullscreen itself: then its own mode, which SDL scales to the
screen). From its own environment it passes on the `SDL_`,
`MESA_`, `LIBGL_`, `GALLIUM_`, `EGL_` and `LC_` keys it doesn't own, `LANG`
and `TZ`; `SDL_DISKAUDIOFILE` (the sweep's) is bound in and rewritten.

The residual surface is the same as for any sandbox on this hardware: the
v3d and vc4 kernel drivers and Mesa behind the GPU's nodes, labwc behind
the Wayland socket, PipeWire behind its socket (a game can record what
the console plays, and play into it). `/proc`'s global files, the Pi's
serial in `/proc/cpuinfo` among them, are the jail's to read, as in
Flatpak.

## The runner contract

The supervisor's protocol is kept nearly line for line. What the old
runner did, the shim and the supervisor now do.

**Heartbeat.** The shim wraps `eglSwapBuffers`, `SDL_GL_SwapWindow`,
`SDL_RenderPresent` and `SDL_UpdateWindowSurface[Rects]`. Before the first
frame it writes `I 1 <save max> <us>` (the "loaded" the launcher clears its
window on), then after each frame `F <frame> <us>`. A game that presents
only when its picture changes (a menu waiting for a key) is alive while it
pumps SDL's events: the shim also wraps `SDL_PollEvent`, `SDL_PumpEvents`
and `SDL_WaitEvent[Timeout]` (their waits taken a quarter second at a
time), and sends `H <frame> <us>` half a second after its last line. A
game that does neither, stuck in its own code, dies at the heartbeat
deadline, as a cart that didn't render did. (OpenTyrian, in the sweep, was
ended as a hang on its still menu until the pump counted.) `D <w> <h> <us>`
says the size of the game's buffers when it changes (a cursor's and a
single pixel's left out): not life, but a `drawn` event and the status's
`drawn`, which `couchmix-dev stats` shows.

**Load progress.** A game may write `A <load> <us> <done> <total>` to
`COUCHMIX_HEARTBEAT_FD` while it loads without presenting, about four
times a second, in one `write` of under 512 bytes: the supervisor reads it
as it read the old runner's. Without it the launch deadline applies before
the first frame, and the heartbeat deadline after.

**Pause.** The supervisor writes one byte to the control pipe
(`COUCHMIX_CONTROL_FD`): `S`. A thread in the shim reads it, and the
game's next present blocks there (on a still screen, its next event pump
does, when nothing has been presented for 0.1 s): `S <frame> <us>` on the heartbeat, then
`P <frame> <us>` every half second while it waits, so a paused game still
shows life. SDL's events are pumped while it waits, and an SDL_QUIT
(SIGTERM) lets it go. `R` lets it go too, and `R <frame> <us>` goes out.
Input needs nothing here: couchmix-input let the game's pads go at the
pause (Pads). The shim fades SDL2's audio callbacks out at the pause and
in at the resume, and doesn't call a paused game's callback (queued audio
just drains); SDL3's devices have their gain ramped, then are paused, and
so are OpenAL's (Defold's sound, Chromium B.S.U.'s), by their contexts'
listener gain, then `ALC_SOFT_pause_device`: OpenAL mixes on a thread of
its own, and played on through a pause until it was paused too. The
shim takes OpenAL's functions from the library whose `alcCreateContext`
made the contexts (a cart may bring its own); without them OpenAL plays
on. A pause two threads stop in (a present on one, SDL's pump on
another) fades once, and resumes once both are let go.

**The pause notice.** A game may ask for a frame's notice of a pause
(Defold's `couchmix` extension does, for a Lua listener): the shim
exports `couchmix_pause_notice(frames)` and `couchmix_pause_state()`,
which a game finds with dlsym and doesn't link. Asked with 1, the
present that sees the `S` lets the game go on, and the next one stops
it, so `S` still goes out within a frame; more than 1 is 1. Until the
game's `S` line, the supervisor holds a paused game to a running one's
deadline (the launch's 15 s in the warmup), not the paused 2 s: the
notice frame, or the one Home came in, is still a frame.
`couchmix_pause_state()` is `(resumes << 1) | paused`: paused from that
present until the game is let go, and the pauses it came back from (a
quit isn't one), counted once though two threads stopped. A pause on a
still screen stops in SDL's pump with no notice frame, but shows in
both. dev/README says how a game reads them.
SIGSTOP mode stops the game's whole process group (bwrap's, which the game
stays in). With the supervisor gone, the shim's heartbeat stops rather
than the game dying of SIGPIPE, so the next supervisor can SIGTERM it.

**Quit.** SIGTERM to the game's pid, and `Q` on the control pipe, which
lets a paused game go; its sound, faded at the pause, stays silent while
it saves. A game playing when the `Q` comes (a restart, the dev tool's
quit) has its sound faded out then, by the shim's control thread, and
left silent: Defold's engine deletes its OpenAL sources as it closes,
about 0.1 s after its window is, and cut the tone off at full level
(OpenAL Soft's wave writer, the alhello cart: full level to the device's
close); faded, the last 30 to 50 ms before the close are silent. SDL turns the SIGTERM into SDL_QUIT, so the game saves and
exits as it would on a closed window. A game with no SIGTERM handler
(GLFW has none, so Defold's engine) died of it at once, unsaved: for one
whose `/proc` status says it doesn't catch SIGTERM, the supervisor closes
its window instead (wlrctl's foreign-toplevel close, by the app id the
shim gives it), then writes the `Q`, and it ends as on any close. If
wlrctl can't close it (no window yet, no answer in 1 s), the game gets
SIGTERM as an SDL game does. The supervisor's `--quit-grace` and SIGKILL
are unchanged for both: a game closed and still there is killed as a
quit, "did not close within 3.0s", since a game may take no notice of a
close. The SIGKILL goes to the jail's first process, which takes every
process in the jail with it.

**Saves.** Files in `/save`, which is `saves/<profile>/<id>/` (a dev
cart's `dev-<name>/`). The supervisor looks at the directory a few times a
second: a change that has settled is a `saved` event, and a total over
`save.max_bytes` (or more than 10,000 files and directories) ends the
game as `save_too_large`. The cap counts sizes as `stat` gives them, so
the jail's seccomp filter refuses blocks past a file's size (fallocate's
`FALLOC_FL_KEEP_SIZE`); what's written between two looks, and space a
deleted file still open holds, go past it until the game is ended. Each save that settles is synced, as the old runner
synced its saves on a thread of its own: the files that changed, then
their directories, each opened with no symlink followed, by a thread of
the supervisor's beside the watcher (`save_synced` in events.jsonl), so
the game never waits for the card and the watcher never waits for a sync.
What a game saves as it quits is synced before `terminated`, or
`--save-sync-wait` (5 s) after it exits if the card is slower
(`save_sync_late`). Meanwhile the game, gone, is left alone: a game that
quit on its own isn't a `hang` at the heartbeat's deadline, nor one that
obeyed Close game a `quit_timeout` at `--quit-grace`. Clear save moves
the directory aside, as it moved the file.

Save fingerprints include device, inode, and change time. Atomic replacements
still require synchronization when size and modification time remain unchanged.
The `save_sync_phase` events identify each file, directory, or profile sync by
launch, worker thread, sync request, operation, and monotonic time. Error records
retain the filesystem error number. Relative paths have bounded text and a full
path digest.

Each sync emits at most 128 phase records. Its latest progress and last 16
records remain readable while the worker waits. Diagnostics report dropped
records and observer failures explicitly. `save_synced`, `save_sync_failed`,
and `save_sync_late` include that bounded progress snapshot. Observations never
replace the required file and directory synchronization or extend lifecycle
deadlines.

**The shader cache.** Caches aren't saves: `XDG_CACHE_HOME` is in `/tmp`.
Mesa's shader cache is the game's own, though, kept between launches as
the old runner's was: `caches/<id>/`, bound at `/var/cache/mesa`, with
`MESA_SHADER_CACHE_DIR` there and Mesa's size at 128 MiB. It isn't in the
save space, isn't synced, and the profiles share it; uninstall and remove
clear it, and reconcile clears one whose game has no tree (or whose dev
cart is gone). There's no cap across games: each is a few MiB in
practice (1.3 MiB for Defold's hello), at most Mesa's 128 MiB, and goes
with its game, as the game's tree does. Settings' storage page shows
their total (`caches_bytes`, "Game caches"). A manifest can't set
`MESA_SHADER_CACHE_*`, `MESA_DISK_CACHE_*` or the old names,
`MESA_GLSL_CACHE_*`. Nothing but Mesa should write there, and Mesa keeps
under its size, so past 256 MiB (or 10,000 files and directories,
counted as saves are) the game is ended as `cache_too_large`, the
console's card being filled where nothing counts it, and the cache is
cleared.

**Pads.** The `L` slot lines go: couchmix-input tells the supervisor about
slots itself.

**Exit.** bwrap exits with the game's status, a signal as 128 plus its
number. `classify_exit` reads the loader's "error while loading shared
libraries" (`missing_library`) and bwrap's own failures (`jail_failed`)
from the run log, in place of the `wasmcart:` lines.

**Refusal reasons**, the library's and the supervisor's, which the launcher
has a sentence for. The zip's stay as they are (`not_a_zip`,
`zip_damaged`, `zip_ambiguous`, `zip_unsupported`, `too_large`,
`file_too_large`, `manifest_damaged`). New: `format_unsupported`,
`runtime_unsupported`, `bad_exec`, `bad_env`, `bad_elf` (not an aarch64
ELF64), `static_binary`, `no_present` (links none of SDL2, SDL3, EGL or Vulkan),
`bad_tree` (a symlink, or a path out of the tree), `save_too_large`,
`cache_too_large` (a kill, never a refusal), `missing_library`,
`jail_failed`. Gone: `abi_unsupported`, `abi_too_new`,
the `wasm_*` reasons, `no_wasm`, `save_invalid`, `bad_net_domains`.

## Pads

couchmix-input is the only reader of the real pads, and gives a game its
own (`spike/input/virtualpad.py`): for each player slot, a uinput clone of
the real pad in it, with its name, bus, vendor, product, version, buttons
and axes, so the game's SDL takes it for that pad (the same mapping, the
same type and button pictures, its name). Each clone is made as the game
launches, in slot order, which is the order SDL numbers them in, and
before the game starts: couchmix-input says `pads_ready` once it has made
them, and the supervisor starts bwrap when their nodes are in
`/dev/couchmix-pads`, or after `--pads-wait` (1 s) without them. A game
that looks for pads only as it starts (Neverball, at `SDL_Init`) missed
its pad otherwise: it started 22 ms before its clone. While the
game has the pads (launching, running) couchmix-input passes the real
pad's raw input on to its clone, Home taken out; at a pause it lets
everything on the clones go and passes nothing on, so the game finds
nothing held when it resumes and stale input can't reach it. A pad that
drops keeps its slot and its clone (the game pauses, as before: couchmix-input
says which slot, since a pad that joined mid-game has one only it knows), and takes
it again when it's back; a new pad takes the next free slot and a clone of
its own. Rumble comes back the other way: a game's force-feedback upload
and play on a clone reach couchmix-input, which drives the real pad's
motors as it does for the launcher (SDL, or hidraw for a Switch pad).
It answers the uploads on a thread of its own (`ForceFeedback`): an
upload holds the game's thread (SDL's rumble is the game's main
thread's) and the clone node's lock, which the game's next read of the
pad waits on (GLFW's `EVIOCGABS` after each report), so it mustn't wait
behind couchmix-input's loop. Answered from the loop, with a second pad
plugged in and out every second (SDL opening it, its clone made), a
game's uploads every 16 ms took up to 133 and 137 ms in two 20 s runs in
the sim (p99 11.7 and 11.3 ms); from their own thread, up to 3.7 and
3.5 ms. What the game plays goes back to the loop for the motors.
couchmix-input recognizes its clones by their phys, `couchmix/padN`, and
never opens them: SDL would upload a rumble effect to one, which only
couchmix-input could answer.

A clone's node is made again in `/dev/couchmix-pads`
(`spike/pi/udev/71-couchmix-pads.rules` and `couchmix-pad-node`, run by
udev as root; couchmix-input makes it itself when it's root, as in the
sim), and that directory is the jail's `/dev/input`: a game never sees a
real pad or a keyboard, and SDL's inotify (`SDL_JOYSTICK_DISABLE_UDEV=1`:
no uevents cross the user namespace) sees a clone arrive. The node is
named for the clone's slot, `event<slot>` from its phys `couchmix/pad<slot>`,
not the kernel's `eventN`: GLFW (Defold) numbers the pads it finds at the
start by their nodes' names in strcmp order, SDL by their numbers, so a
game's pad index is its slot, as the old runner made it (the LEDs and
player numbers match, and rumble by index finds its pad). With a gap in
the slots the order still follows them, but the indices close up. A pad
that arrives later comes after the others in both: SDL adds it at the
end of its list, and GLFW gives it the lowest free index, where none is
free (a lost pad's clone stays). So it has its slot's index only if every
slot below it had a pad at the launch: with slots 0 and 2 then (indices
0 and 1), slot 1's pad plugged in later is index 2. A node the
slot's last clone left is replaced; a remove takes only its own device's
node; `pads_ready` says each clone's device number, and the supervisor
waits for that node, not a stale one.

couchmix-input needs `/dev/uinput` on every console now, which was
developer mode's alone (milestone 020: any process in the input group
could make a keyboard with it). It's the input group's, by
`60-couchmix-uinput.rules`, as setup's `step_virtual_pads` installs it; a
game can't reach it (its jail's `/dev` has no uinput). Developer mode keeps
the uhid rule.

Keyboards reach the focused game through labwc.

## The runtime

Games build against trixie aarch64. The sim image is debian:trixie, so
`couchmix-dev` builds in it, and Docker on Apple silicon runs it natively;
an Intel Mac gets QEMU's speed. `couchmix-1` is the libraries a cart's
program may take for granted, at trixie's versions, installed by name on
every console (`PKGS_RUNTIME` in `spike/pi/steps/packages.sh`):

- SDL2 2.32 with SDL2_image, SDL2_mixer, SDL2_ttf and SDL2_net;
- SDL3 3.2 with SDL3_image and SDL3_ttf;
- Mesa's EGL, GLES, desktop GL (with GLU) and Vulkan (v3d and v3dv), GBM,
  OpenAL;
- PipeWire's client library, ALSA and PulseAudio's, libdecor, and glibc,
  libstdc++ and what these bring.

Anything else a game ships in its `lib/`. A `couchmix-2` runtime is a new
image and a new manifest value. The loader a program names must be the
runtime's, `/lib/ld-linux-aarch64.so.1`.

SDL2 or SDL3 is the game's choice: each needs its own library, and the
console has both. The shim's frame hooks work with either; its pause fades
SDL2's audio callbacks, and ramps SDL3's devices' gain before pausing them,
as it does OpenAL's.

## Tooling and the corpus

`couchmix-pack DIR -o game.cmx` writes the zip from a tree with a manifest.
`couchmix-dev init --cart` takes a `.cmx` and `push` copies one over. The
test carts in `spike/carts` become SDL2 programs in C: probe (renders,
logs input, saves a counter), hang (stops presenting), crash (segfaults on
frame 10), memhog (allocates until the cap), hello_gl (a GL ES triangle),
and a static binary for the validator to refuse. The bench's bigload cart
becomes a tree with big assets. The sweep's corpus: ports of open SDL2
games built as carts, OpenTyrian, Chromium B.S.U. and Neverball to start;
the Defold and wat carts go.

## Tasks

1. **The runner, the shim and the jail, in the sim.**
   - `spike/runner/`: `manifest.py`, `jail.py`, `run.py`, `shim.c` and its
     Makefile and test.
   - The supervisor runs bwrap itself for a cart tree: the control pipe,
     the game's pid from `--info-fd`, the save watcher, `classify_exit` on
     the new lines, SIGSTOP by process group. The wasmcart path keeps
     working behind `--runner` until task 4.
   - `spike/sim/Dockerfile` installs bubblewrap and `python3-seccomp` and
     builds the shim, beside the wasmcart build for now.
   - The bench's checks for first frame, pause and resume, quit with a
     save, the hang kill, the crash and the OOM kill pass against it.
   - Pads: `/dev/input` bound in.
2. **The carts and the library.**
   - probe, probe4, hang, crash, memhog and hello_gl as native SDL2
     programs in `spike/carts`, and a static one for the validator to
     refuse; `dev/couchmix-pack` makes a `.cmx` from a tree.
   - The library installs by extraction; the range precheck reads the
     manifest and the ELF header. `validate.py` rewritten on
     `runner/manifest.py` (the zip half stays); `store.py`'s ABI fields
     become `runtime`.
   - couchmix-dev on `.cmx`; the launcher's sentences for the reasons; the
     fixtures; `carts.json` rebuilt with the first ports, and the sweep on
     them.
3. **Virtual pads in couchmix-input:** grab, mirror, hotplug, Home, rumble
   back; the supervisor's slots from couchmix-input.
4. **The console, and wasmcart out.**
   - The security-context socket for labwc, or the proxy if it doesn't
     hide the privileged globals.
   - The runner's revision in About.
   - `setup.sh`'s runner step builds the shim; the image too, with
     bubblewrap and `python3-seccomp` in the packages and the check
     updated; the "keep the runner's libraries" step goes.
   - wasmcart out of every pin, Dockerfile, step, check, test and doc;
     `GPU_PROFILING_PROPOSAL.md` removed; `mvp.md` and
     `launcher-features.md` say cart, not wasmcart. The fork stays on
     GitHub as it is.
5. **Every suite and bench** in the sim, then on the Pi: the full bench,
   the sweep, couchmix-dev's Pi checks, a short soak. `MVP_STATUS.md`
   updated.

## Tests

- **The runner's own:** manifest parsing and its refusals, the ELF
  reader, the bwrap argument list for a given manifest, the seccomp
  filter, the save watcher's cap (`spike/runner/tests`); the shim's hooks
  against a stub SDL (`make -C spike/runner test`).
- **The supervisor's:** the jail launch, the control pipe, the save
  watcher, `classify_exit`'s cases, SIGSTOP by process group.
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

- Game networking was outside the original native-runner milestone. The
  follow-up below implements explicit endpoint access.
- Any format but ours: no Flatpak, no libretro.
- Keyboard input for games, as decided 2026-10-06.
- Intel Macs: the sim is aarch64 only.

## Future work: the network door

Implemented as a follow-up on 2026-10-17; this heading remains for existing
links. The current architecture is in [Game networking](NETWORK.md).
The manifest declares:

```json
{"net": {"endpoints": [
  {"host": "scores.example.com", "port": 443, "proto": "tcp"},
  {"host": "relay.example.com", "port": 7777, "proto": "udp"}
]}}
```

`network_policy.py` validates and hashes the canonical endpoint set.
The library binds a durable player choice to that hash; the launcher waits
for acknowledgement before launching. Changing the set requires new consent.
The supervisor snapshots a matching grant and starts a `NetworkSession`
from `network.py` while bubblewrap holds the game behind `--block-fd`.

`network_linux.py` contains the Python namespace helper and slirp lifecycle.
The helper installs a default-deny nftables table, configures TAP and binds
managed DNS on `127.0.0.53:53`. The host-side DNS worker admits only public
IPv4 addresses for declared names, ports and transports, using expiring
leases. slirp runs in a separate filesystem sandbox and carries admitted
traffic through host sockets. Games use their existing TCP/UDP libraries
without proxy variables. The DNS worker and helper are trusted console-user
processes; they do not yet have slirp's filesystem confinement.

No approval means the original offline jail. A supervisor network setup
failure tears down the partial session and lets the game run offline;
unconfirmed teardown kills the game. The direct runner instead refuses
an explicitly network-enabled launch with exit 64. Runtime failures or
denial close the session; enabling it again requires a fresh launch.
Home does not close networking or pause a remote match.

Development runs remain offline unless every manifest endpoint is granted
with repeated `--allow-network HOST:PORT/PROTO` flags. The same flag works
with `couchmix-dev run` and `couchmix-dev push --launch`; grants apply to that
invocation, including watch rebuilds. IPv6, LAN discovery and inbound
hosting remain unsupported. The firewall permits numeric destination
tuples, so it cannot distinguish different HTTP/TLS hostnames sharing an
approved IP and port.

## Decided (2026-10-16)

- The runner is ours: Python in `spike/runner/`, and the shim in C. No
  wasm, no inner half, no SDK.
- The jail is bubblewrap with a libseccomp filter. Landlock isn't in the
  Pi's kernel, so nothing depends on it; AppArmor can come later as a
  second layer.
- Games are ordinary SDL2 or EGL programs; the shim supplies the
  supervisor's contract; a static binary is refused.
- Pads come through couchmix-input's virtual pads. Direct binding is task
  1's stopgap only.
- Network was deferred here and implemented in the 2026-10-17 follow-up
  described above.
- `.cmx` is a placeholder name.

## To verify first

- **bubblewrap passes inherited fds through to its command:** yes (the
  sim, 2026-10-16), with the network namespace holding only loopback and a
  nested user namespace refused.
- **labwc hides the privileged globals from a security-context client:**
  yes, on the Pi (labwc 0.20.2) and in the sim (0.8.3); the list is under
  The jail, Wayland.
- **A GL program's frame rate through the jail matches the same program
  outside it:** yes, once the display's card node is in the jail. A
  full-screen shader at 1920x1080 on the Pi: 33.7 fps in the jail and
  outside, on V3D 7.1. With the render node alone Mesa fell back to
  llvmpipe, 4.2 fps.
- **SDL's inotify sees a clone appear inside the jail, and a force-feedback
  upload from inside the jail reaches couchmix-input:** yes, on the Pi
  (2026-10-16): a pad joining during a load is the game's (`slots_more_pi_test`),
  and a jailed game's rumble reaches a DualShock 4 through hid-playstation,
  and stops within 25 ms (`rumble_pi_test`). In the sim,
  `input/test_couchmix_input.py` (UinputTest) has both sides.
