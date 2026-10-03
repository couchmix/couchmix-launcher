# Milestone 004: The launcher's stack

Choose what the real launcher is built with, by building the same thin slice
of it three ways and measuring each on the Pi. The pygame stand-in has done
its job; the MVP's screens (library, game pages, the keyboard, Home,
controllers, notifications) need a stack someone can keep building on.
Spike code is throwaway; the output is measurements and a decision.

## Known going in

From milestones 001-003, things any launcher must do:

- **Draw nothing while a game is in front.** A launcher redrawing 1080p at
  60 fps behind a game cost the game two thirds of its frame rate. labwc
  never tells a client it's covered (wlroots 0.20 sends no `suspended` and
  no `wl_surface.leave`), so the launcher has to stop itself when the
  supervisor says a game is running.
- **Read every pad while the game has focus,** catch Home in about 40 ms
  (from the raw button: SDL holds Guide's release for 250 ms and drops a
  second press inside it), number players by the pad's `uniq` or `phys`,
  drive LEDs, use SDL's mapping with HIDAPI off and positional buttons, and
  notice a streaming pad going silent.
- **Native Wayland** with an `app_id` the labwc rules and wlr-foreign-toplevel
  focus switching match.
- **Talk JSON lines** to the supervisor and to couchmix-bt.

From the research, about the candidates:

- **pygame (today):**
  - 133 MB RSS on the Pi, but only 0.25% CPU of its 1.9% idle is the UI loop;
    the rest is an audio stream `pygame.init()` opens and never uses.
  - Software compositing of a library frame takes 2-6 ms, but every `flip()`
    uploads 8 MB, and presents aren't vsynced unless `SDL_RENDER_VSYNC=1`.
  - A GPU path exists in the same package (`pygame._sdl2.video`), as does
    `display.update(rects)`.
  - Every widget is ours, and upstream pygame hasn't released since 2024.
- **Qt Quick (QML), from PySide6 or C++:**
  - real animation and layout, native Wayland, about 190 MB RSS with GL in
    the sim;
  - Trixie stays on Qt 6.8;
  - focus navigation and the keyboard are ours;
  - avoid the GPL-only add-ons;
  - route A to actions directly (Qt's button keys depend on the desktop
    theme);
  - start fullscreen or Qt draws a title bar.
- **Electron:**
  - the lowest anonymous memory of the web stacks (about 90 MB, 275 MB PSS
    total);
  - HTML/CSS for the UI;
  - needs `--use-angle=gles` to match Raspberry Pi's tested GPU path;
  - can't use the Gamepad API (no identity, its own mappings), so pads come
    from a native helper;
  - freezing a page through CDP can't be undone, so hide and show the window
    instead;
  - a covered page with nothing new to draw keeps running rAF at full rate
    unless it stops its own loops.
- **Ruled out or set aside:**
  - Slint: its royalty-free licence excludes embedded systems.
  - Flutter: timer-paced at exactly 60.000 Hz, and the Linux embedder is
    churning.
  - WPE/cog: no engine updates on Trixie.
  - LÖVE, raylib, ImGui, Nuklear: everything is hand-built for little gain.
  - Godot: possible, at twice the memory, but its Wayland backend stalls up
    to 1 s on labwc when hidden.
  - SDL3 + RmlUi: the native lower bound, but its renderer needs a GLES
    patch and everything else becomes C++.

## Design under test

**One input sidecar for every UI.** The stand-in's pad code moves out into
`couchmix-input`, a small Python service. It uses SDL2 through pygame with
no window, the runner's mapping file and hints, and covers:
- pad identity and player slots;
- LEDs and battery;
- Home from the raw button, and the hold-Start fallback;
- the silence watchdog.

It speaks JSON lines on its own socket: pads, slots, presses (positional,
already de-bounced), Home. Each candidate UI then only needs sockets. This
is worth doing whichever stack wins: it makes the UI replaceable.

**The slice**, identical in each candidate, driven by the real supervisor
and couchmix-input:
- a library of 12 games with real 512 px cover images, a 150 ms eased focus
  move with a scale and glow;
