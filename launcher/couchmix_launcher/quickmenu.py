"""Controller navigation and settings for the drawer over a suspended game."""

from .steam_ui import steam_id

HUD_MODES = {"off": "Off", "fps": "FPS", "detailed": "Detailed"}
FPS_LIMITS = (0, 30, 40, 60, 90, 120)
BUTTONS = ("a", "b", "x", "y", "lb", "rb", "ls", "rs", "back", "start")
SWAPS = {"swap_face_ab": ("a", "b"), "swap_face_xy": ("x", "y")}
PRESETS = {"Standard": {}, "Swapped face buttons": {"swap_face_ab": True, "swap_face_xy": True},
           "Inverted camera": {"invert_ry": True}}
QUICK_PICKERS = ("refresh", "fps_limit", "hud_mode", "preset", "mapping")
ROWS_SHOWN = 10
# couchmix-system rolls a trial back after 15 seconds.
MODE_REPLY_TIMEOUT_S = 16


def hud_mode(value):
    return value if isinstance(value, str) and value in HUD_MODES else "off"


def clean_remap(value):
    """Keep supported settings. An empty map always means the defaults."""
    value = value if isinstance(value, dict) else {}
    remap = {key: True for key in (*SWAPS, "invert_ly", "invert_ry") if value.get(key) is True}
    buttons = value.get("buttons")
    if isinstance(buttons, dict):
        valid = {src: dst for src, dst in buttons.items() if src in BUTTONS and dst in BUTTONS}
        if valid:
            remap["buttons"] = valid
    return remap


def preset_for(remap):
    return next((label for label, value in PRESETS.items() if value == remap), "Custom")


def button_target(src, remap):
    if src in remap.get("buttons", {}):
        return remap["buttons"][src]
    for key, pair in SWAPS.items():
        if remap.get(key) and src in pair:
            return pair[1 - pair.index(src)]
    return src


def hz_label(hz):
    return f"{hz:.2f}".rstrip("0").rstrip(".") + " Hz"


def fps_label(cap):
    return f"{cap} FPS" if cap else "Unlimited"


def row(key, label, detail="", enabled=True, level=-1):
    return dict(key=key, label=label, detail=detail, enabled=enabled, level=level)


