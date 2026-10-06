# Milestone 017: Profiles

A family console needs to know who's playing. Couchmix has always had one
local profile: the supervisor keeps saves under `saves/<profile>/`, and the
top bar's avatar has been a placeholder since milestone 014. This milestone
adds a few local profiles: no accounts, nothing online. Same rules as
milestone 014: simple, unsurprising, only what consoles do.

## Design

- **A profile** is a name (up to 16 characters, typed on the on-screen
  keyboard) and a colour from 8 in the theme's palette. Its avatar is a
  circle in that colour with the name's first letter. There are 8
  profiles at most.
- **Per profile:**
  - saves (`saves/<profile id>/`, as today);
  - playtime and last played, so the record keeps them per profile;
  - home's recently-played order, and home's remembered place.
- **Shared by everyone:** the library (installed games), every setting
  (display, sound, appearance, screen off) and the player order.
- **The top bar's avatar** is the active profile's. A on it opens the
  **profile menu**: every profile, the active one checked, then Add
  profile, then Edit profile (the active one's name and colour).
  - Choosing another profile switches to it.
  - If a game is suspended, it asks "Close X and switch to Y?" first, with
    Close and switch on the left and Cancel on the right. A game's save
    belongs to the profile that played it.
- **Who's playing.** With two or more profiles, a "Who's playing?" screen
  comes up at boot and when the screen wakes from off. It lists the
  avatars, with the last profile focused, so one A continues. With one
  profile it never appears, and nothing changes from today.
- **Adding** asks for a name (the keyboard) and a colour, then switches to
  the new profile.
- **Deleting** is in Edit profile. It asks "Delete Sam and Sam's saves?",
  starting on Cancel. The last profile can't be deleted, and neither can
  the active one while its game is suspended.
- **Moving over:** the existing profile `default` becomes the first
  profile, named "Player 1" in the first colour, with its saves and
  playtime untouched. Its id stays `default`, so nothing on disk moves.
- **Where profiles live:** in the supervisor (the store), so
  `couchmix-dev`, the bench and the launcher agree. There's a `profiles`
  command and an `active profile` in its status. Launches use the active
  profile; dev carts too.

## Tasks

1. The store and supervisor: profiles, the per-profile record fields
   (migrating `playtime_s` and `last_played`), the active profile,
   launching with it, refusing a switch while a game is suspended, and
   deleting a profile with its saves. Tests in the supervisor suite.
2. The launcher:
   - the profile menu;
   - Add and Edit, with the keyboard and the colour row;
   - Who's playing;
   - the avatar from the active profile;
   - home per profile.

   Logic and headless UI tests, and screenshots in both modes, in the
   approved design.
3. The bench:
   - two profiles, each with its own save for the same game, switched
     between;
   - Who's playing after a reboot and after the screen wakes;
   - deleting a profile removes only its saves.
4. On the Pi: the bench, milestone 014's performance numbers, and grim
   screenshots of the new screens.
5. A short hands-on later: make a second profile and switch.

## Success criteria

- Two profiles keep separate saves, playtime and recent games for the same
  game.
- With one profile, nothing looks or behaves differently from milestone
  016.
- No path loses a save: switching, deleting, a switch with a game
  suspended.
- Everything that passed before still passes.

## Results

Branch `m17`, from `4975eba`. Everything in the spec is built, with tests,
and checked in the sim and on the Pi without hands. Left for the user: the
hands-on list (HANDS_ON.md, "Milestone 017").

In short:
- On the Pi the existing profile became Player 1 (id `default`, the
  first colour). All 20 saves are byte for byte and mtime for mtime what
  they were before the deploy, and every record's playtime, last played
  and play count is the same number, now under `played.default`.
- Two profiles keep separate saves, playtime, last played and recent
  games for the same game, by the bench on the Pi: savecart played 4 s as
  Player 1, then 1.5 s as a second profile (switched to on the pad) from
  no save, then on from Player 1's own count. Player 1's save didn't
  change meanwhile.
- With one profile nothing asks anything: no Who's playing at boot or
  after the screen was off, and home matches its mockup as before. What
  does change is the avatar: it's Player 1's red P, not the mockups'
  placeholder C, and A on it opens the profile menu (the only way to add
  a second profile).
- The bench passes as before (36 pass, `stale_input_sigstop` fails as it
  always has, `pairing` and `multi_pair` need the fake backend), with its
  three new checks among the passes. Milestone 014's numbers hold.

### What was built

**The supervisor** (`spike/library/store.py`, `couchmix_supervisor.py`):
- **Profiles** live in `~/couchmix/profiles.json` (beside `saves/`,
  `--profiles`): up to 8, each an id, a name of 1 to 16 printable
  characters (unique, case aside) and a colour 0-7, and the active one.
  Written through the store's writer, as records are. New ids are `p` and
  8 hex digits; ids are checked so a saves path is always a direct child
  of `saves/`.
- **Commands:** `profiles`, `add_profile`, `edit_profile`, `set_profile`
  and `delete_profile`; each change is broadcast as a `profiles` event, and
  `status` says the active `profile`.
- **Per profile:** each record has `played: {profile: {last_played,
  playtime_s, play_count, save_cleared_at, save_set_aside_at}}`. Replies
  keep their old top-level fields, filled from the active profile, so
  clients that read them didn't change. `library` sorts by the active
  profile's last played, so home's recent order is per profile with no
  launcher change.
- **Launches** use the active profile: `--save saves/<profile>/<id>.sav`,
  and `dev-<name>.sav` for dev carts. The game keeps its profile to the
  end, restart included: its playtime, plays, a cancel's undo and a save
  set aside go to it.
- **Never losing a save:**
  - `set_profile` is refused while there's a game at all (launching,
    running or paused).
  - `delete_profile` is refused for the last profile, and for the
    profile whose game is there.
  - Deleting renames `saves/<id>` aside, writes the list, waits for both
    to be durable, then deletes the directory. If the console dies before
    the list lands, the next start puts the saves back (the profile is
    still listed).
