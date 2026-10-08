# Making a game on the Mac

`couchmix-dev` runs your game on a Couchmix console while you work on it:
the dev console in Docker, which you see and play in Screen Sharing, or a
Pi on your network. You need Docker Desktop and macOS's own `python3`;
nothing else gets installed.

```
alias couchmix-dev="python3 ~/couchmix/dev/couchmix-dev"    # wherever your checkout is
couchmix-dev up
```

`up` starts the console and opens it in Screen Sharing. The first time it
builds the images, which takes a while: the runner is compiled from
source. After that, `up` takes a couple of seconds, and it rebuilds the
console from your checkout each time, so its code is never older than
your checkout. The runner is built only that first time; when the
checkout pins a newer one, `up` says how to rebuild it. The images are
arm64, as the Pi is: an Apple silicon Mac. Click into the Screen Sharing
window to type:

| Key | Launcher | Game |
|---|---|---|
| Arrows | move | d-pad (WASD too) |
| Enter | choose | Start |
| Escape | back | Home |
| F1 | Home | Home |
| Z / Space, X / Shift, C, V | | A, B, X, Y |
| Q, E | | L, R |
| Backspace | X | Select |
| Ctrl+V | paste into Add a game | |

`couchmix-dev down` stops it. Your carts, saves and logs are kept for the
next `up`. There's no sound, and pads on the Mac don't reach it: the
keyboard is player 1.

## Your game

In your game's directory, say how it builds and what it makes:

```
couchmix-dev init --build "zig build -Doptimize=ReleaseSmall" \
  --cart zig-out/bin/mygame.wasc --watch "src/**/*.zig" --watch build.zig
```

That writes `couchmix-dev.json`. The build runs on your Mac, with your
toolchain; leave `--build` out if something else builds the cart, and
the cart itself is watched.

The console plays wasmcart ABI 4 carts only: build against the
`wasmcart.h` of wasmcart 0.31.0 or later (or bindings made from it), and
let the manifest say `"abi": 4`, as `wasmcart-pack` from 0.31.0 writes it.
An older cart doesn't start, and `run` says why: `mygame.wasc was
refused: abi_unsupported (built for wasmcart ABI 3; this console plays ABI
4)`, or, when the manifest doesn't give its ABI, the same reason from the
runner. Then:

```
couchmix-dev run --watch
```

It builds, copies the cart to the console and starts it, without the
launcher in between. On every save of a watched file it builds again and
restarts the game, which writes its save first, so you carry on where you
were. In the dev console the new build is on screen within about a second
of the build finishing. A failed build prints its errors and leaves the
game running. If the game crashes, the watch says why and carries on,
and your next save starts it again. `--reset-save` starts from no save,
once a build works (the old one is kept as `dev-<name>.sav.reset` on the
console, in place of any kept before).

The cart is `<name>.wasc` on the console and has a tile in the library,
so you can also start it from there.

## While it runs

- `couchmix-dev logs` follows your game's log: what it prints with
  `wc_log`, and the runner's own lines. It moves on to each new run.
- `couchmix-dev stats` shows frames per second, frame time (p50 and p99)
  and memory every second. In the dev console expect 52-57 fps where the
  Pi gives 60: Docker Desktop's timers oversleep. Memory there is the
  runner's resident set; on the Pi it's the game's scope, which is what
  its 1 GB limit applies to.
- `couchmix-dev check` runs the console's own checks: a malformed cart is
  refused, a hung game is killed and the library comes back, and Home
  pauses and resumes a game. It quits your game first.
- `couchmix-dev push some.wasc [--launch]` copies any cart over, and
  plays it.

## On the Pi

Every command takes `--target pi` (or put `"target": "pi"` in
`couchmix-dev.json`), and `--pi user@host` if it isn't
`couchmix@couchmix.local`. The user is the one the console runs as: the
supervisor's socket is in that user's runtime directory. It uses ssh, so
set up a key first; the console must be deployed (`spike/pi/deploy.sh`,
which also builds the runner the checkout pins). `COUCHMIX_DEV_SSH`
passes ssh options, such as `-F` and a config file. `up` and `down` don't
apply: the Pi's console starts at boot.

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
needs no password, and `spike/pi/deploy.sh` works as on the dev Pi; after
a deploy (which installs the test carts) the bench does too. setup.sh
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
`couchmix-dev.pub`, and it's on at the next boot.

## Tests

```
python3 -m unittest discover -s dev/tests -v
```

The ones that need Docker skip without it. `test_tool.py` drives
`couchmix-dev` with a scratch project whose build runs in Docker, and
checks the screen over VNC; `COUCHMIX_DEV_PI=user@host` adds its checks
against a real Pi. `test_enroll.py` is `enroll`'s, against the console's
real enrolling listener on this machine and a pretend mDNS responder;
`system/sim/devmode/run.py` runs it against a console in Docker, avahi
and all.
