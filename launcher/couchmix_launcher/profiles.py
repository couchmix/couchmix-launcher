"""Player avatars, colours and controller navigation for the profile form."""

import secrets
import zlib

from . import covers, osk

NAMES = ("Red", "Amber", "Green", "Teal", "Blue", "Indigo", "Purple", "Pink")
COLORS = [{"fill": f["bg"], "ink": f["title"], "name": n} for f, n in zip(covers.FAMILIES, NAMES)]
MAX = 8  # profiles at most (the supervisor's PROFILE_MAX)


# Persisted indices. Append new artwork at the end.
AVATARS = ("Fox", "Cat", "Dog", "Panda", "Tiger", "Koala", "Frog", "Otter",
           "Owl", "Penguin", "Whale", "Octopus", "Turtle", "Shark", "Butterfly", "Dinosaur",
           "Dragon", "Unicorn", "Ghost", "Robot", "Alien", "Invader", "Wizard", "Genie",
           "Rocket", "Saturn", "Comet", "Satellite", "Joystick", "Dice", "Gem", "Crown")
AVATAR_COLUMNS = 8


def avatar_index(p):
    index = p.get("avatar")
    if type(index) is int and 0 <= index < len(AVATARS):
        return index
    # An older supervisor can still list profiles without an avatar.
    return zlib.crc32(str(p.get("id", "")).encode()) % len(AVATARS)


def random_avatar(profiles):
    used = {avatar_index(p) for p in profiles}
    return secrets.choice([i for i in range(len(AVATARS)) if i not in used] or range(len(AVATARS)))


def color(i):
    return COLORS[i] if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(COLORS) else COLORS[0]


def avatar(p):
    """The player badge shared by the header, profile menu and switcher."""
    c = color(p.get("color"))
    return {"id": p.get("id") or "", "name": p.get("name") or "", "art": AVATARS[avatar_index(p)],
            "fill": c["fill"]}


class Form:
    """Add or edit a profile. The colour row also opens the avatar grid
    and, for deletable profiles, the deletion prompt."""

    def __init__(self, pid=None, name="", color_=0, deletable=False, avatar=None):
        self.avatar = random_avatar([]) if avatar is None else avatar
        self.avatar_cursor = self.avatar
        self.picked_avatar = False
        self.pid = pid
        self.kb = osk.Keyboard(name, names=True)
        self.color = color_ if 0 <= color_ < len(COLORS) else 0
        self.at = self.color
        self.area = "keys"
        self.deletable = deletable
        self.error = None
        self.pending = None  # when add_profile or edit_profile was sent
        self.setup = False  # the first-time setup's Who's playing (milestone 018): no Delete, Next

    def slots(self):
        return len(COLORS) + 1 + int(self.deletable)

    def on_delete(self):
        return self.area == "colors" and self.deletable and self.at == len(COLORS) + 1

    def focus(self):
        """Where the focus is, for the log: [area, place]."""
        if self.area == "avatars":
            return ["avatars", self.avatar_cursor]
        if self.area == "colors":
            return ["colors", self.at]
        if self.area == "field":
            return ["field", self.kb.cursor]
        return ["keys", self.kb.row, self.kb.goal]

    def move(self, dx, dy):
        kb, last = self.kb, len(self.kb.layout) - 1
        if self.area == "avatars":
            row, col = divmod(self.avatar_cursor, AVATAR_COLUMNS)
            row = max(0, min((len(AVATARS) - 1) // AVATAR_COLUMNS, row + dy))
            col = max(0, min(AVATAR_COLUMNS - 1, col + dx))
            self.avatar_cursor = min(len(AVATARS) - 1, row * AVATAR_COLUMNS + col)
        elif self.area == "colors":
            if dx:
                self.at = max(0, min(self.slots() - 1, self.at + dx))
            elif dy < 0:
                self.area = "field"
                kb.focus_field()
            else:
                self.area, kb.row = "keys", 0
        elif self.area == "field":
            if dx:
                kb.move(dx, 0)
            elif dy > 0:
                self.area = "colors"
            else:
                self.area, kb.row = "keys", last
        elif dy < 0 and kb.row == 0:
            self.area = "colors"
        elif dy > 0 and kb.row == last:
            self.area = "field"
            kb.focus_field()
        else:
            kb.move(dx, dy)

    def press(self):
        """A: "submit" (the field, or Done), "delete" (Delete profile), or
        None (a key typed, a colour chosen)."""
        if self.area == "avatars":
            self.avatar = self.avatar_cursor
            self.picked_avatar = True
            self.area = "colors"
            return None
        if self.area == "field":
            return "submit"
        if self.area == "colors":
            if self.on_delete():
                return "delete"
            if self.at == len(COLORS):
                self.avatar_cursor = self.avatar
                self.area = "avatars"
                return None
            self.color = self.at
            return None
        return self.kb.press()

    def a_does(self):
        """What A does here, for the hints."""
        if self.area == "field" or (self.area == "keys" and self.kb.focused().action == osk.DONE):
            return "Save" if self.pid else "Add"
        if self.area == "colors":
            # Not "Delete": X Delete is a letter's, in the same hints (milestone 018).
            return "Delete profile" if self.on_delete() else "Select"
        return "Type"


def plan(name, color=None, start=0):
    """The pad's presses ("confirm" is A) that type name on a fresh Add
    profile form opened on colour start, then choose colour color: for
    the sim, the bench and the Pi's screenshots, worked out on the form's
    own logic."""
    f, out = Form(None, "", start), []
    for ch in name:
        target = next(k for row in osk.NAMES for k in row
                      if (k.action == osk.SPACE and ch == " ") or (not k.action and k.label == ch.lower()))
        if ch.isalpha() and ch.isupper() != f.kb.shift:
            out.append("y")
            f.kb.toggle_shift()
        r = next(i for i, row in enumerate(osk.NAMES) if target in row)
        while not (f.area == "keys" and f.kb.focused() is target):
            if f.area != "keys" or f.kb.row < r:
                a = "down"
            elif f.kb.row > r:
                a = "up"
            else:
                a = "right" if f.kb.focused().col < target.col else "left"
            out.append(a)
            f.move(*osk.MOVES[a])
        out.append("confirm")
        f.press()
    if f.kb.text != name:
        raise ValueError(f"{name!r} can't be typed on the name keyboard")
    if color is not None:
        while f.area != "colors":
            out.append("up")
            f.move(0, -1)
        while f.at != color:
            a = "right" if f.at < color else "left"
            out.append(a)
            f.move(*osk.MOVES[a])
        out.append("confirm")
    return out
