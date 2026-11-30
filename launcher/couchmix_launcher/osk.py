"""On-screen keyboard for typing with a controller.

Pure logic, no Qt, so it can be tested anywhere: qml/OnScreenKeyboard.qml
draws the grid and the launcher feeds it presses. A real keyboard types
straight into the field: typed text and paste both go through type_text().

Every layout uses an ortholinear 10-column typing core (cols 0–9) plus a
2-column right-hand action rail (cols 10–11): Backspace at the top-right,
Clear and cursor arrows in the middle, and a two-row primary submit button
at the bottom-right. Straight vertical columns keep D-pad Up/Down
predictable, and the 1–0 number row stays visible at the top.

Focus is a row and a goal column. Row FIELD is above the grid: on URL and
name keyboards it is the text field itself (left/right move the caret, A
submits); on PASSWORD, columns 10–11 on FIELD focus the Show/Hide eye
toggle beside the text field (also reachable by pressing Right past the
end of the password). Both directions wrap.

Shift cycles through one-shot Shift (auto-releases after one character),
Caps Lock (stays on until toggled off), and off. Controller shortcuts
(the launcher's): A presses the focused key, Y cycles Shift, X deletes,
LB/RB move the caret, Start submits, B cancels.

LAYOUT is for a cartridge's URL: prefilled with "https://", all URL
characters, and GitHub release shortcut keys.

NAMES is for a profile's name: letters, digits, common punctuation, Space,
no prefill, at most NAME_MAX characters, and one-shot auto-capitalization
at the start of each word unless Caps Lock is active.

PASSWORD is for a Wi-Fi password: a letters layer plus a dedicated #+=
symbols layer (toggled with #+= / abc) covering all 95 printable ASCII
characters (including Space), at most PASSWORD_MAX characters, hidden as
dots with a brief last-character peek until Show.
"""

import re

PREFILL = "https://"
MAX_LEN = 2048
COLS = 12
RAIL_COL = 10
FIELD = -1

SHIFT = "shift"
DELETE = "delete"
CLEAR = "clear"
DONE = "done"
SPACE = "space"
SHOW = "show"
SYMBOLS = "symbols"
CARET_LEFT = "caret_left"
CARET_RIGHT = "caret_right"

SHIFT_OFF, SHIFT_ONCE, SHIFT_LOCK = "off", "once", "lock"
SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")


class Key:
    def __init__(self, label, span=1, action=None, shifted=None, rowspan=1, icon=None, kind=None):
        self.label = label
        self.span = span
        self.rowspan = rowspan
        self.action = action  # None: the key types its label
        self.shifted = shifted  # what it types with Shift, if not its capital
        self.icon = icon  # optional Theme.icons key
        self.kind = kind or ("done" if action == DONE else "action" if action else "char")
        self.row = 0  # first row, set below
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


def _place(layout):
    """Assign each Key's top row and column and verify the 12-column grid."""
    placed = {}
    for r, row in enumerate(layout):
        c = 0
        for k in row:
            if id(k) in placed:
                pr, pc = placed[id(k)]
                assert pc == c, f"{k} misaligned across rows {pr} and {r}: {pc} != {c}"
                assert r - pr < k.rowspan, f"{k} spans more than rowspan={k.rowspan}"
            else:
                k.row, k.col = r, c
                placed[id(k)] = (r, c)
            c += k.span
        assert c == COLS, f"row {r} ({row}) spans {c} columns"
    for k in layout_keys(layout):
        seen = sum(1 for row in layout if any(x is k for x in row))
        assert seen == k.rowspan, f"{k} appears in {seen} rows, expected rowspan={k.rowspan}"


def layout_keys(layout):
    """Unique Key objects in layout, in row-major order (tall keys once)."""
    seen, out = set(), []
    for row in layout:
        for k in row:
            if id(k) not in seen:
                seen.add(id(k))
                out.append(k)
    return out


