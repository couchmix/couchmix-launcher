"""Steam account, download and store interactions presented by the launcher."""

from functools import lru_cache

from . import library_ui as lib
from . import qr


STEAM_NOTICE = "Downloads the official Steam client from Valve, subject to the Steam Subscriber Agreement."
TRANSFERRING = ("downloading", "updating")
TRANSFER_LABELS = {"downloading": "Downloading", "updating": "Updating", "paused": "Download paused",
                   "uninstalling": "Uninstalling", "queued": "Download queued"}


def steam_id(gid):
    if not isinstance(gid, str):
        return False
    prefix, _, appid = gid.partition(":")
    return prefix == "steam" and appid.isascii() and appid.isdecimal() and 0 < len(appid) <= 10 and int(appid) > 0


@lru_cache(maxsize=32)
def store_qr(gid):
    url = f"https://store.steampowered.com/app/{gid[6:]}/"
    return qr.encode(url)


def progress(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1:
        return float(value)
    return -1.0


def controller_ready(rec):
    return (rec.get("id", "").startswith(("builtin:", "dev:")) or rec.get("controller_support") == "full"
            or rec.get("deck_rating") == "verified")


def requires_mouse_keyboard(rec):
    return rec.get("controller_support") == "none"


def transfer_label(state, rec):
    if state == "paused" and rec.get("fully_installed"):
        return "Update paused"
    return TRANSFER_LABELS.get(state)


def steam_management_actions(rec):
    state = rec.get("state")
    actions = []
    if state == "paused":
        actions.append(("Resume update" if rec.get("fully_installed") else "Resume download", "steam_install"))
    if state in ("installed", "paused", "queued", *TRANSFERRING):
        actions.append(("Uninstall", "remove"))
    return actions


class SteamScreens:
    def init_steam(self):
        self.steam_account = {}
        self.steam_session = False
        self.steam_consent = False
        self.steam_bootstrap = "unavailable"
        self.steam_handoff = None
        self.steam_prompt = False
        self.steam_progress = None
        self.steam_download_progress = None
        self.steam_library_scope = "pending"
        self.steam_pending = None
        self.steam_error = ""
        self.steam_free = {}
        self.steam_history = {}
        self.install_queue = []

    def account_name(self):
        if self.steam_account.get("signed_in") is False:
            return None
        return self.steam_account.get("persona_name") or self.steam_account.get("account_name")

    def clear_steam_history(self, *, account_changed=False):
        self.steam_history.clear()
        retained = []
        for game in self.games:
            if steam_id(game["id"]):
                if account_changed and game.get("state") == "not_installed":
                    continue
                game = dict(game, playtime_s=0, last_played=None, play_count=0)
            retained.append(game)
        self.games = lib.sort_games(retained)
        if "game" in self.pending:
            self.pending["game"] = [None if steam_id(gid) else gid for gid in self.pending["game"]]
        if steam_id(self.page):
            fresh = self.library_record(self.page)
            if fresh:
                self.page_rec = fresh
            else:
                self.close_game()
        if self.confirm and steam_id(self.confirm.get("id")):
            self.confirm = None

    def steam_snapshot(self, msg):
        previous_pending = self.steam_pending
        if "steam_account" in msg:
            previous = self.steam_account
            self.steam_account = msg["steam_account"] or {}
            if not isinstance(self.steam_account, dict):
                self.steam_account = {}
            if previous and (self.steam_account.get("steamid64") != previous.get("steamid64")
                             or self.steam_account.get("signed_in") != previous.get("signed_in")
                             or self.steam_account.get("account_name") != previous.get("account_name")):
                self.install_queue.clear()
                self.clear_steam_history(account_changed=True)
        for name in ("steam_session", "steam_consent", "steam_bootstrap", "steam_handoff", "steam_pending", "steam_error",
                     "steam_progress", "steam_download_progress", "steam_prompt", "steam_library_scope"):
            if name in msg:
                setattr(self, name, msg[name])
        if (previous_pending != self.steam_pending and self.steam_pending in ("install", "remove")
                and self.screen in ("home", "all")):
            operation = "install" if self.steam_pending == "install" else "uninstall"
            self.say(f"Opening Steam’s {operation} confirmation… Press Home to cancel.")

    def steam_send(self, cmd, **fields):
        if not self.sup.send(cmd=cmd, **fields):
            self.say("Lost contact with the console. Try again in a moment.")

    def steam_account_choices(self):
        """Status and actions shared by the setup step and Settings."""
        account = self.account_name()
        if self.steam_pending and not self.steam_handoff:
            return "Waiting for Steam… Press Home to cancel.", []
        if self.steam_handoff == "link":
            return "Finish signing in with Steam. Press Home to return.", []
        if self.steam_handoff == "sign_out":
            return "Choose Sign out in Steam. Press Home to cancel.", []
        if not self.steam_consent:
            if not self.online():
                return "Connect to the internet to link your Steam library.", [("wifi", "Set up Wi-Fi")]
            return STEAM_NOTICE, [("consent", "Accept and download")]
        if account:
            ready = sum(steam_id(g["id"]) and g.get("state") == "installed" for g in self.games)
            line = f"Signed in as {account} · {lib.plural(ready, 'game')} ready"
            if self.steam_library_scope == "installed_only":
                line += ". Library shows only installed games until Steam supplies your account’s licenses."
                if self.steam_history:
                    line += " Your Steam play history appears in Most Played."
            return line, [("refresh", "Refresh library"), ("sign_out", "Sign out")]
        if self.steam_bootstrap in ("starting", "downloading"):
            if self.steam_bootstrap == "starting":
                return "Starting Steam…", []
            fraction = progress(self.steam_download_progress)
            return f"Downloading Steam from Valve · {fraction:.0%}" if fraction >= 0 else "Downloading Steam from Valve…", []
        if not self.online():
            return "Connect to the internet to sign in to Steam.", [("wifi", "Set up Wi-Fi")]
        if self.steam_bootstrap == "failed":
            return self.steam_error or "Steam could not finish starting.", [("retry", "Try again")]
        return "Not signed in", [("link", "Sign in to Steam")]

    def setupsteam_choices(self):
        line, actions = self.steam_account_choices()
        if self.account_name() and self.steam_consent and not (self.steam_handoff or self.steam_pending):
            return line, [("next", "Continue")]
        if self.steam_handoff or self.steam_pending:
            return line, [("cancel", "Cancel")]
        if self.steam_bootstrap in ("starting", "downloading") and self.steam_consent:
            return line, [("next", "Continue setup")]
        return line, actions + [("next", "Skip")]

    def setupsteam_view(self):
        if self.screen != "setupsteam":
            return {}
        line, actions = self.setupsteam_choices()
        return {"title": "Link your Steam library", "line": self.safe_text(line, 400),
                "buttons": [label for _, label in actions], "focus": min(self.setup_sel, len(actions) - 1)}

    def press_setupsteam(self, action):
        _, choices = self.setupsteam_choices()
        self.setup_sel = min(self.setup_sel, len(choices) - 1)
        if action in ("left", "right", "up", "down"):
            offset = 1 if action in ("right", "down") else -1
            self.setup_sel = max(0, min(len(choices) - 1, self.setup_sel + offset))
        elif action == "back":
            self.setup_back()
        elif action == "confirm":
            self.steam_account_action(choices[self.setup_sel][0])

    def steam_groups(self):
        line, choices = self.steam_account_choices()
        rows = [self.setting_row("action", label, act=("steam", key)) for key, label in choices]
        status = f"Signed in as {self.account_name()}" if self.account_name() else "Not signed in"
        note = line.removeprefix(status + " · ") if line != status else ""
        if self.account_name() and self.steam_consent and not (self.steam_pending or self.steam_handoff):
            if self.steam_library_scope == "pending":
                note += ". Waiting for Steam’s library data."
            elif self.steam_library_scope == "owned":
                available = sum(steam_id(g["id"]) and g.get("state") == "not_installed" for g in self.games)
                if available:
                    note += f" · {lib.plural(available, 'game')} available to install"
        mouse_keyboard = self.setting_row("choice", "Show games that require a mouse and keyboard",
                                          "" if self.show_mouse_keyboard_games else "Off",
                                          ("show_mouse_keyboard_games",), check=self.show_mouse_keyboard_games)
        return [self.setting_group(status, rows, note),
                self.setting_group("Library", [mouse_keyboard],
                                   "Installed games are always available in Library → Installed.")]

    def steam_account_action(self, choice):
        if choice == "next":
            self.setup_go("profile")
        elif choice == "wifi":
            if self.setup:
                self.setup["step"], self.setup["wifi_skipped"] = "wifi", False
                self.setup_show()
            else:
                self.open_settings("network")
        elif choice in ("consent", "retry"):
            self.steam_send("steam_bootstrap", consent=True)
        elif choice == "sign_out":
            self.confirm = {"cmd": "steam_sign_out", "id": "", "name": self.account_name()}
        elif choice in ("refresh", "link", "cancel"):
            self.steam_send({"refresh": "steam_refresh", "link": "steam_link", "cancel": "steam_link_cancel"}[choice])

    def queue_label(self):
        count = len(self.install_queue)
        word = "game" if count == 1 else "games"
        return f"Install {count} queued {word}"

    def steam_page_actions(self, rec):
        state = rec.get("state")
        if state in ("history_only", "store"):
            return []
        actions = []
        if state == "installed":
            actions = [("Update & Play" if rec.get("update_needed") else "Play", "play")]
        elif state == "not_installed":
            actions = [("Install now", "steam_install")]
            if self.page in self.install_queue:
                actions.append(("Remove from install queue", "steam_dequeue"))
            else:
                actions.append(("Add to install queue", "steam_queue"))
        actions.extend(steam_management_actions(rec))
        if self.install_queue:
            actions.append((self.queue_label(), "steam_install_queue"))
        return actions

    def steam_game_action(self, cmd):
        if cmd == "steam_queue" and (self.page_rec or {}).get("state") == "not_installed":
            if len(self.install_queue) >= 256:
                self.say("Install the queued games before adding more.")
            elif self.page not in self.install_queue:
                self.install_queue.append(self.page)
        elif cmd == "steam_dequeue":
            self.install_queue.remove(self.page)
        elif cmd in ("steam_install", "steam_install_queue"):
            ids = list(self.install_queue) if cmd == "steam_install_queue" else [self.page]
            self.ask_steam_install(ids)

    def ask_steam_install(self, ids):
        warnings = []
        for gid in ids:
            rec = self.game_rec(gid) or {}
            if rec.get("state") == "not_installed" and requires_mouse_keyboard(rec):
                warnings.append(self.name_of(gid))
        if warnings:
            self.confirm = {"cmd": "steam_install", "id": ids[0], "ids": ids, "name": ", ".join(warnings)}
        else:
            self.submit_steam_install(ids)

    def submit_steam_install(self, ids):
        ids = [gid for gid in ids if (self.game_rec(gid) or {}).get("state") in ("not_installed", "paused")]
        if ids:
            self.steam_send("install", **({"id": ids[0]} if len(ids) == 1 else {"ids": ids}))

    def steam_error_dialog(self, reason):
        if reason in ("steam_auth_required", "steam_consent_required", "steam_offline"):
            self.confirm = {"cmd": reason, "id": ""}
            return True
        return False

    def steam_dialog_words(self, c):
        cmd = c["cmd"]
        if cmd == "steam_sign_out":
            return {"kind": "confirm", "title": f"Sign out of Steam as {c['name']}?",
                    "body": "Choose Sign out in Steam. Press Home to cancel.", "yes": "Continue", "no": "Cancel"}
        if cmd == "steam_install":
            return {"kind": "confirm", "title": "This game may require a mouse and keyboard. Install anyway?"
                    if len(c["ids"]) == 1 else "Some queued games may require a mouse and keyboard. Install anyway?",
                    "body": self.safe_text(c["name"], 300), "yes": "Install anyway", "no": "Cancel"}
        if cmd == "steam_offline":
            return {"kind": "confirm", "title": "Steam needs an internet connection",
                    "body": "Connect to the internet to continue.", "yes": "Set up Wi-Fi", "no": "Cancel"}
        return {"kind": "confirm", "title": "Link your Steam library", "body": "Link your Steam account in Settings to continue.",
                "yes": "Steam settings", "no": "Cancel"}

    def answer_steam_dialog(self, c):
        cmd = c["cmd"]
        if cmd == "steam_install":
            self.submit_steam_install(c["ids"])
        elif cmd == "steam_sign_out":
            self.steam_send(cmd)
        elif cmd == "steam_offline":
            self.steam_account_action("wifi")
        elif self.setup:
            self.setup_go("steam")
        else:
            self.open_settings("steam")
