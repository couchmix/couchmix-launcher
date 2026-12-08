#!/usr/bin/env python3
"""A stand-in supervisor for the launcher's library screens.

Speaks the supervisor's library protocol (add, library, game, download,
cancel_download, remove, clear_save, storage, and launch by game ID) with
canned games and simulated downloads, so the launcher's UI tests run
without the real library, fetch worker or jail. Nothing touches the
network, and the disk only for the dev carts in --carts.

  python3 tests/fake_library_supervisor.py [--socket PATH] [--carts DIR] [--seed demo|empty|design]

The design seed is a full library: eleven games, all installed but one
that's still downloading.

What a download does depends on its URL, so a test can ask for any outcome:
  .../fail-<kind>/...  fails with that error kind (not_found, offline, ...);
                       no_space and interrupted fail partway through
  ...slow...           a tenth of the speed
  ...runtime2...       downloads, then is refused: built for runtime couchmix-2
  ...nosize...         no Content-Length, so progress has no total
  not ending in .cmx   not_a_cart
  anything else        installs

Also like the real supervisor: list (dev carts in --carts, and the
covers of the tree carts that have one), status,
set_pads, reset_failures, sync_log, pads_ready (taken, and nothing
waits for it), launch {cart} or {game}, home, resume,
pad_lost (pauses a running game and says so, as couchmix-input's does), quit,
hold_raise and cleared (how each game was raised goes
in raises: "first_frame", or "cleared" after a hold), and refocus (the
state each came in goes in refocused). A launched game
"runs" for --play-seconds, writes a save and exits. Fake
only: {"cmd": "fake", "op": "event", "event": {...}} broadcasts any event,
{"cmd": "fake", "op": "seed", "seed": "demo"} resets the library,
{"cmd": "fake", "op": "launch_seconds", "seconds": 3} sets --launch-seconds
(a slow start shows the launcher's starting screen),
{"cmd": "fake", "op": "quit_seconds", "seconds": 2} makes a quit take that
long, the game refusing a resume meanwhile, as the real one does, and
{"cmd": "fake", "op": "cover", "id": id, "file": path} gives a game its
cover art (the store's cover_file: an image file, or null for none).

Profiles as the real one has them: profiles, add_profile,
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
import threading
import time
import urllib.parse

KINDS = ("offline", "host_not_found", "publisher_unavailable", "not_found", "access_denied",
         "secure_connection_failed", "too_many_redirects", "not_a_cart", "too_large",
         "no_space", "interrupted", "invalid_cart")
RETRYABLE = ("offline", "host_not_found", "publisher_unavailable", "interrupted", "no_space",
             "secure_connection_failed", "addon_needs_game")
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
    "invalid_cart": "built for runtime couchmix-2; this console has couchmix-1",
    "addon_needs_game": "this add-on is for com.example.blocks: install that game first",
    "addon_ambiguous": "more than one copy of Blocks is installed: delete the extra copy, then Retry",
    "addon_id_taken": "Blocks already has Winter Levels, an add-on with the id com.example.winter-levels",
    "addon_wrong_game": "this add-on is for com.example.blocks, not for Snowline",
    "identity_changed": "the new manifest's id is com.example.other, not com.example.blocks",
}
SPEED = 2_000_000  # bytes a second


class FakeError(Exception):
    pass


def normalize(url):
    """Just enough of the store's URL rules for the fake: http or https, a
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
    stem = re.sub(r"\.(cmx|json)$", "", stem, flags=re.I)
    return " ".join(w.capitalize() for w in re.split(r"[-_.]+", stem) if w) or "Untitled"


# The design-seed test library, recently played first. A game's id is its
# name, lowercased and dashed, so its cover is the same every run.
DESIGN = [
    ("Breakout", 1),
    ("Planetoid", 1),
    ("Snowline", 1),
    ("Mansion", 1),
    ("Pathfinder", 1),
    ("Exolon", 1),
    ("Pixelcrypt", 1),
    ("Sub Strike", 1),
    ("Unit 4", 2),
    ("Blocks4", 2),
    ("Columns", 2),
]


