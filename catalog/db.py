"""SQLite storage, anti-slop Popular ranking, and rate limiting for the Couchmix catalog.

Consoles have no accounts: each signs with an Ed25519 key it makes itself,
so a device id costs nothing to mint (a Sybil). What keeps one person with a
script from steering Popular or taking games down is all here, server-side:

- rate limits per device AND per client network (an IPv4 /24 or IPv6 /64),
  taken atomically, failed publishes counted, and a cap on new device ids
  per network per hour;
- ranking from per-device aggregates (one median sample per device, a few
  sessions counted per device), at most a few devices counted per network,
  the publisher's own plays left out, remixes counted from distinct-device
  child uploads (parent_id), never from a client flag, and no Popular score
  at all below a minimum number of devices;
- community auto-hide only from reports by devices first seen before the
  game was published, from several networks; it hides the game pending a
  moderator's review rather than listing it as a takedown.

Residual risk: someone with many networks (a botnet, a cloud account) and
keys made ahead of time can still reach the thresholds. That needs a real
identity or attestation, which v1 defers; moderators can restore games
(restore_game, after which only new reports count) and ban devices.
"""

import ipaddress
import math
import os
import secrets
import shutil
import sqlite3
import threading
import time

# A session longer than this is clamped to it: four hours of couch play.
MAX_SESSION_S = 4 * 3600.0
# Sessions a device adds to a game's counts (meaningful, multiplayer).
PER_DEVICE_SESSION_CAP = 5
COMMUNITY_HIDDEN = "community_reports"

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

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    device_id TEXT NOT NULL,
    net TEXT NOT NULL,
    created_at REAL NOT NULL
);
"""

# Columns added since the first schema, for a catalog.db made before them.
_MIGRATIONS = (
    ("devices", "first_net", "TEXT NOT NULL DEFAULT ''"),
    ("games", "net", "TEXT NOT NULL DEFAULT ''"),
    ("sessions", "net", "TEXT NOT NULL DEFAULT ''"),
    ("reports", "net", "TEXT NOT NULL DEFAULT ''"),
    # When a moderator last restored the game: reports made before it were
    # reviewed and no longer count toward an auto-hide.
    ("games", "reviewed_at", "REAL NOT NULL DEFAULT 0"),
)

INDEXES = """
CREATE INDEX IF NOT EXISTS idx_events_device ON events(kind, device_id, created_at);
CREATE INDEX IF NOT EXISTS idx_events_net ON events(kind, net, created_at);
CREATE INDEX IF NOT EXISTS idx_devices_net ON devices(first_net, first_seen);
"""


def network_of(ip):
    """The network a client address is counted in: its IPv4 /24 or IPv6
    /64 (an IPv4-mapped IPv6 address as its IPv4), or the text itself."""
    try:
        addr = ipaddress.ip_address(str(ip).strip())
    except ValueError:
        return str(ip or "unknown")[:64]
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    prefix = 24 if addr.version == 4 else 64
    return str(ipaddress.ip_network(f"{addr}/{prefix}", strict=False))


def _finite(v, default=0.0):
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return default
    return f if math.isfinite(f) else default


def _capped_per_net(rows, cap):
    """rows: (device_id, net) in the order they count; the device ids that
    count, at most cap per network."""
    per_net = {}
    out = []
    seen = set()
    for dev, net in rows:
        if dev in seen:
            continue
        seen.add(dev)
        n = per_net.get(net, 0)
        if cap and n >= cap:
            continue
        per_net[net] = n + 1
        out.append(dev)
    return out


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

    def __init__(self, data_dir, *, max_publishes_per_hour=20, max_sessions_per_hour=60,
                 auto_hide_reports=5, max_reports_per_hour=10, max_publishes_per_net_hour=60,
                 max_sessions_per_net_hour=600, max_reports_per_net_hour=30,
                 max_new_devices_per_net_hour=20, auto_hide_min_networks=3,
                 min_rank_devices=3, max_rank_devices_per_net=4):
        self.data_dir = os.path.abspath(data_dir)
        self.db_path = os.path.join(self.data_dir, "catalog.db")
        self.blobs_dir = os.path.join(self.data_dir, "blobs")
        self.max_publishes_per_hour = int(max_publishes_per_hour)
        self.max_sessions_per_hour = int(max_sessions_per_hour)
        self.max_reports_per_hour = int(max_reports_per_hour)
        self.max_publishes_per_net_hour = int(max_publishes_per_net_hour)
        self.max_sessions_per_net_hour = int(max_sessions_per_net_hour)
        self.max_reports_per_net_hour = int(max_reports_per_net_hour)
        self.max_new_devices_per_net_hour = int(max_new_devices_per_net_hour)
        self.auto_hide_reports = int(auto_hide_reports)
        self.auto_hide_min_networks = int(auto_hide_min_networks)
        self.min_rank_devices = int(min_rank_devices)
        self.max_rank_devices_per_net = int(max_rank_devices_per_net)
        self._events_since_prune = 0
        os.makedirs(self.blobs_dir, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            for table, col, decl in _MIGRATIONS:
                cols = {r["name"] for r in self._conn.execute(f"PRAGMA table_info({table})")}
                if col not in cols:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
            self._conn.executescript(INDEXES)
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

    # ─── devices ──────────────────────────────────────────────────────────

    def is_banned(self, device_id):
        with self._lock:
            row = self._conn.execute("SELECT banned FROM devices WHERE device_id = ?", (device_id,)).fetchone()
        return bool(row and row["banned"])

    def register_device(self, device_id, pubkey_pem, *, net="", now=None):
        """Note a signed request from device_id: "ok", "banned", or
        "rate_limited" when its network has made too many new device ids
        this hour (an unseen id is then not stored)."""
        ts = time.time() if now is None else float(now)
        net = str(net)[:64]
        with self._lock:
            row = self._conn.execute(
                "SELECT banned FROM devices WHERE device_id = ?", (device_id,)
            ).fetchone()
            if row is None:
                if self.max_new_devices_per_net_hour > 0 and net:
                    n = self._conn.execute(
                        "SELECT COUNT(*) FROM devices WHERE first_net = ? AND first_seen >= ?",
                        (net, ts - 3600.0),
                    ).fetchone()[0]
                    if n >= self.max_new_devices_per_net_hour:
                        return "rate_limited"
                self._conn.execute(
                    "INSERT INTO devices(device_id, pubkey_pem, banned, first_seen, last_seen, first_net) "
                    "VALUES (?, ?, 0, ?, ?, ?)",
                    (device_id, pubkey_pem, ts, ts, net),
                )
                self._conn.commit()
                return "ok"
            self._conn.execute(
                "UPDATE devices SET last_seen = ? WHERE device_id = ?", (ts, device_id)
            )
            self._conn.commit()
            return "banned" if row["banned"] else "ok"

    def touch_device(self, device_id, pubkey_pem, now=None, net=""):
        """register_device without the new-device limit's answer: whether
        the device is banned."""
        return self.register_device(device_id, pubkey_pem, net=net, now=now) == "banned"

    def ban_device(self, device_id, banned=True):
        with self._lock:
            self._conn.execute(
                "UPDATE devices SET banned = ? WHERE device_id = ?", (1 if banned else 0, device_id)
            )
            self._conn.commit()

    # ─── rate limits ──────────────────────────────────────────────────────

    def _limits(self, kind):
        return {
            "publish": (self.max_publishes_per_hour, self.max_publishes_per_net_hour),
            "session": (self.max_sessions_per_hour, self.max_sessions_per_net_hour),
            "report": (self.max_reports_per_hour, self.max_reports_per_net_hour),
        }[kind]

    def _rate_ok(self, kind, device_id, net, ts):
        per_device, per_net = self._limits(kind)
        since = ts - 3600.0
        if per_device > 0:
            n = self._conn.execute(
                "SELECT COUNT(*) FROM events WHERE kind = ? AND device_id = ? AND created_at >= ?",
                (kind, device_id, since),
            ).fetchone()[0]
            if n >= per_device:
                return False
        if per_net > 0 and net:
            n = self._conn.execute(
                "SELECT COUNT(*) FROM events WHERE kind = ? AND net = ? AND created_at >= ?",
                (kind, net, since),
            ).fetchone()[0]
            if n >= per_net:
                return False
        return True

    def take_rate(self, kind, device_id, net="", now=None):
        """One "publish", "session" or "report" for device_id from net, if
        both are under their hourly limits: checked and counted at once, so
        parallel requests can't all pass. Failed publishes count too."""
        ts = time.time() if now is None else float(now)
        net = str(net)[:64]
        with self._lock:
            if not self._rate_ok(kind, device_id, net, ts):
                return False
            self._conn.execute(
                "INSERT INTO events(kind, device_id, net, created_at) VALUES (?, ?, ?, ?)",
                (kind, device_id, net, ts),
            )
            self._events_since_prune += 1
            if self._events_since_prune >= 500:
                self._events_since_prune = 0
                self._conn.execute("DELETE FROM events WHERE created_at < ?", (ts - 7200.0,))
            self._conn.commit()
            return True

    def check_publish_rate(self, device_id, now=None, net=""):
        ts = time.time() if now is None else float(now)
        with self._lock:
            return self._rate_ok("publish", device_id, str(net)[:64], ts)

    def check_session_rate(self, device_id, now=None, net=""):
        ts = time.time() if now is None else float(now)
        with self._lock:
            return self._rate_ok("session", device_id, str(net)[:64], ts)

    # ─── games ────────────────────────────────────────────────────────────

    def count_games(self):
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM games WHERE hidden = 0").fetchone()[0])

    def find_by_sha256(self, sha256):
        with self._lock:
            row = self._conn.execute("SELECT * FROM games WHERE sha256 = ?", (sha256,)).fetchone()
            return self._hydrate(row) if row else None

    def game_state(self, game_id):
        """None for no such game, else "visible" or "hidden"."""
        if not game_id:
            return None
        with self._lock:
            row = self._conn.execute("SELECT hidden FROM games WHERE id = ?", (game_id,)).fetchone()
        if row is None:
            return None
        return "hidden" if row["hidden"] else "visible"

    def create_game(self, *, staged_cart_path, sha256, size_bytes, title, description,
                    creator_name, players, parent_id, prompt_summary, godot_version,
                    device_id, cover_bytes=None, cover_ext=".png", net="", now=None):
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
                    cover_ext, device_id, created_at, hidden, hidden_reason, net
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '', ?)""",
                (
                    game_id, parent_id, title[:100], description[:1000], creator_name[:60],
                    max(1, min(4, int(players))), prompt_summary[:500], godot_version[:32],
                    sha256, int(size_bytes), has_cover, cover_ext, device_id, ts, str(net)[:64],
                ),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone()
            return self._hydrate(row, now=ts), False

    def _hydrate(self, row, now=None):
        ts = time.time() if now is None else float(now)
        gid = row["id"]
        owner = row["device_id"]
        sess_rows = self._conn.execute(
            "SELECT device_id, duration_s, players_connected, net FROM sessions "
            "WHERE game_id = ? ORDER BY created_at",
            (gid,),
        ).fetchall()
        # The publisher's own plays don't count, and at most a few devices
        # per network do: minted keys from one place add little.
        others = [s for s in sess_rows if s["device_id"] != owner]
        counted = set(_capped_per_net(((s["device_id"], s["net"]) for s in others),
                                      self.max_rank_devices_per_net))
        per_dev = {}
        for s in others:
            if s["device_id"] in counted:
                per_dev.setdefault(s["device_id"], []).append(s)
        unique_devs = len(per_dev)
        meaningful = mp_sessions = 0
        dev_medians = []
        for rows in per_dev.values():
            durs = [float(r["duration_s"]) for r in rows]
            meaningful += min(PER_DEVICE_SESSION_CAP, sum(1 for d in durs if d >= 30.0))
            mp_sessions += min(PER_DEVICE_SESSION_CAP, sum(
                1 for r in rows if int(r["players_connected"]) >= 2 and float(r["duration_s"]) >= 20.0))
            dev_medians.append(_median(durs))
        med = _median(dev_medians)
        # Remixes: published children from other devices, one per device.
        child_rows = self._conn.execute(
            "SELECT device_id, net FROM games WHERE parent_id = ? AND hidden = 0 AND device_id != ? "
            "ORDER BY created_at",
            (gid, owner),
        ).fetchall()
        remix_count = len(_capped_per_net(((c["device_id"], c["net"]) for c in child_rows),
                                          self.max_rank_devices_per_net))
        age_days = max(0.0, (ts - float(row["created_at"])) / 86400.0)
        ranked = unique_devs >= max(1, self.min_rank_devices)
        score = compute_popular_score(
            unique_devices=unique_devs,
            meaningful_sessions=meaningful,
            median_session_s=med,
            multiplayer_sessions=mp_sessions,
            remix_count=remix_count,
            age_days=age_days,
        ) if ranked else 0.0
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
            "ranked": ranked,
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
            # Games below the device minimum have no score: newest first,
            # after every ranked one (play_count is gameable, so not that).
            items.sort(key=lambda g: (g["ranked"], g["score"], g["created_at"]), reverse=True)
        total = len(items)
        return items[offset:offset + limit], total

    # ─── signals ──────────────────────────────────────────────────────────

    def record_session(self, game_id, device_id, *, duration_s, players_connected=1, remixed=False,
                       net="", now=None):
        """One play session. remixed is ignored (remixes are counted from
        published children). The duration is clamped to MAX_SESSION_S and
        to how long the game has existed; players to 1-4."""
        del remixed
        ts = time.time() if now is None else float(now)
        dur = max(0.0, min(MAX_SESSION_S, _finite(duration_s)))
        players = int(max(1.0, min(4.0, _finite(players_connected, 1.0))))
        with self._lock:
            row = self._conn.execute(
                "SELECT created_at FROM games WHERE id = ? AND hidden = 0", (game_id,)
            ).fetchone()
            if row is None:
                return False
            dur = min(dur, max(0.0, ts - float(row["created_at"]) + 300.0))
            self._conn.execute(
                """INSERT INTO sessions(game_id, device_id, duration_s, players_connected, remixed, created_at, net)
                   VALUES (?, ?, ?, ?, 0, ?, ?)""",
                (game_id, device_id, dur, players, ts, str(net)[:64]),
            )
            self._conn.commit()
            return True

    def record_report(self, game_id, device_id, *, reason, detail="", net="", now=None):
        """A report: (found, hidden now). One per device per game counts.
        The game is hidden for review once auto_hide_reports devices first
        seen before it was published (not its publisher, not banned) from
        at least auto_hide_min_networks networks have reported it."""
        ts = time.time() if now is None else float(now)
        with self._lock:
            row = self._conn.execute(
                "SELECT id, device_id, created_at, hidden, reviewed_at FROM games WHERE id = ?", (game_id,)
            ).fetchone()
            if row is None:
                return False, False
            already = self._conn.execute(
                "SELECT 1 FROM reports WHERE game_id = ? AND device_id = ? LIMIT 1", (game_id, device_id)
            ).fetchone()
            if already is None:
                self._conn.execute(
                    "INSERT INTO reports(game_id, device_id, reason, detail, created_at, net) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (game_id, device_id, reason[:100], detail[:500], ts, str(net)[:64]),
                )
            qual = self._conn.execute(
                """SELECT COUNT(DISTINCT r.device_id), COUNT(DISTINCT r.net)
                   FROM reports r JOIN devices d ON d.device_id = r.device_id
                   WHERE r.game_id = ? AND r.device_id != ? AND d.banned = 0 AND d.first_seen < ?
                     AND r.created_at > ?""",
                (game_id, row["device_id"], float(row["created_at"]), float(row["reviewed_at"] or 0)),
            ).fetchone()
            reporters, nets = int(qual[0]), int(qual[1])
            hidden = bool(row["hidden"])
            need_nets = min(self.auto_hide_min_networks, self.auto_hide_reports)
            if (not hidden and self.auto_hide_reports > 0 and reporters >= self.auto_hide_reports
                    and nets >= need_nets):
                self._conn.execute(
                    "UPDATE games SET hidden = 1, hidden_reason = ? WHERE id = ?",
                    (COMMUNITY_HIDDEN, game_id),
                )
                hidden = True
            self._conn.commit()
            return True, hidden

    # ─── moderation ───────────────────────────────────────────────────────

    def hide_game(self, game_id, reason="moderator"):
        """A moderator's takedown: listed by list_takedowns, so consoles
        that installed the game stop offering it."""
        reason = str(reason or "moderator")[:200]
        if reason == COMMUNITY_HIDDEN:
            reason = "moderator"
        with self._lock:
            cur = self._conn.execute(
                "UPDATE games SET hidden = 1, hidden_reason = ? WHERE id = ?", (reason, game_id)
            )
            self._conn.commit()
            return cur.rowcount > 0

    def restore_game(self, game_id, now=None):
        """Undo a hide, a community one or a moderator's. The reports made
        so far count as reviewed: only reports made after this can hide
        the game again (and a device that already reported it doesn't get
        a second report)."""
        ts = time.time() if now is None else float(now)
        with self._lock:
            cur = self._conn.execute(
                "UPDATE games SET hidden = 0, hidden_reason = '', reviewed_at = ? WHERE id = ?",
                (ts, game_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def list_pending_review(self):
        """Games hidden by community reports, for a moderator to take down
        (hide_game) or restore (restore_game)."""
        with self._lock:
            return [r["id"] for r in self._conn.execute(
                "SELECT id FROM games WHERE hidden = 1 AND hidden_reason = ? ORDER BY created_at",
                (COMMUNITY_HIDDEN,),
            ).fetchall()]

    def list_takedowns(self):
        """Moderator takedowns. A game hidden by community reports alone is
        out of Popular and its downloads stop, but it isn't listed here
        until a moderator confirms it: reports from minted keys can't make
        every console disable a game."""
        with self._lock:
            return [r["id"] for r in self._conn.execute(
                "SELECT id FROM games WHERE hidden = 1 AND hidden_reason != ?", (COMMUNITY_HIDDEN,)
            ).fetchall()]
