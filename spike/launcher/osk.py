"""On-screen keyboard for typing a cartridge's URL with a controller.

Pure logic, no pygame, so it can be tested anywhere: the launcher draws the
grid and feeds it presses. The field starts as "https://" and the grid has
what URLs are made of, plus shortcut keys for the long parts of GitHub
release URLs. A real keyboard types straight into the field: TEXTINPUT and
paste both go through type_text().

Focus is a row and a goal column. Row FIELD is the text field itself, above
the grid: there, left and right move the caret and A submits. Wide keys span
several columns, and moving up or down keeps the goal column, the way a text
editor keeps the column across short lines. Both directions wrap.

Controller mapping (the launcher's): A presses the focused key, Y toggles
shift, X deletes, LB/RB move the caret, Start submits, B cancels.
"""

import re

PREFILL = "https://"
MAX_LEN = 2048
COLS = 12
FIELD = -1

SHIFT, DELETE, CLEAR, DONE = "shift", "delete", "clear", "done"
SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")


class Key:
    def __init__(self, label, span=1, action=None):
        self.label = label
        self.span = span
        self.action = action  # None: the key types its label
        self.col = 0  # first column, set below

    def text(self, shift):
        """What pressing it types."""
        if self.action:
            return ""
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
     Key(".wasc", 2), Key(".com"), Key(".io")],
    [Key("@"), Key("Shift", 3, SHIFT), Key("Delete", 3, DELETE), Key("Clear", 2, CLEAR),
     Key("Add game", 3, DONE)],
]

for _row in LAYOUT:
    _c = 0
    for _k in _row:
        _k.col = _c
        _c += _k.span
    assert _c == COLS, f"row {_row} spans {_c} columns"


def key_at(row, col):
    for k in LAYOUT[row]:
        if k.col <= col < k.col + k.span:
            return k
    return LAYOUT[row][-1]


def clean(s):
    """What a real keyboard or a paste may put in a URL: no whitespace or
    control characters (a URL wrapped over two lines pastes whole)."""
    return "".join(ch for ch in s if not ch.isspace() and ch.isprintable())


class Keyboard:
    def __init__(self, text=PREFILL):
        self.text = text
        self.cursor = len(text)
        self.shift = False
        self.row = 0
        self.goal = 0
        # For "how long does typing a URL take": controller inputs, and
        # characters that came from a real keyboard or a paste.
        self.inputs = 0
        self.typed = 0
        self.pasted = 0

    # ── focus ──
    def focused(self):
        """The focused key, or None when the field has focus."""
        return None if self.row == FIELD else key_at(self.row, self.goal)

    def move(self, dx, dy):
        self.inputs += 1
        if dy:
            rows = len(LAYOUT) + 1  # the field, then the grid
            self.row = (self.row + 1 + dy) % rows - 1
        elif self.row == FIELD:
            self.cursor = max(0, min(len(self.text), self.cursor + dx))
        else:
            row = LAYOUT[self.row]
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
        elif k.action == DELETE:
            self._backspace()
        elif k.action == CLEAR:
            self.clear()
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

    def delete(self):
        """The keyboard's Delete: the character after the caret."""
        self.text = self.text[:self.cursor] + self.text[self.cursor + 1:]

    def caret(self, dx):
        """LB/RB, or a keyboard's arrows while the field has focus."""
        self.inputs += 1
        self.cursor = max(0, min(len(self.text), self.cursor + dx))

    def caret_home(self):
        self.cursor = 0

    def caret_end(self):
        self.cursor = len(self.text)

    def clear(self):
        self.text = PREFILL
        self.cursor = len(PREFILL)

    def insert(self, s):
        """Type s at the caret. A shortcut that starts with the "/" or "."
        the text already ends with doesn't double it; a single key always
        types."""
        before = self.text[:self.cursor]
        if len(s) > 1 and before and s[0] in "/." and before.endswith(s[0]):
            s = s[1:]
        s = s[:MAX_LEN - len(self.text)]
        self.text = before + s + self.text[self.cursor:]
        self.cursor += len(s)
        self._drop_prefill()

    def type_text(self, s, paste=False):
        """Text from a real keyboard (TEXTINPUT) or the clipboard."""
        s = clean(s[:4 * MAX_LEN])  # a clipboard can hold megabytes
        if not s:
            return 0
        if paste:
            self.pasted += len(s)
        else:
            self.typed += len(s)
        n = len(self.text)
        # Straight in: no "/" or "." merging for what a person typed.
        s = s[:MAX_LEN - n]
        self.text = self.text[:self.cursor] + s + self.text[self.cursor:]
        self.cursor += len(s)
        self._drop_prefill()
        return len(s)

    def _drop_prefill(self):
        """Typing or pasting a whole URL over the prefill would leave
        "https://https://...". Drop the prefill once another scheme follows
        it, whether it arrived at once or a key at a time."""
        if self.text.lower().startswith(PREFILL) and SCHEME.match(self.text, len(PREFILL)):
            self.text = self.text[len(PREFILL):]
            self.cursor = max(0, self.cursor - len(PREFILL))

    # ── result ──
    def value(self):
        return self.text.strip()

    def ready(self):
        """Something to submit: more than a bare scheme."""
        v = self.value()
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
    probe = Keyboard("")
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


def view(widths, cursor, avail, start=0):
    """Which characters a field avail pixels wide shows: (start, end).

    widths[i] is character i's width. start is what the field showed last
    time, so the text only scrolls when the caret would leave the field, and
    no room is wasted on the right while text is hidden on the left.
    """
    n = len(widths)
    start = max(0, min(start, cursor, n))
    used = sum(widths[start:cursor])
    while start < cursor and used > avail:
        used -= widths[start]
        start += 1
    end = cursor
    while end < n and used + widths[end] <= avail:
        used += widths[end]
        end += 1
    while start > 0 and used + widths[start - 1] <= avail:
        start -= 1
        used += widths[start]
    return start, end


class Repeater:
    """Repeats a held direction or delete, as a keyboard does.

    Sources are whatever the caller uses to tell held things apart (a pad
    and button, a key). At most one repeat per source per due() call, so a
    stalled loop doesn't fire a burst.
    """

    def __init__(self, delay=0.4, interval=0.08):
        self.delay = delay
        self.interval = interval
        self.held = {}  # source -> [action, next due]

    def down(self, source, action, now):
        self.held[source] = [action, now + self.delay]

    def up(self, source):
        self.held.pop(source, None)

    def clear(self):
        self.held.clear()

    def due(self, now):
        out = []
        for h in self.held.values():
            if h[1] <= now:
                out.append(h[0])
                h[1] = now + self.interval
        return out
