# Milestone 011: Loose ends

Four items milestones 001-007 left open. Each one is small, but each is
something a player would notice or a console should do.

## 1. Sound fades on quit

Quitting a game cuts its sound mid-sample: an audible click, often with a
pop on HDMI (milestone 001, still open in MVP_STATUS G).
- **Fade:** on SIGTERM (Quit, Restart, Shut down), the runner fades its
  output to silence over about 50 ms before it closes SDL's audio device.
  Same on Force quit when the game is paused and silent anyway: nothing to
  fade.
- **Save first:** the fade must not delay the save, which is written first.
- **Proof:** a recording of the HDMI sink (milestone 006's method) shows no
  step at the end. So does the runner's audio-flow test, with SDL's disk
  driver.
- **Where:** a fork topic branch, merged into `couchmix`.

## 2. The failure count survives a restart

After three failed launches in a row, a game is blocked until the player
chooses Play anyway. That count is in the supervisor's memory, so a
supervisor restart (or a reboot) clears it, and a game that crashes the
supervisor's host can loop.
- **Store:** the count goes in the game's library record, written through
  the store's writer thread like everything else. Dev carts get a small
  state file.
- **Clear:** a successful launch (a first frame plus 10 s running) clears
  it, as Play anyway does.
- **Tests:** the supervisor's tests, plus a bench check that kills the
  supervisor between failures.

## 3. TasksMax that something exercises

Each game's scope sets `TasksMax`, but nothing has checked it is right.
- **Measure:** the runner's thread count under load, from V8's platform
  threads, SDL's audio and the save writer, on the Pi with the heaviest v4
  cart.
- **Set:** the limit with headroom.
- **Test it holds:** a test runner build or helper that spawns threads
  until refused, and the supervisor records `tasks_max` as the reason (or
  the crash), with the launcher's sentence.

## 4. Boot time

Restart takes about 33 s from the press to the launcher, 18.4 s of it
after the kernel starts (milestone 006).
- **Profile:** `systemd-analyze` and `critical-chain`, the console's own
  marks (labwc up, services up, first frame), and the getty wait for network
  addresses suspected in milestone 006.
- **Cut** what isn't needed: waits for network, unused services, slow units
  before the user session.
- **Target:** the launcher on screen within 12 s of the kernel starting.
- **Measure** with two real restarts on the Pi.

## Success criteria

- No click on quit, by recording.
- The failure block survives a supervisor restart and a reboot.
- TasksMax is set from a measurement, and hitting it ends in a reason, not
  a hang.
- Boot to launcher at 12 s or less after the kernel, or the reason it can't
  be.

## Results so far

Items 1 and 2 are done in the sim, on branch `m10-fixes` with milestone
010's fixes (`m11-fade` needed no Couchmix change; `m11-failures` is
merged). Neither has run on the Pi yet: the Pi was busy with milestone
010's long soak. Item 3 is done, on the Pi and in the systemd sim, on
branch `m11-tasksmax`. Item 4 is done on the Pi, on branch `m11-boot`,
which has `m11-tasksmax` and `m11-launcher-mem` merged: the Pi runs all of
milestone 011 now.

### 1. Sound fades on quit

- **What already faded:** Home, then Quit, Restart, Shut down or Force
  quit. Home pauses the game first (SIGUSR1, the default pause mode), and
  the pause code fades over 10 ms, so the game is silent before SIGTERM or
  SIGKILL arrives. Milestone 001's click predates that fade.
- **What clicked:** SIGTERM while the game is playing. A supervisor `quit`
  without Home (the bench, the sweep), `couchmix-dev` stopping a game,
  systemd stopping the scope, the supervisor reaping an orphan after a
  restart, and the runner's own exits (Escape, window close, a crash).
  `main.c` saved and then closed SDL's audio device mid-wave.
