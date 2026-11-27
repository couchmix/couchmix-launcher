#!/usr/bin/env python3
"""A stand-in supervisor for the launcher's library screens.

Speaks MILESTONE_003's socket protocol (add, library, game, download,
cancel_download, uninstall, remove, clear_save, storage, and
launch by game ID) with canned games and simulated downloads, so the launcher can be run
and screenshotted in the Docker sim without the real library, fetch worker
or jail. Nothing touches the network or the disk.


  python3 tests/fake_library_supervisor.py [--socket PATH] [--carts DIR] [--seed demo|empty|design]

The design seed is the library the milestone 014 mockups draw.

What a download does depends on its URL, so a test can ask for any outcome:
  .../fail-<kind>/...  fails with that error kind (not_found, offline, ...);
                       no_space and interrupted fail partway through
  ...slow...           a tenth of the speed
  ...runtime2...       downloads, then is refused: built for runtime couchmix-2
  ...nosize...         no Content-Length, so progress has no total
  not ending in .cmx   not_a_cart
  anything else        installs

Also like the real supervisor: list (dev carts in --carts), status,
set_pads, reset_failures, sync_log, pads_ready (taken, and nothing
waits for it), launch {cart} or {game}, home, resume,
pad_lost (pauses a running game and says so, as couchmix-input's does), quit,
force_quit, restart, hold_raise and cleared (how each game was raised goes
in raises: "first_frame", or "cleared" after a hold), and refocus (the
state each came in goes in refocused). A launched game
"runs" for --play-seconds, writes a save and exits; a restart saves, then
launches it again. Fake
only: {"cmd": "fake", "op": "event", "event": {...}} broadcasts any event,
{"cmd": "fake", "op": "seed", "seed": "demo"} resets the library, and
{"cmd": "fake", "op": "launch_seconds", "seconds": 3} sets --launch-seconds
(a slow start shows the launcher's starting screen), and
{"cmd": "fake", "op": "quit_seconds", "seconds": 2} makes a quit take that
long, the game refusing a resume meanwhile, as the real one does.

Profiles (milestone 017) as the real one has them: profiles, add_profile,
edit_profile, set_profile (refused with a game) and delete_profile, each
change broadcast as a "profiles" event; the seed's last played, playtime
and saves are the first profile's, and another starts with none.
{"cmd": "fake", "op": "profiles", "profiles": [...], "active": id} sets
them all at once, as if from before the launcher started.
"""

import argparse
import hashlib
import json
import os
import re
import secrets
import selectors
import socket
import sys
import threading
import time
import urllib.parse

_CONSOLE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _CONSOLE_DIR not in sys.path:
    sys.path.insert(0, _CONSOLE_DIR)

KINDS = ("offline", "host_not_found", "publisher_unavailable", "not_found", "access_denied",
         "secure_connection_failed", "too_many_redirects", "not_a_cart", "too_large",
         "no_space", "interrupted", "invalid_cart")
RETRYABLE = ("offline", "host_not_found", "publisher_unavailable", "interrupted", "no_space",
             "secure_connection_failed")
DETAILS = {
    "offline": "no network route",
    "host_not_found": "DNS lookup failed",
    "publisher_unavailable": "HTTP 503 from the server",
    "not_found": "HTTP 404",
    "access_denied": "HTTP 403",
    "secure_connection_failed": "certificate verify failed",
    "too_many_redirects": "more than 5 redirects",
    "not_a_cart": "the server sent text/html",
    "too_large": "the cartridge is 20 GiB; the limit is 16 GiB",
    "no_space": "needs 2.4 GiB more and 256 MiB kept free; 1.9 GiB is free",
    "interrupted": "the connection closed early",
    "invalid_cart": "built for runtime couchmix-2; this console has couchmix-godot",
}
SPEED = 2_000_000  # bytes a second


class FakeError(Exception):
    pass


def normalize(url):
    """Just enough of MILESTONE_003's rules for the fake: http or https, a
    host, lowercase scheme and host, no fragment, "/" for an empty path."""
    try:
        u = urllib.parse.urlsplit(url.strip())
        u.port  # raises on a port that isn't a number
    except ValueError as e:
        raise FakeError("bad_host", f"can't read the address: {e}")
    if u.scheme.lower() not in ("http", "https"):
        raise FakeError("bad_scheme", f"{u.scheme or 'no'} scheme")
    if not u.hostname or u.username or u.password:
        raise FakeError("bad_host", "no host, or a user name in it")
    return urllib.parse.urlunsplit((u.scheme.lower(), u.netloc.lower(), u.path or "/", u.query, ""))


def game_id(url):
    return hashlib.sha256(normalize(url).encode()).hexdigest()[:16]


def pretty(url):
    """A manifest name for a downloaded game: its file name, tidied."""
    stem = urllib.parse.urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
    stem = re.sub(r"\.cmx$", "", stem, flags=re.I)
    return " ".join(w.capitalize() for w in re.split(r"[-_.]+", stem) if w) or "Untitled"


# The games the milestone 014 mockups draw (docs/design/), recently played
# first, with the mockups' ids (the name, lowercased and dashed), so their
# covers come out the same: for comparing the launcher with them.
DESIGN = [
    ("Breakout", 1, ["arcade"]),
    ("Planetoid", 1, ["arcade", "indie"]),
    ("Snowline", 1, ["platformer", "indie"]),
    ("Mansion", 1, ["adventure"]),
    ("Pathfinder", 1, ["adventure"]),
    ("Exolon", 1, ["arcade", "action"]),
    ("Pixelcrypt", 1, ["platformer", "indie"]),
    ("Sub Strike", 1, ["arcade"]),
    ("Unit 4", 2, ["action"]),
    ("Blocks4", 2, ["puzzle", "casual"]),
    ("Columns", 2, ["puzzle"]),
]


