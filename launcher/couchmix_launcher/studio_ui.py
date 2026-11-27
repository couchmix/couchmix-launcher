"""TV screens & supervisor IPC for controller-native AI game creation, dynamic remixing, AI accounts, and Popular catalog."""

from . import landrop
from . import library_ui as lib

BUILD_STEPS = (
    ("designing", "Design game"),
    ("coding", "Write Godot scripts"),
    ("verifying", "Self-test on console"),
    ("ready", "Ready to play"),
)
_STAGE_ORDER = {
    "queued": 0,
    "designing": 0,
    "coding": 1,
    "verifying": 2,
    "fixing": 2,
    "packaging": 2,
    "installing": 2,
    "ready": 3,
}
# A build that has ended without a game: failed, cancelled, or parked (a
# game launched while it ran, on a low-RAM console).
ENDED_STAGES = ("failed", "cancelled", "parked")
REMOVED_BY_CATALOG = "Removed by the catalog"
PARKED_MESSAGE = "Paused while a game runs \u2014 press Build again after you quit."
# What the supervisor's studio and catalog error codes mean, when its reply
# has no detail of its own.
STUDIO_ERRORS = {
    "studio_parked": PARKED_MESSAGE,
    "bad_template": "Pick one of the console's starter templates.",
    "removed_by_catalog": REMOVED_BY_CATALOG,
    "parent_removed": REMOVED_BY_CATALOG,
    "removed": REMOVED_BY_CATALOG,
    "downloading": "The game is still downloading. Try again once it's in.",
    "catalog_insecure": "The catalog's address must start with https://.",
    "catalog_unconfigured": "No catalog server is set up on this console.",
    "catalog_unreachable": "Couldn't reach the catalog. Check the network.",
    "bad_url": "That isn't a web address (http:// or https://).",
}


def studio_error(msg, default):
    """The sentence for a failed studio or catalog reply."""
    code = str(msg.get("error") or "")
    if code in ("removed_by_catalog", "parent_removed", "removed"):
        return REMOVED_BY_CATALOG
    return str(msg.get("detail") or STUDIO_ERRORS.get(code) or code or default)

CREATE_STEP_LABELS = (
    ("genre", "1. Style"),
    ("look", "2. Look"),
    ("mechanics", "3. Twists"),
    ("pitch", "4. Build"),
)
REMIX_STEP_LABELS = (
    ("areas", "1. Pick Area"),
    ("changes", "2. Mix It Up"),
)
PLAYER_CYCLE = (2, 4, 1)
# The spec's 1-3 tailored mutations per remix, stacked across areas.
MAX_REMIX_CHANGES = 3


def _empty_studio_screen():
    return {
        "mode": "create",
        "game_id": "",
        "game_name": "",
        "project_id": "",
        "catalog_id": "",
        "source_pending": False,
        "active": False,
        "starting": False,
        "url": "",
        "error": "",
    }


def _empty_wizard():
    return {
        "step": "genre",
        "req_id": 0,
        "loading": False,
        "heading": "",
        "subtitle": "",
        "allow_multi": False,
        "max_select": 1,
        "options": [],
        "focus": 0,
        "selected_ids": [],
        "selections": {},
        "stacked_changes": [],
        "shuffle": 0,
        "players": 2,
        "source": "",
        "model": "",
        "building": False,
        # The build this screen started: the job before it (stale_job_id)
        # and, once the supervisor answers, its own (job_id).
        "stale_job_id": None,
        "job_id": None,
        "error": "",
    }


def _dedup_changes(changes):
    out, seen = [], set()
    for c in changes:
        if isinstance(c, dict) and c.get("id") not in seen:
            out.append(c)
            seen.add(c.get("id"))
    return out


def _compile_create_prompt(selections, pitch, players):
    sel = selections or {}
    genre = sel.get("genre") or {}
    look = sel.get("look") or {}
    mechs = sel.get("mechanics") or []
    parts = []
    if pitch and pitch.get("prompt"):
        parts.append(str(pitch["prompt"]))
    else:
        g_name = genre.get("title") or "arcade game"
        l_name = look.get("title") or "stylized world"
        m_names = [m.get("title") for m in mechs if isinstance(m, dict) and m.get("title")]
        mech_str = f" featuring {', '.join(m_names)}" if m_names else ""
        parts.append(f"Build a {players}-player {g_name} set in a {l_name} world{mech_str}.")
    if genre.get("subtitle"):
        parts.append(f"Core loop: {genre['subtitle']}")
    if look.get("subtitle"):
        parts.append(f"Visual direction: {look['subtitle']}")
    for m in mechs:
        if isinstance(m, dict) and m.get("title"):
            parts.append(f"Twist — {m['title']}: {m.get('subtitle', '')}")
    parts.append("Tune for TV gamepads, smooth 60 FPS, clear HUD, juice, and instant restart.")
    return " ".join(p.strip() for p in parts if p and p.strip())


