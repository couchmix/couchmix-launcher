# The launcher beside the mockups

Screenshots from the Docker sim (labwc, grim, 1920x1080, shown here at
800x450), made by `launcher/sim/compare.py`. The screens the mockups
draw are the mockup at left and the launcher at right, light above
dark, from `run.sh design` (the mockups' own library and TV). Every
other screen is light at left and dark at right, from `run.sh screens`
(the fake supervisor's demo library). The time and the toasts are
the sim's.

| Screen | Mode | Pixels that differ from the mockup | Ink of its words |
|---|---|---|---|
| [home](home.jpg) | light | 0.35% | 102% |
| [home](home.jpg) | dark | 0.36% | 93% |
| [all-games](all-games.jpg) | light | 0.74% | 100% |
| [all-games](all-games.jpg) | dark | 0.75% | 96% |
| [suspended](suspended.jpg) | light | 0.36% | 100% |
| [suspended](suspended.jpg) | dark | 0.37% | 91% |
| [options](options.jpg) | light | 0.45% |  |
| [options](options.jpg) | dark | 0.45% |  |
| [settings](settings.jpg) | light | 0.55% | 100% |
| [settings](settings.jpg) | dark | 0.54% | 94% |
| [pairing](pairing.jpg) | light | 0.88% | 100% |
| [pairing](pairing.jpg) | dark | 0.88% | 97% |

A pixel differs when a channel is off by more than 40 of 255, every
second pixel each way, the clock left out (`drive.py`'s `differs`).
Milestone 015 changed two of them on purpose, and those parts are left
out too: Settings' Display pane (the TV mode is one row now, its
modes in a picker, with Appearance under it) and the pairing screen's
looking row, as tall as a pad's, which moves Done down.
That can't see a whole weight's change, so the ink of the words on the
ground is weighed too (`drive.py`'s `ink`): 100% is the mockup's.

| Image | Screen |
|---|---|
| [home-end](home-end.jpg) | Home: the row's end, All games |
| [home-gear](home-gear.jpg) | Home: the top bar's gear focused, the tile back to its size |
| [all-games-end](all-games-end.jpg) | All games: scrolled to Add a game |
| [options-game](options-game.jpg) | The Options menu on a game that isn't suspended |
| [game-info](game-info.jpg) | Game info: an installed game with a save |
| [game-info-downloading](game-info-downloading.jpg) | Game info: downloading |
| [game-info-failed](game-info-failed.jpg) | Game info: a download that failed |
| [game-info-unplayable](game-info-unplayable.jpg) | Game info: a game this console can't play |
| [game-info-long-name](game-info-long-name.jpg) | Game info: a long name, the network and plain http |
| [game-info-not-installed](game-info-not-installed.jpg) | Game info: not installed, its save kept |
| [game-info-network](game-info-network.jpg) | Game info: a game that wants the network |
| [game-info-blocked](game-info-blocked.jpg) | Game info: blocked after failing again and again |
| [add](add.jpg) | Add a game |
| [add-typed](add-typed.jpg) | Add a game: an address typed on the pad |
| [add-refused](add-refused.jpg) | Add a game: an address it refuses |
| [settings-display](settings-display.jpg) | Settings: Display, on a 4K30 TV |
| [settings-display-picker](settings-display-picker.jpg) | Settings: the TV mode's picker |
| [settings-display-in](settings-display-in.jpg) | Settings: in Display, on the TV mode |
| [settings-sound](settings-sound.jpg) | Settings: Sound |
| [settings-controllers](settings-controllers.jpg) | Settings: Controllers |
| [order](order.jpg) | Change player order |
| [order-pressed](order-pressed.jpg) | Change player order: A on the second pad |
| [settings-storage](settings-storage.jpg) | Settings: Storage |
| [settings-about](settings-about.jpg) | Settings: About |
| [settings-power](settings-power.jpg) | Settings: Power |
| [pairing-two](pairing-two.jpg) | Pairing: two pads paired, a third connecting |
| [pairing-over-a-suspended-game](pairing-over-a-suspended-game.jpg) | Pairing: by itself, over a game whose last pad dropped |
| [home-suspended](home-suspended.jpg) | Home: a game suspended |
| [home-pad-lost](home-pad-lost.jpg) | Home: a game suspended by a lost pad, and its toast |
| [options-suspended](options-suspended.jpg) | The Options menu on the suspended game |
| [home-closing](home-closing.jpg) | Home: Close game chosen, the game saving on its way out |
| [dialog-switch](dialog-switch.jpg) | Dialog: another game while one is suspended |
| [dialog-network](dialog-network.jpg) | Dialog: the network question |
| [dialog-clear-save](dialog-clear-save.jpg) | Dialog: Clear save data |
| [dialog-delete](dialog-delete.jpg) | Dialog: Delete, on Cancel |
| [dialog-bluez-prompt](dialog-bluez-prompt.jpg) | Dialog: a BlueZ prompt, over pairing |
| [dialog-forget](dialog-forget.jpg) | Dialog: Forget a pad |
| [dialog-keep-mode](dialog-keep-mode.jpg) | Dialog: keep a display mode |
| [dialog-restart](dialog-restart.jpg) | Dialog: Restart, on Cancel |
| [power-menu](power-menu.jpg) | The power menu |
| [toast](toast.jpg) | A toast |
| [starting](starting.jpg) | The starting screen |
| [starting-b-cancel](starting-b-cancel.jpg) | The starting screen: B cancels |
| [cancelled-home](cancelled-home.jpg) | Home after B on the starting screen |
| [game-info-playtime](game-info-playtime.jpg) | Game info: Played and Last played |
| [settings-screen-off](settings-screen-off.jpg) | Settings: Display, on Screen off after |
| [screen-off-picker](screen-off-picker.jpg) | Settings: Screen off after's choices |
| [pad-menu](pad-menu.jpg) | Settings: a connected paired pad's Test and Forget |
| [padtest](padtest.jpg) | Test controller |
| [padtest-held](padtest-held.jpg) | Test controller: buttons, a stick and a trigger held |
| [dim](dim.jpg) | Home dimmed |
| [awake](awake.jpg) | Home after the waking press (it did nothing else) |
| [profile-menu](profile-menu.jpg) | The profile menu, one profile |
| [profile-add](profile-add.jpg) | Add profile |
| [profile-add-typed](profile-add-typed.jpg) | Add profile: a name typed on the pad, a colour chosen |
| [home-new-profile](home-new-profile.jpg) | Home as the new profile |
| [profile-menu-two](profile-menu-two.jpg) | The profile menu, two profiles |
| [profile-edit](profile-edit.jpg) | Edit profile, on Delete profile |
| [dialog-delete-profile](dialog-delete-profile.jpg) | Dialog: Delete a profile, on Cancel |
| [dialog-profile-switch](dialog-profile-switch.jpg) | Dialog: another profile while a game is suspended |
| [whos-playing](whos-playing.jpg) | Who's playing, after the screen was off |
| [whos-playing-boot](whos-playing-boot.jpg) | Who's playing, at boot |
