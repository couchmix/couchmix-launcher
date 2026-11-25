"""What home, All games and Game info say, worked out from the supervisor's
records. Pure logic, no Qt, so it can be tested anywhere.

A record is what the supervisor's "library" (one per game) or "game" (the
full record) replies carry: id, url, name, state, size, has_save,
last_played, and on the full record the manifest, network endpoints, save
details, the last error and notes. Fields can be missing, since a game that
was never downloaded has no manifest. A download event ({id, state, got,
total, rate, error}, and while verifying how far the check has got:
checked of to_check, bytes) is newer than the record it belongs to while
it lasts. A no_space error says what the download needs and what's free
(need, free, in bytes) when it knows.

The supervisor's library (library/store.py) flattens the manifest into the
record: version, players and endpoints are None or empty until a download
has been validated, and players is None when the manifest's value isn't 1
to 4 (absent already became 1). A game refused at validation or by the
supervisor carries unplayable: {reason, detail, source}; the save is
{state, last_saved}. The older spellings (manifest, gl_stubbed, save.mtime) are read too.
network is the player's answer for the endpoint set identified by
network_policy_hash: "allow", "deny", or None until asked. A committed
answer has a matching network_grant_hash.
"""

import datetime
import math
import time
import urllib.parse

ACTIVE = ("connecting", "downloading", "verifying")
NOT_PROVIDED = "Not provided"
NOT_KNOWN = "Not known until it's downloaded"

# One sentence per download error kind (MILESTONE_003's list).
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
}
ERROR_DEFAULT = "The download didn't work."

# Why a game is unplayable: refused at validation (the validator's reason),
# or by the supervisor. The detail line under it gives the specifics.
_DAMAGED = "This cartridge is damaged or incomplete."
UNPLAYABLE = {
    "format_unsupported": "This cartridge is in a format this console doesn't play.",
    "runtime_unsupported": "This game was built for a different version of this console's software.",
    "bad_exec": "This cartridge doesn't say how to start the game.",
    "bad_env": "This game asks for settings this console doesn't allow.",
    "bad_elf": "This game isn't built for this console.",
    "static_binary": "This game is built in a way this console doesn't run.",
    "no_present": "This game draws its picture in a way this console doesn't support.",
    "bad_tree": "This cartridge has files in it that this console doesn't accept.",
    "save_too_large": "This game needs more save space than it's allowed.",
    "missing_library": "This game needs software this console doesn't have.",
    "jail_failed": "This console couldn't set up the sandbox games run in.",
    "invalid_cart": ERRORS["invalid_cart"],
    "memory_over_budget": "This game needs more memory than this console has.",
    "too_large": ERRORS["too_large"],
    # One file over its cap: with the caps raised (2026-10-07), the usual
    # one, and not the same as a game that's too big, which a small cart
    # can't be.
    "file_too_large": "A file in this game is too big for this console to load.",
    "manifest_damaged": _DAMAGED,
    "zip_damaged": _DAMAGED,
    "not_a_zip": ERRORS["invalid_cart"],
    "missing": _DAMAGED,
    "zip_ambiguous": "This cartridge is packed in a way this console doesn't accept.",
    "zip_unsupported": "This cartridge is packed in a way this console doesn't accept.",
    "cart_changed": "The installed copy changed on disk, so it was taken out. Download it again.",
}
UNPLAYABLE_DEFAULT = "This game can't run on this console."

# What "add" can be refused for: the store answers error "bad_url" with one
# of these reasons. invalid_url and unsupported_scheme are older spellings.
ADD_ERRORS = {
    "invalid_url": "That isn't a web address. It should start with https://.",
    "unsupported_scheme": "Only http and https addresses work.",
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
    "not_downloading": "It isn't downloading anymore.",
    "downloading": "It's downloading. Cancel the download first.",
    "no_such_game": "That game isn't in the library anymore.",
    "disk_error": "The console couldn't write to its storage.",
    "policy_changed": "The game's requested connections changed. Review them before choosing again.",
    "network_save_failed": "The network choice couldn't be saved. Try again.",
    "network_pending": "The console is still saving the network choice.",
}
COMMAND_DEFAULT = "That didn't work. Try again."

