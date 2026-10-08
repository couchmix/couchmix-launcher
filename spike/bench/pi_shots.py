#!/usr/bin/env python3
"""Milestones 014 to 016 on the Pi, without hands: grim screenshots of
every screen a uinput pad can reach, in light and then dark, and back to
light. On the Pi, as the console user (it needs the bench's uinput access):

  systemd-run --user --unit=shots --collect --wait -E WAYLAND_DISPLAY=wayland-0 \
    python3 ~/couchmix-spike/bench/pi_shots.py shots [--out DIR]

Home, home with the top bar's gear focused, All games, Options on a game,
Game info, the Delete dialog, Settings' sections, Display's TV mode and its
picker, the Restart confirm, the pairing screen (briefly: it scans for
real), Change player order, the power menu (a uinput power button), and
the probe suspended: home over it, its Options, and the switch question.
Milestone 016's: Display's Screen off after and its choices, the test
screen (bare, and with buttons, a trigger and the sticks held), the
starting screen with B Cancel (cancelled), and home dimmed.
Milestone 017's: the profile menu, Add profile (a test profile typed on
the pad), Edit profile on Delete profile and its question, the question
before a switch with a game suspended, and Who's playing (the launcher
restarted as at boot); the test profile is deleted after each round.
Milestone 018's: Settings > Network as the Pi has it (its scan is real;
no network row is ever pressed: nothing is joined or forgotten), and the
test screen with B held, the ring filling (it leaves at 2 s).
Milestone 020's: Settings > Time zone, between Storage and About (no A
on it: the zone isn't touched).
Nothing else is answered yes: every other dialog is cancelled, and no
order is pressed. Writes DIR/<screen>-<mode>.png and DIR/shots.json.
"""

import argparse
import json
import os
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import couchmix_bench as bench  # noqa: E402

# The launcher's profiles module (its form's keys), deployed beside the
# spike on the Pi, and beside it in the repo.
for _d in (os.path.join(HOME, "couchmix-launcher"),
           os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "launcher")):
    if os.path.isdir(os.path.join(_d, "couchmix_launcher")):
        sys.path.insert(0, _d)
        break
from couchmix_launcher import profiles as prof  # noqa: E402

RT = os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
os.environ.setdefault("WAYLAND_DISPLAY", "wayland-0")
RESULTS = os.path.join(HOME, "couchmix", "results")
LOG = os.path.join(RESULTS, "launcher.jsonl")


def look_saved():
    try:
        with open(os.path.join(HOME, "couchmix", "launcher-state.json")) as f:
            return json.load(f).get("appearance")
    except (OSError, ValueError):
        return None