def design_seed(now):
    """The mockups' library: every game installed but Snowline, which
    stays at 35% downloaded."""
    out = {}
    for i, (name, players, tags) in enumerate(DESIGN):
        gid = re.sub(r"\s+", "-", name.lower())
        url = f"https://design.example/{gid}.cmx"
        g = dict(id=gid, bundled_art=gid, url=url, normalized_url=normalize(url), name=name, version="1.0", size=4_000_000,
                 players=players, tags=tags, state="installed", has_cart=True,
                 added=now - 30 * 86400, last_played=now - 60 * (i + 1))
        g["manifest"] = manifest_of(name, "1.0", players)
        if name == "Snowline":
            g.update(state="downloading", has_cart=False,
                     _plan={"speed": 0, "total": 20_000_000, "got": 7_000_000})
        out[gid] = g
    return out


def manifest_of(name, version, players):
    return {"couchmix": 1, "name": name, "version": version, "players": players, "payload": "payload/game.pck",
            "runtime": "couchmix-godot", "adapter": "godot-4"}


def seed(kind):
    now = time.time()
    if kind == "design":
        return design_seed(now)
    if kind != "demo":
        return {}
    games = [
        dict(url="https://github.com/example/probe/releases/download/v0.1.0/probe.cmx",
             name="Probe", version="0.1.0", size=37_412, players=1,
             state="installed", has_cart=True, added=now - 3 * 86400, last_played=now - 3600, playtime_s=12030,
             save={"state": "saved", "last_saved": now - 1200, "bytes": 4096}),
        dict(url="https://github.com/example/blocks/releases/download/v2.4.1/blocks-party.cmx",
             name="Blocks Party", version="2.4.1", size=18_900_000, players=4,
             state="installed", has_cart=True,
             added=now - 2 * 86400),
        dict(url="https://github.com/example/hello-gl/raw/main/hello_gl.cmx",
             name="Hello GL", version="0.1.0", size=210_000, players=1,
             state="installed", has_cart=True, added=now - 6 * 86400, last_played=now - 2 * 86400, playtime_s=2710),
        dict(url="https://github.com/example/starfield/releases/download/v1.2/starfield-racer.cmx",
             state="downloading", added=now - 300, _plan={"speed": 250_000, "total": 48_000_000,
                                                          "got": 16_800_000}),
        dict(url="https://example.com/games/missing.cmx", state="failed", added=now - 3600,
             error={"kind": "not_found", "retryable": False, "detail": "HTTP 404 from example.com"}),
        dict(url="https://lantern.example/keep/lantern-keep.cmx", name="Lantern Keep",
             version="1.0.2", size=5_100_000, players=2, state="not_installed",
             has_cart=False, added=now - 9 * 86400, last_played=now - 3 * 86400,
             save={"state": "saved", "last_saved": now - 3 * 86400, "bytes": 18_204}),
        dict(url="https://github.com/example/neon/releases/download/v2.0.0/neon-drift.cmx",
             name="Neon Drift", version="2.0.0", size=9_800_000, players=2,
             state="unplayable", has_cart=False, added=now - 86400,
             error={"kind": "invalid_cart", "retryable": False, "reason": "runtime_unsupported",
                    "detail": DETAILS["invalid_cart"]},
             unplayable={"reason": "runtime_unsupported", "source": "validation",
                         "detail": DETAILS["invalid_cart"]}),
        dict(url="http://192.168.1.20:8000/knights.cmx",
             name="The Extraordinarily Long-Named Adventure of the Couch Potato Knights",
             version="0.9.0-beta.3+build.2026.10.02", size=61_200_000, players=2,
             state="installed", has_cart=True, added=now - 12 * 86400, last_played=now - 5 * 86400,
             save={"state": "cleared", "last_saved": None}),
        dict(url="https://github.com/example/savehog/releases/download/v1/save-hog.cmx",
             name="Save Hog", version="1.0.0", size=880_000, players=1,
             state="installed", has_cart=True, added=now - 4 * 86400, _launch="save_too_large"),
    ]
    out = {}
    for g in games:
        g["id"] = game_id(g["url"])
        g["bundled_art"] = urllib.parse.urlsplit(g["url"]).path.rsplit("/", 1)[-1][:-4].replace("_", "-")
        g["normalized_url"] = normalize(g["url"])
        if "version" in g:
            g["manifest"] = manifest_of(g.get("name"), g["version"], g["players"])
        out[g["id"]] = g
    return out


