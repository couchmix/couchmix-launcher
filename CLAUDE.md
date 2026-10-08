# Couchmix

## Claim the Pi before you use it

Other sessions use the Pi (`couchmix@couchmix.local`) too. Before you deploy
to it or run tests on it (the bench, the soak, the cart sweep, anything that
drives the console), claim it, and release it when you're done:

```sh
spike/pi/claim.sh couchmix@couchmix.local "<who>" "<what>" <minutes>   # take it, or renew yours
spike/pi/claim.sh couchmix@couchmix.local release "<who>"
spike/pi/claim.sh couchmix@couchmix.local                              # who holds it
```

`<who>` names your session (your branch or worktree), `<what>` says what
you'll run. Claim only as long as you need; take it again under the same
`<who>` to extend it. If someone else holds it, `claim.sh` says who and
what and waits; `--no-wait` gives up instead (exit 75), which suits a
command with a timeout. Don't release (`--force`) or work around anyone
else's claim: wait, or ask the user.

`spike/pi/deploy.sh` and, on the Pi, `bench/couchmix_bench.py`,
`bench/soak.py` and `bench/cart_sweep.py` wait for someone else's claim
too. Give them your `<who>` so your own claim doesn't stop them:
`spike/pi/deploy.sh --who "<who>" couchmix@couchmix.local`, and
`--who "<who>"` on the bench, soak and sweep command lines.
