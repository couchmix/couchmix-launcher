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

## Results

Branch `m18`, from `d3912f1`. Everything in the spec is built, with tests,
and checked in the sim and on the Pi without hands. On the Pi nothing was
joined, forgotten or changed on the network, and nothing was paired or
removed. Left for the user: the hands-on list (HANDS_ON.md, "Milestone
018"), which is where a real join, a real wrong password and the setup on
real hardware get tried.

In short:
- The four fixes are in, each with tests. The re-pairing one replays the
  10-06 case in the sim: a bonded pad that drops its own key, heard in
  pairing mode, is paired fresh in one go.
- The test screen's triggers rumble a Switch pad through hidraw. On the
  Pi, against the real hid-nintendo, a held trigger got a packet at least
  every 41 ms, and letting go silenced it 11 ms later.
- Wi-Fi can be joined, re-joined with a new password and forgotten from
  the pad. A join that fails goes back to the network that worked, by
  itself, and says so. This was tested against the real `nmcli` talking
  to python-dbusmock's NetworkManager, and against the sim's pretend
  `nmcli`. On the Pi the Network screen shows Azule, connected, and a real
  scan's list.
- The first-time setup runs on a console with a marker file, which
  setup.sh doesn't write. It was driven end to end in the sim with only
  the pad, all four steps. On the user's Pi the marker isn't there and
  couchmix-system says `setup: {"wanted": false}`.
- The bench passes as before (37 pass, `stale_input_sigstop` fails as it
  always has, `pairing` and `multi_pair` need the fake backend), with one
  new check. Milestone 014's numbers hold.

### What was built

**The fixes:**
1. **Player order** (`console.py`, `Order.qml`): no Done until every
   connected pad has pressed A. Then Done appears, focused. B leaves at
   any time.
2. **Re-pairing a known pad** (`spike/bt/couchmix_bt.py`):
   - On the pairing screen, a pad the Pi has a pairing for that's heard by
     inquiry is waking up or in pairing mode. If it doesn't connect by
     itself within 2 s (`--repair-grace`) and stay connected 1 s, its key
     is taken as gone. The stale pairing is removed and the pad paired
     fresh. A Pair answered AlreadyExists does the same.
   - Each time that happens the pad's tries start over, so the
     three-tries limit doesn't lock it out. That's at most 3 times a
     session (`MULTI_FRESH`), so a removal that never takes still ends.
   - A pad forgotten from anywhere else (Settings, `bluetoothctl`) starts
     over too.
   - After a Pair, BlueZ connects a HID pad by itself. Our Connect waits
     3 s for that (`--self-connect`) instead of racing it: on 10-06 our
     Connect began 70 ms after BlueZ's, and both failed.
   - The fake backend has a `stale` op for the 10-06 case: a bonded pad
     whose key no longer works, whose link flaps and whose Pair says
     AlreadyExists until the pairing is removed.
3. **The controller test screen:**
   - A tap of B lights up like any button. Holding B (by its label: the
     bottom button on a Nintendo pad) for 2 s leaves, with a ring filling
     around the B in a "Hold B to leave" hint. The Rumble button is gone.
     The subtitle says "Pull LT and RT to feel each motor", in the pad's
     own names.
   - The triggers drive the motors in couchmix-input: the left trigger
     the left (low) motor, the right trigger the right one, the strength
     following the pull. Both triggers moving in one read are one change.
     The motors stop when the test does.
   - **Switch pads** that hid-nintendo drives get report 0x10 on their
     hidraw node. This is a Python port of the fork's
     `src/switch_rumble.h`: its amplitude table, the default 160 and
     320 Hz, a packet on each change and every 40 ms while it lasts
     (never closer than 30 ms), and a silent one to stop. Any other pad
     goes through SDL, renewed every 100 ms. The `rumble` command takes
     the same path and its reply says which one.
4. **Edit profile's hints:** with Delete profile focused, A reads "Delete
   profile".

**couchmix-system** (new `network.py`, `service.py`):
- **Through `nmcli`** (no new packages), on a thread of its own, one job
  at a time. It reads the devices, the saved connections, which one is
  up, NetworkManager's connectivity and the nearby networks (one per
  name, strongest first). It reads again whenever `nmcli monitor` says
  something changed, and every minute (not while a game is in front).
  A scan happens only while the Network screen or the setup's Wi-Fi step
  is up, and at most every 10 s.
- **Commands:** `network`, `wifi_scan`, `wifi_join` (`ssid`, and
  `password` if needed) and `wifi_forget` (`ssid`). The state's `network`
  holds what's there plus the job under way: starting, connecting,
  checking, falling_back, then done with joined, fell_back,
  fallback_failed or failed, and an error word (wrong_password,
  out_of_range, no_internet, portal, needs_password, unsupported,
  no_wifi).
- **Never cut off:**
  - A password (a new network, or Enter password on a saved one) makes a
    connection of its own, `couchmix-trial-<name>`, with autoconnect off.
    The one in use is left alone.
  - The join worked if NetworkManager brings it up (`nmcli -w 45 con up`)
    and, when the console was online before, its own check says full
    within 10 s.
  - If it worked, the trial is renamed to the network's name with
    autoconnect on, so it comes back after a reboot. Other connections
    stay as they were.
  - If it failed, the trial is deleted and the old network is brought up
    again, unless NetworkManager already went back to it by itself.
  - A trial left by a crash is deleted at the next start, unless it's
    the one up.
  - Up with no internet is kept only if the console had none before.
  - Forget deletes every saved connection with that name.
- **Passwords** are never logged: the command log shows `password: true`.
  `nmcli` gets one on its command line for the moment the connection is
  made, as `nmcli dev wifi connect` would.
- **The first-time setup's marker** is `~/couchmix/first-setup`
  (`--setup-marker`). The state's `setup.wanted` says whether it's
  there. `{"cmd": "setup", "run": true}` makes it (the hidden way to run
  the setup again), and `{"cmd": "setup", "done": true}` (the launcher,
  at the end) takes it away.
- **polkit** (`spike/pi/setup.sh`, "Wi-Fi from the controller"): it
  installs `/etc/polkit-1/rules.d/50-couchmix-network.rules` (root:polkitd,
  0640). The rule says yes, with no password, when the subject is the
  console's user (`couchmix`) and the action is one of exactly these:
  - `org.freedesktop.NetworkManager.settings.modify.system`: add, change
    and delete system connections;
  - `org.freedesktop.NetworkManager.network-control`: bring connections
    up and down;
  - `org.freedesktop.NetworkManager.wifi.scan`: ask for a scan.

  Nothing else: not turning Wi-Fi or networking off, the hostname, global
  DNS, sleep, or anything outside NetworkManager. NetworkManager's own
  policy and Debian's rule already allow these for an active local
  session. The rule makes it so whatever logind thinks of the user
  service's session.

**The launcher** (new `netsetup.py`, `osk.py`'s password keyboard, four
new QML screens):
- **Settings > Network**, a section after Controllers:
  - Ethernet when plugged in, then the Wi-Fi network in use with a signal
    fan (four bars), a lock if secured, and "Connected" or what's wrong.
  - Under it, nearby networks, strongest first: five, or three with
    Ethernet above.
  - A on a network that isn't saved joins it, asking for the password if
    it's secured. On a saved one it offers Join, Enter password and
    Forget, and on the one in use, Enter password and Forget.