# Before the first Play of a game that asks for connections. B leaves the
# question without changing a choice; Play offline is an explicit answer.
NET_ASK = ("Let {name} use the network?",
           "Requested connections:\n{endpoints}\nYou can change this in Game info.")

# Delete is the supervisor's "remove": the game and its cart go, its save
# stays (milestone 015: one Delete for Uninstall and Remove from library).
# Discard download deletes what a stopped download kept to resume from;
# {size} is how much (the console's words, DISCARD_SIZE).
CONFIRM = {
    "clear_save": ("Clear the save data for {name}?",
                   "The game will start over the next time you play it.", "Clear save data"),
    "remove": ("Delete {name}?",
               "Its save data is kept, so adding it again picks up where you left off.", "Delete"),
    "discard_download": ("Discard the download of {name}?",
                         "{size}Downloading it again starts from the beginning.", "Discard"),
}
DISCARD_SIZE = "It's {size} so far. "


# ── small formatters ──

def to_epoch(v):
    """Seconds since the epoch, from a number or an ISO 8601 string."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, str):
        try:
            return datetime.datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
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
    """Game info's Played (milestone 016): the supervisor's playtime_s, the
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

def manifest(rec):
    m = rec.get("manifest")
    return m if isinstance(m, dict) else {}


def known(rec):
    """Has the cart been read? Before its first download nothing from the
    manifest is known, which isn't the same as the manifest leaving it out.
    The store's records carry version and players as None from the moment
    a game is added, so it's a value, or a validation result, that counts,
    not the key."""
    if isinstance(rec.get("manifest"), dict) or isinstance(rec.get("validation"), dict):
        return True
    return any(rec.get(k) is not None for k in ("version", "players")) or bool(endpoints(rec))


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
    return stem[:-4] if stem.lower().endswith(".cmx") else stem


def display_name(rec):
    for name in (rec.get("name"), manifest(rec).get("name")):
        if isinstance(name, str) and name.strip():
            return name.strip()
    return url_stem(rec.get("url") or rec.get("normalized_url")) or "Untitled game"


def version_text(rec):
    v = rec.get("version")
    if v is None:
        v = manifest(rec).get("version")
    if isinstance(v, (str, int, float)) and not isinstance(v, bool) and str(v).strip():
        return str(v).strip()
    return NOT_PROVIDED if known(rec) else NOT_KNOWN


def players_text(rec):
    if not known(rec):
        return NOT_KNOWN
    if "players" in rec:
        # The supervisor's reading: absent already became 1, and None means
        # the manifest says something other than 1 to 4.
        p = rec["players"]
    else:
        p = manifest(rec).get("players", 1)
        if p is None:
            p = 1  # absent means one player (the spec's default)
    if isinstance(p, bool) or not isinstance(p, int) or not 1 <= p <= 4:
        return NOT_PROVIDED
    return "1 player" if p == 1 else f"Up to {p} players"


def is_moonlight(rec):
    return isinstance(rec, dict) and isinstance(rec.get("source"), dict) and rec["source"].get("kind") == "moonlight"


def moonlight_source(rec):
    return rec["source"] if is_moonlight(rec) else {}


RUNTIME_LABELS = {
    "couchmix-1": "Cartridge",
    "libretro-gb": "GB",
    "libretro-gbc": "GBC",
    "libretro-gba": "GBA",
    "libretro-nes": "NES",
    "libretro-snes": "SNES",
    "libretro-genesis": "Genesis",
    "libretro-arcade": "Arcade",
    "libretro-ps1": "PS1",
    "libretro-n64": "N64",
    "libretro-dreamcast": "Dreamcast",
    "libretro-scummvm": "ScummVM",
    "libretro-dosbox": "DOS",
    "tic80": "TIC-80",
    "love": "LÖVE",
    "web-html5": "HTML5",
    "godot-4": "Godot 4",
    "ruffle-swf": "Flash",
    "portmaster": "PortMaster",
    "moonlight": "Stream",
}


