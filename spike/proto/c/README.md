# Slice C: the launcher in Electron

Milestone 004's slice (library with attract animation, game page, URL
keyboard, Home over the paused game, toast) as an Electron 44.5.1 app, driven
by the real supervisor and couchmix-input. Throwaway.

| Path | What |
|---|---|
| `app/main.js` | Main process: the window, the supervisor and couchmix-input sockets (relayed to the page), show/hide around games, `launcher.jsonl`. |
| `app/preload.js` | The page's only bridge: `send`, `log`, `listen`. Context isolation and the sandbox are on. |
| `app/index.html`, `style.css`, `ui.js` | The screens. Animations are transform and opacity only. |
| `app/osk.js` | `spike/launcher/osk.py` ported. |
| `app/catalog.js`, `app/covers/` | Titles, words and 512 px WebP covers, borrowed by library entries (by name, else by hash) and used as demo tiles up to 12. `tools/make_covers.py` draws the covers. |
| `build.sh` | Mac: fetches Electron with npm in a node container, writes `out/electron-v44.5.1-linux-arm64.tar.gz`, builds the `m4c-sim` image. |
| `install-pi.sh` | Pi: Electron's libraries from Trixie, unpacks the tarball, setuid sandbox helper, installs the user unit. |
| `couchmix-launcher-c.service` | User unit; conflicts with `couchmix-launcher.service`. |
| `sim/run.sh`, `sim/drive.py` | Runs and drives it in the sim: `screens`, `home`, `pads`. |
| `tools/presented.py` | Frame pacing and time to screen from a `WAYLAND_DEBUG` log (see below). |

## Behaviour that matters for the measurements

- Wayland `app_id` is `couchmix-launcher` (from the app's desktop name), so
  the labwc rule and the supervisor's `wlrctl` focus match it.
- Switches: `--ozone-platform=wayland` (on the unit's command line),
  `--use-angle=gles`, `--disable-background-networking`,
  `--disable-component-update`. No frame, fullscreen.
- At `launching` the page stops its frame meter, timers and every CSS
  animation. At `running` the window is hidden (unmapped). At `paused` or
  `idle` it is shown again. No CDP lifecycle freeze.
- The window is transparent: Home is drawn over the paused game's last frame
  with a dim that fades in over 280 ms. `--opaque` draws the library under it
  instead (in the sim, with software compositing, that shows a partly stale
  frame on Home; the default doesn't).
- The window is made fullscreen only when first shown: Electron maps a window
  created with `fullscreen: true` at once, `show: false` or not. The first
  show also waits for the supervisor's state (up to 1 s), so a launcher
  restarted under a running game stays hidden until Home.

## launcher.jsonl

Same file and clock (CLOCK_MONOTONIC) as the stand-in. Main process:
`launcher_start` (with `since_exec_s`), `gpu` (feature status and GL renderer,
2 s in), `state`, `window_shown`, `window_hidden`, `focus_gained`,
`focus_lost`, `pad_button`, `home_press`. Page: `first_paint` and
`visible_painted` (after each show), `painted {state}` (two rAFs after each
supervisor state event, as the bench's `home_resume` reads it), `focus_moved`,
`frames {tag, n, p50, p95, p99, max, dropped, nominal_ms}` every 3 s while
anything animates (tags: attract, focus, dim, scroll, hero, toast), `screen`,
`toast`, `play_press`, `launch_press`, `resume_press`, `add_*`.

`painted` means the frame was handed to the compositor, like the stand-in's
"after flip()". In the sim labwc presented that frame 15-35 ms later. For the
real time to screen, log the launcher's Wayland traffic and run
`tools/presented.py` over it: Chromium asks for `wp_presentation` feedback on
every frame, so the log has the compositor's own presentation times.

```sh
mkdir -p ~/.config/systemd/user/couchmix-launcher-c.service.d
printf '[Service]\nEnvironment=WAYLAND_DEBUG=client\nStandardError=truncate:%%h/couchmix/results/launcher-c.wl\n' \
  > ~/.config/systemd/user/couchmix-launcher-c.service.d/wayland-log.conf
systemctl --user daemon-reload && systemctl --user restart couchmix-launcher-c
# ... run the bench ...
python3 ~/couchmix-spike/proto/c/tools/presented.py ~/couchmix/results/launcher-c.wl --results ~/couchmix/results
```

It prints frame intervals per burst of animation, Home press to the first
frame presented, how far each `painted` is from it, and the commits made
while hidden. Remove the drop-in for CPU measurements.

## On the Pi

```sh
spike/proto/c/build.sh                       # on the Mac, once
cd spike && pi/deploy.sh couchmix@couchmix.local
ssh couchmix@couchmix.local bash couchmix-spike/proto/c/install-pi.sh \
  couchmix-spike/proto/c/out/electron-v44.5.1-linux-arm64.tar.gz
ssh couchmix@couchmix.local systemctl --user start couchmix-launcher-c
```

`pi/deploy.sh` rsyncs all of `spike/`, `proto/c/out/` included, so the
tarball (124 MB, once) is already on the Pi; any other copy of it works too.
Starting the unit stops the stand-in; `systemctl --user start
couchmix-launcher` goes back. To boot into it, see the unit's comments.

## In the sim

From `spike/`, after `proto/c/build.sh`:

```sh
docker run --rm --name m4c-run --shm-size=1g -v "$PWD":/spike m4c-sim sh /spike/proto/c/sim/run.sh screens
docker run --rm --name m4c-run --shm-size=1g -v "$PWD":/spike m4c-sim sh /spike/proto/c/sim/run.sh home
docker run --rm --name m4c-run --shm-size=1g -v "$PWD":/spike m4c-sim sh /spike/proto/c/sim/run.sh pads
```

Output in `proto/c/out/sim-<mode>/`. Nothing binds `/dev`; `pads` stands in
for couchmix-input on its socket.
