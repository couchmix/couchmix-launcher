# Developing games with Couchmix Launcher

`couchmix-dev` runs your game with Couchmix Launcher while you work on it:
on a Raspberry Pi 5 or Radxa ROCK 5C on your network, or on the dev console
in Docker, which you see and play over VNC. It needs `python3` (3.9 or
later: macOS's own, or any Linux's) and nothing else gets installed; the
dev console needs Docker too.

```
alias couchmix-dev="python3 ~/couchmix-launcher/dev/couchmix-dev"    # wherever your checkout is
couchmix-dev up
```

`up` starts the dev console and, on a Mac, opens it in Screen Sharing
(elsewhere, point a VNC viewer at `localhost:5901`). The first time it
builds the images, which takes a few minutes. After that, `up` takes a
couple of seconds, and it rebuilds the console from your checkout each
time. The images are arm64, as the Pi is: an Apple silicon Mac, or an
arm64 Linux machine. Click into the VNC window to type:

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
next `up`. There's no sound, and pads on your computer don't reach it:
the keyboard is player 1.

## Your game

Build it for aarch64 Linux, with any engine, into a cartridge tree with a
`manifest.json`: [Making games for Couchmix](../docs/DEVELOPING.md) has
the format and what the console gives a game. From the checkout, run
`dev/couchmix-pack TREE -o game.cmx` and `dev/couchmix-dev push game.cmx --launch`.
See [console/carts](../console/carts/) for small examples in C.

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
  On hardware that advertises file-based updates, a tree push sends a file
  index, the sibling manifest, and the payloads the console needs. Editing one
  file sends just that file's bytes plus metadata. The console rebuilds the
  stored archive and hardlinks verified, mode-matching files into a fresh
  installation. Prepacked carts keep their exact archive bytes. Older consoles
  and trees that exceed the stored archive limit use the full archive transfer.
  A failed update leaves any previous version playable, and pushing while the
  old version is running lets that session finish on its existing tree while
  making the update ready for the next launch. `couchmix-dev run` prepares
  staged updates the same way before restarting the game.

Manually copied dev archives that were not prepared during push still validate
and install in the background on first launch, with up to 120 seconds for
preparation. Status and Cancel stay responsive. Cancellation prevents the
pending request from starting a game.
The installation identity includes the SHA-256 of both the archive and its
sibling manifest, along with the installation format. Validated installations survive supervisor restarts and Pi reboots.
An unchanged archive reuses its installed tree without extracting or hashing
its complete payload again. Packed developer launches verify file and parent
metadata on the preparation worker. Status and Cancel remain available during
that verification. Creating or retiring a hardlink changes inode change time.
File-based installations can verify that change against the recorded content
digest. Earlier stat-only installations retain their strict metadata checks.
The game receives a read-only installed tree through
the normal jail. Its launch deadline starts when its process does.

Developer installations reside below `dev-trees/.installed-v1/`. Each archive
identity has a complete `root/`, an `installed.json` validation receipt, and a
`published.json` commit receipt. Publication follows file and parent directory
synchronization. A renamed candidate without its commit receipt requires repair.
Startup snapshots abandoned staging trees and temporary source receipts before
accepting requests. A background worker removes only that snapshot. Source
locators retain the archive digest and freshness fields, including change time.
A cancelled or interrupted request cannot publish an incomplete installation.
An undo record covers promotion of the archive, sibling manifest, and source
locator. After a supervisor crash, startup restores an interrupted promotion
before accepting commands. Interrupting a client transfer keeps a running game
on its existing tree. Restarting the supervisor retains its usual behavior of
reaping orphaned games, and the recovered cart is available to launch again.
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

Supervisor `dev_install` events separate reuse, required storage, and completed
installation. Completed events record validation, hashing, extraction, file
creation, writes, and synchronization costs. Extraction reports CPU time and
compressed input bytes. These input counts describe archive content, not
physical storage reads. Reused installations report zero asset installation
bytes.

## On a hardware console (Raspberry Pi 5 or Radxa ROCK 5C)

A console from the Couchmix image has developer mode on from its first
boot, and always says on its network that it's there (over mDNS, as a
`_couchmix._tcp` service: its id and whether it's in setup, has developer
mode off, or is ready to pair). From your computer, on the same network:

1. **Plug it in** to the TV and power, and go through first-time setup on
   the TV. Join it to your Wi-Fi there (or plug in Ethernet).
2. **Find it:** `couchmix-dev find` lists each console that answers, with
   its id, address and what to do next with it.
