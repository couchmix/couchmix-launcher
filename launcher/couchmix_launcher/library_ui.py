"""What home, All games and Game info say, worked out from the supervisor's
records. Pure logic, no Qt, so it can be tested anywhere.

A record is what the supervisor's "library" (one per game) or "game" (the
full record) replies carry: id, url, name, state, size, has_save,
last_played, and on the full record the manifest, save
details, the last error and notes. Fields can be missing, since a game that
was never downloaded has no manifest. A download event ({id, state, got,
total, rate, error}, and while verifying how far the check has got:
checked of to_check, bytes) is newer than the record it belongs to while
it lasts. A no_space error says what the download needs and what's free
(need, free, in bytes) when it knows.

The supervisor's library (library/store.py) flattens the manifest into the
record: version and players are None until a download
has been validated, and players is None when the manifest's value isn't 1
to 4 (absent already became 1). A game refused at validation or by the
supervisor carries unplayable: {reason, detail, source}; the save is
{state, last_saved}.

An add-on is a record of its own (kind "addon"), attached to the game it's
for (parent, that game's id; parent_name on the full record). It's never a
tile: its game's page lists it (the full record's addons, summaries of
each), and its own page is Game info without Play, save data or players.
One that couldn't attach has no parent, and is a failed tile until a Retry
finds its game.
"""

import datetime
import math
import time
import urllib.parse

ACTIVE = ("connecting", "downloading", "verifying")
NOT_PROVIDED = "Not provided"
NOT_KNOWN = "Not known until it's downloaded"

# One sentence per download error kind.
ERRORS = {
    "offline": "This console isn't connected to the internet.",
    "host_not_found": "Couldn't find that website. Check the address.",
    "publisher_unavailable": "The game's website isn't working. Try again later.",
    "not_found": "There's no game at that address. Check the link.",
    "access_denied": "The website won't let this console download the game.",
    "secure_connection_failed": "Couldn't make a secure connection to the website.",
    "too_many_redirects": "That address redirects too many times.",
    "not_a_cart": "This address is a web page, not a cartridge.",
    "too_large": "This game is bigger than this console allows.",
    "no_space": "Not enough free space. Delete a game to make room.",
    "interrupted": "The download was cut off. Resume picks up where it stopped.",
    "invalid_cart": "This file isn't a cartridge this console can play.",
    "invalid_catalog": "This address isn't a valid Couchmix catalog.",
    # An add-on, and the game it's for.
    "addon_needs_game": "Install the game this add-on is for first, then choose Retry.",
    "addon_ambiguous": "More than one copy of the game this add-on is for is installed. "
                       "Delete the extra copy, then choose Retry.",
    "addon_id_taken": "That game already has this add-on, from another link.",
    "addon_wrong_game": "This isn't an add-on for that game.",
    # An update that names a different game or add-on, or a game that
    # became an add-on.
    "identity_changed": "The new version is a different game or add-on, so it wasn't installed.",
}
ERROR_DEFAULT = "The download didn't work."

# Why a game is unplayable: refused at validation (the validator's reason),
# or by the supervisor. The detail line under it gives the specifics.
_DAMAGED = "This cartridge is damaged or incomplete."
UNPLAYABLE = {
    "format_unsupported": "This cartridge is in a format this console doesn't play.",
    "runtime_unsupported": "This game was built for a different version of this console's software.",
    "hardware_graphics": "This game can't run on this console's graphics hardware.",
    "hardware_memory": "This game needs more memory than this console has for games.",
    "bad_exec": "This cartridge doesn't say how to start the game.",
    "bad_env": "This game asks for settings this console doesn't allow.",
    "bad_elf": "This game isn't built for this console.",
    "static_binary": "This game is built in a way this console doesn't run.",
    "bad_tree": "This cartridge has files in it that this console doesn't accept.",
    "save_too_large": "This game needs more save space than it's allowed.",
    "missing_library": "This game needs software this console doesn't have.",
    "jail_failed": "This console couldn't set up the sandbox games run in.",
    "invalid_cart": ERRORS["invalid_cart"],
    "too_large": ERRORS["too_large"],
    # One file over its cap: the usual refusal, and not the same as a game
    # that's too big, which a small cart can't be.
    "file_too_large": "A file in this game is too big for this console to load.",
    "manifest_damaged": _DAMAGED,
    "manifest_mismatch": "The game details in this download differ from the listing. Check with the publisher.",
    "zip_damaged": _DAMAGED,
    "not_a_zip": ERRORS["invalid_cart"],
    "missing": _DAMAGED,
    "zip_ambiguous": "This cartridge is packed in a way this console doesn't accept.",
    "zip_unsupported": "This cartridge is packed in a way this console doesn't accept.",
    "cart_changed": "The installed copy changed on disk, so it was taken out. Download it again.",
    "hash_mismatch": "The downloaded cartridge didn't match the manifest's checksum.",
    "rollback": "This update is older than the version already installed.",
    "bad_id": "This cartridge's id is missing or isn't valid.",
    "bad_addon": "This cartridge's add-on details aren't valid.",
}
UNPLAYABLE_DEFAULT = "This game can't run on this console."