- a game page with about 300 words at 32-48 px;
- the URL keyboard;
- the Home menu over a paused game, with a full-screen dim that fades in;
- a toast;
- an always-on "attract" animation in the library, which must stop when a
  game is in front.

**The candidates:**

| | Stack | Notes |
|---|---|---|
| A | pygame, tuned | `SDL_RENDER_VSYNC=1`, dirty rects, no mixer; and an A2 variant drawing through `pygame._sdl2.video` textures |
| B | Qt Quick via PySide6 | QML for the UI, Python for the sockets; `QT_QPA_PLATFORM=wayland`, fullscreen from the first frame |
| C | Electron | HTML/CSS; the main process relays the sockets; `--use-angle=gles`; hide and show the window around games |

## Tasks

1. **couchmix-input:** split the pad code out of the stand-in launcher,
   with its tests, and make the stand-in a client of it. The milestone 002
   checks must still pass in the sim and on the Pi.
2. **Slice A**, A2, B and C, each a systemd user unit with its labwc rule,
   built and run in the Docker sim first.
3. **On the Pi**, for each candidate, at 1080p60:
   - Start: time from boot to the first frame, and kill to the first frame.
   - Memory: RSS, PSS and GPU memory (`fdinfo` `drm-total-memory`), at rest
     and after 5 minutes of browsing.
   - CPU and wakeups: static, animating, and hidden behind a game.
   - Game cost: uncapped probe, blocks4-wat and Godot frame rates with the
     launcher hidden, against the launcher stopped.
   - Smoothness: frame-time p95/p99 and dropped frames during focus moves
     and the dim fade, from presentation feedback where the stack allows,
     else app timestamps.
   - Home: pad press to the menu on screen, and Resume to the game's next
     frame, with the bench's uinput pad.
   - Text: a screenshot of the game page, judged at TV distance.
4. **Write it up and decide.** The decision weighs the numbers against the
   cost of building the MVP's screens in each stack.

## Success criteria

- A candidate is acceptable if:
  - hidden, it costs the game under 2% of its frame rate and under 0.5% of
    a core;
  - Home is on screen in under 100 ms p95;
  - its animations drop no frames at p95;
  - it restarts in under 2 s;
  - it uses under 300 MB PSS.
- The decision names one stack, says why, and lists what moves over from
  the spike.

## Out of scope

- Building the real launcher. The slice is a throwaway.
- The Mac flow beyond noting how each stack would run there (this Mac's
  environment stays as it is).
- Fonts, art direction, and accessibility beyond readability.

## Results

Status: **done**, overnight on 2026-10-03, in the sim and then on the Pi at
1080p60. Screenshots of each candidate (library, game page, keyboard, Home
over a game) are in `spike/results/m004/<a|a2|b|c>/`, which git ignores.

### couchmix-input

The pad code now lives in its own service, `spike/input/`. It talks to SDL
through ctypes, with only the joystick and controller subsystems: no window,
no audio. It loads the runner's mapping file and reads Home from the raw
button. Any UI is now a socket client.

- **Home got faster:** the service sends Home to the supervisor the moment
  the pad's node has input, instead of waiting for the launcher's next frame.
  On the Pi, press to menu painted is 23 ms p95, down from 39 ms.
- **The stand-in launcher stopped opening an audio stream it never used.**
- **The service itself:** 0% CPU, 0.3 wakeups/s and 17 MB PSS.
- **A test catches the old dropped-second-press bug:** Home twice, 60 ms
  apart.

### The candidates on the Pi

