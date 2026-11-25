"""itch.io launcher UI state, navigation, and view builders (Milestone 022).

Pure logic (no Qt dependency) mixed into Console just like devmode.py,
netsetup.py, and timezone.py. Covers:
  - Profile > Linked accounts > itch.io (per-profile linking & sign-out)
  - ItchAuth.qml (QR Device Grant + PKCE sign-in screen)
  - ItchBrowse.qml (Couchmix Picks + Your itch.io Library tabs)
  - GamePage.qml itch.io preview, attribution, and update actions
  - ItchModal.qml (Get on itch.io QR purchase flow with 5s ownership poll,
    plus View on itch.io attribution QR)
"""

from . import covers
from . import library_ui as lib
from . import qr

PURCHASE_POLL_S = 5.0
ITCH_COLS = 5

RUNTIME_LABELS = {
    "couchmix-1": "Cartridge",
    "libretro-gb": "GB",
    "libretro-gbc": "GBC",
    "libretro-gba": "GBA",
    "libretro-nes": "NES",
    "libretro-snes": "SNES",
    "libretro-genesis": "Genesis",
    "libretro-arcade": "Arcade",
    "libretro-ps1": "PS1",
    "libretro-n64": "N64",
    "libretro-dreamcast": "Dreamcast",
    "libretro-scummvm": "ScummVM",
    "libretro-dosbox": "DOS",
    "tic80": "TIC-80",
    "love": "LÖVE",
    "web-html5": "HTML5",
    "godot-4": "Godot 4",
    "ruffle-swf": "Flash",
    "portmaster": "PortMaster",
    "chiaki-ps": "PS Remote",
    "cloud-xcloud": "xCloud",
    "cloud-gfn": "GeForce NOW",
    "moonlight": "Stream",
}


def runtime_badge(rec):
    if not isinstance(rec, dict):
        return None
    ad = rec.get("adapter")
    if isinstance(ad, str) and ad in RUNTIME_LABELS:
        return RUNTIME_LABELS[ad]
    rt = rec.get("runtime")
    if isinstance(rt, str):
        if rt == "couchmix-1":
            return "Cartridge"
        label = {
            "couchmix-libretro": "Homebrew",
            "couchmix-tic80": "TIC-80",
            "couchmix-love": "LÖVE",
            "couchmix-web": "HTML5",
            "couchmix-godot": "Godot",
            "couchmix-ruffle": "Flash",
            "couchmix-portmaster": "PortMaster",
            "couchmix-chiaki": "PS Remote",
            "couchmix-cloud": "Cloud",
            "couchmix-moonlight": "Stream",
        }.get(rt)
        if label:
            return label
    rl = rec.get("runtime_label")
    return rl if isinstance(rl, str) and rl else None


def safe_qr(url):
    if not isinstance(url, str) or not url:
        return {"size": 0, "modules": []}
    try:
        return qr.encode(url)
    except ValueError:
        return {"size": 0, "modules": []}