# What "add" can be refused for: the store answers error "bad_url" with one
# of these reasons.
ADD_ERRORS = {
    "bad_scheme": "Only addresses that start with https:// or http:// work.",
    "bad_host": "The website's name in that address isn't valid. Check it.",
    "bad_port": "The port number in that address isn't valid. Check it.",
    "userinfo": "Addresses with a user name or password in them aren't supported.",
    "empty": "Type the game's address first.",
    "bad_chars": "That address has characters in it that can't be in a web address.",
}
ADD_DEFAULT = "That address didn't work. Check it and try again."

# Why a command on a game was refused. {busy} is the name of the
# game that's downloading.
COMMAND_ERRORS = {
    "busy": "{busy} is downloading. Wait for it to finish, or cancel it first.",
    "running": "Close the game first.",
    "already_installed": "It's already installed.",
    "installed": "It's already installed.",
    "not_installed": "Download the game first.",
    "not_downloading": "It isn't downloading anymore.",
    "downloading": "It's downloading. Cancel the download first.",
    "no_such_game": "That game isn't in the library anymore.",
    "disk_error": "The console couldn't write to its storage.",
}
COMMAND_DEFAULT = "That didn't work. Try again."

# Delete is the supervisor's "remove": the game and its cart go, its save
# stays.
# Discard download deletes what a stopped download kept to resume from;
# {size} is how much (the console's words, DISCARD_SIZE).
CONFIRM = {
    "unfollow_catalog": ("Unfollow {name}?", "You can follow this catalog again using its link.", "Unfollow"),
    "clear_data": ("Clear downloaded data for {name}?",
                   "This removes downloaded content and sign-ins for every player. Saved games are kept.", "Clear data"),
    "clear_save": ("Clear the save data for {name}?",
                   "The game will start over the next time you play it.", "Clear save data"),
    "remove": ("Delete {name}?",
               "Its save data is kept, so adding it again picks up where you left off.", "Delete"),
    "discard_download": ("Discard the download of {name}?",
                         "{size}Downloading it again starts from the beginning.", "Discard"),
}
DISCARD_SIZE = "It's {size} so far. "
# Delete on an add-on (remove_words): {game} is the game it's in.
REMOVE_ADDON = ("Delete the add-on {name}?", "It's taken out of {game}. You can add it again from its link.",
                "Delete")


# ── small formatters ──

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


# ── a game's facts ──

def known(rec):
    """Has the cart been read? Before its first download nothing from the
    manifest is known, which isn't the same as the manifest leaving it out.
    The store's records carry version and players as None from the moment
    a game is added, so it's a value, or a validation result, that counts,
    not the key."""
    if isinstance(rec.get("validation"), dict):
        return True
    return any(rec.get(k) is not None for k in ("version", "players"))


def split_url(url):
    """urlsplit, but never raising: a malformed address (an unclosed "[")
    mustn't take the launcher down while it draws a name."""
    try:
        return urllib.parse.urlsplit(str(url or ""))
    except ValueError:
        return urllib.parse.SplitResult("", "", "", "", "")


def url_stem(url):
    path = split_url(url).path
    stem = urllib.parse.unquote(path.rstrip("/").rsplit("/", 1)[-1])
    low = stem.lower()
    if low.endswith(".cmx.json"):
        return stem[:-9]
    if low.endswith(".cmx"):
        return stem[:-4]
    if low.endswith(".json"):
        return stem[:-5]
    return stem


def display_name(rec):
    name = rec.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    return url_stem(rec.get("url") or rec.get("normalized_url")) or "Untitled game"


