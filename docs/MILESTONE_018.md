# Milestone 018: Wi-Fi and first-time setup, and the hands-on fixes

Two parts. The fixes from the hands-on session of 2026-10-06 (milestones
015-017). Then Wi-Fi from the controller, and a first-time setup, so a new
household never needs a computer: today Wi-Fi is set with Raspberry Pi
Imager.

## Part 1: the hands-on fixes

1. **Player order.** No Done button until every connected pad has pressed
   A. Then Done appears, focused. B leaves at any time.
2. **Re-pairing a known pad.**
   - The session: a pad the Pi already has a pairing for, seen in pairing
     mode on the pairing screen, is paired fresh. The stale pairing is
     removed first, instead of trying to reconnect it.
   - On 2026-10-06 the 8BitDo, put into pairing mode mid-game, dropped its
     own pairing. The Pi's reconnects then flapped a dozen times and
     failed, and every fresh Pair failed with AlreadyExists.
   - A session's three-tries limit for a pad doesn't lock out a pad that
     needs this.
   - Repeat the hands-on case in the sim with the fake backend: a bonded
     pad whose key no longer works.
3. **The controller test screen.**
   - A tap of B lights up like any button. Holding B for 2 s leaves, with
     a ring filling around a "Hold B to leave" hint.
   - The triggers drive the motors: ZL the left, ZR the right, the
     strength following an analogue trigger.
   - The Rumble button goes.
   - The test's rumble goes through the fast raw-HID path for Switch pads,
     as the runner does since milestone 013. Through the kernel, the
     8BitDo felt nothing.
4. **Edit profile's hints.** With Delete profile focused, A reads "Delete
   profile", so it isn't confused with X's "Delete" for a letter.

## Part 2: Wi-Fi and first-time setup

- **Settings > Network:**
  - The current network, with its signal, and "Connected" or what's
    wrong. A list of nearby networks, strongest first, with a lock on
    secured ones.
  - Choose a network to join. A secured one asks for its password on the
    pad's keyboard: characters hidden, with a Show toggle, and the usual
    symbols reachable.
  - Joining shows progress, then success or a plain sentence: wrong
    password, out of range, no internet.
  - Forget a network, with a confirm on Cancel.
  - Ethernet, when plugged in, shows as connected, above Wi-Fi.
- **Never cut off.**
  - Joining a new network keeps the old profile until the new one works.
  - If the new one fails, the Pi goes back to the old one by itself, and
    says so.
  - Forgetting the network in use asks twice.
- **Who does it:** couchmix-system, through NetworkManager (`nmcli` or its
  D-Bus API: whatever works as the console's user without a password;
  add a polkit rule through setup.sh if needed). The launcher only draws.
  The Pi's network is the netplan-made profile `netplan-wlan0-Azule`, and
  new ones must survive a reboot.
- **First-time setup**, on a console that has never been set up (a marker
  file setup.sh doesn't write, so the user's Pi skips it), in order:
  1. **Connect a controller:** the pairing screen.
  2. **Wi-Fi:** skipped if the Pi is already online, by cable or by
     Imager's settings.
  3. **Who's playing:** name the first profile and pick its colour (the
     Add profile screen; it renames Player 1).
  4. **TV check:** the automatic mode, with "Does this look right?". Keep,
     or open the mode picker.

  It ends on home. Each step is the design's own screens with a simple
  "Step N of 4" header. A hidden way to run it again exists for testing:
  a supervisor or system command, not a menu.
- **Tests:**
  - in the sim: NetworkManager faked, with python-dbusmock's NM template or
    a fake `nmcli`, covering join, a wrong password, a fallback to the old
    network, and forget;
  - the first-time setup driven end to end in the sim;
  - screenshots in both modes.
- **On the Pi without the user:** scanning only, plus the Network screen
  showing the real current network. Nothing is joined, forgotten or
  changed.
- **With the user, at the couch:** rejoin the same network, the user
  typing the password on the pad, and a wrong password falling back. A
  first-time setup run with the hidden command.

## Success criteria

- The four fixes, each by test and by the user's hands.
- Wi-Fi can be joined, changed and forgotten from the controller, and a
  failed join never leaves the Pi offline.
- A fresh console goes from nothing to home with only a pad.
- Everything that passed before still passes.