- **The fix, in the runner:** fork topic branch `v4-quit-fade`
  (`3f5f808`, off `couchmix`, where the pause fade lives), merged into
  `couchmix` at `58c3367`. A stop step in `src/audio_mix.h` fades over
  50 ms, then plays 25 ms of silence for whatever the device still holds.
  The fade starts as the main loop exits, before the save, so it plays
  while the save is written; after the save, the runner waits for it (275
  ms at most) and closes the device. The save lands 4-19 ms after SIGTERM,
  as before. A playing game now exits 150-165 ms after SIGTERM, up from
  about 70 ms; the supervisor allows 3 s.
- **Proof, by recording the last 200 ms** (the step is the largest jump
  between samples; a clean 480 Hz tone moves 0.0157 at most):

| Case | Before | After |
|---|---|---|
| SIGTERM while playing, SDL's disk driver | step 0.219, at full level to the end | 0.0157, to silence in 47.5 ms |
| Supervisor `quit` without Home, sim | 0.232 | 0.0157, 50 ms fade |
| Real PipeWire, a null sink named like the Pi's HDMI sink, its monitor recorded | 0.242 | 0.0157, 50 ms fade |
| Home, then Quit, Restart or Force quit | silent | unchanged |

- **Tests:** `test/quit_fade_test.py` (new) records a sine cart that also
  changes its save every frame, ends it three ways, and checks the step,
  a silent last block, a fade of at least 30 ms when it was playing, and
  the save on disk within 50 ms of SIGTERM. It fails on the old runner
  (step 0.219). `test/audio_fade_test.c` covers the stop step. Both pass
  in the merged runner's 35 tests.
- **Review:** `quit_fade_test` failed one run in four to seven in an idle
  sim container ("full level to silence in 17.5 ms (want 30+)"). Its cart
  wrote 900 frames a render, enough at 60 fps, but the container ran it at
  50 fps, so the ring ran dry over and over and a quit could find only
  12-22 ms queued: the fade ran out of audio part-way down, and the last
  sample fell to zero in the dry ring's 5 ms. A real cart leaves about the
  same at a quit (one that writes what each frame needs keeps about the
  50 ms prime queued, less just after the device takes a buffer), so the
  stop now fits its fade to what's queued, never quicker than the pause's
  10 ms, and reaches zero with the last sample (`9d73594`). The test cart
  writes by the clock, 150 ms ahead (`29c8dbf`). `audio_fade_test`'s new
  cases (30, 20 and 4 ms queued) fail on `3f5f808` (0.0112 and 0.0168
  still playing once the ring ran out). Both are on `v4-quit-fade`, merged
  into `couchmix` at `2cc06cd`: the runner's 35 tests pass, and
  `quit_fade_test` passed 15 of 15 alone and 12 of 12 four at a time. Pinned
  at `2cc06cd`.
- **Left for the Pi:** the bench's `audio` check ends by quitting a
  playing game, so its HDMI recording after the pin bump should show no
  step. Whether the TV pops when PipeWire suspends the idle HDMI sink a
  few seconds later needs ears; a monitor recording can't hear it, and
  the runner can't fix it. SIGKILL of a playing game still cuts, but in
  practice that's a hung game, already silent, or one that ignored SIGTERM
  for 3 s.

### 2. The failure count survives a restart

- **Cause:** `Supervisor.failures` was a dict made empty at start. Also, a
  game that took the supervisor or the console down never reached
  `wait_game`, so it was never counted at all.
- **The fix** (`couchmix_supervisor.py`, `library/store.py`): a library
  game's count is in its record (`failures`, `launch_pending`), written by
  the store's writer thread; a dev cart's is in
  `<results>/dev-failures.json`, written atomically by the same thread.
  Counts are read at start, after the library is reconciled, before the
  first reply. Each launch is marked pending on disk until it works or the
  game exits, and a pending launch found at start counts as a failure.
  The count clears after a first frame plus 10 s (`--launched-after`), a
  clean quit or exit after a first frame, or Play anyway. A quit before
  the first frame leaves it as it was.