def runtime_badge(rec, include_host=True):
    if not isinstance(rec, dict):
        return None
    if is_moonlight(rec):
        host = moonlight_source(rec).get("host_name")
        if include_host and isinstance(host, str) and host.strip():
            return f"Stream · {host.strip()}"
        return "Stream"
    ad = rec.get("adapter")
    if isinstance(ad, str) and ad in RUNTIME_LABELS:
        return RUNTIME_LABELS[ad]
    rt = rec.get("runtime")
    if isinstance(rt, str):
        if rt == "couchmix-1":
            return "Cartridge"
        label = {
            "couchmix-libretro": "Homebrew",
            "couchmix-tic80": "TIC-80",
            "couchmix-love": "LÖVE",
            "couchmix-web": "HTML5",
            "couchmix-godot": "Godot",
            "couchmix-ruffle": "Flash",
            "couchmix-portmaster": "PortMaster",
            "couchmix-moonlight": "Stream",
        }.get(rt)
        if label:
            return label
    rl = rec.get("runtime_label")
    return rl if isinstance(rl, str) and rl else None


def size_text(rec, dl=None):
    if is_moonlight(rec):
        return NOT_PROVIDED
    s = fmt_size(rec.get("size"))
    if s:
        return s
    if dl and fmt_size(dl.get("total")):
        return fmt_size(dl["total"])
    return NOT_KNOWN


def endpoints(rec):
    """Validated display fields. Policy identity always comes from the server."""
    values = rec.get("endpoints")
    if values is None:
        net = manifest(rec).get("net")
        values = net.get("endpoints") if isinstance(net, dict) else None
    if not isinstance(values, list):
        return []
    return [dict(host=x["host"], port=x["port"], proto=x["proto"])
            for x in values[:16] if isinstance(x, dict) and isinstance(x.get("host"), str)
            and 0 < len(x["host"]) <= 253 and type(x.get("port")) is int
            and 1 <= x["port"] <= 65535 and x.get("proto") in ("tcp", "udp")]


def endpoint_labels(rec):
    return [f'{x["host"]}:{x["port"]} ({x["proto"].upper()})' for x in endpoints(rec)]


def endpoint_pages(rec):
    """Every requested connection is reachable without clipping long hosts."""
    pages, page, length = [], [], 0
    for label in endpoint_labels(rec):
        if page and (len(page) == 3 or length + len(label) > 210):
            pages.append(page)
            page, length = [], 0
        page.append(label)
        length += len(label)
    return pages + ([page] if page else [])


def network_choice(rec):
    """A choice applies only to the endpoint set the player reviewed."""
    v = rec.get("network")
    policy = rec.get("network_policy_hash")
    return v if v in ("allow", "deny") and policy and rec.get("network_grant_hash") == policy else None


def wants_network(rec):
    """The server supplies both requested endpoints and their policy identity."""
    return ("network" in rec and bool(endpoints(rec)) and isinstance(rec.get("network_policy_hash"), str)
            and bool(rec["network_policy_hash"]) and rec.get("state") != "unplayable")


def asks_first(rec):
    """Play asks before it launches: nobody has said yes or no yet."""
    return wants_network(rec) and network_choice(rec) is None


def network_use_text(rec):
    return {"allow": "Allowed", "deny": "Not allowed. It plays offline."}.get(
        network_choice(rec), "Asks the first time you play")


