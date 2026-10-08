#!/usr/bin/env python3
"""Lays the sim's screenshots out beside the mockups, into
docs/design/compare/: one image per screen.

A screen with a mockup (run.sh design's shots, d-*.png) is a square of
four, light above dark, the mockup at left and the launcher at right. Every
other screen (run.sh screens, in light and dark) is light at left, dark at
right. From the repo root, after those three runs:

  docker run --rm -v "$PWD":/repo m5-sim sh /repo/launcher/sim/run.sh design
  docker run --rm -v "$PWD":/repo m5-sim sh /repo/launcher/sim/run.sh screens
  docker run --rm -e APPEARANCE=dark -v "$PWD":/repo m5-sim sh /repo/launcher/sim/run.sh screens
  docker run --rm -e QT_QPA_PLATFORM=offscreen -v "$PWD":/repo m5-sim python3 /repo/launcher/sim/compare.py

It also writes README.md there, with how much of each mocked-up screen
differs and how its words' weight compares (the design run's
summary.json).

`compare.py pi DIR` lays the Pi's grim shots (spike/bench/pi_shots.py's,
copied into DIR) out light beside dark at half size, in docs/design/pi/.
"""

import json
import os
import sys

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
RESULTS = os.path.join(REPO, "launcher", "results")
MOCKS = os.path.join(REPO, "docs", "design", "shots")
OUT = os.path.join(REPO, "docs", "design", "compare")
W, H = 800, 450  # each shot, scaled down from 1920x1080
LABEL = 30

# (name, design shot, mockup): the design run's d-<shot>-light/dark beside
# G-<mockup>-light/dark.
MOCKED = [("home", "home", "Home"), ("all-games", "all", "AllGames"), ("suspended", "suspended", "Suspended"),
          ("options", "options", "Options"), ("settings", "settings", "Settings"),
          ("pairing", "pairing", "Pairing")]