- **Migration** (reconcile): a record with no `played` moves its
  `last_played`, `playtime_s` and `play_count` (and a cleared or set-aside
  time) unchanged to `--profile`'s entry, `default`. Nothing on disk moves.
  With no `profiles.json` (or one that can't be read, which is kept as
  `.bad-<n>`), the list is built from `saves/`'s directories, so no save
  is ever without a profile.

**The launcher** (`console.py`, new `profiles.py` and four QML files):
- **The avatar** is the active profile's letter on its colour. The eight
  colours are the covers' first eight families, ground and title ink, the
  same in both modes. A on it opens the profile menu under it: every
  profile (the one playing ticked), Add profile (under 8), Edit profile.
- **Choosing another profile** switches. With a game suspended it asks
  "Close X and switch to Y?" (Close and switch | Cancel, on the action),
  closes the game as a game switch does, then switches. The body says
  whose the save stays.
- **Add and Edit profile** are one screen built like Add a game: the name
  field with the avatar as it will be beside it, the colour row, and a
  name keyboard (`osk.NAMES`: letters, digits, a space and a little
  punctuation; a capital starts each word; 16 characters). A real
  keyboard types too.
  - Adding switches to the new profile.
  - Edit has **Delete profile** at the colour row's right end, which asks
    "Delete Sam and Sam's saves?", starting on Cancel. It isn't there for
    the last profile, or while the profile's game is suspended.
  - After a delete, with two or more left, Who's playing comes up.
- **Who's playing:**
  - It shows every avatar in a row, the profile playing focused, so one A
    carries on. B does nothing, and Home goes home as the one playing.
  - It comes up with two or more profiles at boot and when the screen
    wakes from off. The waking press does nothing else.
  - "At boot" is a file in the runtime directory
    (`couchmix-whos-playing`): the tmpfs empties at every boot, so a
    launcher that restarts doesn't ask again.
  - When no pad is connected the pairing screen comes first, and Who's
    playing follows when it closes.
