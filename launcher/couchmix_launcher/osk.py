"""On-screen keyboard for typing a cartridge's URL with a controller.

Pure logic, no Qt, so it can be tested anywhere: qml/AddGame.qml draws the
grid and the launcher feeds it presses. The field starts as "https://" and
the grid has what URLs are made of, plus shortcut keys for the long parts of
GitHub release URLs. A real keyboard types straight into the field: typed
text and paste both go through type_text().

Focus is a row and a goal column. Row FIELD is the text field itself, above
the grid: there, left and right move the caret and A submits. Wide keys span
several columns, and moving up or down keeps the goal column, the way a text
editor keeps the column across short lines. Both directions wrap.

Controller mapping (the launcher's): A presses the focused key, Y toggles
shift, X deletes, LB/RB move the caret, Start submits, B cancels.

NAMES is a second layout, for a profile's name (milestone 017): letters,
digits, a space and a little punctuation, no prefill, at most NAME_MAX
characters, and a capital at the start of each word unless Shift says
otherwise.

PASSWORD is a third, for a Wi-Fi password (milestone 018): every printable
ASCII character, as a US keyboard has them, Shift giving each key's other
one (1 and !, [ and {), and a space; at most PASSWORD_MAX. What's typed is
hidden until Show.

CODE is a fourth, for a sign-in code (Settings > AI Accounts > Google
Antigravity: the code the Antigravity page shows after Google's sign-in, or
the address that page ended on): what a URL is made of, Shift for capitals,
no prefill, at most CODE_MAX characters, and Done says "Sign in".
"""

import re

PREFILL = "https://"
MAX_LEN = 2048
COLS = 12
FIELD = -1

SHIFT, DELETE, CLEAR, DONE, SPACE, SHOW = "shift", "delete", "clear", "done", "space", "show"
SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")


class Key:
    def __init__(self, label, span=1, action=None, shifted=None):
        self.label = label
        self.span = span
        self.action = action  # None: the key types its label
        self.shifted = shifted  # what it types with Shift, if not its capital
        self.col = 0  # first column, set below

    def text(self, shift):
        """What pressing it types."""
        if self.action:
            return ""
        if shift and self.shifted:
            return self.shifted
        return self.label.upper() if shift and len(self.label) == 1 else self.label

    def caption(self, shift):
        return self.label if self.action else self.text(shift)

    def __repr__(self):
        return f"Key({self.label!r})"


def _chars(s):
    return [Key(c) for c in s]


# a-z, 0-9 and - _ . ~ / : ? = & % # + @, QWERTY like every console's.
LAYOUT = [
    _chars("1234567890-_"),
    _chars("qwertyuiop/:"),
    _chars("asdfghjkl.~?"),
    _chars("zxcvbnm=&%#+"),
    [Key("github.com/", 3), Key("/releases/download/", 3), Key("/raw/", 2),
     Key(".cmx", 2), Key(".com"), Key(".io")],
    [Key("@"), Key("Shift", 3, SHIFT), Key("Delete", 3, DELETE), Key("Clear", 2, CLEAR),
     Key("Add game", 3, DONE)],
]

# A profile's name: QWERTY too, with Space where the URL keys were.
NAME_MAX = 16
NAMES = [
    _chars("1234567890-'"),
    _chars("qwertyuiop.!"),
    _chars("asdfghjkl?&,"),
    _chars("zxcvbnm") + [Key("Space", 5, SPACE)],
    [Key("Shift", 3, SHIFT), Key("Delete", 3, DELETE), Key("Clear", 2, CLEAR), Key("Done", 4, DONE)],
]

# A Wi-Fi password: a US keyboard's keys, each with its shifted character.
PASSWORD_MAX = 64  # a WPA passphrase is 8 to 63 characters; 64 is the key in hex


def _shifted(s, t):
    return [Key(c, shifted=u) for c, u in zip(s, t)]