def _compile_remix_prompt(game_name, changes):
    picks = [c for c in (changes or []) if isinstance(c, dict) and c.get("title")]
    if not picks:
        return f"Mix up {game_name or 'this game'} with a fresh fun twist while keeping 60 FPS gamepad play."
    bullets = "; ".join(f"{c['title']} ({str(c.get('subtitle', '')).rstrip('.')})" for c in picks)
    return (
        f"Remix {game_name or 'this game'} with these changes: {bullets}. "
        "Keep controls snappy on gamepads, preserve smooth 60 FPS, and update the title slightly for this remix."
    )


class StudioScreen:
    """Mixin for Console handling controller-native AI Create/Mix-It-Up wizard, AI Accounts, and Popular Catalog."""

    def init_studio(self):
        self.studio_from = "home"
        self.studio_screen = _empty_studio_screen()
        self.studio_wizard = _empty_wizard()
        self._studio_req_seq = 0
        self.studio_state = {
            "linked": False,
            "active_provider": None,
            "providers": [],
            "templates": [],
            "active_job": None,
            "recent_projects": [],
            "parked": False,
            "catalog_configured": False,
            "catalog_url": "",
        }
        # catalog_config's reply: {catalog_url, source (flag, env, setting
        # or none), saved_url, configured, secure}.
        self.catalog_config = {}
        self.catalog_games = []
        self.catalog_page_rec = None
        # Why each catalog_install in flight was sent, in order: (intent,
        # catalog id, name), intent "play" (Download & Play) or "remix".
        self.catalog_intents = []

    def refresh_studio(self):
        if self.sup.up:
            self.sup.send(cmd="studio_status")
            self.sup.send(cmd="catalog_config")

    def refresh_catalog(self, sort="popular", query=""):
        if self.sup.up:
            self.sup.send(cmd="catalog_list", sort=sort, query=query)

    def on_studio_sup_down(self):
        st = self.studio_screen
        if st.get("active") or st.get("starting"):
            st["active"] = False
            st["starting"] = False
            st["error"] = "Lost touch with the console."
        if self.studio_wizard.get("loading"):
            self.studio_wizard["loading"] = False
            self.studio_wizard["error"] = "Lost touch with the console."
        self.catalog_intents.clear()  # their replies won't come now

    def studio_game_installed(self, gid):
        """The local library game is installed (a newer download event wins)."""
        rec = next((g for g in self.games if g.get("id") == gid), None)
        return bool(rec) and lib.state_of(rec, self.downloads.get(gid)) == "installed"

    def open_studio(self, mode="create", back_to=None, game_id="", game_name="", project_id="",
                    catalog_id=""):
        self.studio_from = back_to or (
            self.screen if self.screen in ("home", "shelves", "all", "game", "settings") else "home"
        )
        self.studio_screen = {
            "mode": mode,
            "game_id": str(game_id or ""),
            "game_name": str(game_name or ""),
            "project_id": str(project_id or ""),
            "catalog_id": str(catalog_id or ""),
            # A Popular game still downloading: its remix areas come again
            # from its own scripts once it's installed.
            "source_pending": bool(mode == "remix" and game_id and not self.studio_game_installed(game_id)),
            "active": False,
            "starting": False,
            "url": "",
            "error": "",
        }
        self.studio_wizard = _empty_wizard()
        self.set_screen("studio")
        self.refresh_studio()

        # One-time AI account linking still uses a phone QR / device-code flow.
        if mode == "ai_auth":
            self.studio_screen["starting"] = True
            ok = self.sup.send(
                cmd="lan_drop_start",
                mode="ai_auth",
                game_id="",
                game_name="",
                project_id="",
            )
            if not ok:
                self.studio_screen["starting"] = False
                self.studio_screen["error"] = "The console isn't answering."
            return

        # Create & Mix It Up run 100% natively on the TV controller — zero phone needed.
        if mode == "remix":
            self._request_wizard_step("areas", shuffle=0)
        else:
            self._request_wizard_step("genre", shuffle=0)

    def _request_wizard_step(self, step, *, shuffle=0):
        wiz = self.studio_wizard
        self._studio_req_seq += 1
        req_id = self._studio_req_seq
        wiz["step"] = step
        wiz["req_id"] = req_id
        wiz["loading"] = True
        wiz["shuffle"] = shuffle
        wiz["focus"] = 0
        wiz["selected_ids"] = []
        wiz["error"] = ""
        # The last step's cards aren't this step's: if this request fails,
        # nothing stale stays pickable, and the error shows.
        wiz["options"] = []
        wiz["allow_multi"] = False
        wiz["max_select"] = 1
        wiz["heading"] = ""
        wiz["subtitle"] = ""
        mode = self.studio_screen.get("mode") or "create"
        if mode == "remix":
            ok = self.sup.send(
                cmd="studio_remix_options",
                game_id=self.studio_screen.get("game_id") or "",
                game_name=self.studio_screen.get("game_name") or "",
                step=step,
                selections=wiz["selections"],
                shuffle=shuffle,
                req_id=req_id,
            )
        else:
            ok = self.sup.send(
                cmd="studio_options",
                step=step,
                selections=wiz["selections"],
                shuffle=shuffle,
                req_id=req_id,
            )
        if not ok:
            wiz["loading"] = False
            wiz["error"] = "The console isn't answering."

    def stop_studio_companion(self):
        st = self.studio_screen
        if st.get("active") or st.get("starting"):
            self.sup.send(cmd="lan_drop_stop")
        self.studio_screen = _empty_studio_screen()

    def close_studio(self):
        if self.studio_screen.get("mode") == "ai_auth":
            self.stop_studio_companion()
        self.set_screen(self.studio_from)

    def open_catalog_game(self, catalog_rec, back_to=None):
        """Open GamePage in preview mode for a Popular catalog game."""
        if not isinstance(catalog_rec, dict):
            return
        self.page_from = back_to or self.screen
        self.catalog_page_rec = dict(catalog_rec)
        cid = str(catalog_rec.get("id") or "")
        self.page = f"catalog:{cid}"
        self.page_rec = {
            "id": self.page,
            "_catalog": True,
            "catalog_id": cid,
            "name": catalog_rec.get("title") or "Untitled Game",
            "creator": catalog_rec.get("creator_name") or "Anonymous",
            "description": catalog_rec.get("description") or catalog_rec.get("prompt_summary") or "",
            "players": catalog_rec.get("players") or 1,
            "size": catalog_rec.get("size_bytes"),
            "parent_id": catalog_rec.get("parent_id"),
            "play_count": catalog_rec.get("play_count") or 0,
            "remix_count": catalog_rec.get("remix_count") or 0,
            "cmx_url": catalog_rec.get("cmx_url") or "",
            "state": "catalog",
        }
        self.page_sel = None
        self.page_idx = 0
        self.set_screen("game")

    def _start_create_build(self, pitch):
        wiz = self.studio_wizard
        genre = wiz["selections"].get("genre") or {}
        tpl = pitch.get("template") or genre.get("template") or "arena_3d"
        if tpl not in ("arena_3d", "arcade_2d", "party_4p"):
            tpl = "arena_3d"
        title = pitch.get("title") or "AI Game"
        players = int(wiz.get("players") or 2)
        prompt = _compile_create_prompt(wiz["selections"], pitch, players)
        self._begin_build(title)
        ok = self.sup.send(
            cmd="studio_create",
            title=title,
            template=tpl,
            players=players,
            prompt=prompt,
            auto_launch=True,
        )
        if not ok:
            wiz["building"] = False
            wiz["error"] = "The console isn't answering."

    def _start_remix_build(self, changes):
        wiz = self.studio_wizard
        st = self.studio_screen
        gname = st.get("game_name") or "Game"
        all_picks = _dedup_changes(list(wiz.get("stacked_changes") or []) + list(changes))[:MAX_REMIX_CHANGES]
        prompt = _compile_remix_prompt(gname, all_picks)
        suffix = all_picks[0]["title"].split()[0] if all_picks else "Remix"
        title = f"{gname} ({suffix} Mix)"[:60]
        self._begin_build(title)
        gid, cid = st.get("game_id") or "", st.get("catalog_id") or ""
        # A Popular game whose download hasn't finished: the supervisor
        # installs it from the catalog first, then remixes the local copy.
        target = {"catalog_id": cid} if cid and not self.studio_game_installed(gid) else {"game_id": gid}
        ok = self.sup.send(
            cmd="studio_remix",
            **target,
            title=title,
            players=int(wiz.get("players") or 2),
            prompt=prompt,
            auto_launch=True,
        )
        if not ok:
            wiz["building"] = False
            wiz["error"] = "The console isn't answering."

    def _begin_build(self, title):
        """The build screen for a build just asked for: until the
        supervisor answers, it shows this one queued, not the last job (a
        ready one would play the old game on A)."""
        wiz = self.studio_wizard
        prev = self.studio_state.get("active_job")
        wiz["stale_job_id"] = prev.get("job_id") if isinstance(prev, dict) else None
        wiz["job_id"] = None
        wiz["building"] = True
        wiz["error"] = ""
        self.studio_state["active_job"] = {
            "title": title,
            "stage": "queued",
            "message": "Starting Studio...",
            "progress": 0.02,
            "active": True,
        }

    def _job_is_current(self, job):
        """A job the build screen may show: while a build is up, only its
        own (or, before the reply names it, any but the one before it)."""
        wiz = self.studio_wizard
        if not wiz.get("building"):
            return True
        if not isinstance(job, dict):
            return False  # no job isn't this build's either
        if wiz.get("job_id"):
            return job.get("job_id") == wiz["job_id"]
        stale = wiz.get("stale_job_id")
        return not stale or job.get("job_id") != stale

    def _remix_pick_ids(self):
        wiz = self.studio_wizard
        ids = [c.get("id") for c in wiz.get("stacked_changes") or [] if isinstance(c, dict)]
        return ids + [i for i in wiz.get("selected_ids") or [] if i not in ids]

    def _selected_option_objects(self):
        wiz = self.studio_wizard
        by_id = {o["id"]: o for o in wiz.get("options") or [] if isinstance(o, dict) and o.get("id")}
        return [by_id[oid] for oid in wiz.get("selected_ids") or [] if oid in by_id]

    def _commit_multi_step(self):
        wiz = self.studio_wizard
        opts = wiz.get("options") or []
        picks = self._selected_option_objects()
        mode = self.studio_screen.get("mode") or "create"
        stacked = mode == "remix" and wiz.get("stacked_changes")
        if not picks and opts and not stacked:
            # Nothing toggled (and nothing stacked from another area): the
            # focused card is the pick.
            idx = min(wiz.get("focus", 0), len(opts) - 1)
            picks = [opts[idx]]
        if mode == "create" and wiz["step"] == "mechanics":
            wiz["selections"]["mechanics"] = picks
            self._request_wizard_step("pitch", shuffle=0)
        elif mode == "remix" and wiz["step"] == "changes":
            self._start_remix_build(picks)

    def press_studio(self, action):
        mode = self.studio_screen.get("mode") or "create"
        job = self.studio_state.get("active_job") or {}
        wiz = self.studio_wizard

        # ── One-time AI account QR screen ──
        if mode == "ai_auth":
            if action == "back":
                return self.close_studio()
            if action == "confirm" and not self.studio_screen.get("active") and not self.studio_screen.get("starting"):
                self.open_studio(mode="ai_auth", back_to=self.studio_from)
            return

        # ── Live build milestone screen ──
        if wiz.get("building"):
            if action == "back":
                if not job.get("active"):
                    wiz["building"] = False
                    return
                return self.close_studio()
            if action == "x" and job.get("active"):
                self.sup.send(cmd="studio_cancel", job_id=job.get("job_id"))
                return
            if action == "confirm":
                if job.get("stage") == "ready" and job.get("game_id"):
                    gid = job["game_id"]
                    self.set_screen("home")
                    self.start_play(gid)
                    return
                if not job.get("active") and not self.studio_state.get("linked"):
                    self.open_studio(mode="ai_auth", back_to=self.studio_from)
                    return
                if job.get("stage") in ENDED_STAGES:
                    wiz["building"] = False
            return

        # ── Controller-native dynamic options wizard ──
        if action == "back":
            if mode == "create":
                prev = {"pitch": "mechanics", "mechanics": "look", "look": "genre"}.get(wiz["step"])
                if prev:
                    self._request_wizard_step(prev, shuffle=0)
                    return
            elif mode == "remix" and wiz["step"] == "changes":
                # Keep any already-picked changes stacked when going back to pick another area!
                wiz["stacked_changes"] = _dedup_changes(
                    wiz["stacked_changes"] + self._selected_option_objects())[:MAX_REMIX_CHANGES]
                self._request_wizard_step("areas", shuffle=0)
                return
            return self.close_studio()

        if wiz.get("loading"):
            return

        opts = wiz.get("options") or []
        n = len(opts)
        allow_multi = bool(wiz.get("allow_multi"))
        cols = 3 if n > 3 else max(1, n)
        has_cta = allow_multi and n > 0
        focus = wiz.get("focus", 0)

        if action == "y":
            self._request_wizard_step(wiz["step"], shuffle=wiz.get("shuffle", 0) + 1)
            return

        if action == "x" and wiz["step"] in ("pitch", "changes"):
            cur = wiz.get("players", 2)
            idx = PLAYER_CYCLE.index(cur) if cur in PLAYER_CYCLE else 0
            wiz["players"] = PLAYER_CYCLE[(idx + 1) % len(PLAYER_CYCLE)]
            return

        if action == "start" and allow_multi and n > 0:
            self._commit_multi_step()
            return

        if action == "start" and mode == "remix" and wiz["step"] == "areas" and wiz.get("stacked_changes"):
            # Changes stacked from other areas build from here too.
            self._start_remix_build([])
            return

        if not n:
            if action == "confirm":
                self._request_wizard_step(wiz["step"], shuffle=wiz.get("shuffle", 0))
            return

        if action == "left":
            if focus < n and focus % cols > 0:
                wiz["focus"] = focus - 1
        elif action == "right":
            if focus < n and focus % cols < cols - 1 and focus + 1 < n:
                wiz["focus"] = focus + 1
        elif action == "up":
            if has_cta and focus == n:
                wiz["focus"] = n - 1
            elif focus >= cols:
                wiz["focus"] = focus - cols
        elif action == "down":
            if focus + cols < n:
                wiz["focus"] = focus + cols
            elif has_cta and focus < n:
                wiz["focus"] = n
        elif action == "confirm":
            if has_cta and focus == n:
                self._commit_multi_step()
                return
            chosen = opts[min(focus, n - 1)]
            if allow_multi:
                oid = chosen["id"]
                sels = list(wiz.get("selected_ids") or [])
                if oid in sels:
                    sels.remove(oid)
                else:
                    max_sel = max(1, int(wiz.get("max_select") or 2))
                    if mode == "remix":
                        stacked = {c.get("id") for c in wiz.get("stacked_changes") or [] if isinstance(c, dict)}
                        if oid in stacked:
                            # Picked on an earlier visit to this area: A unpicks it.
                            wiz["stacked_changes"] = [c for c in wiz["stacked_changes"] if c.get("id") != oid]
                            return
                        max_sel = min(max_sel, MAX_REMIX_CHANGES - len(stacked))
                        if max_sel <= 0:
                            self.say(f"A remix takes up to {MAX_REMIX_CHANGES} changes.")
                            return
                    if len(sels) >= max_sel:
                        sels.pop(0)
                    sels.append(oid)
                wiz["selected_ids"] = sels
                return
            if mode == "create":
                if wiz["step"] == "genre":
                    wiz["selections"] = {"genre": chosen}
                    self._request_wizard_step("look", shuffle=0)
                elif wiz["step"] == "look":
                    wiz["selections"]["look"] = chosen
                    self._request_wizard_step("mechanics", shuffle=0)
                elif wiz["step"] == "pitch":
                    self._start_create_build(chosen)
            elif mode == "remix" and wiz["step"] == "areas":
                wiz["selections"]["area"] = chosen
                self._request_wizard_step("changes", shuffle=0)

    def studio_view(self):
        if self.screen != "studio":
            return {}
        st = self.studio_screen
        wiz = self.studio_wizard
        mode = st.get("mode") or "create"
        url = st.get("url") if isinstance(st.get("url"), str) else ""
        active = bool(st.get("active"))
        job = self.studio_state.get("active_job") if isinstance(self.studio_state.get("active_job"), dict) else None
        linked = bool(self.studio_state.get("linked"))
        active_prov = str(self.studio_state.get("active_provider") or "")

        if mode == "ai_auth":
            return {
                "viewKind": "qr",
                "mode": "ai_auth",
                "heading": "Connect an AI account",
                "subtitle": "One-time setup: scan with your phone to link Claude, OpenAI Codex, or OpenRouter.",
                "active": active,
                "starting": bool(st.get("starting")),
                "url": url,
                "qr": landrop.safe_qr(url) if active and url else {"size": 0, "modules": []},
                "error": self.safe_text(st.get("error") or "", 300),
                "linked": linked,
                "activeProvider": active_prov,
                "job": {},
                "steps": [],
            }

        if wiz.get("building"):
            steps = []
            if job:
                stage = str(job.get("stage") or "queued")
                cur_idx = _STAGE_ORDER.get(stage, -1)
                failed = stage in ENDED_STAGES
                for idx, (key, label) in enumerate(BUILD_STEPS):
                    if stage == "ready":
                        state_tok = "done"
                    elif failed and idx == max(0, cur_idx):
                        state_tok = "bad"
                    elif cur_idx > idx:
                        state_tok = "done"
                    elif cur_idx == idx:
                        state_tok = "active"
                    else:
                        state_tok = "pending"
                    steps.append({"key": key, "label": label, "state": state_tok})
            return {
                "viewKind": "building",
                "mode": mode,
                "heading": "Building your remix" if mode == "remix" else "Building your game",
                "subtitle": self.safe_text((job or {}).get("title") or st.get("game_name") or "New Couchmix Game", 64),
                "linked": linked,
                "activeProvider": active_prov,
                "error": self.safe_text(wiz.get("error") or "", 300),
                "job": {
                    "title": self.safe_text((job or {}).get("title") or "", 100),
                    "stage": str((job or {}).get("stage") or "queued"),
                    "message": self.safe_text((job or {}).get("error") or (job or {}).get("message") or "Starting Studio...", 200),
                    "progress": float((job or {}).get("progress") or 0.08),
                    "active": bool((job or {}).get("active", True)),
                    "ready": (job or {}).get("stage") == "ready",
                    "failed": (job or {}).get("stage") in ENDED_STAGES or bool(wiz.get("error")),
                    "gameId": str((job or {}).get("game_id") or ""),
                },
                "steps": steps,
            }

        # Wizard view
        step_defs = REMIX_STEP_LABELS if mode == "remix" else CREATE_STEP_LABELS
        cur_step = wiz.get("step") or step_defs[0][0]
        cur_idx = next((i for i, (k, _) in enumerate(step_defs) if k == cur_step), 0)
        trail = [
            {"label": lbl, "state": "done" if i < cur_idx else ("active" if i == cur_idx else "pending")}
            for i, (_, lbl) in enumerate(step_defs)
        ]

        chips = []
        sel = wiz.get("selections") or {}
        if mode == "create":
            if sel.get("genre"):
                chips.append(self.safe_text(sel["genre"].get("title", ""), 28))
            if sel.get("look"):
                chips.append(self.safe_text(sel["look"].get("title", ""), 28))
            for m in sel.get("mechanics") or []:
                if isinstance(m, dict) and m.get("title"):
                    chips.append(self.safe_text(m["title"], 28))
        else:
            if st.get("game_name"):
                chips.append(self.safe_text(st["game_name"], 28))
            if sel.get("area"):
                chips.append(self.safe_text(sel["area"].get("title", ""), 28))
            for c in wiz.get("stacked_changes") or []:
                if isinstance(c, dict) and c.get("title"):
                    chips.append(self.safe_text(c["title"], 24))

        selected_set = set(wiz.get("selected_ids") or [])
        if mode == "remix":
            selected_set |= {c.get("id") for c in wiz.get("stacked_changes") or [] if isinstance(c, dict)}
        opts = []
        for idx, o in enumerate(wiz.get("options") or []):
            opts.append({
                "id": str(o.get("id") or idx),
                "title": self.safe_text(o.get("title") or "", 36),
                "subtitle": self.safe_text(o.get("subtitle") or "", 96),
                "tag": self.safe_text(o.get("tag") or "", 20),
                "selected": o.get("id") in selected_set,
                "focused": wiz.get("focus", 0) == idx,
            })

        allow_multi = bool(wiz.get("allow_multi"))
        cta_label = ""
        if allow_multi and opts:
            pick_n = len(self._remix_pick_ids()) if mode == "remix" else len(selected_set)
            if mode == "remix":
                cta_label = f"Build Remix ({pick_n} picked)" if pick_n else "Build Remix"
            else:
                cta_label = f"Continue ({pick_n} picked)" if pick_n else "Continue"

        players = int(wiz.get("players") or 2)
        if allow_multi:
            hint = f"A Toggle  ·  Start {cta_label}  ·  Y Shuffle  ·  B Back"
            if mode == "remix":
                hint = f"A Toggle  ·  X {players}P  ·  Start Build Remix  ·  Y More ideas  ·  B Back"
        elif cur_step == "pitch":
            hint = f"A Build & Play  ·  X {players} Players  ·  Y New pitches  ·  B Back"
        elif mode == "remix" and wiz.get("stacked_changes"):
            hint = (f"A Select  ·  Start Build Remix ({len(self._remix_pick_ids())} picked)"
                    "  ·  Y Shuffle ideas  ·  B Back")
        else:
            hint = "A Select  ·  Y Shuffle ideas  ·  B Back"

        return {
            "viewKind": "wizard",
            "mode": mode,
            "step": cur_step,
            "heading": self.safe_text(wiz.get("heading") or ("Mix it up" if mode == "remix" else "Make a game"), 60),
            "subtitle": self.safe_text(wiz.get("subtitle") or "", 120),
            "loading": bool(wiz.get("loading")),
            "error": self.safe_text(wiz.get("error") or "", 200),
            "trail": trail,
            "chips": chips,
            "options": opts,
            "columns": 3 if len(opts) > 3 else max(1, len(opts)),
            "allowMulti": allow_multi,
            "ctaLabel": cta_label,
            "ctaFocused": allow_multi and len(opts) > 0 and wiz.get("focus", 0) == len(opts),
            "players": players,
            "showPlayers": cur_step in ("pitch", "changes"),
            "source": str(wiz.get("source") or ""),
            "model": str(wiz.get("model") or ""),
            "hint": hint,
            "linked": linked,
            "activeProvider": active_prov,
            "job": {},
            "steps": [],
        }

    def ai_section_detail(self):
        if self.studio_state.get("linked"):
            prov = self.studio_state.get("active_provider") or ""
            label = next((p["label"] for p in self.studio_state.get("providers") or [] if p.get("id") == prov), prov)
            return f"{label} linked" if label else "Linked"
        return "Not linked"

    def ai_groups(self):
        R, G = self.setting_row, self.setting_group
        provs = self.studio_state.get("providers") or [
            {"id": "claude", "label": "Claude", "linked": False, "detail": "Not linked"},
            {"id": "codex", "label": "OpenAI Codex", "linked": False, "detail": "Not linked"},
            {"id": "openrouter", "label": "OpenRouter", "linked": False, "detail": "Not linked"},
        ]
        account_rows = [R("action", "Connect AI account with phone", detail="One-time QR", act=("ai_link",))]
        for p in provs:
            if p.get("linked"):
                account_rows.append(R(
                    "action", f"Unlink {p['label']}",
                    detail=p.get("detail") or "Linked",
                    act=("ai_unlink", p["id"]),
                ))
            else:
                account_rows.append(R("info", p["label"], detail=p.get("detail") or "Not linked"))
        cfg = self.catalog_config or {}
        cat_url = str(cfg.get("catalog_url") or self.studio_state.get("catalog_url") or "")
        configured = bool(cfg.get("configured", self.studio_state.get("catalog_configured")))
        cat_detail = self.safe_text(cat_url, 80) if configured and cat_url else "Local only"
        if configured and cfg and not cfg.get("secure", True):
            cat_detail += " (not secure)"
        cat_rows = [R("info", "Catalog server", detail=cat_detail)]
        source = str(cfg.get("source") or "")
        if source in ("flag", "env"):
            cat_rows.append(R("info", "Catalog address", detail="Set by this console's setup"))
        else:
            cat_rows.append(R("action", "Change catalog address" if cfg.get("saved_url") else "Set catalog address",
                              act=("catalog_url",)))
            if cfg.get("saved_url"):
                cat_rows.append(R("action", "Stop using this catalog", act=("catalog_url_clear",)))
        cat_rows.append(R("action", "Refresh popular games", act=("catalog_refresh",)))
        return [
            G("AI accounts", account_rows,
              note="Credentials stay on this console and are never shared with games; the AI builder runs sandboxed, "
                   "away from your files. "
                   "Fast models generate console menu options; your linked agent builds games."),
            G("Community catalog", cat_rows),
        ]

    def set_catalog_url(self, url):
        """Save the catalog's address (empty: none); the reply is
        catalog_config's shape, or bad_url."""
        if not self.sup.send(cmd="set_catalog_url", url=str(url or "")):
            return False
        return True

    def on_studio_sup(self, msg):
        ev, rt = msg.get("event"), msg.get("reply_to")

        if ev == "studio":
            self._apply_studio_status(msg)
            return True

        if ev == "studio_job":
            job = msg.get("job")
            if isinstance(job, dict):
                if self._job_is_current(job):
                    self.studio_state["active_job"] = dict(job)
                if job.get("stage") == "ready":
                    self.refresh_library()
                    self.say(f"{self.safe_text(job.get('title') or 'Your game', 40)} is ready to play!")
                elif job.get("stage") == "failed":
                    self.say(self.safe_text(job.get("error") or "Game build failed.", 120))
                elif job.get("stage") == "parked":
                    self.say(self.safe_text(job.get("message") or PARKED_MESSAGE, 120))
            return True

        if ev == "download" and msg.get("state") == "installed":
            st, wiz = self.studio_screen, self.studio_wizard
            if (self.screen == "studio" and st.get("source_pending") and st.get("game_id") == msg.get("id")):
                st["source_pending"] = False
                if wiz.get("step") == "areas" and not wiz.get("building"):
                    # Now the areas can come from the game's own scripts.
                    self._request_wizard_step("areas", shuffle=wiz.get("shuffle", 0))
            # The console's own download handling goes on.

        if ev == "studio_launch":
            gid = msg.get("game_id")
            if gid and self.state == "idle":
                if self.screen == "studio":
                    self.set_screen("home")
                self.refresh_library()
                self.start_play(gid)
            return True

        if rt in ("studio_options", "studio_remix_options"):
            wiz = self.studio_wizard
            req_id = msg.get("req_id")
            if req_id is not None and req_id != wiz.get("req_id"):
                return True
            wiz["loading"] = False
            if msg.get("ok"):
                wiz["heading"] = str(msg.get("heading") or wiz.get("heading") or "")
                wiz["subtitle"] = str(msg.get("subtitle") or "")
                wiz["allow_multi"] = bool(msg.get("allow_multi"))
                wiz["max_select"] = int(msg.get("max_select") or 1)
                wiz["options"] = [dict(o) for o in (msg.get("options") or []) if isinstance(o, dict)]
                wiz["source"] = str(msg.get("source") or "")
                wiz["model"] = str(msg.get("model") or "")
                wiz["focus"] = 0
                wiz["selected_ids"] = []
                wiz["error"] = ""
            else:
                wiz["error"] = studio_error(msg, "Couldn't load options.")
            return True

        if rt in ("studio_create", "studio_remix"):
            if msg.get("ok"):
                job = msg.get("job")
                if isinstance(job, dict):
                    self.studio_wizard["job_id"] = job.get("job_id")
                    # A newer event for it may have come first.
                    cur = self.studio_state.get("active_job") or {}
                    if not (job.get("job_id") and cur.get("job_id") == job.get("job_id")):
                        self.studio_state["active_job"] = dict(job)
                self.studio_wizard["building"] = True
                self.studio_wizard["error"] = ""
            else:
                err = studio_error(msg, "Couldn't start build.")
                self.studio_wizard["building"] = True
                self.studio_wizard["error"] = err
                self.studio_state["active_job"] = {
                    "title": self.studio_screen.get("game_name") or "New Game",
                    "stage": "failed",
                    "message": err,
                    "progress": 1.0,
                    "active": False,
                    "error": err,
                }
                self.say(self.safe_text(err, 120))
            return True

        if rt == "studio_status":
            if msg.get("ok"):
                self._apply_studio_status(msg)
            return True

        if rt in ("studio_link_key", "studio_link_complete", "studio_unlink"):
            if msg.get("ok"):
                self._apply_studio_status(msg)
                if rt == "studio_unlink":
                    self.say("AI account unlinked.")
            else:
                self.say(self.safe_text(msg.get("detail") or msg.get("error") or "Couldn't update AI account.", 120))
            return True

        if rt in ("catalog_config", "set_catalog_url"):
            if msg.get("ok"):
                self.catalog_config = {k: msg.get(k) for k in
                                       ("catalog_url", "source", "saved_url", "configured", "secure")}
                self.studio_state["catalog_configured"] = bool(msg.get("configured"))
                self.studio_state["catalog_url"] = str(msg.get("catalog_url") or "")
                if rt == "set_catalog_url":
                    self.on_catalog_url_set(msg)
                    self.refresh_catalog()
            elif rt == "set_catalog_url":
                self.on_catalog_url_set(msg)
            return True

        if rt == "catalog_list":
            if msg.get("ok"):
                self.studio_state["catalog_configured"] = bool(msg.get("configured", False))
                self.catalog_games = [dict(g) for g in (msg.get("games") or []) if isinstance(g, dict)]
            return True

        if rt == "catalog_publish":
            if msg.get("ok"):
                g = msg.get("game") or {}
                self.say(f"Published {self.safe_text(g.get('title') or 'game', 40)} to the catalog!")
                self.refresh_library()
                self.refresh_catalog()
            else:
                self.say(self.safe_text(studio_error(msg, "Couldn't publish game."), 140))
            return True

        if rt == "catalog_install":
            intent, cid, name = self.catalog_intents.pop(0) if self.catalog_intents else ("play", "", "")
            if msg.get("ok"):
                self.refresh_library()
                # The LOCAL library id: never the catalog's.
                gid = msg.get("game_id") or msg.get("id")
                here = self.screen == "game" and (not cid or self.page == f"catalog:{cid}")
                if intent == "remix":
                    if gid and here and self.state == "idle":
                        self.open_studio(mode="remix", back_to=self.page_from, game_id=gid,
                                         game_name=name, catalog_id=cid)
                    if gid and not self.studio_game_installed(gid):
                        self.say("Downloading from catalog…")
                else:
                    # Download & Play: the supervisor starts it once it's in.
                    if gid and here and self.state == "idle":
                        self.open_game(gid)
                    if not (gid and self.studio_game_installed(gid)):
                        self.say("Downloading from catalog…")
            else:
                self.say(self.safe_text(studio_error(msg, "Couldn't download game."), 140))
            return True

        if rt == "catalog_report":
            if msg.get("ok"):
                self.say("Reported game to the catalog.")
            else:
                self.say("Couldn't send report.")
            return True

        # Handle lan_drop_* events & replies while on the one-time AI Account QR screen.
        if self.screen == "studio" and self.studio_screen.get("mode") == "ai_auth":
            if ev == "lan_drop":
                self._apply_studio_qr_payload(msg)
                return True
            if rt == "lan_drop_start":
                self.studio_screen["starting"] = False
                if msg.get("ok"):
                    self._apply_studio_qr_payload(msg)
                    self.studio_screen["error"] = ""
                else:
                    self.studio_screen["active"] = False
                    self.studio_screen["error"] = str(msg.get("detail") or msg.get("error") or "Couldn't start setup link.")
                return True
            if rt == "lan_drop_stop":
                self.studio_screen["active"] = False
                self.studio_screen["starting"] = False
                return True
            if rt == "lan_drop_status" and msg.get("ok"):
                self._apply_studio_qr_payload(msg)
                return True

        return False

    def _apply_studio_status(self, msg):
        for k in ("linked", "active_provider", "providers", "templates", "active_job",
                  "recent_projects", "parked", "catalog_configured", "catalog_url"):
            if k in msg:
                if k == "active_job" and not self._job_is_current(msg[k]):
                    continue  # the job before this build's
                self.studio_state[k] = msg[k]

    def _apply_studio_qr_payload(self, msg):
        st = self.studio_screen
        if "active" in msg:
            st["active"] = bool(msg["active"])
        if isinstance(msg.get("url"), str):
            st["url"] = msg["url"]
        if not st["active"] and not msg.get("url"):
            st["url"] = ""
