"""The console's library metadata, profile selection and per-profile play history."""
from contextlib import contextmanager
from dataclasses import astuple, fields
import fcntl
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import time

from runner.saves import has_save, remove_tree, save_entries

from . import steam, steam_free
from .registry import Record, SLUG, directory_record, parts, tree_size


GAME_FIELDS = tuple(field.name for field in fields(Record))
GAME_COLUMNS = ",".join(GAME_FIELDS)
UPSERT = (f"INSERT OR REPLACE INTO games ({GAME_COLUMNS}) "
          f"VALUES ({','.join('?' for _ in GAME_FIELDS)})")


class Store:
    def __init__(self, home, builtins, *, steam_root=None):
        self.root = Path(home)
        self.builtins = Path(builtins)
        self.steam_root = steam.install_root() if steam_root is None else Path(steam_root)
        self.dev = self.root / "dev"
        self.meta = self.root / "meta"
        self.saves = self.root / "saves"
        self.caches = self.root / "caches"
        self.locks = self.meta / "dev-locks"
        for path in (self.dev, self.meta, self.saves, self.locks):
            path.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.meta / "library.sqlite3")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS games (
                id TEXT PRIMARY KEY, source TEXT NOT NULL, title TEXT NOT NULL, install_dir TEXT NOT NULL,
                cover TEXT, pinned INTEGER NOT NULL, size INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS steam_snapshot (
                slot INTEGER PRIMARY KEY CHECK(slot=1), account TEXT, scope TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS profiles (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, avatar INTEGER NOT NULL, created REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS current (slot INTEGER PRIMARY KEY CHECK(slot=1), profile TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS history (
                profile TEXT REFERENCES profiles ON DELETE CASCADE, game TEXT NOT NULL,
                last_played REAL, playtime_s REAL DEFAULT 0, play_count INTEGER DEFAULT 0, save_cleared_at REAL,
                PRIMARY KEY (profile, game)
            );
        """)
        columns = {row["name"] for row in self.db.execute("PRAGMA table_info(games)")}
        with self.db:
            for field, declaration in (
                ("state", "TEXT NOT NULL DEFAULT 'installed'"), ("update_needed", "INTEGER NOT NULL DEFAULT 0"),
                ("progress", "REAL"), ("download_bytes", "INTEGER NOT NULL DEFAULT 0"),
                ("download_total", "INTEGER NOT NULL DEFAULT 0"), ("players", "INTEGER"),
                ("controller_support", "TEXT"), ("deck_rating", "TEXT"), ("oslist", "TEXT")
            ):
                if field not in columns:
                    self.db.execute(f"ALTER TABLE games ADD COLUMN {field} {declaration}")
        if not self.profiles():
            self._init_profiles()
        self.reconcile()
        if self.db.execute("PRAGMA user_version").fetchone()[0] == 0:
            self._migrate_xdg_caches()

    def _migrate_xdg_caches(self):
        # Earlier directory games used /save/cache for XDG_CACHE_HOME.
        # Move only that directory in installed games, leaving cleared save backups intact.
        games = [parts(row[0]) for row in self.db.execute("SELECT id FROM games WHERE source != 'steam'")]
        for profile in self.profiles():
            for source, slug in games:
                path = Path(profile["id"], source, slug)
                old = self.saves / path / "cache"
                if old.is_symlink() or not old.is_dir():
                    continue
                dest = self.caches / path / "runtime" / "xdg"
                dest.parent.mkdir(parents=True, exist_ok=True)
                if os.path.lexists(dest):
                    dest = dest.parent.parent / ("legacy-xdg-" + secrets.token_hex(8))
                shutil.move(old, dest)
        with self.db:
            self.db.execute("PRAGMA user_version=1")

    def _init_profiles(self):
        # Keep IDs from earlier releases so profile selection still matches existing saves.
        try:
            data = json.loads((self.root / "profiles.json").read_text())
        except (FileNotFoundError, ValueError):
            data = {}
        rows = []
        for row in data.get("profiles", []):
            if isinstance(row, dict) and SLUG.fullmatch(str(row.get("id", ""))) and row.get("name"):
                rows.append((row["id"], row["name"], row.get("avatar") or 0, row.get("created") or time.time()))
        rows = rows or [("default", "Player 1", 0, time.time())]
        active = data.get("active")
        if active not in [r[0] for r in rows]:
            active = rows[0][0]
        with self.db:
            self.db.executemany("INSERT INTO profiles VALUES (?,?,?,?)", rows)
            self.db.execute("INSERT INTO current VALUES (1,?)", (active,))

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

    def upsert(self, record):
        self.db.execute(UPSERT, astuple(record))

    def reconcile(self):
        with self.db:
            self.db.execute("DELETE FROM games WHERE source='builtin'")
            if self.builtins.is_dir():
                for path in sorted(self.builtins.iterdir()):
                    if path.is_dir() and not path.is_symlink() and SLUG.fullmatch(path.name):
                        self.upsert(directory_record(self.builtins, "builtin", path.name))
            for row in self.db.execute("SELECT id, install_dir FROM games WHERE source='dev'").fetchall():
                if not Path(row["install_dir"]).is_dir():
                    self.db.execute("DELETE FROM games WHERE id=?", (row["id"],))

    def register(self, slug, title, pinned):
        if type(pinned) is not bool:
            raise ValueError("pinned must be a boolean.")
        if not isinstance(slug, str) or not SLUG.fullmatch(slug):
            raise ValueError("Invalid developer game slug.")
        record = directory_record(self.dev, "dev", slug, title, pinned)
        with self.db:
            self.upsert(record)
        return record.id

    def sync_steam(self, records, history=None, *, profile=None, account=None, scope="pending"):
        with self.db:
            self.db.execute("""
                INSERT INTO steam_snapshot VALUES(1,?,?) ON CONFLICT(slot) DO UPDATE SET
                    account=excluded.account, scope=excluded.scope
                WHERE account IS NOT excluded.account OR scope != excluded.scope
            """, (account, scope))
            # Steam updates only a few transfer counters per tick. Keep the rest
            # of a large library off the console's write path.
            existing = {row["id"]: tuple(row) for row in self.db.execute(
                f"SELECT {GAME_COLUMNS} FROM games WHERE source='steam'")}
            removed = existing.keys() - records.keys()
            self.db.executemany("DELETE FROM games WHERE id=?", ((gid,) for gid in removed))
            values = (astuple(record) for record in records.values())
            self.db.executemany(UPSERT, (row for row in values if row != existing.get(row[0])))
            if history:
                profile = self.active if profile is None else profile
                self.db.executemany("""
                    INSERT INTO history(profile,game,last_played,playtime_s) VALUES (?,?,?,?)
                    ON CONFLICT(profile,game) DO UPDATE SET
                        last_played=COALESCE(excluded.last_played, history.last_played),
                        playtime_s=MAX(history.playtime_s, excluded.playtime_s)
                    WHERE (history.last_played IS NULL OR history.last_played <= excluded.last_played)
                      AND (history.last_played IS NOT excluded.last_played OR excluded.playtime_s > history.playtime_s)
                """, ((profile, gid, played, seconds) for gid, (played, seconds) in history.items()
                      if gid in records))

    def steam_library_scope(self, account):
        row = self.db.execute("SELECT scope FROM steam_snapshot WHERE slot=1 AND account=?", (account,)).fetchone()
        return row["scope"] if row else "pending"

    def forget_other_steam_account(self, account):
        row = self.db.execute("SELECT account FROM steam_snapshot WHERE slot=1").fetchone()
        if row and row["account"] != account:
            self.clear_steam_owned()
            return True
        return False

    def clear_steam_owned(self):
        with self.db:
            self.db.execute("DELETE FROM steam_snapshot")
            self.db.execute("DELETE FROM games WHERE source='steam' AND state='not_installed'")

    def steam_free(self):
        games = steam_free.discovery()
        for row in games:
            row["cover_file"] = row["cover"] = steam.local_cover(self.steam_root, row["id"].partition(":")[2], self.root / "steam-covers")
        return games

    def missing_steam_covers(self):
        return (r[0] for r in self.db.execute("""
            SELECT g.id FROM games g LEFT JOIN history h ON h.game=g.id AND h.profile=?
            WHERE g.source='steam' AND g.cover IS NULL
            ORDER BY g.state IN ('installed','updating','downloading') DESC,
                     COALESCE(h.last_played,0) DESC, g.id
        """, (self.active,)))

    def game(self, gid):
        parts(gid)
        row = self.db.execute("SELECT * FROM games WHERE id=?", (gid,)).fetchone()
        if row is None:
            discovery = next((row for row in self.steam_free() if row["id"] == gid), None)
            if discovery:
                return discovery
            raise ValueError("Game is no longer installed.")
        return dict(row)

    def save_dir(self, gid):
        return self.saves.joinpath(self.active, *parts(gid))

    def cache_dir(self, gid):
        return self.caches.joinpath(self.active, *parts(gid))

    def summary(self, row, detail=False):
        row = dict(row)
        gid = row["id"]
        row.update(name=row["title"], cover_file=row["cover"], pinned=bool(row["pinned"]),
                   update_needed=bool(row["update_needed"]), downloaded_bytes=row["download_bytes"],
                   total_bytes=row["download_total"],
                   kind="game", profile=self.active, last_played=None, playtime_s=0, play_count=0)
        history = self.db.execute("SELECT last_played,playtime_s,play_count,save_cleared_at FROM history "
                                  "WHERE profile=? AND game=?", (self.active, gid)).fetchone()
        if history:
            row.update(dict(history))
        path = self.save_dir(gid)
        row["has_save"] = has_save(path)
        if detail:
            row.update(save_path=str(path), save={"state": "saved" if row["has_save"] else "none",
                                                  "bytes": self._save_sizes(path)[0]})
        return row

    def games(self):
        return sorted((self.summary(r) for r in self.db.execute("SELECT * FROM games")),
                      key=lambda r: (-(r["last_played"] or 0), r["title"].casefold()))

    def played(self, gid, seconds=0, started=False):
        with self.db:
            self.db.execute("INSERT INTO history(profile,game,last_played,playtime_s,play_count) VALUES (?,?,?,?,?) "
                            "ON CONFLICT(profile,game) DO UPDATE SET "
                            "last_played=CASE WHEN excluded.play_count>0 THEN excluded.last_played ELSE last_played END, "
                            "playtime_s=playtime_s+excluded.playtime_s, play_count=play_count+excluded.play_count",
                            (self.active, gid, time.time(), max(0, seconds), int(started)))

    def clear_save(self, gid):
        self.game(gid)
        if parts(gid)[0] == "steam":
            raise ValueError("Manage this game's save files in Steam.")
        path = self.save_dir(gid)
        moved = None
        if has_save(path):
            moved = path.with_name(f"{path.name}.cleared-{time.time_ns()}")
            path.rename(moved)
            with self.db:
                self.db.execute("INSERT INTO history(profile,game,save_cleared_at) VALUES (?,?,?) "
                                "ON CONFLICT(profile,game) DO UPDATE SET save_cleared_at=excluded.save_cleared_at",
                                (self.active, gid, time.time()))
        return {"had_save": moved is not None, "moved_to": str(moved) if moved else None}

    def hold_launch(self, gid):
        """Pin the directory until exit; prevent publication until the game window opens."""
        source, slug = parts(gid)
        if source != "dev":
            return None, None
        publication = (self.locks / (slug + ".lock")).open("a")
        try:
            fcntl.flock(publication, fcntl.LOCK_SH | fcntl.LOCK_NB)
            directory = os.open(self.dev / slug, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
            try:
                fcntl.flock(directory, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BaseException:
                os.close(directory)
                raise
        except BaseException:
            publication.close()
            raise
        return publication, directory

    @contextmanager
    def _dev_lock(self, slug):
        with (self.locks / (slug + ".lock")).open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("A deployment is in progress.") from exc
            yield

    def remove(self, gid):
        source, slug = parts(gid)
        if source != "dev":
            raise ValueError("Only developer games can be removed here.")
        with self._dev_lock(slug):
            self.game(gid)
            path = self.dev / slug
            trash = self.dev / (".removed-" + secrets.token_hex(8))
            if path.exists():
                path.rename(trash)
            with self.db:
                self.db.execute("DELETE FROM games WHERE id=?", (gid,))
            caches = (self.caches / row["id"] / source / slug for row in self.profiles())
            for old in (trash, *self.dev.glob("." + slug + ".stage-*"), *caches):
                if old.is_symlink():
                    old.unlink()
                elif old.is_dir():
                    remove_tree(old)
        return {"id": gid}

    @staticmethod
    def _save_sizes(path, *, library=False):
        saved = cache = 0
        for file, runtime in save_entries(path, library=library):
            try:
                size = os.lstat(file).st_size
            except FileNotFoundError:
                continue
            if runtime:
                cache += size
            else:
                saved += size
        return saved, cache

    def storage(self):
        fs = os.statvfs(self.root)
        size, count = self.db.execute("SELECT COALESCE(SUM(size),0), COUNT(*) FROM games WHERE state != 'not_installed'").fetchone()
        saved, runtime_bytes = self._save_sizes(self.saves, library=True)
        return {"free": fs.f_bavail * fs.f_frsize, "total": (fs.f_blocks - fs.f_bfree + fs.f_bavail) * fs.f_frsize,
                "reserve": 256 << 20, "games_bytes": size, "games": count,
                "saves_bytes": saved,
                "caches_bytes": runtime_bytes + tree_size(self.caches) + tree_size(self.root / "steam-covers")}