- **Home's place** is per profile in `launcher-state.json`. A place from
  before is the active profile's.

**couchmix-dev:** `--reset-save` moves the active profile's dev save
aside, from `status`'s `profile` (`default` from an older supervisor).

**The bench:** three new checks.

| Check | What it does |
|---|---|
| `profiles` | Plays savecart (the spike's fixture, served by URL) as two profiles. |
| `profile_delete` | Deletes the second profile on the pad (Edit, Delete profile, left to Delete). Only its saves go. |
| `whos_playing` | Restarts the launcher with the boot mark gone and checks Who's playing comes up. Then it checks the screen woken from off brings it up and A on the other profile switches. |

Each makes a "Bench ..." profile and deletes it after.
`pi_shots.py` shoots the new screens, with a "Shots" profile it deletes
after each round.

### Tests

| Suite | Where | Result |
|---|---|---|
| Launcher logic (with the new `test_console_profiles`, 36) | the Mac | 436 |
| `test_launcher_ui`, `test_system_ui`, `test_settings_ui`, `test_library_screens`, `test_power`, `test_sockets`, new `test_profiles_ui` | `m5-sim` | 92 (5 new) |
| Launcher end to end (`test_launcher_library`) | `m5-sim`, no network | 12 |
| Library and supervisor (`run-library-tests.sh`) | `couchmix-sim`, no network | 303, 8 skipped (10 new: `Profiles`, `ProfileCrash`) |
| couchmix-system | the Mac | 117, 1 skipped |
| couchmix-dev offline (`Offline`, `Cycle`) | the Mac | 17 (1 new) |
| The bench's, soak's and sweep's | the Mac | 86, 2 skipped |
| `run.sh screens` light, dark; `design` | `m5-sim` | 98, 99 and 35 checks pass |
| The uinput bench, Qt launcher | `m5-sim`, `/dev` | 32 pass, `stale_input_sigstop` fails, 6 skipped (systemd, uhid) |
| The systemd bench | `m5-sim-systemd` | 19 pass, 20 skipped (no pad) |

`test_launcher_ui`, `test_system_ui` and the other headless suites are
unchanged and pass, mockup comparisons included. The headless
`test_profiles_ui` checks home with one profile against its mockup, the
avatar aside (under 1%), and draws every new screen in both modes, with
contrast checks.

`drive.py screens` has a milestone 017 part, all through the sim's pad:
- the menu, then a profile added on the keyboard with a colour, and home
  as it;
- Edit, Delete and its question (cancelled);
- the question before a switch with a game suspended, then the switch;
- Who's playing after the screen was off, and at boot (the launcher
  started again, the mark gone);
- the profile deleted on the pad.

Two changes to the sim's own checks:
- `drive.py design` leaves the top bar's avatar out of the mockup
  comparison, as it already left the clock out. The pairing screen went
  from 0.88% to 1.01% with the new avatar, and is 0.88% without it. The
  other screens are 0.35-0.86%.
- The `goes_off` check now polls `wlopm` for up to 2 s. It read `wlopm` in
  the moment between the launcher's ask and couchmix-system's answer, and
  failed twice in a row in light.

`docs/design/compare/` has the sim's screens, light beside dark (68, ten
new).

