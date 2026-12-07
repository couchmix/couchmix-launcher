"""Socket peer for deterministic Qt navigation, profile and lifecycle tests."""

import json
import os
import secrets
import selectors
import socket
import threading
import time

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


def seed(kind):
    names = DESIGN if kind == "design" else [] if kind == "empty" else [
        ("Probe", 1), ("Hello GL", 1), ("Blocks Party", 4), ("Lantern Keep", 2)]
    now = time.time()
    games = {}
    for i, (name, players) in enumerate(names):
        gid = "dev:" + name.lower().replace(" ", "-")
        games[gid] = dict(id=gid, source="dev", name=name, title=name, players=players,
                          size=37412, state="installed", pinned=True, last_played=now - 3600 * (i+1))
    return games


class Fake:
    def __init__(self, args):
        self.args = args
        self.args.launch_seconds = getattr(args, "launch_seconds", .2)
        self.done = threading.Event()
        self.lock = threading.RLock()
        self.clients = []
        self.games = seed(args.seed)
        self.state = "idle"
        self.quick_menu = False
        self.running = None  # (game ID, deadline)
        self.loaded = False  # said "loaded" for the game launching
        self.launches = []  # game IDs, for tests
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
        self.server_thread = None
        self.ticker_thread = threading.Thread(target=self.ticker, daemon=True)
        self.ticker_thread.start()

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

    def full(self, game, detail=False):
        fields = ("last_played", "playtime_s", "save")
        out = {k: v for k, v in game.items() if k not in fields and k != "_by"}
        profile = self.mine(game)
        out.update({k: profile[k] for k in fields if k in profile})
        out["has_save"] = (profile.get("save") or {}).get("state") == "saved"
        if detail:
            out.setdefault("save", {"state": "none", "bytes": 0})
            if game["id"].startswith(("dev:", "builtin:")):
                out.setdefault("internet", True)
                out.setdefault("data_bytes", 0)
                out.setdefault("has_data", out["data_bytes"] > 0)
        return out

    def set_state(self, state, quick_menu=False):
        if state != "launching":
            self.raise_hold = False
        self.add_playtime(state)
        self.state = state
        self.quick_menu = quick_menu
        gid, _ = self.running or (None, 0)
        self.broadcast({"event": "state", "state": state, "game": gid, "quick_menu": self.quick_menu})

    def ticker(self):
        while not self.done.wait(0.1):
            with self.lock:
                if not self.running:
                    continue
                gid, deadline = self.running
                start = deadline - self.args.play_seconds
                if self.quit_at is not None:
                    if time.monotonic() > self.quit_at:
                        self.end_game("quit")
                    continue
                if self.state == "launching" and not self.loaded and time.monotonic() > start - 0.05:
                    self.loaded = True  # its first usable window
                    self.broadcast({"event": "loaded", "game": gid})
                if self.state == "launching" and time.monotonic() > start:
                    self.raise_pending = self.raise_hold
                    if not self.raise_pending:
                        self.raises.append("first_frame")
                    self.set_state("running")
                elif self.state == "paused":
                    self.running = (gid, deadline + 0.1)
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
        gid, _ = self.running
        g = self.games.get(gid) if gid else None
        self.add_playtime("idle")
        if reason == "cancelled":
            g = None  # never played: no save, and last played as it was
        if g:
            self.mine(g)["last_played"] = time.time()
            self.mine(g)["save"] = {"state": "saved", "last_saved": time.time(), "bytes": 4096}
            self.broadcast({"event": "saved", "game": gid})
        self.broadcast({"event": "terminated", "game": gid, "reason": reason})
        self.running = None
        self.quit_at = None
        self.set_state("idle")
        self.changed()

    def launch(self, msg):
        if self.running:
            return {"ok": False, "error": "a game is already running"}
        gid = msg["game"]
        if gid not in self.games:
            return {"ok": False, "error": "no_such_game"}
        self.launches.append(gid)
        self.running = (gid, time.monotonic() + self.args.launch_seconds + self.args.play_seconds)
        self.loaded = False
        self.set_state("launching")
        return {"ok": True, "pid": 0}

    def handle(self, msg):
        cmd = msg.get("cmd")
        gid = msg.get("id")
        g = self.games.get(gid)
        if cmd == "status":
            r = self.running or (None, 0)
            return {"ok": True, "state": self.state, "game": r[0], "pid": None,
                    "slots": self.slots, "profile": self.active, "quick_menu": self.quick_menu}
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
            return {"ok": True, "games": [self.full(x) for x in self.games.values()]}
        if cmd == "storage":
            # The real one's fields (library/store.py's cmd_storage).
            used = sum(x.get("size") or 0 for x in self.games.values())
            return {"ok": True, "free": 41_200_000_000, "total": 63_000_000_000, "reserve": 256 << 20,
                    "games_bytes": used, "saves_bytes": 3 * 4096,
                    "data_bytes": sum(x.get("data_bytes", 0) for x in self.games.values()),
                    "caches_bytes": 0, "games": len(self.games)}
        if cmd in ("game", "remove", "clear_save", "set_internet", "clear_data") and g is None:
            return {"ok": False, "error": "no_such_game"}
        if cmd == "game":
            return {"ok": True, "game": self.full(g, detail=True)}
        if cmd in ("set_internet", "clear_data"):
            if self.running and self.running[0] == gid:
                return {"ok": False, "detail": "Close the game first."}
            if cmd == "set_internet":
                g["internet"] = msg["enabled"]
                self.changed()
                return {"ok": True, "id": gid, "internet": g["internet"]}
            had_data = self.full(g, detail=True)["has_data"]
            g.update(has_data=False, data_bytes=0)
            self.changed()
            return {"ok": True, "id": gid, "had_data": had_data}
        if cmd == "remove":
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
        if cmd == "quick_menu" and self.state in ("running", "paused"):
            self.set_state("paused", quick_menu=True)
            return {"ok": True}
        if cmd == "home":
            if self.state != "running" and not self.quick_menu:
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
                self.games = seed(msg.get("seed", "demo"))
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
        self.server_thread = threading.current_thread()
        if self.done.is_set():
            return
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
        while not self.done.is_set():
            for key, _ in sel.select(timeout=0.2):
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
        for conn in bufs:
            conn.close()
        srv.close()
        sel.close()
        os.unlink(path)

    def close(self):
        self.done.set()
        if self.server_thread is not None:
            self.server_thread.join()
        self.ticker_thread.join()