class ItchMixin:
    """itch.io screens and Profile > Linked accounts state for Console."""

    def init_itch(self):
        self.itch_acct = {"linked": False, "user": None, "auth": {"state": "idle"}, "client_configured": False}
        self.itch_auth_from = "profile_menu"
        self.itch_auth_state = {"state": "idle"}
        self.itch_tab = "picks"  # "picks" | "library"
        self.itch_from = "all"
        self.itch_picks = []  # [{"id", "title", "games": [...]}]
        self.itch_picks_loading = False
        self.itch_picks_error = None
        self.itch_lib_games = []
        self.itch_lib_collections = []
        self.itch_lib_loading = False
        self.itch_lib_error = None
        self.itch_sel = 0
        self.itch_row = 0
        self.itch_preview = None  # dict of itch game currently open in GamePage (before installed)
        self.itch_preview_loading = False
        self.itch_modal = None
        self.itch_modal_seq = 0

    def refresh_itch_status(self):
        if self.sup.up:
            self.sup.send(cmd="itch_status")

    # ── OAuth screen (ItchAuth.qml) ──
    def open_itch_auth(self, back_to="profile_menu", method="device"):
        self.itch_auth_from = back_to
        self.itch_auth_state = {"state": "starting", "method": method}
        self.set_screen("itchauth")
        if not self.sup.send(cmd="itch_auth_start", method=method):
            self.itch_auth_state = {"state": "error", "detail": "The console isn't answering."}

    def return_from_itch_auth(self):
        if self.itch_auth_from == "profile_menu":
            self.set_screen("home")
            self.open_pmenu()
            if self.pmenu:
                self.pmenu.update(section=1, inside=True)
        else:
            self.set_screen(self.itch_auth_from)

    def close_itch_auth(self):
        if self.itch_auth_state.get("state") in ("starting", "pending"):
            self.sup.send(cmd="itch_auth_cancel")
        self.itch_auth_state = {"state": "idle"}
        self.return_from_itch_auth()

    def press_itchauth(self, action):
        st = self.itch_auth_state.get("state")
        if action == "back":
            return self.close_itch_auth()
        if action == "confirm" and st in ("denied", "expired", "error", "cancelled"):
            method = self.itch_auth_state.get("method") or "device"
            self.open_itch_auth(back_to=self.itch_auth_from, method=method)

    def itchauth_view(self):
        if self.screen != "itchauth":
            return {}
        a = self.itch_auth_state or {}
        st = a.get("state") or "idle"
        url = a.get("verification_uri_complete") or a.get("verification_uri") or ""
        return {
            "state": st,
            "method": a.get("method") or "device",
            "user_code": a.get("user_code") or "",
            "verification_uri": a.get("verification_uri") or "",
            "url": url,
            "qr": safe_qr(url) if st == "pending" and url else {"size": 0, "modules": []},
            "detail": a.get("detail") or "",
            "profile": (self.current() or {}).get("name") or "",
        }

    # ── Browse screen (ItchBrowse.qml) ──
    def open_itch_browse(self, back_to=None, tab=None):
        if back_to is not None:
            self.itch_from = back_to
        elif self.screen in ("home", "all", "add", "settings"):
            self.itch_from = self.screen
        if tab in ("picks", "library"):
            self.itch_tab = tab
        self.itch_sel = 0
        self.itch_row = 0
        self.set_screen("itch")
        self.refresh_itch_status()
        self.fetch_itch_tab(force=False)

    def close_itch_browse(self):
        self.set_screen(self.itch_from if self.itch_from in ("home", "all", "add", "settings") else "all")

    def fetch_itch_tab(self, force=False):
        if self.itch_tab == "picks":
            if force or not self.itch_picks:
                self.itch_picks_loading = True
                self.itch_picks_error = None
                if not self.sup.send(cmd="itch_picks", force=force):
                    self.itch_picks_loading = False
                    self.itch_picks_error = "The console isn't answering."
        else:
            if not self.itch_acct.get("linked"):
                self.itch_lib_loading = False
                return
            if force or not self.itch_lib_games:
                self.itch_lib_loading = True
                self.itch_lib_error = None
                if not self.sup.send(cmd="itch_library", force=force):
                    self.itch_lib_loading = False
                    self.itch_lib_error = "The console isn't answering."

    def itch_active_games(self):
        if self.itch_tab == "picks":
            out = []
            for col in self.itch_picks:
                out.extend(col.get("games") or [])
            return out
        return list(self.itch_lib_games)

    def press_itch(self, action):
        if action == "back":
            return self.close_itch_browse()
        if action in ("lb", "rb"):
            nxt = "library" if self.itch_tab == "picks" else "picks"
            self.itch_tab = nxt
            self.itch_sel = 0
            self.itch_row = 0
            self.fetch_itch_tab(force=False)
            return
        if action == "x":
            self.fetch_itch_tab(force=True)
            return
        if self.itch_tab == "library" and not self.itch_acct.get("linked"):
            if action == "confirm":
                self.open_itch_auth(back_to="itch")
            return
        games = self.itch_active_games()
        if not games:
            return
        i = max(0, min(self.itch_sel, len(games) - 1))
        if action == "left":
            j = max(0, i - 1)
        elif action == "right":
            j = min(len(games) - 1, i + 1)
        elif action == "up":
            j = max(0, i - ITCH_COLS)
        elif action == "down":
            j = min(len(games) - 1, i + ITCH_COLS)
        elif action == "confirm":
            self.open_itch_game(games[i])
            return
        else:
            return
        self.itch_sel = j
        r = j // ITCH_COLS
        if r < self.itch_row:
            self.itch_row = r
        elif r >= self.itch_row + 2:
            self.itch_row = r - 1

    def itch_tile_cover(self, g):
        cpath = g.get("cover_path") or g.get("cover_file")
        if isinstance(cpath, str) and cpath:
            return {"image": "file://" + cpath if not cpath.startswith("file://") else cpath,
                    "backdrop": "", "title": "#ffffff", "bg": "#161820"}
        return covers.cover(g.get("id") or str(g.get("itch_id") or ""))

    def itch_view(self):
        if self.screen != "itch":
            return {}
        games = self.itch_active_games()
        sel = max(0, min(self.itch_sel, len(games) - 1)) if games else 0
        tiles = []
        installed_ids = {g["id"] for g in self.games if g.get("state") == "installed"}
        for g in games:
            gid = g.get("id") or ""
            inst = gid in installed_ids or bool(g.get("installed"))
            badge = "Installed" if inst else (g.get("price_text") if g.get("purchase_required") else (g.get("runtime_label") or ""))
            tone = "ok" if inst else ("accent" if g.get("purchase_required") else "muted")
            tiles.append({
                "id": gid,
                "itch_id": g.get("itch_id"),
                "name": g.get("title") or "Untitled",
                "creator": g.get("creator") or "",
                "badge": badge,
                "tone": tone,
                "cover": self.itch_tile_cover(g),
                "price_text": g.get("price_text") or "Free",
                "purchase_required": bool(g.get("purchase_required")),
                "installed": inst,
            })
        loading = self.itch_picks_loading if self.itch_tab == "picks" else self.itch_lib_loading
        err = self.itch_picks_error if self.itch_tab == "picks" else self.itch_lib_error
        return {
            "tab": self.itch_tab,
            "linked": bool(self.itch_acct.get("linked")),
            "username": (self.itch_acct.get("user") or {}).get("username") or "",
            "loading": loading,
            "error": err or "",
            "focus": sel,
            "row": self.itch_row,
            "cols": ITCH_COLS,
            "games": tiles,
            "collections_count": len(self.itch_lib_collections),
        }

    # ── Opening an itch.io game on GamePage ──
    def open_itch_game(self, summary):
        gid = summary.get("id")
        existing = self.game_rec(gid) if gid else None
        if existing is not None:
            self.itch_preview = None
            self.page_from = "itch"
            self.open_game(gid)
            return
        self.page_from = "itch"
        self.page = gid
        self.itch_preview = dict(summary)
        self.itch_preview_loading = True
        self.page_rec = {
            "id": gid,
            "name": summary.get("title") or "Untitled game",
            "creator": summary.get("creator"),
            "description": summary.get("short_text"),
            "url": summary.get("page_url"),
            "state": "itch_preview",
            "size": summary.get("upload_size"),
            "cover_file": summary.get("cover_path"),
            "runtime": summary.get("runtime"),
            "adapter": summary.get("adapter"),
            "source": {"kind": "itch", "game_id": summary.get("itch_id"), "page_url": summary.get("page_url")},
        }
        self.page_sel = None
        self.page_idx = 0
        self.set_screen("game")
        self.sup.send(cmd="itch_game_info", game_id=summary.get("itch_id"), game={
            "id": summary.get("itch_id"),
            "title": summary.get("title"),
            "url": summary.get("page_url"),
            "short_text": summary.get("short_text"),
            "cover_url": summary.get("cover_url"),
            "min_price": summary.get("min_price") or 0,
        })

    # ── QR Modal (Get on itch.io purchase poll + View on itch.io attribution) ──
    def open_itch_versions(self, title, versions, request):
        self.itch_modal_seq += 1
        self.itch_modal = {"kind": "versions", "seq": self.itch_modal_seq, "title": title,
                           "versions": versions, "index": 0, "request": request}

    def send_itch_version(self, request):
        if request["cmd"] == "add":
            self.send_add(**request)
            return
        if request["cmd"] == "download":
            sent = self.send_game_cmd("download", request["id"], version=request["version"])
        else:
            sent = self.sup.send(**request)
        if not sent:
            self.say("The console isn't answering. Try again in a moment.")

    def confirm_itch_version(self, request, title, warn, picker=None):
        if warn:
            self.confirm = {"cmd": "itch_web_warn", "id": request.get("game_id") or request.get("id"),
                            "name": title or "this game", "request": request, "version_picker": picker}
        else:
            self.send_itch_version(request)

    def open_itch_purchase_modal(self, game):
        self.itch_modal_seq += 1
        seq = self.itch_modal_seq
        self.itch_modal = {
            "kind": "purchase",
            "seq": seq,
            "game": dict(game),
            "checking": False,
            "status": "Scan with your phone to buy or claim on itch.io.",
        }
        self._schedule_purchase_poll(seq)

    def open_itch_page_modal(self, game):
        self.itch_modal_seq += 1
        self.itch_modal = {
            "kind": "page",
            "seq": self.itch_modal_seq,
            "game": dict(game),
            "checking": False,
            "status": "Scan to view this game's page on itch.io.",
        }

    def close_itch_modal(self):
        self.itch_modal = None
        self.itch_modal_seq += 1

    def _schedule_purchase_poll(self, seq):
        def tick():
            m = self.itch_modal
            if not m or m.get("kind") != "purchase" or m.get("seq") != seq:
                return
            now = self.clock()
            if m.get("checking") and (now - (m.get("checking_since") or 0.0)) >= 12.0:
                m["checking"] = False
            if not m.get("checking"):
                m["checking"] = True
                m["checking_since"] = now
                igid = (m.get("game") or {}).get("itch_id") or ((m.get("game") or {}).get("source") or {}).get("game_id")
                if igid:
                    if not self.sup.send(cmd="itch_check_ownership", game_id=igid):
                        m["checking"] = False
            self._schedule_purchase_poll(seq)

        self.timer(PURCHASE_POLL_S, tick)

    def press_itch_modal(self, action):
        m = self.itch_modal
        if not m:
            return
        if action == "back":
            return self.close_itch_modal()
        if m["kind"] == "versions":
            if not m["versions"]:
                return
            if action in ("up", "down"):
                m["index"] = max(0, min(len(m["versions"]) - 1, m["index"] + (1 if action == "down" else -1)))
            elif action == "confirm":
                choice = m["versions"][m["index"]]
                version = {k: choice[k] for k in ("upload_id", "adapter", "member") if k in choice}
                request = {**m["request"], "version": version}
                self.close_itch_modal()
                self.confirm_itch_version(request, m["title"], choice.get("needs_gamepad_warning"), m)
            return
        if action == "confirm" and m.get("kind") == "purchase":
            igid = (m.get("game") or {}).get("itch_id") or ((m.get("game") or {}).get("source") or {}).get("game_id")
            if igid:
                m["checking"] = True
                m["checking_since"] = self.clock()
                m["status"] = "Checking your itch.io account..."
                if not self.sup.send(cmd="itch_check_ownership", game_id=igid):
                    m["checking"] = False
                    m["status"] = "The console isn't answering."

    def itch_modal_view(self):
        m = self.itch_modal
        if not m or not self.at_screens():
            return {}
        if m["kind"] == "versions":
            return {"kind": "versions", "versions": m["versions"], "index": m["index"]}
        g = m.get("game") or {}
        url = g.get("page_url") or g.get("url") or ""
        return {
            "kind": m["kind"],
            "title": g.get("title") or g.get("name") or "itch.io",
            "price": g.get("price_text") or "",
            "url": url,
            "qr": safe_qr(url),
            "checking": bool(m.get("checking")),
            "status": m.get("status") or "",
            "primary": "Check now" if m["kind"] == "purchase" else "",
        }

    # ── Supervisor reply/event handlers ──
    def on_itch_sup(self, msg):
        ev, rt = msg.get("event"), msg.get("reply_to")
        if msg.get("error") == "choose_version" and msg.get("versions"):
            gid = msg["id"]
            if rt == "download":
                self.replied("download")
            if msg.get("profile") and self.profile and msg["profile"] != self.profile:
                return True
            if rt == "add":
                self.add_pending = None
                if self.screen != "add" or not self.kb or self.kb.value() != self.add_url:
                    return True
                request = {"cmd": "add", "url": self.add_url}
            elif rt == "update_game":
                if self.screen != "game" or self.page != gid:
                    return True
                request = {"cmd": rt, "id": gid}
            elif rt == "download":
                if self.screen not in ("home", "all", "game") or (self.screen == "game" and self.page != gid):
                    return True
                request = {"cmd": rt, "id": gid}
            elif rt == "itch_add":
                if self.screen != "game" or self.page != gid:
                    return True
                request = {"cmd": rt, "game_id": msg["game_id"]}
                if self.itch_preview and self.itch_preview.get("page_url"):
                    request["page_url"] = self.itch_preview["page_url"]
            else:
                return False
            if self.confirm is not None:
                return True
            self.open_itch_versions(msg.get("title"), msg["versions"], request)
            return True
        if ev == "itch_auth":
            ev_prof = msg.get("profile")
            cur_prof = (self.current() or {}).get("id")
            if ev_prof and cur_prof and ev_prof != cur_prof:
                return True
            st = msg.get("state")
            self.itch_auth_state = dict(msg)
            if st == "authorized":
                self.itch_acct = {"linked": True, "profile": msg.get("profile"), "user": msg.get("user")}
                who = (msg.get("user") or {}).get("username") or "itch.io"
                self.say(f"Linked itch.io account (@{who}).")
                if self.screen == "itchauth":
                    self.return_from_itch_auth()
                    if self.itch_auth_from == "itch":
                        self.fetch_itch_tab(force=True)
            elif st == "signed_out":
                self.itch_acct = {"linked": False, "profile": msg.get("profile"), "user": None}
                self.itch_lib_games = []
                self.itch_lib_collections = []
            return True

        if rt == "itch_status":
            if msg.get("ok") and msg.get("profile") in (None, self.profile):
                self.itch_acct = dict(msg)
                if isinstance(msg.get("auth"), dict) and msg["auth"].get("state") not in (None, "idle"):
                    self.itch_auth_state = dict(msg["auth"])
            return True

        if rt == "itch_auth_start":
            if self.screen != "itchauth" or self.itch_auth_state.get("state") == "idle":
                if msg.get("ok") and isinstance(msg.get("auth"), dict):
                    self.sup.send(cmd="itch_auth_cancel")
                return True
            if msg.get("ok"):
                if isinstance(msg.get("auth"), dict):
                    self.itch_auth_state = dict(msg["auth"])
                elif msg.get("linked"):
                    self.itch_acct = dict(msg)
                    self.itch_auth_state = {"state": "authorized", "user": msg.get("user")}
                    if self.screen == "itchauth":
                        self.return_from_itch_auth()
            else:
                self.itch_auth_state = {"state": "error", "detail": msg.get("detail") or msg.get("error") or "Sign-in failed."}
            return True

        if rt == "itch_sign_out":
            if msg.get("ok"):
                self.itch_acct = {"linked": False, "profile": msg.get("profile"), "user": None}
                self.itch_lib_games = []
                self.say("Signed out of itch.io. Installed games stay playable offline.")
            return True

        if rt == "itch_picks":
            self.itch_picks_loading = False
            if msg.get("ok"):
                self.itch_picks = list(msg.get("collections") or [])
                self.itch_picks_error = None
            else:
                self.itch_picks_error = msg.get("detail") or msg.get("error") or "Couldn't load Couchmix Picks."
            return True

        if rt == "itch_library":
            reply_prof = msg.get("profile")
            cur_prof = (self.current() or {}).get("id")
            if reply_prof and cur_prof and reply_prof != cur_prof:
                return True
            self.itch_lib_loading = False
            if msg.get("ok"):
                self.itch_lib_games = list(msg.get("games") or [])
                self.itch_lib_collections = list(msg.get("collections") or [])
                self.itch_lib_error = None
            else:
                self.itch_lib_error = msg.get("detail") or msg.get("error") or "Couldn't load your itch.io library."
            return True

        if rt == "itch_game_info":
            self.itch_preview_loading = False
            if msg.get("ok") and isinstance(msg.get("game"), dict):
                g = msg["game"]
                if self.itch_preview and self.itch_preview.get("itch_id") == g.get("itch_id"):
                    self.itch_preview = dict(g)
                    if self.page_rec and self.page_rec.get("state") == "itch_preview":
                        self.page_rec.update(
                            name=g.get("title") or self.page_rec.get("name"),
                            creator=g.get("creator") or self.page_rec.get("creator"),
                            description=g.get("short_text") or self.page_rec.get("description"),
                            size=g.get("upload_size"),
                            cover_file=g.get("cover_path") or self.page_rec.get("cover_file"),
                            runtime=g.get("runtime"),
                            adapter=g.get("adapter"),
                        )
            return True

        if rt == "itch_check_ownership":
            m = self.itch_modal
            if m and m.get("kind") == "purchase":
                g = m.get("game") or {}
                modal_igid = g.get("itch_id") or (g.get("source") or {}).get("game_id")
                reply_igid = msg.get("game_id")
                if reply_igid is not None and modal_igid is not None and int(reply_igid) != int(modal_igid):
                    return True
                m["checking"] = False
                if msg.get("ok") and msg.get("owned"):
                    self.close_itch_modal()
                    self.say(f"Purchase detected for {g.get('title') or g.get('name') or 'game'}.")
                    if modal_igid:
                        self.sup.send(cmd="itch_add", game_id=modal_igid, page_url=g.get("page_url") or g.get("url"))
                elif not msg.get("ok"):
                    m["status"] = msg.get("detail") or "Couldn't check ownership yet."
                else:
                    m["status"] = "Waiting for purchase on itch.io..."
            return True

        if rt == "itch_add":
            if msg.get("ok"):
                gid = msg.get("id")
                self.itch_preview = None
                if gid:
                    self.page = gid
                    self.refresh_library()
                    self.send_game_cmd("game", gid)
            else:
                err = msg.get("error")
                if err == "not_linked":
                    self.open_itch_auth(back_to=self.screen)
                elif err == "purchase_required" and self.itch_preview:
                    self.open_itch_purchase_modal(self.itch_preview)
                else:
                    self.say(msg.get("detail") or err or "Couldn't add that itch.io game.")
            return True

        if rt in ("itch_check_updates", "update_game"):
            if rt == "itch_check_updates":
                if msg.get("ok"):
                    n = len(msg.get("updates") or [])
                    failed = int(msg.get("failed") or 0)
                    if n:
                        self.say("Update available.")
                    elif failed:
                        self.say("Couldn't check all games for updates.")
                    else:
                        self.say("Everything is up to date.")
                    self.refresh_library()
                    if self.screen == "game" and self.page:
                        self.send_game_cmd("game", self.page)
                else:
                    self.say(msg.get("detail") or "Couldn't check for updates.")
            elif not msg.get("ok"):
                self.say(msg.get("detail") or "Couldn't start the update.")
            return True

        return False