def say(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


class Shots:
    def __init__(self, out):
        self.out = out
        os.makedirs(out, exist_ok=True)
        self.sup = bench.Sup(os.path.join(RT, "couchmix.sock"))
        self.pad = bench.Pad("couchmix-m14/pad0", settle=2.0)
        self.res = {"shots": {}, "notes": []}
        # Records are read from where the log ends now: after a reboot the
        # file still holds the last boot's records, whose clock was ahead.
        try:
            st = os.stat(LOG)
            self.log_at = (st.st_size, st.st_ino)
        except OSError:
            self.log_at = (0, None)

    def tap(self, name, gap=0.35):
        t = self.pad.tap(name)
        time.sleep(gap)
        return t

    def recs(self, since):
        start, inode = self.log_at
        return bench.read_jsonl(LOG, since, start=start, inode=inode)

    def wait(self, kind, since, timeout=3.0, **match):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for e in self.recs(since):
                if e["kind"] == kind and all(e.get(k) == v for k, v in match.items()):
                    return e
            time.sleep(0.05)
        return None

    def screen(self):
        last = None
        for e in bench.read_jsonl(LOG, time.monotonic() - 3600):
            if e["kind"] == "screen":
                last = e["screen"]
        return last

    def grim(self, name, settle=0.8):
        time.sleep(settle)
        path = os.path.join(self.out, name + ".png")
        r = subprocess.run(["grim", path], capture_output=True, text=True)
        self.res["shots"][name] = path if r.returncode == 0 else f"grim failed: {r.stderr.strip()}"
        say("shot", name)

    def note(self, text):
        self.res["notes"].append(text)
        say("NOTE", text)

    def home(self):
        """Back to home's row, its first tile: B out of whatever is open,
        down off the top bar, left to the start."""
        for _ in range(4):
            if self.screen() == "home":
                break
            self.tap("b", 0.45)
        self.tap("down", 0.25)
        for _ in range(13):
            self.tap("left", 0.1)
        time.sleep(0.4)

    def ensure_idle(self):
        st = self.sup.call("status")
        if st.get("state") != "idle":
            m = self.sup.mark()
            self.sup.call("quit")
            if not self.sup.wait_state("idle", m, 15):
                m = self.sup.mark()
                self.sup.call("force_quit")
                self.sup.wait_state("idle", m, 10)

    def first_game(self):
        """The row's first tile when nothing is suspended: the most recently
        played library game (dev carts come after the games)."""
        games = self.sup.call("library").get("games") or []
        games.sort(key=lambda g: (-(g.get("last_played") or 0), -(g.get("added") or 0)))
        return games[0] if games else None

    def settings(self):
        """Settings, from the gear: up is the bar's button focused last."""
        t = self.tap("up", 0.3)
        e = self.wait("focus_moved", t, 1.0, screen="home")
        if e and e.get("to") == "avatar":
            self.tap("right", 0.3)
        t = self.tap("a", 0.5)
        return self.wait("screen", t, 2.0, screen="settings")

    def appearance(self, mode):
        """Settings, Display, in among its rows, down to the last (Screen
        off after, milestone 016), up one for Dark, two for Light; A; and
        home again."""
        if not self.settings():
            self.note(f"Settings didn't open for {mode}")
            return False
        self.tap("a", 0.4)
        for _ in range(60):
            self.tap("down", 0.06)
        self.tap("up", 0.2)
        if mode == "light":
            self.tap("up", 0.2)
        t = self.tap("a", 0.6)
        ok = self.wait("appearance", t, 2.0, appearance=mode)
        if not ok and look_saved() != mode:
            self.note(f"appearance {mode} not set")
        self.tap("b", 0.3)
        self.tap("b", 0.4)
        self.tap("down", 0.3)
        return True

    def round(self, mode):
        say("== round", mode)
        self.ensure_idle()
        self.home()
        self.grim(f"home-{mode}")
        # Up to the top bar: the gear has the focus, and the tile goes back
        # to its size (milestone 015).
        t = self.tap("up", 0.3)
        e = self.wait("focus_moved", t, 1.0, screen="home")
        if e and e.get("to") == "avatar":
            self.tap("right", 0.3)
        self.grim(f"home-gear-{mode}")
        self.tap("down", 0.4)
        # All games, home's last tile.
        for _ in range(14):
            self.tap("right", 0.1)
        t = self.tap("a", 0.5)
        if self.wait("screen", t, 2.0, screen="all"):
            self.grim(f"all-games-{mode}")
        else:
            self.note("All games didn't open")
        self.home()
        game = self.first_game()
        if game:
            name = game.get("name")
            t = self.tap("start", 0.4)
            if self.wait("options_open", t, 2.0):
                self.grim(f"options-{mode}")
                t = self.tap("a", 0.6)  # Game info, first on a game that isn't suspended
                if self.wait("game_open", t, 2.0):
                    self.grim(f"game-info-{mode}")
                self.home()
            if game.get("state") == "installed":
                self.tap("start", 0.4)
                self.tap("down", 0.3)  # Delete, after Game info
                t = self.tap("a", 0.5)
                if self.wait("confirm_open", t, 2.0, cmd="remove"):
                    self.grim(f"dialog-delete-{mode}")
                self.tap("b", 0.4)  # Cancel (the focus is on it too)
            self.res.setdefault("first_game", name)
        else:
            self.note("no library game: no Options, Game info or Delete shots")
        self.home()
        # Settings, its sections, and Restart's confirm (cancelled).
        if self.settings():
            self.grim(f"settings-display-{mode}")
            self.tap("a", 0.4)  # in among Display's rows: the TV mode, focused
            self.grim(f"settings-display-in-{mode}")
            t = self.tap("a", 0.5)  # its picker, on the mode in use
            if self.wait("picker_open", t, 2.0):
                self.grim(f"settings-display-picker-{mode}")
            else:
                self.note("the TV mode's picker didn't open")
            self.tap("b", 0.4)  # back to Display, nothing chosen
            # Screen off after (milestone 016): its row, and its choices.
            for _ in range(3):
                self.tap("down", 0.2)
            self.grim(f"settings-display-screen-off-{mode}")
            t = self.tap("a", 0.5)
            if self.wait("picker_open", t, 2.0, list="screen_off"):
                self.grim(f"settings-screen-off-picker-{mode}")
            else:
                self.note("Screen off after's choices didn't open")
            self.tap("b", 0.4)  # nothing chosen
            self.tap("b", 0.4)
            for sec in ("sound", "controllers", "network", "storage", "timezone", "about", "power"):
                self.tap("down", 0.5)
                if sec == "network":
                    # The real network and a scan's list (milestone 018).
                    # Right goes in among the rows; no A on any of them.
                    self.grim(f"settings-network-{mode}", 4.0)
                    self.tap("right", 0.6)
                    self.grim(f"settings-network-in-{mode}", 0.6)
                    self.tap("left", 0.5)
                    continue
                self.grim(f"settings-{sec}-{mode}", 0.6)
            self.tap("a", 0.3)  # in, on Restart
            t = self.tap("a", 0.5)
            if self.wait("power_ask", t, 2.0, action="reboot"):
                self.grim(f"dialog-restart-{mode}")
            else:
                self.note("the Restart dialog didn't open")
            self.tap("b", 0.4)  # Cancel: the focus is on it, and B cancels
            # The pairing screen, from Controllers' Pair a controller: a
            # few seconds of real scanning, then Done.
            self.tap("b", 0.3)
            for _ in range(5):
                self.tap("up", 0.2)  # Controllers, from Power (Network, Storage, Time zone and About between)
            self.tap("a", 0.3)  # in, on Pair a controller
            t = self.tap("a", 0.2)
            if self.wait("pair_open", t, 3.0, why="menu"):
                self.grim(f"pairing-{mode}", 2.0)
            self.tap("b", 0.5)  # Done
            if not self.wait("pair_close", t, 3.0):
                self.note("pairing screen didn't close")
            # Change player order, under Pair a controller: B before any A.
            self.tap("down", 0.3)
            t = self.tap("a", 0.5)
            if self.wait("order_open", t, 2.0):
                self.grim(f"order-{mode}")
                self.tap("b", 0.5)
            else:
                self.note("Change player order didn't open")
            # The test screen (milestone 016): the shots' pad, by cable,
            # next under Change player order; A opens its test. Some of it
            # held for the second shot.
            self.tap("down", 0.3)
            t = self.tap("a", 0.5)
            if self.wait("test_open", t, 2.0, key=self.pad.key):
                self.grim(f"padtest-{mode}")
                for b in ("x", "lb", "lt", "lstick_left", "rstick_up", "up"):
                    self.pad.down(b)
                self.grim(f"padtest-held-{mode}")
                for b in ("x", "lb", "lt", "lstick_left", "rstick_up", "up"):
                    self.pad.up(b)
                # Its own B leaves only held 2 s (milestone 018).
                t = time.monotonic()
                self.pad.down("b")
                self.grim(f"padtest-holding-b-{mode}", 1.0)
                if not self.wait("test_close", t, 3.0, why="held"):
                    self.note("holding B didn't leave the test screen")
                self.pad.up("b")
                time.sleep(0.4)
            else:
                self.note("the test screen didn't open on the shots' pad")
            self.home()
        # The power menu, from a uinput power button, cancelled.
        from evdev import UInput, ecodes as e
        power = UInput({e.EV_KEY: [e.KEY_POWER]}, name="Couchmix Test Power Button")
        try:
            time.sleep(4.0)  # the launcher looks for power buttons every few seconds
            t = time.monotonic()
            power.write(e.EV_KEY, e.KEY_POWER, 1)
            power.syn()
            power.write(e.EV_KEY, e.KEY_POWER, 0)
            power.syn()
            if self.wait("power_menu", t, 3.0):
                self.grim(f"power-menu-{mode}")
            else:
                self.note("power menu didn't open")
            self.tap("b", 0.5)  # Cancel
        finally:
            power.close()
        # The probe, suspended: home over it, its Options, and the switch
        # question (cancelled), then Close game.
        m = self.sup.mark()
        r = self.sup.call("launch", cart="probe.wasc")
        if r.get("ok") and self.sup.wait_state("running", m, 20):
            time.sleep(2.0)
            m = self.sup.mark()
            t = self.tap("home", 0.2)
            if self.sup.wait_state("paused", m, 3) and self.wait("painted", t, 3.0, state="paused"):
                self.grim(f"suspended-{mode}")
                t = self.tap("start", 0.4)
                if self.wait("options_open", t, 2.0):
                    self.grim(f"options-suspended-{mode}")
                self.tap("b", 0.4)
                nxt = self.first_game()
                if nxt and nxt.get("state") == "installed":
                    self.tap("right", 0.4)
                    t = self.tap("a", 0.5)
                    if self.wait("confirm_open", t, 2.0, cmd="switch"):
                        self.grim(f"dialog-switch-{mode}")
                    self.tap("b", 0.4)
                    self.tap("left", 0.4)
                t = self.tap("start", 0.4)
                m = self.sup.mark()
                self.tap("a", 0.2)  # Close game
                if not self.sup.wait_state("idle", m, 15):
                    self.note("Close game didn't quit the probe")
            else:
                self.note("Home didn't suspend the probe")
        else:
            self.note(f"probe didn't start: {r}")
        self.ensure_idle()
        self.home()
        self.living_room(mode)
        self.ensure_idle()
        self.home()
        self.profiles(mode)

    def to_avatar(self):
        """Up to the top bar, and left to the avatar if the gear has it."""
        t = self.tap("up", 0.3)
        e = self.wait("focus_moved", t, 1.0, screen="home")
        if e and e.get("to") == "gear":
            self.tap("left", 0.3)

    def profile_menu(self):
        self.to_avatar()
        t = self.tap("a", 0.5)
        return self.wait("profile_menu_open", t, 2.0)

    def profiles(self, mode):
        """Milestone 017: the profile menu, Add profile (a test profile,
        "Shots", typed on the pad, in Blue), the menu with two, Edit
        profile on Delete profile and its question (cancelled), the question
        before a switch with the probe suspended (cancelled), Who's playing
        (the launcher restarted with its boot mark gone), and the test
        profile deleted from Edit profile after, so only the first is
        left."""
        said = self.sup.call("profiles")
        first = (said.get("profiles") or [{}])[0].get("id")
        if not said.get("ok") or len(said.get("profiles") or []) != 1:
            self.note(f"profiles: expected one to start from: {said}")
            return
        if not self.profile_menu():
            self.note("the avatar didn't open the profile menu")
            return
        self.grim(f"profile-menu-{mode}")
        self.tap("down", 0.3)
        t = self.tap("a", 0.5)  # Add profile
        if not self.wait("profile_form_open", t, 2.0, id=None):
            self.note("Add profile didn't open")
            self.home()
            return
        self.grim(f"profile-add-{mode}")
        used = {p.get("color") for p in said["profiles"]}
        start = next(i for i in range(len(prof.COLORS)) if i not in used)
        for a in prof.plan("Shots", color=4, start=start):
            self.tap({"confirm": "a"}.get(a, a), 0.12)
        self.grim(f"profile-add-typed-{mode}")
        t = self.tap("start", 0.5)
        mine = self.wait("profile", t, 3.0, ours=True)
        if not mine:
            self.note("the new profile didn't come in")
            self.home()
            return
        shots = mine["id"]
        try:
            self.home()
            if self.profile_menu():
                self.grim(f"profile-menu-two-{mode}")
                self.tap("down", 0.2)
                self.tap("down", 0.2)
                t = self.tap("a", 0.5)  # Edit profile
                if self.wait("profile_form_open", t, 2.0, id=shots):
                    self.tap("up", 0.2)
                    for _ in range(9):
                        self.tap("right", 0.08)
                    self.grim(f"profile-edit-{mode}")
                    t = self.tap("a", 0.5)
                    if self.wait("confirm_open", t, 2.0, cmd="delete_profile"):
                        self.grim(f"dialog-delete-profile-{mode}")
                    self.tap("b", 0.4)  # Cancel
                    self.tap("b", 0.4)
            self.home()
            # The probe, as Shots, suspended: Player 1 asks first.
            m = self.sup.mark()
            r = self.sup.call("launch", cart="probe.wasc")
            if r.get("ok") and self.sup.wait_state("running", m, 20):
                time.sleep(1.5)
                m = self.sup.mark()
                t = self.tap("home", 0.2)
                if self.sup.wait_state("paused", m, 3) and self.wait("painted", t, 3.0, state="paused"):
                    time.sleep(0.5)
                    if self.profile_menu():
                        self.tap("up", 0.3)
                        t = self.tap("a", 0.5)
                        if self.wait("confirm_open", t, 2.0, cmd="profile_switch"):
                            self.grim(f"dialog-profile-switch-{mode}")
                        self.tap("b", 0.4)
                    self.home()
            self.ensure_idle()
            # Who's playing: the launcher again, as at boot.
            mark = os.path.join(RT, "couchmix-whos-playing")
            if os.path.exists(mark):
                os.remove(mark)
            t = time.monotonic()
            subprocess.run(["systemctl", "--user", "restart", "couchmix-launcher"], capture_output=True)
            if self.wait("whos_open", t, 20.0, why="boot"):
                self.wait("first_content", t, 10.0)
                self.grim(f"whos-playing-{mode}", 1.5)
                t = self.tap("a", 0.6)  # Shots, the one playing last: one A carries on
                if not self.wait("screen", t, 2.0, screen="home"):
                    self.note("A on Who's playing didn't go home")
            else:
                self.note("no Who's playing after the launcher started again")
            # Shots deleted from Edit profile.
            self.home()
            if self.profile_menu():
                self.tap("down", 0.2)
                self.tap("down", 0.2)
                t = self.tap("a", 0.5)
                if self.wait("profile_form_open", t, 2.0, id=shots):
                    self.tap("up", 0.2)
                    for _ in range(9):
                        self.tap("right", 0.08)
                    self.tap("a", 0.5)
                    self.tap("left", 0.3)
                    t = self.tap("a", 0.8)  # Delete
                    self.wait("delete_profile_press", t, 2.0)
        finally:
            self.ensure_idle()
            left = self.sup.call("profiles")
            if shots in [p.get("id") for p in left.get("profiles") or []]:
                self.note("Shots wasn't deleted from the screens: deleted through the supervisor")
                if left.get("active") == shots:
                    self.sup.call("set_profile", id=first)
                self.sup.call("delete_profile", id=shots)
            self.home()

    def living_room(self, mode):
        """Milestone 016: the starting screen with B Cancel (the bench's
        slow cart, cancelled with B), and home dimmed (a tool's short
        timer through couchmix-system, put back after)."""
        path = os.path.join(HOME, "couchmix", "carts", "zz-slow-shots.wasc")
        with open(path, "wb") as f:
            f.write(bench.slow_cart(2_000_000_000))
        try:
            m = self.sup.mark()
            t = time.monotonic()
            self.sup.call("launch", cart="zz-slow-shots.wasc")
            if self.wait("launch_shown", t, 6.0):
                self.grim(f"starting-{mode}", 0.5)
                self.tap("b", 0.2)
                if not self.sup.wait_state("idle", m, 10):
                    self.note("B didn't cancel the slow start")
            else:
                self.note("no starting screen for the slow cart")
        finally:
            os.remove(path)
            self.sup.call("reset_failures", cart="zz-slow-shots.wasc")
        self.ensure_idle()
        self.home()
        system = bench.Sup(os.path.join(RT, "couchmix-system.sock"))
        before = (system.call("status").get("display") or {}).get("screen") or {}
        try:
            t = self.tap("left", 0.2)  # the timer counts from a press
            r = system.call("set_screen_off", seconds=60, dim_seconds=5)  # 5 s is the least it takes
            if not r.get("ok"):
                self.note(f"set_screen_off: {r}")
            if self.wait("frozen", t, 9.0, why="sleep"):
                self.grim(f"dim-{mode}", 0.3)
            else:
                self.note("home didn't dim")
            t = self.tap("select", 0.6)  # wakes it, and does nothing else
            if not self.wait("screen_wake", t, 2.0):
                self.note("select didn't wake it")
        finally:
            system.call("set_screen_off", seconds=before.get("off_s", 900), dim_seconds=before.get("dim_s"))

    def run(self):
        self.ensure_idle()
        time.sleep(3)  # the pad's toast
        self.home()
        self.res["appearance_before"] = look_saved()
        if look_saved() not in (None, "light"):
            self.appearance("light")
        self.round("light")
        self.appearance("dark")
        self.round("dark")
        self.appearance("light")
        self.home()
        with open(os.path.join(self.out, "shots.json"), "w") as f:
            json.dump(self.res, f, indent=1)
        say("done", json.dumps(self.res["notes"]))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("what", choices=["shots"])
    p.add_argument("--out", default=os.path.join(RESULTS, "m14-shots"))
    a = p.parse_args()
    s = Shots(a.out)
    try:
        s.run()
    finally:
        s.pad.close()


if __name__ == "__main__":
    main()