PASSWORD = [
    _shifted("1234567890-=", "!@#$%^&*()_+"),
    _shifted("qwertyuiop[]", "QWERTYUIOP{}"),
    _shifted("asdfghjkl;'\\", "ASDFGHJKL:\"|"),
    _shifted("zxcvbnm,./`", "ZXCVBNM<>?~") + [Key("Clear", 1, CLEAR)],
    [Key("Shift", 2, SHIFT), Key("Show", 2, SHOW), Key("Space", 4, SPACE), Key("Delete", 2, DELETE),
     Key("Join", 2, DONE)],
]

# A sign-in code: the URL's characters without its shortcuts, so a long
# OAuth code (or the address the page ended on) can be typed.
CODE_MAX = 2048
CODE = [
    _chars("1234567890-_"),
    _chars("qwertyuiop/:"),
    _chars("asdfghjkl.~?"),
    _chars("zxcvbnm=&%#+"),
    [Key("@"), Key("Shift", 3, SHIFT), Key("Delete", 3, DELETE), Key("Clear", 2, CLEAR),
     Key("Sign in", 3, DONE)],
]

for _row in LAYOUT + NAMES + PASSWORD + CODE:
    _c = 0
    for _k in _row:
        _k.col = _c
        _c += _k.span
    assert _c == COLS, f"row {_row} spans {_c} columns"


def key_at(row, col, layout=LAYOUT):
    for k in layout[row]:
        if k.col <= col < k.col + k.span:
            return k
    return layout[row][-1]


def clean(s, spaces=False):
    """What a real keyboard or a paste may put in a URL: no whitespace or
    control characters (a URL wrapped over two lines pastes whole). In a
    name, whitespace is one space."""
    if spaces:
        return "".join(" " if ch.isspace() else ch for ch in s if ch.isprintable() or ch.isspace())
    return "".join(ch for ch in s if not ch.isspace() and ch.isprintable())