- **The password keyboard** (`WifiPassword.qml`): US keys with every
  symbol under Shift. Characters are dots until Show, with no capital
  added. It takes 8 to 63 characters (or 64 hex), and Join or Start
  joins.
- **Joining** (`WifiJoin.qml`): Connecting..., then Checking the
  internet..., then "Connected to X" or a sentence: "That password didn't
  work. Back on Azule.", "X is out of range.", "X has no internet." After
  a wrong password, A is Try again, which goes back to the keyboard with
  what was typed. B leaves while it joins, and a toast says how it went.
- **Forget** asks "Forget X?" on Cancel. For the network in use it asks a
  second time: "The console is on X now. It goes offline until it joins
  another network."
- **The first-time setup** comes up while couchmix-system says it's
  wanted. The top bar shows "Step N of 4" in place of the clock and
  buttons. Home does nothing, and B goes back a step.
  1. The pairing screen; A is Next.
  2. Wi-Fi (`SetupWifi.qml`): the networks nearby, then "Set up Wi-Fi
     later" at the end of the list. It's skipped if the console is online
     already.
  3. "Who's playing?": the Add profile screen on the active profile, so
     it renames Player 1. Start, or A on Save, is Next.
  4. The TV check (`SetupTv.qml`): the mode in use with "Does this look
     right?". Keep changes nothing; Choose another opens the mode picker.

  It ends on home, and the marker goes.

**The sim, the bench and the shots:**
- `system/sim/fake_nmcli.py` is a pretend `nmcli` for the sim and the
  headless tests: six networks (WPA2, WPA3, open with a portal, no
  internet, WEP), saved connections, wrong passwords, Ethernet plugged in
  and out, and `monitor`.
- `drive.py screens` has a milestone 018 part, all on the sim's pad:
  - the Network screen and its scan;
  - Upstairs joined with a password typed on the keyboard;
  - a wrong password on Neighbours 5G, back on Upstairs;
  - the network menu, and forgetting the network in use, asked twice and
    cancelled;
  - Ethernet above Wi-Fi;
  - no password in any log;
  - the fake's bonded pad dropping its key, paired fresh on the pairing
    screen;
  - the setup, by its hidden command, through all four steps (joining
    Couchmix Home at step 2) to home.

  Order's Done, the B hold and the triggers are in the earlier parts.
- The bench has a new check, `network_screen`. It opens Settings >
  Network and checks the screen shows couchmix-system's network, the
  same one `nmcli` says, and that a scan was asked for. It never presses
  a network. `pad_test` now taps B (shown, stays), pulls the triggers
  (couchmix-input's motors records) and holds B to leave.
- `pi_shots.py` shoots the Network section and the B hold.
- `spike/tests/pad_test_rumble_pi_test.py` is a Pi test of the triggers'
  rumble through hidraw. It uses the bench's fake Bluetooth Pro
  Controller, driven by the real hid-nintendo.

### Tests

| Suite | Where | Result |
|---|---|---|
| Launcher logic (new `test_console_network`, 26) | the Mac | 470 |
| `test_launcher_ui`, `test_system_ui`, `test_settings_ui`, `test_library_screens`, `test_power`, `test_sockets`, `test_profiles_ui`, new `test_network_ui` | `m5-sim` | 96 (4 new) |
| Launcher end to end (`test_launcher_library`), `test_power_real` | `m5-sim` | 12, 2 |
| Library and supervisor (`run-library-tests.sh`) | `couchmix-sim`, no network | 304, 8 skipped |
| couchmix-system (new `test_network`, 35) | the Mac; `m5-sim` | 156, 15 skipped; 156, 13 skipped |
| `test_network`'s `Dbusmock`: the real `nmcli` against python-dbusmock's NetworkManager | `m18-nm-test` (`system/sim/nm`) | 35 |
| couchmix-bt against python-dbusmock's BlueZ (the 10-06 case among the new ones) | `m13-cmbt-test` | 98 |
| couchmix-input (new `SwitchRumbleTest`) | the Mac; `couchmix-sim` with `/dev/uinput` | 62, 4 skipped; 62 |
| couchmix-dev (`test_tool`) | its Docker image | 68, 4 skipped |
| The bench's, soak's and sweep's | the Mac | 87, 2 skipped |
| `run.sh screens` light, dark; `design`; `real` | `m5-sim` | 121, 122, 35 and 11 checks pass |
| The uinput bench, Qt launcher | `m5-sim`, `/dev` | 32 pass, `stale_input_sigstop` fails, 7 skipped (systemd, uhid, and `network_screen`: no NetworkManager) |

`test_network` runs the same 13 cases against both fakes: what it
reads; joining a new network; a wrong password falling back; the network
in use with a wrong password and with its own; out of range; no
internet, with and without a network before it; open, saved and
unsupported networks; forget; a trial left by a crash; no password in
the log; and what it refuses. The
python-dbusmock template needed overrides to behave like the real thing:
an activation that checks the access point and the password and fails
with reason 7 or 53, an `Update2` that replaces the settings, and the
active access point. They're in `system/tests/nm_mock.py`. `nmcli`'s
secret agent only trusts a NetworkManager that's root's, so that image
runs as root.

`test_network_ui` draws the Network screen, the keyboard, a join and a
wrong password, forgetting, and the four setup steps, in both modes,
against the real couchmix-system with the pretend `nmcli`, with contrast
checks.

The sim's Settings mockup comparison now leaves out the section list
below Controllers. Network pushes Storage, About and Power down a row,
which the mockup doesn't have. Settings is 0.50% and 0.48% off its
mockup, light and dark.

`docs/design/compare/` has the sim's screens, light beside dark (89, 21
new): Order with Done, the B hold, the Network screen (with Ethernet
too), the network menu, the keyboard empty and typed, joining, joined,
the wrong password, both forget questions, the stale pad paired fresh,
and the setup's steps.

### On the Pi

Before deploying I saved the NetworkManager connections, the devices,
the netplan files' sha256s and the Bluetooth pairings
(`results/m18/before-network-bt.txt`). I deployed with `deploy.sh`, which
installed the polkit rule, and restarted all five services. There were
no hands.

- **Permissions:** `nmcli general permissions`, from ssh, says yes for
  network-control, settings.modify.system and wifi.scan. The rest say
  auth or no.
- **Network:** couchmix-system's state says Azule, WPA2, signal 57-72,
  connectivity full, saved: Azule. Its scan found Azule and Azule-guest.
  The `network_screen` check passed: the screen showed Azule, as `nmcli`
  does, and a scan was asked for.
- **The bench** (`checks --pad uinput`, `bench-20261006-120209`): 37
  pass, `stale_input_sigstop` fails as always, `pairing` and
  `multi_pair` skip. Home p95 was 28.3 ms (SIGSTOP) and 22.4 ms
  (cooperative), and `restart_launcher` took 0.98 s. `pad_test`: every
  button, stick and trigger shown; Home, Start and a tap of B did
  nothing; the triggers drove the motors; still there at 1.2 s of B held,
  gone at 2.04 s.
