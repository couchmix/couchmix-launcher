"""SQLite storage, anti-slop Popular ranking, and rate limiting for the Couchmix catalog."""

import math
import os
import secrets
import shutil
import sqlite3
import threading
import time

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS devices (
    device_id TEXT PRIMARY KEY,
    pubkey_pem TEXT NOT NULL,
    banned INTEGER NOT NULL DEFAULT 0,
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS games (
    id TEXT PRIMARY KEY,
    parent_id TEXT,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    creator_name TEXT NOT NULL DEFAULT 'Anonymous',
    players INTEGER NOT NULL DEFAULT 1,
    prompt_summary TEXT NOT NULL DEFAULT '',
    godot_version TEXT NOT NULL DEFAULT '4.7.2',
    sha256 TEXT NOT NULL UNIQUE,
    size_bytes INTEGER NOT NULL,
    has_cover INTEGER NOT NULL DEFAULT 0,
    cover_ext TEXT NOT NULL DEFAULT '.png',
    device_id TEXT NOT NULL,
    created_at REAL NOT NULL,
    hidden INTEGER NOT NULL DEFAULT 0,
    hidden_reason TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_games_created ON games(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_games_parent ON games(parent_id);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    duration_s REAL NOT NULL,
    players_connected INTEGER NOT NULL DEFAULT 1,
    remixed INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    FOREIGN KEY(game_id) REFERENCES games(id)
);

CREATE INDEX IF NOT EXISTS idx_sessions_game ON sessions(game_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_device_game ON sessions(device_id, game_id, created_at DESC);

CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    FOREIGN KEY(game_id) REFERENCES games(id)
);

CREATE INDEX IF NOT EXISTS idx_reports_game ON reports(game_id, device_id);
"""


def _median(vals):
    if not vals:
        return 0.0
    s = sorted(vals)
    m = len(s) // 2
    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) * 0.5


def compute_popular_score(*, unique_devices, meaningful_sessions, median_session_s,
                          multiplayer_sessions, remix_count, age_days):
    """Anti-slop popularity score rewarding real couch sessions, multiplayer, and remixes."""
    engagement = (
        math.log1p(max(0, unique_devices)) * 3.0
        + math.log1p(max(0, meaningful_sessions)) * 2.0
        + min(median_session_s / 60.0, 20.0) * 0.65
        + math.log1p(max(0, multiplayer_sessions)) * 2.5
        + math.log1p(max(0, remix_count)) * 3.5
    )
    gravity = (1.0 + max(0.0, age_days) / 14.0) ** 0.75
    return round(engagement / gravity, 4)


class CatalogDB:
    """Thread-safe SQLite + local blob directory store."""

    def __init__(self, data_dir, *, max_publishes_per_hour=20, max_sessions_per_hour=120,
                 auto_hide_reports=5):
        self.data_dir = os.path.abspath(data_dir)
        self.db_path = os.path.join(self.data_dir, "catalog.db")
        self.blobs_dir = os.path.join(self.data_dir, "blobs")
        self.max_publishes_per_hour = int(max_publishes_per_hour)
        self.max_sessions_per_hour = int(max_sessions_per_hour)
        self.auto_hide_reports = int(auto_hide_reports)
        os.makedirs(self.blobs_dir, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    def close(self):
        with self._lock:
            self._conn.close()

    def blob_dir(self, game_id):
        return os.path.join(self.blobs_dir, game_id)

    def cart_path(self, game_id):
        return os.path.join(self.blob_dir(game_id), "cart.cmx")

    def cover_path(self, game_id, ext=".png"):
        return os.path.join(self.blob_dir(game_id), "cover" + ext)

    def touch_device(self, device_id, pubkey_pem, now=None):
        ts = time.time() if now is None else float(now)
        with self._lock:
            row = self._conn.execute(
                "SELECT banned FROM devices WHERE device_id = ?", (device_id,)
            ).fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO devices(device_id, pubkey_pem, banned, first_seen, last_seen) VALUES (?, ?, 0, ?, ?)",
                    (device_id, pubkey_pem, ts, ts),
                )
                self._conn.commit()
                return False
            self._conn.execute(
                "UPDATE devices SET last_seen = ? WHERE device_id = ?", (ts, device_id)
            )
            self._conn.commit()
            return bool(row["banned"])

    def ban_device(self, device_id, banned=True):
        with self._lock:
            self._conn.execute(
                "UPDATE devices SET banned = ? WHERE device_id = ?", (1 if banned else 0, device_id)
            )
            self._conn.commit()

    def check_publish_rate(self, device_id, now=None):
        ts = time.time() if now is None else float(now)
        with self._lock:
            n = self._conn.execute(
                "SELECT COUNT(*) FROM games WHERE device_id = ? AND created_at >= ?",
                (device_id, ts - 3600.0),
            ).fetchone()[0]
        return n < self.max_publishes_per_hour

    def check_session_rate(self, device_id, now=None):
        ts = time.time() if now is None else float(now)
        with self._lock:
            n = self._conn.execute(
                "SELECT COUNT(*) FROM sessions WHERE device_id = ? AND created_at >= ?",
                (device_id, ts - 3600.0),
            ).fetchone()[0]
        return n < self.max_sessions_per_hour

    def count_games(self):
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM games WHERE hidden = 0").fetchone()[0])

    def find_by_sha256(self, sha256):
        with self._lock:
            row = self._conn.execute("SELECT * FROM games WHERE sha256 = ?", (sha256,)).fetchone()
            return self._hydrate(row) if row else None

    def create_game(self, *, staged_cart_path, sha256, size_bytes, title, description,
                    creator_name, players, parent_id, prompt_summary, godot_version,
                    device_id, cover_bytes=None, cover_ext=".png", now=None):
        ts = time.time() if now is None else float(now)
        with self._lock:
            existing = self._conn.execute("SELECT * FROM games WHERE sha256 = ?", (sha256,)).fetchone()
            if existing is not None:
                return self._hydrate(existing), True

            if parent_id:
                p_row = self._conn.execute("SELECT id FROM games WHERE id = ?", (parent_id,)).fetchone()
                if p_row is None:
                    parent_id = None

            game_id = secrets.token_hex(8)
            bdir = self.blob_dir(game_id)
            os.makedirs(bdir, exist_ok=True)
            dst_cart = self.cart_path(game_id)
            shutil.copyfile(staged_cart_path, dst_cart + ".tmp")
            os.replace(dst_cart + ".tmp", dst_cart)

            has_cover = 0
            if cover_bytes:
                ext = ".jpg" if cover_ext == ".jpg" else ".png"
                dst_cov = self.cover_path(game_id, ext)
                with open(dst_cov + ".tmp", "wb") as f:
                    f.write(cover_bytes)
                os.replace(dst_cov + ".tmp", dst_cov)
                has_cover = 1
                cover_ext = ext
            else:
                cover_ext = ".png"

            self._conn.execute(
                """INSERT INTO games(
                    id, parent_id, title, description, creator_name, players,
                    prompt_summary, godot_version, sha256, size_bytes, has_cover,
                    cover_ext, device_id, created_at, hidden, hidden_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '')""",
                (
                    game_id, parent_id, title[:100], description[:1000], creator_name[:60],
                    max(1, min(4, int(players))), prompt_summary[:500], godot_version[:32],
                    sha256, int(size_bytes), has_cover, cover_ext, device_id, ts,
                ),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone()
            return self._hydrate(row, now=ts), False

    def _hydrate(self, row, now=None):
        ts = time.time() if now is None else float(now)
        gid = row["id"]
        sess_rows = self._conn.execute(
            "SELECT device_id, duration_s, players_connected, remixed FROM sessions WHERE game_id = ?",
            (gid,),
        ).fetchall()
        remix_children = self._conn.execute(
            "SELECT COUNT(*) FROM games WHERE parent_id = ? AND hidden = 0", (gid,)
        ).fetchone()[0]
        durations = [float(s["duration_s"]) for s in sess_rows]
        unique_devs = len({s["device_id"] for s in sess_rows})
        meaningful = sum(1 for d in durations if d >= 30.0)
        mp_sessions = sum(1 for s in sess_rows if int(s["players_connected"]) >= 2 and float(s["duration_s"]) >= 20.0)
        sess_remixes = sum(1 for s in sess_rows if int(s["remixed"]))
        remix_count = int(remix_children) + int(sess_remixes)
        med = _median(durations)
        age_days = max(0.0, (ts - float(row["created_at"])) / 86400.0)
        score = compute_popular_score(
            unique_devices=unique_devs,
            meaningful_sessions=meaningful,
            median_session_s=med,
            multiplayer_sessions=mp_sessions,
            remix_count=remix_count,
            age_days=age_days,
        )
        return {
            "id": gid,
            "parent_id": row["parent_id"],
            "title": row["title"],
            "description": row["description"],
            "creator_name": row["creator_name"],
            "players": int(row["players"]),
            "prompt_summary": row["prompt_summary"],
            "godot_version": row["godot_version"],
            "sha256": row["sha256"],
            "size_bytes": int(row["size_bytes"]),
            "has_cover": bool(row["has_cover"]),
            "cover_ext": row["cover_ext"],
            "created_at": float(row["created_at"]),
            "hidden": bool(row["hidden"]),
            "play_count": len(sess_rows),
            "unique_players": unique_devs,
            "median_session_s": round(med, 1),
            "multiplayer_sessions": mp_sessions,
            "remix_count": remix_count,
            "score": score,
        }

    def get_game(self, game_id, *, include_hidden=False, now=None):
        with self._lock:
            row = self._conn.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone()
            if row is None or (row["hidden"] and not include_hidden):
                return None
            item = self._hydrate(row, now=now)
            remixes = [
                self._hydrate(r, now=now)
                for r in self._conn.execute(
                    "SELECT * FROM games WHERE parent_id = ? AND hidden = 0 ORDER BY created_at DESC LIMIT 20",
                    (game_id,),
                ).fetchall()
            ]
            return item, remixes

    def list_games(self, *, sort="popular", query="", limit=24, offset=0, now=None):
        q = (query or "").strip().lower()
        limit = max(1, min(100, int(limit)))
        offset = max(0, int(offset))
        with self._lock:
            if q:
                like = f"%{q}%"
                rows = self._conn.execute(
                    """SELECT * FROM games WHERE hidden = 0 AND (
                        lower(title) LIKE ? OR lower(description) LIKE ?
                        OR lower(creator_name) LIKE ? OR lower(prompt_summary) LIKE ?
                    )""",
                    (like, like, like, like),
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM games WHERE hidden = 0").fetchall()
            items = [self._hydrate(r, now=now) for r in rows]
        if sort == "new":
            items.sort(key=lambda g: g["created_at"], reverse=True)
        else:
            items.sort(key=lambda g: (g["score"], g["play_count"], g["created_at"]), reverse=True)
        total = len(items)
        return items[offset:offset + limit], total

    def record_session(self, game_id, device_id, *, duration_s, players_connected=1, remixed=False, now=None):
        ts = time.time() if now is None else float(now)
        with self._lock:
            row = self._conn.execute("SELECT id FROM games WHERE id = ? AND hidden = 0", (game_id,)).fetchone()
            if row is None:
                return False
            self._conn.execute(
                """INSERT INTO sessions(game_id, device_id, duration_s, players_connected, remixed, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (game_id, device_id, max(0.0, min(86400.0, float(duration_s))),
                 max(1, min(4, int(players_connected))), 1 if remixed else 0, ts),
            )
            self._conn.commit()
            return True

    def record_report(self, game_id, device_id, *, reason, detail="", now=None):
        ts = time.time() if now is None else float(now)
        with self._lock:
            row = self._conn.execute("SELECT id FROM games WHERE id = ?", (game_id,)).fetchone()
            if row is None:
                return False, False
            self._conn.execute(
                "INSERT INTO reports(game_id, device_id, reason, detail, created_at) VALUES (?, ?, ?, ?, ?)",
                (game_id, device_id, reason[:100], detail[:500], ts),
            )
            unique_reporters = self._conn.execute(
                "SELECT COUNT(DISTINCT device_id) FROM reports WHERE game_id = ?", (game_id,)
            ).fetchone()[0]
            auto_hidden = False
            if self.auto_hide_reports > 0 and unique_reporters >= self.auto_hide_reports:
                self._conn.execute(
                    "UPDATE games SET hidden = 1, hidden_reason = 'community_reports' WHERE id = ?",
                    (game_id,),
                )
                auto_hidden = True
            self._conn.commit()
            return True, auto_hidden

    def hide_game(self, game_id, reason="moderator"):
        with self._lock:
            cur = self._conn.execute(
                "UPDATE games SET hidden = 1, hidden_reason = ? WHERE id = ?", (reason[:200], game_id)
            )
            self._conn.commit()
            return cur.rowcount > 0

    def list_takedowns(self):
        with self._lock:
            return [r["id"] for r in self._conn.execute("SELECT id FROM games WHERE hidden = 1").fetchall()]
