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