# (name, the screens run's shot, what it is): light beside dark.
SCREENS = [
    ("home-end", "02-home-end", "Home: the row's end, All games"),
    ("home-gear", "03-home-gear", "Home: the top bar's gear focused, the tile back to its size"),
    ("all-games-end", "05-all-games-end", "All games: scrolled to Add a game"),
    ("options-game", "06-options", "The Options menu on a game that isn't suspended"),
    ("game-info", "07-game-info", "Game info: an installed game with a save"),
    ("game-info-downloading", "09-game-info-downloading", "Game info: downloading"),
    ("game-info-failed", "10-game-info-failed", "Game info: a download that failed"),
    ("game-info-unplayable", "11-game-info-unplayable", "Game info: a game this console can't play"),
    ("game-info-long-name", "12-game-info-long-name", "Game info: a long name, the network and plain http"),
    ("game-info-not-installed", "13-game-info-not-installed", "Game info: not installed, its save kept"),
    ("game-info-network", "14-game-info-network", "Game info: a game that wants the network"),
    ("game-info-blocked", "16-game-info-blocked", "Game info: blocked after failing again and again"),
    ("add", "17-add", "Add a game"),
    ("add-typed", "18-add-typed", "Add a game: an address typed on the pad"),
    ("add-refused", "20-add-refused", "Add a game: an address it refuses"),
    ("settings-display", "21-settings-display", "Settings: Display, on a 4K30 TV"),
    ("settings-display-picker", "28-settings-display-picker", "Settings: the TV mode's picker"),
    ("settings-display-in", "29-settings-display-in", "Settings: in Display, on the TV mode"),
    ("settings-sound", "30-settings-sound", "Settings: Sound"),
    ("settings-controllers", "22-settings-controllers", "Settings: Controllers"),
    ("order", "27-order", "Change player order"),
    ("order-pressed", "27-order-pressed", "Change player order: A on the second pad"),
    ("settings-storage", "31-settings-storage", "Settings: Storage"),
    ("settings-timezone", "31-settings-timezone", "Settings: Time zone"),
    ("settings-about", "32-settings-about", "Settings: About"),
    ("settings-power", "33-settings-power", "Settings: Power"),
    ("pairing-two", "25-paired-two", "Pairing: two pads paired, a third connecting"),
    ("pairing-over-a-suspended-game", "39-pairing-over-a-suspended-game",
     "Pairing: by itself, over a game whose last pad dropped"),
    ("home-suspended", "40-home-suspended", "Home: a game suspended"),
    ("home-pad-lost", "38-home-pad-lost", "Home: a game suspended by a lost pad, and its toast"),
    ("options-suspended", "41-options-suspended", "The Options menu on the suspended game"),
    ("home-closing", "43-home-closing", "Home: Close game chosen, the game saving on its way out"),
    ("dialog-switch", "42-dialog-switch", "Dialog: another game while one is suspended"),
    ("dialog-network", "44-dialog-network", "Dialog: the network question"),
    ("dialog-clear-save", "08-dialog-clear-save", "Dialog: Clear save data"),
    ("dialog-delete", "15-dialog-delete", "Dialog: Delete, on Cancel"),
    ("dialog-bluez-prompt", "26-dialog-bluez-prompt", "Dialog: a BlueZ prompt, over pairing"),
    ("dialog-forget", "27-dialog-forget", "Dialog: Forget a pad"),
    ("dialog-keep-mode", "28-dialog-keep-mode", "Dialog: keep a display mode"),
    ("dialog-restart", "34-dialog-restart", "Dialog: Restart, on Cancel"),
    ("power-menu", "46-power-menu", "The power menu"),
    ("toast", "36-toast-pad-connected", "A toast"),
    ("starting", "45-starting", "The starting screen"),
    # Milestone 016.
    ("starting-b-cancel", "47-starting-b-cancel", "The starting screen: B cancels"),
    ("cancelled-home", "48-cancelled-home", "Home after B on the starting screen"),
    ("game-info-playtime", "49-game-info-playtime", "Game info: Played and Last played"),
    ("settings-screen-off", "50-settings-screen-off", "Settings: Display, on Screen off after"),
    ("screen-off-picker", "51-screen-off-picker", "Settings: Screen off after's choices"),
    ("pad-menu", "27-pad-menu", "Settings: a connected paired pad's Test and Forget"),
    ("padtest", "52-padtest", "Test controller"),
    ("padtest-held", "53-padtest-held", "Test controller: buttons, a stick and a trigger held"),
    ("dim", "54-dim", "Home dimmed"),
    ("awake", "56-awake", "Home after the waking press (it did nothing else)"),
    # Milestone 017.
    ("profile-menu", "57-profile-menu", "The profile menu, one profile"),
    ("profile-add", "58-profile-add", "Add profile"),
    ("profile-add-typed", "59-profile-add-typed", "Add profile: a name typed on the pad, a colour chosen"),
    ("home-new-profile", "60-home-new-profile", "Home as the new profile"),
    ("profile-menu-two", "61-profile-menu-two", "The profile menu, two profiles"),
    ("profile-edit", "62-profile-edit", "Edit profile, on Delete profile"),
    ("dialog-delete-profile", "63-dialog-delete-profile", "Dialog: Delete a profile, on Cancel"),
    ("dialog-profile-switch", "64-dialog-profile-switch", "Dialog: another profile while a game is suspended"),
    ("whos-playing", "65-whos-playing", "Who's playing, after the screen was off"),
    ("whos-playing-boot", "66-whos-playing-boot", "Who's playing, at boot"),
    # Milestone 018.
    ("order-done", "27-order-done", "Change player order: every pad has pressed, Done"),
    ("padtest-holding-b", "53b-padtest-holding-b", "Test controller: B held, the ring filling"),
    ("settings-network", "70-settings-network", "Settings: Network"),
    ("settings-network-in", "71-settings-network-in", "Settings: in Network, on the network in use"),
    ("wifi-password", "72-wifi-password", "A network's password"),
    ("wifi-password-typed", "73-wifi-password-typed", "A network's password: typed on the pad, hidden"),
    ("wifi-joining", "74-wifi-joining", "Joining a network"),
    ("wifi-joined", "75-wifi-joined", "Joined"),
    ("wifi-wrong-password", "76-wifi-wrong-password", "A wrong password: back on the network that was in use"),
    ("network-menu", "77-network-menu", "The network in use: Forget"),
    ("dialog-forget-network", "78-dialog-forget-network", "Dialog: Forget a network, on Cancel"),
    ("dialog-forget-network-in-use", "79-dialog-forget-network-in-use",
     "Dialog: Forget the network in use, asked again"),
    ("settings-network-ethernet", "80-settings-network-ethernet", "Settings: Network, Ethernet plugged in"),
    ("pairing-stale-paired", "88-pairing-stale-paired",
     "Pairing: a bonded pad whose key no longer works, paired fresh"),
    ("setup-1-pairing", "81-setup-1-pairing", "First-time setup, step 1: Connect a controller"),
    ("setup-2-wifi", "82-setup-2-wifi", "First-time setup, step 2: Wi-Fi"),
    ("setup-2-joined", "83-setup-2-joined", "First-time setup, step 2: joined, Next"),
    ("setup-3-profile", "84-setup-3-profile", "First-time setup, step 3: Who's playing"),
    ("setup-4-tv", "85-setup-4-tv", "First-time setup, step 4: Does this look right?"),
    ("setup-4-tv-modes", "86-setup-4-tv-modes", "First-time setup, step 4: the TV mode picker"),
    ("setup-done-home", "87-setup-done-home", "Home, the setup done"),
]


