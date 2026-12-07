"""Titles, facts and actions for installed games."""

import datetime
import time


CONFIRM = {
    "clear_data": ("Clear downloaded data for {name}?",
                   "This removes downloaded content and sign-ins for every player. Saved games are kept.", "Clear data"),
    "clear_save": ("Clear the save data for {name}?", "This profile will start the game over.", "Clear save data"),
    "remove": ("Uninstall {name}?",
               "Downloaded content and sign-ins for every player are removed. Saved games stay on the console.", "Uninstall"),
}


def display_name(record):
    for field in ("title", "name"):
        value = record.get(field)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "Untitled game"


def to_epoch(v):
    """Seconds since the epoch as a float, or None if v isn't a number."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    return None


def fmt_size(n):
    if isinstance(n, bool) or not isinstance(n, (int, float)) or not 0 <= n < float("inf"):
        return None
    if n < 1000:
        return f"{int(n)} bytes"
    if n < 1000 ** 2:
        return f"{n / 1000:.0f} KB"
    if n < 1000 ** 3:
        return f"{n / 1000 ** 2:.1f} MB"
    return f"{n / 1000 ** 3:.1f} GB"


def fmt_ago(t, now=None):
    now = time.time() if now is None else now
    d = max(0, now - t)
    if d < 60:
        return "just now"
    if d < 3600:
        m = int(d // 60)
        return f"{m} minute{'s' if m != 1 else ''} ago"
    if d < 86400:
        h = int(d // 3600)
        return f"{h} hour{'s' if h != 1 else ''} ago"
    if d < 2 * 86400:
        return "yesterday"
    if d < 7 * 86400:
        return f"{int(d // 86400)} days ago"
    try:
        lt = time.localtime(t)
    except (OverflowError, OSError, ValueError):
        return "a long time ago"
    return f"on {time.strftime('%b', lt)} {lt.tm_mday}"


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def playtime_text(rec):
    """Game info's Played: the supervisor's playtime_s, the
    time the game has been in front, in hours and minutes ("3 h 20 min");
    None for a game never played, and the fact is left out."""
    s = rec.get("playtime_s")
    if isinstance(s, bool) or not isinstance(s, (int, float)) or not 0 < s < float("inf"):
        return None
    m = int(s // 60)
    if m < 1:
        return "Less than a minute"
    h, m = divmod(m, 60)
    return f"{h} h {m} min" if h and m else f"{h} h" if h else f"{m} min"


def last_played_text(rec, now=None):
    """Game info's Last played: Today, Yesterday, or the date ("Oct 3", with
    the year if it isn't this one). None if it's never been started."""
    t = to_epoch(rec.get("last_played"))
    if t is None or t <= 0:
        return None
    now = time.time() if now is None else now
    try:
        then, today = datetime.date.fromtimestamp(t), datetime.date.fromtimestamp(now)
    except (OverflowError, OSError, ValueError):
        return None
    days = (today - then).days
    if days <= 0:
        return "Today"
    if days == 1:
        return "Yesterday"
    text = f"{then.strftime('%b')} {then.day}"
    return text if then.year == today.year else f"{text}, {then.year}"


def save_state(rec):
    """(none | saved | cleared, when it was saved or None). A summary has
    has_save and last_saved outside "save"."""
    s = rec.get("save")
    if isinstance(s, dict):
        state = s.get("state")
        when = to_epoch(s.get("last_saved"))
    else:
        state = None
        when = to_epoch(rec.get("last_saved"))
    if state not in ("none", "saved", "cleared"):
        state = "saved" if rec.get("has_save") else "none"
    return state, when


def save_fact(rec, now=None):
    """Game info's Save data: when it was last written, or Cleared; None
    when there's none, and the fact is left out."""
    state, when = save_state(rec)
    if state == "saved":
        return f"Last written {fmt_ago(when, now)}" if when else "On this console"
    return "Cleared" if state == "cleared" else None


def has_save(rec):
    return save_state(rec)[0] == "saved"


def sentence(s):
    s = s.strip()
    if not s:
        return s
    s = s[0].upper() + s[1:]
    return s if s[-1] in ".!?" else s + "."


def sort_games(games):
    """Recently played first, then the most recently added, then by name."""
    return sorted(games, key=lambda g: (-(to_epoch(g.get("last_played")) or 0),
                                        -(to_epoch(g.get("added")) or 0),
                                        display_name(g).lower()))
