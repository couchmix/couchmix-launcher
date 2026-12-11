"""The supervisor's library socket commands. Network I/O runs off its control loop."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import shutil
import sqlite3
import threading
import time

from library import web_runtime
from library.github import CHANNELS, ReleaseError
from library.registry import parts
from library.store import MissingGame, ProgramChoiceRequired, Store
from runner import web_runtime_pins
from runner.manifest import Refused
from runner.saves import chmod_dirs_nofollow

PROFILE_COMMANDS = {"profiles", "add_profile", "edit_profile", "set_profile", "delete_profile"}
LIBRARY_COMMANDS = PROFILE_COMMANDS | {
    "library", "game", "github_search", "github_cover", "dev_register", "download", "update", "check_update",
    "select_program", "cancel_program", "set_program", "remove", "set_internet", "clear_save", "clear_data", "storage",
    "set_channel", "set_default_channel", "web_runtime", "install_web_runtime",
}
LIBRARY_MUTATIONS = LIBRARY_COMMANDS - {"profiles", "library", "game", "storage", "github_search", "github_cover", "check_update", "web_runtime"}
# Commands that name no game, or validate their own.
UNSCOPED = PROFILE_COMMANDS | {"library", "storage", "github_search", "dev_register", "set_default_channel",
                              "web_runtime", "install_web_runtime"}
ERRORS = (ValueError, OSError, sqlite3.Error, Refused)


class _PollDeferred(Exception):
    """The poller no longer has a slot for a follow-up request."""


def release_tag(tag):
    """A GitHub release tag the player picked: None for the channel's own."""
    if tag is None:
        return None
    if (
        not isinstance(tag, str)
        or not 0 < len(tag) <= 256
        or not tag.isprintable()
        or any(c.isspace() for c in tag)
        or "\\" in tag
        or any(part in ("", ".", "..") for part in tag.split("/"))
    ):
        raise ValueError("Invalid release tag.")
    return tag


def bad_request(detail, gid=None):
    return {"ok": False, "error": "bad_request", "detail": detail, "id": gid}


