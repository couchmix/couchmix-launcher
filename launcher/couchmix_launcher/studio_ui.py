"""TV screens & supervisor IPC for controller-native AI game creation, dynamic remixing, AI accounts, and Popular catalog.

AI accounts (Settings > AI Accounts): the phone QR links any of them (the
companion page); on the TV, each linked account has Unlink, and Use ... for
builds when another one builds games. Google Antigravity also signs in on
the TV (mode "ai_signin"): studio_link_start downloads agy first if it has
to (the setup's install progress, in "studio" events), then shows Google's
link as a QR, and the code the Antigravity page gives is typed on the add
screen's keyboard (kb_target "ai_code", osk's CODE keys) and sent with
studio_link_complete. A wrong code is said under the field, and the sign-in
waits for another. B cancels a sign-in that's running (studio_link_cancel).

Two of these commands, studio_set_active_provider (Use ... for builds) and
studio_link_cancel, are ones store doesn't have yet: their "unknown
command" reply is taken in its stead. A cancel then goes as studio_unlink
of Google Antigravity while it isn't linked (auth.unlink stops its sign-ins
first, and there's nothing of it to remove), so the sign-in gives the
studio back at once rather than in 5 minutes; a switch says how to do it
by unlinking. The link the TV shows comes from an empty
studio_link_complete, which the console answers once the session ends or
20 s on: it's asked as soon as T3 starts the sign-in, and the screen says
the link can take that long.
Unlinking Google Antigravity signs out through T3, which can take two
minutes: its row says so meanwhile, and nothing waits for it.
"""

import urllib.parse

from . import landrop
from . import library_ui as lib
from . import osk

AG = "antigravity"
PROVIDER_LABELS = {"claude": "Claude", "codex": "OpenAI Codex", "openrouter": "OpenRouter",
                   AG: "Google Antigravity"}
# Short enough to sit beside "AI Accounts" in Settings' sections.
PROVIDER_SHORT = {AG: "Antigravity"}
SIGNIN_WAIT_S = 30.0  # studio_link_start answers within about 8 s
# studio_link_complete with a code: the console waits up to 20 s for T3 to
# take it, then up to 20 s more for the answer.
CODE_WAIT_S = 50.0
# Signing out of Google Antigravity goes through T3: up to about 2 minutes.
UNLINK_WAIT_S = 150.0
SWITCH_WAIT_S = 20.0  # studio_set_active_provider answers at once
NO_ANSWER = "The console isn't answering."
AI_ROWS_SHOWN = 5  # Settings > AI Accounts' rows in view at once, scrolled to the focus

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
    "studio_busy": "The studio is busy (a game is being built, or an AI account set up). Try again soon.",
    "not_linked": "That AI account isn't linked yet.",
    "no_such_session": "That sign-in has ended. Start it again.",
}
# What an older supervisor says to a command it doesn't have.
UNSUPPORTED = "This console's software can't do that yet. Update it, then try again."


def studio_error(msg, default):
    """The sentence for a failed studio or catalog reply."""
    code = str(msg.get("error") or "")
    if code in ("removed_by_catalog", "parent_removed", "removed"):
        return REMOVED_BY_CATALOG
    if code.startswith("unknown command"):
        return UNSUPPORTED
    return str(msg.get("detail") or STUDIO_ERRORS.get(code) or code or default)


def install_text(inst, label=PROVIDER_LABELS[AG]):
    """An agy install's progress, as T3 reports it (no total size):
    "Downloading Google Antigravity 1.4.2… 45 MB"."""
    inst = inst if isinstance(inst, dict) else {}
    ver = inst.get("version") if isinstance(inst.get("version"), str) else ""
    ver = f" {ver[:24]}" if ver else ""
    phase = inst.get("phase")
    try:
        mb = max(0, int(inst.get("downloaded_bytes") or 0)) >> 20
    except (TypeError, ValueError):
        mb = 0
    if phase == "downloading":
        return f"Downloading {label}{ver}\u2026 {mb} MB"
    if phase == "extracting":
        return f"Unpacking {label}{ver}\u2026"
    if phase == "verifying":
        return f"Checking {label}{ver}\u2026"
    return f"Getting {label} ready\u2026"