- **Tests:** `test_library_supervisor.FailureCount`, 7 tests, all failing
  on the old supervisor (`0 != 1`). Bench `crash_repeated_restart` (new,
  systemd sim) kills the supervisor after each trap: the count reads 1,
  2, 3 after the restarts, the fourth launch is refused, and a reset
  survives a restart. `restart_supervisor` checks that the game it kills
  mid-launch is counted. On `m10-fixes`: `[1, 2, 3]`, refused, 0 after
  the reset; `unfinished_launch_counted: 1`. The bench's `Ctx.launch`
  resets a cart's count first, so `hang` and `oom` don't block their carts
  after three runs.
- **Review:** the launcher has Play anyway for library games only, and a
  dev cart's count on disk outlived its file: a fixed build pushed under
  the same name stayed blocked until `couchmix-dev`'s own play reset it,
  and a renamed or deleted cart's count waited in `dev-failures.json` for
  whatever took the name next. A dev cart's entry now carries its file's
  size and mtime (`build`). A launch of another build starts from 0
  (`failures_reset`, `new_build`), and at start a count whose file is
  gone or changed is dropped. `FailureCount.test_a_new_build_of_a_dev_cart_starts_from_zero`
  and `test_a_dev_carts_count_goes_with_its_file` fail on `m10-fixes`;
  `test_a_corrupt_count_blocks_nothing` (a cut-off `dev-failures.json`, a
  record's `failures` of `"9"`) passes on both. A library game removed and
  added again starts from 0: `cmd_remove` drops its count with the record.
- **Left:** run both checks on the Pi, and one real reboot. A game that
  crashes the console within moments of starting may beat its pending
  mark to the disk. A supervisor stopped in a game's first 10 s counts
  one failure. The launcher shows Play anyway only after a refused Play;
  it could read `failures` from the record.

### 3. TasksMax that something exercises

- **Measured** on the Pi with `spike/bench/task_count.py measure`: every
  v4 cart in `carts.json` that plays (17), from the library, through
  launch, 15 s of play with a uinput pad pressing buttons, Home, Resume,
  Restart from the Home menu, more play, and Quit. Every 5 ms it read the
  runner's `Threads` and the scope's `pids.current`, `pids.peak` and
  `cgroup.procs`. Twice, the same both times:

| | Launch | Play | Paused | Resumed | Restart | Replay | Quit | `pids.peak` |
|---|---|---|---|---|---|---|---|---|
| Each of the 17 carts | 11 | 11 | 11 | 11 | 11 | 11 | 10-11 | 11 |
| A dev cart that dials the network | 14 | 14 | 14 | 14 | 14 | 14 | 14 | 14 |

- **The 11:** the main thread, node's 4 platform workers and its
  delayed-task thread, the save writer, Mesa's disk cache, SDL's audio
  thread, and the PulseAudio client's main loop and hotplug threads. The
  same in a 2D WAT cart and a Defold one. `pids.peak` never passed what
  the 5 ms samples saw, so nothing comes and goes between them. The scope
  only ever held one process: systemd-run execs the runner. Four pads,
  and one unplugged and back mid-game (Exolon, Unit 4): 11. The soak's
  400 samples over 6.6 hours had 11 for every cart.
- **The heaviest case:** network. The test kit's peer cart, pushed as a
  dev cart granted `couchmix.local`, looks the name up in `wc_init`,
  which starts libuv's pool of 4 workers for good: 14, with no sound, so
  15 for a cart with both. None of the 17 uses the network. Off the Pi,
  Mesa's llvmpipe adds a thread per CPU: 32 tasks in the sim, whose
  Docker VM has 12.
- **Set:** `--tasks-max` 64, from 256. Four times the heaviest case on
  the Pi, room for llvmpipe if V3D ever failed there (4 more) and for the
  systemd sim's 32. A leak stops at 64 rather than 256, and the kill
  record, which lists up to 64 threads, has all of them.
- **What the runner does at its limit** (hello_defold on the Pi, in a
  scope at TasksMax 4-12, without the supervisor): it never aborts. At 4
  or 5, node can't start its workers and the main thread waits for them
  in a futex for good, before its first log line. At 6-8 it loads the
  cart, is refused Mesa's disk cache, the save writer or PulseAudio's
  threads, and hangs the same way. At 9 or 10 (PulseAudio's hotplug or
  SDL's audio thread refused) it plays on, and quits cleanly on SIGTERM.
  At 11 it's fine. In the sim it hangs at every limit from 2 to 16, and
  from 6 on, once it has loaded, it ignores SIGTERM; at 24 it plays on.
  So under the old supervisor a game at its limit was a `launch_timeout`
  15 s later, a `hang`, or a game that went on with part of itself
  missing.
- **The fix** (`couchmix_supervisor.py`): the watchdog reads the scope's
  `pids.events` every 50 ms, beside the OOM count. On the first refusal it
  ends the game as `tasks_max`: SIGTERM, so it saves as Quit does, and
  SIGKILL at `--quit-grace` (3 s) if it's still there, the reason kept.
  The kill record lists its threads. A runner gone before the watchdog
  looked still gets the reason: on kernels with `pids.events.local` (the
  Pi's 6.18, Docker's 6.12) a cgroup's count takes in its children's, so
  the supervisor counts in the scope's parent (`app.slice`) too, from the
  launch; a crash, hang or exit after a refusal becomes `tasks_max`, with
  what happened in the detail. Force quit meanwhile keeps the reason.
  `terminated` carries `tasks_peak` (`pids.peak`) and `tasks_refused`,
  and a game's record keeps `tasks_peak_max`. It counts towards the three
  failures in a row. Both launchers say "<game> tried to run more threads
  than this console allows.", with the detail, as for an OOM kill.
- **Tests:** `test_library_supervisor.TasksMax` (6) runs games in real
  scopes, in the systemd sim (`spike/tests/run-scope-tests.sh`). The fake
  runner starts threads until one is refused at TasksMax=12, then plays
  on, hangs ignoring SIGTERM, or aborts, or does it before its first
  frame and aborts at once. Each ends as `tasks_max`, within a watchdog
  tick or (the hang) at the grace; Force quit during the grace keeps the
  reason; a game under the limit is left alone and its peak recorded. On
  `main` all six fail: both aborts are `crashed`, the hang is `hang`, the
  one that plays on never ends, and there's no peak. `TasksMaxRunner` and
  `TasksMaxRunnerNode`, the real runner at 8 and 4: `tasks_max`; on
  `main`, `hang`, and a launch with no end in 20 s. `TasksCount` (6, on a
  fake cgroup tree, anywhere): the counts, the parent's fallback and the
  reason. The launcher's `test_console.Toasts.test_too_many_threads`. Five
  runs of `TasksMax` in a row passed.
- **On the Pi,** with the real scopes: `task_count.py limit` runs a second
  supervisor as a user unit (its own socket and directories) at a low
  `--tasks-max` and launches hello_defold through it. At 4 it ended as
  `tasks_max` 0.05 s after the launch (before node had its workers), at 8
  0.25 s after (hung after loading), at 10 0.25 s after (playing; it quit
  on SIGTERM, rc 0). Then the console's own supervisor, for one launch
  with `--tasks-max 8` and the Qt launcher connected: the peer cart ended
  in 0.22 s and the TV showed "M11 Peer tried to run more threads than
  this console allows. (a new thread was refused at TasksMax=8)". The
  supervisor went back to its unit (64) after. Normal play since:
  `tasks_peak` 11 in `terminated` and in the game's record.
- **Suites on `m11-tasksmax`:** library 276 (8 skipped: the scope tests)
  in `couchmix-sim`; the scope tests 14 in the systemd sim (`couchmix-sim`
  at `2cc06cd` plus systemd); the systemd bench with the Qt launcher, 19
  pass and 7 skipped, as on `m10-fixes`; launcher logic 236 (3 skipped),
  and `test_soak`, the sweep's and the log reader's 85 (2 skipped), on the
  Mac. Two earlier systemd bench runs failed `home_resume` and `hang`:
  another container's soak had its uinput pad plugged into the Docker VM,
  and its Home and A presses reached this container's couchmix-input
  (the runner logged that pad as its controller 0). With a tmpfs over the
  container's `/dev/input`, no game saw it and the bench passed.
- **Review:** no change. Every launch goes through `Supervisor.launch`
  and its scope: library games, dev carts (`couchmix-dev push --launch`
  too) and Restart's second launch; the dev console runs `--no-scope`, so
  no limit there, as before. The Pi's measurement files agree with the
  table above. During the grace after a refusal, Restart is refused (the
  game has a kill reason), Quit and Force quit keep `tasks_max`, a Home
  pauses it and the SIGKILL still comes at the grace. Suites on `m11-boot`
  all pass (below).
- **Left:** a networked cart with sound (15, by the sum) isn't measured.
  A runner that dies of a refusal before the watchdog has found its scope
  is counted only through a parent: not on a kernel without
  `pids.events.local`, nor when the supervisor's parent isn't one of the
  scope's (on the Pi both are in `app.slice`). Its crash or hang is then
  said as before, though the real runner hangs rather than dies, and a
  hang is caught. The parent's count takes in every unit under
  `app.slice`, so a refusal in another one while a game runs (the second
  supervisor `task_count.py limit` starts, say) turns that game's crash,
  hang or own exit into `tasks_max` when it ends. None of the console's
  units comes near its limit; don't run `limit` during play.

### 4. Boot time

The launcher's first frame now comes 8.0-9.0 s after the kernel starts
(17.2 s before, 18.4 s in milestone 006), and 20.1-20.9 s after Restart is
pressed (31.4 s before, 33.0 s in milestone 006). Five real restarts on
the Pi.

- **Measuring:** `spike/bench/boot_time.py profile` (new), on the Pi after
  a boot. Its marks are CLOCK_MONOTONIC, which starts with the kernel:
  systemd's unit timestamps, logind's autologin session, labwc's process
  and its Wayland socket, the user manager's journal for each couchmix
  service, and `launcher.jsonl`. Before the kernel, it takes the press
  from `system/pi/check_restart.py press` on the wall clock, and splits
  the time at the old boot's last journal entry: the shutdown, then the
  reset, the bootloader and firmware, and loading the kernel. That needs
  a persistent journal, which was on for these runs and is off again
  (Raspberry Pi OS keeps it in RAM). The firmware's own log
  (`vclog --msg`) times its part.
- **The restarts:** couchmix-system's Restart (`check_restart.py press`)
  with breakout running, except R3. R1 is `m11-tasksmax` with
  `m11-launcher-mem` merged, before any boot change.

| Run | Code | Kernel to first frame | Press to first frame | Shutdown | Shutdown's end to the kernel |
|---|---|---|---|---|---|
| An earlier restart, Oct 3 (before) | milestone 010's | 18.35 | 32.96 | 14.61 for both | |
| R1 (before) | merged | 17.16 | 31.43 | 4.31 | 9.96 |
| R2 | + the boot changes | 8.15 | 22.21 | 3.78 | 10.28 |
| R3 | + the supervisor's timers; tryboot without the initramfs | 8.52 | 19.51 | 1.75 | 9.24 |
| R4 | final | 9.00 | 20.94 | 1.75 | 10.19 |
| R5 | final | 7.99 | 20.10 | 1.80 | 10.31 |

R3 was a Quit, then `systemctl reboot --reboot-argument="0 tryboot"`,
not couchmix-system's Restart (below).

**Before and after**, seconds from the kernel's start:

| Mark | R1 (before) | R5 (after) |
|---|---|---|
| systemd starts | 1.44 | 1.25 |
| local-fs.target | 3.96 | 3.33 |
| sysinit.target | 4.94, after cloud-init's 0.98 s | 3.38 |
| systemd-user-sessions, getty@tty1 | 8.21, after NetworkManager | 3.44 |
| User manager up | 8.50 | 3.94 |
| Autologin session opens | 13.60 | 3.68 |
| NetworkManager up, network.target | 8.17 | 7.16 |
| ssh up | 8.28 | 7.30 |
| labwc's Wayland socket | 15.23 | 5.95 |
| labwc's autostart starts couchmix.target | 15.49 | 6.22 |
| couchmix-supervisor and couchmix-system up, launcher starts | 15.70 | 6.54 |
| `launcher_start` (window up, QML loaded) | 16.96 | 7.79 |
| **Launcher's first frame** | **17.16** | **7.99** |

Before the kernel: the press to the shutdown's end went from 4.31 s to
1.80 s; the rest, 10 s, is the bootloader and firmware (below).

- **Cut:**
  - **getty's idle wait, 5.4 s.** getty@tty1 is `Type=idle`: agetty, and
    with it the autologin, waits until the boot's queued jobs are done or
    5 s pass. NetworkManager-wait-online (6 s) was queued, so it was
    always 5 s, plus 0.3 s for agetty and login. This was milestone 006's
    suspect, not the banner's network addresses (`/etc/issue.d/IP.issue`).
    A drop-in sets `Type=simple`.
  - **NetworkManager, 3.1 s.** Every login session, the autologin's too,
    and the user manager wait for systemd-user-sessions, which was
    `After=network.target`, which comes when NetworkManager has started.
    It takes 3-3.6 s: four rounds of `netplan generate` and a systemd
    daemon-reload, which it does on every start (Raspberry Pi's netplan
    patches; `nmcli connection reload` does the same). setup.sh installs
    the packaged unit without `network.target` in its `After=`, made again
    from the package on every run (a drop-in can't remove an ordering).
    NetworkManager now comes up 3.5 s after the session opens, and ssh
    with it, a second earlier than before.
  - **cloud-init, 1 s or more.** The Imager's first-boot setup (user,
    ssh, Wi-Fi), run again on every boot: 0.98 s in the chain to
    sysinit.target. Its config stages also pulled in
    network-online.target, so NetworkManager-wait-online.
    `/etc/cloud/cloud-init.disabled` turns it off, and its generator then
    stops at once; systemd's start to local-fs.target went from 2.52 s to
    2.07-2.08 s, this or `quiet`. The Wi-Fi profile it wrote stays: it's
    in `/etc/netplan`.
  - **`quiet`** on the kernel command line: no boot messages on the TV.
    The kernel reached systemd in 1.24-1.25 s, against 1.44 s, likely
    from printing less to the serial console at 115200 baud.
  - **The shutdown, 2.5 s.** The supervisor took 2.4 s to stop on every
    restart with a game running: Quit's 3 s grace timer
    (`threading.Timer`) was a thread the interpreter joined at exit. Its
    timers are daemon threads now (`later`). `StopAfterQuit` (2, after a
    Quit and after a Restart) takes 5.0 s on the old supervisor at a 5 s
    grace, and passes now. NetworkManager's 0.6 s stop is the slowest
    since.
  - **The launcher** watches the power button from its first frame:
    python3-evdev imports asyncio, 0.13 s of a cold import alone. At boot
    the launcher took 1.25-1.32 s from its process to its window before
    and after, so the gain is lost in the noise.
    `test_launcher_ui.test_the_power_button_is_watched_from_the_first_frame`
    and `test_power.ImportTest` fail on the old launcher.
  - **labwc's autostart** no longer runs `dbus-update-activation-environment`:
    labwc runs it itself. Its own `systemctl --user import-environment`
    stays: labwc's runs in the background, and couchmix.target needs the
    variables. Socket to couchmix.target: 0.26-0.28 s before and after
    (0.70 s in R2).
- **What's left:**
  - **The bootloader and firmware, 10 s of every restart.** Their log
    starts 5.4 s after the reset (the EEPROM bootloader before that logs
    only to the UART, `BOOT_UART=1`); then the HDMI EDID at 6.3 s, the
    initramfs (16 MB) loaded by 7.3, the command line read at 7.8, and
    1.9 s more to the device tree; "Starting OS" at 10.0 s. Not changed:
    the bootloader's settings are in its EEPROM.
  - **The initramfs, about 1.3 s of a restart, tried and not kept.** R3
    booted once through tryboot with `auto_initramfs=0` (and
    `rootwait=10 panic=10`, so a failure would have come back to the
    normal config): the firmware reached "Starting OS" at 9.14 s instead
    of 10.0, and the kernel reached systemd in 0.81 s instead of 1.25.
    The kernel has the SD card's driver and ext4 built in, and the
    initramfs's own scripts are first-boot ones (resizing, the Imager's
    fixups) and a watchdog disarm. Not kept: a kernel update that moved
    either driver into a module would leave the console unable to boot
    until `config.txt` is edited on another computer. It's one line in
    `config.txt` if wanted.
  - **Bluetooth's firmware, 0.9 s some boots.** The BCM4345C0 patch takes
    0.7 s to go over the UART. When that happens before sysinit.target
    (R3, R4), systemd logs nothing until it's done and sysinit.target
    comes 0.9 s late; when it happens after (R2, R5), nothing waits.
    Why isn't found. R4's 9.0 s is this.
  - **labwc, 1.6-2.0 s** from its process to its Wayland socket at
    boot, against about 0.3 s in a session restart with the page cache
    dropped. Most of it is EGL (Mesa) starting, 0.9 s at boot, while
    NetworkManager's netplan rounds reload systemd four times and the user
    manager starts PipeWire.
  - **NetworkManager's netplan rounds, 2.6 s** each time it starts. With
    the Wi-Fi profile as a NetworkManager keyfile instead of netplan they
    would go, but that is a Wi-Fi configuration change, so it isn't done.
  - **The launcher, 1.25-1.32 s** from its process to its window at boot
    (0.47 s warm). Started with labwc instead of after couchmix-system,
    its imports would overlap labwc's 2 s: an estimated 0.5-0.9 s, but
    it would then have to wait for Wayland and couchmix-system's mode
    itself.
  - **The TV:** labwc comes up in the TV's preferred mode (4K30 here) and
    couchmix-system sets 1080p60 about 0.5 s later, so the TV syncs twice. How
    long it shows nothing isn't in these numbers.
- **Nothing broke:** after each restart all five services were active,
  1080p60 was set before the first frame, the volume and settings were
  kept, and the launcher restored its place. The game quit (rc 0)
  0.13-0.15 s after the press. After the last restart (R5): ssh up 7.3 s after
  the kernel, Wi-Fi connected, bluetoothd powered and pairable with the
  8BitDo still bonded (nothing paired or forgotten), PipeWire's HDMI sink
  at 80%, and the bench's `audio` recorded the probe's tone with its 5
  pause gaps. The bench's quick checks (`home_resume_coop`,
  `launch_progress`, `restart_game`, `quit`) passed.