# ── Add a game URL keyboard (6 rows: 10-col core + 2-col right rail) ──
_URL_BS = Key("Delete", 2, DELETE, rowspan=2, icon="backspace")
_URL_DONE = Key("Add game", 2, DONE, rowspan=2)
LAYOUT = [
    _chars("1234567890") + [_URL_BS],
    _chars("qwertyuiop") + [_URL_BS],
    _chars("asdfghjkl/") + [Key("Clear", 2, CLEAR)],
    [Key("Shift", 1, SHIFT, icon="shift")] + _chars("zxcvbnm.-")
    + [Key("Left", 1, CARET_LEFT, icon="caretLeft"), Key("Right", 1, CARET_RIGHT, icon="caretRight")],
    _chars(":_~?=&%#+@") + [_URL_DONE],
    [Key("github.com/", 2, kind="shortcut"), Key("/releases/download/", 3, kind="shortcut"),
     Key("/raw/", 2, kind="shortcut"), Key(".cmx", 1, kind="shortcut"), Key(".com", 1, kind="shortcut"),
     Key(".io", 1, kind="shortcut"), _URL_DONE],
]

# ── Profile name keyboard (5 rows: 10-col core + 2-col right rail) ──
NAME_MAX = 16
_NAME_DONE = Key("Done", 2, DONE, rowspan=2)
NAMES = [
    _chars("1234567890") + [Key("Delete", 2, DELETE, icon="backspace")],
    _chars("qwertyuiop") + [Key("Clear", 2, CLEAR)],
    _chars("asdfghjkl'") + [Key("Left", 1, CARET_LEFT, icon="caretLeft"),
                            Key("Right", 1, CARET_RIGHT, icon="caretRight")],
    [Key("Shift", 1, SHIFT, icon="shift")] + _chars("zxcvbnm-.") + [_NAME_DONE],
    _chars("!?&,") + [Key("Space", 6, SPACE), _NAME_DONE],
]

# ── Wi-Fi password keyboard (5 rows: letters + dedicated #+= symbols layer) ──
PASSWORD_MAX = 64  # a WPA passphrase is 8 to 63 characters; 64 is the key in hex
_PASS_DONE = Key("Join", 2, DONE, rowspan=2)
PASSWORD = [
    _chars("1234567890") + [Key("Delete", 2, DELETE, icon="backspace")],
    _chars("qwertyuiop") + [Key("Clear", 2, CLEAR)],
    _chars("asdfghjkl-") + [Key("Left", 1, CARET_LEFT, icon="caretLeft"),
                            Key("Right", 1, CARET_RIGHT, icon="caretRight")],
    [Key("Shift", 1, SHIFT, icon="shift")] + _chars("zxcvbnm_.") + [_PASS_DONE],
    [Key("#+=", 2, SYMBOLS), Key("Space", 8, SPACE), _PASS_DONE],
]

_SYM_DONE = Key("Join", 2, DONE, rowspan=2)
PASSWORD_SYMBOLS = [
    _chars("1234567890") + [Key("Delete", 2, DELETE, icon="backspace")],
    _chars("!@#$%^&*()") + [Key("Clear", 2, CLEAR)],
    _chars("-_=+[]{}\\|") + [Key("Left", 1, CARET_LEFT, icon="caretLeft"),
                             Key("Right", 1, CARET_RIGHT, icon="caretRight")],
    _chars(";:'\",.<>/?") + [_SYM_DONE],
    [Key("abc", 2, SYMBOLS)] + _chars("`~") + [Key("Space", 6, SPACE), _SYM_DONE],
]

