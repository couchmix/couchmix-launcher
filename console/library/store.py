"""Persistent directory-game installs, local profiles, play history and storage."""

import errno
import fcntl
import json
import os
import secrets
import sqlite3
import tarfile
import tempfile
import threading
import time
import zipfile
import zlib
from contextlib import contextmanager
from dataclasses import asdict, replace
from pathlib import Path

from runner.architecture import asset_target
from runner.saves import DISK_RESERVE

from . import archives, web_runtime
from .game_data import GameData, remove_tree
from .github import CACHE_TTL, CHANNELS, GitHub, ReleaseError, newer
from .registry import MultiplePrograms, SLUG, canonical_id, directory_record, parts, repository, tree_size

HISTORY_SCHEMA = """CREATE TABLE IF NOT EXISTS history (
    profile TEXT REFERENCES profiles ON DELETE CASCADE, game TEXT NOT NULL,
    account TEXT NOT NULL DEFAULT '', last_played REAL, playtime_s REAL DEFAULT 0,
    play_count INTEGER DEFAULT 0, save_cleared_at REAL, PRIMARY KEY(profile,game,account)
)"""


class MissingGame(ValueError):
    """The public game ID is valid and has no installed record."""


class ProgramChoiceRequired(Exception):
    """An unpacked release has multiple launch programs and needs a user choice."""

    def __init__(self, *, gid, candidates, pending_dir, tag, asset_id, prerelease=False, opt_in=False):
        super().__init__(f"Choose a launch program for {gid}.")
        self.gid = gid
        self.candidates = tuple(candidates)
        self.pending_dir = Path(pending_dir)
        self.tag = tag
        self.asset_id = asset_id
        self.prerelease = bool(prerelease)
        self.opt_in = bool(opt_in)


