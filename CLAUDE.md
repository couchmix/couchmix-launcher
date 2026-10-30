# Couchmix Launcher

This repository contains Couchmix Launcher, the Raspberry Pi 5 game launcher
and its console services: the library, supervisor, sandboxed runner, input,
Bluetooth, device setup, and SD card image. Couchmix is the umbrella name;
Couchmix Engine is the custom game engine optimized for the Pi 5 GPU, and
Couchmix Studio is the toolbox for building games with AI.

The developer tools in `dev/` remain Launcher's development client and cart
packer. See [README.md](README.md) for the product boundaries and naming rules.
Keep shared platform identifiers, device paths, and historical milestone names
as they are when updating product labels.

## Claim the Pi before you use it

Other sessions use the Pi (`couchmix@couchmix.local`) too. Before you deploy
to it or run tests on it (the bench, the soak, the cart sweep, anything that
drives the console), claim it, and release it when you're done:

```sh
spike/pi/claim.sh couchmix@couchmix.local "<who>" "<what>" <minutes>   # take it, or renew yours
spike/pi/claim.sh couchmix@couchmix.local release "<who>"
spike/pi/claim.sh couchmix@couchmix.local                              # who holds it
```

`<who>` names you alone: your branch or worktree plus your task (say
`repo-overview-648ee9/threads-check`), since other agents may work in the
same worktree. Two agents under one name don't wait for each other, the
second one's claim replaces the first's, and either one's release ends
it. `<what>` says what you'll run. Claim only as long as you need; take it
again under the same `<who>` to extend it. If someone else holds it,
`claim.sh` says who and what and waits; `--no-wait` gives up instead
(exit 75), which suits a command with a timeout. Don't release
(`--force`) or work around anyone else's claim: wait, or ask the user.

The deploy scripts (`spike/pi/deploy.sh`, `launcher/deploy.sh`,
`system/deploy.sh`) and, on the Pi, `bench/couchmix_bench.py`,
`bench/soak.py`, `bench/cart_sweep.py` and `pi/run-milestone.sh` wait for
someone else's claim too. Give them your `<who>` so your own claim doesn't
stop them: `spike/pi/deploy.sh --who "<who>" couchmix@couchmix.local`, and
`--who "<who>"` on the bench, soak, sweep and run-milestone command lines.
Put it on the command line of anything you start with `systemd-run`: the
unit doesn't see your shell's `COUCHMIX_WHO`, and without a name it waits
for your own claim to run out. Other scripts that drive the console
(`task_count.py`, `pi_shots.py`, `system/pi/check_restart.py`) don't look
at the claim: hold yours while you run them.
