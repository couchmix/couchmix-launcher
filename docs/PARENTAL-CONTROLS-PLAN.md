# Parental controls for Couchmix

Implementation brief for Ultra · v1

## Outcome

A child can pick their profile and play approved games offline without a PIN
prompt. Developers can publish without filling out a questionnaire.
While controls are enabled, v1 reserves Local Dev for temporary adult access.
[Game development from an approved laptop](RESTRICTED-LOCAL-DEV-PLAN.md)
is a separate follow-up.

Ship console-wide parental controls and optional **OARS 1.1 content
information** together. The developer describes the game. A parent can
approve a release for everyone or let a child play it once.

Keep everything local and opt-in. New and existing consoles start with
controls off. First boot requires no parent PIN and gives the first profile
no special privileges. Preserve existing profiles, saves, history, installed
games and settings.

Use **one parent PIN per console and no per-profile PINs**. When controls
are on, the same game and internet restrictions apply to everyone, including
adults. A parent can lift them temporarily on any profile. No profile has
permanent adult access. Profiles keep separate saves, play history, avatars
and preferences. Anyone can select any avatar without a PIN.

## What the family sees

1. In **Settings → Parental controls**, set and confirm the parent PIN to
   turn controls on. Show “Write down your PIN and keep it somewhere safe.”
   Apply the rules to all current and future profiles automatically.
   Review computers that already have full console access. Start with an
   empty approved library and offer bulk approval during setup.
2. Give parents **Options → Allow for everyone** on an installed GitHub
   game. Show the version, developer-reported content and interactive features
   before approval. **Internet access** starts off for each approval. Show the
   effective permission separately from declared features such as chat.
   Approval, revocation and internet changes apply across all profiles.
3. While restrictions apply, keep the usual Home, Continue Playing and Library.
   Omit unapproved releases, Local Dev, Search, Discover and repository links.
   An empty library says “Ask a parent to add games.” Keep everyday controls
   such as volume, controller pairing and power available.
4. From any profile, choose **Parental controls → Temporarily lift restrictions**
   and enter the PIN. Show the full library and use the normal per-game
   internet settings for this session. Keep the active player's saves and
   history. Show an open padlock in the launcher header while access is active.
   The same menu item becomes **Restore restrictions**. Selecting it returns
   to the approved library on the same profile immediately, without a PIN.
   Both actions leave parental controls enabled and the shared rules unchanged.

Use the controller throughout. Keep **Parental controls** reachable from
every profile. A parent can authenticate to change the PIN, edit the rules
or turn controls off. Entering the PIN for a specific task such as approving
a game or pairing a laptop authorizes only that task. Starting an adult
session requires explicitly choosing **Temporarily lift restrictions**.

Require parent authorization to create or delete profiles, change approvals,
install or update GitHub games, remove games, change game release channels,
clear data, change per-game internet permissions, grant full console access
or pair a laptop. Hide unavailable actions while restrictions apply.

## Bulk approval

During setup and later under **Parental controls → Approve games**, let a
parent select multiple installed GitHub games with the controller. After
parent authorization, list unapproved releases with nothing selected. Show
each installed version, its developer-reported content and interactive
features. Flag missing information.

