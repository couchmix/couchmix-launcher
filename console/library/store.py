"""The console's library metadata, profile selection and per-profile play history."""
from contextlib import closing, contextmanager
from copy import copy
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
from .game_data import GameData
from .registry import Record, SLUG, directory_record, parts, tree_size


GAME_FIELDS = tuple(field.name for field in fields(Record))
GAME_COLUMNS = ",".join(GAME_FIELDS)
UPSERT = (f"INSERT OR REPLACE INTO games ({GAME_COLUMNS}) "
          f"VALUES ({','.join('?' for _ in GAME_FIELDS)})")
REMAP_BUTTONS = frozenset(("a", "b", "x", "y", "lb", "rb", "ls", "rs", "back", "start"))
REMAP_SWITCHES = frozenset(("swap_face_ab", "swap_face_xy", "invert_ly", "invert_ry"))


def validate_fps_limit(limit):
    if type(limit) is not int or not 0 <= limit <= 1000:
        raise ValueError("Select a frame rate between 1 and 1000, or 0 for unlimited.")
    return limit


class Store:
    def __init__(self, home, builtins, *, steam_root=None):
        self.root = Path(home)
        self.builtins = Path(builtins)
        self.steam_root = steam.install_root() if steam_root is None else Path(steam_root)
        self.dev = self.root / "dev"
        self.meta = self.root / "meta"
        self.saves = self.root / "saves"
        self.caches = self.root / "caches"
        self.downloads = GameData(self.root / "data")
        self.locks = self.meta / "dev-locks"
        for path in (self.dev, self.meta, self.saves, self.locks):
            path.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.meta / "library.sqlite3")
        self.db.row_factory = sqlite3.Row
        # SQLite can return BUSY immediately when two connections both try to
        # convert an old rollback journal to WAL. Serialize that conversion.
        with (self.meta / "library-init.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.db.execute("PRAGMA journal_mode=WAL")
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
            CREATE TABLE IF NOT EXISTS game_settings (
                game TEXT PRIMARY KEY, internet INTEGER NOT NULL CHECK(internet IN (0,1))
            );
            CREATE TABLE IF NOT EXISTS controller_remaps (
                profile TEXT NOT NULL REFERENCES profiles ON DELETE CASCADE, game TEXT NOT NULL,
                remap_json TEXT NOT NULL, PRIMARY KEY(profile,game)
            );
        """)
        self._init_history()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            settings = {row["name"] for row in self.db.execute("PRAGMA table_info(game_settings)")}
            if "fps_limit" not in settings:
                self.db.execute("ALTER TABLE game_settings ADD COLUMN fps_limit INTEGER NOT NULL DEFAULT 0")
            columns = {row["name"] for row in self.db.execute("PRAGMA table_info(games)")}
            for field, declaration in (
                ("state", "TEXT NOT NULL DEFAULT 'installed'"), ("update_needed", "INTEGER NOT NULL DEFAULT 0"),
                ("progress", "REAL"), ("download_bytes", "INTEGER NOT NULL DEFAULT 0"),
                ("download_total", "INTEGER NOT NULL DEFAULT 0"), ("players", "INTEGER"),
                ("controller_support", "TEXT"), ("deck_rating", "TEXT"), ("oslist", "TEXT"),
                ("fully_installed", "INTEGER NOT NULL DEFAULT 0")
            ):
                if field not in columns:
                    self.db.execute(f"ALTER TABLE games ADD COLUMN {field} {declaration}")
            if not self.profiles():
                self._init_profiles()
        self.reconcile()
        if self.db.execute("PRAGMA user_version").fetchone()[0] < 3:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                if version == 0:
                    self._migrate_xdg_caches()
                if version < 2:
                    # Older scanners stored missing controller metadata as "none".
                    # The next Steam scan restores any explicit declarations.
                    self.db.execute("UPDATE games SET controller_support=NULL "
                                    "WHERE source='steam' AND controller_support='none'")
                if version < 3:
                    self.db.execute("PRAGMA user_version=3")

    def _init_history(self):
        # Two people using the same Couchmix profile can link different Steam
        # accounts, including accounts that have played the same game.
        columns = {row["name"] for row in self.db.execute("PRAGMA table_info(history)")}
        if "account" in columns:
            return
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in self.db.execute("PRAGMA table_info(history)")}
            if "account" in columns:
                return
            if columns:
                self.db.execute("ALTER TABLE history RENAME TO history_legacy")
            self.db.execute("""
                CREATE TABLE history (
                    profile TEXT REFERENCES profiles ON DELETE CASCADE, game TEXT NOT NULL,
                    account TEXT NOT NULL DEFAULT '', last_played REAL, playtime_s REAL DEFAULT 0,
                    play_count INTEGER DEFAULT 0, save_cleared_at REAL, PRIMARY KEY(profile,game,account)
                )
            """)
            if columns:
                # Older history rows carry no Steam account identifier. Even the
                # last scanned account cannot establish who played a given title.
                self.db.execute("""
                    INSERT INTO history(profile,game,account,last_played,playtime_s,play_count,save_cleared_at)
                    SELECT profile,game,CASE WHEN game LIKE 'steam:%' THEN 'unattributed' ELSE '' END,
                        last_played,playtime_s,play_count,save_cleared_at FROM history_legacy
                """)
                self.db.execute("DROP TABLE history_legacy")

    def _history_account(self, gid):
        if gid.startswith("steam:"):
            row = self.db.execute("SELECT account FROM steam_snapshot WHERE slot=1").fetchone()
            if row and row["account"]:
                return row["account"]
        return ""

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
            # A Steam sign-out removes catalogue rows temporarily.
            for table in ("game_settings", "controller_remaps"):
                self.db.execute(f"DELETE FROM {table} WHERE game NOT LIKE 'steam:%' AND game NOT IN (SELECT id FROM games)")
        self.downloads.reconcile(row[0] for row in self.db.execute(
            "SELECT id FROM games WHERE source IN ('builtin','dev')"))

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
                    INSERT INTO history(profile,game,account,last_played,playtime_s) VALUES (?,?,?,?,?)
                    ON CONFLICT(profile,game,account) DO UPDATE SET
                        last_played=COALESCE(excluded.last_played, history.last_played),
                        playtime_s=MAX(history.playtime_s, excluded.playtime_s)
                    WHERE (history.last_played IS NULL OR history.last_played <= excluded.last_played)
                      AND (history.last_played IS NOT excluded.last_played OR excluded.playtime_s > history.playtime_s)
                """, ((profile, gid, account or "", played, seconds) for gid, (played, seconds) in history.items()
                      if gid in records))

    def steam_library_scope(self, account):
        row = self.db.execute("SELECT scope FROM steam_snapshot WHERE slot=1 AND account=?", (account,)).fetchone()
        return row["scope"] if row else "pending"

    def last_owned_steam_account(self):
        row = self.db.execute("SELECT account FROM steam_snapshot WHERE slot=1 AND scope='owned'").fetchone()
        return row["account"] if row else None

    def forget_other_steam_account(self, account):
        row = self.db.execute("SELECT account FROM steam_snapshot WHERE slot=1").fetchone()
        if row and row["account"] != account:
            self.clear_steam_owned()
            return True
        return False

    def clear_steam_owned(self):
        with self.db:
            self.db.execute("DELETE FROM steam_snapshot")
            self.db.execute("DELETE FROM games WHERE source='steam' AND state IN ('not_installed','history_only')")

    def _read_connection(self):
        path = (self.meta / "library.sqlite3").resolve()
        return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True))

    def read_library(self, account):
        """Read every shelf from one committed revision on a worker connection."""
        with self._read_connection() as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            reader = copy(self)
            reader.db = db
            profile = reader.active
            stored = db.execute("SELECT account FROM steam_snapshot WHERE slot=1").fetchone()
            matches = stored is not None and account is not None and account == stored["account"]
            games = reader.games()
            if stored and not matches:
                # The login file can be unavailable at boot while the previous
                # account's SQLite cache is intact. Only share installed files.
                games = [g for g in games if g["source"] != "steam" or g["state"] != "not_installed"]
                for game in games:
                    if game["source"] == "steam":
                        game.update(last_played=None, playtime_s=0, play_count=0)
                        game.pop("save_cleared_at", None)
            return {"profile": profile, "games": games, "steam_history": reader.steam_history() if matches else [],
                    "steam_free": reader.steam_free(), "steam_library_scope": reader.steam_library_scope(account)}

    def steam_free(self):
        games = steam_free.discovery()
        for row in games:
            row["cover_file"] = row["cover"] = steam.local_cover(self.steam_root, row["id"].partition(":")[2], self.root / "steam-covers")
        return games

    def missing_steam_covers(self):
        return (r[0] for r in self.db.execute("""
            SELECT g.id FROM games g LEFT JOIN history h ON h.game=g.id AND h.profile=?
                AND h.account=COALESCE((SELECT account FROM steam_snapshot WHERE slot=1),'')
            WHERE g.source='steam' AND g.cover IS NULL AND (g.state!='history_only' OR h.playtime_s>0)
            ORDER BY g.state IN ('installed','updating','downloading') DESC,
                     COALESCE(h.last_played,0) DESC, g.id
        """, (self.active,)))

    def set_cached_steam_cover(self, gid, path):
        # A download can finish after a profile or account switch. Only publish
        # it to the current library, and prefer any art Steam has since supplied.
        try:
            row = self.game(gid)
        except ValueError:
            return None
        if row["cover"]:
            return row["cover"]
        appid = gid.partition(":")[2]
        path = steam.local_cover(self.steam_root, appid, self.root / "steam-covers") or str(path)
        with self.db:
            self.db.execute("UPDATE games SET cover=? WHERE id=?", (path, gid))
        return path

    def game(self, gid):
        parts(gid)
        row = self.db.execute("SELECT * FROM games WHERE id=?", (gid,)).fetchone()
        if row is not None and row["state"] == "history_only":
            if not self.db.execute("SELECT 1 FROM history WHERE profile=? AND game=? AND account=? AND playtime_s>0",
                                   (self.active, gid, self._history_account(gid))).fetchone():
                row = None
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

    def data_dir(self, gid):
        source, slug = parts(gid)
        if source not in ("builtin", "dev"):
            raise ValueError("This game manages its own downloads and network settings.")
        return self.downloads.root / source / slug

    def internet(self, gid):
        row = self.db.execute("SELECT internet FROM game_settings WHERE game=?", (gid,)).fetchone()
        return bool(row[0]) if row else True

    def set_internet(self, gid, enabled):
        self.data_dir(gid)
        self.game(gid)
        if type(enabled) is not bool:
            raise ValueError("enabled must be true or false.")
        with self.db:
            self.db.execute("INSERT INTO game_settings(game,internet) VALUES(?,?) "
                            "ON CONFLICT(game) DO UPDATE SET internet=excluded.internet", (gid, enabled))
        return {"id": gid, "internet": enabled}

    def fps_limit(self, gid):
        row = self.db.execute("SELECT fps_limit FROM game_settings WHERE game=?", (gid,)).fetchone()
        return row[0] if row else 0

    def set_fps_limit(self, gid, limit):
        validate_fps_limit(limit)
        with self.db:
            self.db.execute("INSERT INTO game_settings(game,internet,fps_limit) VALUES(?,1,?) "
                            "ON CONFLICT(game) DO UPDATE SET fps_limit=excluded.fps_limit", (gid, limit))

    def controller_remap(self, gid):
        row = self.db.execute("SELECT remap_json FROM controller_remaps WHERE profile=? AND game=?",
                              (self.active, gid)).fetchone()
        return json.loads(row[0]) if row else {}

    def set_controller_remap(self, gid, remap):
        if not isinstance(remap, dict) or remap.keys() - (REMAP_SWITCHES | {"buttons"}):
            raise ValueError("Invalid controller remap.")
        if any(type(remap[k]) is not bool for k in REMAP_SWITCHES & remap.keys()):
            raise ValueError("Remap switches must be true or false.")
        buttons = remap.get("buttons", {})
        if not isinstance(buttons, dict) or buttons.keys() - REMAP_BUTTONS or any(
                not isinstance(dst, str) or dst not in REMAP_BUTTONS for dst in buttons.values()):
            raise ValueError("Select a supported game button.")
        with self.db:
            if remap:
                self.db.execute("INSERT INTO controller_remaps VALUES(?,?,?) ON CONFLICT(profile,game) "
                                "DO UPDATE SET remap_json=excluded.remap_json", (self.active, gid, json.dumps(remap)))
            else:
                self.db.execute("DELETE FROM controller_remaps WHERE profile=? AND game=?", (self.active, gid))

    def clear_data(self, gid):
        self.game(gid)
        return {"id": gid, "had_data": self.downloads.retire(self.data_dir(gid))}

    def summary(self, row, detail=False):
        profile, gid = self.active, row["id"]
        history = self.db.execute("SELECT last_played,playtime_s,play_count,save_cleared_at FROM history "
                                  "WHERE profile=? AND game=? AND account=?",
                                  (profile, gid, self._history_account(gid))).fetchone()
        return self._summary({**row, **dict(history or {})}, profile, detail=detail)

    def _summary(self, row, profile, *, detail=False, check_save=True):
        row = dict(row)
        row.update(name=row["title"], cover_file=row["cover"], pinned=bool(row["pinned"]),
                   fully_installed=row["state"] in ("installed", "updating") or bool(row["fully_installed"]),
                   update_needed=bool(row["update_needed"]), downloaded_bytes=row["download_bytes"],
                   total_bytes=row["download_total"], kind="game", profile=profile,
                   last_played=row.get("last_played"), playtime_s=row.get("playtime_s") or 0,
                   play_count=row.get("play_count") or 0)
        row["has_save"] = False
        if detail and row["source"] in ("builtin", "dev"):
            usage = self.downloads.usage(self.data_dir(row["id"]), priority=True)
            row.update(internet=self.internet(row["id"]), has_data=usage.has_data if usage else None,
                       data_bytes=usage.bytes if usage else None)
        if check_save or detail:
            path = self.saves.joinpath(profile, *parts(row["id"]))
            row["has_save"] = has_save(path)
            if detail:
                row.update(save_path=str(path), save={"state": "saved" if row["has_save"] else "none",
                                                      "bytes": self._save_sizes(path)[0]})
        return row

    def _listing(self, *, history_only):
        profile = self.active
        condition = "g.state='history_only' AND h.playtime_s>0" if history_only else "g.state!='history_only'"
        rows = self.db.execute(f"""
            SELECT g.*, h.last_played, h.playtime_s, h.play_count, h.save_cleared_at
            FROM games g LEFT JOIN history h ON h.game=g.id AND h.profile=?
                AND h.account=CASE WHEN g.source='steam' THEN
                    COALESCE((SELECT account FROM steam_snapshot WHERE slot=1),'') ELSE '' END
            WHERE {condition}
        """, (profile,))
        # Steam normally manages saves outside Couchmix's profile directory.
        steam_saves = (self.saves / profile / "steam").is_dir()
        return [self._summary(r, profile, check_save=r["source"] != "steam" or steam_saves) for r in rows]

    def steam_history(self):
        return sorted(self._listing(history_only=True),
                      key=lambda r: (-r["playtime_s"], -(r["last_played"] or 0), r["title"].casefold()))

    def games(self):
        return sorted(self._listing(history_only=False),
                      key=lambda r: (-(r["last_played"] or 0), r["title"].casefold()))

    def played(self, gid, seconds=0, started=False):
        with self.db:
            self.db.execute("INSERT INTO history(profile,game,account,last_played,playtime_s,play_count) VALUES (?,?,?,?,?,?) "
                            "ON CONFLICT(profile,game,account) DO UPDATE SET "
                            "last_played=CASE WHEN excluded.play_count>0 THEN excluded.last_played ELSE last_played END, "
                            "playtime_s=playtime_s+excluded.playtime_s, play_count=play_count+excluded.play_count",
                            (self.active, gid, self._history_account(gid), time.time(), max(0, seconds), int(started)))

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
                                "ON CONFLICT(profile,game,account) DO UPDATE SET save_cleared_at=excluded.save_cleared_at",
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
                self.db.execute("DELETE FROM game_settings WHERE game=?", (gid,))
                self.db.execute("DELETE FROM controller_remaps WHERE game=?", (gid,))
            self.downloads.retire(self.data_dir(gid))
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
        with self._read_connection() as db:
            size, count = db.execute("SELECT COALESCE(SUM(size),0), COUNT(*) FROM games "
                                     "WHERE state NOT IN ('not_installed','history_only')").fetchone()
            usage = [self.downloads.usage(self.data_dir(gid)) for gid, in db.execute(
                "SELECT id FROM games WHERE source IN ('builtin','dev')")]
        saved, runtime_bytes = self._save_sizes(self.saves, library=True)
        return {"free": fs.f_bavail * fs.f_frsize, "total": (fs.f_blocks - fs.f_bfree + fs.f_bavail) * fs.f_frsize,
                "reserve": 256 << 20, "games_bytes": size, "games": count,
                "saves_bytes": saved, "data_bytes": sum(u.bytes for u in usage) if None not in usage else None,
                "caches_bytes": runtime_bytes + tree_size(self.caches) + tree_size(self.root / "steam-covers")}