The couchmix-dev Docker tests (`test_tool`'s `Sim` and `FakePi`) weren't
run to a pass: their launcher never comes up, on this branch and on a
clean `4975eba` alike (`launcher ready: null`).

### On the Pi

Before deploying I saved a snapshot of `saves/`, every record and
`launcher-state.json` (`results/m17/before-saves-library.tgz`, with
sha256s and stats). I deployed with `deploy.sh` and restarted all five
services. There were no hands. Nothing was paired, forgotten or removed;
the 8BitDo was asleep throughout.

- **The migration:** `profiles.json` has Player 1 (`default`). 20 records
  were migrated with identical values, and 20 saves are unchanged
  (`results/m17/verify_migration.py`). Later, `m4measure`'s games phase
  played `apitest.wasc` as a dev cart, which rewrote its own
  `dev-apitest.sav`, as every earlier measurement did.
- **The bench** (`checks --pad uinput`, `bench-20261005-224443`): 36
  pass, `stale_input_sigstop` fails as always, `pairing` and `multi_pair`
  skip. Home p95 was 25.2 ms (SIGSTOP) and 21.3 ms (cooperative), and
  `restart_launcher` took 1.05 s. The new checks:
  - `profiles`: Player 1's count was 244 after 4 s. The second profile
    saved to `saves/pf1512a6f/` from no save (93 after 1.5 s; playtime
    1.56 s against 4.04 s). Its recent games went from none to just this
    one. Player 1 then played on from its own count, its save untouched
    in between.
  - `profile_delete`: on the pad, the question opened on Cancel. Only the
    second profile's directory went, and Player 1's save, playtime and
    last played stayed the same. "Deleted Bench Gone."
  - `whos_playing`: after the launcher restarted with the boot mark gone,
    Who's playing came up on Player 1 and one A went home. After 20 s off,
    the waking A brought it up and did nothing else, and A on the other
    profile switched.
- **A real reboot:** with a test profile added, I rebooted the Pi.
  - The launcher came up 7.7 s after the kernel and opened Who's playing
    0.24 s later, on Player 1.
  - No pad was connected (the 8BitDo slept), so the pairing screen came
    over it 3 s later, as designed.
  - Deleting the test profile closed Who's playing (one left).
- **Performance**, by `m4measure.py q` (`results/m17/m4m`):

  | | Criterion | Milestone 016 | Now |
  |---|---|---|---|
  | Dropped frames browsing | 0 | 0 of 5,843 | 0 of 5,863 (5 min, 1,183 presses; longest frame 21.2 ms) |
  | CPU animating / hidden | under 10% / 0 | 5.42% / 0.00% | 5.49% / 0.00% |
  | Home p95 | under 30 ms | 20.2 ms (cooperative, 20 cycles) | 22.4 ms (cooperative, 20 cycles); the bench's 25.2 and 21.3 ms |
  | PSS | under 200 MB | 145.9 / 157.6 MB | 147.2 MB at rest, 157.5 MB after browsing |
  | Restart after a kill / cold | under 2 s | 1.20 s / 1.64 s | 1.21 s (1.18-1.32) / 1.65 s |

  GPU memory was 71 MB at rest and 120 MB after browsing. Games behind
  the launcher, hidden against its unit stopped: probe 494.6 vs 491.5 fps,
  blocks4-wat 177.4 vs 176.1, apitest 150.7 vs 149.6.
- **Screenshots by grim** (`pi_shots.py`; light, then dark, then light):
  the 27 screens as before, plus eight new ones:
  - the profile menu with one profile and with two;
  - Add profile, empty and typed with a colour;
  - Edit profile on Delete profile;
  - Delete's question;
  - the question before a switch with the probe suspended;
  - Who's playing.

  The "Shots" test profile was deleted from Edit profile after each round,
  and no notes came up. They're in `docs/design/pi/`, light beside dark,
  and full size on the Pi in `results/m17/shots/`.
- **Left running:** this branch's code, all five services active, home
  in light, the screen awake, Screen off after at 15 minutes, the pairing
  screen closed (Escape through `wtype`, after the reboot opened it with
  no pad). One profile, Player 1, its saves intact. The 8BitDo is asleep
  and still paired.

### Left

- **HANDS_ON's "Milestone 017":** a second profile, a switch, the same
  game on both, Who's playing, Edit and Delete.
- **Your calls:**
  - The avatar with one profile is Player 1's P on red, not the mockups'
    C. The spec gives the migrated profile a name and the first colour,
    so the letter changes either way; say if Player 1 should rather be
    drawn as the panel-grey C.
  - The colours are the covers' first eight (red, amber, green, teal,
    blue, indigo, purple, pink), and Player 1 has red.
  - B does nothing on Who's playing; Home leaves it as the profile
    playing.
  - Delete profile sits at the right end of Edit's colour row.
  - Names must be unique, case aside.
  - Settings stay shared, as the spec says. Only home's place is per
    profile.
