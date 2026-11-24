"""Wave 3 & Wave 4 launcher UI state, navigation, and views (Milestone 024).

Pure logic (no Qt dependency) mixed into Console alongside itch_ui.ItchMixin
and catalog_ui.CatalogMixin. Covers:
  - RetroAchievements per-profile status, live achievement_unlocked toast queue,
    and per-game progress summary on GamePage
  - GogBrowse.qml (Curated "Ready to play on Couchmix" GOG native recipes,
    QR account linking, and gog_preview on GamePage)
  - StreamingBrowse.qml (3-tab Streaming Hub: PlayStation Remote Play,
    Xbox Cloud Gaming, GeForce NOW)
  - ConsolePair.qml (PlayStation 4/5 LAN discovery + 8-digit PIN pairing flow)
"""

from . import covers
from . import itch_ui

ACHIEVEMENT_TOAST_S = 5.0
ACH_QUEUE_MAX = 8
ACH_SEEN_MAX = 50

GOG_COLS = 5
GOG_RECIPE_LABELS = {
    "scummvm": "ScummVM",
    "dosbox": "DOS",
    "portmaster_bridge": "PortMaster Bridge",
}

CLOUD_COLS = 5
STREAMING_TABS = (
    ("playstation", "PlayStation"),
    ("xcloud", "Xbox Cloud"),
    ("gfn", "GeForce NOW"),
)
STREAMING_TAB_IDS = tuple(tid for tid, _ in STREAMING_TABS)
STREAMING_TAB_LABELS = dict(STREAMING_TABS)
CLOUD_PROVIDERS = ("xcloud", "gfn")
CLOUD_PROVIDER_NAMES = {
    "xcloud": "Xbox Cloud Gaming",
    "gfn": "GeForce NOW",
}

PS_CONSOLE_ACTIONS = (
    ("pin", "Pin to Home"),
    ("wake", "Wake"),
    ("unpair", "Unpair"),
)

# 4x3 numeric keypad for 8-digit PlayStation Remote Play PIN entry.
PIN_KEYPAD = (
    ("1", "2", "3"),
    ("4", "5", "6"),
    ("7", "8", "9"),
    ("clear", "0", "back"),
)
PIN_KEY_LABELS = {"clear": "Clear", "back": "⌫"}
PSN_ACCOUNT_ID_HINT = "Paste or type your Base64 PSN Account ID"
_PSN_ID_ALLOWED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=._-")
_PSN_ID_MAX_LEN = 128


def _merge_auth_pending(prev, incoming):
    """Merge a partial pending auth event/reply without wiping existing QR URL fields."""
    merged = dict(prev) if isinstance(prev, dict) and prev.get("state") in ("starting", "pending") else {}
    if isinstance(incoming, dict):
        for k, v in incoming.items():
            if v is not None and v != "":
                merged[k] = v
    if merged.get("state") in (None, "", "starting"):
        merged["state"] = "pending"
    return merged


def _resolve_gog_game_id(summary):
    if not isinstance(summary, dict):
        return ""
    for key in ("game_id", "bridge_target_id", "id"):
        val = summary.get(key)
        if isinstance(val, str) and val:
            return val
    return ""


def _int_or_zero(val):
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return 0
    if val != val or abs(val) == float("inf"):
        return 0
    return max(0, int(val))


def gog_recipe_badge(rec):
    if not isinstance(rec, dict):
        return ""
    rk = rec.get("recipe_kind")
    if isinstance(rk, str) and rk in GOG_RECIPE_LABELS:
        return GOG_RECIPE_LABELS[rk]
    src = rec.get("source")
    if isinstance(src, dict):
        srk = src.get("recipe_kind")
        if isinstance(srk, str) and srk in GOG_RECIPE_LABELS:
            return GOG_RECIPE_LABELS[srk]
    return itch_ui.runtime_badge(rec) or ""


def is_stream_only(rec):
    if not isinstance(rec, dict):
        return False
    src = rec.get("source")
    return isinstance(src, dict) and src.get("stream_only") is True


def is_ra_eligible(rec):
    if not isinstance(rec, dict):
        return False
    if rec.get("state") in ("itch_preview", "catalog_preview", "gog_preview", "cloud_preview"):
        return False
    rt = rec.get("runtime")
    ad = rec.get("adapter")
    if rt == "couchmix-libretro":
        return True
    if isinstance(ad, str) and ad.startswith("libretro-"):
        return True
    return False


def _empty_consolepair():
    return {
        "host_ip": "",
        "host_type": "ps5",
        "host_name": "",
        "mac": "",
        "psn_account_id": "",
        "pin": "",
        "edit_field": "pin",  # "pin" | "psn_account_id"
        "row": 0,   # -1 = PSN Account ID field, 0..3 = keypad rows, 4 = Pair console button
        "col": 0,   # 0..2
        "disc_idx": 0,
        "pairing": False,
        "error": "",
    }