- **Trigger rumble through hidraw** (`pad_test_rumble_pi_test.py`): ZL
  held got 37 packets, the first 31 ms after the pull, never more than
  41 ms apart, left motor only. Let go, a silent one came 11 ms later and
  nothing after. ZR was the same on the right motor, and nothing came
  after the test ended. Through the kernel this was a packet about every
  5 s (milestone 013).
- **Performance**, by `m4measure.py q` (`results/m18/m4m`):

  | | Criterion | Milestone 017 | Now |
  |---|---|---|---|
  | Dropped frames browsing | 0 | 0 of 5,863 | 0 of 5,863 (5 min, 1,183 presses; longest frame 20.7 ms) |
  | CPU animating / hidden | under 10% / 0 | 5.49% / 0.00% | 5.49% / 0.00% |
  | Home p95 | under 30 ms | 22.4 ms (cooperative, 20 cycles) | 21.4 ms (cooperative, 20 cycles); the bench's 28.3 and 22.4 ms |
  | PSS | under 200 MB | 147.2 / 157.5 MB | 149.1 MB at rest, 159.8 MB after browsing |
  | Restart after a kill / cold | under 2 s | 1.21 s / 1.65 s | 1.19 s (1.17-1.22) / 1.67 s |

  GPU memory was 71 MB at rest and 120 MB after browsing. Games behind
  the launcher, hidden against its unit stopped: probe 492.6 vs 492.6 fps,
  blocks4-wat 175.8 vs 170.2, apitest 148.5 vs 148.3.
- **Screenshots by grim** (`pi_shots.py`; light, then dark, then light):
  the screens as before, plus the Network section (on it, and in it on
  Azule) and the test screen with B held, the ring part way. They're in
  `docs/design/pi/`, light beside dark, and full size on the Pi in
  `results/m18/shots/`. The profile screens weren't shot this time: the
  Pi has two profiles now (Player 1 and Chris), and `pi_shots` only does
  them from one, so as not to touch the user's. Milestone 017's are still
  there.