class Keyboard:
    def __init__(self, text=PREFILL, names=False, password=False, code=False):
        # names: a profile's name (NAMES); password: a Wi-Fi password
        # (PASSWORD), hidden until shown; code: a sign-in code (CODE); else
        # a URL (LAYOUT).
        self.names = names
        self.password = password
        self.code = code
        self.layout = NAMES if names else PASSWORD if password else CODE if code else LAYOUT
        self.prefill = "" if names or password or code else PREFILL
        self.max_len = NAME_MAX if names else PASSWORD_MAX if password else CODE_MAX if code else MAX_LEN
        self.hidden = password  # a password shows as dots until Show
        self.text = text[:self.max_len]
        self.cursor = len(self.text)
        self.shift = False
        self.row = 0
        self.goal = 0
        # For "how long does typing a URL take": controller inputs, and
        # characters that came from a real keyboard or a paste.
        self.inputs = 0
        self.typed = 0
        self.pasted = 0
        self._auto_cap()

    # ── focus ──
    def focused(self):
        """The focused key, or None when the field has focus."""
        return None if self.row == FIELD else key_at(self.row, self.goal, self.layout)

    def move(self, dx, dy):
        self.inputs += 1
        if dy:
            rows = len(self.layout) + 1  # the field, then the grid
            self.row = (self.row + 1 + dy) % rows - 1
        elif self.row == FIELD:
            self.cursor = max(0, min(len(self.text), self.cursor + dx))
            self._auto_cap()
        else:
            row = self.layout[self.row]
            k = row[(row.index(self.focused()) + dx) % len(row)]
            self.goal = k.col + k.span // 2

    def focus_field(self):
        self.row = FIELD

    # ── editing ──
    def press(self):
        """A. Returns "submit" when the player is done."""
        self.inputs += 1
        k = self.focused()
        if k is None or k.action == DONE:
            return "submit"
        if k.action == SHIFT:
            self.shift = not self.shift
        elif k.action == SHOW:
            self.hidden = not self.hidden
        elif k.action == DELETE:
            self._backspace()
        elif k.action == CLEAR:
            self.clear()
        elif k.action == SPACE:
            self.insert(" ")
        else:
            self.insert(k.text(self.shift))
        return None

    def toggle_shift(self):
        self.inputs += 1
        self.shift = not self.shift

    def backspace(self):
        self.inputs += 1
        self._backspace()

    def _backspace(self):
        if self.cursor:
            self.text = self.text[:self.cursor - 1] + self.text[self.cursor:]
            self.cursor -= 1
            self._auto_cap()

    def delete(self):
        """The keyboard's Delete: the character after the caret."""
        self.text = self.text[:self.cursor] + self.text[self.cursor + 1:]

    def caret(self, dx):
        """LB/RB, or a keyboard's arrows while the field has focus."""
        self.inputs += 1
        self.cursor = max(0, min(len(self.text), self.cursor + dx))
        self._auto_cap()

    def caret_home(self):
        self.cursor = 0
        self._auto_cap()

    def caret_end(self):
        self.cursor = len(self.text)
        self._auto_cap()

    def clear(self):
        self.text = self.prefill
        self.cursor = len(self.prefill)
        self._auto_cap()

    def insert(self, s):
        """Type s at the caret. A shortcut that starts with the "/" or "."
        the text already ends with doesn't double it; a single key always
        types."""
        before = self.text[:self.cursor]
        if len(s) > 1 and before and s[0] in "/." and before.endswith(s[0]):
            s = s[1:]
        s = s[:self.max_len - len(self.text)]
        self.text = before + s + self.text[self.cursor:]
        self.cursor += len(s)
        self._drop_prefill()
        self._auto_cap()

    def type_text(self, s, paste=False):
        """Text from a real keyboard (TEXTINPUT) or the clipboard."""
        s = clean(s[:4 * self.max_len], spaces=self.names or self.password)  # a clipboard can hold megabytes
        if self.password:
            s = "".join(c for c in s if " " <= c <= "~")  # a WPA passphrase is printable ASCII
        if not s:
            return 0
        if paste:
            self.pasted += len(s)
        else:
            self.typed += len(s)
        n = len(self.text)
        # Straight in: no "/" or "." merging for what a person typed.
        s = s[:self.max_len - n]
        self.text = self.text[:self.cursor] + s + self.text[self.cursor:]
        self.cursor += len(s)
        self._drop_prefill()
        self._auto_cap()
        return len(s)

    def _drop_prefill(self):
        """Typing or pasting a whole URL over the prefill would leave
        "https://https://...". Drop the prefill once another scheme follows
        it, whether it arrived at once or a key at a time."""
        if self.names or self.password or self.code:
            return
        if self.text.lower().startswith(PREFILL) and SCHEME.match(self.text, len(PREFILL)):
            self.text = self.text[len(PREFILL):]
            self.cursor = max(0, self.cursor - len(PREFILL))

    def _auto_cap(self):
        """A name's words start with a capital: Shift comes on at the start
        and after a space, and goes off after the next key, wherever the
        caret goes and whatever typed it (the pad or a real keyboard). Y
        still turns it on or off in between."""
        if self.names:
            self.shift = self.cursor == 0 or self.text[:self.cursor].endswith(" ")

    # ── result ──
    def value(self):
        # A password's spaces are its own, at either end too.
        return self.text if self.password else self.text.strip()

    def shown(self):
        """The field as it's drawn: a hidden password as dots."""
        return "\u2022" * len(self.text) if self.password and self.hidden else self.text

    def before(self):
        """What's before the caret, as drawn (so QML never slices UTF-16 by
        a Python codepoint offset)."""
        return self.shown()[:self.cursor]

    def after(self):
        return self.shown()[self.cursor:]

    def ready(self):
        """Something to submit: more than a bare scheme."""
        v = self.value()
        if self.names or self.password or self.code:
            return bool(v)
        m = SCHEME.match(v)
        return bool(v[m.end():] if m else v)


MOVES = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}