def save_state(rec):
    """(none | saved | cleared, when it was saved or None)."""
    def first(d, *keys):
        return next((d[k] for k in keys if d.get(k) is not None), None)

    s = rec.get("save")
    if isinstance(s, dict):
        state = s.get("state")
        when = to_epoch(first(s, "last_saved", "mtime", "saved_at"))
    else:
        state = rec.get("save_state")
        when = to_epoch(first(rec, "last_saved", "save_mtime", "saved_at"))
    if state not in ("none", "saved", "cleared"):
        if rec.get("has_save"):
            state = "saved"
        elif rec.get("save_cleared"):
            state = "cleared"
        else:
            state = "none"
    return state, when


def save_fact(rec, now=None):
    """Game info's Save data: when it was last written, or Cleared; None
    when there's none, and the fact is left out. Streamed games live on the PC."""
    if isinstance(rec, dict) and (rec.get("no_local_saves") or is_moonlight(rec)):
        return "Saves live on your PC"
    state, when = save_state(rec)
    if state == "saved":
        return f"Last written {fmt_ago(when, now)}" if when else "On this console"
    return "Cleared" if state == "cleared" else None


def has_save(rec):
    if isinstance(rec, dict) and (rec.get("no_local_saves") or is_moonlight(rec)):
        return False
    return save_state(rec)[0] == "saved"


def stubbed_gl(rec):
    """GL functions the cart imports that the runner only stubs."""
    v = rec.get("validation") if isinstance(rec.get("validation"), dict) else {}
    meta = v.get("meta") if isinstance(v.get("meta"), dict) else {}
    for s in (rec.get("stubbed_gl"), rec.get("gl_stubbed"), v.get("gl_stubbed"), meta.get("stubbed_gl")):
        if isinstance(s, list) and s:
            return [str(x) for x in s]
    return []


def _sentence(s):
    s = s.strip()
    if not s:
        return s
    s = s[0].upper() + s[1:]
    return s if s[-1] in ".!?" else s + "."


def notes(rec):
    """The notes under the game's facts. The supervisor's own notes come
    first, as sentences; the stubbed-GL note is the launcher's wording,
    and replaces the supervisor's version of it."""
    stubs = stubbed_gl(rec)
    out = []
    for n in rec.get("notes") if isinstance(rec.get("notes"), list) else []:
        n = str(n) if n else ""
        if n and not any(name in n for name in stubs):
            out.append(_sentence(n))
    if stubs:
        shown = ", ".join(stubs[:4]) + (f" and {len(stubs) - 4} more" if len(stubs) > 4 else "")
        out.append(f"Some graphics calls it uses are only stubs here ({shown}), "
                   "so parts of it may not draw.")
    # Plain http if it was asked for, or if a redirect went there (urllib
    # follows https -> http without a word).
    def scheme(k):
        return split_url(rec.get(k)).scheme.lower()
    if scheme("url") == "http":
        out.append("Its address is plain http, which isn't secure.")
    elif scheme("final_url") == "http" or rec.get("not_secure") or rec.get("insecure"):
        out.append("It was downloaded over plain http, which isn't secure.")
    return out


# ── state, progress and errors ──

def state_of(rec, dl=None):
    """The game's state, letting a newer download event win."""
    st = rec.get("state") or "not_installed"
    if dl and dl.get("state") in ACTIVE:
        return "downloading"
    if st == "downloading" and dl:
        return {"installed": "installed", "needs_data": "needs_data", "failed": "failed",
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
    if isinstance(e, dict):
        return e
    if isinstance(e, str):
        return {"kind": e, "detail": rec.get("detail")}
    if rec.get("reason"):
        return {"kind": rec["reason"], "detail": rec.get("detail")}
    return None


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
    return _sentence(detail) if isinstance(detail, str) and detail.strip() else COMMAND_DEFAULT


def checked_percent(dl):
    """How far verifying has got, 0 to 100, or None when it doesn't say."""
    done, total = (dl or {}).get("checked"), (dl or {}).get("to_check")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in (done, total)) or not total > 0:
        return None
    return max(0, min(100, int(100 * done / total)))