- **Found in `pi_shots.py`:** after the reboot in milestone 017, the
  launcher's log still held the last boot's records, whose clock was
  ahead. `pi_shots` matched those first, so it pressed B on the slow
  start before the starting screen was up ("B didn't cancel the slow
  start"). It now reads the log from where it ended when it started, as
  the bench does. The second run had no notes but the profiles one.
- **The first-time setup** wasn't run. `~/couchmix/first-setup` isn't
  there and `status` says `setup: {"wanted": false}`, so the user's
  console never shows it.
- **Nothing changed:** after everything, the connections (names, uuids,
  autoconnect), the devices, the netplan files' sha256s and the
  Bluetooth pairings are the same as before. No `couchmix-trial-`
  connection was ever made. The only thing touched was the files
  netplan's generator writes into `/run/NetworkManager/system-connections`.
  `setup.sh`'s `daemon-reload` rewrites them from the same netplan files,
  same sizes, as every deploy has done, and NetworkManager logged nothing.
- **Left running:** this branch's code, all five services active, home
  in light, the screen awake, Screen off after at 15 minutes, the pairing
  screen closed. Two profiles as found, Player 1 (active) and Chris. The
  8BitDo is still paired.

### Left

- **The hands-on list:** the four fixes by hand, a wrong password on the
  real Wi-Fi falling back, Azule re-joined with its password typed on the
  pad, and the setup by its hidden command. How long the real
  NetworkManager takes to give up on a wrong password is still unknown:
  `nmcli -w 45` allows up to 45 s, then the way back.
- **Enter password on Azule leaves two connections for it**: Imager's
  netplan one and the new one, both autoconnect. That's harmless, and
  Forget takes both. Replacing Imager's in place would mean the old one
  is gone before the new one is known to work.
- **Not supported:** WEP and 802.1X (WPA Enterprise) networks, and
  signing in to a captive portal, each of which says so in a sentence.
  Hidden networks aren't listed, and there's no way to type a name.
- **The image for a new household**, with the marker in it, isn't made.
  Nothing builds images yet. `{"cmd": "setup", "run": true}` stands in
  for it.
- **The setup's Wi-Fi step** puts "Set up Wi-Fi later" after every
  network, so with a long list it's a scroll away. B goes back a step,
  not past it.

## Review

A review of `m18` (branch `m18-review`, from `d2b0f7d`) confirmed 25
findings across four lenses (network, Bluetooth, the launcher's flows,
regressions) and refuted one. Four were major: no internet check on the
Pi, the password rebuildable from the logs, Connect skipped after a Pair,
and the setup's Wi-Fi list losing its focus. This branch fixes 23, each
with a test. It leaves two (the Imager's copy of the password, and a sim
flake that needs no change) and skips the `setup.sh` half of one fix, all
said why below. Some of the Results above no longer hold, and this
section replaces them: `--self-connect` is gone, "Set up Wi-Fi later"
moved, B after it goes back to the list, and the fallback can take longer
than "up to 45 s" in the worst case.

### Fixed

**couchmix-system (network.py)**
- **No internet check on the Pi** (major). The Pi's NetworkManager has no
  `[connectivity]` configured (`ConnectivityCheckAvailable` false), so it
  says full for any network that's up. A join to a network with DHCP and
  no way out, or a portal, was kept with autoconnect on, and the network
  that worked was dropped. "X has no internet" could never show on the
  console, and the setup's "online already" took any link as online. Now
  couchmix-system reads `ConnectivityCheckAvailable` (through
  `dbus-send`, no root needed), and where it's false and NetworkManager
  says full, it fetches NetworkManager's GNOME check URL itself
  (`http://nmcheck.gnome.org/check_network_status.txt`, 5 s, on a thread so
  a hung name lookup can't hold it). That happens after each join, and for
  the network in use whenever it changes and every 5 minutes. `setup.sh`
  doesn't add a `[connectivity]` section: `deploy.sh` runs `setup.sh` on
  the Pi, and NetworkManager's configuration is off limits there beyond
  the polkit rule. A future image could add one, and the probe would then
  stand down by itself. Tests: `test_no_check_a_network_without_internet_goes_back`
  and `test_no_check_the_network_in_use_without_internet_says_so` run
  against both fakes, and a "check": false world was added to
  `fake_nmcli` and `nm_mock`. `CheckAvailable` reads `dbus-send`'s
  answer, in the form the Pi gives it.
- **A check that failed or timed out counted as a join that worked**
  (minor). nmcli failing gave "unknown", and "unknown" was success. Now a
  check that doesn't answer isn't a yes: `wait_online` keeps asking until
  `CHECK_S`, and with internet before, a join that's never confirmed goes
  back. Each check call gets 25 s, longer than NetworkManager's own 20.
  Tests: `test_a_check_that_never_answers_isnt_a_yes`, `..._keeps_a_network_when_there_was_none`.
- **The way back restarted NetworkManager's own reconnect** (minor). After
  a failed join, the old network is normally still activating by
  NetworkManager's autoconnect when couchmix-system looks, and a `con up`
  over it starts it over. Now it waits (`came_back`: started within 3 s,
  activated within 20) and brings it up only if NetworkManager doesn't.
  The worst case offline is about two minutes (a trial timing out at 45 s,
  or one up with no internet and a slow check, then the way back). A wrong
  password should take under half a minute. HANDS_ON step 6 says so
  now. `fake_nmcli` has `back_s` for a slow autoconnect. Tests:
  `test_the_way_back_is_networkmanagers_own`, `..._brought_up_when_networkmanager_doesnt`.
- **A restart mid-join kept a trial still connecting** (minor). `con
  show`'s DEVICE is filled while a connection activates, so a deploy or
  crash during a join renamed the trial to the network with autoconnect
  on, before anyone knew its password worked. Now a trial at start is kept
  only if it's activated and online. Otherwise it's deleted, and
  NetworkManager goes back to the old network. Test:
  `test_a_trial_still_connecting_or_without_internet_at_start_goes`.

**The password and the logs**
- **The Wi-Fi password could be rebuilt from the pad's presses** (major).
  `launcher.jsonl` logged every press (`pad_button`, with its action) and
  every focus move on the keyboard, and `input.jsonl` every press. Replayed
  on a fresh keyboard they spelled the password exactly. Now, while the
  password keyboard is up, the launcher logs no `pad_button` or
  `focus_moved`, only a count (`wifipass_close`, `presses`). It also tells
  couchmix-input (`{"cmd": "quiet", "on": true}`, sent as the screen
  changes, again when couchmix-input reconnects, and dropped with the
  client), which then logs presses without the action. `secret_free` and
  drive.py's `no_password_in_the_logs` now replay what's logged on a
  keyboard of their own and check it doesn't spell the password. The
  Pi's logs had no `wifipass_open` yet, so nothing needed truncating.
  Tests: `Review.test_the_password_cant_be_rebuilt_from_the_log`,
  `test_quiet_presses_are_logged_without_their_action`.

**couchmix-bt**
- **Connect never came after a Pair** (major). BlueZ's Pair leaves the
  link up (`Connected`) and connects no profile. The 3 s wait for "BlueZ's
  own connection" was met at once by that link, so Connect, the thing that
  opens the pad's HID, was skipped. On hardware every fresh pairing would
  have been a bond with no input. The milestone's premise, a race with
  BlueZ's own Connect 70 ms earlier, isn't in the 10-06 logs: that failure
  was our Connect after an SDP that had failed. Connect follows a Pair at
  once again, as it did before m18 and as worked on the Pi, and
  `--self-connect` is gone. Test:
  `test_multi_connect_follows_a_pair_that_leaves_the_link_up` (Pair
  brings the link up, Connect must still come), which fails on `m18`.
- **BlueZ dropping an unpaired pad reset its tries** (minor). Any removal
  couchmix-bt didn't make started a pad's tries over, including BlueZ
  expiring an unpaired device 30 s after it last heard it. So a pad left in
  pairing mode whose Pair kept failing got three more tries, and two more
  minutes of fast bursts, each time. Only a paired pad's removal resets
  them now. Tests: `test_multi_an_unpaired_pad_bluez_drops_keeps_its_tries`
  (fails on `m18`); `test_multi_forgetting_a_pad_starts_its_tries_over` now
  forgets a paired pad.

**couchmix-input**
- **A rumble too small to encode crashed the service** (minor). Below code
  1, nothing was written, `sent` stayed None and the next tick did
  `now - None`. On now means what's encoded. Tests: `test_a_rumble_too_small_to_feel_is_nothing_not_a_crash`,
  `test_a_strength_that_encodes_to_silence_is_off`.
- **A trigger held on the test screen buzzed through dim and off** (minor).
  The motors are silent while the screen is asleep and come back as the
  triggers stand when it wakes. The launcher also ends the test when the
  screen goes off. Tests: `test_the_screen_going_off_stops_a_tested_pads_motors`,
  `PadTest.test_the_screen_going_off_ends_it`.
- **The test's motors were gated only by the launcher** (minor). A game
  taking the pads now ends every pad test and stops every motor in
  couchmix-input itself, and `test_pad` and `rumble` are refused while it
  runs. Test: `test_a_game_ends_a_pad_test_and_its_motors`.

**The launcher**
- **The setup's Wi-Fi list kept its focus by row** (major). A rescan that
  reordered it moved the focus onto another network, and A could join an
  open one nobody chose. The focus is kept by network now (`setup_key`),
  as Settings keeps its rows by act. Test: `test_a_rescan_keeps_the_focus_on_its_network`.
- **Back to step 2 online, the next state threw it forward** (minor). Only
  coming online while the list is up skips the step now. Test:
  `test_back_to_wifi_online_already_stays_there`.
- **"Set up Wi-Fi later" was a scroll away, and B after it went to step 1**
  (minor, two findings). It's now always the list's last row in view,
  under four networks, and Up from the first network goes to it. After
  it, B from Who's playing comes back to the list, which was shown, not
  skipped. Tests: `test_set_up_wifi_later`, `test_later_is_one_press_away_however_many_networks`.
- **The marker's removal was fire-and-forget** (minor). With
  couchmix-system down at Keep, the next start ran the setup again. It's
  asked again whenever a state still says wanted (at most every 5 s), and
  the `setup` reply is read. Test: `test_the_markers_removal_is_asked_again`.
- **Who's playing before the profiles were in** (minor). The form had no
  profile, Start sent `add_profile`, and its reply left the setup stuck
  on home. Now the form waits ("Waiting for the console's profiles...")
  and renames the first profile once they come. An `add_profile` reply
  during the setup moves it on regardless. Test: `test_whos_playing_waits_for_the_profiles`.
- **Joins followed through the screen** (minor, two findings). A
  couchmix-system restart mid-join left "Connecting..." for good, and Home,
  the pairing screen or a second join dropped a join's result, including
  the busy sentence. The join (or forget) is now tracked apart from its
  screen (`net_job`). A state with no job, or another's, ends it with "The
  console lost track of it". Left by B, Home or pairing, a toast says how
  it went. Another join or forget waits for it ("Still joining X."), and a
  busy refusal says so. Tests: `Review.test_a_restart_mid_join_says_so`,
  `test_a_join_left_by_home_still_says_how_it_went`,
  `test_one_join_at_a_time_and_busy_says_so`, `test_busy_on_the_join_screen_says_why`.
- **A saved network's changed password offered only Done** (minor). A is
  now Enter password, an empty keyboard for it. Test:
  `test_a_saved_networks_password_that_no_longer_works`.
- **Forgetting an open network said "type its password"** (minor). It says
  "The console won't join it by itself any more." Test: `test_forgetting_an_open_network`.
- **The network menu's title ran out of its panel** (minor). A 32-character
  name now elides inside it. Test (headless):
  `test_a_long_network_name_stays_in_its_menu`, which fails on `m18`'s
  `Picker.qml`.
- **Who's playing's keyboard said Done, the hints Next** (minor). The key
  reads Next in the setup. Checked in `test_the_first_time_setup`.
- **Wi-Fi scans every 20 s with the screen off** (minor). Scans happen only
  while the screen is awake, with one as it wakes. Test: `Review.test_no_scans_in_the_dark`.

### Checked and left

- **The Imager's copy of the Wi-Fi password** (minor, left).
  `/boot/firmware/network-config` keeps Azule's password, readable by
  every uid and by anything that reads the card. Forget and Enter password
  don't touch it. Stripping it belongs in `setup.sh` or the image, but on
  this Pi that's changing network configuration, which the review mustn't
  do, and it would leave cloud-init a broken network if it's ever enabled
  again. Left for the image work: say if `setup.sh` should blank it.
- **The sim's `home_resume_sigstop` failure** (minor, no change). The
  flake was one run in three, under load. This review's `run.sh real` reports
  the bench's verdicts with drive.py's checks (below).
- **The password in nmcli's argv** (refuted). It is there for the moment
  `con add` runs, and `/proc` has no hidepid. But on this Pi no uid that
  could read it lacks a better way in: couchmix has passwordless sudo and
  `settings.modify.system`, avahi is chrooted, systemd-timesync can't see
  other uids' processes, and messagebus carries the password over D-Bus
  either way. It's a hardening item if the console ever has an untrusted
  second user. Not changed.
- **The probe and Ethernet.** With Ethernet up, the probe goes out over
  it, as NetworkManager's own global check does, so a Wi-Fi join with no
  internet is kept while a cable is in. The console is online either way.
  Left.
- **The probe's URL** is NetworkManager's GNOME one, fetched every 5
  minutes and after a join, only where NetworkManager doesn't check
  itself. It's the request NetworkManager itself makes when it's
  configured with GNOME's check.

### Tests

Each finding's test was run against `m18`'s code first and fails there.
A few more guard what shouldn't change (a join kept when the check never
answers and there was no network before; the way back brought up when
NetworkManager doesn't; `dbus-send`'s answer read).

| Suite | Where | Result |
|---|---|---|
| Launcher logic (`test_console_network` 39, 13 new; `test_console_living` 1 new) | the Mac | 484 |
| Headless UI, the eight suites (`test_network_ui` 1 new) | `m5-sim` | 97 |
| `test_launcher_library`, `test_power_real` | `m5-sim` | 12, 2 |
| `run-library-tests.sh` | `couchmix-sim`, no network | 304, 8 skipped |
| couchmix-system (`test_network` 45: 10 new, `CheckAvailable` among them) | the Mac; `m5-sim` | 166, 17 skipped; 166, 15 skipped |
| `test_network`, the real `nmcli` against python-dbusmock | `m18-nm-test` | 45 |
| couchmix-bt against python-dbusmock's BlueZ (1 replaced, 1 new) | `m13-cmbt-test`; the Mac | 99; 99, 91 skipped |
| couchmix-input (5 new) | the Mac; `couchmix-sim` with `/dev/uinput` | 67, 4 skipped; 67 |
| couchmix-dev | Docker | 68, 4 skipped |
| The bench's, soak's and sweep's | the Mac | 87, 2 skipped |
| `run.sh screens` light, dark; `design` | `m5-sim` | 121, 122 and 35 checks pass |
| `run.sh real`: drive.py's checks, then the bench's `home_resume_*` | `m5-sim`, run alone | 11 pass; `home_resume_sigstop` and `home_resume_coop` PASS (menu painted p95 34.0 and 31.3 ms), exit 0 |

`run.sh screens`'s `no_password_in_the_logs` now replays both
keyboards typed in it and finds neither password. The compare sheets for
the setup's Wi-Fi step and Who's playing were laid out again; the others
are unchanged.

### On the Pi

Before deploying I saved the connections, devices, netplan sha256s, the
polkit rule's sha256, the Bluetooth pairings, the profiles and the
settings (read-only). I deployed `m18-review` with `deploy.sh`, which left
the polkit rule as it was (same contents), and restarted all five
services. Nothing was joined, forgotten, typed or paired.

- **couchmix-system:** at start it logged `network_check` `available:
  false`, then `network_probe` `full` (0.3 s), and the state says Azule,
  full, no job, `setup: {"wanted": false}`.
- **couchmix-input:** `quiet` on and off answered, and logged; a bad
  value is refused.
- **Trigger rumble through hidraw** (`pad_test_rumble_pi_test.py`): ZL
  and ZR each 37 packets, the first 31-32 ms after the pull, never more
  than 41 ms apart, silent 11 ms after letting go, nothing after the test.
  The same as before the review.
- **The bench** (`--pad uinput`, `bench-20261006-143029`): `network_screen`,
  `pad_test`, `no_discovery`, `pad_lost_pairing`, `pad_silent_pairing`,
  `home_resume_sigstop`, `home_resume_coop`, `home_library_resume` and
  `screen_sleep` pass. Home p95 22.8 ms (SIGSTOP) and 14.6 ms
  (cooperative). `pad_test`: the triggers drove the motors, gone at 2.03 s
  of B held. The fresh-pairing fix wasn't tried on hardware: that needs
  a pad in pairing mode, which is the hands-on list's step 2.
- **Nothing changed:** after everything, the connections (names, uuids,
  autoconnect), the netplan files' sha256s, the empty
  `NetworkManager/conf.d`, the polkit rule and the Bluetooth pairing (the
  8BitDo) are as before. No `couchmix-trial-` connection was made.
- **Left running:** this branch's code, all five services active, home in
  light, the screen awake, Screen off after at 15 minutes, the pairing
  screen closed (Escape through `wtype`; it had opened for no controller
  after the restarts and the bench), Player 1 active and Chris there.

## Hands-on: the way back after a wrong password

Branch `wifi-fallback-fix`, from `cb4b298`. In the hands-on session of
2026-10-06, step 6 (a wrong password on Azule-guest) left the console
offline for about two minutes. The join screen said Azule hadn't come
back while NetworkManager was still bringing it back. "Never cut off"
failed. This section replaces the review's `came_back` (started within
3 s, activated within 20) and its "worst case about two minutes".

