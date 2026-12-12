"""Restricted Local Dev sessions, serialized with profile, launch and PIN decisions.

A paired credential survives a reboot. A session lasts until the next sleep,
profile change or revocation. A watch is narrower still: only the connection
that launched a playtest may stop it for an edit.
"""
from dataclasses import dataclass, field
import re
import sqlite3
import time

from library.registry import SLUG, parts
from supervisor import dev_credentials
from supervisor.guest_agent import exchange, fsync_directory
from supervisor.parental import DENIED, INVALID


@dataclass
class Watch:
    credential: str
    identity: object = field(default_factory=object)
    project: str | None = None


class Development:
    def __init__(self, sup):
        self.sup = sup
        self.store = sup.library.store
        self.home = self.store.root.parent
        self.watches = {}
        # Keep the shelf after 'push' or 'run' disconnects. Attach, status,
        # logs and stats alone never start a session.
        self.active = {}
        self.next_check = 0
        self.last_log = None

    def authorized(self, credential):
        return dev_credentials.authorized(self.home, credential)

    def expire(self, *, all_sessions=False):
        """Close the agent sockets as well as invalidating their game access."""
        credentials = self.active.keys() | {w.credential for w in self.watches.values()}
        expired = {c for c in credentials if all_sessions or not self.authorized(c)}
        if not expired:
            return
        for conn, watch in list(self.watches.items()):
            if watch.credential in expired:
                self.sup.drop_client(conn)
        changed = False
        for credential in expired:
            if self.active.pop(credential, None) is not None:
                changed = True
        game = self.sup.game
        if game and game.dev_credential in expired:
            # Mark this particular run as permanently expired, even if the
            # same credential starts another session during graceful shutdown.
            game.dev_expired = True
            self.sup.quit()
        if changed and not all_sessions:
            self.sup.parental.refresh()

    def tick(self, now):
        if now >= self.next_check and (self.active or self.watches):
            self.next_check = now + 1
            self.expire()

    def activate(self, watch):
        # The latest explicit action sponsors playtests started on the TV.
        new = not self.active
        self.active.pop(watch.credential, None)
        self.active[watch.credential] = watch.identity
        if new:
            self.sup.parental.refresh()

    def sponsor(self):
        self.expire()
        return next(reversed(self.active), None)

    def internet(self, gid):
        """A separate setting keyed by slug. No inheritance from the manifest
        or from the per-game preference used by full-console developers."""
        row = self.store.db.execute("SELECT internet FROM development_projects WHERE game=?", (gid,)).fetchone()
        return bool(row[0]) if row else False

    def shared(self, gid):
        if not isinstance(gid, str) or not gid.startswith("dev:"):
            return False
        # A temporary unlock must not restore a legacy project's manifest
        # permission. Keep ordinary full-access workflows when controls are off.
        return bool(self.sup.parental.enabled or self.active or self.store.db.execute(
            "SELECT 1 FROM development_projects WHERE game=?", (gid,)).fetchone())

    def projects(self):
        return [dict(g, child_internet=self.internet(g["id"])) for g in self.store.games() if g["source"] == "dev"]

    def set_internet(self, gid, enabled):
        if (not isinstance(gid, str) or not gid.startswith("dev:") or type(enabled) is not bool
                or not self.sup.parental.installed(gid)):
            return INVALID
        gid = ":".join(parts(gid))
        with self.store.db as db:
            db.execute("INSERT OR REPLACE INTO development_projects VALUES (?,?)", (gid, enabled))
        self.sup.parental.enforce_current()
        self.sup.parental.refresh()
        return {"ok": True}

    def publish(self, watch, msg):
        """The installed agent owns the stage and holds the slug and OS update
        locks. Only this command can exchange it into the live library. A
        disconnected watch can leave an unused stage, never a queued swap."""
        slug, stage = msg.get("slug"), msg.get("stage")
        if (not isinstance(slug, str) or not SLUG.fullmatch(slug) or slug != slug.lower()
                or not isinstance(stage, str) or not re.fullmatch(r"\." + re.escape(slug) + r"\.stage-[a-z0-9_]{8}", stage)):
            return INVALID
        gid = "dev:" + slug
        if watch.project and watch.project != gid:
            return INVALID
        source, dest = self.store.dev / stage, self.store.dev / slug
        if not source.is_dir() or source.is_symlink() or dest.is_symlink():
            return INVALID
        replacing = dest.exists()
        if replacing:
            exchange(source, dest)
        else:
            source.rename(dest)
        try:
            fsync_directory(self.store.dev)
            self.store.register(slug, msg.get("title"), msg.get("pinned"),
                                development_check=lambda: self.authorized(watch.credential))
        except Exception:
            if replacing:
                exchange(source, dest)
            else:
                dest.rename(source)
            fsync_directory(self.store.dev)
            raise
        watch.project = gid
        self.sup.library.dev_published(gid)
        self.activate(watch)
        return {"ok": True}

    def command(self, conn, msg):
        """This socket is private to the installed program. It never accepts
        a command or a path supplied verbatim by the laptop."""
        op = msg.get("op")
        watch = self.watches.get(conn)
        if not watch:
            credential = msg.get("credential")
            if op != "attach" or not self.authorized(credential):
                return DENIED
            self.watches[conn] = Watch(credential)
            return {"ok": True, "arch": self.store.client.arch}

        if not self.authorized(watch.credential):
            self.expire()
            return DENIED
        if op == "check":
            return {"ok": True}
        game = self.sup.game
        dev = game if game and game.game_id.startswith("dev:") else None
        if op == "status":
            if not dev:
                return {"ok": True, "state": "idle", "game": None}
            return {"ok": True, "state": self.sup.state, "game": dev.game_id,
                    "preparing": dev.proc is None, "uptime_s": round(time.monotonic() - dev.started, 2)}
        if op == "logs":
            return {"ok": True, "log": self.last_log}
        if op == "stats":
            # Private to the installed agent. Do not use a PID from the laptop.
            if dev and dev.pid and not dev.exited.is_set():
                return {"ok": True, "pid": dev.pid, "ticks": dev.pid_start_ticks}
            return {"ok": True}
        if op in ("home", "quit"):
            if not dev or dev.dev_watch is not watch.identity:
                return {"ok": False, "error": "This watch can only control its own playtest."}
            return self.sup.home() if op == "home" else self.sup.quit()
        if self.sup.updates.blocked():
            return {"ok": False, "error": "system_update_in_progress"}
        if op == "publish":
            try:
                return self.publish(watch, msg)
            except (OSError, ValueError, sqlite3.Error):
                return {"ok": False, "error": "The project could not be published. Check the game package and access."}
        if op == "launch":
            gid = msg.get("id")
            if not isinstance(gid, str) or not gid.startswith("dev:") or not self.sup.parental.installed(gid):
                return INVALID
            gid = ":".join(parts(gid))
            if game or watch.project and watch.project != gid:
                return {"ok": False, "error": "Close the current game on the console first."}
            # A laptop can run a previously installed project without uploading.
            # Keep that project on the shared policy after the session ends.
            with self.store.db as db:
                db.execute("INSERT OR IGNORE INTO development_projects VALUES (?,0)", (gid,))
            watch.project = gid
            self.activate(watch)
            result = self.sup.launch(gid, watch=watch)
            return {"ok": True} if result is None else result
        return INVALID

    @staticmethod
    def event(msg):
        """Only the minimal playtest lifecycle used by the development kit."""
        kind = msg.get("event")
        gid = msg.get("game")
        if not isinstance(gid, str) or not gid.startswith("dev:"):
            return None
        if kind == "state":
            return {"event": kind, "state": msg["state"], "game": gid}
        if kind in ("terminated", "rejected"):
            return {"event": kind, "game": gid, "reason": msg.get("reason")}
        return None
