# Developing games with Couchmix Launcher on the Mac

`couchmix-dev` runs your game with Couchmix Launcher while you work on it:
the dev console in Docker, which you see and play in Screen Sharing, or a
Raspberry Pi 5 or Radxa ROCK 5C on your network. You need Docker Desktop and
macOS's own `python3`; nothing else gets installed.

```
alias couchmix-dev="python3 ~/couchmix-launcher/dev/couchmix-dev"    # wherever your checkout is
couchmix-dev up
```

`up` starts the console and opens it in Screen Sharing. The first time it
builds the images, which takes a few minutes. After that, `up` takes a
couple of seconds, and it rebuilds the console from your checkout each
time. The images are arm64, as the Pi is: an Apple
silicon Mac. Click into the Screen Sharing window to type:

| Key | Launcher | Game |
|---|---|---|
| Arrows | move | d-pad (WASD too) |
| Enter | choose | Start |
| Escape | back | Home |
| F1 | Home | Home |
| Z / Space, X / Shift, C, V | | A, B, X, Y |
| Q, E | | L, R |
| Backspace | X | Select |

`couchmix-dev down` stops it. Your carts, saves and logs are kept for the
next `up`. There's no sound, and pads on the Mac don't reach it: the
keyboard is player 1.

## Your game

Build it for aarch64 Linux (a native cart) or export a Godot 4 pack (a
Godot cart) into a cartridge tree with a `manifest.json`: [Making games for
Couchmix](../docs/DEVELOPING.md) has the format and what the console gives
a game. From the checkout, run `dev/couchmix-pack TREE -o game.cmx` and
`dev/couchmix-dev push game.cmx --launch`. See [console/carts](../console/carts/)
for native examples in C and the [Godot probe](../console/carts/godot/) for
a Godot project.

## While it runs

- `couchmix-dev logs` follows your game's log: what it prints, and the
  console's own lines about it. It moves on to each new run.
- `couchmix-dev stats` shows frames per second, frame time (p50 and p99),
  memory and the size the game draws at (`drawn at 1920x1080 on a
  3840x2160 screen at scale 2`) every second. In the dev console expect
  52-57 fps where the Pi gives 60: Docker Desktop's timers oversleep.
  Memory there is the game's resident set; on hardware it's the game's
  systemd scope, whose `MemoryMax` scales automatically from system RAM
  (`~1.2 GiB` on 2 GB boards, `~3 GiB` on 4 GB boards, and capped
  at `3.5 GiB` on 8 GB – 32 GB boards). `couchmix-dev up
  --mode 3840x2160` gives the dev console a 4K screen; its labwc scales
  the game up in software, so a game there runs slower at 4K than at
  1080p though it draws 1920x1080 either way.
- `couchmix-dev push some.cmx [--launch]` copies any cart over, prepares and
  installs it durably on the console before reporting success, and with
  `--launch` starts it afterwards. Give it a tree and it packs it first. An
  identical repeat push skips re-uploading and confirms the existing install.
  A failed update leaves any previous version playable, and pushing while the
  old version is running lets that session finish on its existing tree while
  making the update ready for the next launch. `couchmix-dev run` prepares
  staged updates the same way before restarting the game.

Manually copied dev archives that were not prepared during push still validate
and install in the background on first launch, with up to 120 seconds for
preparation. Status and Cancel stay responsive. Cancellation prevents the
pending request from starting a game.
The installation uses the archive SHA-256 and installation format as its
identity. Validated installations survive supervisor restarts and Pi reboots.
An unchanged archive reuses its installed tree without extracting or hashing
its complete payload again. Packed developer launches verify file and parent
metadata on the preparation worker. Status and Cancel remain available during
that verification. Changed metadata for any installed file requires reinstallation. The game receives a read-only installed tree through
the normal jail. Its launch deadline starts when its process does.

Developer installations reside below `dev-trees/.installed-v1/`. Each archive
identity has a complete `root/`, an `installed.json` validation receipt, and a
`published.json` commit receipt. Publication follows file and parent directory
synchronization. A renamed candidate without its commit receipt requires repair.
Startup snapshots abandoned staging trees and temporary source receipts before
accepting requests. A background worker removes only that snapshot. Source
locators retain the archive digest and freshness fields, including change time.
A cancelled or interrupted request cannot publish an incomplete installation.
Existing installations remain usable if replacement runs out of storage.
Saved player data remains outside these installation directories.

Replacing an archive at the same source path retires its previous installation
after the new source locator becomes durable. Other source references, active
games, and preparation borrowers keep shared content installed. Retirement
uses a guarded trash rename; synchronization and deletion stay off the control
loop. A durable ticket records only that source's previous content identity.
Restart recovery resumes known tickets and reclaims owned abandoned trash.
A failed or cancelled locator commit keeps the previous installation usable.
Candidate ownership tickets also precede publication. Cancellation and restart
recovery reclaim unreferenced candidates through the same guarded trash path.
Referenced candidates retain their content and remove known repair leftovers.
Legacy flat developer trees lack content ownership receipts and remain preserved.
This workflow creates no new flat trees. Confirm their ownership before removal.

Supervisor `dev_install` events separate reuse, required storage, and completed
installation. Completed events record validation, hashing, extraction, file
creation, writes, and synchronization costs. Extraction reports CPU time and
compressed input bytes. These input counts describe archive content, not
physical storage reads. Reused installations report zero asset installation
bytes.

## On a hardware console (Raspberry Pi 5 or Radxa ROCK 5C)

Every command takes `--target console` (or put `"target": "console"` in
`couchmix-dev.json`), and `--console user@host` if it isn't
`couchmix@couchmix.local`. The user is the one the console runs as: the
supervisor's socket is in that user's runtime directory. It uses ssh, so
set up a key first; the console must be deployed (`console/pi/deploy.sh`).
`COUCHMIX_DEV_SSH`
passes ssh options, such as `-F` and a config file. `up` and `down` don't
apply: a hardware console starts at boot.

A console from the Couchmix image has no SSH until you turn on developer
mode: Settings > About, press A on the version line (the first row) 7
times, then Turn on. The TV shows a 6-digit code; with the console on
your network:

```
couchmix-dev enroll 482913
```

It finds the console over mDNS and sends `~/.ssh/id_ed25519.pub` (or
`--key some.pub`) with the code, and prints that key's fingerprint. The
TV then shows the fingerprint of the key it got: if it's the same, choose
Add key there, and the console takes that key and no other. If it isn't,
choose Don't add: something else on your network answered for the console
and has the code (anything on the network can, so the code alone can't be
trusted to bring your key). Then `ssh couchmix@couchmix.local` works, sudo
needs no password, and `console/pi/deploy.sh` works as on the dev Pi. setup.sh
waits for developer mode's extras if they're still installing. A deploy
doesn't keep developer mode on for good there, as it does on a console
set up from Raspberry Pi OS: on a console from the image, setup.sh
leaves the bench's packages, rules and the reboot fallback's dry run to
developer mode, and turning it off still takes them away. If mDNS doesn't
find it, `--host` names it (`couchmix.local`, or its address). A code
works for 5 minutes; three wrong tries bring a new one, and the TV waits
2 minutes for Add key. Turning developer mode off on the console takes
the keys, sudo and SSH away (and the bench's extras, not what setup.sh
built: the runner's build packages stay). A console that can't reach its
screen: put the public key on the card's boot partition as
`couchmix-dev.pub` (`/boot/firmware/couchmix-dev.pub` on Pi 5, or
`/boot/couchmix-dev.pub` on ROCK 5C), and it's on at the next boot.