### What happened

From NetworkManager's and wpa_supplicant's journal, the launcher's log and
a ping from the Mac every second:
- At 15:49:24, 14.7 s after Join, the trial's handshake failed.
  couchmix-system deleted it, and NetworkManager autoconnected Azule by
  itself 2.8 s later.
- Azule's access point is the same radio as Azule-guest's (the BSSIDs
  differ in one bit). It refused every association
  (`ASSOC-REJECT status_code=16`, BSSID all zeros) until 15:51:12, 108 s
  after the bad key. wpa_supplicant tried every 10-13 s.
- Our way back gave NetworkManager's autoconnect 20 s. Then it ran
  `nmcli -w 45 con up` over it, which started NetworkManager's attempt
  over. At 15:50:30 nmcli's 45 s ran out and couchmix-system said
  `fallback_failed`: "Azule didn't come back either". NetworkManager was
  still activating Azule, since nmcli's timeout doesn't stop it.
- The user joined Azule by hand at 15:50:57, which started it over again.
  It was up at 15:51:13. It would most likely have been up then anyway.
- The join screen read "Joining Azule-guest" over "Going back to
  Azule...".

**The cause in our code:** the way back went by nmcli's exit code and a
fixed 20 + 45 s, then stopped. When the access point refused the console
for longer than that, it reported a failure while NetworkManager was still
trying. If NetworkManager's attempt had run out of tries (about 75 s of
"association took too long"), the attempt would have ended with "no
secrets". NetworkManager then blocks the connection from autoconnect until
a secret agent registers. Nothing of ours would have asked again, and the
console would have stayed off.

### The fix

**couchmix-system** (`network.py`):
- The way back follows NetworkManager's state of the old connection
  (`con show --active`) until it's activated, however long that takes.
