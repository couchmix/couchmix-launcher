"""Wave 3 & Wave 4 launcher UI state, navigation, and views (Milestone 024).

Pure logic (no Qt dependency) mixed into Console alongside itch_ui.ItchMixin
and catalog_ui.CatalogMixin. Covers:
  - RetroAchievements per-profile status, deferred achievement_unlocked toast
    queue (waits until look() == "content" before starting dismiss timers),
    and per-game progress summary on GamePage
  - GogBrowse.qml (Curated "Ready to play on Couchmix" GOG native recipes,
    LAN companion QR linking + on-console OSK code fallback, and gog_preview)
"""

from . import covers
from . import itch_ui
from . import osk

ACHIEVEMENT_TOAST_S = 5.0
ACH_QUEUE_MAX = 8
ACH_SEEN_MAX = 50

GOG_COLS = 5
GOG_RECIPE_LABELS = {
    "scummvm": "ScummVM",
    "dosbox": "DOS",
    "portmaster_bridge": "PortMaster Bridge",
}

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


def _kb_snapshot(kb, error="", shift_note="Shift is on: letters are capitals."):
    if not kb:
        return {}
    k = kb.focused()
    note = error or (shift_note if kb.shift else "")
    tone = "bad" if error else ("accent" if kb.shift else "dim")
    return {
        "text": kb.text,
        "cursor": kb.cursor,
        "before": kb.before(),
        "after": kb.after(),
        "utf16_cursor": kb.utf16_cursor(),
        "shift": kb.shift,
        "row": -1 if k is None else kb.row,
        "col": 0 if k is None else k.col,
        "span": osk.COLS if k is None else k.span,
        "note": note,
        "tone": tone,
    }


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


def is_ra_eligible(rec):
    if not isinstance(rec, dict):
        return False
    if rec.get("state") in ("itch_preview", "catalog_preview", "gog_preview"):
        return False
    rt = rec.get("runtime")
    ad = rec.get("adapter")
    if rt == "couchmix-libretro":
        return True
    if isinstance(ad, str) and ad.startswith("libretro-"):
        return True
    return False