def fsync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Store:
    def __init__(self, home):
        self.root = Path(home).resolve()
        self.dev = self.root / "dev"
        self.meta = self.root / "meta"
        self.saves = self.root / "saves"
        self.caches = self.root / "caches"
        self.runtimes = self.root / "runtimes"
        self.github = self.root / "github"
        self.locks = self.meta / "dev-locks"
        self.downloads = GameData(self.root / "data")
        self.local = threading.local()
        self.stage_cleanup = threading.RLock()
        self.transfer = threading.Lock()  # serialize game installs
        for path in (self.dev, self.meta, self.saves, self.github, self.locks, self.meta / "github-locks"):
            path.mkdir(parents=True, exist_ok=True)
        with (self.meta / "library-init.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS games (
                    id TEXT PRIMARY KEY, source TEXT NOT NULL, title TEXT NOT NULL, install_dir TEXT NOT NULL,
                    cover TEXT, pinned INTEGER NOT NULL, size INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS profiles (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, avatar INTEGER NOT NULL, created REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS current (slot INTEGER PRIMARY KEY CHECK(slot=1), profile TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS game_settings (game TEXT PRIMARY KEY, internet INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS game_programs (game TEXT PRIMARY KEY, program TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS library_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS game_channels (game TEXT PRIMARY KEY, channel TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS game_updates (
                    game TEXT PRIMARY KEY REFERENCES games(id) ON DELETE CASCADE,
                    checked_at REAL NOT NULL, channel TEXT NOT NULL, tag TEXT, asset_id TEXT
                );
            """)
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                history = {r[1] for r in self.db.execute("PRAGMA table_info(history)")}
                if history and "account" not in history:
                    # Earlier directory consoles tracked each game's history by profile only.
                    self.db.execute("ALTER TABLE history RENAME TO history_legacy")
                self.db.execute(HISTORY_SCHEMA)
                if history and "account" not in history:
                    fields = "profile,game,last_played,playtime_s,play_count,save_cleared_at"
                    self.db.execute(f"INSERT INTO history({fields}) SELECT {fields} FROM history_legacy")
                    self.db.execute("DROP TABLE history_legacy")
                columns = {r[1] for r in self.db.execute("PRAGMA table_info(games)")}
                for field, decl in (
                    ("tag", "TEXT"),
                    ("description", "TEXT NOT NULL DEFAULT ''"),
                    ("asset_id", "TEXT"),
                    ("players", "INTEGER"),
                    ("default_internet", "INTEGER NOT NULL DEFAULT 0"),
                    ("program", "TEXT"),
                    ("candidates", "TEXT NOT NULL DEFAULT '[]'"),
                    ("prerelease", "INTEGER NOT NULL DEFAULT 0"),
                ):
                    if field not in columns:
                        self.db.execute(f"ALTER TABLE games ADD COLUMN {field} {decl}")
                if not self.profiles():
                    self._init_profiles()
                self.db.execute("DROP VIEW IF EXISTS release_checks")
                self.db.execute("""CREATE VIEW release_checks AS
                    SELECT g.id AS game, g.channel, u.checked_at,
                        u.tag IS NOT NULL AND u.asset_id IS NOT NULL AND
                        (u.tag IS NOT g.tag OR u.asset_id IS NOT g.asset_id) AS update_needed
                    FROM (
                        SELECT g.id, g.tag, g.asset_id, COALESCE(
                            CASE WHEN c.channel IN ('stable', 'prerelease') THEN c.channel END,
                            (SELECT value FROM library_settings
                             WHERE key='default_channel' AND value IN ('stable', 'prerelease')),
                            'stable') AS channel
                        FROM games g LEFT JOIN game_channels c ON c.game=g.id
                        WHERE g.source='github'
                    ) g LEFT JOIN game_updates u ON u.game=g.id AND u.channel=g.channel""")
            self.reconcile()
        self.client = GitHub(self.meta)

    @property
    def db(self):
        if not hasattr(self.local, "db"):
            self.local.db = sqlite3.connect(self.meta / "library.sqlite3", timeout=12)
            self.local.db.row_factory = sqlite3.Row
            self.local.db.execute("PRAGMA foreign_keys=ON")
        return self.local.db

    def close(self):
        if hasattr(self.local, "db"):
            self.local.db.close()
            del self.local.db

    def _init_profiles(self):
        try:
            data = json.loads((self.root / "profiles.json").read_text())
        except (OSError, ValueError):
            data = {}
        rows = []
        if isinstance(data, dict):
            for row in data.get("profiles", []):
                if (
                    isinstance(row, dict)
                    and isinstance(row.get("id"), str)
                    and SLUG.fullmatch(row["id"])
                    and isinstance(row.get("name"), str)
                    and row["name"]
                    and row["id"] not in [r[0] for r in rows]
                ):
                    rows.append(
                        (row["id"], row["name"], row.get("avatar") or 0, row.get("created") or time.time())
                    )
        rows = rows or [("default", "Player 1", 0, time.time())]
        active = data.get("active") if isinstance(data, dict) else None
        if active not in [r[0] for r in rows]:
            active = rows[0][0]
        self.db.executemany("INSERT INTO profiles VALUES (?,?,?,?)", rows)
        self.db.execute("INSERT OR REPLACE INTO current VALUES (1,?)", (active,))

    @property
    def active(self):
        return self.db.execute("SELECT profile FROM current").fetchone()[0]

    def profiles(self):
        return [dict(row) for row in self.db.execute("SELECT * FROM profiles ORDER BY created, id")]

    def profile_command(self, cmd, msg, running):
        rows = self.profiles()
        if cmd == "profiles":
            return {"profiles": rows, "active": self.active, "max": 8}
        pid = msg.get("id")
        row = next((r for r in rows if r["id"] == pid), None)
        if cmd != "add_profile" and not row:
            return {"ok": False, "error": "no_such_profile"}
        if cmd in ("add_profile", "edit_profile"):
            name = msg.get("name", (row or {}).get("name"))
            if not isinstance(name, str) or not (1 <= len(name.strip()) <= 16) or not name.strip().isprintable():
                return {"ok": False, "error": "bad_name"}
            name = name.strip()
            if any(r["name"].casefold() == name.casefold() and r != row for r in rows):
                return {"ok": False, "error": "name_taken"}
            avatar = msg.get("avatar", (row or {}).get("avatar", len(rows) % 32))
            if type(avatar) is not int or not 0 <= avatar < 32:
                return {"ok": False, "error": "bad_avatar"}
            if cmd == "add_profile":
                if len(rows) >= 8:
                    return {"ok": False, "error": "too_many"}
                pid = "p" + secrets.token_hex(8)
                with self.db:
                    self.db.execute("INSERT INTO profiles VALUES (?,?,?,?)", (pid, name, avatar, time.time()))
            else:
                with self.db:
                    self.db.execute("UPDATE profiles SET name=?, avatar=? WHERE id=?", (name, avatar, pid))
            return {"id": pid}
        if cmd == "set_profile":
            if running and pid != self.active:
                return {"ok": False, "error": "game"}
            changed = pid != self.active
            with self.db:
                self.db.execute("UPDATE current SET profile=?", (pid,))
            return {"active": pid, "changed": changed}
        if cmd == "delete_profile":
            if len(rows) == 1:
                return {"ok": False, "error": "last_profile"}
            if running and pid == self.active:
                return {"ok": False, "error": "game"}
            path = self.saves / pid
            with self.db:
                self.db.execute("DELETE FROM profiles WHERE id=?", (pid,))
                if pid == self.active:
                    self.db.execute("UPDATE current SET profile=?", (self.profiles()[0]["id"],))
            removed = path.exists()
            if removed:
                remove_tree(path)
            if (self.caches / pid).is_dir():
                remove_tree(self.caches / pid)
            return {"active": self.active, "saves_removed": removed}
        raise ValueError("Unknown profile command.")

    def _upsert(self, record):
        fields = asdict(record)
        keys = ",".join(fields)
        values = ",".join("?" for _ in fields)
        # Replacing an installation also drops its release check via ON DELETE CASCADE.
        self.db.execute(f"INSERT OR REPLACE INTO games({keys}) VALUES ({values})", tuple(fields.values()))

    def _lock_path(self, gid):
        source, slug = parts(gid)
        if source == "dev":
            return self.locks / (slug + ".lock")
        return self.meta / "github-locks" / (slug.replace("/", ":") + ".lock")

    def _lock_publication(self, handle, mode):
        # Only the supervisor's own short cleanup rename may delay a user operation.
        # A launch or a deployment in a separate SSH process still reports busy immediately.
        with self.stage_cleanup:
            fcntl.flock(handle, mode | fcntl.LOCK_NB)

    @contextmanager
    def _publication(self, gid):
        with self._lock_path(gid).open("a") as handle:
            try:
                self._lock_publication(handle, fcntl.LOCK_EX)
            except BlockingIOError as exc:
                raise ValueError("This game is being launched or updated. Try again shortly.") from exc
            yield

    def hold_launch(self, gid):
        handle = self._lock_path(gid).open("a")
        try:
            self._lock_publication(handle, fcntl.LOCK_SH)
            path = self.game(gid)["install_dir"]
            directory = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
            try:
                fcntl.flock(directory, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BaseException:
                os.close(directory)
                raise
        except BaseException:
            handle.close()
            raise
        return handle, directory

    @staticmethod
    def _retire(path, *, detach=False):
        # A running process may still have this tree bound as its /app.
        fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            if detach:
                retired = path.with_name(".removed-" + secrets.token_hex(12))
                path.rename(retired)
                return retired
            remove_tree(path)
        finally:
            os.close(fd)

    def _clear_dev_stages(self, slug):
        for path in self.dev.glob("." + slug + ".stage-*"):
            if path.is_dir() and not path.is_symlink():
                self._retire(path)

    def collect_dev_stages(self, gid):
        _, slug = parts(gid)
        candidates = list(self.dev.glob("." + slug + ".stage-*"))
        if not candidates:
            return
        retired = []
        try:
            with self.stage_cleanup, self._publication(gid):
                for path in candidates:
                    if path.is_dir() and not path.is_symlink():
                        detached = self._retire(path, detach=True)
                        if detached:
                            retired.append(detached)
        except ValueError:
            # The SSH publisher owns its stage until it has finished or rolled back.
            return
        finally:
            for path in retired:
                # Once renamed, nobody can publish this tree. Delete it off the user path.
                self._retire(path)

    def _cleanup(self, gid):
        _, repo = parts(gid)
        parent = self.github / repo
        rec = self.db.execute("SELECT install_dir FROM games WHERE id=?", (gid,)).fetchone()
        keep = Path(rec[0]) if rec else None
        if parent.is_dir():
            for path in parent.iterdir():
                if (
                    path != keep
                    and path.name.startswith((".stage-", ".pending-", ".removed-", "release-"))
                    and path.is_dir()
                    and not path.is_symlink()
                ):
                    try:
                        self._retire(path)
                    except FileNotFoundError:
                        pass

    def reconcile(self):
        # Keep previous saves even when a retired source or architecture cannot run here.
        with self.db:
            self.db.execute("DELETE FROM games WHERE source NOT IN ('github','dev')")
            for row in self.db.execute("SELECT * FROM games").fetchall():
                try:
                    source, slug = parts(row["id"])
                    path = Path(row["install_dir"])
                    if (
                        source != row["source"]
                        or not path.is_dir()
                        or path.is_symlink()
                        or (source == "dev" and path != self.dev / slug)
                        or (
                            source == "github"
                            and (path.parent != self.github / slug or not path.name.startswith("release-"))
                        )
                    ):
                        raise ValueError("Invalid install directory.")
                except (OSError, ValueError):
                    self.db.execute("DELETE FROM games WHERE id=?", (row["id"],))
            self.db.execute("DELETE FROM game_updates WHERE game NOT IN (SELECT id FROM games WHERE source='github')")
        # The SSH guest may have exited after publishing the folder, before registration.
        # Reading its published directory under the same lock also refreshes old metadata.
        for path in self.dev.iterdir():
            # A completed live reload can leave the old tree pinned until the game exits.
            slug, stage, _ = path.name.removeprefix(".").rpartition(".stage-")
            if path.name.startswith(".") and stage and SLUG.fullmatch(slug):
                try:
                    with self._publication("dev:" + slug):
                        if path.is_dir() and not path.is_symlink():
                            self._retire(path)
                except (ValueError, FileNotFoundError):
                    pass  # Another publication owns this staging directory.
                continue
            if path.name.startswith(".removed-") and path.is_dir() and not path.is_symlink():
                self._retire(path)
                continue
            if not path.is_dir() or path.is_symlink() or not SLUG.fullmatch(path.name):
                continue
            gid = "dev:" + path.name
            try:
                with self._publication(gid):
                    old = self.db.execute("SELECT title,pinned FROM games WHERE id=?", (gid,)).fetchone()
                    try:
                        self.register(path.name, old["title"] if old else None, bool(old and old["pinned"]))
                    except ValueError:
                        with self.db:
                            self.db.execute("DELETE FROM games WHERE id=?", (gid,))
            except (ValueError, FileNotFoundError):
                continue
        # Recover orphaned generations, including a first install interrupted before commit.
        for path in self.github.glob("*/*"):
            try:
                gid = "github:" + repository(path.relative_to(self.github).as_posix())
                with self._publication(gid):
                    self._cleanup(gid)
            except (ValueError, FileNotFoundError):
                continue
        self.downloads.reconcile(row[0] for row in self.db.execute("SELECT id FROM games"))
        web_runtime.collect_uploads(self.meta)
        web_runtime.collect(self.runtimes / "web")

    def register(self, slug, title=None, pinned=False, generation=None):
        if not isinstance(slug, str) or not SLUG.fullmatch(slug) or type(pinned) is not bool:
            raise ValueError("Invalid developer game registration.")
        if title is not None and (not isinstance(title, str) or not 0 < len(title) <= 256):
            raise ValueError("Invalid developer game title.")
        gid = "dev:" + slug
        path = self.dev / slug
        with self.db:
            # Serialize against SSH publication rollback before observing the inode. A
            # delayed registration can never bless the wrong version after a lost reply.
            self.db.execute("BEGIN IMMEDIATE")
            st = path.lstat()
            current = f"dev:{st.st_dev}:{st.st_ino}"
            if generation is not None and generation != current:
                raise ValueError("The staged game directory is no longer current.")
            record = directory_record(gid, path, title, pinned, asset_id=current)
            for base in [self.downloads.root, *(self.saves / p["id"] for p in self.profiles())]:
                old, dest = base / ("dev-" + slug), base / "dev" / slug
                if old.is_dir() and not old.is_symlink() and not os.path.lexists(dest):
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    old.rename(dest)
                    fsync_dir(dest.parent)
                    fsync_dir(base)
            self._upsert(record)
        return gid

    def game(self, gid):
        source, slug = parts(gid)
        row = self.db.execute("SELECT * FROM games WHERE id=?", (source + ":" + slug,)).fetchone()
        if row is None:
            raise MissingGame("Game is not installed.")
        return {**dict(row), "state": "installed"}

    def games(self):
        rows = self.db.execute(
            """SELECT g.*, h.last_played, h.playtime_s, h.play_count, u.update_needed
            FROM games g LEFT JOIN history h ON h.game=g.id AND h.profile=? AND h.account=''
            LEFT JOIN release_checks u ON u.game=g.id
            ORDER BY COALESCE(h.last_played,0) DESC, g.title COLLATE NOCASE""",
            (self.active,),
        )
        return [self._tile(r) for r in rows]

    @staticmethod
    def _parse_candidates(value):
        if isinstance(value, list):
            return [c for c in value if isinstance(c, str)]
        try:
            raw = json.loads(value or "[]")
        except (TypeError, ValueError):
            return []
        return [c for c in raw if isinstance(c, str)] if isinstance(raw, list) else []

    def _tile(self, row):
        game = dict(row)
        game.pop("candidates", None)
        game.update(
            name=game["title"],
            cover_file=game["cover"],
            state="installed",
            kind="game",
            fully_installed=True,
            update_needed=bool(game.get("update_needed")),
            repo=game["id"][7:] if game["source"] == "github" else None,
            playtime_s=game.get("playtime_s") or 0,
            play_count=game.get("play_count") or 0,
            last_played=game.get("last_played"),
            pinned=bool(game["pinned"]),
            program=game.get("program"),
            prerelease=bool(game.get("prerelease")),
        )
        return game

    def summary(self, row, detail=False):
        gid = canonical_id(row["id"])
        history = self.db.execute(
            "SELECT * FROM history WHERE game=? AND profile=? AND account=''", (gid, self.active)
        ).fetchone()
        raw_candidates = row["candidates"] if "candidates" in row.keys() else None
        game = self._tile({**dict(row), **dict(history or {})})
        if game["source"] == "github":
            check = self.db.execute("SELECT update_needed FROM release_checks WHERE game=?", (gid,)).fetchone()
            game["update_needed"] = bool(check and check[0])
        game["profile"] = self.active
        if detail:
            usage = self.downloads.usage(self.data_dir(gid), priority=True)
            save = self.save_dir(gid)
            saved = tree_size(save)
            has_save = bool(saved or any(files for _, _, files in os.walk(save)))
            game.update(
                internet=self.internet(gid),
                candidates=self._parse_candidates(raw_candidates),
                data_bytes=usage.bytes if usage else None,
                has_data=usage.has_data if usage else None,
                save_path=str(save),
                has_save=has_save,
                save={"bytes": saved, "state": "saved" if has_save else "none"},
            )
            if game["source"] == "github":
                # Known offline: the channel this game follows and the installed kind.
                game.update(self.channel_info(gid))
        return game

    def search(self, query=""):
        results = self.client.search(query)
        installed = {r["id"]: r for r in self.games()}
        return [installed.get(tile["id"], tile) for tile in results]

    def tile_cover(self, gid, ref="HEAD"):
        source, repo = parts(gid)
        if source != "github":
            return self.game(gid)["cover"]
        return self.client.tile_cover(repo, ref)

    # ── release channels: a console-wide default and each GitHub game's own choice ──
    def default_channel(self):
        row = self.db.execute("SELECT value FROM library_settings WHERE key='default_channel'").fetchone()
        return row[0] if row and row[0] in CHANNELS else "stable"

    def set_default_channel(self, channel):
        if channel not in CHANNELS:
            raise ValueError("The release channel must be stable or prerelease.")
        with self.db:
            self.db.execute(
                "INSERT INTO library_settings(key,value) VALUES ('default_channel',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (channel,),
            )
        return {"default_channel": channel}

    @staticmethod
    def _github_id(gid):
        source, repo = parts(gid)
        if source != "github":
            raise ValueError("Only GitHub games have release channels.")
        return "github:" + repo

    def channel_override(self, gid):
        row = self.db.execute("SELECT channel FROM game_channels WHERE game=?", (self._github_id(gid),)).fetchone()
        return row[0] if row and row[0] in CHANNELS else None

    def effective_channel(self, gid):
        return self.channel_override(gid) or self.default_channel()

    def channel_info(self, gid):
        override, default = self.channel_override(gid), self.default_channel()
        return {"channel": override or default, "channel_override": override, "default_channel": default}

    def set_channel(self, gid, channel):
        """Follow a channel for one game, installed or not; None follows the default again."""
        gid = self._github_id(gid)
        if channel is not None and channel not in CHANNELS:
            raise ValueError("The release channel must be stable, prerelease or the console default.")
        with self.db:
            if channel is None:
                self.db.execute("DELETE FROM game_channels WHERE game=?", (gid,))
            else:
                self.db.execute(
                    "INSERT INTO game_channels(game,channel) VALUES (?,?) "
                    "ON CONFLICT(game) DO UPDATE SET channel=excluded.channel",
                    (gid, channel),
                )
        return {"id": gid, **self.channel_info(gid)}

    def _last_poll_at(self, now):
        return self.db.execute("""
            SELECT MAX(at) FROM (
                SELECT checked_at AS at FROM game_updates
                UNION ALL
                SELECT CAST(value AS REAL) FROM library_settings WHERE key='last_poll_attempt'
            ) WHERE at<=?""", (now,)).fetchone()[0]

    def poll_wait(self, now=None, *, spacing=600):
        """Seconds remaining before the next background poll slot opens."""
        now = time.time() if now is None else now
        last = self._last_poll_at(now)
        return max(0.0, spacing - (now - last)) if last is not None else 0.0

    def claim_console_poll(self, spacing, now=None):
        """Coordinate a background OS API request with the existing game poller."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            now = time.time() if now is None else now
            wait = self.poll_wait(now, spacing=spacing)
            if not wait:
                self.db.execute("INSERT OR REPLACE INTO library_settings VALUES ('last_poll_attempt',?)", (str(now),))
            return wait

    def next_due(self, now=None, *, interval=8 * 3600, spacing=600, claim=None):
        """Find the next due game. With claim, reserve a request only if that game is still next."""
        with self.db:
            if claim is not None:
                self.db.execute("BEGIN IMMEDIATE")
            now = time.time() if now is None else now
            last = self._last_poll_at(now)
            if last is not None and now - last < spacing:
                return None
            row = self.db.execute("""
                SELECT game,channel FROM release_checks
                WHERE checked_at IS NULL OR checked_at>? OR checked_at<=?
                ORDER BY CASE WHEN checked_at<=? THEN checked_at END, game LIMIT 1""",
                (now, now - interval, now),
            ).fetchone()
            if row is None:
                return None
            candidate = row["game"], parts(row["game"])[1], row["channel"]
            if claim is not None:
                if candidate != claim:
                    return None
                # Keep the budget across failures, uninstalls and supervisor restarts.
                self.db.execute("INSERT OR REPLACE INTO library_settings VALUES ('last_poll_attempt',?)", (str(now),))
        return candidate

    def record_check(self, gid, channel, chosen, *, now=None):
        """Record the selected release (including a yanked release's replacement)."""
        now = time.time() if now is None else now
        tag = chosen["tag"] if chosen else None
        asset_id = self.client.fingerprint(chosen["asset"]) if chosen else None
        return bool(self._record_release(gid, channel, tag, asset_id, checked_at=now))

    def _record_release(self, gid, channel, tag, asset_id, *, checked_at):
        """Return the change in badge visibility, or None if the observation was superseded."""
        gid = canonical_id(gid)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            before = self.db.execute("SELECT * FROM release_checks WHERE game=?", (gid,)).fetchone()
            if before is None or before["channel"] != channel:
                return None  # Removed or switched channels during the request.
            previous = before["checked_at"]
            if previous is not None and checked_at < previous <= time.time():
                return None  # A more recent observation arrived while the request was in flight.
            self.db.execute(
                "INSERT OR REPLACE INTO game_updates(game,checked_at,channel,tag,asset_id) VALUES (?,?,?,?,?)",
                (gid, checked_at, channel, tag, asset_id),
            )
            after = self.db.execute("SELECT update_needed FROM release_checks WHERE game=?", (gid,)).fetchone()
        return before["update_needed"] != after["update_needed"]

    def preview(self, gid, refresh=False):
        source, slug = parts(gid)
        if source != "github":
            return self.summary(self.game(gid), detail=True)
        channel = self.channel_info("github:" + slug)
        remote = {**self.client.preview(slug, channel=channel["channel"], refresh=refresh), **channel}
        checked_at = remote.pop("release_checked_at")
        try:
            local = self.game(remote["id"])
        except MissingGame:
            return remote
        if time.time() - checked_at >= CACHE_TTL:
            # Offline previews can still browse the cached version list.
            return {**self.summary(local, detail=True), "releases": remote["releases"],
                    "has_prereleases": remote["has_prereleases"]}
        latest = remote["latest_tag"]
        flipped = self._record_release(local["id"], channel["channel"], latest, remote["asset_id"],
                                       checked_at=checked_at)
        if flipped is None:
            return self.summary(self.game(local["id"]), detail=True)
        update_needed = bool(
            remote["installable"] and (latest != local["tag"] or remote["asset_id"] != local["asset_id"])
        )
        return {
            **self.summary(local, detail=True),
            **{
                key: remote[key]
                for key in (
                    "installable",
                    "release_status",
                    "available_arches",
                    "latest_tag",
                    "latest_prerelease",
                    "latest_prerelease_tag",
                    "has_prereleases",
                    "releases",
                    "download_total",
                )
            },
            **channel,
            "update_needed": update_needed,
            # Following Stable again from a newer pre-release installs an older version.
            "downgrade": bool(update_needed and newer(local["tag"], latest)),
        }

    def web_runtime(self):
        return web_runtime.installed(self.runtimes / "web")

    def ensure_web_runtime(self, progress=None, *, archive=None):
        # The runtime has its own cross-process lock and reserve checks. A
        # launch should not wait for an unrelated game download to finish.
        return web_runtime.ensure(self.runtimes / "web", self.client, progress, archive=archive)

    def install(self, gid, progress=None, *, tag=None):
        try:
            return self._install(gid, progress, tag)
        except OSError as exc:
            if exc.errno in (errno.ENOSPC, errno.EDQUOT):
                raise ReleaseError("no_space", "Insufficient space for this release.") from exc
            raise

    def _install(self, gid, progress, wanted=None):
        source, repo = parts(gid)
        if source != "github":
            raise ValueError("Select a public GitHub release to install.")
        gid = "github:" + repo
        parent = self.github / repo
        parent.mkdir(parents=True, exist_ok=True)
        with self.transfer, self._publication(gid):
            channel = self.effective_channel(gid)
            found = self.client.releases(repo, channel=channel, tag=wanted, refresh=True)
            chosen = found["selected"]
            if not chosen:
                if found["unsupported_arch"]:
                    arches = found["available_arches"]
                    raise ReleaseError("unsupported_arch", "Available Linux builds: " + ", ".join(arches) + ".",
                                       available_arches=arches)
                if wanted is not None:
                    raise ReleaseError(
                        "not_found", f"GitHub Release {wanted} has no compatible .tar.gz or .zip asset."
                    )
                if channel == "stable" and found["has_prereleases"]:
                    raise ReleaseError(
                        "no_release",
                        "Only a pre-release is available. Switch this game to pre-releases to install it.",
                    )
                raise ReleaseError(
                    "not_found", "No compatible .tar.gz or .zip asset in the latest GitHub Release."
                )
            tag, asset, prerelease = chosen["tag"], chosen["asset"], chosen["prerelease"]
            target = asset_target(asset["name"])
            # Choosing a pre-release by hand opts this game in, so the page
            # doesn't offer to go straight back to the stable release.
            opt_in = wanted is not None and prerelease and channel == "stable"
            self._cleanup(gid)
            fingerprint = self.client.fingerprint(asset)
            prior = self.db.execute("SELECT * FROM games WHERE id=?", (gid,)).fetchone()
            if prior and prior["asset_id"] == fingerprint and prior["tag"] == tag:
                if target == "web":
                    self.ensure_web_runtime(progress)
                with self.db:
                    self.db.execute("UPDATE games SET prerelease=? WHERE id=?", (prerelease, gid))
                    self.db.execute("DELETE FROM game_updates WHERE game=?", (gid,))
                    if opt_in:
                        self._opt_in(gid)
                return self.summary(self.game(gid), detail=True)
            preferred = self.program(gid)
            chosen_override = None
            with tempfile.TemporaryDirectory(prefix=".stage-", dir=parent) as temp:
                stage = Path(temp)
                archive = stage / "download"
                unpacked = stage / "tree"
                unpacked.mkdir()
                self.client.download(asset, archive, progress)
                if progress:
                    progress("verifying", asset["size"], asset["size"])
                try:
                    archives.unpack(archive, unpacked, asset["name"], allow_links=target != "web")
                    # Accept a release packaged under a single top-level project folder.
                    children = list(unpacked.iterdir())
                    tree = unpacked
                    if len(children) == 1 and children[0].is_dir() and children[0].name != "bin":
                        tree = children[0]
                    try:
                        record = directory_record(gid, tree, tag=tag, asset_id=fingerprint, prerelease=prerelease,
                                                  target=target)
                    except MultiplePrograms as exc:
                        if preferred and preferred in exc.candidates:
                            record = directory_record(gid, tree, tag=tag, asset_id=fingerprint, program=preferred,
                                                      prerelease=prerelease)
                            chosen_override = preferred
                        else:
                            pending = parent / (".pending-" + secrets.token_hex(12))
                            tree.rename(pending)
                            fsync_dir(parent)
                            fsync_dir(parent.parent)
                            fsync_dir(self.github)
                            raise ProgramChoiceRequired(
                                gid=gid,
                                candidates=exc.candidates,
                                pending_dir=pending,
                                tag=tag,
                                asset_id=fingerprint,
                                prerelease=prerelease,
                                opt_in=opt_in,
                            ) from exc
                except (
                    EOFError,
                    OSError,
                    RuntimeError,
                    ValueError,
                    zlib.error,
                    zipfile.BadZipFile,
                    tarfile.TarError,
                ) as exc:
                    if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT):
                        raise
                    raise ReleaseError("bad_archive", f"Could not install release: {exc}") from exc
                if target == "web":
                    archive.unlink()
                    self.ensure_web_runtime(progress)
                dest = parent / ("release-" + secrets.token_hex(12))
                cover = str(dest / Path(record.cover).relative_to(tree)) if record.cover else None
                tree.rename(dest)
                fsync_dir(parent)
                fsync_dir(parent.parent)
                fsync_dir(self.github)
                # The committed directory pointer switches atomically, including during a power loss.
                with self.db:
                    self._upsert(replace(record, install_dir=str(dest), cover=cover))
                    if chosen_override:
                        self.db.execute(
                            "INSERT OR REPLACE INTO game_programs(game,program) VALUES (?,?)",
                            (gid, chosen_override),
                        )
                    else:
                        self.db.execute("DELETE FROM game_programs WHERE game=?", (gid,))
                    if opt_in:
                        self._opt_in(gid)
            self._cleanup(gid)
            return self.summary(self.game(gid), detail=True)

    def _opt_in(self, gid):
        self.db.execute(
            "INSERT INTO game_channels(game,channel) VALUES (?, 'prerelease') "
            "ON CONFLICT(game) DO UPDATE SET channel=excluded.channel",
            (gid,),
        )

    def _validate_pending_path(self, gid, pending_dir):
        source, repo = parts(gid)
        if source != "github":
            raise ValueError("Only GitHub releases use pending launch-program selection.")
        parent = self.github / repo
        pending = Path(pending_dir)
        if pending.is_symlink() or not pending.is_dir() or pending.parent != parent or not pending.name.startswith(".pending-"):
            raise ValueError("The staged release is no longer available.")
        return parent, pending

    def complete_pending(self, gid, pending_dir, tag, asset_id, program, *, prerelease=False, opt_in=False):
        gid = canonical_id(gid)
        if not isinstance(program, str) or not program:
            raise ValueError("Choose a launch program.")
        with self.transfer, self._publication(gid):
            parent, pending = self._validate_pending_path(gid, pending_dir)
            record = directory_record(gid, pending, tag=tag, asset_id=asset_id, program=program,
                                      prerelease=prerelease)
            dest = parent / ("release-" + secrets.token_hex(12))
            cover = str(dest / Path(record.cover).relative_to(pending)) if record.cover else None
            pending.rename(dest)
            fsync_dir(parent)
            fsync_dir(parent.parent)
            fsync_dir(self.github)
            with self.db:
                self._upsert(replace(record, install_dir=str(dest), cover=cover))
                if record.candidates != "[]":
                    self.db.execute(
                        "INSERT OR REPLACE INTO game_programs(game,program) VALUES (?,?)",
                        (gid, record.program),
                    )
                else:
                    self.db.execute("DELETE FROM game_programs WHERE game=?", (gid,))
                if opt_in:
                    self._opt_in(gid)
            self._cleanup(gid)
            return self.summary(self.game(gid), detail=True)

    def detach_pending(self, gid, pending_dir):
        gid = canonical_id(gid)
        try:
            with self._publication(gid):
                parent, pending = self._validate_pending_path(gid, pending_dir)
                retired = parent / (".removed-" + secrets.token_hex(12))
                pending.rename(retired)
                fsync_dir(parent)
                return retired
        except (ValueError, OSError):
            return None

    def retire_detached(self, path):
        if path and Path(path).is_dir() and not Path(path).is_symlink():
            try:
                self._retire(Path(path))
            except FileNotFoundError:
                pass

    def program(self, gid):
        gid = canonical_id(gid)
        row = self.db.execute("SELECT program FROM game_programs WHERE game=?", (gid,)).fetchone()
        return row[0] if row else None

    def set_program(self, gid, program):
        gid = canonical_id(gid)
        if not isinstance(program, str) or not program:
            raise ValueError("Choose a launch program.")
        with self._publication(gid):
            rec = self.game(gid)
            path = Path(rec["install_dir"])
            record = directory_record(
                gid,
                path,
                title=rec["title"] if rec["source"] == "dev" else None,
                pinned=bool(rec["pinned"]),
                tag=rec["tag"],
                asset_id=rec["asset_id"],
                program=program,
            )
            candidates = json.loads(record.candidates)
            if len(candidates) <= 1:
                raise ValueError("This game's launch program is fixed.")
            with self.db:
                self.db.execute(
                    "INSERT OR REPLACE INTO game_programs(game,program) VALUES (?,?)",
                    (gid, record.program),
                )
                self.db.execute(
                    "UPDATE games SET program=?, candidates=? WHERE id=?",
                    (record.program, record.candidates, gid),
                )
            return {"id": gid, "program": record.program, "candidates": candidates}

    def save_dir(self, gid, profile=None):
        return self.saves.joinpath(profile or self.active, *parts(gid))

    def cache_dir(self, gid, profile=None):
        return self.caches.joinpath(profile or self.active, *parts(gid))

    def data_dir(self, gid):
        return self.downloads.root.joinpath(*parts(gid))

    def internet(self, gid):
        gid = canonical_id(gid)
        row = self.db.execute("SELECT internet FROM game_settings WHERE game=?", (gid,)).fetchone()
        return bool(row[0]) if row else bool(self.game(gid)["default_internet"])

    def set_internet(self, gid, enabled):
        gid = self.game(gid)["id"]
        if type(enabled) is not bool:
            raise ValueError("enabled must be true or false.")
        with self.db:
            self.db.execute(
                "INSERT INTO game_settings(game,internet) VALUES (?,?) ON CONFLICT(game) DO UPDATE SET internet=excluded.internet",
                (gid, enabled),
            )
        return {"id": gid, "internet": enabled}

    def played(self, gid, seconds=0, started=False, profile=None):
        gid = canonical_id(gid)
        with self.db:
            self.db.execute(
                """INSERT INTO history(profile,game,account,last_played,playtime_s,play_count)
                VALUES (?,?,'',?,?,?) ON CONFLICT(profile,game,account) DO UPDATE SET
                last_played=CASE WHEN excluded.play_count>0 THEN excluded.last_played ELSE last_played END,
                playtime_s=playtime_s+excluded.playtime_s, play_count=play_count+excluded.play_count""",
                (profile or self.active, gid, time.time(), max(0, seconds), int(started)),
            )

    def clear_save(self, gid):
        gid = self.game(gid)["id"]
        path = self.save_dir(gid)
        moved = None
        if any(files for _, _, files in os.walk(path)):
            moved = path.with_name(f"{path.name}.cleared-{time.time_ns()}")
            path.rename(moved)
            fsync_dir(path.parent)
            with self.db:
                self.db.execute(
                    "INSERT INTO history(profile,game,account,save_cleared_at) VALUES (?,?,'',?) ON CONFLICT(profile,game,account) DO UPDATE SET save_cleared_at=excluded.save_cleared_at",
                    (self.active, gid, time.time()),
                )
        return {"had_save": moved is not None, "moved_to": str(moved) if moved else None}

    def clear_data(self, gid):
        gid = self.game(gid)["id"]
        return {"id": gid, "had_data": self.downloads.retire(self.data_dir(gid))}

    def remove(self, gid):
        source, slug = parts(gid)
        gid = source + ":" + slug
        with self._publication(gid):
            record = self.game(gid)
            path = Path(record["install_dir"])
            # Hide dev folders before dropping their row. Boot recovery must never
            # mistake an interrupted uninstall for a just-published game.
            if source == "dev" and path.is_dir():
                retired = self.dev / (".removed-" + secrets.token_hex(12))
                path.rename(retired)
                fsync_dir(self.dev)
                path = retired
            with self.db:
                self.db.execute("DELETE FROM games WHERE id=?", (gid,))
                self.db.execute("DELETE FROM game_settings WHERE game=?", (gid,))
                self.db.execute("DELETE FROM game_programs WHERE game=?", (gid,))
                self.db.execute("DELETE FROM game_channels WHERE game=?", (gid,))
            if source == "github":
                self._cleanup(gid)
            else:
                if path.is_dir():
                    self._retire(path)
                self._clear_dev_stages(slug)
            self.downloads.retire(self.data_dir(gid))
            save_kept = False
            for p in self.profiles():
                if any(files for _, _, files in os.walk(self.save_dir(gid, p["id"]))):
                    save_kept = True
                cache = self.cache_dir(gid, p["id"])
                if cache.is_dir():
                    remove_tree(cache)
        return {"id": gid, "save_kept": save_kept}

    def storage(self):
        fs = os.statvfs(self.root)
        size, count = self.db.execute("SELECT COALESCE(SUM(size),0),COUNT(*) FROM games").fetchone()
        usage = [self.downloads.usage(self.data_dir(r["id"])) for r in self.db.execute("SELECT id FROM games")]
        return {
            "free": fs.f_bavail * fs.f_frsize,
            "total": (fs.f_blocks - fs.f_bfree + fs.f_bavail) * fs.f_frsize,
            "reserve": DISK_RESERVE,
            "games_bytes": size,
            "runtimes_bytes": tree_size(self.runtimes),
            "games": count,
            "saves_bytes": tree_size(self.saves),
            "data_bytes": sum(u.bytes for u in usage) if None not in usage else None,
            "caches_bytes": tree_size(self.caches),
        }