def design_seed(now):
    """Every game installed but Snowline, which stays at 35% downloaded."""
    out = {}
    for i, (name, players) in enumerate(DESIGN):
        gid = re.sub(r"\s+", "-", name.lower())
        url = f"https://design.example/{gid}.cmx"
        g = dict(id=gid, url=url, normalized_url=normalize(url), name=name, version="1.0", size=4_000_000,
                 players=players, state="installed", has_cart=True,
                 added=now - 30 * 86400, last_played=now - 60 * (i + 1))
        if name == "Snowline":
            g.update(state="downloading", has_cart=False,
                     _plan={"speed": 0, "total": 20_000_000, "got": 7_000_000})
        out[gid] = g
    return out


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
        g["normalized_url"] = normalize(g["url"])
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
        # Profiles, as the real one keeps them: the first is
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
        keep = ("id", "url", "name", "state", "size", "added", "players", "error", "unplayable",
                "partial", "update", "cover_file")
        out = {k: g[k] for k in keep if k in g}
        p = self.mine(g)
        out.update({k: p[k] for k in ("last_played", "playtime_s") if k in p})
        out["has_save"] = (p.get("save") or {}).get("state") == "saved"
        if g["id"] in self.progress and (g["state"] == "downloading" or self.progress[g["id"]].get("updating")):
            out["download"] = self.progress[g["id"]]
        return out

    def full(self, g):
        out = {k: v for k, v in g.items() if not k.startswith("_")}
        p = self.mine(g)
        for k in ("last_played", "playtime_s", "save"):
            out.pop(k, None)
            if k in p:
                out[k] = p[k]
        out["has_save"] = (p.get("save") or {}).get("state") == "saved"
        out.setdefault("save", {"state": "none", "last_saved": None})
        if g.get("kind") != "addon":
            out.setdefault("internet", True)
            out.setdefault("data_bytes", 0)
            out.setdefault("has_data", out["data_bytes"] > 0)
        out["save_path"] = f"/home/couch/couchmix/saves/{self.active}/{g['id']}"  # a directory, the game's /save
        if g["id"] in self.progress and (g["state"] == "downloading" or self.progress[g["id"]].get("updating")):
            out["download"] = self.progress[g["id"]]
        return out

    # ── downloads ──
    def plan(self, g, updating=False):
        url = g["url"]
        # 2 to 12 MB, the same for the same URL: a few seconds at SPEED.
        n = int(g["id"][:2], 16) if re.fullmatch(r"[0-9a-f]{2}", g["id"][:2]) else 0  # the design seed's aren't hex
        p = {"speed": SPEED, "total": 2_000_000 + n * 40_000, "got": 0, "fail": None}
        p.update(g.get("_plan") or {})
        m = re.search(r"fail-([a-z_]+)", url)
        if m and m.group(1) in KINDS:
            p["fail"] = m.group(1)
        elif not urllib.parse.urlsplit(url).path.lower().endswith((".cmx", ".json")):
            p["fail"] = "not_a_cart"
        if "slow" in url:
            p["speed"] //= 10
        if "nosize" in url:
            p["total"] = None
        got_key = "_upd_got" if updating else "_got"
        p["got"] = max(p["got"], g.get(got_key, 0))  # resume after an interruption
        return p

    def emit(self, gid, state, got=0, total=None, rate=None, error=None, updating=False, **more):
        ev = {"event": "download", "id": gid, "state": state, "got": got, "total": total,
              "rate": rate, "error": error, "updating": bool(updating), **more}
        with self.lock:
            self.progress[gid] = ev
        self.broadcast(ev)

    def start_download(self, gid):
        cancel = threading.Event()
        self.cancels[gid] = cancel
        self.games[gid]["state"] = "downloading"
        self.games[gid].pop("error", None)
        self.games[gid].pop("unplayable", None)
        threading.Thread(target=self.download, args=(gid, cancel, False), daemon=True).start()

    def start_update(self, gid):
        cancel = threading.Event()
        self.cancels[gid] = cancel
        prev = self.games[gid].get("update") if isinstance(self.games[gid].get("update"), dict) else {}
        self.games[gid]["update"] = {**prev, "state": "downloading", "phase": "download", "error": None}
        threading.Thread(target=self.download, args=(gid, cancel, True), daemon=True).start()

    def download(self, gid, cancel, updating=False):
        g = self.games[gid]
        p = self.plan(g, updating=updating)
        total = p["total"]
        self.emit(gid, "connecting", updating=updating)
        if cancel.wait(0.8):
            return self.finish(gid, "cancelled", updating=updating)
        fail = p["fail"]
        if fail and fail not in ("no_space", "interrupted", "invalid_cart", "too_large"):
            return self.finish(gid, "failed", fail, updating=updating)
        if fail == "too_large":
            return self.finish(gid, "failed", fail, updating=updating)
        got = p["got"]
        size = total or 6_500_000
        stop_at = size * 0.6 if fail in ("no_space", "interrupted") else None
        while got < size:
            if cancel.wait(0.25):
                self.keep_part(g, got, total, updating=updating)  # as the store does: Resume picks it up
                return self.finish(gid, "cancelled", updating=updating)
            got = min(size, got + p["speed"] // 4)
            self.emit(gid, "downloading", got, total, p["speed"], updating=updating)
            if stop_at and got >= stop_at:
                if fail == "interrupted":
                    self.keep_part(g, got, total, updating=updating)
                else:
                    g["_upd_got" if updating else "_got"] = 0
                return self.finish(
                    gid,
                    "interrupted" if fail == "interrupted" else "failed",
                    fail,
                    updating=updating,
                )
        # The check reads the whole file: checked of to_check, as the
        # worker says it.
        for checked in (0, got // 2, got):
            self.emit(gid, "verifying", got, total, checked=checked, to_check=got, updating=updating)
            if cancel.wait(0.27):
                self.keep_part(g, got, total, updating=updating)
                return self.finish(gid, "cancelled", updating=updating)
        if "runtime2" in g["url"] or fail == "invalid_cart":
            err = {"kind": "invalid_cart", "retryable": False, "reason": "runtime_unsupported",
                   "detail": DETAILS["invalid_cart"]}
            if updating:
                return self.finish(gid, "failed", error=err, updating=True)
            g.update(state="unplayable", size=got, has_cart=False, players=1)
            g.setdefault("name", pretty(g["url"]))
            # As the store files a validation refusal: the download's error
            # says invalid_cart, unplayable says why.
            g["error"] = err
            g["unplayable"] = {"reason": "runtime_unsupported", "detail": DETAILS["invalid_cart"],
                               "source": "validation"}
            return self.finish(gid, "failed", keep_state=True, error=err)
        g.update(state="installed", size=got, has_cart=True)
        g.setdefault("name", pretty(g["url"]))
        if updating:
            upd = g.get("update") if isinstance(g.get("update"), dict) else {}
            next_ver = upd.get("version") or self._next_version(g.get("version"))
            g["version"] = next_ver
            g["update"] = None
            g.pop("_upd_got", None)
        else:
            g.setdefault("version", "1.0.0")
        g.setdefault("players", 1)
        g.pop("_got", None)
        g["partial"] = None
        self.finish(gid, "installed", total=got, updating=updating)

    @staticmethod
    def _next_version(cur):
        if isinstance(cur, str) and cur.strip():
            parts = cur.strip().split(".")
            if parts[-1].isdigit():
                parts[-1] = str(int(parts[-1]) + 1)
                return ".".join(parts)
            return cur.strip() + ".1"
        return "1.0.1"

    @staticmethod
    def keep_part(g, got, total, updating=False):
        """What a stopped download kept, to resume (the store's partial)."""
        if updating:
            g["_upd_got"] = got
            prev = g.get("update") if isinstance(g.get("update"), dict) else {}
            g["update"] = {**prev, "partial": {"got": got, "total": total}}
        else:
            g["_got"] = got
            g["partial"] = {"got": got, "total": total}

    def finish(self, gid, state, kind=None, keep_state=False, total=None, error=None, updating=False):
        g = self.games.get(gid)
        self.cancels.pop(gid, None)
        if kind and not error:
            error = {"kind": kind, "retryable": kind in RETRYABLE, "detail": DETAILS.get(kind)}
            if kind == "no_space":  # what the worker adds: bytes still to come plus the reserve, and free
                error.update(need=2_840_000_000, free=2_040_000_000)
        if g and updating:
            g["state"] = "installed"
            prev = g.get("update") if isinstance(g.get("update"), dict) else {}
            partial = prev.get("partial")
            if state in ("failed", "interrupted"):
                g["update"] = {**prev, "state": "failed", "phase": "download", "error": error,
                               "partial": partial, "checked_at": time.time()}
            elif state == "cancelled":
                if partial:
                    g["update"] = {**prev, "state": "paused", "phase": "download", "error": None,
                                   "partial": partial}
                elif prev.get("version"):
                    g["update"] = {**prev, "state": "available", "phase": "download", "error": None,
                                   "partial": None}
                else:
                    g["update"] = None
        elif g and not keep_state:
            if state in ("failed", "interrupted"):
                g["state"] = "failed"
                g["error"] = error
            elif state == "cancelled":
                g["state"] = "installed" if g.get("has_cart") else "not_installed"
        self.emit(gid, state, total or 0, total, None, error, updating=updating)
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
        """A library game's time in front, as the real
        supervisor keeps it: running, not launching or paused."""
        now = time.monotonic()
        gid = (self.running or (None,))[0]
        if self.state == "running" and state != "running" and gid in self.games and self.front_since:
            g = self.mine(self.games[gid])
            g["playtime_s"] = round((g.get("playtime_s") or 0) + now - self.front_since, 1)
        self.front_since = now if state == "running" else None

    def end_game(self, reason):
        gid, cart, _ = self.running
        g = self.games.get(gid) if gid else None
        self.add_playtime("idle")
        if reason == "cancelled":
            g = None  # never played: no save, and last played as it was
        if g:
            self.mine(g)["last_played"] = time.time()
            self.mine(g)["save"] = {"state": "saved", "last_saved": time.time(), "bytes": 4096}
            self.broadcast({"event": "saved", "game": gid, "cart": gid})
        detail = None
        if g and g.get("_launch") == "save_too_large":
            # Its saves outgrew its manifest's save space: the supervisor
            # ends it. Not unplayable: the next launch may save less.
            reason = "save_too_large"
            detail = "its saves take 20.0 MiB, more than the 16.0 MiB its manifest asks for"
        self.broadcast({"event": "terminated", "game": gid, "cart": cart or (g and g["url"]),
                        "reason": reason, "detail": detail})
        self.running = None
        self.quit_at = None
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

    def covers(self, carts):
        """{cart: its cover's absolute path}, for the tree carts whose
        manifest names a cover that's a file in the tree. (The real one
        checks it as the validator does, and has .cmx carts' covers too.)"""
        out = {}
        for c in carts:
            tree = os.path.join(self.args.carts, c)
            try:
                with open(os.path.join(tree, "manifest.json")) as f:
                    rel = json.load(f).get("cover")
            except (OSError, ValueError, AttributeError):
                continue
            path = os.path.join(tree, rel) if isinstance(rel, str) and rel else None
            if path and os.path.isfile(path) and not os.path.islink(path):
                out[c] = os.path.abspath(path)
        return out

    # ── commands ──
    def handle(self, msg):
        cmd = msg.get("cmd")
        gid = msg.get("id")
        g = self.games.get(gid)
        if cmd == "list":
            carts = self.carts()
            return {"ok": True, "carts": carts, "covers": self.covers(carts), "failures": {}}
        if cmd == "status":
            r = self.running or (None, None, 0)
            return {"ok": True, "state": self.state, "game": r[0], "cart": r[1], "pid": None,
                    "slots": self.slots, "profile": self.active}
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
                    "caches_bytes": 0, "data_bytes": sum(x.get("data_bytes", 0) for x in self.games.values()),
                    "games": len(self.games)}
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
        if cmd in ("game", "download", "cancel_download", "discard_download", "check_update",
                   "update", "remove", "clear_save", "set_internet", "clear_data") and not g:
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
        if cmd == "check_update":
            if g["state"] != "installed":
                return {"ok": False, "error": "not_installed", "detail": "Download the game first."}
            if gid in self.cancels:
                return {"ok": False, "error": "downloading", "detail": "This game is currently downloading."}
            prev_partial = (g.get("update") or {}).get("partial") if isinstance(g.get("update"), dict) else None
            if g.get("_up_to_date"):
                g["update"] = {"state": "up_to_date", "checked_at": time.time(), "error": None, "partial": None}
            else:
                next_ver = self._next_version(g.get("version"))
                g["update"] = {"state": "available", "version": next_ver,
                               "size": g.get("size") or 2_000_000, "checked_at": time.time(),
                               "error": None, "partial": prev_partial}
            self.broadcast({"event": "update_check", "id": gid, "state": g["update"]["state"],
                            "update": g["update"]})
            self.changed()
            return {"ok": True}
        if cmd == "update":
            if busy:
                return {"ok": False, "error": "running", "detail": "Quit the game first."}
            if g["state"] != "installed":
                return {"ok": False, "error": "not_installed", "detail": "Download the game first."}
            if gid in self.cancels:
                return {"ok": True, "already": True}
            self.start_update(gid)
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
            upd = g.get("update") if isinstance(g.get("update"), dict) else None
            if g["state"] == "installed":
                if not (upd and upd.get("partial")):
                    return {"ok": False, "error": "installed"}
                freed = upd["partial"].get("got") or 0
                g.pop("_upd_got", None)
                if upd.get("version"):
                    g["update"] = {**upd, "state": "available", "error": None, "partial": None}
                else:
                    g["update"] = None
                self.changed()
                return {"ok": True, "freed": freed}
            freed = (g.get("partial") or {}).get("got") or 0
            g.pop("_got", None)
            g["partial"] = None
            if (g.get("error") or {}).get("kind") == "interrupted":
                g.update(state="not_installed", error=None)
            self.changed()
            return {"ok": True, "freed": freed}
        if cmd in ("clear_save", "remove", "set_internet", "clear_data") and busy:
            return {"ok": False, "error": "running", "detail": "Quit the game first."}
        if cmd in ("set_internet", "clear_data") and g.get("kind") == "addon":
            return {"ok": False, "error": "not_a_game"}
        if cmd == "set_internet":
            if type(msg.get("enabled")) is not bool:
                return {"ok": False, "error": "bad_request"}
            g["internet"] = msg["enabled"]
            self.changed()
            return {"ok": True, "internet": g["internet"]}
        if cmd == "clear_data":
            g.update(data_bytes=0, has_data=False)
            self.changed()
            return {"ok": True}
        if cmd == "remove":
            if gid in self.cancels:
                self.cancels[gid].set()
            saved = (g.get("save") or {}).get("state") == "saved"
            if saved:
                self.kept_saves[gid] = g["save"]
            del self.games[gid]
            self.changed()
            return {"ok": True, "save_kept": saved}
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
        if cmd == "quit":
            if not self.running:
                return {"ok": False, "error": "no game"}
            if self.state == "launching" and not self.raise_pending:
                # Before its first frame: B on the starting screen, as the
                # real supervisor's cancel.
                self.end_game("cancelled")
                return {"ok": True}
            if self.quit_seconds > 0:
                # The game saves on its way out, for a while (the fake op).
                if self.quit_at is None:
                    self.quit_at = time.monotonic() + self.quit_seconds
                return {"ok": True}
            self.end_game("quit")
            return {"ok": True}
        if cmd == "fake":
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
            elif msg.get("op") == "cover" and msg.get("id") in self.games:
                self.games[msg["id"]]["cover_file"] = msg.get("file")
                self.changed()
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
        """The real supervisor's profile commands, in memory."""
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
