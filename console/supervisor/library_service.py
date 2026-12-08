"""The supervisor's library socket commands. Network I/O runs off its control loop."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import shutil
import sqlite3
import threading

from library.registry import parts
from library.store import Store
from runner.manifest import Refused
from runner.saves import chmod_dirs_nofollow

PROFILE_COMMANDS = {"profiles", "add_profile", "edit_profile", "set_profile", "delete_profile"}
LIBRARY_COMMANDS = PROFILE_COMMANDS | {
    "library", "game", "github_search", "dev_register", "download", "update", "check_update",
    "remove", "set_internet", "clear_save", "clear_data", "storage",
}
ERRORS = (ValueError, OSError, sqlite3.Error, Refused)


class LibraryService:
    def __init__(self, supervisor, home):
        self.sup = supervisor
        self.store = Store(home)
        self.store.downloads.on_change = self.changed
        self.store.db.execute("""CREATE TABLE IF NOT EXISTS launch_failures (
            game TEXT PRIMARY KEY, count INTEGER NOT NULL, pending INTEGER NOT NULL)""")
        self.installing = {}
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="library")
        self.slots = threading.BoundedSemaphore(16)

    def close(self):
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.store.close()

    def changed(self):
        self.sup.broadcast({"event": "library_changed"})

    @contextmanager
    def write_run_state(self):
        # Heartbeat, wait and startup threads live for one game. Release their
        # thread-local SQLite handles after each infrequent history write.
        try:
            with self.store.db as db:
                yield db
        finally:
            self.store.close()

    def collect_dev_stages(self, gid):
        # The SSH publisher can replace the live folder while a game is running.
        # Its previous inode became eligible for deletion when the game exited.
        def collect():
            try:
                self.store.collect_dev_stages(gid)
            except OSError as exc:
                self.sup.events.write("dev_cleanup_failed", game=gid, detail=str(exc))
        self.pool.submit(collect)

    def set_failures(self, gid, count, pending):
        with self.write_run_state() as db:
            if count or pending:
                db.execute("INSERT OR REPLACE INTO launch_failures VALUES (?,?,?)", (gid, count, pending))
            else:
                db.execute("DELETE FROM launch_failures WHERE game=?", (gid,))

    def restore_failures(self):
        with self.store.db as db:
            db.execute("UPDATE launch_failures SET count=count+1,pending=0 WHERE pending=1")
            return dict(db.execute("SELECT game,count FROM launch_failures"))

    def publish_data(self, path, usage):
        self.store.downloads.publish(Path(path), usage)

    def forget_data_size(self, path):
        self.store.downloads.invalidate(Path(path))

    def clear_cache(self, path):
        chmod_dirs_nofollow(path)
        shutil.rmtree(path)

    def mark_started(self, gid, profile):
        with self.write_run_state():
            self.store.played(gid, started=True, profile=profile)

    def add_playtime(self, gid, seconds, profile):
        with self.write_run_state():
            self.store.played(gid, seconds=seconds, profile=profile)

    def command(self, cmd, msg, conn):
        gid = msg.get("id")
        if cmd not in PROFILE_COMMANDS | {"library", "storage", "github_search", "dev_register"}:
            try:
                gid = ":".join(parts(gid))
            except ValueError as exc:
                return {"ok": False, "error": "bad_request", "detail": str(exc)}
            msg = {**msg, "id": gid}
        try:
            if cmd in PROFILE_COMMANDS:
                result = self.store.profile_command(cmd, msg, self.sup.running_game_id())
                if cmd != "profiles" and result.get("ok", True):
                    self.sup.broadcast({"event": "profiles", **self.store.profile_command("profiles", {}, None)})
                    self.changed()
                return {"ok": True, **result}
            if cmd == "library":
                games = {g["id"]: g for g in self.store.games()}
                for key, status in self.installing.items():
                    repo = key.removeprefix("github:")
                    row = games.setdefault(key, {"id": key, "name": repo, "repo": repo,
                                                "source": "github", "state": "downloading"})
                    row["download"] = status
                return {"ok": True, "games": list(games.values()), "failures": dict(self.sup.failures),
                        "profile": self.store.active}
            if cmd == "dev_register":
                key = self.store.register(msg.get("slug"), msg.get("title"), msg.get("pinned", False))
                self.sup.failures.pop(key, None)
                self.sup.save_failures(key)
                self.changed()
                return {"ok": True, "game": key, "id": key}
            if cmd in ("game", "github_search", "check_update", "storage"):
                return self.submit(cmd, msg, conn)
            if self.sup.running_game_id() == gid:
                return {"ok": False, "error": "running", "detail": "Close this game first."}
            if gid in self.installing:
                return {"ok": False, "error": "downloading", "detail": "An installation is in progress."}
            if cmd in ("download", "update"):
                if not gid.startswith("github:"):
                    raise ValueError("Only GitHub games have release downloads.")
                if cmd == "update":
                    self.store.game(gid)
                return self.submit(cmd, msg, conn)
            if cmd == "set_internet":
                result = self.store.set_internet(gid, msg.get("enabled"))
            else:
                result = getattr(self.store, cmd)(gid)
                if cmd == "remove":
                    self.sup.failures.pop(gid, None)
                    self.sup.save_failures(gid)
            self.changed()
            return {"ok": True, "id": gid, **result}
        except ERRORS as exc:
            return {"ok": False, "error": "library_error", "detail": str(exc), "id": gid}

    def submit(self, cmd, msg, conn):
        if not self.slots.acquire(blocking=False):
            return {"ok": False, "error": "busy", "detail": "Library is busy. Try again shortly.",
                    "id": msg.get("id"), "query": msg.get("query")}
        install = cmd in ("download", "update")
        if install:
            status = {"event": "download", "id": msg["id"], "state": "downloading",
                      "updating": cmd == "update"}
            self.installing[msg["id"]] = status
            self.sup.broadcast(status)
        self.pool.submit(self.worker, cmd, msg, conn)
        if install:
            return {"ok": True, "id": msg["id"]}
        return None

    def worker(self, cmd, msg, conn):
        gid = msg.get("id")
        install = cmd in ("download", "update")
        try:
            if cmd == "github_search":
                query = msg.get("query", "")
                payload = {"games": self.store.search(query), "query": query}
            elif cmd == "storage":
                payload = self.store.storage()
            elif install:
                payload = {"game": self.store.install(gid)}
            else:
                try:
                    rec = self.store.preview(gid, refresh=(cmd == "check_update"))
                except ERRORS as exc:
                    if cmd == "check_update":
                        raise
                    # Installed games stay playable offline.
                    try:
                        rec = self.store.summary(self.store.game(gid), detail=True)
                        rec.pop("update_needed", None)
                    except ValueError:
                        raise exc
                if rec.get("repo") and rec.get("state") == "installed" and rec.get("update_needed") is not None:
                    rec["update"] = {"state": "available" if rec["update_needed"] else "up_to_date",
                                     "version": rec.get("latest_tag")}
                payload = {"game": rec}
            result = {"ok": True, **payload}
        except ERRORS as exc:
            result = {"ok": False, "error": "library_error", "detail": str(exc)}
        except Exception as exc:
            self.sup.events.write("library_error", cmd=cmd, error=repr(exc))
            result = {"ok": False, "error": "internal_error", "detail": str(exc)}
        finally:
            self.store.close()
            self.slots.release()
        with self.sup.lock:
            if install:
                self.installing.pop(gid, None)
                if result["ok"]:
                    self.sup.failures.pop(gid, None)
                    self.sup.save_failures(gid)
                self.sup.broadcast({"event": "download", "id": gid, "updating": cmd == "update",
                                    "state": "installed" if result["ok"] else "failed",
                                    "error": None if result["ok"] else {"detail": result["detail"]}})
                self.changed()
            else:
                if cmd == "game" and result["ok"] and gid in self.installing:
                    result["game"]["download"] = self.installing[gid]
                if cmd == "check_update" and result["ok"]:
                    self.sup.broadcast({"event": "update_check", "id": gid, "update": result["game"].get("update")})
                self.sup.reply(conn, {"reply_to": cmd, "id": gid, "query": msg.get("query"), **result})
