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
