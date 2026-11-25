"""Catalog Browser & QR LAN Drop launcher UI state, navigation, and views (Milestone 023).

Pure logic (no Qt dependency) mixed into Console alongside itch_ui.ItchMixin. Covers:
  - CatalogBrowse.qml (PortMaster, Homebrew Hub, TIC-80 Surf tabs)
  - GamePage.qml catalog_preview state, BYOD needs_data state, and source attribution
  - LanDrop.qml (QR LAN Drop for general games, PortMaster BYOD asset drops,
    and LAN companion auth flows for RetroAchievements & GOG.com)
"""

from . import covers
from . import itch_ui

CATALOG_COLS = 5
CATALOG_TABS = (
    ("portmaster", "PortMaster"),
    ("homebrew_hub", "Homebrew Hub"),
    ("tic80_surf", "TIC-80 Surf"),
)
CATALOG_TAB_IDS = tuple(tid for tid, _ in CATALOG_TABS)
CATALOG_TAB_LABELS = dict(CATALOG_TABS)

LAN_DROP_AUTH_MODES = ("retroachievements", "gog")

SOURCE_LABELS = {
    "itch": "itch.io",
    "portmaster": "PortMaster",
    "homebrew_hub": "Homebrew Hub",
    "tic80_surf": "TIC-80 Surf",
    "lan_drop": "Local Drop",
    "gog": "GOG.com",
}


def source_label(rec):
    if not isinstance(rec, dict):
        return None
    src = rec.get("source")
    if not isinstance(src, dict):
        return None
    kind = src.get("kind")
    if not isinstance(kind, str):
        return None
    return SOURCE_LABELS.get(kind)


def _empty_landrop():
    return {
        "active": False,
        "starting": False,
        "url": "",
        "token_hint": "",
        "port": None,
        "auth_mode": None,
        "target_game_id": None,
        "target_name": "",
        "required_files": [],
        "present_files": [],
        "missing_files": [],
        "byod_instructions": "",
        "drops": [],
        "error": "",
    }


def _clean_str_list(val, safe_fn, limit=160, max_items=32):
    if not isinstance(val, list):
        return []
    out = []
    for item in val[:max_items]:
        if isinstance(item, str) and item.strip():
            out.append(safe_fn(item.strip(), limit))
    return out