def version_text(rec):
    v = rec.get("version")
    if isinstance(v, (str, int, float)) and not isinstance(v, bool) and str(v).strip():
        return str(v).strip()
    return NOT_PROVIDED if known(rec) else NOT_KNOWN


def players_text(rec):
    if not known(rec):
        return NOT_KNOWN
    # The supervisor's reading: absent already became 1, and None means
    # the manifest says something other than 1 to 4.
    p = rec.get("players")
    if isinstance(p, bool) or not isinstance(p, int) or not 1 <= p <= 4:
        return NOT_PROVIDED
    return "1 player" if p == 1 else f"Up to {p} players"


def size_text(rec, dl=None):
    s = fmt_size(rec.get("size"))
    if s:
        return s
    if dl and fmt_size(dl.get("total")):
        return fmt_size(dl["total"])
    return NOT_KNOWN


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


# ── add-ons ──

def is_addon(rec):
    """An add-on's record: its kind says so, or it was added to a game (a
    parent), which a game never has, before its manifest was read."""
    return isinstance(rec, dict) and (rec.get("kind") == "addon" or bool(rec.get("parent")))


def addons_of(rec):
    """A game's add-ons, from its full record: summaries with an id."""
    a = rec.get("addons") if isinstance(rec, dict) else None
    return [x for x in a if isinstance(x, dict) and isinstance(x.get("id"), str) and x["id"]] \
        if isinstance(a, list) else []


def addon_title(rec):
    """The line under an add-on's name: which game it's for."""
    parent = rec.get("parent_name")
    if isinstance(parent, str) and parent.strip():
        return f"Add-on for {parent.strip()}"
    return "Add-on"


def addon_row(a, dl=None):
    """An add-on in its game's list: (name, what's known of it: version,
    size and state)."""
    st = state_of(a, dl)
    if st == "downloading":
        word = row_status(dl)
    elif st == "installed":
        word = "Update available" if update_info(a).get("state") == "available" else "Installed"
    else:
        word = {"failed": "Download failed", "unplayable": "Can't be used",
                "not_installed": "Paused" if resumable(a) else "Not installed"}.get(st, "Not installed")
    v = a.get("version")
    version = str(v).strip() if isinstance(v, (str, int, float)) and not isinstance(v, bool) else ""
    parts = [version, fmt_size(a.get("size")) or "", word]
    return display_name(a), "  ·  ".join(p for p in parts if p)


def remove_words(rec, parent_name=None):
    """Delete's question for a game or add-on: (title, body, yes). An
    add-on says it's one; a game with add-ons says they go too."""
    name = display_name(rec)
    if is_addon(rec):
        title, body, yes = REMOVE_ADDON
        game = rec.get("parent_name") or parent_name
        if is_local(rec):
            if isinstance(game, str) and game.strip():
                body = "It's taken out of {game}. You can upload it again anytime."
            else:
                body = "You can upload it again anytime."
        elif not (isinstance(game, str) and game.strip()):
            body = "You can add it again from its link."
        return title.format(name=name), body.format(game=game), yes
    title, body, yes = CONFIRM["remove"]
    if rec.get("has_data"):
        body = "This clears downloaded content and sign-ins for every player. Saved games are kept."
    n = len(addons_of(rec))
    if n == 1:
        body = f"Its add-on, {display_name(addons_of(rec)[0])}, is deleted too. " + body
    elif n:
        body = f"Its {n} add-ons are deleted too. " + body
    return title.format(name=name), body, yes


def sentence(s):
    s = s.strip()
    if not s:
        return s
    s = s[0].upper() + s[1:]
    return s if s[-1] in ".!?" else s + "."


def hardware_warnings(rec):
    compat = rec.get("hardware_compat") or {}
    return compat.get("warnings", []) if compat.get("status") == "warn" else []


def notes(rec, *, include_hardware=True):
    """The notes under the game's facts: the supervisor's own notes, as
    sentences, then a plain-http warning."""
    out = []
    for n in rec.get("notes") if isinstance(rec.get("notes"), list) else []:
        n = str(n) if n else ""
        if n:
            out.append(sentence(n))
    if include_hardware:
        out.extend(hardware_warnings(rec))
    # Plain http if it was asked for, or if a redirect went there (urllib
    # follows https -> http without a word).
    def scheme(k):
        return split_url(rec.get(k)).scheme.lower()
    if scheme("url") == "http":
        out.append("Its address is plain http, which isn't secure.")
    elif scheme("final_url") == "http" or rec.get("insecure"):
        out.append("It was downloaded over plain http, which isn't secure.")
    return out