- While NetworkManager is activating it, it's left alone. When nothing is,
  couchmix-system asks with `nmcli -w 0 con up`. Each time, nmcli registers
  a secret agent, which clears a "no secrets" block.
- It ends only when:
  - the old network is back;
  - the Wi-Fi is up on another saved network NetworkManager chose;
  - the old connection is gone (deleted from elsewhere: the only
    `fallback_failed` left);
  - a new join or forget takes over;
  - or the service stops. Then it asks once more, so NetworkManager isn't
    left blocked.
- Meanwhile the job is `falling_back`, with its error at once and
  `following` true. It holds nothing up: another join or forget takes over.
  A join of the network on its way back follows it, not starting it over
  (the user's rejoin on 10-06). `slow`, `long` and `in_range` (its name in
  the last scan) are there for the words.

**The launcher** (`netsetup.py`):
- When the trial fails, the title says "Couldn't join Azule-guest". The
  line says "That password didn't work. Going back to Azule...", with the
  spinner, then "Still trying to get back on Azule..." past 20 s.
- Past 3 minutes the line says what to do: "Still trying to get back on
  Azule. If it isn't back in a few minutes, try restarting the router. To
  use another network, press B and choose it." If Azule isn't in the scan,
  it says "Azule isn't in range. The console joins it by itself when it is."
- Nothing says it failed while anything is still trying.
- B leaves at any time. A toast then says "Back on Azule." when it is, and
  the long sentence once, if it gets that far. Settings > Network shows
  "Azule, Connecting..." meanwhile.

**The timings:**

| What | When | Why |
|---|---|---|
| A look at NetworkManager | every 1 s; every 5 s past 3 minutes | one `nmcli` call, 20-50 ms on the Pi, so a router left off for hours costs little |
| The first `con up` | 5 s after the trial goes, if nothing's activating | the Pi's own autoconnect started in 2.8 s |
| The next ones | 10, 20, 40, then every 60 s after each of NetworkManager's attempts ends | NetworkManager usually tries again by itself within seconds, unless it's blocked |
| "Still trying" | 20 s | a way back usually takes 3-10 s |
| What to do | 3 minutes | the refusal on 10-06 lasted 108 s |

On the 10-06 timeline, NetworkManager's attempt from 15:49:27 would have
run out of tries at about 15:50:42. couchmix-system would have asked again
5 s later, and Azule would have been back when the access point let it in,
15:51:12, with nobody touching anything.

### Tests

- `fake_nmcli` and `nm_mock` have two new settings:
  - `refuse_s`: every association is refused for that long after a wrong
    password;
  - `give_up_s`: NetworkManager gives up on an activation after that long
    and doesn't autoconnect it again.

  An activation that outlasts nmcli's `-w` is "Error: Timeout expired", rc
  3, and goes on: `fake_nmcli` does this itself, and against `nm_mock` the
  real `nmcli` does. Both count activations that a `con up` started over.
- `test_network` has 9 new tests, 13 runs:
  - against both fakes: the 10-06 case; nmcli's wait running out while
    NetworkManager keeps at it; joining the network on its way back;
    another join during it;
  - against the fake only: Join on a network NetworkManager is bringing
    up; stopping mid-way; forgetting the old network on the way; its
    connection deleted meanwhile; "long" and in range.

  `test_the_way_back_brought_up_when_networkmanager_doesnt` now expects
  `-w 0`.
- The launcher has 5 new tests (`Words.test_the_way_back` and `WayBack`),
  and two old ones changed to the new words. `test_network_ui` has
  `test_a_slow_way_back`, which shoots going back, still trying and long,
  in both modes, with contrast checks.

Against `cb4b298`'s code, 12 of `test_network`'s 13 new runs fail (the
four shared tests fail against both fakes), and so do 4 of the 5 new
launcher tests and the changed ones. The 10-06 case fails just as on the
Pi: `fallback_failed` after nmcli's "Timeout expired", against the real
`nmcli` too. The two that pass there are guards: "its connection deleted
meanwhile" and "left before it failed, the toast says it all".

| Suite | Where | Result |
|---|---|---|
| couchmix-system (`test_network` 58: 13 new) | the Mac; `m5-sim` | 179, 21 skipped; 179, 19 skipped |
| `test_network`, the real `nmcli` against python-dbusmock | `m18-nm-test` | 58 |
| Launcher logic (`test_console_network` 44: 5 new) | the Mac | 489 |
| Headless UI, the eight suites (`test_network_ui` 1 new) | `m5-sim` | 98 |

### Not done

- **A different MAC for trials** (`wifi.cloned-mac-address`): not done.
  It would help only if the access point holds a failed handshake against
  the console's MAC. That isn't known yet: the same rejections came for a
  few seconds before any wrong password (on Azule-guest, 15:49:16-17), and
  brcmfmac reports any failure to connect as status 16. The cost is real:
  "Enter password" on the network in use would show the router a new
  device, with a new lease and no DHCP reservation, a network that
  allow-lists MACs would refuse the trial, and a kept trial would need its
  MAC put back and one more association. Test first (below).

### Left for the Pi and the user

- **Step 6 again**, with this branch deployed: a wrong password on
  Azule-guest. The title should change to "Couldn't join Azule-guest" as
  soon as it fails, and the console should come back to Azule by itself,
  however long the router holds it off, never saying it didn't. If it
  takes long, B leaves and a toast says "Back on Azule" when it is. Note
  how long it took (`network_came_back` in `system.jsonl` has `waited_s`
  and `ups`).
- **Whether it's the router or the Pi's Wi-Fi chip:**
  - try a wrong guest password from a phone: is the phone refused on Azule
    for about 2 minutes after it?
  - or, during the Pi's refusal, a phone's hotspot (the Pi's real MAC on
    another access point), or a connection for Azule with a random MAC.
  - A Mac's Wireless Diagnostics sniffer on channel 149 would show whether
    the Pi's authentication frames go unanswered.

## Review of the hands-on fixes

Branch `m18-fixes`, from `5e79541` (`cb4b298` with the zoom fix and the
way back above). The review looked through four lenses: the way back in
couchmix-system, the join screen's words, regressions, and the zoom fix
under labwc. It confirmed 19 findings. Some were found through two
lenses, so there are 15 problems. One was major: the zoom fix didn't
hold. This branch fixes all 15. Every fix that changes behaviour has a
test that fails against `5e79541`. The test gaps are fixed by adding the
tests. A few claims were narrowed in verification (below).

### Fixed

**The zoom** (major). The wake's fit didn't reach labwc. When the frozen
launcher missed its 100 ms for the 4K configure, labwc 0.20.2 reset its
own pending size. It didn't reset the size wlroots keeps for the next
configure (`toplevel->scheduled`, still 3840x2160). labwc only puts that
right when a frame comes at a size other than the one it has, and the
fit's 1080p is the one it has. So its next configure for anything else
said 4K again. On Home from a game that's the focus change a few
milliseconds after the gate opens (the Pi's `launcher.jsonl` has
`focus_gained` 2-48 ms after `paused`). Qt applied it and the launcher
zoomed, as before the fix. The Pi's logs have the rest: the Samsung drops
HPD, and couchmix-system sets 1080p 0.6 s after it comes back at 4K.
- Now the gate also fits on any resize to a size other than the screen's
  while it's open, and when the screen changes size. That resize isn't
  passed on, so the UI is never laid out at 4K. Qt's frame or two at the
  stale size show the 1080p UI at 1:1 in their top-left. A 1080p frame
  follows within about 20 ms, and labwc takes it and its kept size with
  it. Its later configures say 1080p.