class CatalogMixin:
    """Catalog browser and QR LAN Drop screens for Console."""

    def init_catalog(self):
        self.catalog_tab = "portmaster"
        self.catalog_from = "all"
        self.catalog_games = {tid: [] for tid in CATALOG_TAB_IDS}
        self.catalog_loaded = {tid: False for tid in CATALOG_TAB_IDS}
        self.catalog_pending = {}
        self.catalog_error = {tid: None for tid in CATALOG_TAB_IDS}
        self.catalog_sel = 0
        self.catalog_row = 0
        self.catalog_tabs_focused = False
        self.catalog_preview = None
        self.catalog_preview_loading = False
        self.catalog_adding = False
        self.landrop_from = "all"
        self.landrop_state = _empty_landrop()

    def on_catalog_sup_down(self):
        self.catalog_pending.clear()
        for tid in CATALOG_TAB_IDS:
            self.catalog_loaded[tid] = False
        self.catalog_preview_loading = False
        self.catalog_adding = False
        if self.landrop_state.get("active") or self.landrop_state.get("starting"):
            self.landrop_state["active"] = False
            self.landrop_state["starting"] = False
            self.landrop_state["error"] = "Lost touch with the console."

    # ── Catalog Browser (CatalogBrowse.qml) ──
    def open_catalog(self, back_to=None, tab=None):
        if back_to is not None:
            self.catalog_from = back_to
        elif self.screen in ("home", "all", "add", "settings"):
            self.catalog_from = self.screen
        if tab in CATALOG_TAB_IDS:
            self.catalog_tab = tab
        self.catalog_sel = 0
        self.catalog_row = 0
        self.catalog_tabs_focused = False
        self.set_screen("catalog")
        self.fetch_catalog_tab(force=False)

    def close_catalog(self):
        self.catalog_tabs_focused = False
        back = self.catalog_from if self.catalog_from in ("home", "all", "add", "settings") else "all"
        self.set_screen(back)

    def switch_catalog_tab(self, step_or_id):
        if isinstance(step_or_id, str) and step_or_id in CATALOG_TAB_IDS:
            nxt = step_or_id
        else:
            idx = CATALOG_TAB_IDS.index(self.catalog_tab) if self.catalog_tab in CATALOG_TAB_IDS else 0
            nxt = CATALOG_TAB_IDS[(idx + int(step_or_id)) % len(CATALOG_TAB_IDS)]
        self.catalog_tab = nxt
        self.catalog_sel = 0
        self.catalog_row = 0
        self.fetch_catalog_tab(force=False)

    def prev_catalog_tab(self):
        self.switch_catalog_tab(-1)

    def next_catalog_tab(self):
        self.switch_catalog_tab(1)

    def fetch_catalog_tab(self, force=False, catalog=None):
        cat = catalog if catalog in CATALOG_TAB_IDS else self.catalog_tab
        if cat in self.catalog_pending or (not force and self.catalog_loaded[cat]):
            return
        self.catalog_pending[cat] = {"cursor": 0, "snapshot": None, "games": []}
        self.catalog_error[cat] = None
        self.request_catalog_page(cat, force)

    def request_catalog_page(self, cat, force=False):
        pending = self.catalog_pending[cat]
        args = {"cursor": pending["cursor"]}
        if pending["snapshot"] is not None:
            args["snapshot"] = pending["snapshot"]
        if not self.sup.send(cmd="catalog_list", catalog=cat, force=force, category=None, **args):
            del self.catalog_pending[cat]
            self.catalog_error[cat] = "The console isn't answering."

    def catalog_active_games(self):
        return list(self.catalog_games.get(self.catalog_tab) or [])

    def press_catalog(self, action):
        if action == "back":
            return self.close_catalog()
        if action in ("lb", "prev_tab"):
            return self.prev_catalog_tab()
        if action in ("rb", "next_tab"):
            return self.next_catalog_tab()
        if action == "x":
            return self.open_gog_browse(back_to="catalog")
        if action == "y":
            return self.fetch_catalog_tab(force=True)
        if self.catalog_tabs_focused:
            if action == "left":
                return self.prev_catalog_tab()
            if action == "right":
                return self.next_catalog_tab()
            if action in ("down", "confirm"):
                self.catalog_tabs_focused = False
            return
        games = self.catalog_active_games()
        if not games:
            if action == "up":
                self.catalog_tabs_focused = True
            return
        i = max(0, min(self.catalog_sel, len(games) - 1))
        if action == "left":
            j = max(0, i - 1)
        elif action == "right":
            j = min(len(games) - 1, i + 1)
        elif action == "up":
            if i < CATALOG_COLS:
                self.catalog_tabs_focused = True
                return
            j = i - CATALOG_COLS
        elif action == "down":
            j = min(len(games) - 1, i + CATALOG_COLS)
        elif action == "confirm":
            self.open_catalog_game(games[i])
            return
        else:
            return
        self.select_catalog_index(j)

    def select_catalog_index(self, index):
        self.catalog_sel = index
        r = index // CATALOG_COLS
        if r < self.catalog_row:
            self.catalog_row = r
        elif r >= self.catalog_row + 2:
            self.catalog_row = r - 1

    def catalog_tile_cover(self, g):
        cpath = g.get("cover_path") or g.get("cover_file")
        if isinstance(cpath, str) and cpath:
            return {"image": cpath if cpath.startswith("file://") else "file://" + cpath,
                    "backdrop": "", "title": "#ffffff", "bg": "#161820"}
        key = g.get("id") or g.get("canonical_id") or g.get("item_id") or "catalog"
        return covers.cover(str(key))

    def catalog_view(self):
        if self.screen != "catalog":
            return {}
        tab = self.catalog_tab if self.catalog_tab in CATALOG_TAB_IDS else CATALOG_TAB_IDS[0]
        games = list(self.catalog_games.get(tab) or [])
        sel = max(0, min(self.catalog_sel, len(games) - 1)) if games else 0
        by_id = {g["id"]: g for g in self.games if isinstance(g, dict) and g.get("id")}
        tiles = []
        for g in games:
            if not isinstance(g, dict):
                continue
            gid = str(g.get("id") or "")
            lib_rec = by_id.get(gid)
            lib_state = (lib_rec or {}).get("state")
            inst = lib_state == "installed"
            byod = (lib_state == "needs_data") or bool(g.get("needs_data")) or (g.get("ready_to_run") is False)
            rt_label = itch_ui.runtime_badge(g) or ""
            if inst:
                badge, tone = "Installed", "ok"
            elif lib_state == "needs_data":
                badge, tone = "Needs files", "sky"
            elif byod:
                badge, tone = "BYOD", "accent"
            else:
                badge, tone = rt_label, "muted"
            tiles.append({
                "id": gid,
                "catalog": str(g.get("catalog") or tab),
                "item_id": str(g.get("item_id") or ""),
                "name": self.safe_text(g.get("title") or "Untitled", 120),
                "creator": self.safe_text(g.get("creator") or "", 80),
                "badge": self.safe_text(badge, 40),
                "tone": tone,
                "runtime_label": self.safe_text(rt_label, 40),
                "ready_to_run": not byod,
                "needs_data": byod,
                "installed": inst,
                "cover": self.catalog_tile_cover(g),
            })
        return {
            "tab": tab,
            "tabs": [{"id": tid, "label": label} for tid, label in CATALOG_TABS],
            "tabs_focused": bool(self.catalog_tabs_focused),
            "loading": tab in self.catalog_pending,
            "error": self.safe_text(self.catalog_error.get(tab) or "", 300),
            "focus": sel,
            "row": self.catalog_row,
            "cols": CATALOG_COLS,
            "games": tiles,
        }

    # ── Opening a catalog game on GamePage ──
    def open_catalog_game(self, summary):
        if not isinstance(summary, dict):
            return
        gid = summary.get("id")
        existing = self.game_rec(gid) if isinstance(gid, str) and gid else None
        if existing is not None:
            self.catalog_preview = None
            self.catalog_preview_loading = False
            self.catalog_adding = False
            self.page_from = "catalog"
            self.open_game(gid)
            return
        cat = summary.get("catalog") if summary.get("catalog") in CATALOG_TAB_IDS else self.catalog_tab
        item_id = summary.get("item_id")
        page_id = gid if isinstance(gid, str) and gid else f"{cat}:{item_id or ''}"
        needs_data = bool(summary.get("needs_data")) or (summary.get("ready_to_run") is False)
        self.page_from = "catalog"
        self.page = page_id
        self.itch_preview = None
        self.itch_preview_loading = False
        self.catalog_preview = {**summary, "catalog": cat}
        self.catalog_preview_loading = True
        self.catalog_adding = False
        self.page_rec = {
            "id": page_id,
            "name": summary.get("title") or "Untitled game",
            "creator": summary.get("creator"),
            "description": summary.get("description"),
            "url": summary.get("page_url"),
            "state": "catalog_preview",
            "size": summary.get("size"),
            "cover_file": summary.get("cover_path") or summary.get("cover_file"),
            "runtime": summary.get("runtime"),
            "adapter": summary.get("adapter"),
            "runtime_label": summary.get("runtime_label"),
            "players": summary.get("players"),
            "ready_to_run": not needs_data,
            "needs_data": needs_data,
            "byod_instructions": summary.get("byod_instructions") or "",
            "required_files": list(summary["required_files"]) if isinstance(summary.get("required_files"), list) else [],
            "source": {"kind": cat, "slug": item_id, "page_url": summary.get("page_url")},
        }
        self.page_sel = None
        self.page_idx = 0
        self.set_screen("game")
        if not self.sup.send(cmd="catalog_game_info", catalog=cat, item_id=item_id):
            self.catalog_preview_loading = False

    def start_catalog_add(self):
        p = self.catalog_preview
        if not isinstance(p, dict):
            return
        cat = p.get("catalog") if p.get("catalog") in CATALOG_TAB_IDS else self.catalog_tab
        self.catalog_adding = True
        if not self.sup.send(cmd="catalog_add", catalog=cat, item_id=p.get("item_id"), game=dict(p)):
            self.catalog_adding = False
            self.say("The console isn't answering. Try again in a moment.")

    # ── QR LAN Drop (LanDrop.qml) ──
    def open_lan_drop(self, back_to=None, target_game_id=None, auth_mode=None):
        if back_to is not None:
            self.landrop_from = back_to
        elif self.screen in ("home", "all", "add", "settings", "game", "catalog", "gog"):
            self.landrop_from = self.screen
        else:
            self.landrop_from = "all"
        mode = auth_mode if auth_mode in LAN_DROP_AUTH_MODES else None
        st = _empty_landrop()
        st["starting"] = True
        st["auth_mode"] = mode
        st["target_game_id"] = (None if mode
                                else (target_game_id if isinstance(target_game_id, str) and target_game_id else None))
        if st["target_game_id"]:
            rec = self.game_rec(st["target_game_id"]) or {}
            src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
            st["target_name"] = rec.get("name") or ""
            req = next((v for v in (rec.get("required_files"), src.get("required_files"), rec.get("byod_missing"))
                        if isinstance(v, list) and v), [])
            st["required_files"] = [str(f) for f in req if isinstance(f, str) and f]
            raw_missing = rec.get("byod_missing")
            if isinstance(raw_missing, list):
                st["missing_files"] = [str(f) for f in raw_missing if isinstance(f, str) and f]
            else:
                st["missing_files"] = list(st["required_files"])
            missing_set = set(st["missing_files"])
            st["present_files"] = [f for f in st["required_files"] if f not in missing_set]
            st["byod_instructions"] = rec.get("byod_instructions") or src.get("byod_instructions") or ""
        self.landrop_state = st
        self.set_screen("landrop")
        req_msg = {"cmd": "lan_drop_start", "target_game_id": st["target_game_id"]}
        if mode is not None:
            req_msg["auth_mode"] = mode
        if not self.sup.send(**req_msg):
            self.landrop_state["starting"] = False
            self.landrop_state["error"] = "The console isn't answering."

    def stop_lan_drop_server(self):
        if self.landrop_state.get("active") or self.landrop_state.get("starting"):
            self.sup.send(cmd="lan_drop_stop")
        self.landrop_state = _empty_landrop()

    def close_lan_drop(self):
        auth_mode = self.landrop_state.get("auth_mode")
        self.stop_lan_drop_server()
        back = self.landrop_from
        if back == "profile_menu":
            self.set_screen("home")
            self.open_pmenu()
            if self.pmenu:
                self.pmenu.update(section=1, inside=True, linkedRow=(2 if auth_mode == "gog" else 1))
            return
        if back == "game" and not self.page:
            back = "all"
        if back not in ("home", "all", "add", "settings", "game", "catalog", "gog"):
            back = "all"
        self.set_screen(back)
        if back == "game" and self.page:
            self.send_game_cmd("game", self.page)

    def press_landrop(self, action):
        if action == "back":
            return self.close_lan_drop()
        if action == "x":
            if self.sup.up:
                self.sup.send(cmd="lan_drop_status")
            return
        if action == "confirm" and not self.landrop_state.get("active") and not self.landrop_state.get("starting"):
            self.open_lan_drop(
                back_to=self.landrop_from,
                target_game_id=self.landrop_state.get("target_game_id"),
                auth_mode=self.landrop_state.get("auth_mode"),
            )

    def _normalize_drops(self, raw_drops):
        if not isinstance(raw_drops, list):
            return []
        out = []
        for d in raw_drops:
            if not isinstance(d, dict):
                continue
            st = str(d.get("status") or d.get("state") or "received")
            low = st.lower()
            if low in ("installed", "added", "accepted", "ready", "ok", "complete", "completed"):
                tone = "ok"
            elif low in ("failed", "error", "rejected", "unsupported") or d.get("error") or d.get("supported") is False:
                tone = "bad"
            elif low in ("needs_data", "missing_files"):
                tone = "sky"
            else:
                tone = "muted"
            badge = itch_ui.runtime_badge(d) or ""
            out.append({
                "id": str(d.get("id") or ""),
                "filename": self.safe_text(d.get("filename") or "", 120),
                "title": self.safe_text(d.get("title") or d.get("name") or d.get("filename") or "Dropped file", 120),
                "status": self.safe_text(d.get("detail") or d.get("reason") or d.get("error") or st, 160),
                "state": low,
                "badge": self.safe_text(badge, 40),
                "tone": tone,
            })
        return out

    def _apply_landrop_payload(self, msg):
        st = self.landrop_state
        prev_count = len(st.get("drops") or [])
        if msg.get("auth_mode") in LAN_DROP_AUTH_MODES:
            st["auth_mode"] = msg["auth_mode"]
        if "active" in msg:
            st["active"] = bool(msg.get("active"))
        if isinstance(msg.get("url"), str):
            st["url"] = msg["url"]
        elif msg.get("active") is False:
            st["url"] = ""
        if isinstance(msg.get("token_hint"), str):
            st["token_hint"] = msg["token_hint"]
        if isinstance(msg.get("port"), int) and not isinstance(msg.get("port"), bool):
            st["port"] = msg["port"]
        if "target_game_id" in msg:
            tgid = msg.get("target_game_id")
            st["target_game_id"] = tgid if isinstance(tgid, str) and tgid else None
        if isinstance(msg.get("target_name"), str) and msg.get("target_name"):
            st["target_name"] = msg["target_name"]
        if isinstance(msg.get("required_files"), list):
            st["required_files"] = [str(f) for f in msg["required_files"] if isinstance(f, str) and f]
        has_present = isinstance(msg.get("present_files"), list)
        has_missing = isinstance(msg.get("missing_files"), list)
        if has_present:
            st["present_files"] = [str(f) for f in msg["present_files"] if isinstance(f, str) and f]
        if has_missing:
            st["missing_files"] = [str(f) for f in msg["missing_files"] if isinstance(f, str) and f]
        if has_present and not has_missing and st["required_files"]:
            present_set = set(st["present_files"])
            st["missing_files"] = [f for f in st["required_files"] if f not in present_set]
        elif has_missing and not has_present and st["required_files"]:
            missing_set = set(st["missing_files"])
            st["present_files"] = [f for f in st["required_files"] if f not in missing_set]
        elif not has_present and not has_missing:
            drops = msg.get("drops") if isinstance(msg.get("drops"), list) else st.get("drops") or []
            latest_missing = None
            for d in reversed(drops):
                if isinstance(d, dict) and isinstance(d.get("missing_files"), list):
                    latest_missing = [str(f) for f in d["missing_files"] if isinstance(f, str) and f]
                    break
            if latest_missing is not None:
                st["missing_files"] = latest_missing
                missing_set = set(latest_missing)
                st["present_files"] = [f for f in st["required_files"] if f not in missing_set]
            elif isinstance(msg.get("required_files"), list) and not st.get("present_files") and not st.get("missing_files"):
                st["missing_files"] = list(st["required_files"])
        if isinstance(msg.get("byod_instructions"), str):
            st["byod_instructions"] = msg["byod_instructions"]
        if isinstance(msg.get("drops"), list):
            st["drops"] = [dict(d) for d in msg["drops"] if isinstance(d, dict)]
        if msg.get("error"):
            st["error"] = str(msg.get("detail") or msg.get("error"))
        elif st["active"]:
            st["error"] = ""
        if len(st.get("drops") or []) > prev_count:
            self.refresh_library()
        auth_mode = st.get("auth_mode")
        auth_done = (msg.get("auth_status") in ("authorized", "linked", "ok", "complete")
                     or msg.get("auth_completed") is True)
        if auth_mode and auth_done and self.screen == "landrop":
            uname = self.safe_text(msg.get("username") or "", 80)
            if auth_mode == "retroachievements":
                if uname or not self.ra_acct.get("linked"):
                    self.ra_acct = {"linked": True, "username": uname or self.ra_acct.get("username") or ""}
                self.refresh_ra_status()
                self.say(f"Linked RetroAchievements ({self.ra_acct.get('username') or 'RetroAchievements'}).")
            elif auth_mode == "gog":
                if uname or not self.gog_acct.get("linked"):
                    self.gog_acct = {"linked": True, "username": uname or self.gog_acct.get("username") or ""}
                self.refresh_gog_status()
                self.say(f"Linked GOG.com account ({self.gog_acct.get('username') or 'GOG.com'}).")
            self.close_lan_drop()

    def landrop_view(self):
        if self.screen != "landrop":
            return {}
        st = self.landrop_state
        active = bool(st.get("active"))
        url = st.get("url") if isinstance(st.get("url"), str) else ""
        req = _clean_str_list(st.get("required_files"), self.safe_text)
        present = _clean_str_list(st.get("present_files"), self.safe_text)
        missing = _clean_str_list(st.get("missing_files"), self.safe_text)
        return {
            "active": active,
            "starting": bool(st.get("starting")),
            "auth_mode": st.get("auth_mode") or "",
            "url": url,
            "token_hint": self.safe_text(st.get("token_hint") or "", 40),
            "qr": itch_ui.safe_qr(url) if active and url else {"size": 0, "modules": []},
            "target_game_id": st.get("target_game_id") or "",
            "target_name": self.safe_text(st.get("target_name") or "", 120),
            "required_files": req,
            "present_files": present,
            "missing_files": missing,
            "all_files_received": bool(st.get("target_game_id")) and bool(req) and len(missing) == 0,
            "byod_instructions": self.safe_text(st.get("byod_instructions") or "", 400),
            "drops": self._normalize_drops(st.get("drops")),
            "error": self.safe_text(st.get("error") or "", 300),
        }

    def on_catalog_page(self, msg):
        cat = msg.get("catalog")
        if cat not in CATALOG_TAB_IDS:
            # A supervisor predating catalogs returns just "unknown command".
            if not msg.get("ok"):
                for tab in self.catalog_pending:
                    self.catalog_error[tab] = msg.get("error") or "Couldn't load the catalog."
                self.catalog_pending.clear()
            return
        pending = self.catalog_pending.get(cat)
        if pending is None:
            return
        if not msg.get("ok"):
            del self.catalog_pending[cat]
            self.catalog_error[cat] = msg.get("detail") or msg.get("error") or f"Couldn't load {CATALOG_TAB_LABELS[cat]}."
            return

        # Older supervisors return a complete list without paging fields.
        cursor = msg.get("cursor", 0)
        if cursor != pending["cursor"]:
            return
        snapshot = msg.get("snapshot")
        if pending["snapshot"] is not None and snapshot != pending["snapshot"]:
            return
        games = pending["games"]
        page = [g for g in (msg.get("games") or []) if isinstance(g, dict)]
        games.extend(page)
        next_cursor = msg.get("next_cursor")
        if next_cursor is not None:
            if not page or type(next_cursor) is not int or next_cursor != cursor + 1 or not isinstance(snapshot, str):
                self.catalog_error[cat] = "Couldn't read the next catalog page."
                del self.catalog_pending[cat]
                return
            pending.update(cursor=next_cursor, snapshot=snapshot)
            self.request_catalog_page(cat)
            return

        if cat == self.catalog_tab:
            old = self.catalog_games[cat]
            index = min(self.catalog_sel, max(0, len(games) - 1))
            if self.catalog_sel < len(old):
                selected = old[self.catalog_sel].get("item_id")
                index = next((i for i, g in enumerate(games) if g.get("item_id") == selected), index)
            self.select_catalog_index(index)
        self.catalog_games[cat] = games
        self.catalog_loaded[cat] = True
        del self.catalog_pending[cat]

    # ── Supervisor reply/event handlers ──
    def on_catalog_sup(self, msg):
        ev, rt = msg.get("event"), msg.get("reply_to")

        if ev == "lan_drop":
            if self.screen == "landrop" or msg.get("active") is False:
                self._apply_landrop_payload(msg)
                self.landrop_state["starting"] = False
            return True

        if rt == "catalog_list":
            self.on_catalog_page(msg)
            return True

        if rt == "catalog_game_info":
            self.catalog_preview_loading = False
            if msg.get("ok") and isinstance(msg.get("game"), dict):
                g = msg["game"]
                p = self.catalog_preview
                if p and (p.get("item_id") == g.get("item_id") or (p.get("id") and p.get("id") == g.get("id"))):
                    cat = g.get("catalog") if g.get("catalog") in CATALOG_TAB_IDS else p.get("catalog")
                    needs_data = bool(g.get("needs_data")) or (g.get("ready_to_run") is False)
                    self.catalog_preview = {**p, **g, "catalog": cat, "needs_data": needs_data,
                                            "ready_to_run": not needs_data}
                    if self.page_rec and self.page_rec.get("state") == "catalog_preview":
                        self.page_rec.update(
                            name=g.get("title") or self.page_rec.get("name"),
                            creator=g.get("creator") or self.page_rec.get("creator"),
                            description=g.get("description") or self.page_rec.get("description"),
                            url=g.get("page_url") or self.page_rec.get("url"),
                            size=g.get("size") if g.get("size") is not None else self.page_rec.get("size"),
                            cover_file=g.get("cover_path") or g.get("cover_file") or self.page_rec.get("cover_file"),
                            runtime=g.get("runtime") or self.page_rec.get("runtime"),
                            adapter=g.get("adapter") or self.page_rec.get("adapter"),
                            runtime_label=g.get("runtime_label") or self.page_rec.get("runtime_label"),
                            players=g.get("players") if g.get("players") is not None else self.page_rec.get("players"),
                            ready_to_run=not needs_data,
                            needs_data=needs_data,
                            byod_instructions=g.get("byod_instructions") or self.page_rec.get("byod_instructions") or "",
                            required_files=(list(g["required_files"]) if isinstance(g.get("required_files"), list)
                                            else list(self.page_rec.get("required_files") or [])),
                        )
            return True

        if rt == "catalog_add":
            self.catalog_adding = False
            if msg.get("ok"):
                gid = msg.get("id")
                prev = self.catalog_preview or {}
                self.catalog_preview = None
                self.catalog_preview_loading = False
                if isinstance(gid, str) and gid:
                    self.page = gid
                    self.refresh_library()
                    if self.page_rec and self.page_rec.get("state") == "catalog_preview":
                        self.page_rec["id"] = gid
                        if msg.get("needs_data"):
                            self.page_rec["state"] = "needs_data"
                            if isinstance(prev.get("required_files"), list) and prev["required_files"]:
                                self.page_rec.setdefault("byod_missing", list(prev["required_files"]))
                        elif msg.get("started"):
                            self.page_rec["state"] = "downloading"
                    self.send_game_cmd("game", gid)
                if msg.get("duplicate"):
                    self.say("That game is already in your library.")
            else:
                self.say(msg.get("detail") or msg.get("error") or "Couldn't add that game.")
            return True

        if rt == "lan_drop_start":
            if self.screen != "landrop":
                if msg.get("ok") and msg.get("active"):
                    self.sup.send(cmd="lan_drop_stop")
                return True
            self.landrop_state["starting"] = False
            if msg.get("ok"):
                self._apply_landrop_payload(msg)
                self.landrop_state["error"] = ""
            else:
                self.landrop_state["active"] = False
                self.landrop_state["error"] = str(msg.get("detail") or msg.get("error") or "Couldn't start LAN Drop.")
            return True

        if rt == "lan_drop_stop":
            self.landrop_state["active"] = False
            self.landrop_state["starting"] = False
            return True

        if rt == "lan_drop_status":
            if msg.get("ok") and self.screen == "landrop":
                self._apply_landrop_payload(msg)
            return True

        if rt == "portmaster_install_data":
            if msg.get("ok"):
                self.refresh_library()
                gid = msg.get("id")
                if self.screen == "game" and self.page and gid == self.page:
                    self.send_game_cmd("game", gid)
            else:
                self.say(msg.get("detail") or msg.get("error") or "Couldn't install game files.")
            return True

        return False