for _layout in (LAYOUT, NAMES, PASSWORD, PASSWORD_SYMBOLS):
    _place(_layout)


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
    def __init__(self, text=PREFILL, names=False, password=False):
        # names: a profile's name (NAMES); password: a Wi-Fi password
        # (PASSWORD + PASSWORD_SYMBOLS), hidden until shown; else a URL (LAYOUT).
        self.names = names
        self.password = password
        self.base_layout = NAMES if names else PASSWORD if password else LAYOUT
        self.symbols = False  # PASSWORD_SYMBOLS layer active (password only)
        self.prefill = "" if names or password else PREFILL
        self.max_len = NAME_MAX if names else PASSWORD_MAX if password else MAX_LEN
        self.hidden = password  # a password shows as dots until Show
        self.peek = None  # index of one briefly revealed char while hidden
        self.field_show = False  # True when FIELD focus is on the Show/Hide eye button
        self.text = text[:self.max_len]
        self.cursor = len(self.text)
        self.shift_mode = SHIFT_OFF
        self.row = 0
        self.goal = 0
        # For "how long does typing a URL take": controller inputs, and
        # characters that came from a real keyboard or a paste.
        self.inputs = 0
        self.typed = 0
        self.pasted = 0
        self._auto_cap()

    @property
    def layout(self):
        return PASSWORD_SYMBOLS if self.password and self.symbols else self.base_layout

    @property
    def shift(self):
        return self.shift_mode != SHIFT_OFF

    @shift.setter
    def shift(self, value):
        if value:
            if self.shift_mode == SHIFT_OFF:
                self.shift_mode = SHIFT_ONCE
        else:
            self.shift_mode = SHIFT_OFF

    @property
    def caps_lock(self):
        return self.shift_mode == SHIFT_LOCK

    # ── focus ──
    def focused(self):
        """The focused key, or None when the field (or its Show toggle) has focus."""
        return None if self.row == FIELD else key_at(self.row, self.goal, self.layout)

    def move(self, dx, dy):
        self.inputs += 1
        if dy:
            if self.row == FIELD:
                self.field_show = False
                self.row = 0 if dy > 0 else len(self.layout) - 1
                return
            cur = self.focused()
            rows = len(self.layout) + 1  # the field, then the grid
            for _ in range(rows):
                self.row = (self.row + 1 + dy) % rows - 1
                if self.row == FIELD:
                    self.field_show = self.password and self.goal >= RAIL_COL
                    break
                if self.focused() is not cur:
                    break
        elif self.row == FIELD:
            if self.field_show:
                if dx < 0:
                    self.field_show = False
                    self.cursor = len(self.text)
                    self.goal = RAIL_COL - 1
            else:
                self.hide_peek()
                if dx > 0 and self.password and self.cursor >= len(self.text):
                    self.field_show = True
                    self.goal = RAIL_COL
                else:
                    self.cursor = max(0, min(len(self.text), self.cursor + dx))
                    self._auto_cap()
        else:
            row = self.layout[self.row]
            k = row[(row.index(self.focused()) + dx) % len(row)]
            self.goal = k.col + k.span // 2

    def focus_field(self):
        self.row = FIELD
        self.field_show = False

    def focus_show(self):
        if self.password:
            self.row = FIELD
            self.field_show = True
            self.goal = RAIL_COL

    # ── editing ──
    def _cycle_shift(self):
        if self.password and self.symbols:
            return
        self.shift_mode = {
            SHIFT_OFF: SHIFT_ONCE,
            SHIFT_ONCE: SHIFT_LOCK,
            SHIFT_LOCK: SHIFT_OFF,
        }[self.shift_mode]

    def press(self):
        """A. Returns "submit" when the player is done."""
        self.inputs += 1
        if self.row == FIELD and self.field_show:
            self.hidden = not self.hidden
            self.hide_peek()
            return None
        k = self.focused()
        if k is None or k.action == DONE:
            self.hide_peek()
            return "submit"
        if k.action == SHIFT:
            self._cycle_shift()
        elif k.action == SHOW:
            self.hidden = not self.hidden
            self.hide_peek()
        elif k.action == SYMBOLS and self.password:
            self.symbols = not self.symbols
            if self.symbols:
                self.shift_mode = SHIFT_OFF
            self.row = len(self.layout) - 1
            self.goal = 0
        elif k.action == DELETE:
            self._backspace()
        elif k.action == CLEAR:
            self.clear()
        elif k.action == CARET_LEFT:
            self._caret(-1)
        elif k.action == CARET_RIGHT:
            self._caret(1)
        elif k.action == SPACE:
            self.insert(" ")
        else:
            self.insert(k.text(self.shift))
        return None

    def toggle_shift(self):
        self.inputs += 1
        self._cycle_shift()

    def backspace(self):
        self.inputs += 1
        self._backspace()

    def _backspace(self):
        self.hide_peek()
        if self.cursor:
            self.text = self.text[:self.cursor - 1] + self.text[self.cursor:]
            self.cursor -= 1
            self._auto_cap()

    def delete(self):
        """The keyboard's Delete: the character after the caret."""
        self.hide_peek()
        self.text = self.text[:self.cursor] + self.text[self.cursor + 1:]

    def _caret(self, dx):
        self.hide_peek()
        self.cursor = max(0, min(len(self.text), self.cursor + dx))
        self._auto_cap()

    def caret(self, dx):
        """LB/RB, or a keyboard's arrows while the field has focus."""
        self.inputs += 1
        self._caret(dx)

    def caret_home(self):
        self.hide_peek()
        self.cursor = 0
        self._auto_cap()

    def caret_end(self):
        self.hide_peek()
        self.cursor = len(self.text)
        self._auto_cap()

    def clear(self):
        self.hide_peek()
        self.text = self.prefill
        self.cursor = len(self.prefill)
        self._auto_cap()

    def hide_peek(self):
        """Mask any briefly revealed password character."""
        changed = self.peek is not None
        self.peek = None
        return changed

    def insert(self, s):
        """Type s at the caret. A shortcut that starts with the "/" or "."
        the text already ends with doesn't double it; a single key always
        types."""
        before = self.text[:self.cursor]
        if len(s) > 1 and before and s[0] in "/." and before.endswith(s[0]):
            s = s[1:]
        single = len(s) == 1
        s = s[:self.max_len - len(self.text)]
        self.hide_peek()
        if s:
            pos = self.cursor
            self.text = before + s + self.text[self.cursor:]
            self.cursor += len(s)
            if single and self.password and self.hidden:
                self.peek = pos
            if self.shift_mode == SHIFT_ONCE:
                self.shift_mode = SHIFT_OFF
        self._drop_prefill()
        self._auto_cap()

    def type_text(self, s, paste=False):
        """Text from a real keyboard (TEXTINPUT) or the clipboard."""
        s = clean(s[:4 * self.max_len], spaces=self.names or self.password)  # a clipboard can hold megabytes
        if self.password:
            s = "".join(c for c in s if " " <= c <= "~")  # a WPA passphrase is printable ASCII
        if not s:
            return 0
        single = not paste and len(s) == 1
        if paste:
            self.pasted += len(s)
        else:
            self.typed += len(s)
        n = len(self.text)
        # Straight in: no "/" or "." merging for what a person typed.
        s = s[:self.max_len - n]
        self.hide_peek()
        if s:
            pos = self.cursor
            self.text = self.text[:pos] + s + self.text[pos:]
            self.cursor += len(s)
            if single and self.password and self.hidden:
                self.peek = pos
            if self.shift_mode == SHIFT_ONCE:
                self.shift_mode = SHIFT_OFF
        self._drop_prefill()
        self._auto_cap()
        return len(s)

    def _drop_prefill(self):
        """Typing or pasting a whole URL over the prefill would leave
        "https://https://...". Drop the prefill once another scheme follows
        it, whether it arrived at once or a key at a time."""
        if self.names or self.password:
            return
        if self.text.lower().startswith(PREFILL) and SCHEME.match(self.text, len(PREFILL)):
            self.text = self.text[len(PREFILL):]
            self.cursor = max(0, self.cursor - len(PREFILL))

    def _auto_cap(self):
        """A name's words start with a capital: one-shot Shift comes on at
        the start and after a space, and goes off after the next key,
        wherever the caret goes and whatever typed it (the pad or a real
        keyboard). Caps Lock stays on until toggled off."""
        if self.names and self.shift_mode != SHIFT_LOCK:
            want = self.cursor == 0 or self.text[:self.cursor].endswith(" ")
            self.shift_mode = SHIFT_ONCE if want else SHIFT_OFF

    # ── result ──
    def value(self):
        # A password's spaces are its own, at either end too.
        return self.text if self.password else self.text.strip()

    def shown(self):
        """The field as it's drawn: a hidden password as dots, with a
        briefly revealed character in place while peek is set."""
        if not (self.password and self.hidden):
            return self.text
        n = len(self.text)
        p = self.peek
        if p is not None and 0 <= p < n:
            return "\u2022" * p + self.text[p] + "\u2022" * (n - p - 1)
        return "\u2022" * n

    def before(self):
        """What's before the caret, as drawn (so QML never slices UTF-16 by
        a Python codepoint offset)."""
        return self.shown()[:self.cursor]

    def after(self):
        return self.shown()[self.cursor:]

    def ready(self):
        """Something to submit: more than a bare scheme."""
        v = self.value()
        if self.names or self.password:
            return bool(v)
        m = SCHEME.match(v)
        return bool(v[m.end():] if m else v)