class QuickMenu:
    def init_quick_menu(self):
        self.quick_menu = False
        self.paused_during_launch = False
        self.quick_page = "root"
        self.quick_index = 0
        self.fps_limit = 0
        self.fps_limit_supported = False
        self.hud_available = False
        self.hud_mode = "off"
        self.controller_remap = {}
        self.remap_pending = False
        self.quick_mode_pending = None

    def quick_snapshot(self, msg):
        self.paused_during_launch = msg.get("paused_during_launch") is True
        self.fps_limit_supported = msg.get("fps_limit_supported") is True
        cap = msg.get("fps_limit")
        self.fps_limit = cap if type(cap) is int and cap >= 0 else 0
        self.controller_remap = clean_remap(msg.get("controller_remap"))

    def quick_shortcut(self):
        pad = self.pad_by_key(self.last_pad) or next(iter(self.numbered() or self.pads), {})
        if pad.get("has_home") is False or pad.get("can_chord") is False:
            return ""
        return f"{self.pad_button_label('guide')} + {self.glyph('A')}"

    def quick_hint(self):
        shortcut = self.quick_shortcut()
        if shortcut:
            return f"Press {shortcut} in game for the Quick menu."
        return "Open Options on the suspended game for the Quick menu."

    def refresh_modes(self):
        output = self.output() or {}
        current = output.get("mode") or {}
        if not all(current.get(k) for k in ("width", "height", "hz")):
            return []
        by_hz = {}
        for m in output.get("modes", []):
            if (m.get("width"), m.get("height")) == (current["width"], current["height"]) and m.get("hz"):
                rate = hz_label(m["hz"])
                if rate not in by_hz or m["id"] == current["id"]:
                    by_hz[rate] = m
        return sorted(by_hz.values(), key=lambda mode: mode["hz"])

    def quick_rows(self):
        if self.quick_page == "remap":
            return self.remap_rows()
        sound = self.sys.get("sound") or {}
        volume = sound.get("volume")
        audio_error = ("System service unavailable" if not self.system.up else
                       sound.get("error") or ("Unavailable" if volume is None else ""))
        modes = self.refresh_modes() if self.system.up else []
        current = (self.output() or {}).get("mode") or {}
        refresh = hz_label(current["hz"]) if modes else "Unavailable"
        if len(modes) == 1:
            refresh = "Only " + refresh + " supported"
        return [
            row("resume", "Return to game"),
            row("home", "Home screen"),
            row("volume", "Volume", audio_error or f"{volume}%", not audio_error,
                volume / 100 if not audio_error else -1),
            row("mute", "Mute", audio_error or ("On" if sound.get("muted") else "Off"), not audio_error),
            row("refresh", "TV refresh rate", refresh, len(modes) > 1),
            row("fps_limit", "Frame rate limit", fps_label(self.fps_limit) if self.fps_limit_supported else "Unavailable",
                self.fps_limit_supported),
            row("hud_mode", "Performance HUD", HUD_MODES[self.hud_mode] if self.hud_available else "Unavailable in this session",
                self.hud_available),
            row("remap", "Controller mapping", preset_for(self.controller_remap) if self.pads else "Connect a controller",
                bool(self.pads)),
            row("close", "Close game"),
        ]

    def remap_rows(self):
        remap = self.controller_remap
        label = self.pad_button_label
        rows = [row("preset", "Preset", preset_for(remap))]
        for key, (a, b) in SWAPS.items():
            rows.append(row(key, f"Swap {label(a)} and {label(b)}", "On" if remap.get(key) else "Off"))
        for key, name in (("invert_ly", "Invert left stick Y"), ("invert_ry", "Invert right stick Y")):
            rows.append(row(key, name, "On" if remap.get(key) else "Off"))
        for src in BUTTONS:
            rows.append(row(src, label(src), label(button_target(src, remap))))
        rows.append(row("reset", "Reset to defaults"))
        return rows

    def quick_view(self):
        if not self.quick_menu:
            return {}
        rows = self.quick_rows()
        sub = self.quick_page == "remap"
        self.quick_index = min(self.quick_index, len(rows) - 1)
        start = max(0, self.quick_index - ROWS_SHOWN + 1)
        note = ""
        if sub:
            note = "Bindings apply to all players in this game." if len(self.pads) > 1 else "Saved for this profile and game."
            if steam_id(self.game):
                note += " Applied before Steam Input."
        elif steam_id(self.game):
            note = "Game continues running in the background."
        focused = rows[self.quick_index]
        if self.quick_mode_pending:
            hint = "Switching TV mode…"
        elif sub and self.remap_pending:
            hint = "Saving controller settings…"
        elif not focused["enabled"]:
            hint = focused["detail"]
        else:
            hint = {"volume": "Use left or right to adjust.",
                    "hud_mode": "The HUD appears when you return to the game."}.get(focused["key"], "")
        return {"title": "Controller mapping" if sub else "Quick menu", "game": self.title_of({"game": self.game}),
                "note": note, "hint": hint, "back": self.glyph("B") + ("  Back" if sub else "  Return to game"),
                "rows": rows[start:start + ROWS_SHOWN], "index": self.quick_index - start,
                "more": f"{start + 1}–{min(len(rows), start + ROWS_SHOWN)} of {len(rows)}" if len(rows) > ROWS_SHOWN else ""}

    def press_quick(self, action):
        rows = self.quick_rows()
        i = min(self.quick_index, len(rows) - 1)
        item = rows[i]
        key = item["key"]
        sub = self.quick_page == "remap"
        if action in ("up", "down"):
            self.quick_index = max(0, min(len(rows) - 1, i + (1 if action == "down" else -1)))
        elif action == "home":
            self.send_quick_command("home")
        elif action == "back" and sub:
            self.quick_page = "root"
            self.quick_index = next(i for i, r in enumerate(self.quick_rows()) if r["key"] == "remap")
        elif action in ("back", "quick_menu"):
            self.resume("quick_menu")
        elif not item["enabled"] or (sub and self.remap_pending):
            return
        elif key == "volume" and action in ("left", "right"):
            self.send_system("volume", step=1 if action == "right" else -1)
        elif action == "confirm":
            if key == "resume":
                self.resume("quick_menu")
            elif key == "home":
                self.send_quick_command("home")
            elif key == "close":
                self.confirm = {"cmd": "close_game", "id": self.game, "name": self.title_of({"game": self.game})}
            elif key in ("mute", "volume"):
                self.send_system("mute")
            elif key == "remap":
                self.quick_page, self.quick_index = "remap", 0
            elif key in QUICK_PICKERS:
                self.open_picker(key)
            elif key in BUTTONS:
                self.open_picker("mapping", src=key)
            elif key == "reset":
                self.send_remap({})
            elif sub:
                self.send_remap({**self.controller_remap, key: not self.controller_remap.get(key)})

    def send_quick_command(self, cmd, **fields):
        if self.sup.send(cmd=cmd, **fields):
            return True
        self.say("The console isn't answering. Try again in a moment.")
        return False

    def send_remap(self, value):
        # Each write carries the full map. Wait for its authoritative state and reply
        # before composing another edit from it (both arrive on the same connection).
        if not self.remap_pending:
            self.remap_pending = self.send_quick_command("set_controller_remap", game=self.game, remap=clean_remap(value))

    def quick_picker_items(self, kind):
        if kind == "refresh":
            return [(m["id"], hz_label(m["hz"]), "") for m in self.refresh_modes()]
        if kind == "fps_limit":
            return [(n, fps_label(n), "") for n in FPS_LIMITS] if self.fps_limit_supported else []
        if kind == "hud_mode":
            return [(k, v, "") for k, v in HUD_MODES.items()] if self.hud_available else []
        if kind == "preset":
            return [(k, k, "") for k in PRESETS]
        return [("default", "Use preset", "")] + [(b, self.pad_button_label(b), "") for b in BUTTONS]

    def quick_picker_chosen(self, kind):
        if kind == "refresh":
            return ((self.output() or {}).get("mode") or {}).get("id")
        if kind == "fps_limit":
            return self.fps_limit
        if kind == "hud_mode":
            return self.hud_mode
        if kind == "preset":
            return preset_for(self.controller_remap)
        return self.controller_remap.get("buttons", {}).get(self.picker["src"], "default")

    def quick_picker_choose(self, picker, chosen):
        kind = picker["kind"]
        if kind == "refresh":
            output = self.output()
            if (output and (output.get("mode") or {}).get("id") != chosen and
                    self.send_system("set_mode", mode=chosen, output=output["name"])):
                pending = self.quick_mode_pending = {"mode": chosen, "replied": False}
                self.timer(MODE_REPLY_TIMEOUT_S, lambda: self.quick_mode_timeout(pending))
        elif kind == "fps_limit":
            self.send_quick_command("set_fps_limit", fps_limit=chosen, game=self.game)
        elif kind == "hud_mode":
            self.hud_mode = chosen
            self.keep_place()
        elif kind == "preset":
            self.send_remap(PRESETS[chosen])
        elif kind == "mapping":
            buttons = dict(self.controller_remap.get("buttons", {}))
            if chosen == "default":
                buttons.pop(picker["src"], None)
            else:
                buttons[picker["src"]] = chosen
            self.send_remap({**self.controller_remap, "buttons": buttons})

    def quick_mode_timeout(self, pending):
        if self.quick_mode_pending is pending:
            self.quick_mode_pending = None
            self.say("The display service didn't confirm the refresh rate.")