- **Rolling back** to a supervisor from before this milestone would show
  no playtime or last played: the history has moved into `played`. The
  saves don't move, and the snapshot is on the Pi.
- What earlier milestones left is still open: "Not provided",
  `stale_input_sigstop`, and the soak on the new model.

## Review

A review of `m17` (branch `m17-review`, from `9cf518e`) fixed five
things, each with a test, and got the couchmix-dev Docker tests passing
again.

### Fixed

- **A delete cut off, with no profile list to go by** (real, rare). If the
  console went down between `delete_profile`'s rename of `saves/<id>/`
  and `profiles.json` landing, the next start put the saves back, but only
  when `profiles.json` could be read. With it missing or unreadable, the
  list was made from `saves/`'s directories, which didn't include the
  renamed one, so reconcile emptied it as finished trash. Now a list made
  again includes any profile with a `.trash-<id>-*` directory, and
  reconcile puts its saves back. Not knowing whether a delete finished,
  the review keeps the saves. Test: `ProfileCrash.test_down_mid_delete_with_no_list_to_go_by`.
- **`check_restart.py` read `saves/default/`** (real, a Pi tool). Its
  restart-over-a-game check would have read the wrong save with another
  profile playing. It now reads the active profile's. Test:
  `test_power_real` restarts over a second profile's suspended game and
  checks the save landed in that profile's directory, before logind was
  asked, and not in Player 1's.
- **The bench deleted any profile named "Bench ..."** (real, minor). A
  run cut short is cleaned up by name, and a delete takes the saves too,
  so a family member called "Bench Warmer" would have lost theirs. Now
  only the bench's own three names are matched. Test: `test_bench_profiles`.
- **The name keyboard's Shift didn't follow a real keyboard or the
  caret** (minor). After "Sam " typed on a keyboard, the pad's next letter
  came out small, and moving the caret left Shift where it was. Shift is
  now worked out after every caret move and every typed run. Test:
  `NameKeyboard.test_shift_follows_a_real_keyboard_and_the_caret`.
- **couchmix-dev's launcher never came up** (real, since milestone 014).
  `dev/Dockerfile` and its dockerignore copy named directories, and
  `launcher/fonts` and `launcher/assets` (new in 014) weren't among them,
  so `load_fonts()` died on `os.listdir` at every start, and
  `console/start` restarted it forever. The Pi was fine: `deploy.sh`
  copies all of `launcher/`. The image now has both, and the sim's
  `wlopm` and `pw-play` stand-ins too (couchmix-system had logged "wlopm
  isn't installed"; the real wlopm would turn HEADLESS-1 off and leave VNC
  blank). With the launcher up, ten dev tests failed for a reason of their
  own: they looked for the old dark-and-amber home and walked the old Home
  menu. They now check the light home, the Suspended badge and the Options
  menu. New `dev/tests/test_image.py` (no Docker) checks that every COPY
  source gets past the dockerignore and that everything in `launcher/`
  and `system/` is copied or listed as not needed. Against `m17` it fails
  on `launcher/assets`.

### Checked and left