class Wave34Mixin:
    """RetroAchievements, GOG native recipes, and Streaming Hub for Console."""

    def init_wave34(self):
        # RetroAchievements
        self.ra_acct = {"linked": False, "username": ""}
        self.ra_progress = {}  # game_id -> normalized progress dict
        self.ra_progress_requested_gid = None
        self.ach_toast = None
        self.ach_toast_queue = []
        self.ach_toast_seq = 0
        self.ach_toasts_seen = []

        # GOG curated native recipes
        self.gog_acct = {"linked": False, "username": ""}
        self.gog_auth_state = {"state": "idle"}
        self.gog_auth_from_pmenu = False
        self.gog_from = "all"
        self.gog_games = []
        self.gog_loading = False
        self.gog_error = None
        self.gog_sel = 0
        self.gog_row = 0
        self.gog_preview = None
        self.gog_adding = False

        # Streaming Hub (PlayStation Remote Play + Xbox Cloud + GeForce NOW)
        self.streaming_tab = "playstation"
        self.streaming_from = "all"
        self.streaming_tabs_focused = False
        self.streaming_status_loading = False
        self.ps_consoles = []
        self.ps_discovered = []
        self.ps_discovering = False
        self.ps_sel = 0
        self.ps_action_idx = 0
        self.cloud_accts = {p: {"linked": False, "username": ""} for p in CLOUD_PROVIDERS}
        self.cloud_auth = {p: {"state": "idle"} for p in CLOUD_PROVIDERS}
        self.cloud_games = {p: [] for p in CLOUD_PROVIDERS}
        self.cloud_loaded = {p: False for p in CLOUD_PROVIDERS}
        self.cloud_loading = {p: False for p in CLOUD_PROVIDERS}
        self.cloud_error = {p: None for p in CLOUD_PROVIDERS}
        self.cloud_sel = {p: 0 for p in CLOUD_PROVIDERS}
        self.cloud_row = {p: 0 for p in CLOUD_PROVIDERS}
        self.cloud_preview = None
        self.cloud_pinning = False

        # ConsolePair (PS4/PS5 8-digit PIN pairing)
        self.consolepair = _empty_consolepair()

    def on_wave34_sup_down(self):
        self.gog_loading = False
        self.gog_adding = False
        if self.gog_auth_state.get("state") in ("starting", "pending"):
            self.gog_auth_state = {"state": "error", "detail": "Lost touch with the console."}
        self.streaming_status_loading = False
        self.ps_discovering = False
        self.cloud_pinning = False
        for p in CLOUD_PROVIDERS:
            self.cloud_loading[p] = False
            if self.cloud_auth[p].get("state") in ("starting", "pending"):
                self.cloud_auth[p] = {"state": "error", "detail": "Lost touch with the console."}
        if self.consolepair.get("pairing"):
            self.consolepair["pairing"] = False
            self.consolepair["error"] = "Lost touch with the console."

    def on_wave34_profile_changed(self):
        self.ra_acct = {"linked": False, "username": ""}
        self.ra_progress = {}
        self.ra_progress_requested_gid = None
        self.gog_acct = {"linked": False, "username": ""}
        self.gog_auth_state = {"state": "idle"}
        self.gog_games = []
        self.gog_loading = False
        self.gog_error = None
        self.cloud_accts = {p: {"linked": False, "username": ""} for p in CLOUD_PROVIDERS}
        self.cloud_auth = {p: {"state": "idle"} for p in CLOUD_PROVIDERS}
        self.cloud_games = {p: [] for p in CLOUD_PROVIDERS}
        self.cloud_loaded = {p: False for p in CLOUD_PROVIDERS}
        self.cloud_loading = {p: False for p in CLOUD_PROVIDERS}
        self.cloud_error = {p: None for p in CLOUD_PROVIDERS}
        self.refresh_ra_status()
        self.refresh_gog_status()
        self.refresh_streaming_status()

    # ── RetroAchievements ──
    def refresh_ra_status(self):
        if self.sup.up:
            self.sup.send(cmd="ra_status")

    def fetch_ra_game_progress(self, gid):
        if not isinstance(gid, str) or not gid or not self.sup.up:
            return
        if self.ra_progress_requested_gid == gid:
            return
        self.ra_progress_requested_gid = gid
        self.sup.send(cmd="ra_game_progress", id=gid)

    def ra_progress_for(self, gid):
        prog = self.ra_progress.get(gid) if isinstance(gid, str) else None
        if not isinstance(prog, dict):
            return {}
        total = _int_or_zero(prog.get("total_count"))
        if total <= 0:
            return {}
        unlocked = min(total, _int_or_zero(prog.get("unlocked_count")))
        unlocked_pts = _int_or_zero(prog.get("unlocked_points"))
        total_pts = _int_or_zero(prog.get("total_points"))
        return {
            "ra_game_id": prog.get("ra_game_id"),
            "unlocked_count": unlocked,
            "total_count": total,
            "unlocked_points": unlocked_pts,
            "total_points": total_pts,
            "fraction": round(unlocked / total, 4),
            "fact": f"{unlocked} / {total} ({unlocked_pts} pts)",
            "summary": f"Achievements: {unlocked} / {total} ({unlocked_pts} pts)",
            "achievements": list(prog.get("achievements") or []),
        }

    def enqueue_achievement_toast(self, item):
        self.ach_toasts_seen.append(dict(item))
        del self.ach_toasts_seen[:-ACH_SEEN_MAX]
        if self.ach_toast is None:
            self._show_achievement_toast(item)
        else:
            self.ach_toast_queue.append(dict(item))
            del self.ach_toast_queue[:-ACH_QUEUE_MAX]

    def _show_achievement_toast(self, item):
        self.ach_toast_seq += 1
        seq = self.ach_toast_seq
        self.ach_toast = {**item, "seq": seq, "visible": True}
        self.timer(ACHIEVEMENT_TOAST_S, lambda: self.dismiss_achievement_toast(seq))

    def dismiss_achievement_toast(self, seq=None):
        if seq is not None and (not self.ach_toast or self.ach_toast.get("seq") != seq):
            return
        self.ach_toast = None
        if self.ach_toast_queue:
            nxt = self.ach_toast_queue.pop(0)
            self._show_achievement_toast(nxt)

    def achievement_toast_view(self):
        if not isinstance(self.ach_toast, dict):
            return {}
        return dict(self.ach_toast)

    # ── GOG Curated Native Recipes (GogBrowse.qml) ──
    def refresh_gog_status(self):
        if self.sup.up:
            self.sup.send(cmd="gog_status")

    def open_gog_browse(self, back_to=None, start_auth=False):
        if back_to is not None:
            self.gog_from = back_to
        elif self.screen in ("home", "all", "add", "settings"):
            self.gog_from = self.screen
        self.gog_auth_from_pmenu = bool(start_auth and self.gog_from == "profile_menu")
        self.gog_sel = 0
        self.gog_row = 0
        self.set_screen("gog")
        self.refresh_gog_status()
        self.fetch_gog_library(force=False)
        if start_auth and not self.gog_acct.get("linked"):
            self.start_gog_auth()

    def cancel_gog_auth(self):
        if self.gog_auth_state.get("state") in ("starting", "pending"):
            self.sup.send(cmd="gog_auth_cancel")
        self.gog_auth_state = {"state": "idle"}

    def start_gog_auth(self):
        self.gog_auth_state = {"state": "starting"}
        if not self.sup.send(cmd="gog_auth_start"):
            self.gog_auth_state = {"state": "error", "detail": "The console isn't answering."}

    def close_gog_browse(self):
        self.cancel_gog_auth()
        from_pmenu = self.gog_from == "profile_menu"
        self.gog_auth_from_pmenu = False
        if from_pmenu:
            self.set_screen("home")
            self.open_pmenu()
            if self.pmenu:
                self.pmenu.update(section=1, inside=True, linkedRow=2)
        else:
            back = self.gog_from if self.gog_from in ("home", "all", "add", "settings") else "all"
            self.set_screen(back)

    def fetch_gog_library(self, force=False):
        self.gog_loading = True
        self.gog_error = None
        if not self.sup.send(cmd="gog_library", force=bool(force)):
            self.gog_loading = False
            self.gog_error = "The console isn't answering."

    def press_gog(self, action):
        auth_st = self.gog_auth_state.get("state")
        if action == "back":
            if auth_st in ("starting", "pending", "error"):
                self.cancel_gog_auth()
                if self.gog_auth_from_pmenu:
                    return self.close_gog_browse()
                return
            return self.close_gog_browse()
        if auth_st in ("starting", "pending"):
            return
        if auth_st == "error":
            if action == "confirm":
                return self.start_gog_auth()
            return
        if action == "x":
            return self.fetch_gog_library(force=True)
        if action == "y" and not self.gog_acct.get("linked"):
            return self.start_gog_auth()
        games = list(self.gog_games)
        if not games:
            if action == "confirm" and not self.gog_acct.get("linked"):
                self.start_gog_auth()
            return
        i = max(0, min(self.gog_sel, len(games) - 1))
        if action == "left":
            j = max(0, i - 1)
        elif action == "right":
            j = min(len(games) - 1, i + 1)
        elif action == "up":
            j = max(0, i - GOG_COLS)
        elif action == "down":
            j = min(len(games) - 1, i + GOG_COLS)
        elif action == "confirm":
            self.open_gog_game(games[i])
            return
        else:
            return
        self.gog_sel = j
        r = j // GOG_COLS
        if r < self.gog_row:
            self.gog_row = r
        elif r >= self.gog_row + 2:
            self.gog_row = r - 1

    def _tile_cover(self, g, fallback_key):
        cpath = g.get("cover_path") or g.get("cover_file")
        if isinstance(cpath, str) and cpath:
            return {
                "image": cpath if cpath.startswith("file://") else "file://" + cpath,
                "backdrop": "",
                "title": "#ffffff",
                "bg": "#161820",
            }
        key = g.get("id") or g.get("product_id") or g.get("game_id") or g.get("slug") or fallback_key
        return covers.cover(str(key))

    def gog_view(self):
        if self.screen != "gog":
            return {}
        games = list(self.gog_games)
        sel = max(0, min(self.gog_sel, len(games) - 1)) if games else 0
        installed_ids = {g["id"] for g in self.games if isinstance(g, dict) and g.get("state") == "installed"}
        tiles = []
        for g in games:
            if not isinstance(g, dict):
                continue
            gid = str(g.get("id") or "")
            candidate_ids = [
                cid for cid in (g.get("game_id"), g.get("bridge_target_id"), g.get("id"))
                if isinstance(cid, str) and cid
            ]
            inst = any(cid in installed_ids for cid in candidate_ids) or bool(g.get("installed"))
            rbadge = gog_recipe_badge(g)
            badge = "Installed" if inst else rbadge
            tone = "ok" if inst else ("accent" if g.get("recipe_kind") == "portmaster_bridge" else "muted")
            tiles.append({
                "id": gid,
                "game_id": _resolve_gog_game_id(g),
                "product_id": g.get("product_id"),
                "slug": str(g.get("slug") or ""),
                "name": self.safe_text(g.get("title") or g.get("name") or "Untitled", 120),
                "creator": self.safe_text(g.get("creator") or g.get("developer") or "", 80),
                "badge": self.safe_text(badge, 40),
                "recipe_kind": str(g.get("recipe_kind") or ""),
                "recipe_label": self.safe_text(rbadge, 40),
                "tone": tone,
                "installed": inst,
                "cover": self._tile_cover(g, "gog"),
            })
        a = self.gog_auth_state if isinstance(self.gog_auth_state, dict) else {}
        ast = str(a.get("state") or "idle")
        aurl = (
            a.get("verification_uri_complete")
            or a.get("verification_uri")
            or a.get("auth_url")
            or a.get("url")
            or ""
        )
        aurl = aurl if isinstance(aurl, str) else ""
        return {
            "linked": bool(self.gog_acct.get("linked")),
            "username": self.safe_text(self.gog_acct.get("username") or "", 80),
            "auth": {
                "state": ast,
                "url": aurl,
                "user_code": self.safe_text(a.get("user_code") or "", 40),
                "qr": itch_ui.safe_qr(aurl) if ast == "pending" and aurl else {"size": 0, "modules": []},
                "detail": self.safe_text(a.get("detail") or "", 240),
            },
            "loading": bool(self.gog_loading),
            "error": self.safe_text(self.gog_error or "", 300),
            "focus": sel,
            "row": self.gog_row,
            "cols": GOG_COLS,
            "games": tiles,
        }

    def open_gog_game(self, summary):
        if not isinstance(summary, dict):
            return
        raw_id = summary.get("id")
        is_bridge = summary.get("recipe_kind") == "portmaster_bridge"
        target_gid = None
        existing = None
        for key in ("game_id", "bridge_target_id", "id"):
            cand = summary.get(key)
            if isinstance(cand, str) and cand:
                rec = self.game_rec(cand)
                if rec is not None:
                    # Keep unbridged PortMaster shells waiting on GOG data in preview
                    # so the player can trigger "Bridge to PortMaster".
                    if is_bridge and cand != raw_id and rec.get("state") == "needs_data":
                        continue
                    target_gid = cand
                    existing = rec
                    break
        if existing is not None and target_gid:
            self.gog_preview = None
            self.gog_adding = False
            self.page_from = "gog"
            self.open_game(target_gid)
            return
        pid = summary.get("product_id")
        page_id = raw_id if isinstance(raw_id, str) and raw_id else f"gog:{pid or summary.get('slug') or ''}"
        recipe_kind = str(summary.get("recipe_kind") or "")
        self.page_from = "gog"
        self.page = page_id
        self.itch_preview = None
        self.itch_preview_loading = False
        self.catalog_preview = None
        self.catalog_preview_loading = False
        self.cloud_preview = None
        self.gog_preview = dict(summary)
        self.gog_adding = False
        self.ra_progress_requested_gid = None
        self.page_rec = {
            "id": page_id,
            "name": summary.get("title") or summary.get("name") or "Untitled game",
            "creator": summary.get("creator") or summary.get("developer"),
            "description": summary.get("description") or summary.get("summary"),
            "url": summary.get("page_url"),
            "state": "gog_preview",
            "size": summary.get("size"),
            "cover_file": summary.get("cover_path") or summary.get("cover_file"),
            "runtime": summary.get("runtime"),
            "adapter": summary.get("adapter"),
            "runtime_label": gog_recipe_badge(summary),
            "recipe_kind": recipe_kind,
            "target_port_slug": summary.get("target_port_slug"),
            "source": {
                "kind": "gog",
                "product_id": pid,
                "slug": summary.get("slug"),
                "recipe_kind": recipe_kind,
                "target_port_slug": summary.get("target_port_slug"),
                "page_url": summary.get("page_url"),
            },
        }
        self.page_sel = None
        self.page_idx = 0
        self.set_screen("game")

    def start_gog_add(self):
        p = self.gog_preview
        if not isinstance(p, dict):
            return
        self.gog_adding = True
        if not self.sup.send(cmd="gog_add", product_id=p.get("product_id"), game=dict(p)):
            self.gog_adding = False
            self.say("The console isn't answering. Try again in a moment.")

    # ── Streaming Hub (StreamingBrowse.qml) ──
    def refresh_streaming_status(self):
        if self.sup.up:
            self.streaming_status_loading = True
            if not self.sup.send(cmd="streaming_status"):
                self.streaming_status_loading = False

    def open_streaming_browse(self, back_to=None, tab=None):
        if back_to is not None:
            self.streaming_from = back_to
        elif self.screen in ("home", "all", "add", "settings"):
            self.streaming_from = self.screen
        if tab in STREAMING_TAB_IDS:
            self.streaming_tab = tab
        self.streaming_tabs_focused = False
        self.ps_sel = 0
        self.ps_action_idx = 0
        self.set_screen("streaming")
        self.refresh_streaming_status()
        if self.streaming_tab in CLOUD_PROVIDERS:
            self.fetch_cloud_catalog(self.streaming_tab, force=False)

    def cancel_cloud_auth(self, provider):
        if provider not in CLOUD_PROVIDERS:
            return
        if self.cloud_auth[provider].get("state") in ("starting", "pending"):
            self.sup.send(cmd="cloud_auth_cancel", provider=provider)
        self.cloud_auth[provider] = {"state": "idle"}

    def cancel_all_cloud_auth(self):
        for p in CLOUD_PROVIDERS:
            self.cancel_cloud_auth(p)

    def start_cloud_auth(self, provider):
        if provider not in CLOUD_PROVIDERS:
            return
        self.cloud_auth[provider] = {"state": "starting"}
        if not self.sup.send(cmd="cloud_auth_start", provider=provider):
            self.cloud_auth[provider] = {"state": "error", "detail": "The console isn't answering."}

    def close_streaming_browse(self):
        self.cancel_all_cloud_auth()
        self.streaming_tabs_focused = False
        back = self.streaming_from if self.streaming_from in ("home", "all", "add", "settings") else "all"
        self.set_screen(back)

    def switch_streaming_tab(self, step_or_id):
        if isinstance(step_or_id, str) and step_or_id in STREAMING_TAB_IDS:
            nxt = step_or_id
        else:
            idx = STREAMING_TAB_IDS.index(self.streaming_tab) if self.streaming_tab in STREAMING_TAB_IDS else 0
            nxt = STREAMING_TAB_IDS[(idx + int(step_or_id)) % len(STREAMING_TAB_IDS)]
        if nxt != self.streaming_tab:
            self.cancel_all_cloud_auth()
            self.streaming_tab = nxt
        if nxt in CLOUD_PROVIDERS:
            self.fetch_cloud_catalog(nxt, force=False)

    def fetch_cloud_catalog(self, provider, force=False):
        if provider not in CLOUD_PROVIDERS:
            return
        if not force and self.cloud_loaded.get(provider):
            return
        self.cloud_loading[provider] = True
        self.cloud_error[provider] = None
        if not self.sup.send(cmd="cloud_catalog", provider=provider, force=bool(force)):
            self.cloud_loading[provider] = False
            self.cloud_error[provider] = "The console isn't answering."

    def start_chiaki_discover(self):
        self.ps_discovering = True
        if not self.sup.send(cmd="chiaki_discover"):
            self.ps_discovering = False
            self.say("The console isn't answering. Try again in a moment.")

    def _ps_rows(self):
        """Ordered selectable rows on the PlayStation tab."""
        rows = []
        paired_ips = set()
        for h in self.ps_consoles:
            if not isinstance(h, dict):
                continue
            hid = str(h.get("host_id") or "")
            hip = str(h.get("host_ip") or "")
            if hip:
                paired_ips.add(hip)
            htype = str(h.get("host_type") or "ps5").lower()
            rows.append({
                "kind": "console",
                "host_id": hid,
                "host_name": self.safe_text(h.get("host_name") or (f"PlayStation {htype[-1]}" if htype in ("ps4", "ps5") else "PlayStation"), 80),
                "host_type": htype,
                "host_ip": self.safe_text(hip, 64),
                "mac": self.safe_text(h.get("mac") or "", 32),
                "actions": [label for _, label in PS_CONSOLE_ACTIONS],
            })
        for d in self.ps_discovered:
            if not isinstance(d, dict):
                continue
            hip = str(d.get("host_ip") or "")
            if hip and hip in paired_ips:
                continue
            htype = str(d.get("host_type") or "ps5").lower()
            rows.append({
                "kind": "discovered",
                "host_name": self.safe_text(d.get("host_name") or f"Discovered {htype.upper()}", 80),
                "host_type": htype,
                "host_ip": self.safe_text(hip, 64),
                "mac": self.safe_text(d.get("mac") or "", 32),
                "raw": dict(d),
            })
        rows.append({"kind": "discover", "label": "Discover on LAN"})
        rows.append({"kind": "pair", "label": "Pair PlayStation"})
        return rows

    def press_streaming(self, action):
        tab = self.streaming_tab
        if tab in CLOUD_PROVIDERS:
            ast = self.cloud_auth[tab].get("state")
            if action == "back" and ast in ("starting", "pending", "error"):
                return self.cancel_cloud_auth(tab)
            if ast in ("starting", "pending"):
                return
            if ast == "error":
                if action == "confirm":
                    return self.start_cloud_auth(tab)
                return

        if action == "back":
            return self.close_streaming_browse()
        if action in ("lb", "prev_tab"):
            return self.switch_streaming_tab(-1)
        if action in ("rb", "next_tab"):
            return self.switch_streaming_tab(1)

        if self.streaming_tabs_focused:
            if action == "left":
                return self.switch_streaming_tab(-1)
            if action == "right":
                return self.switch_streaming_tab(1)
            if action in ("down", "confirm"):
                self.streaming_tabs_focused = False
            return

        if tab == "playstation":
            return self._press_streaming_ps(action)
        return self._press_streaming_cloud(tab, action)

    def _press_streaming_ps(self, action):
        if action == "x":
            return self.start_chiaki_discover()
        rows = self._ps_rows()
        if not rows:
            if action == "up":
                self.streaming_tabs_focused = True
            return
        i = max(0, min(self.ps_sel, len(rows) - 1))
        cur = rows[i]
        if action == "up":
            if i == 0:
                self.streaming_tabs_focused = True
                return
            self.ps_sel = i - 1
            self.ps_action_idx = 0
        elif action == "down":
            self.ps_sel = min(len(rows) - 1, i + 1)
            self.ps_action_idx = 0
        elif action == "left" and cur["kind"] == "console":
            self.ps_action_idx = max(0, self.ps_action_idx - 1)
        elif action == "right" and cur["kind"] == "console":
            self.ps_action_idx = min(len(PS_CONSOLE_ACTIONS) - 1, self.ps_action_idx + 1)
        elif action == "confirm":
            if cur["kind"] == "discover":
                self.start_chiaki_discover()
            elif cur["kind"] == "pair":
                self.open_console_pair()
            elif cur["kind"] == "discovered":
                self.open_console_pair(cur.get("raw") or cur)
            elif cur["kind"] == "console":
                act_id = PS_CONSOLE_ACTIONS[max(0, min(self.ps_action_idx, len(PS_CONSOLE_ACTIONS) - 1))][0]
                hid = cur["host_id"]
                if act_id == "pin":
                    if not self.sup.send(cmd="chiaki_pin", host_id=hid, preset="1080p60"):
                        self.say("The console isn't answering. Try again in a moment.")
                elif act_id == "wake":
                    if not self.sup.send(cmd="chiaki_wake", host_id=hid):
                        self.say("The console isn't answering. Try again in a moment.")
                elif act_id == "unpair":
                    if not self.sup.send(cmd="chiaki_unpair", host_id=hid):
                        self.say("The console isn't answering. Try again in a moment.")

    def _press_streaming_cloud(self, provider, action):
        if action == "x":
            return self.fetch_cloud_catalog(provider, force=True)
        linked = bool((self.cloud_accts.get(provider) or {}).get("linked"))
        if action == "y" and not linked:
            return self.start_cloud_auth(provider)
        games = list(self.cloud_games.get(provider) or [])
        if not games:
            if action == "up":
                self.streaming_tabs_focused = True
            elif action == "confirm" and not linked:
                self.start_cloud_auth(provider)
            return
        i = max(0, min(self.cloud_sel.get(provider, 0), len(games) - 1))
        if action == "left":
            j = max(0, i - 1)
        elif action == "right":
            j = min(len(games) - 1, i + 1)
        elif action == "up":
            if i < CLOUD_COLS:
                self.streaming_tabs_focused = True
                return
            j = i - CLOUD_COLS
        elif action == "down":
            j = min(len(games) - 1, i + CLOUD_COLS)
        elif action == "confirm":
            self.open_cloud_game(provider, games[i])
            return
        else:
            return
        self.cloud_sel[provider] = j
        r = j // CLOUD_COLS
        cur_row = self.cloud_row.get(provider, 0)
        if r < cur_row:
            self.cloud_row[provider] = r
        elif r >= cur_row + 2:
            self.cloud_row[provider] = r - 1

    def streaming_view(self):
        if self.screen != "streaming":
            return {}
        tab = self.streaming_tab if self.streaming_tab in STREAMING_TAB_IDS else STREAMING_TAB_IDS[0]
        ps_rows = self._ps_rows()
        ps_sel = max(0, min(self.ps_sel, len(ps_rows) - 1)) if ps_rows else 0
        ps_rows_view = []
        for idx, r in enumerate(ps_rows):
            row = {k: v for k, v in r.items() if k != "raw"}
            row["focused"] = (tab == "playstation" and not self.streaming_tabs_focused and idx == ps_sel)
            if r["kind"] == "console":
                row["action_focus"] = max(0, min(self.ps_action_idx, len(PS_CONSOLE_ACTIONS) - 1))
            ps_rows_view.append(row)

        cloud_tiles = []
        cloud_linked = False
        cloud_user = ""
        cloud_loading = False
        cloud_err = ""
        cloud_focus = 0
        cloud_row = 0
        cloud_auth_view = {"state": "idle", "url": "", "user_code": "", "qr": {"size": 0, "modules": []}, "detail": ""}

        if tab in CLOUD_PROVIDERS:
            acct = self.cloud_accts.get(tab) or {}
            cloud_linked = bool(acct.get("linked"))
            cloud_user = self.safe_text(acct.get("username") or "", 80)
            cloud_loading = bool(self.cloud_loading.get(tab))
            cloud_err = self.safe_text(self.cloud_error.get(tab) or "", 300)
            games = list(self.cloud_games.get(tab) or [])
            cloud_focus = max(0, min(self.cloud_sel.get(tab, 0), len(games) - 1)) if games else 0
            cloud_row = self.cloud_row.get(tab, 0)
            installed_ids = {g["id"] for g in self.games if isinstance(g, dict) and g.get("state") == "installed"}
            adapter = "cloud-xcloud" if tab == "xcloud" else "cloud-gfn"
            default_badge = itch_ui.RUNTIME_LABELS.get(adapter, "Cloud")
            for g in games:
                if not isinstance(g, dict):
                    continue
                gid = str(g.get("id") or "")
                inst = (bool(gid) and gid in installed_ids) or bool(g.get("installed"))
                badge = "Pinned" if inst else (itch_ui.runtime_badge(g) or default_badge)
                cloud_tiles.append({
                    "id": gid,
                    "provider": tab,
                    "game_id": str(g.get("game_id") or ""),
                    "name": self.safe_text(g.get("title") or g.get("name") or "Untitled", 120),
                    "creator": self.safe_text(g.get("creator") or g.get("publisher") or "", 80),
                    "badge": self.safe_text(badge, 40),
                    "tone": "ok" if inst else "sky",
                    "installed": inst,
                    "cover": self._tile_cover(g, f"{tab}:{g.get('game_id') or ''}"),
                })
            ca = self.cloud_auth.get(tab) or {}
            cst = str(ca.get("state") or "idle")
            curl = (
                ca.get("verification_uri_complete")
                or ca.get("qr_url")
                or ca.get("verification_uri")
                or ca.get("url")
                or ""
            )
            curl = curl if isinstance(curl, str) else ""
            cloud_auth_view = {
                "state": cst,
                "url": curl,
                "user_code": self.safe_text(ca.get("user_code") or "", 40),
                "qr": itch_ui.safe_qr(curl) if cst == "pending" and curl else {"size": 0, "modules": []},
                "detail": self.safe_text(ca.get("detail") or "", 240),
            }

        return {
            "tab": tab,
            "tabs": [{"id": tid, "label": label} for tid, label in STREAMING_TABS],
            "tabs_focused": bool(self.streaming_tabs_focused),
            "ps_discovering": bool(self.ps_discovering),
            "ps_rows": ps_rows_view,
            "ps_focus": ps_sel,
            "ps_action_focus": max(0, min(self.ps_action_idx, len(PS_CONSOLE_ACTIONS) - 1)),
            "linked": cloud_linked,
            "username": cloud_user,
            "provider_name": CLOUD_PROVIDER_NAMES.get(tab, ""),
            "loading": cloud_loading if tab in CLOUD_PROVIDERS else bool(self.streaming_status_loading),
            "error": cloud_err,
            "auth": cloud_auth_view,
            "focus": cloud_focus,
            "row": cloud_row,
            "cols": CLOUD_COLS,
            "games": cloud_tiles,
        }

    def open_cloud_game(self, provider, summary):
        if provider not in CLOUD_PROVIDERS or not isinstance(summary, dict):
            return
        gid = summary.get("id")
        existing = self.game_rec(gid) if isinstance(gid, str) and gid else None
        if existing is not None:
            self.cloud_preview = None
            self.cloud_pinning = False
            self.page_from = "streaming"
            self.open_game(gid)
            return
        cgid = str(summary.get("game_id") or "")
        page_id = gid if isinstance(gid, str) and gid else f"cloud:{provider}:{cgid}"
        adapter = "cloud-xcloud" if provider == "xcloud" else "cloud-gfn"
        self.page_from = "streaming"
        self.page = page_id
        self.itch_preview = None
        self.itch_preview_loading = False
        self.catalog_preview = None
        self.catalog_preview_loading = False
        self.gog_preview = None
        self.cloud_preview = {**summary, "provider": provider}
        self.cloud_pinning = False
        self.ra_progress_requested_gid = None
        self.page_rec = {
            "id": page_id,
            "name": summary.get("title") or summary.get("name") or "Untitled game",
            "creator": summary.get("creator") or summary.get("publisher"),
            "description": summary.get("description"),
            "url": summary.get("launch_url") or summary.get("page_url"),
            "state": "cloud_preview",
            "cover_file": summary.get("cover_path") or summary.get("cover_file"),
            "runtime": "couchmix-cloud",
            "adapter": summary.get("adapter") or adapter,
            "source": {
                "kind": "cloud",
                "provider": provider,
                "game_id": cgid,
                "title": summary.get("title") or summary.get("name"),
                "launch_url": summary.get("launch_url"),
                "stream_only": True,
            },
        }
        self.page_sel = None
        self.page_idx = 0
        self.set_screen("game")

    def start_cloud_pin(self):
        p = self.cloud_preview
        if not isinstance(p, dict):
            return
        provider = p.get("provider") if p.get("provider") in CLOUD_PROVIDERS else self.streaming_tab
        if provider not in CLOUD_PROVIDERS:
            return
        self.cloud_pinning = True
        if not self.sup.send(
            cmd="cloud_pin",
            provider=provider,
            game_id=p.get("game_id"),
            game=dict(p),
            preset="1080p60",
        ):
            self.cloud_pinning = False
            self.say("The console isn't answering. Try again in a moment.")

    # ── ConsolePair (PlayStation 4/5 Pairing, ConsolePair.qml) ──
    def open_console_pair(self, host=None):
        cp = _empty_consolepair()
        src = host if isinstance(host, dict) else (self.ps_discovered[0] if self.ps_discovered else None)
        if isinstance(src, dict):
            cp["host_ip"] = str(src.get("host_ip") or "")
            ht = str(src.get("host_type") or "ps5").lower()
            cp["host_type"] = ht if ht in ("ps4", "ps5") else "ps5"
            cp["host_name"] = str(src.get("host_name") or "")
            cp["mac"] = str(src.get("mac") or "")
            if src.get("psn_account_id"):
                cp["psn_account_id"] = str(src.get("psn_account_id") or "").strip()[:_PSN_ID_MAX_LEN]
        self.consolepair = cp
        self.set_screen("consolepair")
        if not self.ps_discovered and self.sup.up:
            self.start_chiaki_discover()

    def close_console_pair(self):
        self.consolepair["pairing"] = False
        self.streaming_tab = "playstation"
        self.ps_sel = 0
        self.ps_action_idx = 0
        self.set_screen("streaming")

    def set_console_pair_fields(self, host_ip=None, host_type=None, psn_account_id=None,
                                host_name=None, mac=None, pin=None, edit_field=None):
        cp = self.consolepair
        if host_ip is not None:
            cp["host_ip"] = str(host_ip).strip()
        if host_type in ("ps4", "ps5"):
            cp["host_type"] = host_type
        if psn_account_id is not None:
            cp["psn_account_id"] = str(psn_account_id).strip()[:_PSN_ID_MAX_LEN]
        if host_name is not None:
            cp["host_name"] = str(host_name).strip()
        if mac is not None:
            cp["mac"] = str(mac).strip()
        if pin is not None:
            digits = "".join(ch for ch in str(pin) if ch.isdigit())[:8]
            cp["pin"] = digits
        if edit_field in ("pin", "psn_account_id"):
            cp["edit_field"] = edit_field
            if edit_field == "psn_account_id":
                cp["row"] = -1
            elif cp.get("row", 0) < 0:
                cp["row"] = 0
        cp["error"] = ""

    def type_consolepair(self, text):
        """Type or paste characters into the active ConsolePair field (PIN or PSN Account ID)."""
        cp = self.consolepair
        if cp.get("pairing") or not isinstance(text, str) or not text:
            return False
        changed = False
        field = cp.get("edit_field") if cp.get("edit_field") in ("pin", "psn_account_id") else "pin"
        if field == "psn_account_id":
            cur = cp.get("psn_account_id") or ""
            for ch in text:
                if ch in ("\b", "\x7f"):
                    if cur:
                        cur = cur[:-1]
                        changed = True
                elif ch in _PSN_ID_ALLOWED and len(cur) < _PSN_ID_MAX_LEN:
                    cur += ch
                    changed = True
            cp["psn_account_id"] = cur
        else:
            cur = cp.get("pin") or ""
            for ch in text:
                if ch in ("\b", "\x7f"):
                    if cur:
                        cur = cur[:-1]
                        changed = True
                elif ch.isascii() and ch.isdigit() and len(cur) < 8:
                    cur += ch
                    changed = True
            cp["pin"] = cur
            if changed and len(cur) == 8:
                cp["row"] = 4
        if changed:
            cp["error"] = ""
        return changed

    def backspace_consolepair(self):
        """Delete one character from the active ConsolePair field."""
        cp = self.consolepair
        if cp.get("pairing"):
            return False
        field = cp.get("edit_field") if cp.get("edit_field") in ("pin", "psn_account_id") else "pin"
        if field == "psn_account_id":
            cur = cp.get("psn_account_id") or ""
            cp["error"] = ""
            if cur:
                cp["psn_account_id"] = cur[:-1]
                return True
            return False
        cur = cp.get("pin") or ""
        cp["error"] = ""
        if cur:
            cp["pin"] = cur[:-1]
            return True
        return False

    def _select_discovered_host(self, step):
        if not self.ps_discovered:
            return
        cp = self.consolepair
        idx = (cp.get("disc_idx", 0) + step) % len(self.ps_discovered)
        cp["disc_idx"] = idx
        h = self.ps_discovered[idx]
        if isinstance(h, dict):
            cp["host_ip"] = str(h.get("host_ip") or "")
            ht = str(h.get("host_type") or "ps5").lower()
            cp["host_type"] = ht if ht in ("ps4", "ps5") else "ps5"
            cp["host_name"] = str(h.get("host_name") or "")
            cp["mac"] = str(h.get("mac") or "")
            cp["error"] = ""

    def press_consolepair(self, action):
        cp = self.consolepair
        if action == "back":
            return self.close_console_pair()
        if cp.get("pairing"):
            return
        if action in ("x", "delete", "backspace"):
            self.backspace_consolepair()
            return
        if action == "y":
            if cp.get("edit_field") == "psn_account_id":
                cp["edit_field"] = "pin"
                cp["row"] = 4 if len(cp.get("pin") or "") == 8 else 0
            else:
                cp["edit_field"] = "psn_account_id"
                cp["row"] = -1
            cp["error"] = ""
            return
        if action in ("lb", "rb"):
            self._select_discovered_host(-1 if action == "lb" else 1)
            return
        if action == "start":
            return self.submit_console_pair()
        field = cp.get("edit_field") if cp.get("edit_field") in ("pin", "psn_account_id") else "pin"
        if field == "psn_account_id":
            if action == "down":
                cp["edit_field"] = "pin"
                cp["row"] = 0
            elif action == "confirm":
                if (cp.get("psn_account_id") or "").strip():
                    cp["edit_field"] = "pin"
                    cp["row"] = 4 if len(cp.get("pin") or "") == 8 else 0
                    cp["error"] = ""
                else:
                    cp["error"] = "Enter your Base64 PSN Account ID before pairing."
            return
        r, c = max(0, cp.get("row", 0)), cp.get("col", 0)
        if action == "up":
            if r == 0:
                cp["edit_field"] = "psn_account_id"
                cp["row"] = -1
            else:
                cp["row"] = max(0, r - 1)
        elif action == "down":
            cp["row"] = min(4, r + 1)
        elif action == "left" and r < 4:
            cp["col"] = max(0, c - 1)
        elif action == "right" and r < 4:
            cp["col"] = min(2, c + 1)
        elif action == "confirm":
            if r == 4:
                return self.submit_console_pair()
            key = PIN_KEYPAD[r][c]
            cp["error"] = ""
            if key == "clear":
                cp["pin"] = ""
            elif key == "back":
                cp["pin"] = cp["pin"][:-1]
            elif len(cp["pin"]) < 8:
                cp["pin"] += key
                if len(cp["pin"]) == 8:
                    cp["row"] = 4

    def submit_console_pair(self):
        cp = self.consolepair
        pin = cp.get("pin") or ""
        if len(pin) != 8 or not pin.isdigit():
            cp["error"] = "Enter the 8-digit PIN shown on your PlayStation."
            return
        host_ip = (cp.get("host_ip") or "").strip()
        if not host_ip:
            cp["error"] = "No PlayStation IP selected. Run Discover on LAN first."
            return
        psn_account_id = (cp.get("psn_account_id") or "").strip()
        if not psn_account_id:
            cp["edit_field"] = "psn_account_id"
            cp["row"] = -1
            cp["error"] = "Enter your Base64 PSN Account ID before pairing."
            return
        if len(psn_account_id) > _PSN_ID_MAX_LEN or not all(ch in _PSN_ID_ALLOWED for ch in psn_account_id):
            cp["edit_field"] = "psn_account_id"
            cp["row"] = -1
            cp["error"] = "Invalid PSN Account ID format. Use your Base64 PSN Account ID."
            return
        host_type = cp.get("host_type") if cp.get("host_type") in ("ps4", "ps5") else "ps5"
        host_name = (cp.get("host_name") or "").strip() or (f"PlayStation {host_type[-1]}")
        cp["pairing"] = True
        cp["error"] = ""
        if not self.sup.send(
            cmd="chiaki_pair",
            host_ip=host_ip,
            host_type=host_type,
            pin=pin,
            psn_account_id=psn_account_id,
            host_name=host_name,
            mac=cp.get("mac") or "",
        ):
            cp["pairing"] = False
            cp["error"] = "The console isn't answering."

    def consolepair_view(self):
        if self.screen != "consolepair":
            return {}
        cp = self.consolepair
        pin = cp.get("pin") or ""
        psn_id = (cp.get("psn_account_id") or "").strip()
        edit_field = cp.get("edit_field") if cp.get("edit_field") in ("pin", "psn_account_id") else "pin"
        keypad = []
        for r, row in enumerate(PIN_KEYPAD):
            for c, key in enumerate(row):
                keypad.append({
                    "row": r,
                    "col": c,
                    "key": key,
                    "label": PIN_KEY_LABELS.get(key, key),
                    "focused": edit_field == "pin" and cp.get("row") == r and cp.get("col") == c,
                })
        discovered = [
            {
                "host_name": self.safe_text(d.get("host_name") or "PlayStation", 80),
                "host_ip": self.safe_text(d.get("host_ip") or "", 64),
                "host_type": str(d.get("host_type") or "ps5").lower(),
                "selected": str(d.get("host_ip") or "") == cp.get("host_ip"),
            }
            for d in self.ps_discovered if isinstance(d, dict)
        ]
        pin_formatted = " ".join([pin[i] if i < len(pin) else "•" for i in range(8)])
        pin_ready = len(pin) == 8 and bool(cp.get("host_ip"))
        psn_ready = bool(psn_id)
        return {
            "host_ip": self.safe_text(cp.get("host_ip") or "", 64),
            "host_type": cp.get("host_type") if cp.get("host_type") in ("ps4", "ps5") else "ps5",
            "host_name": self.safe_text(cp.get("host_name") or "", 80),
            "mac": self.safe_text(cp.get("mac") or "", 32),
            "psn_account_id": self.safe_text(psn_id, _PSN_ID_MAX_LEN),
            "psn_hint": PSN_ACCOUNT_ID_HINT,
            "psn_focused": edit_field == "psn_account_id",
            "psn_ready": psn_ready,
            "edit_field": edit_field,
            "pin": pin,
            "pin_display": pin_formatted,
            "pin_ready": pin_ready,
            "pair_ready": pin_ready and psn_ready,
            "keypad": keypad,
            "pair_focused": edit_field == "pin" and cp.get("row") == 4,
            "pairing": bool(cp.get("pairing")),
            "discovering": bool(self.ps_discovering),
            "discovered": discovered,
            "error": self.safe_text(cp.get("error") or "", 300),
        }

    # ── Supervisor reply / event handler ──
    def on_wave34_sup(self, msg):
        ev, rt = msg.get("event"), msg.get("reply_to")
        cur_prof = (self.current() or {}).get("id") or self.profile

        # ── RetroAchievements ──
        if ev == "achievement_unlocked":
            ev_prof = msg.get("profile")
            if ev_prof and cur_prof and ev_prof != cur_prof:
                return True
            ach = msg.get("achievement") if isinstance(msg.get("achievement"), dict) else {}
            item = {
                "id": _int_or_zero(ach.get("id")),
                "game_id": str(msg.get("game_id") or ""),
                "title": self.safe_text(ach.get("title") or "Achievement unlocked", 120),
                "description": self.safe_text(ach.get("description") or "", 200),
                "points": _int_or_zero(ach.get("points")),
                "badge_url": str(ach.get("badge_url") or "") if isinstance(ach.get("badge_url"), str) else "",
                "hardcore": bool(ach.get("hardcore")),
            }
            self.enqueue_achievement_toast(item)
            if item["game_id"] and self.screen == "game" and self.page == item["game_id"]:
                self.ra_progress_requested_gid = None
                self.fetch_ra_game_progress(item["game_id"])
            return True

        if rt == "ra_status":
            if msg.get("ok"):
                reply_prof = msg.get("profile")
                if reply_prof and cur_prof and reply_prof != cur_prof:
                    return True
                self.ra_acct = {
                    "linked": bool(msg.get("linked")),
                    "username": self.safe_text(msg.get("username") or "", 80),
                }
            return True

        if rt == "ra_login":
            if msg.get("ok"):
                self.ra_acct = {
                    "linked": bool(msg.get("linked", True)),
                    "username": self.safe_text(msg.get("username") or "", 80),
                }
                who = self.ra_acct["username"] or "RetroAchievements"
                self.say(f"Linked RetroAchievements ({who}).")
            else:
                self.say(self.safe_text(msg.get("detail") or msg.get("error") or "RetroAchievements sign-in failed.", 200))
            return True

        if rt == "ra_sign_out":
            if msg.get("ok"):
                self.ra_acct = {"linked": False, "username": ""}
                self.ra_progress = {}
                self.say("Signed out of RetroAchievements.")
            return True

        if rt == "ra_game_progress":
            if msg.get("ok"):
                gid = msg.get("id")
                if isinstance(gid, str) and gid:
                    raw_achs = msg.get("achievements") if isinstance(msg.get("achievements"), list) else []
                    achs = [
                        {
                            "id": _int_or_zero(a.get("id")),
                            "title": self.safe_text(a.get("title") or "", 100),
                            "description": self.safe_text(a.get("description") or "", 200),
                            "points": _int_or_zero(a.get("points")),
                            "unlocked": bool(a.get("unlocked")),
                        }
                        for a in raw_achs[:100] if isinstance(a, dict)
                    ]
                    self.ra_progress[gid] = {
                        "ra_game_id": msg.get("ra_game_id"),
                        "unlocked_count": _int_or_zero(msg.get("unlocked_count")),
                        "total_count": _int_or_zero(msg.get("total_count")),
                        "unlocked_points": _int_or_zero(msg.get("unlocked_points")),
                        "total_points": _int_or_zero(msg.get("total_points")),
                        "achievements": achs,
                    }
            return True

        # ── GOG Curated Native Recipes ──
        if ev == "gog_auth":
            ev_prof = msg.get("profile")
            if ev_prof and cur_prof and ev_prof != cur_prof:
                return True
            st = msg.get("state")
            if st in ("authorized", "linked"):
                raw_u = msg.get("user")
                user = msg.get("username") or (raw_u.get("username") if isinstance(raw_u, dict) else "") or ""
                self.gog_acct = {"linked": True, "username": self.safe_text(user, 80)}
                self.gog_auth_state = {"state": "idle"}
                self.say(f"Linked GOG.com account ({self.gog_acct['username'] or 'GOG.com'}).")
                if self.gog_auth_from_pmenu:
                    self.close_gog_browse()
                elif self.screen == "gog":
                    self.fetch_gog_library(force=True)
            elif st == "signed_out":
                self.gog_acct = {"linked": False, "username": ""}
                self.gog_games = []
                self.gog_auth_state = dict(msg)
            elif st == "pending":
                merged = _merge_auth_pending(self.gog_auth_state, msg)
                merged["state"] = "pending"
                self.gog_auth_state = merged
            else:
                self.gog_auth_state = dict(msg)
            return True

        if rt == "gog_status":
            if msg.get("ok"):
                reply_prof = msg.get("profile")
                if reply_prof and cur_prof and reply_prof != cur_prof:
                    return True
                self.gog_acct = {
                    "linked": bool(msg.get("linked")),
                    "username": self.safe_text(msg.get("username") or "", 80),
                }
            return True

        if rt == "gog_auth_start":
            if self.screen != "gog":
                if msg.get("ok") and (
                    isinstance(msg.get("auth"), dict)
                    or msg.get("verification_uri_complete")
                    or msg.get("verification_uri")
                    or msg.get("auth_url")
                    or msg.get("url")
                ):
                    self.sup.send(cmd="gog_auth_cancel")
                return True
            if msg.get("ok"):
                if isinstance(msg.get("auth"), dict):
                    auth_obj = msg["auth"]
                    if auth_obj.get("state") in (None, "", "starting", "pending"):
                        self.gog_auth_state = _merge_auth_pending(self.gog_auth_state, auth_obj)
                    else:
                        self.gog_auth_state = dict(auth_obj)
                elif (
                    msg.get("verification_uri_complete")
                    or msg.get("verification_uri")
                    or msg.get("auth_url")
                    or msg.get("url")
                ):
                    resolved_url = (
                        msg.get("verification_uri_complete")
                        or msg.get("verification_uri")
                        or msg.get("auth_url")
                        or msg.get("url")
                        or ""
                    )
                    self.gog_auth_state = _merge_auth_pending(
                        self.gog_auth_state,
                        {
                            "state": "pending",
                            "verification_uri_complete": msg.get("verification_uri_complete") or "",
                            "verification_uri": msg.get("verification_uri") or "",
                            "auth_url": msg.get("auth_url") or "",
                            "url": resolved_url,
                            "user_code": msg.get("user_code") or "",
                        },
                    )
                elif msg.get("linked") or msg.get("state") in ("authorized", "linked"):
                    self.gog_acct = {"linked": True, "username": self.safe_text(msg.get("username") or "", 80)}
                    self.gog_auth_state = {"state": "idle"}
                    if self.gog_auth_from_pmenu:
                        self.close_gog_browse()
                    else:
                        self.fetch_gog_library(force=True)
            else:
                self.gog_auth_state = {
                    "state": "error",
                    "detail": msg.get("detail") or msg.get("error") or "GOG.com sign-in failed.",
                }
            return True

        if rt == "gog_auth_cancel":
            self.gog_auth_state = {"state": "idle"}
            return True

        if rt == "gog_sign_out":
            if msg.get("ok"):
                self.gog_acct = {"linked": False, "username": ""}
                self.gog_games = []
                self.say("Signed out of GOG.com. Installed games stay playable offline.")
            return True

        if rt == "gog_library":
            reply_prof = msg.get("profile")
            if reply_prof and cur_prof and reply_prof != cur_prof:
                return True
            self.gog_loading = False
            if msg.get("ok"):
                if "linked" in msg:
                    self.gog_acct["linked"] = bool(msg.get("linked"))
                self.gog_games = [g for g in (msg.get("games") or []) if isinstance(g, dict)]
                self.gog_error = None
            else:
                self.gog_error = msg.get("detail") or msg.get("error") or "Couldn't load your GOG.com library."
            return True

        if rt == "gog_add":
            self.gog_adding = False
            if msg.get("ok"):
                gid = msg.get("id")
                self.gog_preview = None
                if isinstance(gid, str) and gid:
                    self.page = gid
                    self.refresh_library()
                    if self.page_rec and self.page_rec.get("state") == "gog_preview":
                        self.page_rec["id"] = gid
                        if msg.get("started"):
                            self.page_rec["state"] = "downloading"
                    self.send_game_cmd("game", gid)
                if msg.get("bridged_portmaster"):
                    self.say("Bridged GOG.com game to PortMaster.")
            else:
                self.say(self.safe_text(msg.get("detail") or msg.get("error") or "Couldn't install that GOG.com game.", 200))
            return True

        # ── Streaming Hub (PlayStation Remote Play + Cloud Gaming) ──
        if rt == "streaming_status":
            self.streaming_status_loading = False
            if msg.get("ok"):
                if isinstance(msg.get("consoles"), list):
                    self.ps_consoles = [c for c in msg["consoles"] if isinstance(c, dict)]
                accts = msg.get("cloud_accounts")
                if isinstance(accts, dict):
                    for p in CLOUD_PROVIDERS:
                        info = accts.get(p)
                        if isinstance(info, dict):
                            self.cloud_accts[p] = {
                                "linked": bool(info.get("linked")),
                                "username": self.safe_text(info.get("username") or "", 80),
                            }
            return True

        if rt == "chiaki_discover":
            self.ps_discovering = False
            if msg.get("ok"):
                found = [d for d in (msg.get("discovered") or []) if isinstance(d, dict)]
                self.ps_discovered = found
                if self.screen == "consolepair" and found and not self.consolepair.get("host_ip"):
                    h = found[0]
                    self.consolepair["host_ip"] = str(h.get("host_ip") or "")
                    ht = str(h.get("host_type") or "ps5").lower()
                    self.consolepair["host_type"] = ht if ht in ("ps4", "ps5") else "ps5"
                    self.consolepair["host_name"] = str(h.get("host_name") or "")
                    self.consolepair["mac"] = str(h.get("mac") or "")
            else:
                self.say(self.safe_text(msg.get("detail") or msg.get("error") or "Couldn't scan for PlayStation consoles.", 200))
            return True

        if rt == "chiaki_pair":
            self.consolepair["pairing"] = False
            if msg.get("ok"):
                host = msg.get("host") if isinstance(msg.get("host"), dict) else None
                if host:
                    hid = host.get("host_id")
                    self.ps_consoles = [c for c in self.ps_consoles if c.get("host_id") != hid] + [dict(host)]
                name = (host or {}).get("host_name") or self.consolepair.get("host_name") or "PlayStation"
                self.say(f"Paired {self.safe_text(name, 60)}.")
                self.refresh_streaming_status()
                if self.screen == "consolepair":
                    self.close_console_pair()
            else:
                self.consolepair["error"] = str(
                    msg.get("detail") or msg.get("error") or "Pairing failed. Check the 8-digit PIN and try again."
                )
            return True

        if rt == "chiaki_unpair":
            if msg.get("ok"):
                hid = msg.get("host_id")
                if hid:
                    self.ps_consoles = [c for c in self.ps_consoles if c.get("host_id") != hid]
                self.say("Unpaired PlayStation console.")
                self.refresh_streaming_status()
            else:
                self.say(self.safe_text(msg.get("detail") or msg.get("error") or "Couldn't unpair PlayStation.", 200))
            return True

        if rt == "chiaki_pin":
            if msg.get("ok"):
                self.say("Pinned PlayStation Remote Play to Home.")
                self.refresh_library()
            else:
                self.say(self.safe_text(msg.get("detail") or msg.get("error") or "Couldn't pin PlayStation to Home.", 200))
            return True

        if rt == "chiaki_wake":
            if msg.get("ok") and msg.get("sent", True):
                self.say("Sent wake signal to PlayStation.")
            elif msg.get("ok"):
                self.say("Couldn't send wake signal (no MAC address saved).")
            else:
                self.say(self.safe_text(msg.get("detail") or msg.get("error") or "Couldn't wake PlayStation.", 200))
            return True

        if ev == "cloud_auth":
            ev_prof = msg.get("profile")
            if ev_prof and cur_prof and ev_prof != cur_prof:
                return True
            prov = msg.get("provider")
            if prov in CLOUD_PROVIDERS:
                st = msg.get("state")
                if st in ("authorized", "linked"):
                    raw_u = msg.get("user")
                    user = msg.get("username") or (raw_u.get("username") if isinstance(raw_u, dict) else "") or ""
                    self.cloud_accts[prov] = {"linked": True, "username": self.safe_text(user, 80)}
                    self.cloud_auth[prov] = {"state": "idle"}
                    self.say(f"Linked {CLOUD_PROVIDER_NAMES[prov]}.")
                    self.fetch_cloud_catalog(prov, force=True)
                elif st == "signed_out":
                    self.cloud_accts[prov] = {"linked": False, "username": ""}
                    self.cloud_auth[prov] = dict(msg)
                elif st == "pending":
                    merged = _merge_auth_pending(self.cloud_auth.get(prov), msg)
                    merged["state"] = "pending"
                    self.cloud_auth[prov] = merged
                else:
                    self.cloud_auth[prov] = dict(msg)
            return True

        if rt == "cloud_auth_start":
            prov = msg.get("provider") if msg.get("provider") in CLOUD_PROVIDERS else self.streaming_tab
            if prov not in CLOUD_PROVIDERS:
                return True
            if self.screen != "streaming":
                if msg.get("ok"):
                    self.sup.send(cmd="cloud_auth_cancel", provider=prov)
                return True
            if msg.get("ok"):
                if isinstance(msg.get("auth"), dict):
                    auth_obj = msg["auth"]
                    if auth_obj.get("state") in (None, "", "starting", "pending"):
                        self.cloud_auth[prov] = _merge_auth_pending(self.cloud_auth.get(prov), auth_obj)
                    else:
                        self.cloud_auth[prov] = dict(auth_obj)
                elif (
                    msg.get("verification_uri_complete")
                    or msg.get("qr_url")
                    or msg.get("verification_uri")
                    or msg.get("url")
                ):
                    resolved_url = (
                        msg.get("verification_uri_complete")
                        or msg.get("qr_url")
                        or msg.get("verification_uri")
                        or msg.get("url")
                        or ""
                    )
                    self.cloud_auth[prov] = _merge_auth_pending(
                        self.cloud_auth.get(prov),
                        {
                            "state": "pending",
                            "verification_uri_complete": msg.get("verification_uri_complete") or "",
                            "qr_url": msg.get("qr_url") or "",
                            "verification_uri": msg.get("verification_uri") or "",
                            "url": resolved_url,
                            "user_code": msg.get("user_code") or "",
                        },
                    )
                elif msg.get("linked") or msg.get("state") in ("authorized", "linked"):
                    self.cloud_accts[prov] = {"linked": True, "username": self.safe_text(msg.get("username") or "", 80)}
                    self.cloud_auth[prov] = {"state": "idle"}
                    self.fetch_cloud_catalog(prov, force=True)
            else:
                self.cloud_auth[prov] = {
                    "state": "error",
                    "detail": msg.get("detail") or msg.get("error") or f"Couldn't start {CLOUD_PROVIDER_NAMES[prov]} sign-in.",
                }
            return True

        if rt == "cloud_auth_cancel":
            prov = msg.get("provider")
            if prov in CLOUD_PROVIDERS:
                self.cloud_auth[prov] = {"state": "idle"}
            else:
                for p in CLOUD_PROVIDERS:
                    self.cloud_auth[p] = {"state": "idle"}
            return True

        if rt == "cloud_sign_out":
            prov = msg.get("provider")
            if msg.get("ok") and prov in CLOUD_PROVIDERS:
                self.cloud_accts[prov] = {"linked": False, "username": ""}
                self.say(f"Signed out of {CLOUD_PROVIDER_NAMES[prov]}.")
            return True

        if rt == "cloud_catalog":
            prov = msg.get("provider") if msg.get("provider") in CLOUD_PROVIDERS else self.streaming_tab
            if prov not in CLOUD_PROVIDERS:
                return True
            self.cloud_loading[prov] = False
            if msg.get("ok"):
                if "linked" in msg:
                    self.cloud_accts[prov]["linked"] = bool(msg.get("linked"))
                self.cloud_games[prov] = [g for g in (msg.get("games") or []) if isinstance(g, dict)]
                self.cloud_loaded[prov] = True
                self.cloud_error[prov] = None
            else:
                self.cloud_error[prov] = msg.get("detail") or msg.get("error") or f"Couldn't load {CLOUD_PROVIDER_NAMES[prov]}."
            return True

        if rt == "cloud_pin":
            self.cloud_pinning = False
            if msg.get("ok"):
                gid = msg.get("id")
                title = (self.cloud_preview or {}).get("title") or (self.cloud_preview or {}).get("name") or "Cloud game"
                self.cloud_preview = None
                self.say(f"Pinned {self.safe_text(title, 80)} to Home.")
                if isinstance(gid, str) and gid:
                    self.page = gid
                    self.refresh_library()
                    if self.page_rec and self.page_rec.get("state") == "cloud_preview":
                        self.page_rec["id"] = gid
                        self.page_rec["state"] = "installed"
                    self.send_game_cmd("game", gid)
            else:
                self.say(self.safe_text(msg.get("detail") or msg.get("error") or "Couldn't pin that cloud game.", 200))
            return True

        return False