MOVES = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}


def _route(kb, target):
    """The fewest d-pad moves from kb's focus to the key target: a
    breadth-first search over (row, goal column, field_show), wrapping as
    move() does."""
    from collections import deque
    start = (kb.row, kb.goal, kb.field_show)
    seen = {start: []}
    queue = deque([start])
    probe = Keyboard("", names=kb.names, password=kb.password)
    probe.symbols = kb.symbols
    while queue:
        state = queue.popleft()
        probe.row, probe.goal, probe.field_show = state
        if probe.focused() is target:
            return seen[state]
        for name, (dx, dy) in MOVES.items():
            probe.row, probe.goal, probe.field_show = state
            probe.move(dx, dy)
            nxt = (probe.row, probe.goal, probe.field_show)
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
    keys = {k.label: k for k in layout_keys(LAYOUT)}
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
            while ch.isalpha() and ch.isupper() != kb.shift:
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


def _find_pass_key(layout, ch):
    if ch == " ":
        return next((k for k in layout_keys(layout) if k.action == SPACE), None)
    return next((k for k in layout_keys(layout) if not k.action and ch in (k.text(False), k.text(True))), None)


def plan_password(text):
    """The controller presses that type a Wi-Fi password on a fresh
    password keyboard and join with it: d-pad moves, "confirm" (A), "y"
    (Shift) and "start", switching between letters and #+= symbols as
    needed. For the sim and the bench."""
    kb = Keyboard("", password=True)
    out = []
    for ch in text:
        key = _find_pass_key(kb.layout, ch)
        if key is None:
            toggle = next(k for k in layout_keys(kb.layout) if k.action == SYMBOLS)
            route = _route(kb, toggle)
            for name in route:
                kb.move(*MOVES[name])
            kb.press()
            out += route + ["confirm"]
            key = _find_pass_key(kb.layout, ch)
        if key is None:
            raise ValueError(f"{ch!r} isn't on the keyboard")
        if not key.action and key.text(False) != key.text(True):
            while (key.text(True) == ch) != kb.shift:
                out.append("y")
                kb.toggle_shift()
        route = _route(kb, key)
        for name in route:
            kb.move(*MOVES[name])
        kb.press()
        out += route + ["confirm"]
    assert kb.text == text, kb.text
    return out + ["start"]