# ── state, progress and errors ──

def state_of(rec, dl=None):
    """The game's state, letting a newer download event win."""
    st = rec.get("state") or "not_installed"
    if dl and dl.get("state") in ACTIVE:
        return "downloading"
    if st == "downloading" and dl:
        return {"installed": "installed", "failed": "failed",
                "interrupted": "failed", "cancelled": "not_installed"}.get(dl.get("state"), st)
    return st


def error_of(rec, dl=None):
    """The error to explain, as {kind, retryable, detail}, or None. For an
    unplayable game, kind is why it can't be played: the store keeps that
    in unplayable {reason, detail}, apart from the last download's error."""
    st = state_of(rec, dl)
    if dl and dl.get("state") in ("failed", "interrupted") and st == "failed":
        e = dl.get("error") or {}
        if dl.get("state") == "interrupted" and not e.get("kind"):
            e = {"kind": "interrupted", "retryable": True, **e}
        return e
    u = rec.get("unplayable")
    if st == "unplayable" and isinstance(u, dict) and u.get("reason"):
        return {"kind": u["reason"], "retryable": False, "detail": u.get("detail")}
    e = rec.get("error")
    return e if isinstance(e, dict) else None


def _codes(e):
    """An error's reason, then its kind: the store's invalid_cart says
    which rule refused the cart in reason."""
    if isinstance(e, dict):
        return [k for k in (e.get("reason"), e.get("kind")) if isinstance(k, str)]
    return [e] if isinstance(e, str) else []


def _space(e):
    """(need, free) as sizes, for a no_space error that says them."""
    if not isinstance(e, dict) or e.get("kind") != "no_space":
        return None
    need, free = fmt_size(e.get("need")), fmt_size(e.get("free"))
    return (need, free) if need and free and e["need"] > e["free"] else None


def error_sentence(e):
    """For a failed download: e is the error, or just its kind."""
    codes = _codes(e)
    if codes and codes[-1] == "invalid_cart" and codes[0] in UNPLAYABLE:
        return UNPLAYABLE[codes[0]]
    space = _space(e)
    if space:
        return f"Not enough free space: it needs {space[0]}, and {space[1]} is free. Delete a game to make room."
    for k in reversed(codes):
        if k in ERRORS:
            return ERRORS[k]
    return ERROR_DEFAULT


def error_detail(e):
    """The line under the sentence: the error's own words, unless the
    sentence already has what they say (the sizes of a no_space, which
    the worker gives in other units)."""
    if not isinstance(e, dict) or _space(e):
        return None
    return e.get("detail")


def unplayable_sentence(e):
    for k in _codes(e):
        if k in UNPLAYABLE:
            return UNPLAYABLE[k]
    return UNPLAYABLE_DEFAULT


def add_error(msg):
    """The sentence for a refused "add"."""
    for k in (msg.get("reason"), msg.get("error")):
        if isinstance(k, str) and k in ADD_ERRORS:
            return ADD_ERRORS[k]
    return ADD_DEFAULT


def command_error(msg, name_of=lambda gid: "Another game"):
    """The sentence for a refused command on a game. name_of turns the
    busy game's id into its name."""
    err = msg.get("error")
    if isinstance(err, str) and err in COMMAND_ERRORS:
        return COMMAND_ERRORS[err].format(busy=name_of(msg.get("busy")))
    detail = msg.get("detail")
    return sentence(detail) if isinstance(detail, str) and detail.strip() else COMMAND_DEFAULT


def checked_percent(dl):
    """How far verifying has got, 0 to 100, or None when it doesn't say."""
    done, total = (dl or {}).get("checked"), (dl or {}).get("to_check")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in (done, total)) or not total > 0:
        return None
    return max(0, min(100, int(100 * done / total)))


def update_info(rec):
    u = rec.get("update") if isinstance(rec, dict) else None
    return u if isinstance(u, dict) else {}


def is_updating(dl):
    return bool(isinstance(dl, dict) and dl.get("updating"))


def update_resumable(rec):
    p = update_info(rec).get("partial")
    return isinstance(p, dict) and isinstance(p.get("got"), int) and not isinstance(p["got"], bool) \
        and p["got"] > 0