A is pygame (software surfaces, dirty rects), A2 is pygame drawing through
`_sdl2.video` textures, B is Qt Quick from PySide6 (Trixie's Qt 6.8), and C
is Electron. The same slice, the real supervisor, runner and couchmix-input.

| | A | A2 | B | C |
|---|---|---|---|---|
| Restart after a kill (s) | 1.19 | 1.22 | 1.20 | 1.20 |
| Cold start, caches dropped (s) | 1.19 | 1.14 | 1.69 | **2.99** |
| PSS at rest / after 5 min browsing (MB) | 103 / 126 | 78 / 75 | 143 / 143 | 200 / 227 |
| GPU memory, total (MB) | 48 | 50-69 | 75-79 | 55-74 |
| CPU in the library, attract animation only (% of a core) | **80** | 8.9 | 7.7 | 15 |
| CPU animating | **90** | 9.3 | 8.6 | 22 |
| CPU and wakeups hidden behind a game | 0, 0/s | 0, 0/s | 0, 0/s | 0.03%, 0.8/s |
| Game cost while hidden (probe, blocks4-wat, Godot) | none measurable | none | none | none |
| Focus moves: p95 frame time, dropped | 23 ms, 0 | 16.8 ms, 0 | 16.7 ms, 0 | 16.8 ms, 0 |
| 5 min browsing: dropped frames per 100 | 6.6 | 1.4 | **0** | 1.3 |
| Dim fade: p95, dropped per 100 | **36 ms, 107** | 16.8 ms, 1.5 | 16.8 ms, 2.5 | 17.3 ms, 1.3 |
| Home to menu painted p95 (ms) | 11 | 2.2 | 17.5 | 17.9 |

- **The hidden cost is nil for all four.** Under 1.5%, the run-to-run spread
  of blocks4-wat, game frame rates can't be told apart from the launcher
  being stopped.
- **The text** is readable from the sofa in all four (DejaVu Sans, 32-34 px).
- **C crashes on every normal stop:** SIGTERM ends Electron with SIGTRAP,
  and systemd marks the unit failed.
- **A's CPU doubles when a pad is connected,** from 39% to 80%; nobody found
  why.

### Findings

- **Software compositing is out.** A can't run the dim fade at 60 fps and
  spends most of a core on an idle attract animation. The same program
  drawing through GPU textures (A2) costs a tenth.
- **Every stack can go fully idle behind a game** if it's told to. All four
  drew nothing and used no CPU while hidden, so the milestone 001 lesson
  holds without depending on the toolkit.
- **Qt's wakeups look alarming but cost little:** about 590/s, from its
  Wayland event threads, for 7.7% of a core.
- **Electron is the cheapest to write screens in and the most expensive to
  run:** twice B's CPU, 1.5 times its memory, a 3 s cold start, six
  processes, and the crash on stop.

### Success criteria

| Criterion | A | A2 | B | C |
|---|---|---|---|---|
| Hidden: under 2% game cost, under 0.5% CPU | Met | Met | Met | Met |
| Home under 100 ms p95 | Met | Met | Met | Met |
| No dropped animation frames at p95 | **No** | Met | Met | Met |
| Restart under 2 s | Met | Met | Met | **No** (cold 3.0 s) |
| Under 300 MB PSS | Met | Met | Met | Met |

### Decision

**The launcher will be Qt Quick (QML) with PySide6,** from Trixie's packages
(Qt 6.8, LGPL modules only). Four reasons:

- **It's the only candidate with no dropped frames** across five minutes of
  browsing, and it has the lowest CPU at rest and while animating.
- **It's fully idle while hidden** or on a static page.
- **It costs 143 MB, flat,** and restarts in 1.2 s.
- **QML does the layout, focus, scrolling and animation** that would
  otherwise be hand-written. That's most of the work in the MVP's screens,
  and the stated reason pygame was being replaced.

A2 is the fallback if memory ever decides it (75 MB, the fastest Home), at
the cost of writing every widget ourselves on an experimental pygame API.

What moves over from the spike:
- couchmix-input as is;
- B's hide gate (an event filter and paused animations while a game is in
  front);
- the clear frame before a launch;
- the `painted` and `frames` logging the bench reads;
- `osk.py` and `library_ui.py` (the keyboard logic and every sentence the UI
  says);
- the `bench/m004` measurement scripts.

The stand-in launcher stays as the reference until the real one passes the
same bench.

### Still open

- A2's and B's numbers come from the slice, not a full launcher. The full
  one should be held to the same table.
- Why A's CPU doubles with a pad connected wasn't found. It doesn't matter
  for the decision.
- The Mac flow for Qt: PySide6 in a venv is the obvious route, but this
  Mac's environment was left alone, so it's untried.