class Fake:
    def __init__(self, args):
        self.args = args
        self.lock = threading.RLock()
        self.clients = []
        self.games = seed(args.seed)
        self.kept_saves = {}  # id -> save, for games removed from the library
        self.cancels = {}  # id -> Event, for downloads in progress
        self.progress = {}  # id -> the last download event
        self.state = "idle"
        self.running = None  # (id or None, cart or None, deadline)
        self.loaded = False  # said "loaded" for the game launching
        self.launches = []  # game ids or carts, for tests
        self.slots = {}
        self.raise_hold = False  # hold_raise for the game launching
        self.raise_pending = False  # first frame out, waiting for "cleared"
        self.raises = []  # how each game was raised: "first_frame" or "cleared"
        self.refocused = []  # the state at each "refocus"
        self.quit_seconds = 0.0  # how long a quit takes to end the game (the fake op)
        self.front_since = None  # when the game in front began running (playtime)
        self.quit_at = None  # when the quit under way ends it
        self.studio_state = {
            "linked": False,
            "active_provider": None,
            "providers": [
                {"id": "claude", "label": "Claude", "linked": False, "mode": "none", "detail": "Not linked", "key_hint": ""},
                {"id": "codex", "label": "OpenAI Codex", "linked": False, "mode": "none", "detail": "Not linked", "key_hint": ""},
                {"id": "openrouter", "label": "OpenRouter", "linked": False, "mode": "none", "detail": "Not linked", "key_hint": ""},
            ],
            "templates": [
                {"id": "arena_3d", "name": "3D Arena Brawler", "players": 4, "dimension": "3D"},
                {"id": "arcade_2d", "name": "2D Neon Arcade", "players": 2, "dimension": "2D"},
                {"id": "party_4p", "name": "4P Couch Party", "players": 4, "dimension": "3D"},
            ],
            "active_job": None,
            "recent_projects": [],
            "parked": False,
            "catalog_configured": False,
            "catalog_url": "",
        }
        self.catalog_games = []
        self.takedowns = set()  # catalog ids the catalog took down (store.catalog_removed)
        self.catalog_saved_url = ""  # set_catalog_url's, as store's catalog.json
        self.play_after_install = set()  # catalog_install launch=True, still downloading
        self.remix_option_requests = []  # (game_id, installed) per studio_remix_options, for tests
        self.remixes = []  # each studio_remix accepted, for tests
        self.lan_drop_active = False
        self.lan_drop_url = ""
        self.lan_drop_mode = "drop"
        # Profiles (milestone 017), as the real one keeps them: the first is
        # the seed's (its games' last_played, playtime_s and save); another
        # profile's are in each game's "_by", so its recent order and saves
        # are its own.
        self.profiles = [{"id": "default", "name": "Player 1", "avatar": secrets.randbelow(32)}]
        self.active = "default"
        self.profile_seq = 0
        for gid, g in self.games.items():
            if g["state"] == "downloading":
                self.start_download(gid)
        threading.Thread(target=self.ticker, daemon=True).start()

    # ── client I/O ──
    def broadcast(self, msg):
        line = (json.dumps(msg) + "\n").encode()
        with self.lock:
            for c in list(self.clients):
                try:
                    c.sendall(line)
                except OSError:
                    self.clients.remove(c)

    def changed(self):
        self.broadcast({"event": "library_changed"})

    # ── records ──
    def mine(self, g):
        """The active profile's last_played, playtime_s and save for g:
        the record's own for the first profile, else its "_by" entry."""
        if self.active == "default":
            return g
        return g.setdefault("_by", {}).setdefault(self.active, {})

    def summary(self, g):
        keep = ("id", "bundled_art", "url", "name", "state", "size", "added", "players", "tags", "error", "unplayable",
                "partial")
        out = {k: g[k] for k in keep if k in g}
        p = self.mine(g)
        out.update({k: p[k] for k in ("last_played", "playtime_s") if k in p})
        out["has_save"] = (p.get("save") or {}).get("state") == "saved"
        out["catalog_removed"] = self.catalog_removed(g)
        return out

    def catalog_removed(self, g):
        return bool(g.get("catalog_id")) and g["catalog_id"] in self.takedowns

    def catalog_config(self):
        url = self.catalog_saved_url
        return {"ok": True, "catalog_url": url, "source": "setting" if url else "none", "saved_url": url,
                "configured": bool(url), "secure": not url.startswith("http:")}

    def full(self, g):
        out = {k: v for k, v in g.items() if not k.startswith("_")}
        p = self.mine(g)
        for k in ("last_played", "playtime_s", "save"):
            out.pop(k, None)
            if k in p:
                out[k] = p[k]
        out["has_save"] = (p.get("save") or {}).get("state") == "saved"
        out["catalog_removed"] = self.catalog_removed(g)
        out.setdefault("save", {"state": "none", "last_saved": None})
        out["save_path"] = f"/home/couch/couchmix/saves/{self.active}/{g['id']}"  # a directory, the game's /save
        if g["id"] in self.progress and g["state"] == "downloading":
            out["download"] = self.progress[g["id"]]
        return out

    # ── downloads ──
    def plan(self, g):
        url = g["url"]
        # 2 to 12 MB, the same for the same URL: a few seconds at SPEED.
        n = int(g["id"][:2], 16) if re.fullmatch(r"[0-9a-f]{2}", g["id"][:2]) else 0  # the design seed's aren't hex
        p = {"speed": SPEED, "total": 2_000_000 + n * 40_000, "got": 0, "fail": None}
        p.update(g.get("_plan") or {})
        m = re.search(r"fail-([a-z_]+)", url)
        if m and m.group(1) in KINDS:
            p["fail"] = m.group(1)
        elif not urllib.parse.urlsplit(url).path.lower().endswith(".cmx"):
            p["fail"] = "not_a_cart"
        if "slow" in url:
            p["speed"] //= 10
        if "nosize" in url:
            p["total"] = None
        p["got"] = max(p["got"], g.get("_got", 0))  # resume after an interruption
        return p

    def emit(self, gid, state, got=0, total=None, rate=None, error=None, **more):
        ev = {"event": "download", "id": gid, "state": state, "got": got, "total": total,
              "rate": rate, "error": error, **more}
        with self.lock:
            self.progress[gid] = ev
        self.broadcast(ev)

    def start_download(self, gid):
        cancel = threading.Event()
        self.cancels[gid] = cancel
        self.games[gid]["state"] = "downloading"
        self.games[gid].pop("error", None)
        self.games[gid].pop("unplayable", None)
        threading.Thread(target=self.download, args=(gid, cancel), daemon=True).start()

    def download(self, gid, cancel):
        g = self.games[gid]
        p = self.plan(g)
        total = p["total"]
        self.emit(gid, "connecting")
        if cancel.wait(0.8):
            return self.finish(gid, "cancelled")
        fail = p["fail"]
        if fail and fail not in ("no_space", "interrupted", "invalid_cart", "too_large"):
            return self.finish(gid, "failed", fail)
        if fail == "too_large":
            return self.finish(gid, "failed", fail)
        got = p["got"]
        size = total or 6_500_000
        stop_at = size * 0.6 if fail in ("no_space", "interrupted") else None
        while got < size:
            if cancel.wait(0.25):
                self.keep_part(g, got, total)  # as the store does: Resume picks it up
                return self.finish(gid, "cancelled")
            got = min(size, got + p["speed"] // 4)
            self.emit(gid, "downloading", got, total, p["speed"])
            if stop_at and got >= stop_at:
                if fail == "interrupted":
                    self.keep_part(g, got, total)
                else:
                    g["_got"] = 0
                return self.finish(gid, "interrupted" if fail == "interrupted" else "failed", fail)
        # The check reads the whole file: checked of to_check, as the
        # worker says it.
        for checked in (0, got // 2, got):
            self.emit(gid, "verifying", got, total, checked=checked, to_check=got)
            if cancel.wait(0.27):
                self.keep_part(g, got, total)
                return self.finish(gid, "cancelled")
        if "runtime2" in g["url"] or fail == "invalid_cart":
            g.update(state="unplayable", size=got, has_cart=False,
                     manifest={**manifest_of(g.get("name") or pretty(g["url"]), None, 1), "runtime": "couchmix-2"})
            g["name"] = g["manifest"]["name"]
            # As the store files a validation refusal: the download's error
            # says invalid_cart, unplayable says why.
            g["error"] = {"kind": "invalid_cart", "retryable": False, "reason": "runtime_unsupported",
                          "detail": DETAILS["invalid_cart"]}
            g["unplayable"] = {"reason": "runtime_unsupported", "detail": DETAILS["invalid_cart"],
                               "source": "validation"}
            return self.finish(gid, "failed", keep_state=True, error=g["error"])
        g.update(state="installed", size=got, has_cart=True)
        g.setdefault("name", pretty(g["url"]))
        g.setdefault("version", "1.0.0")
        g.setdefault("players", 1)
        g["manifest"] = manifest_of(g["name"], g["version"], g["players"])
        g.pop("_got", None)
        g["partial"] = None
        self.finish(gid, "installed", total=got)
        if gid in self.play_after_install:
            self.play_after_install.discard(gid)
            self.studio_launch(gid)

    def studio_launch(self, gid):
        """As the store asks the supervisor to start a game it installed or
        built (request_studio_launch): the launcher starts it."""
        self.broadcast({"event": "studio_launch", "game_id": gid})

    @staticmethod
    def keep_part(g, got, total):
        """What a stopped download kept, to resume (the store's partial)."""
        g["_got"] = got
        g["partial"] = {"got": got, "total": total}

    def finish(self, gid, state, kind=None, keep_state=False, total=None, error=None):
        g = self.games.get(gid)
        self.cancels.pop(gid, None)
        if kind and not error:
            error = {"kind": kind, "retryable": kind in RETRYABLE, "detail": DETAILS.get(kind)}
            if kind == "no_space":  # what the worker adds: bytes still to come plus the reserve, and free
                error.update(need=2_840_000_000, free=2_040_000_000)
        if g and not keep_state:
            if state in ("failed", "interrupted"):
                g["state"] = "failed"
                g["error"] = error
            elif state == "cancelled":
                g["state"] = "installed" if g.get("has_cart") else "not_installed"
        self.emit(gid, state, total or 0, total, None, error)
        with self.lock:
            self.progress.pop(gid, None)
        self.changed()

    # ── the pretend game ──
    def set_state(self, state):
        if state != "launching":
            self.raise_hold = False
        self.add_playtime(state)
        self.state = state
        gid, cart, _ = self.running or (None, None, 0)
        self.broadcast({"event": "state", "state": state, "cart": cart, "game": gid})

    def ticker(self):
        while True:
            time.sleep(0.1)
            with self.lock:
                if not self.running:
                    continue
                gid, cart, deadline = self.running
                start = deadline - self.args.play_seconds
                if self.quit_at is not None:
                    if time.monotonic() > self.quit_at:
                        self.end_game("quit")
                    continue
                if self.state == "launching" and not self.loaded and time.monotonic() > start - 0.05:
                    self.loaded = True  # the shim's I line, just before its first frame
                    self.broadcast({"event": "loaded", "game": gid, "cart": cart or gid})
                if self.state == "launching" and time.monotonic() > start:
                    self.raise_pending = self.raise_hold
                    if not self.raise_pending:
                        self.raises.append("first_frame")
                    self.set_state("running")
                elif self.state == "paused":
                    self.running = (gid, cart, deadline + 0.1)
                elif self.state == "running" and time.monotonic() > deadline:
                    self.end_game("exited")

    def add_playtime(self, state):
        """A library game's time in front (milestone 016), as the real
        supervisor keeps it: running, not launching or paused."""
        now = time.monotonic()
        gid = (self.running or (None,))[0]
        if self.state == "running" and state != "running" and gid in self.games and self.front_since:
            g = self.mine(self.games[gid])
            g["playtime_s"] = round((g.get("playtime_s") or 0) + now - self.front_since, 1)
        self.front_since = now if state == "running" else None

    def end_game(self, reason, restart=False):
        gid, cart, _ = self.running
        g = self.games.get(gid) if gid else None
        self.add_playtime("idle")
        if reason == "cancelled":
            g = None  # never played: no save, and last played as it was
        if g:
            self.mine(g)["last_played"] = time.time()
            self.mine(g)["save"] = {"state": "saved", "last_saved": time.time(), "bytes": 4096}
            self.broadcast({"event": "saved", "game": gid, "id": gid, "cart": gid, "frame": None})
        detail = None
        if g and g.get("_launch") == "save_too_large":
            # Its saves outgrew its manifest's save space: the supervisor
            # ends it. Not unplayable: the next launch may save less.
            reason = "save_too_large"
            detail = "its saves take 20.0 MiB, more than the 16.0 MiB its manifest asks for"
        self.broadcast({"event": "terminated", "game": gid, "cart": cart or (g and g["url"]),
                        "reason": reason, "detail": detail, "restart": restart})
        self.running = None
        self.quit_at = None
        if restart:
            # Straight back to launching, never idle: the real supervisor's
            # restart.
            self.launch({"game": gid, "cart": cart})
        else:
            self.set_state("idle")
        self.changed()

    def launch(self, msg):
        if self.running:
            return {"ok": False, "error": "a game is already running"}
        gid, cart = msg.get("game"), msg.get("cart")
        if gid:
            g = self.games.get(gid)
            if not g:
                return {"ok": False, "id": gid, "error": "no_such_game", "detail": "That game isn't in the library."}
            if g["state"] != "installed":
                self.broadcast({"event": "rejected", "game": gid, "reason": "not_installed", "detail": None})
                return {"ok": False, "reason": "not_installed", "detail": "The game isn't installed."}
            if self.catalog_removed(g):
                self.broadcast({"event": "rejected", "game": gid, "reason": "removed_by_catalog",
                                "detail": "Removed by the catalog"})
                return {"ok": False, "reason": "removed_by_catalog", "detail": "Removed by the catalog"}
        elif cart not in self.carts():
            return {"ok": False, "error": f"no such cart: {cart}"}
        self.launches.append(gid or cart)
        delay = getattr(self.args, "launch_seconds", 0.5) if not (gid and self.games[gid].get("_launch")) else 0.2
        self.running = (gid, cart, time.monotonic() + delay + self.args.play_seconds)
        self.loaded = False
        self.set_state("launching")
        return {"ok": True, "pid": 0}

    def carts(self):
        """As the real one lists them: .cmx files, and trees (directories
        with a manifest.json)."""
        try:
            d = self.args.carts
            return sorted(c for c in os.listdir(d)
                          if c.endswith(".cmx") or os.path.isfile(os.path.join(d, c, "manifest.json")))
        except (OSError, TypeError):
            return []

    # ── commands ──
    def handle(self, msg):
        cmd = msg.get("cmd")
        gid = msg.get("id")
        g = self.games.get(gid)
        if cmd == "list":
            return {"ok": True, "carts": self.carts(), "failures": {}}
        if cmd == "status":
            r = self.running or (None, None, 0)
            return {"ok": True, "state": self.state, "game": r[0], "cart": r[1], "pid": None,
                    "pause_mode": "coop", "slots": self.slots, "profile": self.active}
        if cmd in ("profiles", "add_profile", "edit_profile", "set_profile", "delete_profile"):
            return self.profile_cmd(cmd, msg)
        if cmd == "set_pads":
            self.slots = {str(k): {"key": v, "connected": True} for k, v in (msg.get("pads") or {}).items()}
            return {"ok": True}
        if cmd in ("reset_failures", "sync_log"):
            return {"ok": True}
        if cmd == "pads_ready":
            # couchmix-input's, as a game launches: a fake game needs no
            # pads, and nothing here waits for them.
            return {"ok": True, "waited": False}
        if cmd == "library":
            return {"ok": True, "games": [self.summary(x) for x in self.games.values()]}
        if cmd == "storage":
            # The real one's fields (library/store.py's cmd_storage).
            used = sum(x.get("size") or 0 for x in self.games.values() if x.get("has_cart"))
            return {"ok": True, "free": 41_200_000_000, "total": 63_000_000_000, "reserve": 256 << 20,
                    "carts_bytes": used, "saves_bytes": 3 * 4096, "downloads_bytes": 0,
                    "caches_bytes": 0, "games": len(self.games)}
        if cmd == "add":
            try:
                nid = game_id(msg.get("url") or "")
            except FakeError as e:
                return {"ok": False, "error": "bad_url", "reason": e.args[0], "detail": e.args[1]}
            if nid in self.games:
                return {"ok": True, "id": nid, "duplicate": True}
            url = msg["url"].strip()
            self.games[nid] = {"id": nid, "url": url, "normalized_url": normalize(url),
                               "state": "downloading", "added": time.time(),}
            if nid in self.kept_saves:
                self.games[nid]["save"] = self.kept_saves.pop(nid)
            self.start_download(nid)
            self.changed()
            return {"ok": True, "id": nid, "duplicate": False}
        if cmd in ("game", "download", "cancel_download", "discard_download", "uninstall", "remove",
                   "clear_save") and not g:
            return {"ok": False, "id": gid, "error": "no_such_game", "detail": "That game isn't in the library."}
        busy = self.running and self.running[0] == gid
        if cmd == "game":
            return {"ok": True, "game": self.full(g)}
        if cmd == "download":
            if gid in self.cancels:
                return {"ok": True, "already": True}
            if g["state"] == "installed":
                return {"ok": False, "error": "already_installed"}
            self.start_download(gid)
            self.changed()
            return {"ok": True}
        if cmd == "cancel_download":
            ev = self.cancels.get(gid)
            if not ev:
                return {"ok": False, "error": "not_downloading", "detail": "It isn't downloading."}
            ev.set()
            return {"ok": True}
        if cmd == "discard_download":
            if gid in self.cancels:
                return {"ok": False, "error": "downloading", "detail": "cancel the download first"}
            freed = (g.get("partial") or {}).get("got") or 0
            g.pop("_got", None)
            g["partial"] = None
            if (g.get("error") or {}).get("kind") == "interrupted":
                g.update(state="not_installed", error=None)
            self.changed()
            return {"ok": True, "freed": freed}
        if cmd in ("uninstall", "clear_save", "remove") and busy:
            return {"ok": False, "error": "running", "detail": "Quit the game first."}
        if cmd == "uninstall":
            g.update(state="not_installed", has_cart=False, partial=None)
            g.pop("_got", None)
            g.pop("error", None)
            g.pop("unplayable", None)
            self.changed()
            return {"ok": True}
        if cmd == "remove":
            if gid in self.cancels:
                self.cancels[gid].set()
            if (g.get("save") or {}).get("state") == "saved":
                self.kept_saves[gid] = g["save"]
            del self.games[gid]
            self.changed()
            return {"ok": True}
        if cmd == "clear_save":
            self.mine(g)["save"] = {"state": "cleared"}
            self.changed()
            return {"ok": True}
        if cmd == "launch":
            return self.launch(msg)
        if cmd == "hold_raise":
            if self.state != "launching":
                return {"ok": False, "error": f"no game launching (state {self.state})"}
            self.raise_hold = True
            return {"ok": True}
        if cmd == "cleared":
            if self.raise_pending:
                self.raise_pending = False
                self.raises.append("cleared")
            return {"ok": True}
        if cmd == "refocus":
            self.refocused.append(self.state)
            return {"ok": True, "focused": self.state == "running" and not self.raise_pending}
        if cmd == "home":
            if self.state != "running":
                return {"ok": False, "error": f"no running game (state {self.state})"}
            self.set_state("paused")
            return {"ok": True}
        if cmd == "resume":
            if self.state != "paused":
                return {"ok": False, "error": f"no paused game (state {self.state})"}
            if self.quit_at is not None:
                return {"ok": False, "error": "the game is closing (quit)"}  # as the real one
            self.set_state("running")
            return {"ok": True}
        if cmd == "pad_lost":
            # couchmix-input's: a pad playing the game dropped, so it pauses.
            slot = next((int(s) for s, v in self.slots.items() if v.get("key") == msg.get("key")), None)
            if self.state != "running":
                return {"ok": True, "paused": False}
            self.set_state("paused")
            self.broadcast({"event": "pad_lost", "key": msg.get("key"), "slot": slot, "why": msg.get("why")})
            return {"ok": True, "paused": True}
        if cmd in ("quit", "force_quit"):
            if not self.running:
                return {"ok": False, "error": "no game"}
            if cmd == "quit" and self.state == "launching" and not self.raise_pending:
                # Before its first frame: B on the starting screen, as the
                # real supervisor's cancel (milestone 016).
                self.end_game("cancelled")
                return {"ok": True}
            if cmd == "quit" and self.quit_seconds > 0:
                # The game saves on its way out, for a while (the fake op).
                if self.quit_at is None:
                    self.quit_at = time.monotonic() + self.quit_seconds
                return {"ok": True}
            self.end_game("quit" if cmd == "quit" else "force_quit")
            return {"ok": True}
        if cmd == "restart":
            if not self.running or self.state not in ("running", "paused"):
                return {"ok": False, "error": f"no game to restart (state {self.state})"}
            self.set_state("launching")
            self.end_game("quit", restart=True)
            return {"ok": True}
        if cmd == "lan_drop_start":
            self.lan_drop_active = True
            self.lan_drop_mode = str(msg.get("mode") or "drop")
            self.lan_drop_url = f"http://127.0.0.1:48123/drop/fake{secrets.token_hex(4)}"
            return {"ok": True, "active": True, "url": self.lan_drop_url, "port": 48123,
                    "mode": self.lan_drop_mode, "drops": []}
        if cmd == "lan_drop_stop":
            self.lan_drop_active = False
            self.lan_drop_url = ""
            return {"ok": True, "active": False}
        if cmd == "lan_drop_status":
            return {"ok": True, "active": self.lan_drop_active, "url": self.lan_drop_url,
                    "port": 48123 if self.lan_drop_active else None, "mode": self.lan_drop_mode, "drops": []}
        if cmd == "studio_status":
            return {"ok": True, **self.studio_state, "companion_url": self.lan_drop_url}
        if cmd == "studio_link_key":
            pid = msg.get("provider") or "claude"
            for p in self.studio_state["providers"]:
                if p["id"] == pid:
                    p.update(linked=True, mode="api_key", detail="API key (sk-…test)", key_hint="sk-…test")
            self.studio_state["linked"] = True
            self.studio_state["active_provider"] = pid
            self.broadcast({"event": "studio", **self.studio_state})
            return {"ok": True, **self.studio_state}
        if cmd == "studio_unlink":
            pid = msg.get("provider")
            for p in self.studio_state["providers"]:
                if p["id"] == pid:
                    p.update(linked=False, mode="none", detail="Not linked", key_hint="")
            linked_ids = [p["id"] for p in self.studio_state["providers"] if p["linked"]]
            self.studio_state["linked"] = bool(linked_ids)
            self.studio_state["active_provider"] = linked_ids[0] if linked_ids else None
            self.broadcast({"event": "studio", **self.studio_state})
            return {"ok": True, **self.studio_state}
        if cmd == "studio_cancel":
            if self.studio_state.get("active_job"):
                self.studio_state["active_job"]["active"] = False
                self.studio_state["active_job"]["stage"] = "cancelled"
                self.broadcast({"event": "studio_job", "job": dict(self.studio_state["active_job"])})
            return {"ok": True}
        if cmd == "studio_options":
            from studio import options as studio_options
            gen = studio_options.OptionGenerator()
            res = gen.generate_create_step(
                step=msg.get("step") or "genre",
                selections=msg.get("selections") or {},
                shuffle=int(msg.get("shuffle") or 0),
            )
            if msg.get("req_id") is not None:
                res["req_id"] = msg["req_id"]
            return res
        if cmd == "studio_remix_options":
            from studio import options as studio_options
            gen = studio_options.OptionGenerator()
            g = self.games.get(msg.get("game_id")) or {}
            self.remix_option_requests.append((msg.get("game_id"), g.get("state") == "installed"))
            if self.catalog_removed(g):
                out = {"ok": False, "error": "removed_by_catalog", "detail": "Removed by the catalog"}
                if msg.get("req_id") is not None:
                    out["req_id"] = msg["req_id"]
                return out
            g_title = msg.get("game_name") or g.get("name") or "Game"
            res = gen.generate_remix_step(
                step=msg.get("step") or "areas",
                game_summary={"title": g_title, "description": g.get("description") or "", "players": g.get("players") or 2},
                selections=msg.get("selections") or {},
                shuffle=int(msg.get("shuffle") or 0),
            )
            if msg.get("req_id") is not None:
                res["req_id"] = msg["req_id"]
            return res
        if cmd == "studio_remix":
            # As store.cmd_studio_remix: a local library game, installed; or
            # {catalog_id} alone, installed from the catalog first.
            rgid = msg.get("game_id")
            if not rgid and msg.get("catalog_id"):
                added = self.handle({"cmd": "catalog_install", "catalog_id": msg["catalog_id"]})
                if not added.get("ok"):
                    return added
                rgid = added["game_id"]
            elif (self.games.get(rgid) or {}).get("state") != "installed":
                return {"ok": False, "error": "not_installed", "detail": "Install the game before remixing it."}
            if self.catalog_removed(self.games.get(rgid) or {}):
                return {"ok": False, "error": "removed_by_catalog", "detail": "Removed by the catalog"}
            self.remixes.append({"game_id": rgid, **{k: msg.get(k) for k in ("catalog_id", "title", "prompt")}})
        if cmd in ("studio_create", "studio_remix"):
            title = msg.get("title") or ("Remix Game" if cmd == "studio_remix" else "AI Game")
            jid = f"job-{secrets.token_hex(4)}"
            job = {
                "job_id": jid,
                "mode": "remix" if cmd == "studio_remix" else "create",
                "title": title,
                "stage": "coding",
                "message": "Writing Godot scripts...",
                "progress": 0.45,
                "active": True,
                "ok": None,
                "game_id": None,
            }
            self.studio_state["active_job"] = job
            self.broadcast({"event": "studio_job", "job": dict(job)})
            return {"ok": True, "job": dict(job), "project_id": f"proj-{secrets.token_hex(3)}"}
        if cmd == "catalog_list":
            return {"ok": True, "configured": bool(self.studio_state.get("catalog_configured") or self.catalog_games),
                    "games": [x for x in self.catalog_games if x["id"] not in self.takedowns],
                    "total": len([x for x in self.catalog_games if x["id"] not in self.takedowns])}
        if cmd == "catalog_publish":
            target = self.games.get(msg.get("game_id"))
            if not target or target.get("state") != "installed":
                return {"ok": False, "error": "not_installed", "detail": "Install the game first."}
            cid = f"cat-{target['id'][:8]}"
            target["catalog_id"] = cid
            entry = {
                "id": cid, "title": msg.get("title") or target.get("name"),
                "description": msg.get("description") or "", "creator_name": self.profiles[0]["name"],
                "players": target.get("players") or 1, "cmx_url": target.get("url") or f"https://catalog.example/{cid}.cmx",
                "cover_url": None, "play_count": 1, "remix_count": 0, "score": 1.0,
            }
            self.catalog_games = [x for x in self.catalog_games if x["id"] != cid] + [entry]
            self.changed()
            return {"ok": True, "game": entry}
        if cmd == "catalog_config":
            return self.catalog_config()
        if cmd == "set_catalog_url":
            url = str(msg.get("url") or "").strip().rstrip("/")
            if url and not url.startswith(("http://", "https://")):
                return {"ok": False, "error": "bad_url", "detail": "The catalog's address must be an http:// or https:// URL."}
            self.catalog_saved_url = url
            self.studio_state.update(catalog_configured=bool(url), catalog_url=url)
            self.broadcast({"event": "studio", **self.studio_state})
            return self.catalog_config()
        if cmd == "catalog_install":
            cid = msg.get("catalog_id")
            if cid in self.takedowns:
                return {"ok": False, "error": "removed_by_catalog", "detail": "Removed by the catalog"}
            cg = next((x for x in self.catalog_games if x["id"] == cid), None)
            if not cg:
                return {"ok": False, "error": "not_found"}
            added = self.handle({"cmd": "add", "url": cg["cmx_url"]})
            if not added.get("ok"):
                return added
            # The reply names the LOCAL library id (the URL's hash), never
            # the catalog's own: the launcher must use game_id from here on.
            lid = added["id"]
            self.games[lid]["catalog_id"] = cid
            if cg.get("title"):
                self.games[lid].setdefault("name", cg["title"])
            if msg.get("launch"):
                if self.games[lid].get("state") == "installed":
                    # Already in: started at once, after this reply.
                    threading.Timer(0.05, self.studio_launch, args=(lid,)).start()
                else:
                    self.play_after_install.add(lid)
            return {**added, "game_id": lid, "catalog_id": cid}
        if cmd == "catalog_report":
            return {"ok": True, "reported": True}
        if cmd == "fake":
            if msg.get("op") == "studio_state":
                self.studio_state.update(msg.get("state") or {})
                self.broadcast({"event": "studio", **self.studio_state})
                return {"ok": True}
            if msg.get("op") == "takedowns":
                self.takedowns = set(msg.get("ids") or [])
                self.changed()
                return {"ok": True}
            if msg.get("op") == "catalog_games":
                self.catalog_games = list(msg.get("games") or [])
                self.studio_state["catalog_configured"] = True
                return {"ok": True}
            if msg.get("op") == "event":
                self.broadcast(msg.get("event") or {})
            elif msg.get("op") == "seed":
                for ev in list(self.cancels.values()):
                    ev.set()
                self.games = seed(msg.get("seed") or "demo")
                for x in list(self.games):
                    if self.games[x]["state"] == "downloading":
                        self.start_download(x)
                self.changed()
            elif msg.get("op") == "launch_seconds":
                self.args.launch_seconds = float(msg.get("seconds") or 0.5)
            elif msg.get("op") == "quit_seconds":
                self.quit_seconds = float(msg.get("seconds") or 0)
            elif msg.get("op") == "profiles":
                # Profiles as given ({"profiles": [...], "active": id}), all
                # at once, as after a reboot: no event.
                self.profiles = [dict(p) for p in msg.get("profiles") or self.profiles[:1]]
                self.active = msg.get("active") or self.profiles[0]["id"]
            return {"ok": True}
        return {"ok": False, "error": f"unknown command {cmd!r}"}

    def profiles_said(self):
        return {"profiles": [dict(p) for p in self.profiles], "active": self.active, "max": 8}

    def profile_cmd(self, cmd, msg):
        """The real supervisor's profile commands (milestone 017), in memory."""
        if cmd == "profiles":
            return {"ok": True, **self.profiles_said()}
        pid = msg.get("id")
        p = next((x for x in self.profiles if x["id"] == pid), None)
        if cmd != "add_profile" and not p:
            return {"ok": False, "error": "no_such_profile", "detail": "no such profile"}
        name = msg.get("name")
        if cmd in ("add_profile", "edit_profile"):
            if "avatar" in msg and (type(msg["avatar"]) is not int or not 0 <= msg["avatar"] < 32):
                return {"ok": False, "error": "bad_avatar"}
            if name is not None or cmd == "add_profile":
                name = name.strip() if isinstance(name, str) else ""
                if not 1 <= len(name) <= 16 or not name.isprintable():
                    return {"ok": False, "error": "bad_name", "detail": "1 to 16 characters"}
                if any(x["name"].lower() == name.lower() and x is not p for x in self.profiles):
                    return {"ok": False, "error": "name_taken", "detail": "another profile has it"}
        if cmd == "add_profile":
            if len(self.profiles) >= 8:
                return {"ok": False, "error": "too_many", "detail": "8 at most"}
            self.profile_seq += 1
            p = {"id": f"p{self.profile_seq:08x}", "name": name}
            p["avatar"] = msg["avatar"] if "avatar" in msg else secrets.randbelow(32)
            self.profiles.append(p)
            out = {"ok": True, "id": p["id"]}
        elif cmd == "edit_profile":
            if "avatar" in msg:
                p["avatar"] = msg["avatar"]
            if name is not None:
                p["name"] = name
            out = {"ok": True}
        elif cmd == "set_profile":
            if pid == self.active:
                return {"ok": True, "active": pid, "changed": False}
            if self.running:
                return {"ok": False, "error": "game", "detail": "close the game first"}
            self.active = pid
            out = {"ok": True, "active": pid, "changed": True}
        else:
            if len(self.profiles) == 1:
                return {"ok": False, "error": "last_profile", "detail": "the last profile"}
            if self.running and pid == self.active:
                return {"ok": False, "error": "game", "detail": "close the game first"}
            self.profiles.remove(p)
            for g in self.games.values():
                (g.get("_by") or {}).pop(pid, None)
            if pid == self.active:
                self.active = self.profiles[0]["id"]
            out = {"ok": True, "active": self.active, "saves_removed": True}
        self.broadcast({"event": "profiles", **self.profiles_said()})
        if cmd in ("set_profile", "delete_profile"):
            self.changed()
        return out

    def serve(self):
        path = self.args.socket
        if os.path.exists(path):
            os.remove(path)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(path)
        srv.listen(8)
        sel = selectors.DefaultSelector()
        sel.register(srv, selectors.EVENT_READ)
        bufs = {}
        print(f"fake-library-supervisor: listening on {path}", flush=True)
        while True:
            for key, _ in sel.select(timeout=1.0):
                if key.fileobj is srv:
                    conn, _ = srv.accept()
                    sel.register(conn, selectors.EVENT_READ)
                    bufs[conn] = b""
                    with self.lock:
                        self.clients.append(conn)
                    continue
                conn = key.fileobj
                try:
                    data = conn.recv(65536)
                except OSError:
                    data = b""
                if not data:
                    sel.unregister(conn)
                    bufs.pop(conn, None)
                    with self.lock:
                        if conn in self.clients:
                            self.clients.remove(conn)
                    conn.close()
                    continue
                bufs[conn] += data
                while b"\n" in bufs[conn]:
                    line, bufs[conn] = bufs[conn].split(b"\n", 1)
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    with self.lock:
                        resp = self.handle(msg)
                        resp["reply_to"] = msg.get("cmd")
                        try:
                            conn.sendall((json.dumps(resp) + "\n").encode())
                        except OSError:
                            pass


def main():
    rt = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--socket", default=os.path.join(rt, "couchmix.sock"))
    p.add_argument("--carts", default=None, help="dev carts to list, like the real --carts")
    p.add_argument("--seed", choices=["demo", "empty", "design"], default="demo")
    p.add_argument("--play-seconds", type=float, default=2.0)
    p.add_argument("--launch-seconds", type=float, default=0.5, help="from launch to the first frame")
    Fake(p.parse_args()).serve()


if __name__ == "__main__":
    main()