3. **Pair:** `couchmix-dev pair`. The TV asks **Allow this computer?** and
   shows a 6-digit code; type that code at the `Code on the TV:` prompt.
   When it matches the code worked out here, `pair` says **Codes match.
   Choose Allow on the TV.**: choose Allow, and it's done.
4. **Push:** `couchmix-dev push game.cmx --launch`, `couchmix-dev run
   --watch`, `logs` and `stats` now go to that console: the first one you
   pair is the default, so there's no `--target` to give.

Pairing sends `~/.ssh/id_ed25519.pub` (or `--key some.pub`); the console
adds it, with SSH for keys only and sudo without a password, when someone
chooses Allow on the TV, and not before. The code is how you know the
console you paired with is the one on your TV: it's worked out on both
sides from both keys and a random number each, so something else on the
network that answers in the console's place can't make the TV's code and
this computer's come out the same. If they don't match, `pair` says so and
pins nothing: choose **Don't allow** on the TV. (A mistyped code ends the
same way; choose Don't allow and pair again.) `pair` never shows its own
code: you read the TV's.

After pairing, a console is reached by its id at its last address, with
its SSH host key pinned (`~/.config/couchmix-dev/known_hosts`, as
`couchmix-<id>`) and the key you paired, never by trusting whatever key
answers. If it doesn't answer there (DHCP gave it another address), it's
looked for again by its id and tried once where it is now. What's
remembered is in `$XDG_CONFIG_HOME/couchmix-dev` (`~/.config/couchmix-dev`):
`consoles.json`, the pins, and `pairing.json` while a pairing waits for
its code (a salted hash of it, never the code).

- More than one console: `--console ID` (or its name) picks one for a
  command; `couchmix-dev use ID` makes it the default, and inside a project
  also writes `"target": "console"` and `"console": ID` into
  `couchmix-dev.json`. `COUCHMIX_CONSOLE` picks one for a shell.
  `couchmix-dev forget ID` forgets one and its pin.
- Nothing found: `find` says whether it couldn't send at all (on macOS,
  allow Local Network access for your terminal, or the app it runs in, in
  System Settings > Privacy & Security > Local Network; a sandbox or a
  firewall says so too) or sent and heard nothing. When multicast finds
  nothing it asks every address in this computer's /24 by itself;
  `--host ADDR` asks one address (Settings > About on the TV shows it),
  `--subnet CIDR` a range, and `--wait 60` keeps asking while the console
  boots or joins the network.
- `next` in `find --json` is `ready` (paired), `pair`,
  `turn_on_developer_mode` (it was turned off: Settings > About > Developer
  mode > Turn on), `finish_setup`, or `verify`: more than one machine
  answered as that console, so check its address on the TV and give that
  to `pair --console`.
- A coding agent can do all of this for you: `couchmix-dev init --agents`
  writes how (find, act on `next`, ask you for the TV's code, push) into
  the project's `AGENTS.md`. `pair --json` and `pair --code NNNNNN --no-wait
  --json`, then `pair --finish --json`, are its steps.
- ssh by hand: `ssh -o HostKeyAlias=couchmix-ID -o
  UserKnownHostsFile=~/.config/couchmix-dev/known_hosts couchmix@ADDRESS`.

`--console user@host` reaches a console as your own ssh does instead (with
`--target console`, or `"target": "console"` in `couchmix-dev.json`, when
nothing is paired), and with nothing paired, `--target console` means
`couchmix@couchmix.local` as before. The user is the one the console runs
as: the supervisor's socket is in that user's runtime directory.
`COUCHMIX_DEV_SSH` passes more ssh options, such as `-F` and a config file.
`up` and `down` don't apply: a hardware console starts at boot.

Developer mode turned on at first boot is for making games: it doesn't
make the extras (the reboot fallback's dry run, and the user in
systemd-journal), which `console/pi/deploy.sh` and setup.sh need for
working on Couchmix itself. Turn developer mode off and on from the TV
(Settings > About > Developer mode), and it makes them. A deploy doesn't
keep developer mode on for good there, as it does on a console set up
from Raspberry Pi OS: on a console from the image, setup.sh leaves those
to developer mode. Turning developer mode off on the console takes the
keys, sudo and SSH away (and the extras, not what setup.sh built: the
runner's build packages stay), and it stays off across reboots until
it's turned on again on the TV. A console that can't reach its screen:
put the public key on the card's boot partition as `couchmix-dev.pub`
(`/boot/firmware/couchmix-dev.pub` on Pi 5, or `/boot/couchmix-dev.pub`
on ROCK 5C), and it's on at the next boot with that key.
