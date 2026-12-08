"""Controller input sequences for the launcher's on-screen keyboard tests."""

from couchmix_launcher.osk import Keyboard, LAYOUT, MOVES, PREFILL, SPACE, SYMBOLS, layout_keys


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


def plan_url(url):
    """The controller presses that type url on a fresh keyboard and submit
    it: d-pad moves, "confirm" (A), "y" (shift) and "start". Shortcut keys
    are used wherever they fit."""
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
    needed."""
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