Show an **Internet access** toggle beside each game whose installed manifest
requests `"internet": true`. Use the [installed record's `default_internet`](../console/library/registry.py)
to identify requests. Every toggle starts off, even if the parent normally
plays that game online. Selecting a game never enables internet by itself.
Games without a request stay offline in this flow.

Show the selected games, count and internet choices. Confirm them together
with **Allow for everyone**. Recheck each release and save its approval and
internet choice together. Skip and report changed or removed releases.
A replacement needs its own review. Leave unselected games, existing
approvals and normal internet settings untouched. Cancelling changes nothing.

## Play once

From any profile with restrictions active, open **Parental controls → Play once**.
Require the parent PIN before showing unapproved installed GitHub games.
Show the chosen release's content information, the active player and the
internet setting before confirmation. Close the parent interface and launch
the game with the active player's saves. Keep adult access locked and the shared
library unchanged.

**Proposed session rules.** Keep internet off. Bind the exception to the
current profile, installed release and one game run. Home can pause and
resume that run. End the exception on game exit, profile change, sleep or
console restart. A cancelled or failed launch leaves no grant behind. After
expiry, hide the title again, including in Continue Playing, and reject
both resume and relaunch without fresh approval.

## Parent PIN and adult access

- **Set and confirm.** Accept 4–8 digits, including leading zeros. Default
  to a length of four without presetting a PIN. Let the parent submit
  explicitly so a longer PIN never submits after the fourth digit.
- **Discreet entry.** Let parents use stick directions and controller buttons
  to enter digits directly, with a numeric keypad as an alternative. Mask the
  digits in both modes. In discreet mode, never highlight the chosen digit
  or animate the corresponding input on the TV. Offer both modes when
  setting, changing and entering the PIN.
- **Verification.** The [supervisor](../console/supervisor/couchmix_supervisor.py)
  verifies the PIN, tracks failed attempts and enforces the cooldown.
  It manages adult sessions and stores the PIN only as a
  [salted password hash](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html).
  Keep the PIN and its input sequence out of logs, broadcasts and saved
  launcher state.
- **Failed attempts.** Count incorrect submissions across all profiles and
  PIN prompts on the console. The sixth failure in a rolling 30-minute window
  starts a 30-minute [cooldown](https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html#login-throttling)
  from that attempt. Persist failure times and the cooldown deadline across
  service restarts and console reboots. During the cooldown, reject PIN
  attempts and show the time remaining. Children can still play approved games.
- **Ending adult access.** The supervisor ends adult access when someone
  selects **Restore restrictions**, switches profiles, turns off the display,
  puts the system to sleep, shuts down or restarts. The launcher's
  **Screen off after** timeout counts even on hardware without sleep.
  Dimming alone has no effect. Immediately clear the open padlock, parent
  prompts and sensitive screens. Anyone can return to the same profile and
  start approved games without a PIN. To resume a game paused during adult
  access, lift restrictions again. Home, Back,
  cancelling a PIN prompt and reconnecting the launcher must never restore
  adult access.
- **Switching players.** Keep the existing close-and-switch prompt. Show
  the paused game's title only if it will still be visible under the shared
  rules after switching. Otherwise ask “Close the paused game and switch
  to Sam?” using the selected player's name. Omit game artwork and keep the
  title out of the entire dialog, including accessibility text. Cancelling
  after wake must leave adult access locked.
- **Forgotten PIN.** Only an already authorized laptop with full console
  access can clear a lost PIN. Keep this administrative operation off the
  TV and out of ordinary launcher commands. There is no recovery code or
  TV reset. Without a trusted laptop that still has access, v1 offers no
  PIN recovery.

## Console settings and system updates

| Action while restrictions apply | Parent PIN |
| --- | --- |
| Change Wi-Fi settings, including joining or forgetting a network | No |
| Check for and install stable system updates | No |
| Edit the time zone | Required |
| Restart into firmware setup (BIOS/UEFI) | Required |
| Switch the system update channel to Beta | Required |
| Install a beta system update, even if already downloaded | Required |
| Manually roll back the system | Required |

Changing Wi-Fi leaves per-game internet restrictions in force. System updates
preserve GitHub game approvals and laptop authorizations.

Enforce time zone and firmware restrictions in the [system service](../system/couchmix_system/service.py).
For protected operations, check the supervisor's authorization for the
requested action. Keep the PIN and its verifier out of the system service.
Have the [console updater](../console/updater/service.py) check the signed
release's channel at install time, even if a parent selected Beta earlier.
Keep automatic recovery after a failed system update independent of the PIN.

## Local Dev and full console access in v1

Keep the existing developer workflow when controls are off. With controls
enabled, only **Temporarily lift restrictions** makes Local Dev available.
Exclude `dev:<slug>` entries from Home, Library, history, approval lists
and **Play once** while restrictions apply. The supervisor must refuse
launch, automatic restart on edits and resume from any caller, including a
paired laptop. On relock, hide paused playtests and discard pending launch
requests. Preserve projects and saves.

[Developer mode](../system/README.md#developer-mode) is on by default at
first boot. Today's pairing grants SSH as the console user. Enabling
parental controls leaves that access in place unless the parent revokes it.
Explain during setup that anyone with this access can change console data
and clear the parent PIN.

- During setup and later in PIN-protected **Parental controls**, list
  computers with full access. Include keys installed through a prepared
  card. Show each key's fingerprint and the computer name or key comment
  when available. Use the actual authorized keys, since the current count
  and last pairing cannot identify every computer.
- Offer **Revoke access** for each computer. Revoke the selected credential
  on the console, end its active access and reject reconnects. Preserve
  unrelated credentials. Show failures and refresh the list so the parent
  can see which computers still have access.
- Once controls are enabled, require parent authorization in the system
  service for developer mode changes, revocations and new full-access
  pairings, including pending requests. Refresh the review if the list of
  authorized computers changes during parental controls setup.

## Game metadata and developer workflow

Add optional `content_rating` to **each game** in `couchmix.json`. Use the
same format for native and web games, including multi-game repositories.

```json
{
  "games": {
    "star-haul": {
      "title": "Star Haul",
      "entry": "index.html",
      "internet": true,
      "content_rating": {
        "oars-1.1": {
          "money-advertising": "moderate",
          "violence-cartoon": "mild",
          "social-chat": "moderate"
        }
      }
    }
  }
}
```

Support **23 IDs** throughout the questionnaire, validator and console.
Use the 22 IDs in the [published OARS 1.1 schema](https://github.com/hughsie/oars/blob/master/specification/oars-1.1.rnc)
plus `money-advertising` for compatibility with the
[official generator](https://github.com/hughsie/oars/blob/master/docs/generate.html#L121-L142).
Label it **Advertising**. Follow the [OARS semantics](https://github.com/hughsie/oars/blob/master/specification/oars-1.1.md)
and accept `unknown`, `none`, `mild`, `moderate` and `intense`. Keep the
vocabulary in the repo so validation and display work offline.

| Declaration | Meaning for the parent |
| --- | --- |
| No `content_rating` | Content information unavailable |
| `"content_rating": {"oars-1.1": {}}` | Developer reports no applicable content |
| Populated `oars-1.1` | Omitted IDs mean `none`. An explicit `unknown` remains unknown. |
| Unrecognized version or attribute | Keep the game loadable. Flag incomplete information and show what the console understands. |

- Add an optional `couchmix rate [--game <slug>]` questionnaire. Explain each
  choice, confirm before writing, preserve sibling games and unrelated fields,
  and leave the file untouched on cancellation. Never generate an empty
  declaration by default. Keep `init`, `new`, `check` and publishing usable without ratings.
- Have `couchmix check` point to the game and invalid field for malformed
  declarations, unsupported IDs or invalid values. Keep strict authoring
  checks separate from forward-compatible console reads.
- Carry the declaration through catalog lookup, packaging, sync, install and
  updates. Show plain-language notes on Game info and during approval, grouped
  into content and interactive features. Label them **Developer-reported**.
  Use the installed package for approval even if the GitHub listing differs.
  Parents can approve an unrated release. No declaration grants access by itself.

## Enforcement and release changes

- Store one console-wide setting, shared release approvals and per-game
  internet choices alongside the library. Use stable profile IDs for saves
  and play sessions. Never store an adult role or exemption on a profile.
  Keep temporary adult access and **Play once** grants in memory only.
  Bind both kinds of GitHub approval to the canonical game ID, installed
  tag and asset fingerprint (`asset_id`).
  Recheck that identity when approving, launching and resuming.
  A reused tag with a replaced asset, an upgrade or a downgrade needs fresh
  approval even when the descriptors match.
- After updating a game approved for everyone, offer to renew that shared
  approval. Show the new declaration and any changes. Until confirmed, hide
  the new release while restrictions apply. A failed update or an update
  check leaves approval intact. Uninstalling clears the game's grants.
  Deleting a profile ends its sessions and leaves shared approvals and
  console-wide laptop pairings intact. Preserve saves under existing rules.
- Make the supervisor authoritative for library results, protected commands,
  launch and resume. Deny protected actions until policy is loaded. Check
  the active profile, the suspended game's owner and the permissions the
  game launched with. The [input service](../console/input/couchmix_input.py)
  can send resume directly. A matching profile ID never proves adult access.
- While restrictions apply, only a shared GitHub release approval or a
  valid **Play once** exception permits play. On relock, clear stale tiles,
  pending requests and adult notifications even if the profile stays the same.
  Filter recent games and history using the same rules as the library.
- Apply the shared per-game internet choice when launching under restrictions.
  Preserve the normal game setting. Never resume a more permissive sandbox
  under the shared rules, including when controls are first enabled with a
  game paused. Let the player close it and start an approved game afresh.
  Require a fresh launch if the sandbox permissions have changed.
  Explain that [previously downloaded data](../sites/developer.couchmix.gg/src/content/docs/reference/storage.md#game-folders)
  remains available across profiles even when offline.

## Proposed v1 limits

- These controls cover ordinary console use. People with full SSH, system
  access or physical access to the storage can change the console outside
  these controls.
- Explain during setup that anyone can select another player's avatar and
  use their saves. A parent authorizes a play session for whoever is
  holding the controller. The console cannot tell when it changes hands.
- Leave automated age filtering, custom descriptors, ratings badges, playtime
  limits, schedules, remote management and a local history of successful
  parent PIN use for later.

## Suggested implementation order

1. **Metadata and CLI** — [manifest parser](../console/runner/manifest.py),
   [kit commands](../dev/couchmix-dev), [catalog selection](../dev/kit/catalog.py),
   [GitHub listings](../console/library/github.py) and [installed records](../console/library/registry.py).
2. **Shared approvals, PIN verification and session rules** — [library store](../console/library/store.py),
   [library commands](../console/supervisor/library_service.py),
   [supervisor](../console/supervisor/couchmix_supervisor.py) and
   [system service](../system/couchmix_system/service.py).
3. **Local Dev and existing laptops** — enforce the v1 rules in the supervisor,
   add individual key review and revocation to the [pairing service](../system/couchmix_system/devmode.py)
   and [key handling](../system/couchmix_system/devhelper.py), and cover
  full-access PIN clearing. Leave restricted pairing to the
  [follow-up](RESTRICTED-LOCAL-DEV-PLAN.md).
4. **Controller flows** — [console state](../launcher/couchmix_launcher/console.py),
   [navigation](../launcher/couchmix_launcher/navigation.py) and [QML screens](../launcher/qml).
   Update the [launcher guide](../launcher/README.md), [kit guide](../dev/README.md)
   and [manifest reference](../sites/developer.couchmix.gg/src/content/docs/reference/manifest.md).

## Acceptance tests

- Upgrade an existing library with controls off. Verify unchanged play,
  profile switching, publishing and developer workflows.
- Complete first boot without a PIN. Enable controls with a single profile
  and a game paused. Verify the first player sees only approved games,
  cannot resume an unapproved game and can reach PIN-protected management.
  Create a second profile and verify it inherits the same rules. Neither
  avatar grants adult access.
- Set, change and verify PINs of every length from 4 through 8 with both
  entry modes. Check the four-digit default, leading zeros, invalid lengths
  and mismatched confirmation. Verify discreet entry reveals no digit on TV.
- Verify setup shows the reminder to write down the PIN after confirmation
  without displaying the digits. Check that the PIN and input sequence stay
  out of logs, broadcasts and saved launcher state. Verify a launcher or
  system-service request cannot grant itself parent authorization.
- With one profile, lift restrictions and pause an unapproved game. Verify
  the same menu item now says **Restore restrictions**. Select it without a
  PIN. Check that the profile and saves are unchanged, the padlock and hidden
  titles disappear, and Home and direct resume cannot restore access. Verify
  **Temporarily lift restrictions** returns and requires the PIN again.
- Fail five times across different prompts, reboot and fail once more within
  30 minutes. Verify a full 30-minute cooldown from the sixth failure.
  Restart during the countdown and check that the deadline stays the same,
  approved play works and the correct PIN works again at expiry. Repeat
  with the first failure outside the rolling window and expect no cooldown.
- Temporarily lift restrictions on Sam's profile. Verify the open padlock,
  full library, normal internet settings and Sam's saves. Pause a game and
  confirm closing it to switch to Jo. Return to Sam without a PIN. Verify
  both profiles show the approved library, use the shared internet rules
  and have no unlocked indicator. Lifting restrictions again requires the PIN.
- Use the PIN for bulk approval or laptop pairing and return Home. Verify
  neither action starts an adult session or reveals other games.
- Test display off without suspend and system sleep separately. Dimming
  alone keeps adult access. After either wake on the same profile, verify
  the library, history and notifications hide restricted titles. A paused
  adult game survives but Home and direct resume cannot reopen it without
  the PIN. For a game approved offline but played online during adult access,
  verify a fresh launch works offline without a PIN. Verify sensitive parent
  screens cannot reappear on wake.
- Switch profiles while a hidden game is paused. Verify the confirmation
  contains neither the title nor artwork, including in accessibility text.
  Cancel after wake and verify adult access stays locked. Repeat with an
  approved game and verify the usual title appears.
- Shut down during adult access and power on. Test restart separately.
  Verify the last player can return without a PIN under the shared rules.
- Approve a game for everyone. Switch between Sam and Jo without a PIN.
  Verify identical game access, internet off by default and separate saves
  and history. Enable internet and check both sandboxes. Revoke access
  and verify the game disappears for both players.
- Bulk-select rated and unrated games during setup and later in Settings.
  Include two games requesting internet and one without a request. Verify
  only the first two have toggles, both initially off. Enable one. Cancel
  and verify nothing was saved. Repeat and confirm. Check that only the
  chosen game gets online for all profiles and normal settings stay intact.
- Replace an asset and remove another game before bulk confirmation. Verify
  both are reported as skipped and neither an approval nor an internet grant
  transfers. Unchanged selections retain their individual choices.
- Use **Play once** for Sam. Verify the game runs offline with Sam's save,
  Home can resume it, and parent settings and other titles stay locked.
  Test exit, switching to Jo and back, sleep and restart separately. Check
  that neither child can see, resume or relaunch the game afterward. Cancel
  or fail a launch and verify no exception remains.
- Try direct socket commands, repeated Home presses, wake with an adult game
  suspended, restart, wrong PINs and an incoming laptop request. Verify no
  unauthorized access or disclosure of hidden titles.
- With restrictions active, join a different Wi-Fi network and check for and
  install a stable system update without a PIN. Verify a game with internet
  blocked stays offline and game approvals and laptop access persist.
- Test time zone edits, firmware setup, switching to Beta, installing an
  already staged beta and manual rollback through both Settings and direct
  commands. Verify each requires parent authorization. Confirm a failed
  system update can still roll back automatically.
- Replace an asset under the same tag. Verify neither shared approval nor a
  one-session exception carries over. Test renewal, revocation, failed update,
  uninstall and reinstall.
- With controls off, verify the usual Local Dev workflow. Enable controls.
  Check Local Dev is absent from all shelves, approvals and **Play once**.
  Reject launch, watch restarts and direct resume. Lift restrictions, run a
  playtest, then restore restrictions. Verify queued edits cannot restart it.
- Start with two authorized laptops, including one paired via a prepared card.
  Review both during setup. Revoke one and verify its session ends and it
  cannot reconnect after reboot. Verify the other retains access. Test an
  incoming pairing request across setup and require parent authorization.
- Confirm only a laptop retaining full console access can clear a lost PIN.
  Test a revoked laptop, a new pairing request and the TV without the PIN.
  Verify none can clear it. Preserve saves and profiles.
- Round-trip the rating block through native and web packages. Test missing,
  empty, explicit unknown, invalid and future declarations, cancelled edits
  and selecting one game in a multi-game repository. Include
  `money-advertising` in `couchmix rate` and `couchmix check` tests and
  verify **Advertising** appears in Game info and approval views.

Run `python3 scripts/test.py dev runner-py console input system launcher` from the repo root.
Exercise the controller flow with the real supervisor and headless Qt.
Report any skipped UI or hardware coverage.