def is_local(rec):
    """True when the game or add-on was uploaded locally over Wi-Fi (local:<id>)."""
    if not isinstance(rec, dict):
        return False
    for k in ("normalized_url", "url"):
        u = rec.get(k)
        if isinstance(u, str) and u.strip():
            return u.strip().lower().startswith("local:")
    return False


def is_updatable(rec):
    if not isinstance(rec, dict):
        return True
    for k in ("normalized_url", "url"):
        u = rec.get(k)
        if isinstance(u, str) and u.strip():
            return u.strip().lower().startswith(("http://", "https://"))
    return True


def progress(dl):
    """(fraction or None, text) for a download in progress."""
    st = (dl or {}).get("state")
    got, total = (dl or {}).get("got") or 0, (dl or {}).get("total")
    if is_updating(dl):
        if st == "connecting":
            return None, "Connecting..."
        if st == "verifying":
            pct = checked_percent(dl)
            if pct is None:
                return 1.0, "Checking the update..."
            return pct / 100, f"Checking the update... {pct}%"
        if st == "downloading":
            if total:
                return max(0.0, min(1.0, got / total)), f"Updating {fmt_size(got)} of {fmt_size(total)}"
            return None, f"Updating {fmt_size(got)}"
        return None, "Starting the update..."
    if st == "connecting":
        return None, "Connecting..."
    if st == "verifying":
        pct = checked_percent(dl)
        if pct is None:
            return 1.0, "Checking the cartridge..."
        return pct / 100, f"Checking the cartridge... {pct}%"
    if st == "downloading":
        if total:
            return max(0.0, min(1.0, got / total)), f"Downloading {fmt_size(got)} of {fmt_size(total)}"
        return None, f"Downloading {fmt_size(got)}"
    return None, "Starting the download..."


def transfer_detail(dl):
    rate = dl.get("rate")
    speed = fmt_size(rate)
    if speed is None:
        return "Measuring download speed…"
    if not rate:
        return "0 bytes/s  ·  Waiting for data"
    detail = f"{speed}/s"
    total = dl.get("total")
    if not total or not fmt_size(total):
        return detail
    seconds = math.ceil(max(0, total - (dl.get("got") or 0)) / rate)
    if seconds >= 3600:
        hours, minutes = divmod(math.ceil(seconds / 60), 60)
        eta = f"{hours} hr {minutes} min" if minutes else f"{hours} hr"
    elif seconds >= 60:
        eta = f"{math.ceil(seconds / 60)} min"
    else:
        eta = f"{seconds} sec"
    return f"{detail}  ·  About {eta} left"


def row_status(dl):
    """A downloading game's tile badge: how far its download has got."""
    d = dl or {}
    upd = is_updating(d)
    if d.get("state") == "downloading" and d.get("total"):
        pct = max(0, min(100, int(100 * (d.get("got") or 0) / d["total"])))
        return f"Updating {pct}%" if upd else f"Downloading {pct}%"
    if d.get("state") == "verifying":
        pct = checked_percent(d)
        return "Checking..." if pct is None else f"Checking {pct}%"
    if d.get("state") == "connecting":
        return "Connecting..."
    return "Updating" if upd else "Downloading"