class Wave34Mixin:
    """RetroAchievements and GOG native recipes for Console."""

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
        self.gog_code_kb = None
        self.gog_code_error = ""
        self.gog_from = "all"
        self.gog_games = []
        self.gog_loading = False
        self.gog_error = None
        self.gog_sel = 0
        self.gog_row = 0
        self.gog_preview = None
        self.gog_adding = False

    def on_wave34_sup_down(self):
        self.gog_loading = False
        self.gog_adding = False
        self.gog_code_kb = None
        self.gog_code_error = ""
        if self.gog_auth_state.get("state") in ("starting", "pending"):
            self.gog_auth_state = {"state": "error", "detail": "Lost touch with the console."}

    def on_wave34_profile_changed(self):
        self.ra_acct = {"linked": False, "username": ""}
        self.ra_progress = {}
        self.ra_progress_requested_gid = None
        self.ach_toast = None
        self.ach_toast_queue = []
        self.gog_acct = {"linked": False, "username": ""}
        self.gog_auth_state = {"state": "idle"}
        self.gog_code_kb = None
        self.gog_code_error = ""
        self.gog_games = []
        self.gog_loading = False
        self.gog_error = None
        self.refresh_ra_status()
        self.refresh_gog_status()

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
        # Defer displaying and starting dismiss timers while a game is in front
        # so unlocks are never missed behind a covered launcher window.
        if self.look() != "content":
            self.ach_toast_queue.append(dict(item))
            del self.ach_toast_queue[:-ACH_QUEUE_MAX]
            return
        if self.ach_toast is None:
            self._show_achievement_toast(item)
        else:
            self.ach_toast_queue.append(dict(item))
            del self.ach_toast_queue[:-ACH_QUEUE_MAX]

    def flush_achievement_toasts(self):
        if self.ach_toast is None and self.ach_toast_queue and self.look() == "content":
            nxt = self.ach_toast_queue.pop(0)
            self._show_achievement_toast(nxt)

    def _show_achievement_toast(self, item):
        self.ach_toast_seq += 1
        seq = self.ach_toast_seq
        self.ach_toast = {**item, "seq": seq, "visible": True}
        self.timer(ACHIEVEMENT_TOAST_S, lambda: self.dismiss_achievement_toast(seq))

    def dismiss_achievement_toast(self, seq=None):
        if seq is not None and (not self.ach_toast or self.ach_toast.get("seq") != seq):
            return
        self.ach_toast = None
        if self.ach_toast_queue and self.look() == "content":
            nxt = self.ach_toast_queue.pop(0)
            self._show_achievement_toast(nxt)

    def achievement_toast_view(self):
        if self.look() != "content":
            return {}
        self.flush_achievement_toasts()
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
        elif self.screen in ("home", "all", "add", "settings", "catalog"):
            self.gog_from = self.screen
        self.gog_auth_from_pmenu = bool(start_auth and self.gog_from == "profile_menu")
        self.gog_code_kb = None
        self.gog_code_error = ""
        self.gog_sel = 0
        self.gog_row = 0
        self.set_screen("gog")
        self.refresh_gog_status()
        self.fetch_gog_library(force=False)
        if start_auth and not self.gog_acct.get("linked"):
            self.start_gog_auth()

    def open_gog_code_osk(self):
        kb = osk.Keyboard("")
        kb.prefill = ""
        self.gog_code_kb = kb
        self.gog_code_error = ""

    def close_gog_code_osk(self):
        self.gog_code_kb = None
        self.gog_code_error = ""

    def submit_gog_code_osk(self):
        kb = self.gog_code_kb
        if not kb:
            return
        raw = kb.value().strip()
        if not raw:
            self.gog_code_error = "Enter the GOG.com redirect URL or authorization code first."
            return
        self.gog_code_kb = None
        self.gog_code_error = ""
        self.gog_auth_state = {"state": "starting"}
        if not self.sup.send(cmd="gog_auth_start", code=raw):
            self.gog_auth_state = {"state": "error", "detail": "The console isn't answering."}

    def cancel_gog_auth(self):
        self.close_gog_code_osk()
        if self.gog_auth_state.get("state") in ("starting", "pending"):
            self.sup.send(cmd="gog_auth_cancel")
        self.gog_auth_state = {"state": "idle"}

    def start_gog_auth(self):
        self.close_gog_code_osk()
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
            back = self.gog_from if self.gog_from in ("home", "all", "add", "settings", "catalog") else "all"
            self.set_screen(back)

    def fetch_gog_library(self, force=False):
        self.gog_loading = True
        self.gog_error = None
        if not self.sup.send(cmd="gog_library", force=bool(force)):
            self.gog_loading = False
            self.gog_error = "The console isn't answering."

    def press_gog(self, action):
        if self.gog_code_kb is not None:
            kb = self.gog_code_kb
            if action == "back":
                self.close_gog_code_osk()
                return
            before = kb.text
            if action in osk.MOVES:
                kb.move(*osk.MOVES[action])
            elif action == "confirm":
                if kb.press() == "submit":
                    return self.submit_gog_code_osk()
            elif action == "start":
                return self.submit_gog_code_osk()
            elif action == "x":
                kb.backspace()
            elif action == "delete":
                kb.delete()
            elif action == "y":
                kb.toggle_shift()
            elif action in ("lb", "rb"):
                kb.caret(-1 if action == "lb" else 1)
            if kb.text != before:
                self.gog_code_error = ""
            return

        auth_st = self.gog_auth_state.get("state")
        if action == "back":
            if auth_st in ("starting", "pending", "error"):
                self.cancel_gog_auth()
                if self.gog_auth_from_pmenu:
                    return self.close_gog_browse()
                return
            return self.close_gog_browse()
        if auth_st == "pending":
            if action == "y":
                return self.open_gog_code_osk()
            return
        if auth_st == "starting":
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
            a.get("companion_url")
            or a.get("lan_url")
            or a.get("verification_uri_complete")
            or a.get("verification_uri")
            or a.get("auth_url")
            or a.get("url")
            or ""
        )
        aurl = aurl if isinstance(aurl, str) else ""
        return {
            "linked": bool(self.gog_acct.get("linked")),
            "username": self.safe_text(self.gog_acct.get("username") or "", 80),
            "code_osk": self.gog_code_kb is not None,
            "kb": _kb_snapshot(self.gog_code_kb, self.gog_code_error) if self.gog_code_kb else {},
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

        if ev == "ra_auth":
            ev_prof = msg.get("profile")
            if ev_prof and cur_prof and ev_prof != cur_prof:
                return True
            st = msg.get("state")
            if st in ("authorized", "linked"):
                user = msg.get("username") or ""
                self.ra_acct = {"linked": True, "username": self.safe_text(user, 80)}
                who = self.ra_acct["username"] or "RetroAchievements"
                self.say(f"Linked RetroAchievements ({who}).")
                if self.screen == "landrop" and self.landrop_state.get("auth_mode") == "retroachievements":
                    self.close_lan_drop()
            elif st == "signed_out":
                self.ra_acct = {"linked": False, "username": ""}
                self.ra_progress = {}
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
                if self.screen == "landrop" and self.landrop_state.get("auth_mode") == "retroachievements":
                    self.close_lan_drop()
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
                self.close_gog_code_osk()
                self.say(f"Linked GOG.com account ({self.gog_acct['username'] or 'GOG.com'}).")
                if self.screen == "landrop" and self.landrop_state.get("auth_mode") == "gog":
                    self.close_lan_drop()
                elif self.gog_auth_from_pmenu:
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
                    or msg.get("companion_url")
                    or msg.get("lan_url")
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
                    msg.get("companion_url")
                    or msg.get("lan_url")
                    or msg.get("verification_uri_complete")
                    or msg.get("verification_uri")
                    or msg.get("auth_url")
                    or msg.get("url")
                ):
                    resolved_url = (
                        msg.get("companion_url")
                        or msg.get("lan_url")
                        or msg.get("verification_uri_complete")
                        or msg.get("verification_uri")
                        or msg.get("auth_url")
                        or msg.get("url")
                        or ""
                    )
                    self.gog_auth_state = _merge_auth_pending(
                        self.gog_auth_state,
                        {
                            "state": "pending",
                            "companion_url": msg.get("companion_url") or "",
                            "lan_url": msg.get("lan_url") or "",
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
                    self.close_gog_code_osk()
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
            self.close_gog_code_osk()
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

        return False