def short_url(url):
    """A sign-in link as the TV can show it: its host and the start of
    its path (the QR has it whole)."""
    try:
        u = urllib.parse.urlsplit(url or "")
    except ValueError:
        return ""
    if not u.hostname:
        return ""
    path = u.path if len(u.path) <= 24 else u.path[:23] + "\u2026"
    more = "\u2026" if (u.query or u.fragment) and not path.endswith("\u2026") else ""
    return f"{u.hostname}{path}{more}"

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
        # The TV's Google Antigravity sign-in (_new_login), or None. Kept
        # apart from studio_screen: it goes on while the code keyboard is up.
        self.ai_login = None
        # Unlinks sent, oldest first: [(provider, when)].
        self.ai_unlinking = []
        self.ai_switching = None  # studio_set_active_provider's provider, until it answers
        self._switch_seq = 0
        # The console said it has no studio_set_active_provider.
        self.ai_switch_unsupported = False
        # studio_unlinks sent to stop a sign-in (no studio_link_cancel): their replies say nothing.
        self._qr_memo = ("", {"size": 0, "modules": []})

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
        lg = self.ai_login
        if lg and lg["state"] in ("starting", "pending"):
            lg.update(state="failed", error="Lost touch with the console.", peek=False, checking=False)
        self.ai_unlinking.clear()
        self.ai_switching = None
        self.ai_switch_unsupported = False  # another supervisor may come up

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

        # Google Antigravity's TV sign-in: open_ai_signin has started it.
        if mode == "ai_signin":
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

        # ── Google Antigravity's TV sign-in ──
        if mode == "ai_signin":
            return self.press_ai_signin(action)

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
        prov_label = self.provider_label(active_prov) if linked and active_prov else ""
        ai_line = f"Builds with {prov_label}" if prov_label else ""

        if mode == "ai_signin":
            return self.ai_signin_view(linked, active_prov, prov_label)

        if mode == "ai_auth":
            return {
                "viewKind": "qr",
                "mode": "ai_auth",
                "heading": "Connect an AI account",
                "subtitle": "One-time setup: scan with your phone to link Claude, OpenAI Codex, Google Antigravity, "
                            "or OpenRouter.",
                "active": active,
                "starting": bool(st.get("starting")),
                "url": url,
                "qr": self.qr_for(url) if active and url else {"size": 0, "modules": []},
                "error": self.safe_text(st.get("error") or "", 300),
                "linked": linked,
                "activeProvider": active_prov,
                "providerLabel": prov_label,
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
                "providerLabel": prov_label,
                "aiLine": ai_line,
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
            "providerLabel": prov_label,
            # Who builds, and who thinks of the cards.
            "aiLine": "  \u00b7  ".join(x for x in (
                ai_line, f"Ideas by {self.safe_text(wiz.get('model'), 40)}" if wiz.get("model") else "") if x),
            "job": {},
            "steps": [],
        }

    def ai_section_detail(self):
        if self.studio_state.get("linked"):
            prov = self.studio_state.get("active_provider") or ""
            label = PROVIDER_SHORT.get(prov) or self.provider_label(prov) if prov else ""
            return f"{label} linked" if label else "Linked"
        return "Not linked"

    # ── AI accounts ──
    def provider_rows(self):
        provs = [p for p in self.studio_state.get("providers") or [] if isinstance(p, dict) and p.get("id")]
        return provs or [
            {"id": "claude", "label": "Claude", "linked": False, "detail": "Not linked"},
            {"id": "codex", "label": "OpenAI Codex", "linked": False, "detail": "Not linked"},
            {"id": "openrouter", "label": "OpenRouter", "linked": False, "detail": "Not linked"},
            {"id": AG, "label": PROVIDER_LABELS[AG], "linked": False, "detail": "Not linked",
             "supports_cli_login": True, "t3_managed": True, "signed_in": False},
        ]

    def provider_row(self, pid):
        return next((p for p in self.provider_rows() if p.get("id") == pid), {})

    def provider_label(self, pid):
        label = self.provider_row(pid).get("label")
        return self.safe_text(label if isinstance(label, str) and label else PROVIDER_LABELS.get(pid, pid), 40)

    def ai_setup(self, pid=AG):
        """A T3-managed provider's setup: {installed, phase, session_id,
        install...}, or None."""
        setup = self.provider_row(pid).get("setup")
        if not isinstance(setup, dict) and pid == AG:
            setup = self.studio_state.get("antigravity")
        return setup if isinstance(setup, dict) else None

    def setup_text(self, pid=AG):
        """What a T3-managed provider's running install or sign-in is doing
        ("Downloading Google Antigravity 1.4.2… 45 MB"), or ""."""
        setup = self.ai_setup(pid)
        if not setup or not setup.get("session_id"):
            return ""
        label = self.provider_label(pid)
        phase = setup.get("phase")
        if phase == "installing":
            return install_text(setup.get("install"), label)
        return {"preparing": f"Getting {label} ready\u2026", "starting": "Starting Google sign-in\u2026",
                "waiting": "Waiting for Google sign-in\u2026",
                "verifying": "Checking your Google account\u2026"}.get(phase, f"Setting up {label}\u2026")

    def ai_account_rows(self, p, active):
        """A provider's rows: Sign in (Google Antigravity, not signed in),
        Use for builds (linked, another builds), Unlink (linked), or its
        name and Not linked."""
        R = self.setting_row
        pid = p["id"]
        label = self.provider_label(pid)
        linked = bool(p.get("linked"))
        if any(x == pid for x, _ in self.ai_unlinking):
            return [R("action", f"Unlinking {label}\u2026",
                      detail="Up to 2 minutes" if p.get("t3_managed") else "", act=("ai_unlink", pid))]
        rows = []
        if p.get("t3_managed") and p.get("supports_cli_login") and not p.get("signed_in"):
            busy = self.setup_text(pid)
            idle = "Not signed in" if linked else self.safe_text(p.get("detail") or "Not linked", 120)
            if p.get("cli_available") is False:
                idle = "Needs T3 on this console"
            rows.append(R("action", f"Sign in to {label}", detail=busy or idle, act=("ai_signin", pid)))
        if linked and pid != active:
            detail = ""
            if self.ai_switching == pid:
                detail = "Switching\u2026"
            elif self.ai_switch_unsupported and active:
                detail = f"Unlink {self.provider_label(active)} to use it"
            rows.append(R("action", f"Use {label} for builds", detail=detail, act=("ai_use", pid)))
        if linked:
            rows.append(R("action", f"Unlink {label}", detail=self.safe_text(p.get("detail") or "Linked", 120),
                          act=("ai_unlink", pid)))
        if not rows:
            rows.append(R("info", label, detail=self.safe_text(p.get("detail") or "Not linked", 120)))
        return rows

    def ai_groups(self):
        R, G = self.setting_row, self.setting_group
        active = self.studio_state.get("active_provider") if self.studio_state.get("linked") else None
        account_rows = [R("action", "Connect AI account with phone", detail="One-time QR", act=("ai_link",))]
        for p in self.provider_rows():
            account_rows += self.ai_account_rows(p, active)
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
              note="Sign-ins stay on this console, never shared with games.",
              window=AI_ROWS_SHOWN),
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
            self.ai_login_sync()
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
                self.ai_login_sync()
            return True

        if rt == "studio_link_start":
            self.on_link_start(msg)
            return True

        if rt == "studio_link_complete":
            self.on_link_complete(msg)
            return True

        if rt == "studio_link_cancel":
            self.on_link_cancelled(msg)
            return True

        if rt == "studio_unlink":
            self.on_unlinked(msg)
            return True

        if rt == "studio_set_active_provider":
            self.on_switched(msg)
            return True

        if rt == "studio_link_key":
            if msg.get("ok"):
                self._apply_studio_status(msg)
            else:
                self.say(self.safe_text(studio_error(msg, "Couldn't update AI account."), 120))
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
        for k in ("linked", "active_provider", "providers", "antigravity", "templates", "active_job",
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

    def qr_for(self, url):
        """url's QR, encoded once: a Google sign-in link is a version 20
        or so, and the views are made again on every event."""
        if self._qr_memo[0] != url:
            self._qr_memo = (url, landrop.safe_qr(url))
        return self._qr_memo[1]

    # ── Use for builds, Unlink ──
    def use_provider(self, pid):
        if self.ai_switching:
            self.say("Switching AI accounts…")
            return
        if not self.sup.send(cmd="studio_set_active_provider", provider=pid):
            self.say(NO_ANSWER)
            return
        self.ai_switching = pid
        self._switch_seq += 1
        seq = self._switch_seq
        self.timer(SWITCH_WAIT_S, lambda: self.switch_timeout(seq))

    def switch_timeout(self, seq):
        if self.ai_switching and seq == self._switch_seq:
            self.ai_switching = None
            self.say("The console didn't answer. Try again in a moment.")

    def on_switched(self, msg):
        pid, self.ai_switching = self.ai_switching, None
        self._switch_seq += 1  # its timer has nothing to do now
        if msg.get("ok"):
            self.ai_switch_unsupported = False
            self._apply_studio_status(msg)
            now = msg.get("active_provider") or pid
            if now:
                self.say(f"Builds now use {self.provider_label(now)}.")
        elif str(msg.get("error") or "").startswith("unknown command"):
            # store has no studio_set_active_provider yet: builds go to
            # whichever linked account is left when the active one is unlinked.
            self.ai_switch_unsupported = True
            active = self.studio_state.get("active_provider") if self.studio_state.get("linked") else None
            if pid and active and active != pid:
                self.say(f"This console can't switch AI accounts yet. Unlink {self.provider_label(active)} "
                         f"to build with {self.provider_label(pid)}.")
            else:
                self.say("This console can't switch AI accounts yet.")
        else:
            self.say(self.safe_text(studio_error(msg, "Couldn't switch AI accounts."), 120))

    def unlink_provider(self, pid):
        """Unlink, answered later: Google Antigravity signs out through T3
        first (up to 2 minutes). Its row says so meanwhile."""
        label = self.provider_label(pid)
        if any(x == pid for x, _ in self.ai_unlinking):
            self.say(f"Still unlinking {label}…")
            return
        if not self.sup.send(cmd="studio_unlink", provider=pid):
            self.say(NO_ANSWER)
            return
        sent = self.clock()
        self.ai_unlinking.append((pid, sent))
        self.timer(UNLINK_WAIT_S, lambda: self.unlink_timeout(pid, sent))
        if self.provider_row(pid).get("signed_in"):
            self.say(f"Signing out of {label}. It can take up to 2 minutes.")

    def unlink_timeout(self, pid, sent):
        if (pid, sent) in self.ai_unlinking:
            self.ai_unlinking.remove((pid, sent))
            self.say(f"The console didn't answer about {self.provider_label(pid)}. Check it in a moment.")

    def on_unlinked(self, msg):
        """studio_unlink's reply, which doesn't say whose: the oldest
        unlink whose account the reply has unlinked, else the oldest (a
        sign-in's cancel's, when none matches, says nothing)."""
        provs = {p.get("id"): p for p in msg.get("providers") or [] if isinstance(p, dict)}
        entry = next((e for e in self.ai_unlinking if e[0] in provs and not provs[e[0]].get("linked")), None)
        if entry is None and self.ai_unlinking:
            entry = self.ai_unlinking[0]
        if entry is not None:
            self.ai_unlinking.remove(entry)
        label = self.provider_label(entry[0]) if entry else "AI account"
        if msg.get("ok"):
            self._apply_studio_status(msg)
            self.say(f"{label} unlinked.")
        else:
            self.say(self.safe_text(studio_error(msg, f"Couldn't unlink {label}."), 120))

    # ── Google Antigravity's TV sign-in ──
    @staticmethod
    def _new_login(pid, back_to):
        return {"provider": pid, "back_to": back_to, "session_id": None, "kind": "sign_in",
                # starting (studio_link_start sent), pending, linked, failed or cancelled
                "state": "starting", "phase": "preparing", "auth_url": "", "needs_code": False,
                "instructions": "", "message": "", "error": "", "code_error": "", "install": None,
                "peek": False,  # an empty studio_link_complete in flight: it answers with the session
                "checking": False,  # a code in flight
                "cancel_on_reply": False, "seq": 0, "announced": False}

    def open_ai_signin(self, pid=AG, back_to=None):
        """Settings' Sign in to Google Antigravity: its sign-in screen, on
        the sign-in that's running, else a new one."""
        lg = self.ai_login
        back = back_to or (lg or {}).get("back_to") or "settings"
        if not (lg and lg["provider"] == pid and lg["state"] in ("starting", "pending")):
            lg = self.ai_login = self._new_login(pid, back)
            self.show_ai_signin()
            self.send_link_start()
        else:
            self.show_ai_signin()

    def show_ai_signin(self):
        lg = self.ai_login
        self.open_studio(mode="ai_signin", back_to=lg["back_to"] if lg else "settings")

    def send_link_start(self):
        lg = self.ai_login
        lg.update(state="starting", session_id=None, phase="preparing", auth_url="", needs_code=False,
                  instructions="", message="", error="", code_error="", install=None, peek=False,
                  checking=False, cancel_on_reply=False, announced=False)
        lg["seq"] += 1
        seq = lg["seq"]
        if not self.sup.send(cmd="studio_link_start", provider=lg["provider"]):
            lg.update(state="failed", error=NO_ANSWER)
            return
        self.log("ai_signin_start", provider=lg["provider"])
        self.timer(SIGNIN_WAIT_S, lambda: self.link_start_timeout(seq))

    def link_start_timeout(self, seq):
        lg = self.ai_login
        if lg and lg["seq"] == seq and lg["state"] == "starting":
            lg.update(state="failed", error="The console didn't answer. Try again.")

    def take_session(self, msg):
        """A session's fields from a studio_link_* reply."""
        lg = self.ai_login
        for k in ("session_id", "kind", "phase", "needs_code", "instructions", "message", "error", "code_error",
                  "install"):
            if k in msg:
                lg[k] = msg[k]
        url = msg.get("auth_url")
        if isinstance(url, str) and (url or msg.get("state") != "pending"):
            lg["auth_url"] = url

    def on_link_start(self, msg):
        lg = self.ai_login
        if not lg or msg.get("provider") not in (None, lg["provider"]):
            return
        if lg["cancel_on_reply"]:
            # B before it answered: the sign-in it started stops now.
            lg["cancel_on_reply"] = False
            if msg.get("ok") and msg.get("session_id") and msg.get("state") == "pending":
                self.send_link_cancel(msg["session_id"])
            return
        if lg["state"] != "starting":
            return
        if not msg.get("ok"):
            # A build running ("A game is being built right now…"), no T3, ...
            lg.update(state="failed", error=self.safe_text(studio_error(msg, "Couldn't start the sign-in."), 300))
            return
        self.take_session(msg)
        state = msg.get("state") or "pending"
        if state == "linked":
            return self.login_done("linked")
        if state == "failed":
            return self.login_done("failed", msg.get("error") or msg.get("detail") or "")
        lg["state"] = "pending"
        # What's happened since it answered (it may have ended already).
        self.sup.send(cmd="studio_status")

    def ai_login_sync(self):
        """The running sign-in, from a "studio" event's setup: its phase and
        install progress; the link, when the session has one and the TV
        doesn't (the setup leaves it out); and its end."""
        lg = self.ai_login
        if not lg or lg["state"] not in ("starting", "pending"):
            return
        p = self.provider_row(lg["provider"])
        setup = self.ai_setup(lg["provider"])
        if setup is None:
            return
        sid = setup.get("session_id")
        if lg["state"] == "starting":
            if sid:  # for the screen, till the reply names it
                lg["phase"] = setup.get("phase") or lg["phase"]
                lg["install"] = setup.get("install") or lg["install"]
            return
        if sid and sid == lg["session_id"]:
            lg["phase"] = setup.get("phase") or lg["phase"]
            if isinstance(setup.get("install"), dict):
                lg["install"] = setup["install"]
            if "auth_url" in setup:
                # The setup carries the running session's link and prompt.
                self.take_session(setup)
            if lg["phase"] in ("starting", "waiting") and not lg["auth_url"]:
                self.peek_login()
            return
        if sid:
            # Another sign-in took its place (the phone's): this screen follows it.
            lg.update(session_id=sid, phase=setup.get("phase") or "preparing", auth_url="", needs_code=False,
                      install=setup.get("install"), code_error="", instructions="", peek=False)
            if "auth_url" in setup:
                self.take_session(setup)
            if lg["phase"] in ("starting", "waiting") and not lg["auth_url"]:
                self.peek_login()
            return
        if p.get("signed_in"):
            return self.login_done("linked")
        self.peek_login()  # it ended: how?

    def peek_login(self):
        """studio_link_complete with no code: the session as it is now (an
        empty code never waits). Asked when the setup in a "studio" event
        has no link yet, or the session has ended (how?)."""
        lg = self.ai_login
        if lg["peek"] or not lg["session_id"]:
            return
        lg["peek"] = self.sup.send(cmd="studio_link_complete", session_id=lg["session_id"], code="")

    def on_link_complete(self, msg):
        auth = msg.get("auth")
        if isinstance(auth, dict):
            self._apply_studio_status(auth)
        lg = self.ai_login
        if not lg or lg["state"] not in ("starting", "pending"):
            return
        if not msg.get("session_id") or msg.get("session_id") != lg["session_id"]:
            if msg.get("error") == "no_such_session" and (lg["peek"] or lg["checking"]):
                lg["peek"] = lg["checking"] = False
                self.login_done("failed", studio_error(msg, "That sign-in has ended. Start it again."))
            return
        checking = lg["checking"]
        lg["peek"] = lg["checking"] = False
        self.take_session(msg)
        state = msg.get("state")
        if state == "linked":
            return self.login_done("linked")
        if state == "failed":
            return self.login_done("failed", msg.get("error") or msg.get("detail") or "")
        on_kb = self.screen == "add" and self.kb_target == "ai_code"
        if checking and on_kb:
            self.add_pending = None
            if lg["code_error"]:
                self.add_error = self.safe_text(lg["code_error"], 200)  # under the field: type it again
            else:
                self.leave_code_kb()  # still checking: the sign-in screen says so
        self.ai_login_sync()

    def login_done(self, state, error=""):
        lg = self.ai_login
        lg.update(state=state, peek=False, checking=False)
        if state == "failed":
            lg["error"] = self.safe_text(error or "The sign-in didn't finish.", 300)
        elif not lg["announced"]:
            lg["announced"] = True
            self.say(f"Signed in to {self.provider_label(lg['provider'])}.")
        self.log("ai_signin_end", provider=lg["provider"], state=state)
        if self.screen == "add" and self.kb_target == "ai_code":
            self.leave_code_kb()

    def cancel_login(self):
        """B on the sign-in screen: the sign-in stops (its download, if
        that's where it is, with it)."""
        lg = self.ai_login
        if lg["state"] == "starting":
            lg["cancel_on_reply"] = True
        elif lg["state"] == "pending" and lg["session_id"]:
            self.send_link_cancel(lg["session_id"])
        lg.update(state="cancelled", peek=False, checking=False)
        self.log("ai_signin_cancel", provider=lg["provider"])

    def send_link_cancel(self, sid):
        self.sup.send(cmd="studio_link_cancel", session_id=sid)

    def on_link_cancelled(self, msg):
        """studio_link_cancel's reply. An older console without it: the
        sign-in ends on its own (T3's 5-minute limit)."""
        if msg.get("ok") or msg.get("error") == "no_such_session":
            return
        if str(msg.get("error") or "").startswith("unknown command"):
            self.say("The sign-in stops on its own in a few minutes.")
            return
        self.say(self.safe_text(studio_error(msg, "Couldn't stop the sign-in."), 120))

    def press_ai_signin(self, action):
        lg = self.ai_login or {}
        state = lg.get("state")
        if action == "back":
            if state in ("starting", "pending"):
                self.cancel_login()
            return self.close_studio()
        if action == "confirm":
            if state == "pending" and lg.get("auth_url"):
                self.open_code_kb()
            elif state in ("failed", "cancelled"):
                self.send_link_start()
            elif state == "linked":
                self.close_studio()

    # The code, on the add screen's keyboard.
    def open_code_kb(self):
        self.kb = osk.Keyboard("", code=True)
        self.kb_target = "ai_code"
        self.add_restored = False
        self.add_error = None
        self.add_pending = None
        self.add_opened = self.clock()
        self.set_screen("add")

    def submit_ai_code(self):
        kb, lg = self.kb, self.ai_login
        if not kb.ready():
            self.add_error = "Type the code first."
            return
        if not lg or lg["state"] != "pending" or not lg["session_id"]:
            self.add_error = "This sign-in has ended. Press B to start again."
            return
        code = kb.value()
        if not self.sup.send(cmd="studio_link_complete", session_id=lg["session_id"], code=code):
            self.add_error = NO_ANSWER
            return
        self.log("ai_code_submit", chars=len(code))  # never the code itself
        lg.update(checking=True, code_error="")
        self.add_error = None
        sent = self.add_pending = self.clock()
        self.timer(CODE_WAIT_S, lambda: self.add_timeout(sent))

    def leave_code_kb(self):
        """B on the code keyboard, or its sign-in over: back to the sign-in screen."""
        self.kb = None
        self.kb_target = "game"
        self.add_pending = None
        self.add_error = None
        if self.ai_login:
            self.show_ai_signin()
        else:
            self.set_screen("settings")

    def code_kb_view(self):
        """The add screen's words while it takes a sign-in code."""
        kb, lg = self.kb, self.ai_login or {}
        url_asked = "address" in str(lg.get("instructions") or "")
        if self.add_pending:
            note, tone = "Checking the code…", "busy"
        elif self.add_error:
            note, tone = self.add_error, "bad"
        elif kb.shift:
            note, tone = "Shift is on: letters are capitals.", "accent"
        elif not (kb.inputs or kb.typed or kb.pasted):
            note, tone = "Then press Start, or Sign in. B goes back to the QR.", "dim"
        else:
            note, tone = "", "dim"
        return {"note": note, "tone": tone, "heading": "Google sign-in code", "layout": "code",
                "caption": "Type the address the Antigravity page ended on." if url_asked else
                           "Type the code the Antigravity page shows after you sign in with Google."}

    def ai_signin_view(self, linked, active_prov, prov_label):
        lg = self.ai_login or self._new_login(AG, "settings")
        pid = lg["provider"]
        label = self.provider_label(pid)
        state, phase = lg["state"], lg["phase"]
        url = lg["auth_url"] if state == "pending" and isinstance(lg["auth_url"], str) else ""
        detail, busy = "", state == "starting" or (state == "pending" and not url)
        if state == "linked":
            status = f"Signed in to {label}"
            detail = self.safe_text(self.provider_row(pid).get("detail") or "Signed in with Google", 200)
            hint = "A Done  ·  B Back"
        elif state == "failed":
            status, detail = "Couldn't sign in", lg["error"]
            hint = "A Try again  ·  B Back"
        elif state == "cancelled":
            status, hint = "Sign-in cancelled", "A Start again  ·  B Back"
        elif phase == "installing":
            status = install_text(lg["install"], label)
            detail = "Only the first time: it can take a few minutes."
            hint = "B Cancel"
        elif phase == "waiting" and url:
            status = "Scan with your phone to sign in with Google"
            detail = ("Then press A and type the address the Antigravity page ended on."
                      if "address" in str(lg["instructions"] or "") else
                      "Then press A and type the code the Antigravity page shows.")
            hint = "A Enter the code  ·  B Cancel"
        elif phase == "waiting":
            status, hint = "Getting the Google sign-in link…", "B Cancel"
            detail = "It can take about 20 seconds."
        elif phase == "verifying":
            status, hint = "Checking your Google account…", "B Cancel"
        elif phase == "starting":
            status, hint = "Starting Google sign-in…", "B Cancel"
        else:
            status, hint = f"Getting {label} ready…", "B Cancel"
        return {
            "viewKind": "signin",
            "mode": "ai_signin",
            "heading": f"Sign in to {label}",
            "subtitle": "With your Google account. It stays on this console, away from games.",
            "state": state,
            "phase": phase or "",
            "status": self.safe_text(status, 120),
            "detail": self.safe_text(detail, 300),
            "busy": busy,
            "url": url,
            "shortUrl": short_url(url),
            "qr": self.qr_for(url) if url else {"size": 0, "modules": []},
            "codeError": self.safe_text(lg["code_error"] or "", 200) if state == "pending" else "",
            # The phone's way, the same sign-in.
            "tip": ("Or from your phone: Connect AI account with phone, in Settings › AI Accounts."
                    if state in ("starting", "pending") else ""),
            "hint": hint,
            "linked": linked,
            "activeProvider": active_prov,
            "providerLabel": prov_label,
            "job": {},
            "steps": [],
        }