def progress(dl):
    """(fraction or None, text) for a download in progress."""
    st = (dl or {}).get("state")
    got, total = (dl or {}).get("got") or 0, (dl or {}).get("total")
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


def row_status(rec, dl=None):
    """The library row's right-hand label and its tone (ok, busy, bad, dim)."""
    st = state_of(rec, dl)
    if st == "downloading":
        d = dl or {}
        if d.get("state") == "downloading" and d.get("total"):
            pct = max(0, min(100, int(100 * (d.get("got") or 0) / d["total"])))
            return f"Downloading {pct}%", "busy"
        if d.get("state") == "verifying":
            pct = checked_percent(d)
            return ("Checking..." if pct is None else f"Checking {pct}%"), "busy"
        if d.get("state") == "connecting":
            return "Connecting...", "busy"
        return "Downloading", "busy"
    if st == "installed":
        return "Installed", "ok"
    if st == "needs_data":
        return "Needs game files", "busy"
    if st == "failed":
        e = error_of(rec, dl) or {}
        return ("Download interrupted" if e.get("kind") == "interrupted" else "Download failed"), "bad"
    if st == "unplayable":
        return "Can't be played", "bad"
    return "Not installed", "dim"


def status(rec, dl=None, now=None):
    """Game info's state: (tone, sentence, detail or None, progress).
    Progress is None unless downloading, then a fraction, or -1 when the
    size isn't known yet."""
    st = state_of(rec, dl)
    if st == "downloading":
        frac, text = progress(dl)
        detail = transfer_detail(dl) if dl and dl.get("state") == "downloading" else None
        return "busy", text, detail, frac if frac is not None else -1.0
    if st == "installed":
        return "ok", "Ready to play.", None, None
    if st == "needs_data":
        return "busy", "Needs game files.", None, None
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
    return fmt_size(rec["partial"]["got"]) if resumable(rec) else None


def is_downloadable(rec):
    if not isinstance(rec, dict):
        return True
    src = rec.get("source")
    if isinstance(src, dict) and src.get("kind") in ("moonlight", "lan_drop"):
        return False
    return True


def actions(rec, dl=None):
    """The old game page's buttons, in order: [(label, command)]. Since
    milestone 014 they're spread over A on a tile, its Options menu and Game
    info (console.py's option_items and page_actions). Delete (the
    supervisor's remove: the game and its cart, not its save) took the place
    of Uninstall and Remove from library in milestone 015. Discard download
    deletes what a stopped download kept: a Cancel keeps it, to resume."""
    st = state_of(rec, dl)
    can_download = is_downloadable(rec)
    out = []
    if st == "installed":
        out.append(("Play", "play"))
    elif st == "downloading":
        out.append(("Pause download", "cancel_download"))
    elif st == "failed" and can_download:
        e = error_of(rec, dl) or {}
        out.append(("Resume download" if e.get("kind") == "interrupted" else "Retry", "download"))
    elif st == "not_installed" and can_download:
        e = error_of(rec, dl)
        if e and e.get("kind"):
            out.append(("Retry", "download"))
        elif resumable(rec):
            out.append(("Resume download", "download"))
        else:
            out.append(("Download", "download"))
    if st in ("failed", "not_installed") and resumable(rec):
        out.append(("Discard download", "discard_download"))
    if wants_network(rec):
        # The one that changes the answer; both until there is one.
        if network_choice(rec) != "allow":
            out.append(("Allow network", "allow_network"))
        if network_choice(rec) != "deny":
            out.append(("Deny network", "deny_network"))
    out.append(("Delete", "remove"))
    if has_save(rec):
        out.append(("Clear save data", "clear_save"))
    out.append(("Back", "back"))
    return out


def sort_games(games):
    """Recently played first, then the most recently added, then by name."""
    return sorted(games, key=lambda g: (-(to_epoch(g.get("last_played")) or 0),
                                        -(to_epoch(g.get("added")) or 0),
                                        display_name(g).lower()))