def _route(kb, target):
    """The fewest d-pad moves from kb's focus to the key target: a
    breadth-first search over (row, goal column), wrapping as move() does."""
    from collections import deque
    start = (kb.row, kb.goal)
    seen = {start: []}
    queue = deque([start])
    probe = Keyboard("", names=kb.names, password=kb.password, code=kb.code)
    while queue:
        state = queue.popleft()
        probe.row, probe.goal = state
        if probe.focused() is target:
            return seen[state]
        for name, (dx, dy) in MOVES.items():
            probe.row, probe.goal = state
            probe.move(dx, dy)
            nxt = (probe.row, probe.goal)
            if nxt not in seen:
                seen[nxt] = seen[state] + [name]
                queue.append(nxt)
    raise ValueError(f"no route to {target}")


def plan(url):
    """The controller presses that type url on a fresh keyboard and submit
    it: d-pad moves, "confirm" (A), "y" (shift) and "start". Shortcut keys
    are used wherever they fit. For the bench, and for counting how many
    presses a real URL costs."""
    kb = Keyboard()
    if url.startswith(PREFILL):
        out, text = [], url[len(PREFILL):]
    elif url.startswith("http://"):
        out, text = ["lb"] * 3 + ["x"] + ["rb"] * 3, url[len("http://"):]  # drop the "s"
    else:
        out, text = ["x"] * len(PREFILL), url
    for name in out:
        {"lb": lambda: kb.caret(-1), "rb": lambda: kb.caret(1), "x": kb.backspace}[name]()
    keys = {k.label: k for row in LAYOUT for k in row}
    shortcuts = sorted((k for k in keys.values() if len(k.label) > 1 and not k.action),
                       key=lambda k: -len(k.label))
    i = 0
    while i < len(text):
        steps = None
        for k in shortcuts:
            if text.startswith(k.label, i):
                trial = Keyboard(kb.text)
                trial.insert(k.label)
                if trial.text == kb.text + k.label:  # no "/" or "." merged away
                    steps, key, n = [], k, len(k.label)
                    break
        if steps is None:
            ch = text[i]
            key = keys.get(ch.lower())
            if key is None:
                raise ValueError(f"{ch!r} isn't on the keyboard")
            steps, n = [], 1
            if ch.isalpha() and ch.isupper() != kb.shift:
                steps.append("y")
                kb.toggle_shift()
        route = _route(kb, key)
        for name in route:
            kb.move(*MOVES[name])
        kb.press()
        out += steps + route + ["confirm"]
        i += n
    assert kb.text == url, kb.text
    return out + ["start"]



def plan_password(text):
    """The controller presses that type a Wi-Fi password on a fresh
    password keyboard and join with it: d-pad moves, "confirm" (A), "y"
    (Shift, for a key's other character) and "start". For the sim and the
    bench."""
    kb = Keyboard("", password=True)
    out = []
    for ch in text:
        key = next((k for row in PASSWORD for k in row if not k.action and ch in (k.text(False), k.text(True))),
                   None)
        if ch == " ":
            key = next(k for row in PASSWORD for k in row if k.action == SPACE)
        if key is None:
            raise ValueError(f"{ch!r} isn't on the keyboard")
        if not key.action and (key.text(True) == ch) != kb.shift and key.text(False) != key.text(True):
            out.append("y")
            kb.toggle_shift()
        route = _route(kb, key)
        for name in route:
            kb.move(*MOVES[name])
        kb.press()
        out += route + ["confirm"]
    assert kb.text == text, kb.text
    return out + ["start"]


def plan_code(text):
    """The controller presses that type a sign-in code on a fresh code
    keyboard and submit it: d-pad moves, "confirm" (A), "y" (Shift, for a
    capital) and "start". For tests and the sim."""
    kb = Keyboard("", code=True)
    keys = {k.label: k for row in CODE for k in row if not k.action}
    out = []
    for ch in text:
        key = keys.get(ch.lower())
        if key is None:
            raise ValueError(f"{ch!r} isn't on the keyboard")
        if ch.isalpha() and ch.isupper() != kb.shift:
            out.append("y")
            kb.toggle_shift()
        route = _route(kb, key)
        for name in route:
            kb.move(*MOVES[name])
        kb.press()
        out += route + ["confirm"]
    assert kb.text == text, kb.text
    return out + ["start"]