class LibraryService:
    def __init__(self, supervisor, home, *, poll_startup_delay=60, poll_spacing=600, poll_interval=8 * 3600):
        self.sup = supervisor
        self.store = Store(home)
        self.store.downloads.on_change = self.changed
        self.store.db.execute("""CREATE TABLE IF NOT EXISTS launch_failures (
            game TEXT PRIMARY KEY, count INTEGER NOT NULL, pending INTEGER NOT NULL)""")
        self.installing = {}
        self.pending_programs = {}
        self.failed_downloads = OrderedDict()
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="library")
        self.slots = threading.BoundedSemaphore(16)
        self.cover_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="cover")
        self.cover_slots = threading.BoundedSemaphore(8)
        self.poll_spacing = poll_spacing
        self.poll_interval = poll_interval
        self.poll_stop = threading.Event()
        self.poll_thread = threading.Thread(target=self._poll_loop, args=(poll_startup_delay,),
                                            name="update-poller", daemon=True)
        self.poll_thread.start()

    def close(self):
        self.poll_stop.set()
        self.poll_thread.join()
        self.cover_pool.shutdown(wait=True, cancel_futures=True)
        self.pool.shutdown(wait=True, cancel_futures=True)
        for gid, pending in list(self.pending_programs.items()):
            retired = self.store.detach_pending(gid, pending["pending_dir"])
            if retired:
                self.store.retire_detached(retired)
        self.pending_programs.clear()
        self.store.close()

    def changed(self):
        self.sup.broadcast({"event": "library_changed"})

    def _poll_loop(self, delay):
        while not self.poll_stop.wait(delay):
            try:
                self.poll_once()
            except Exception as exc:
                if not self.poll_stop.is_set():
                    self.sup.events.write("update_poll_error", error=repr(exc))
            delay = self.poll_spacing

    def _poll_candidate(self, claim=None):
        if self.poll_stop.is_set() or self.installing:
            return None
        return self.store.next_due(interval=self.poll_interval, spacing=self.poll_spacing, claim=claim)

    def poll_once(self):
        """Check one installed game's release channel without starting a download."""
        try:
            candidate = self._poll_candidate()
            if not candidate:
                return
            gid, repo, channel = candidate

            def claim_request():
                if not self._poll_candidate(claim=candidate):
                    raise _PollDeferred

            def before_next_request():
                # A redirect or stable release outside the first page needs its own slot.
                wait_for = self.poll_spacing
                while True:
                    if self.poll_stop.wait(wait_for):
                        raise _PollDeferred
                    wait_for = self.store.poll_wait(spacing=self.poll_spacing)
                    if wait_for <= 0:
                        return

            checked_at = time.time()
            try:
                found = self.store.client.releases(repo, channel=channel, refresh=True,
                                                   before_next_request=before_next_request, claim_request=claim_request)
                selected = found["selected"]
                checked_at = found["checked_at"]
            except (_PollDeferred, MissingGame):
                return
            except ReleaseError as exc:
                if exc.kind in ("offline", "rate_limited"):
                    return
                selected = None
            except ValueError:
                selected = None
            if not self.poll_stop.is_set() and self.store.record_check(gid, channel, selected, now=checked_at):
                self.changed()
        finally:
            self.store.close()

    @contextmanager
    def write_run_state(self):
        # Window notification, wait and startup threads live for one game. Release their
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
        if cmd not in UNSCOPED:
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
                for key, status in self.failed_downloads.items():
                    if key in games:
                        games[key]["download"] = status
                pending_summaries = {
                    k: {ek: ev for ek, ev in v["event"].items() if ek != "candidates"}
                    for k, v in self.pending_programs.items()
                }
                for key, status in pending_summaries.items():
                    repo = key.removeprefix("github:")
                    row = games.setdefault(key, {"id": key, "name": repo, "repo": repo,
                                                 "source": "github", "state": "not_installed"})
                    row["download"] = status
                for key, status in self.installing.items():
                    repo = key.removeprefix("github:")
                    row = games.setdefault(key, {"id": key, "name": repo, "repo": repo,
                                                "source": "github", "state": "downloading"})
                    row["download"] = status
                downloads = {**self.failed_downloads, **pending_summaries, **self.installing}
                return {"ok": True, "games": list(games.values()), "failures": dict(self.sup.failures),
                        "profile": self.store.active, "downloads": downloads,
                        "default_channel": self.store.default_channel()}
            if cmd == "set_default_channel":
                if msg.get("channel") not in CHANNELS:
                    return bad_request("The release channel must be stable or prerelease.")
                result = self.store.set_default_channel(msg["channel"])
                self.changed()
                return {"ok": True, **result}
            if cmd == "set_channel":
                # Only a preference: allowed before install, while playing or downloading.
                channel = msg.get("channel")
                if "channel" not in msg or (channel is not None and channel not in CHANNELS):
                    return bad_request("The release channel must be stable, prerelease or null.", gid)
                if not gid.startswith("github:"):
                    return bad_request("Only GitHub games have release channels.", gid)
                result = self.store.set_channel(gid, channel)
                self.changed()
                return {"ok": True, **result}
            if cmd == "web_runtime":
                pin = web_runtime_pins.ASSETS[self.store.client.arch]
                return {"ok": True, "release": web_runtime_pins.RELEASE, **pin,
                        "installed": self.store.web_runtime() is not None}
            if cmd == "install_web_runtime":
                stage = msg.get("stage")
                if not isinstance(stage, str) or not web_runtime.UPLOAD.fullmatch(stage):
                    return bad_request("Invalid runtime upload.")
                return self.submit(cmd, msg, conn)
            if cmd == "dev_register":
                key = self.store.register(msg.get("slug"), msg.get("title"), msg.get("pinned", False),
                                          generation=msg.get("generation"))
                self.sup.failures.pop(key, None)
                try:
                    self.sup.save_failures(key)
                except (OSError, sqlite3.Error) as exc:
                    self.sup.events.write("failure_reset_error", game=key, detail=str(exc))
                self.changed()
                return {"ok": True, "game": key, "id": key}
            if cmd in ("game", "github_search", "github_cover", "check_update", "storage"):
                return self.submit(cmd, msg, conn)
            if self.sup.running_game_id() == gid:
                return {"ok": False, "error": "running", "detail": "Close this game first."}
            if gid in self.installing:
                return {"ok": False, "error": "downloading", "detail": "An installation is in progress."}
            if cmd in ("download", "update"):
                if not gid.startswith("github:"):
                    raise ValueError("Only GitHub games have release downloads.")
                try:
                    release_tag(msg.get("tag"))
                except ValueError as exc:
                    return bad_request(str(exc), gid)
                if cmd == "update":
                    self.store.game(gid)
                return self.submit(cmd, msg, conn)
            if cmd == "select_program":
                pending = self.pending_programs.get(gid)
                if not pending:
                    return {"ok": False, "error": "not_pending",
                            "detail": "No installation is waiting for a launch program.", "id": gid}
                program = msg.get("program")
                if not isinstance(program, str) or program not in pending["candidates"]:
                    return {"ok": False, "error": "bad_request",
                            "detail": "Choose one of the available launch programs.", "id": gid}
                return self.submit(cmd, {**msg, "_pending": pending}, conn)
            if cmd == "cancel_program":
                pending = self.pending_programs.pop(gid, None)
                if not pending:
                    return {"ok": False, "error": "not_pending",
                            "detail": "No installation is waiting for a launch program.", "id": gid}
                self._retire_pending_async(gid, pending["pending_dir"])
                self.sup.broadcast({
                    "event": "download", "id": gid, "updating": pending["updating"],
                    "state": "cancelled", "error": None,
                })
                self.changed()
                return {"ok": True, "id": gid}
            if cmd == "set_program":
                program = msg.get("program")
                if not isinstance(program, str) or not program:
                    raise ValueError("Choose a launch program.")
                return self.submit(cmd, msg, conn)
            if cmd == "set_internet":
                result = self.store.set_internet(gid, msg.get("enabled"))
            else:
                if cmd == "remove":
                    self._discard_pending(gid)
                result = getattr(self.store, cmd)(gid)
                if cmd == "remove":
                    self.failed_downloads.pop(gid, None)
                    self.sup.failures.pop(gid, None)
                    self.sup.save_failures(gid)
            self.changed()
            return {"ok": True, "id": gid, **result}
        except ERRORS as exc:
            return {"ok": False, "error": "library_error", "detail": str(exc), "id": gid}

    def _discard_pending(self, gid):
        pending = self.pending_programs.pop(gid, None)
        if pending:
            self._retire_pending_async(gid, pending["pending_dir"])

    def _retire_pending_async(self, gid, pending_dir):
        retired = self.store.detach_pending(gid, pending_dir)
        if not retired:
            return
        def cleanup():
            try:
                self.store.retire_detached(retired)
            except OSError as exc:
                self.sup.events.write("pending_cleanup_failed", game=gid, detail=str(exc))
            finally:
                self.store.close()
        self.pool.submit(cleanup)

    def submit(self, cmd, msg, conn):
        pool, slots = (self.cover_pool, self.cover_slots) if cmd == "github_cover" else (self.pool, self.slots)
        if not slots.acquire(blocking=False):
            return {"ok": False, "error": "busy", "detail": "Library is busy. Try again shortly.",
                    "id": msg.get("id"), "query": msg.get("query"), "ref": msg.get("ref")}
        install = cmd in ("download", "update", "select_program")
        if install:
            if cmd == "select_program":
                pending = self.pending_programs.pop(msg["id"], msg["_pending"])
                msg = {**msg, "_pending": pending}
                status = {"event": "download", "id": msg["id"], "state": "verifying",
                          "updating": pending["updating"]}
            else:
                self._discard_pending(msg["id"])
                status = {"event": "download", "id": msg["id"], "state": "downloading",
                          "updating": cmd == "update"}
            self.installing[msg["id"]] = status
            self.failed_downloads.pop(msg["id"], None)
            self.sup.broadcast(status)
        pool.submit(self.worker, cmd, msg, conn, slots)
        if install:
            return {"ok": True, "id": msg["id"]}
        return None

    def prepare_web_game(self, game):
        """The active slot can request a new pin after an OS upgrade.
        Run on the launch worker so the TV can still cancel or open Home."""
        installed = self.store.web_runtime()
        if installed:
            return installed
        last = 0

        def progress(state, got, total):
            nonlocal last
            with self.sup.lock:
                if game.kill_reason or self.sup.game is not game:
                    raise ReleaseError("cancelled", "Launch cancelled.")
                now = time.monotonic()
                if got and got != total and now - last < 0.25:
                    return
                if got:
                    last = now
                self.sup.broadcast({"event": "web_runtime", "game": game.game_id, "state": state,
                                    "got": got, "total": total}, droppable=0 < got < total)

        try:
            progress("web_runtime", 0, 0)
            runtime = self.store.ensure_web_runtime(progress=progress)
            progress("ready", 0, 0)
            return runtime
        finally:
            self.store.close()

    def install(self, cmd, gid, tag=None):
        started = time.monotonic()
        last = 0

        def progress(state, got, total):
            nonlocal last
            now = time.monotonic()
            if state in ("downloading", "web_runtime") and 0 < got < total and now - last < 0.25:
                return
            last = now
            event = {"event": "download", "id": gid, "state": state, "updating": cmd == "update",
                     "got": got, "total": total, "rate": int(got / max(now - started, 0.001))}
            with self.sup.lock:
                self.installing[gid] = event
                self.sup.broadcast(event, droppable=state in ("downloading", "web_runtime") and 0 < got < total)

        return self.store.install(gid, progress=progress, tag=tag)

    def worker(self, cmd, msg, conn, slots):
        gid = msg.get("id")
        install = cmd in ("download", "update", "select_program")
        updating = msg["_pending"]["updating"] if cmd == "select_program" else (cmd == "update")
        choice_required = None
        try:
            if cmd == "github_search":
                query = msg.get("query", "")
                payload = {"games": self.store.search(query), "query": query}
            elif cmd == "github_cover":
                ref = msg.get("ref", "HEAD")
                payload = {"cover_file": self.store.tile_cover(gid, ref), "ref": ref}
            elif cmd == "storage":
                payload = self.store.storage()
            elif cmd == "install_web_runtime":
                archive = self.store.meta / msg["stage"] / "bundle"
                self.store.ensure_web_runtime(archive=archive)
                payload = {"installed": True}
            elif cmd == "set_program":
                payload = self.store.set_program(gid, msg.get("program"))
            elif cmd == "select_program":
                pending = msg["_pending"]
                try:
                    game = self.store.complete_pending(
                        gid, pending["pending_dir"], pending["tag"], pending["asset_id"], msg.get("program"),
                        prerelease=pending.get("prerelease", False), opt_in=pending.get("opt_in", False),
                    )
                except Exception:
                    retired = self.store.detach_pending(gid, pending["pending_dir"])
                    if retired:
                        self.store.retire_detached(retired)
                    raise
                payload = {"game": game}
            elif install:
                payload = {"game": self.install(cmd, gid, release_tag(msg.get("tag")))}
            else:
                try:
                    rec = self.store.preview(gid, refresh=(cmd == "check_update"))
                except ERRORS as exc:
                    if cmd == "check_update":
                        raise
                    # Installed games stay playable offline.
                    try:
                        rec = self.store.summary(self.store.game(gid), detail=True)
                    except ValueError:
                        raise exc
                else:
                    if rec.get("state") == "installed" and "latest_tag" in rec:
                        rec["update"] = {"state": "available" if rec["update_needed"] else "up_to_date",
                                         "version": rec.get("latest_tag"),
                                         "prerelease": bool(rec.get("latest_prerelease")),
                                         "downgrade": bool(rec.get("downgrade"))}
                payload = {"game": rec}
            result = {"ok": True, **payload}
        except ProgramChoiceRequired as exc:
            choice_required = exc
            result = None
        except MissingGame as exc:
            result = {"ok": False, "error": "no_such_game", "detail": str(exc)}
        except ReleaseError as exc:
            result = {"ok": False, "error": exc.kind, "detail": str(exc)}
            if exc.available_arches:
                result["available_arches"] = exc.available_arches
        except ERRORS as exc:
            result = {"ok": False, "error": "library_error", "detail": str(exc)}
        except Exception as exc:
            self.sup.events.write("library_error", cmd=cmd, error=repr(exc))
            result = {"ok": False, "error": "internal_error", "detail": str(exc)}
        finally:
            self.store.close()
            slots.release()
        with self.sup.lock:
            if choice_required is not None:
                self.installing.pop(gid, None)
                event = {
                    "event": "download", "id": gid, "updating": updating,
                    "state": "choose_program", "candidates": list(choice_required.candidates), "error": None,
                }
                self.pending_programs[gid] = {
                    "pending_dir": choice_required.pending_dir,
                    "tag": choice_required.tag,
                    "asset_id": choice_required.asset_id,
                    "prerelease": choice_required.prerelease,
                    "opt_in": choice_required.opt_in,
                    "candidates": list(choice_required.candidates),
                    "updating": updating,
                    "event": event,
                }
                self.sup.broadcast(event)
                self.changed()
            elif install:
                self.installing.pop(gid, None)
                if result["ok"]:
                    self.sup.failures.pop(gid, None)
                    self.sup.save_failures(gid)
                event = {"event": "download", "id": gid, "updating": updating,
                         "state": "installed" if result["ok"] else "failed",
                         "error": None if result["ok"] else {"kind": result["error"], "detail": result["detail"]}}
                if not result["ok"]:
                    if "available_arches" in result:
                        event["error"]["available_arches"] = result["available_arches"]
                    self.failed_downloads[gid] = event
                    if len(self.failed_downloads) > 64:
                        self.failed_downloads.popitem(last=False)
                self.sup.broadcast(event)
                self.changed()
            else:
                if cmd == "game" and result["ok"]:
                    pending = self.pending_programs.get(gid)
                    transfer = (self.installing.get(gid)
                                or (pending["event"] if pending else None)
                                or self.failed_downloads.get(gid))
                    if transfer:
                        result["game"]["download"] = transfer
                if cmd == "check_update" and result["ok"] and "update" in result["game"]:
                    self.sup.broadcast({"event": "update_check", "id": gid, "update": result["game"]["update"]})
                if cmd == "set_program" and result["ok"]:
                    self.changed()
                self.sup.reply(conn, {"reply_to": cmd, "id": gid, "query": msg.get("query"),
                                      "ref": msg.get("ref"), **result})
