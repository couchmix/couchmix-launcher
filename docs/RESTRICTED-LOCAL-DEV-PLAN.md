# Game development from an approved laptop

Follow-up brief for Ultra · After [parental controls v1](PARENTAL-CONTROLS-PLAN.md)

## Outcome

A parent approves a laptop once for game development on the whole console.
Anyone using that laptop can build and playtest games with parental controls
active. Switching avatars never grants access. The parent can revoke the
laptop at any time.

V1 ships independently. Until this follow-up is available, Local Dev stays
hidden and cannot run while restrictions apply.

## Pairing

1. Offer **Approve this laptop for game development** on the console. Show
   the computer name, key fingerprint and pairing code. Keep full console
   access a separate choice that requires parent authorization.
2. Show the warning below, then ask for the parent PIN. Have the supervisor
   authorize the specific pairing request. A declined or expired request
   grants nothing.
3. Record a revocable development credential for that laptop on this console.
   The grant works with every profile. There is no per-profile switch,
   project owner or extra approval for a new game or rebuild.

> Anyone using this laptop can run code as a game on this console, including
> projects downloaded from other people. Couchmix can’t verify who wrote
> the code. Each build runs in the game sandbox with the shared internet
> rules. This laptop can see shared playtest logs and performance data.

List these laptops separately from computers with full console access.
A laptop that already has full access keeps that access until the parent
revokes it. Adding a development credential alone cannot downgrade it.

## Building and playing

- Start a session when an approved laptop explicitly syncs, pushes or runs a
  project. Support `couchmix push`, `couchmix run` and `couchmix dev`,
  including automatic restarts on edits. Show shared projects in the
  library and Local Dev shelf during the session. Keep GitHub release
  approval separate, even for a game with the same slug.
- Keep the existing [shared `dev:<slug>` project IDs](../console/library/store.py).
  Siblings working on the same slug update the same project. Saves and play
  history follow the active player. A watch session may restart its own
  playtest only. Discard queued restarts on player change so an edit cannot
  interrupt someone else's game.
- Let approved laptops use `couchmix dev`, `couchmix logs` and `couchmix stats`
  for shared Local Dev playtests across profiles. Limit output to development
  runs. Never stream a GitHub game's logs or general system diagnostics.
- Apply the normal game sandbox. Internet starts off and follows the parent's
  per-game decision across edits. Recheck on every launch, restart and resume,
  even if the manifest requests internet or a parent temporarily lifts the
  console's restrictions.
- On profile change, sleep or restart, end the session and require a fresh
  action from an approved laptop. The console-wide grant survives. A new
  session on another profile requires no further PIN.
- On revocation, invalidate that credential, close its connections and stop
  its playtests and watches. Reject pending publications, restarts and
  reconnects. Preserve projects, saves and other approved laptops' grants.

## Implementation boundary

Today's [pairing service](../system/couchmix_system/devmode.py) grants SSH
as the console user. The [kit](../dev/couchmix-dev) sends a
[Python agent](../console/supervisor/guest_agent.py) that can forward arbitrary supervisor
commands. A development pairing needs a console-installed agent that accepts
only supported project, playtest and diagnostic operations. Check the laptop
credential and operation on every request. Keep signed releases, parent
settings, PIN clearing, shell access and raw control sockets out of reach.
Never fall back to full SSH when the restricted interface is unavailable.

One transport option is a dedicated SSH key per laptop with an
[OpenSSH forced command](https://man.openbsd.org/sshd.8#AUTHORIZED_KEYS_FILE_FORMAT)
that runs only the installed agent. Disable shell access and forwarding.
The laptop can supply game code for the sandbox only.

## Acceptance tests

- Approve one laptop, reject a second and verify the warning precedes PIN
  entry. Push, run and repeatedly edit a downloaded project without another
  approval. Check library visibility, automatic restarts and blocked internet
  even with `"internet": true`.
- Switch from Sam to Jo during an edit. Verify a queued restart cannot
  interrupt Jo. Use the same laptop on Jo's profile without a PIN. Check
  that the project, logs and performance data are shared and saves are
  separate. Starting a GitHub game must leave its output private.
- Lift restrictions temporarily. Confirm the development laptop still cannot
  enable internet, run shell commands, change approvals, clear the PIN or
  access system diagnostics. Verify a GitHub release still needs approval
  once restrictions return.
- Revoke a laptop mid-sync and again during a watched playtest. Confirm
  queued work, reconnects and stale resume requests fail. Check another
  approved laptop can still use the preserved project after reboot.
