# Milestone 013: Silent pads and the 8BitDo's rumble

The second hands-on session (2026-10-04, evening) checked milestone 012 on
the real 8BitDo. Most of it works:
- A and B follow the labels;
- the LED shows player 1;
- holding Home turns the pad off with no power menu;
- the power button opens the power menu on Cancel;
- the pairing screen opens by itself, stays until closed, and paired the
  pad from the sofa 16 s after it opened.

It also found three problems.

## Findings

1. **A pad that connects during a fast discovery burst comes up silent.**
   BlueZ says Connected, and hid-nintendo sets the pad up (calibration,
   player LED, both input devices). Then the pad sends nothing at all: no
   buttons, and not even the motion sensor, which a live pad streams
   nonstop (about 220 reports a second). Holding Home didn't power it off.
   It stayed that way until the Pi disconnected it, and the next connect
   was fine.

   | When | Discovery at connect | Result |
   |---|---|---|
   | Morning, auto-pair (milestone 012's finding 7) | the watch's bursts | silent |
   | 30861: a fresh pairing on the screen | fast bursts (5 s / 15 s) | silent |
   | 30947: reconnect after off/on, screen open | fast bursts | silent |
   | 30270: reconnect, screen open for a while | slow bursts (1.5 s / 60 s) | alive |
   | 31087: reconnect after a Pi-side disconnect | slow, between bursts | alive |

   The working theory is that inquiry running while the pad pages in, or
   during hid-nintendo's setup, leaves it connected but not reporting.
   Milestone 012's 5 s settle after a connect doesn't prevent it.
2. **Rumble on the 8BitDo only pulses.** The runner's fix (a held rumble
   refreshed every 500 ms) still gives about one second. The same happens
   straight through evdev, with no runner or SDL:

   | Test | Felt |
   |---|---|
   | one FF_RUMBLE effect, 5 s long | nothing |
   | the same effect replayed every 50 ms | one jolt |
   | re-uploaded every 50 ms, strength alternating slightly | a jolt about once a second, "like a heartbeat" |

   So it's hid-nintendo with this pad, not Couchmix.
3. **The power button's press arrives twice,** 6 ms apart (two
   `power_button` records). The menu opens once.

## Tasks

1. **Silent pads,** in couchmix-bt and couchmix-input:
   - **No discovery around a connection.** Discovery stays off while any
     gamepad is connecting or being set up, and for a while after (start
     with 15 s). A burst that would start then waits.
   - **A backstop.** A gamepad that sends no reports at all (motion
     sensor included) in its first 5 s connected is disconnected once,
     logged, and backed off as milestone 012's no-input check is. It
     reconnects on its own or with a tap of Home.
   - **Find the root cause if possible.** btmon on the Pi during a connect
     in a burst and out of one (the HCI side: inquiry vs page, the
     connection's mode and the L2CAP channels), and hid-nintendo's setup.
     The pad's own presses need the user, so build so that the user's next
     session can confirm it in a minute.
2. **Rumble:**
   - Read hid-nintendo's rumble path in the Pi's kernel (6.18,
     `drivers/hid/hid-nintendo.c`): how it queues and sends rumble, and
     what makes it stop.
   - Measure over the air with btmon what the Pi actually sends to the pad
     (output reports 0x10 and 0x01 carry rumble) for each of the three
     tests above, and for the runner's path.
   - Then fix it where it belongs:
     - in the runner, if a send pattern keeps it steady;
     - in a kernel patch, as a recommendation for the user;
     - or by driving Switch pads' rumble through hidraw, as SDL's HIDAPI
       Switch driver does, only if that doesn't fight hid-nintendo.
   - Write down what's verified and what needs the user's hands.
3. **The power button:** one press, one menu, from wherever the second
   event comes.

## Success criteria

- The pad is never left connected and silent: the backstop catches it
  within about 5 s, logged.
- Discovery is never on while a gamepad connects (bt-events show it).
- The rumble path is understood, with over-the-air numbers. A fix gives
  steady rumble on the 8BitDo, to be felt in the next session, or there's
  a clear reason it can't.
- Everything that passed before still passes.