- **Switching, deleting, a game suspended:** the supervisor runs every
  command under its lock, and a restart's relaunch happens under that lock
  too, so `set_profile` and `delete_profile` can't slip between a game's
  end and its relaunch. The game keeps its profile (`Game.profile`) for
  its save, playtime and plays. Restart or Shut down over a suspended game
  quits it into its own profile's save (the new `test_power_real` case).
  `delete_profile`'s order on the writer (list, then a barrier syncing
  both directories, then the rmtree) is right.
- **Migration:** only records without `played` move, values unchanged,
  and a crash before the record is written migrates again from disk.
- **Dev carts, couchmix-dev push/run, the bench:** every launch goes
  through `launch()`, which takes the active profile; tools can't pass
  another. `--reset-save` uses `status`'s profile.
- **Who's playing:** it comes up at boot (once, by the runtime-dir mark),
  on waking from off at the screens, and after a delete with two or more
  left. It never opens with one profile, and closes if a tool takes the
  list down to one, including when it was waiting behind the pairing
  screen. The waking press is still swallowed (with its repeats), and
  Who's playing opens because of the wake, not the press. One A on the
  focused profile goes home; with a game suspended, it goes to that
  game's tile.
- **Dialogs:** "Close X and switch to Y?" has the action on the left,
  starting on it, like the game switch. Delete starts on Cancel
  (`DESTRUCTIVE`).
- **Places:** home's place is saved per profile and dropped for a deleted
  profile. On start, the library's reply comes before the profiles' reply,
  so a restored place can't be applied to the wrong profile.
- **Rejected or left as they are:**
  - A tool switching profile in the same instant the launcher sends a
    launch would start the game as the new profile. This needs two
    clients within milliseconds of each other, and no save is lost. Left.
  - If the `profiles.json` write fails (a full card), a delete still
    removes the saves, and the profile comes back without them at the
    next start. That's what the player asked for. An `add_profile` whose
    write failed leaves its later saves in an unlisted directory, not
    deleted. Both need a full disk. Left.
  - With `profiles.json` missing after `default` was deleted, the list
    made again has a "Player 1" with no saves. Cosmetic.
  - Names compare case-insensitively, but internal spaces aren't merged
    ("Sam  Lee" and "Sam Lee" both fit). Left.
  - On Delete profile, the hints say both "X Delete" (backspace) and "A
    Delete". Left; say if A should read "Delete profile".
  - For a frame or two at start, before the profiles' reply, the avatar
    may be the placeholder C. Not checked frame by frame. Left.

### Tests

| Suite | Where | Result |
|---|---|---|
| Launcher logic | the Mac | 437 |
| Headless UI (`test_launcher_ui`, `test_system_ui`, `test_settings_ui`, `test_library_screens`, `test_power`, `test_sockets`, `test_profiles_ui`) | `m5-sim` | 92 |
| `test_launcher_library` | `m5-sim`, no network | 12 |
| `run-library-tests.sh` | `couchmix-sim`, no network | 304, 8 skipped |
| couchmix-system | the Mac | 118, 2 skipped (`test_power_real` needs the runner) |
| `test_power_real` | `m5-sim` | 2 |
| The bench's, soak's and sweep's | the Mac | 87, 2 skipped |
| `python3 -m unittest discover -s dev/tests` | the Mac, Docker | 68, 4 skipped (`OnThePi`) |
| `OnThePi` (`COUCHMIX_DEV_PI=couchmix@couchmix.local`) | the Mac and the Pi | 4 |

`couchmix-dev` and `couchmix-dev-fakepi` were rebuilt (`couchmix-dev`
again from this branch by the tests' `up`); `couchmix-dev-base` and
`couchmix-sim` didn't need it.

On the Pi I deployed this branch and restarted the five services. Then
the bench's `profiles`, `profile_delete` and `whos_playing` passed with
the uinput pad (`bench-20261005-234505`), and so did `OnThePi`. Left: home
in light, the screen on, only Player 1, its saves untouched, all five
services active, and the pairing screen closed (Escape through `wtype`
after the bench's pad left).