- Checked in Docker (`zoom-labwc20`: labwc and wlroots 0.20.2, Qt 6.8.2,
  as on the Pi) with the review's harness. A game in front, 4K and back,
  Home, then the focus to the launcher, to the game and back: 1920x1080
  throughout, and the root never laid out at 4K. Before, it ended
  3840x2160. Also the 10-06 path (off, 4K, 1080p, wake, a game, Home,
  focus) and 15 more scenarios (hotplugs, mode flips awake, asleep and
  dimmed, a busy GUI thread, Home mid-flip): all end at 1920x1080.
- Test: `Headless.test_a_stale_configure_while_awake_is_fitted_too`. The
  offscreen platform has no compositor, so it resizes the window as labwc's
  configure would.

**The way back** (couchmix-system, `network.py`)
- **A join that failed early dropped the way back** (found twice). A join
  during a way back took it over first thing. One that ended before
  bringing anything up left nothing asking for the old network: a saved
  WEP or 802.1X network (the launcher sends those as a plain Join),
  needing a password, its connection not made, or a bug. With
  NetworkManager's autoconnect blocked, the console stayed offline. Now
  it's taken over only when the join brings a connection up, and put back
  if the join raises. Test (unsupported, `con add` failing, a bug):
  `test_a_join_that_fails_before_bringing_anything_up_leaves_the_way_back_going`.
- **A join following NetworkManager never ended** (found twice). Join on
  a saved network NetworkManager was activating followed it. With a saved
  password that's wrong now (the router's changed), that meant asking
  every 60 s for ever. The screen said "Still trying to join X", then to
  restart the router, never "That password didn't work" with Enter
  password, as `cb4b298` did. Now it follows NetworkManager's one attempt.
  If that ends without the network (5 s with nothing activating), the join
  tries itself with `nmcli -w 45 con up`, as any join does, and says why it
  failed. A way back it took over, to another network, goes on if that
  fails. Following the network on its own way back is as it was: that's
  the way back, which goes on until it's back. Tests:
  `test_joining_a_saved_network_networkmanager_is_trying_with_a_wrong_password`,
  `test_following_networkmanager_keeps_the_way_back_it_took_over`.
- **Another connection for the same name** read as "Couldn't join
  Azule ... On Azule now". Enter password on the network in use leaves two
  ("Azule 2"), and NetworkManager picks between them. Now another
  connection for the same name coming up is being back on it: "Back on
  Azule", and a join of it is joined. Test:
  `test_another_connection_for_the_same_name_is_being_back`.
