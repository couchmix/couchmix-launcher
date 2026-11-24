"""Player avatars and controller navigation for the profile form."""

import secrets
import zlib

from . import osk

GRID_COLUMNS = 4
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


def avatar(p):
    """The player badge shared by the header, profile menu and switcher."""
    return {"id": p.get("id") or "", "name": p.get("name") or "", "art": AVATARS[avatar_index(p)]}


class Form:
    """Edit a name and avatar using the controller."""

    def __init__(self, pid=None, name="", *, deletable=False, avatar=None):
        self.avatar = random_avatar([]) if avatar is None else avatar
        self.avatar_cursor = self.avatar
        self.picked_avatar = False
        self.pid = pid
        self.kb = osk.Keyboard(name, names=True)
        self.area = "keys"
        self.deletable = deletable
        self.error = None
        self.pending = None  # when add_profile or edit_profile was sent
        self.setup = False  # the first-time setup's Who's playing (milestone 018): no Delete, Next

    def focus(self):
        """Where the focus is, for the log: [area, place]."""
        if self.area == "avatars":
            return ["avatars", self.avatar_cursor]
        if self.area in ("avatar", "delete"):
            return [self.area]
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
        elif self.area in ("avatar", "delete"):
            if dx:
                self.area = "delete" if dx > 0 and self.deletable else "avatar"
            elif dy < 0:
                self.area = "field"
                kb.focus_field()
            else:
                self.area, kb.row = "keys", 0
        elif self.area == "field":
            if dx:
                kb.move(dx, 0)
            elif dy > 0:
                self.area = "avatar"
            else:
                self.area, kb.row = "keys", last
        elif dy < 0 and kb.row == 0:
            self.area = "avatar"
        elif dy > 0 and kb.row == last:
            self.area = "field"
            kb.focus_field()
        else:
            kb.move(dx, dy)

    def press(self):
        """A: "submit" (the field, or Done), "delete" (Delete profile), or
        None (a key typed, an avatar chosen)."""
        if self.area == "avatars":
            self.avatar = self.avatar_cursor
            self.picked_avatar = True
            self.area = "avatar"
            return None
        if self.area == "field":
            return "submit"
        if self.area == "delete":
            return "delete"
        if self.area == "avatar":
            self.avatar_cursor = self.avatar
            self.area = "avatars"
            return None
        return self.kb.press()

    def a_does(self):
        """What A does here, for the hints."""
        if self.area == "field" or (self.area == "keys" and self.kb.focused().action == osk.DONE):
            return "Save" if self.pid else "Add"
        if self.area in ("avatar", "delete"):
            # Not "Delete": X Delete is a letter's, in the same hints (milestone 018).
            return "Delete profile" if self.area == "delete" else "Select"
        return "Type"


def plan(name):
    """Controller presses to type a name on a fresh Add profile form."""
    f, out = Form(), []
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
    return out