def status(rec, dl=None):
    """Game info's state: (tone, sentence, detail or None, progress).
    Progress is None unless downloading, then a fraction, or -1 when the
    size isn't known yet."""
    st = state_of(rec, dl)
    ready = "Installed" if is_addon(rec) else "Ready to play"
    if st == "downloading":
        frac, text = progress(dl)
        detail = transfer_detail(dl) if dl and dl.get("state") == "downloading" else None
        return "busy", text, detail, frac if frac is not None else -1.0
    if st == "installed":
        upd = update_info(rec)
        ust = upd.get("state")
        if ust == "checking":
            return "busy", "Checking for updates...", None, -1.0
        if ust == "available":
            ver = upd.get("version")
            sentence = f"Update available ({ver})." if ver else "Update available."
            return "accent", sentence, fmt_size(upd.get("size")), None
        if ust == "paused" or (ust != "failed" and update_resumable(rec)):
            if update_resumable(rec):
                partial = upd["partial"]
                saved = fmt_size(partial["got"])
                total = fmt_size(partial.get("total"))
                detail = f"{saved} of {total} saved" if total else f"{saved} saved"
            else:
                detail = None
            return "dim", "Update paused.", detail, None
        if ust == "up_to_date":
            return "ok", f"{ready}. Up to date.", None, None
        if ust == "unknown":
            return "ok", f"{ready}.", "This server doesn't report updates.", None
        if ust == "failed":
            err = upd.get("error") or {}
            return "bad", f"Update failed: {error_sentence(err)}", error_detail(err), None
        return "ok", f"{ready}.", None, None
    if st == "failed":
        e = error_of(rec, dl) or {}
        return "bad", error_sentence(e), error_detail(e), None
    if st == "unplayable":
        e = error_of(rec, dl) or {}
        return "bad", unplayable_sentence(e), e.get("detail"), None
    e = error_of(rec, dl)
    if e and e.get("kind"):
        # Not installed, with a reason: the store files a game added while
        # offline here rather than under failed.
        return "bad", error_sentence(e), error_detail(e), None
    if resumable(rec):
        partial = rec["partial"]
        saved = fmt_size(partial["got"])
        total = fmt_size(partial.get("total"))
        return "dim", "Download paused", f"{saved} of {total} saved" if total else f"{saved} saved", None
    if dl and dl.get("state") == "cancelled":
        return "dim", "Download paused", None, None
    if is_local(rec):
        if is_addon(rec):
            return "dim", "Not installed. Upload its .cmx file to add it to its game.", None, None
        if has_save(rec):
            return "dim", "Not installed. Its save data is kept for when you upload it again.", None, None
        return "dim", "Not installed. Upload its .cmx file to play.", None, None
    if is_addon(rec):
        return "dim", "Not installed. Download it to add it to its game.", None, None
    if has_save(rec):
        return "dim", "Not installed. Its save data is kept for when you download it again.", None, None
    return "dim", "Not installed. Download it to play.", None, None


def resumable(rec):
    """Part of a cancelled or interrupted download is kept to resume from:
    partial {got, total}, bytes."""
    p = rec.get("partial")
    return isinstance(p, dict) and isinstance(p.get("got"), int) and not isinstance(p["got"], bool) \
        and p["got"] > 0


def kept_size(rec):
    """How much a stopped download kept, for Discard download's question,
    or None."""
    if isinstance(rec, dict) and rec.get("state") == "installed" and update_resumable(rec):
        return fmt_size(update_info(rec)["partial"]["got"])
    return fmt_size(rec["partial"]["got"]) if resumable(rec) else None


def actions(rec, dl=None):
    """What can be done with a game, in order: [(label, command)], spread
    over A on a tile, its Options menu and Game info (console.py's
    option_items and page_actions). Delete is the supervisor's remove: the
    game and its cart, not its save. Discard download deletes what a
    stopped download kept: a Cancel keeps it, to resume. An add-on is
    played from inside its game, and has no save: no Play, no Clear save
    data."""
    st = state_of(rec, dl)
    addon = is_addon(rec)
    out = []
    if st == "installed":
        if not addon:
            out.append(("Play", "play"))
        if is_updatable(rec):
            upd = update_info(rec)
            ust = upd.get("state")
            if update_resumable(rec):
                out.append(("Resume update", "update"))
                out.append(("Discard update", "discard_download"))
            elif ust in ("available", "unknown"):
                out.append(("Update", "update"))
            elif ust == "failed" and upd.get("phase") == "download":
                out.append(("Retry update", "update"))
            elif ust == "checking":
                out.append(("Checking for updates...", "check_update"))
            else:
                out.append(("Check for updates", "check_update"))
    elif st == "downloading":
        out.append(("Pause update" if is_updating(dl) else "Pause download", "cancel_download"))
    elif st == "failed":
        if is_updatable(rec):
            e = error_of(rec, dl) or {}
            out.append(("Resume download" if e.get("kind") == "interrupted" else "Retry", "download"))
    elif st == "not_installed":
        if is_updatable(rec):
            e = error_of(rec, dl)
            if e and e.get("kind"):
                out.append(("Retry", "download"))
            elif resumable(rec):
                out.append(("Resume download", "download"))
            else:
                out.append(("Download", "download"))
    if st in ("failed", "not_installed") and resumable(rec):
        out.append(("Discard download", "discard_download"))
    out.append(("Delete", "remove"))
    if has_save(rec) and not addon:
        out.append(("Clear save data", "clear_save"))
    return out


def sort_games(games):
    """Recently played first, then the most recently added, then by name."""
    return sorted(games, key=lambda g: (-(to_epoch(g.get("last_played")) or 0),
                                        -(to_epoch(g.get("added")) or 0),
                                        display_name(g).lower()))