def load(path):
    img = QImage(path)
    if img.isNull():
        return None
    return img.scaled(W, H, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)


def sheet(cells, cols, title=None):
    """cells: [(label, image or None)], laid out cols across, each with its
    label above."""
    rows = (len(cells) + cols - 1) // cols
    top = LABEL if title else 0
    img = QImage(cols * W, top + rows * (H + LABEL), QImage.Format.Format_RGB32)
    img.fill(QColor("#ffffff"))
    p = QPainter(img)
    font = QFont("Figtree", 13)
    font.setWeight(QFont.Weight.DemiBold)
    p.setFont(font)
    p.setPen(QColor("#222222"))
    if title:
        p.drawText(QRect(12, 0, cols * W - 24, LABEL), Qt.AlignmentFlag.AlignVCenter, title)
    for k, (label, cell) in enumerate(cells):
        x, y = (k % cols) * W, top + (k // cols) * (H + LABEL)
        p.drawText(QRect(x + 12, y, W - 24, LABEL), Qt.AlignmentFlag.AlignVCenter, label)
        if cell is None:
            p.fillRect(QRect(x, y + LABEL, W, H), QColor("#dddddd"))
            p.drawText(QRect(x, y + LABEL, W, H), Qt.AlignmentFlag.AlignCenter, "missing")
        else:
            p.drawImage(x, y + LABEL, cell)
    p.end()
    return img


def main():
    QGuiApplication(sys.argv)
    from PySide6.QtGui import QFontDatabase
    for f in sorted(os.listdir(os.path.join(REPO, "launcher", "fonts"))):
        if f.endswith(".ttf"):
            QFontDatabase.addApplicationFont(os.path.join(REPO, "launcher", "fonts", f))
    os.makedirs(OUT, exist_ok=True)
    design = os.path.join(RESULTS, "sim-design")
    light, dark = os.path.join(RESULTS, "sim-screens"), os.path.join(RESULTS, "sim-screens-dark")
    try:
        with open(os.path.join(design, "summary.json")) as f:
            summary = json.load(f)
    except (OSError, ValueError):
        summary = {}
    differs, inks = summary.get("differs", {}), summary.get("ink", {})
    missing, rows = [], []
    for name, shot, mock in MOCKED:
        cells = []
        for look in ("light", "dark"):
            m = load(os.path.join(MOCKS, f"G-{mock}-{look}.png"))
            d = load(os.path.join(design, f"d-{shot}-{look}.png"))
            share = differs.get(f"d-{shot}-{look}")
            cells += [(f"Mockup, {look}", m),
                      (f"Launcher, {look}" + (f" ({share:.2%} differs)" if share is not None else ""), d)]
            if d is None:
                missing.append(f"d-{shot}-{look}")
            rows.append((name, look, share, inks.get(f"d-{shot}-{look}")))
        sheet(cells, 2).save(os.path.join(OUT, name + ".jpg"), "JPG", 85)
    for name, shot, what in SCREENS:
        cells = []
        for look, where in (("light", light), ("dark", dark)):
            img = load(os.path.join(where, shot + ".png"))
            if img is None:
                missing.append(f"{look}/{shot}")
            cells.append((look.capitalize(), img))
        sheet(cells, 2, what).save(os.path.join(OUT, name + ".jpg"), "JPG", 85)
    readme(rows)
    if missing:
        print("missing:", ", ".join(missing))
    print(f"wrote {len(MOCKED) + len(SCREENS)} images to {OUT}")
    return 1 if missing else 0


def readme(rows):
    lines = ["# The launcher beside the mockups", "",
             "Screenshots from the Docker sim (labwc, grim, 1920x1080, shown here at",
             "800x450), made by `launcher/sim/compare.py`. The screens the mockups",
             "draw are the mockup at left and the launcher at right, light above",
             "dark, from `run.sh design` (the mockups' own library and TV). Every",
             "other screen is light at left and dark at right, from `run.sh screens`",
             "(the fake supervisor's demo library). The time and the toasts are",
             "the sim's.", "",
             "| Screen | Mode | Pixels that differ from the mockup | Ink of its words |", "|---|---|---|---|"]
    for name, look, share, ink in rows:
        lines.append(f"| [{name}]({name}.jpg) | {look} | {'' if share is None else f'{share:.2%}'} "
                     f"| {'' if ink is None else f'{ink:.0%}'} |")
    lines += ["", "A pixel differs when a channel is off by more than 40 of 255, every",
              "second pixel each way, the clock left out (`drive.py`'s `differs`).",
              "Milestone 015 changed two of them on purpose, and those parts are left",
              "out too: Settings' Display pane (the TV mode is one row now, its",
              "modes in a picker, with Appearance under it) and the pairing screen's",
              "looking row, as tall as a pad's, which moves Done down.",
              "That can't see a whole weight's change, so the ink of the words on the",
              "ground is weighed too (`drive.py`'s `ink`): 100% is the mockup's.", "",
              "| Image | Screen |", "|---|---|"]
    lines += [f"| [{name}]({name}.jpg) | {what} |" for name, _, what in SCREENS]
    with open(os.path.join(OUT, "README.md"), "w") as f:
        f.write("\n".join(lines) + "\n")


def pi(shots):
    """The Pi's grim shots (spike/bench/pi_shots.py's <screen>-light.png
    and -dark.png, copied from the Pi into shots), light beside dark at
    half size, into docs/design/pi/<screen>.jpg."""
    QGuiApplication(sys.argv)
    out = os.path.join(REPO, "docs", "design", "pi")
    os.makedirs(out, exist_ok=True)
    names = sorted({f[:-len("-light.png")] for f in os.listdir(shots) if f.endswith("-light.png")})
    for name in names:
        light, dark = (QImage(os.path.join(shots, f"{name}-{m}.png")) for m in ("light", "dark"))
        img = QImage(1920, 540, QImage.Format.Format_RGB32)
        img.fill(QColor("#ffffff"))
        p = QPainter(img)
        for k, half in enumerate((light, dark)):
            if not half.isNull():
                p.drawImage(QRect(k * 960, 0, 960, 540), half.scaled(
                    960, 540, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation))
        p.end()
        img.save(os.path.join(out, name + ".jpg"), "JPG", 85)
    print(f"wrote {len(names)} images to {out}")
    return 0


if __name__ == "__main__":
    # compare.py: the sim's runs into docs/design/compare/; compare.py pi
    # DIR: the Pi's grim shots in DIR into docs/design/pi/.
    sys.exit(pi(sys.argv[2]) if sys.argv[1:2] == ["pi"] else main())