- **Stopping mid-way back took over NetworkManager's choice.** At a stop
  couchmix-system asked for the old network whenever it wasn't active,
  even with NetworkManager activating, or just up on, another saved
  network. The way back itself leaves that alone. Now the stop does too.
  It asks for the old one only when nothing on the device is under way
  (or only the join's own failed connection is). Test:
  `test_stopping_leaves_networkmanager_at_another_network`.
- **Stopping while NetworkManager was activating the old network** asked
  nothing, and this doc said it "asks once more". If that attempt then
  ended in "no secrets", the restarted couchmix-system didn't know there
  had been a way back. Now the stop writes it down
  (`$XDG_RUNTIME_DIR/couchmix-system-way-back.json`, `--way-back`). The
  service started again carries on with it while the Wi-Fi is down and
  the connection is still saved. A reboot clears both the file and
  NetworkManager's block. Test: `test_a_way_back_goes_on_after_a_restart`.
- **A forget of another network hid the way back** (both sides). The
  way back went on, rightly, but as no job's. Settings said "Not
  connected" while Azule came back. The state now has `back`, the network
  on its way back whichever job is the state's, and Settings shows it
  Connecting... Ending the way back was the other option: with autoconnect
  blocked that's the console offline, the failure this branch is about.
  The docstrings now say a forget of another network leaves it going. The
  "Back on Azule" toast isn't said then: the forget's toast is. Tests:
  `test_forgetting_another_network_leaves_the_way_back_going`, and
  `test_a_forget_of_another_network_shows_the_way_back_going_on` in the
  launcher.
- **Tests that weren't there** (found twice). These cover the end where
  NetworkManager brings up another saved network, a saved network's join
  outlasting nmcli's wait (the old network brought up at once), and
  NetworkManager's own retries in the gaps (not started over). The code
  was right. Tests: `test_networkmanager_choosing_another_saved_network`,
  `test_a_saved_networks_join_outlasting_nmclis_wait`,
  `test_networkmanagers_own_tries_arent_started_over`.

**The join screen's words** (the launcher, `netsetup.py`)
- **Left before the join failed, nothing said it had** until the end, and
  the way back has no end in time now. A slow way back (20 s) says
  "Couldn't join Upstairs. That password didn't work. Still trying to get
  back on Couchmix Home...". The end is then "Back on Couchmix Home." A
  quick one still says it all at its end in one toast. Test:
  `test_left_early_a_slow_way_back_says_the_join_failed`.
- **The 3-minute advice came twice:** on the screen, then as a toast
  after B. It isn't toasted when the screen showed the same sentence.
  Test: `test_the_advice_on_screen_isnt_toasted_again`.
- **A held toast went stale.** With the screen off or a game in front,
  "try restarting the router" waited and was shown after the network was
  back. The way back's waiting toasts are taken back when it ends, and if
  the one saying the join failed goes, the last says it all. Test:
  `test_held_toasts_go_once_its_back`.
- **"press B"** is the pad's own button now: ○ on a DualSense, as the
  hints say. Test: `test_the_pads_own_b`.
- **A result that came in the dark was lost.** The way back can outlast
  Screen off after. With two profiles, waking opens Who's playing, which
  closed the join screen and its result unseen. That result is now said
  as a toast. With one profile the join screen is still there and shows
  it. Test: `test_a_result_in_the_dark_is_said_if_waking_closes_the_screen`.
- **Enter password on the network in use, mistyped,** read "Couldn't
  join Azule. That password didn't work. Going back to Azule...". Now
  it's "Going back to the saved password...", "Still trying to get back on
  Azule with the saved password...", and "Back on Azule with the saved
  password." Test: `Words.test_the_network_in_use_with_a_wrong_password`.
- **couchmix-system restarting after the join failed** put the title back
  to "Joining Upstairs" with "The console lost track of it". Now it's
  "Couldn't join Upstairs", with why and where to look. Tests:
  `Words.test_a_restart_after_it_failed`,
  `test_a_restart_of_couchmix_system_mid_way_back`.

### Narrowed in verification

- **The zoom "every time behind a game":** it heals at the next fit
  after a zoomed 4K frame, so it's one zoomed Home per TV flap. Still the
  symptom the fix was for, and still major.
- **A following join's retries locking the console out like 10-06's:**
  not known. It isn't known that the wrong password caused 10-06's
  refusal. The never-ending join was enough to fix.
- **Ending the way back on any forget** (one fix offered): not taken,
  above.
- **`con up` at a stop while NetworkManager is activating:** that would
  start its attempt over, and couldn't stop a block that comes later. The
  gap was the restart forgetting the way back, now written down.
- **The early-failing join's triggers** are narrow on this Pi. Its only
  saved Wi-Fi connection is Azule (wpa-psk), so a saved WEP network would
  need adding over ssh, and "needs a password" needs a race. Fixed all the
  same, since the result was the console offline.

### Tests

| Suite | Where | Result |
|---|---|---|
| couchmix-system (`test_network` 68: 10 new) | the Mac; `m5-sim` | 189, 21 skipped; 189, 19 skipped |
| `test_network`, the real `nmcli` against python-dbusmock | `m18-nm-test` | 68 |
| Launcher logic (`test_console_network` 53: 9 new, 1 changed) | the Mac | 498 |
| Headless UI, the eight suites (`test_launcher_ui` 1 new) | `m5-sim` | 100 |
| `test_launcher_library` | `m5-sim`, no network | 12 |
| The zoom harness: 17 scenarios | `zoom-labwc20` | all end at 1920x1080 |
| `run.sh screens` light, dark | `m5-sim` | 121 and 122 checks pass |

Against `5e79541`'s code, 7 of the 10 new `test_network` tests fail. The
three that pass cover code that was already right: NetworkManager choosing
another network, a join outlasting nmcli's wait, and NetworkManager's own
retries. All 9 new launcher tests, the changed one and the new zoom test
fail there too. The 10 new `test_network` tests are Fake-only: each sets
up NetworkManager's state by hand, and `nm_mock` has no way to start in
the middle of an activation.

No screen in `run.sh screens` changed its words (its wrong password is
Neighbours 5G back to Upstairs, read as before), so the compare sheets
are as they were.

### On the Pi

Before deploying I saved the connections, the keyfiles and netplan
files with their sha256s, the empty `conf.d`, the polkit rule's sha256,
the Bluetooth pairings, the profiles, the settings and the setup marker
(none), read-only. I deployed `ed6af86` with `deploy.sh` and restarted
the five services. Nothing was joined, forgotten, brought up or paired,
and no password was typed.
- **couchmix-system:** `system_start` has `ed6af8658fca` for itself, the
  launcher and the spike. The state says Azule, connectivity full, no
  job, `back` null, and there's no way-back file.
- **The launcher:** `launcher_start` at 1920x1080, and grim's screenshots
  are 1920x1080, not zoomed. No `window_fit` was logged: nothing was
  ever the wrong size.
- **The bench** (`--pad uinput`, `bench-20261006-174112`):
  `network_screen`, `pad_test`, `no_discovery`, `home_resume_sigstop`,
  `home_resume_coop` and `home_library_resume` pass. `pad_test`: every
  input shown, the triggers drove the motors, gone at 2.02 s of B held.
  Home p95 was 40.2 ms (SIGSTOP) and 19.5 ms (cooperative) over the 10
  cycles just after the restart. Run again with 20 cycles
  (`bench-20261006-174512`): 18.1 and 21.9 ms.
- **`screen_sleep` failed on its last step only.** It dimmed at 8.1 s and
  went off at 20.1 s, with no CPU dimmed, no hidden frames, and DPMS off,
  then on. The press that woke it moved nothing. But with two profiles,
  waking from off opens Who's playing (milestone 017), focused on Chris,
  the last avatar, so the bench's next "right" had nowhere to go. In the
  review's run the active profile was Player 1, the first. Not this
  branch's doing.
- **A slip of mine, put right:** closing the pairing screen the bench's
  pad left (Escape through `wtype`) brought back Who's playing. Its
  focus was still on Player 1, where the bench had moved it, though its
  log line names the active profile. My Enter made Player 1 active. I
  switched back to Chris through the avatar menu at once. No game was
  running.
- **Nothing changed:** after everything, the connections (names, uuids,
  autoconnect), the keyfile and netplan file and their sha256s, the
  empty `conf.d`, the polkit rule, the Bluetooth pairing (the Pro
  Controller), `profiles.json` (Chris active), `settings.json` and the
  missing setup marker are the same as before. No `couchmix-trial-`
  connection was made.
- **Left running:** `ed6af86`'s code, all five services active, home in
  light, the screen awake, Chris active.

### Left for the Pi and the user

- **Step 6 again** (HANDS_ON.md), with this branch: a wrong password on
  Azule-guest. "Couldn't join Azule-guest" as soon as it fails, and back
  on Azule by itself however long the router holds it off. Note how long
  (`network_came_back`'s `waited_s` and `ups` in `system.jsonl`).
- **The TV off and on** (HANDS_ON.md step 9): with the screen off, and
  with a game in front then Home. The harness's labwc is the Pi's, but
  the Samsung's own timing isn't.
- **Whether it's the router or the Pi's Wi-Fi chip** that refuses the
  console after a wrong password, as above: a phone's wrong guest
  password, then Azule on the phone; or the Pi on a phone's hotspot
  during a refusal.
- **The kept connection's file keeps its trial name.** After this
  morning's Forget and a fresh join, Azule's connection is `Azule` in
  `/etc/NetworkManager/system-connections/couchmix-trial-Azule.nmconnection`:
  NetworkManager doesn't rename the file when the id changes. It
  autoconnects and came back after a reboot, and couchmix-system goes by
  the id (`couchmix-trial-` ones are cleared at start), so nothing
  mistakes it for a trial. Left as it is.
- **Who's playing's `whos_open` log line** names the active profile as
  its focus, even when it comes back after the pairing screen with the
  focus where it was left. A log fix only, left.


## Hands-on, 2026-10-06

With the user at the sofa and the 8BitDo, on `cb4b298` and then
`ed6af86`.

- **First session (`cb4b298`):** steps 1-5, 7 and 8 passed.
  - Re-pairing: the stale pairing was seen 2 s after the pairing screen
    opened, removed, and the pad paired fresh 1.4 s later, with no
    retries.
  - The test screen's trigger rumble went through `/dev/hidraw0`.
  - Step 7 was done as Forget then a fresh join (connected in 1.4 s, about
    20 s offline). The new `Azule` came back by itself after a restart.
  - The setup's Wi-Fi step was skipped, the Pi being online, as designed.
    The user re-paired the pad from its first step.
  - Two failures, fixed above:
    - **The TV turned on with the screen off zoomed the launcher.**
    - **Step 6's way back gave up after 45 s**, and the user rejoined by
      hand.
- **Second session (`ed6af86`):**
  - Step 6 passed: the wrong password failed in 10 s, and Azule was back
    5 s later by itself, about 15 s offline. The router didn't hold the
    Pi off this time, so the long way back was only tested in the sim.
  - Step 9 passed. Turning the TV on at the start of the session gave the
    real case: the output at 4K, 1080p again from couchmix-system, and
    `window_fit` 3840x2160 to 1920x1080 at the wake. Home from Planetoid
    fitted twice more: labwc still asked for 4K at each focus change, and
    the launcher put it back in about 20 ms each time, with nothing seen
    on the TV. The TV off and on again with the remote, during the test,
    didn't reach the Pi as a hotplug.
- **Not done:** the phone test of whether the router or the Pi's chip
  refuses a client after a wrong password. The refusal lasted 108 s once
  and didn't happen the second time.