- **Suites:** launcher logic 234 on the Mac; headless UI, Settings and
  power 52 and end to end 12 in `m5-sim`; the library suite 278 (8
  skipped) in `couchmix-sim`; the scope tests 14 in the systemd sim; the
  soak, sweep and log-reader tests 85 (2 skipped) on the Mac.
- **On the Pi outside the repo:** setup.sh made
  `/etc/cloud/cloud-init.disabled`,
  `/etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf`,
  `/etc/systemd/system/systemd-user-sessions.service`, and added `quiet`
  to `cmdline.txt` (its "boot time" section says how to undo them).
  Temporary and reverted: the persistent journal
  (`/etc/systemd/journald.conf.d/m11-persistent.conf`, the files in
  `/var/log/journal`), `labwc -d` in `.bash_profile` for two boots, and
  `tryboot.txt` and `cmdline-tryboot.txt` for R3. Results are in
  `~/couchmix/results/boot-*` and `~/couchmix/results/m11-boot/` (the
  helper scripts, labwc's debug logs and the five shutdowns' journals).
- **Review** (branch `m11-review`, deployed; no reboot, so neither fix has
  booted on the Pi yet):
  - **labwc can now lose a race with the display's driver.** In R5's
    kernel log v3d (render only) registers at 2.87 s and vc4, the display,
    at 3.18 s; labwc's process started at 3.96 s (4.00-4.92 s in R2-R4),
    against 13.6 s before the change. wlroots 0.20 waits for a DRM device only when there is
    none at all, and skips one that can't drive a display, so a labwc
    started between the two finds no GPU and exits at once. getty@'s own
    settings start the autologin again at once and stop after five starts
    in 10 s: a blank TV until a reboot, ssh unaffected. None of the five
    boots hit it. The drop-in (now `spike/pi/boot/getty-tty1.conf`, still
    `Type=simple`) waits 1 s between tries and allows 30 a minute, about
    40 s for vc4. `test_boot.GettyRetries`: a stand-in for getty@ whose
    "labwc" fails until "vc4" appears 2-2.5 s in; with the first drop-in
    it has given up for good by then, with this one it runs after 3
    starts. Waiting for vc4 before `exec labwc` would save that second,
    but it's a step in every boot that only a reboot can test.
  - **The copied systemd-user-sessions unit** hides the packaged one. Were
    it to name a program that's gone, it would fail, `/run/nologin` would
    stay, and every login but root's would be refused, ssh's too. setup.sh
    now checks that the program is there, and when the packaged unit isn't
    what it expects it removes its copy, so the packaged unit (3 s slower)
    comes back, rather than leaving the old copy in place. A systemd
    upgrade that changes the unit is followed at the next setup.sh.
    `test_boot.SetupBoot` (5) runs setup.sh's "boot time" section on a
    fake root: a first run, then one with nothing to do and no reboot; the
    first drop-in replaced; a changed unit followed; one that can't start
    dropped; someone else's copy left alone. Four fail on `m11-boot`.
  - **Shutdown order:** NetworkManager and wpa_supplicant now stop
    alongside the user manager rather than after the sessions (R5: all
    three began at 125.49 s; the user manager was done 0.15 s later,
    NetworkManager 0.64 s). Nothing of the console's needs the network to
    stop.
  - **Checked, no change:** with no network or a slow DHCP nothing waits:
    `network-online.target` isn't in the boot any more, and ssh is
    `After=network.target` as before. With the TV off, vc4 and its
    connectors are there anyway. Bluetooth: hci0's patch was done at
    4.15 s and couchmix-bt started at 6.52 s; it waits for an adapter if
    there isn't one. Sound: vc4's HDMI audio devices come with it, before
    the user manager (3.58 s), and couchmix-system follows PipeWire. No
    pads: nothing at boot waits for one. labwc updates D-Bus's activation
    environment itself (`DBUS_SESSION_BUS_ADDRESS` is in its environment).
    The power button powers off until the launcher holds its inhibitor,
    now from its first frame (7.99 s) rather than its start (15.70 s
    before). The temporary changes are gone: no tryboot files,
    `auto_initramfs=1`, the journal volatile, `.bash_profile` as it was.

### After the review

One more real restart on the Pi, at `5ee1a3b` with the review's getty
drop-in: 7.97 s from the kernel to the launcher's first frame, getty's
`NRestarts` 0, all five services up, the 8BitDo still bonded, HDMI sound
at its volume.

