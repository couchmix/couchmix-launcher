"""Profiles (milestone 017), without Qt: the eight colours, an avatar from a
profile, and the Add and Edit profile form's focus.

A profile is a name and one of eight colours; its avatar is a circle in the
colour with the name's first letter. The colours are the covers' first
eight families (covers.py, the mockups' cover()): their grounds and the ink
their titles have on them, the same in light and dark, as covers are. The
supervisor keeps the profiles; the launcher shows them and sends changes.

The form: the name's field, the colour row under it, then the name keyboard
(osk.NAMES). Up and down go field, colours, keyboard rows, and round; left
and right move the caret in the field, along the colours, or along a row of
keys. Edit profile has Delete profile at the colour row's right end.
"""

from . import covers, osk

NAMES = ("Red", "Amber", "Green", "Teal", "Blue", "Indigo", "Purple", "Pink")
COLORS = [{"fill": f["bg"], "ink": f["title"], "name": n} for f, n in zip(covers.FAMILIES, NAMES)]
MAX = 8  # profiles at most (the supervisor's PROFILE_MAX)


def initial(name):
    """The avatar's letter: the name's first letter or digit, as a capital."""
    for ch in str(name or ""):
        if ch.isalnum():
            return ch.upper()
    return "?"


def color(i):
    return COLORS[i] if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(COLORS) else COLORS[0]


def avatar(p):
    """{id, name, initial, fill, ink} for a profile {id, name, color}."""
    c = color(p.get("color"))
    return {"id": p.get("id") or "", "name": p.get("name") or "", "initial": initial(p.get("name")),
            "fill": c["fill"], "ink": c["ink"]}


class Form:
    """Add profile (pid None) or Edit profile: the name on the keyboard and
    a colour. area is "field", "colors" or "keys"; on the colour row, at is
    the focused colour (or len(COLORS), Delete profile, when deletable)."""

    def __init__(self, pid=None, name="", color_=0, deletable=False):
        self.pid = pid
        self.kb = osk.Keyboard(name, names=True)
        self.color = color_ if 0 <= color_ < len(COLORS) else 0
        self.at = self.color
        self.area = "keys"
        self.deletable = deletable
        self.error = None
        self.pending = None  # when add_profile or edit_profile was sent

    def slots(self):
        return len(COLORS) + (1 if self.deletable else 0)

    def on_delete(self):
        return self.area == "colors" and self.deletable and self.at == len(COLORS)

    def focus(self):
        """Where the focus is, for the log: [area, place]."""
        if self.area == "colors":
            return ["colors", self.at]
        if self.area == "field":
            return ["field", self.kb.cursor]
        return ["keys", self.kb.row, self.kb.goal]

    def move(self, dx, dy):
        kb, last = self.kb, len(self.kb.layout) - 1
        if self.area == "colors":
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
        if self.area == "field":
            return "submit"
        if self.area == "colors":
            if self.on_delete():
                return "delete"
            self.color = self.at
            return None
        return self.kb.press()

    def a_does(self):
        """What A does here, for the hints."""
        if self.area == "field" or (self.area == "keys" and self.kb.focused().action == osk.DONE):
            return "Save" if self.pid else "Add"
        if self.area == "colors":
            return "Delete" if self.on_delete() else "Select"
        return "Type"
