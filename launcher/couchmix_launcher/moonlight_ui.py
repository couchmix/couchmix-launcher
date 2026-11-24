"""Moonlight PC streaming launcher UI state, navigation, and view builders (Milestone 023).

Pure logic (no Qt dependency) mixed into Console just like itch_ui.py,
devmode.py, netsetup.py, and timezone.py. Covers:
  - Entry points: open_moonlight() -> MoonlightBrowse (if paired) or MoonlightPair
  - MoonlightPair.qml: LAN discovery, manual IP via OSK, 4-digit PIN pairing,
    Sunshine setup QR code, live pairing status, post-pair one-press
    "Pin Steam Big Picture to Home" prompt
  - MoonlightBrowse.qml: multi-PC host switcher, 5-column app tile grid with
    cached box art, Play Now, Pin/Unpin, Refresh apps, Resume active session highlight
  - Settings > PC Streaming: paired PCs, Pair a PC, quality/codec/bitrate presets,
    Wake-on-LAN toggle, telemetry overlay toggle, Unpair confirmation
  - GamePage.qml: Stream · <PC> badge, live PC status (Online/Asleep/Unreachable),
    Play on <PC>, per-game stream preset override picker
  - Live-stream Home overlay: Resume, Disconnect, Quit PC Game
  - Launching.qml Wake-on-LAN progress ("Waking <PC Name>...", cancellable with B)
  - Mid-stream disconnect recovery dialog ("Lost connection to <PC>")
"""

import os

from . import covers
from . import library_ui as lib
from . import osk
from . import qr

SUNSHINE_SETUP_URL = "https://docs.lizardbyte.dev/projects/sunshine/latest/md_docs_2getting__started.html"
MOONLIGHT_COLS = 5

PRESET_CHOICES = [
    ("auto", "Auto", "Adapts to TV & network"),
    ("1080p60", "1080p at 60 fps", "20 Mbps"),
    ("1440p60", "1440p at 60 fps", "30 Mbps"),
    ("4k60", "4K at 60 fps", "45 Mbps · HEVC"),
    ("720p60", "720p at 60 fps", "10 Mbps"),
]

PRESET_PARAMS = {
    "auto": {"preset": "auto"},
    "1080p60": {"preset": "1080p60", "resolution": "1920x1080", "fps": 60, "bitrate_kbps": 20000},
    "1440p60": {"preset": "1440p60", "resolution": "2560x1440", "fps": 60, "bitrate_kbps": 30000},
    "4k60": {"preset": "4k60", "resolution": "3840x2160", "fps": 60, "bitrate_kbps": 45000, "codec": "hevc"},
    "720p60": {"preset": "720p60", "resolution": "1280x720", "fps": 60, "bitrate_kbps": 10000},
}

GAME_PRESET_CHOICES = [
    ("auto", "Auto", "Adapts to TV & network"),
    ("1080p60", "1080p60", "1920×1080 at 60 fps · 20 Mbps"),
    ("1440p60", "1440p60", "2560×1440 at 60 fps · 30 Mbps"),
    ("4k60", "4K60", "3840×2160 at 60 fps · 45 Mbps"),
    ("default", "Reset to default", "Use PC Streaming setting"),
]

CODEC_CHOICES = [
    ("auto", "Auto", "Best for this console"),
    ("hevc", "HEVC (H.265)", "Hardware decode, 4K/HDR"),
    ("h264", "H.264", "Broadest compatibility"),
    ("av1", "AV1", "ROCK 5C hardware decode"),
]

BITRATE_CHOICES = [
    (10000, "10 Mbps", "Low bandwidth"),
    (20000, "20 Mbps", "1080p60 default"),
    (30000, "30 Mbps", "1440p60"),
    (45000, "45 Mbps", "4K60 default"),
    (60000, "60 Mbps", "High bitrate Ethernet"),
]

HOST_STATUS_LABELS = {
    "online": ("Online", "ok"),
    "asleep": ("Asleep", "muted"),
    "unreachable": ("Unreachable", "coral"),
}


def _safe_int(v, default=0):
    if isinstance(v, int) and not isinstance(v, bool):
        return v
    if isinstance(v, float) and v == v and abs(v) != float("inf"):
        return int(v)
    return default


def safe_qr(url):
    if not isinstance(url, str) or not url:
        return {"size": 0, "modules": []}
    try:
        return qr.encode(url)
    except ValueError:
        return {"size": 0, "modules": []}


def spaced_pin(pin):
    s = str(pin or "").strip()
    return " ".join(s) if s else ""


def parse_host_port(text):
    """Parse '192.168.1.50' or '192.168.1.50:47989' -> (address, port_or_None)."""
    raw = str(text or "").strip()
    if not raw:
        return "", None
    if ":" in raw and raw.count(":") == 1:
        host, port_s = raw.rsplit(":", 1)
        if port_s.isdigit():
            port = int(port_s)
            if 1 <= port <= 65535:
                return host.strip(), port
    return raw, None


def host_status_of(host):
    """Normalized ('online'|'asleep'|'unreachable', label, tone) for a paired host."""
    if not isinstance(host, dict):
        return "unreachable", "Unreachable", "coral"
    st = host.get("status")
    if st in HOST_STATUS_LABELS:
        label, tone = HOST_STATUS_LABELS[st]
        return st, label, tone
    if host.get("online") is True:
        return "online", "Online", "ok"
    if host.get("mac"):
        return "asleep", "Asleep", "muted"
    return "unreachable", "Unreachable", "coral"


def preset_label(preset):
    mapping = {
        "auto": "Auto",
        "1080p60": "1080p60",
        "1440p60": "1440p60",
        "4k60": "4K60",
        "720p60": "720p60",
    }
    return mapping.get(str(preset or "auto").lower(), str(preset or "Auto"))


def codec_label(codec):
    return {"auto": "Auto", "hevc": "HEVC (H.265)", "h264": "H.264", "av1": "AV1"}.get(
        str(codec or "auto").lower(), str(codec or "Auto"))


def app_cover_view(host_uuid, app):
    cpath = app.get("cover") or app.get("cover_path") or app.get("cover_file")
    if isinstance(cpath, str) and cpath:
        if cpath.startswith("file://") or os.path.isfile(cpath):
            uri = cpath if cpath.startswith("file://") else "file://" + os.path.abspath(cpath)
            return {"image": uri, "backdrop": "", "title": "#ffffff", "bg": "#161820"}
    return covers.cover(app.get("game_id") or f"moonlight:{host_uuid}:{app.get('app_id')}")


class MoonlightMixin:
    """Moonlight PC streaming screens, settings, WoL, and live-stream overlay state for Console."""

    def init_moonlight(self):
        self.ml_hosts = []
        self.ml_hosts_loaded = False
        self.ml_hosts_requested = False
        self.ml_auto_route_browse = False
        self.ml_settings = {
            "preset": "auto",
            "resolution": "1920x1080",
            "fps": 60,
            "bitrate_kbps": 20000,
            "codec": "auto",
            "audio_config": "stereo",
            "wol_enabled": True,
            "stats_overlay": False,
        }
        self.ml_effective = {}
        self.ml_game_overrides = {}  # game_id -> override dict or None
        self.ml_pending_unpin = None  # {"host_uuid", "app_id", "game_id"}
        self.ml_pending_unpins = []
        self.ml_pending_settings = []  # FIFO of {"kind", "game_id", "prev", ...}
        self.ml_pending_game_preset = None  # {"game_id", "prev", "new"}
        self.ml_pending_quit_remote = None  # host_uuid
        # Pairing screen (MoonlightPair.qml)
        self.ml_pair_from = "all"
        self.ml_pair_mode = "discover"  # discover | manual_ip | pin | paired | failed
        self.ml_discovered = []
        self.ml_discovering = False
        self.ml_discover_error = ""
        self.ml_pair_sel = 0
        self.ml_pair_kb = None
        self.ml_pair_ip_error = ""
        self.ml_pair_target = {}  # {address, http_port, name}
        self.ml_pair_state = {}
        self.ml_pair_post_sel = 0
        self.ml_pair_pinned_steam = False
        # Browse screen (MoonlightBrowse.qml)
        self.ml_browse_from = "all"
        self.ml_browse_host_uuid = None
        self.ml_apps = {}  # host_uuid -> [app, ...]
        self.ml_apps_current = {}  # host_uuid -> int current_game
        self.ml_apps_loading = False
        self.ml_apps_error = ""
        self.ml_browse_sel = 0
        self.ml_browse_row = 0
        self.ml_pending_play = None  # {"host_uuid", "app_id", "app_name"}
        # Wake-on-LAN state during Launching.qml
        self.ml_waking = None  # {"game_id", "host_uuid", "host_name", "state", "elapsed_s", "timeout_s"}

    # ── Host & settings lookups ──
    def ml_host(self, host_uuid):
        if not isinstance(host_uuid, str) or not host_uuid:
            return None
        return next((h for h in self.ml_hosts if h.get("uuid") == host_uuid), None)

    def refresh_moonlight_hosts(self):
        if self.sup.up:
            if self.sup.send(cmd="moonlight_hosts"):
                self.ml_hosts_requested = True
                return True
        return False

    def refresh_moonlight_settings(self, game_id=None):
        if not self.sup.up:
            return False
        kw = {"game_id": game_id} if game_id else {}
        return self.sup.send(cmd="moonlight_settings_get", **kw)

    def on_moonlight_game_opened(self, gid):
        self.refresh_moonlight_hosts()
        self.refresh_moonlight_settings(game_id=gid)

    def sync_moonlight_pinned_from_library(self):
        """Reconcile cached Browse app pinned state against the live library."""
        if not self.ml_apps:
            return
        by_pair = {}
        live_ids = set()
        for g in self.games:
            gid = g.get("id")
            if gid:
                live_ids.add(gid)
            src = lib.moonlight_source(g)
            if src and src.get("host_uuid") and src.get("app_id") is not None:
                by_pair[(src["host_uuid"], src["app_id"])] = gid
        for huuid, apps in self.ml_apps.items():
            for a in apps:
                key = (huuid, a.get("app_id"))
                if key in by_pair:
                    a["pinned"] = True
                    a["game_id"] = by_pair[key]
                elif a.get("game_id") and a["game_id"] not in live_ids:
                    a["pinned"] = False
                    a["game_id"] = None

    # ── Entry point: Stream from PC ──
    def open_moonlight(self, back_to=None):
        """Stream from PC entry point: browse if PCs are paired, otherwise pair."""
        origin = back_to
        if origin is None:
            origin = self.screen if self.screen in ("home", "all", "add", "settings") else "home"
        if self.ml_hosts:
            self.ml_auto_route_browse = False
            self.open_moonlight_browse(back_to=origin)
        else:
            auto_route = not self.ml_hosts_loaded
            self.open_moonlight_pair(back_to=origin)
            self.ml_auto_route_browse = auto_route

    # ── Pairing screen (MoonlightPair.qml) ──
    def open_moonlight_pair(self, back_to=None):
        self.ml_auto_route_browse = False
        if back_to is not None:
            self.ml_pair_from = back_to
        elif self.screen in ("home", "all", "add", "settings", "moonlight_browse"):
            self.ml_pair_from = self.screen
        self.ml_pair_mode = "discover"
        self.ml_pair_sel = 0
        self.ml_pair_kb = None
        self.ml_pair_ip_error = ""
        self.ml_pair_state = {}
        self.ml_pair_post_sel = 0
        self.ml_pair_pinned_steam = False
        self.ml_discover_error = ""
        self.set_screen("moonlight_pair")
        self.refresh_moonlight_hosts()
        self.start_moonlight_discover()

    def start_moonlight_discover(self):
        self.ml_discovering = True
        self.ml_discover_error = ""
        if not self.sup.send(cmd="moonlight_discover"):
            self.ml_discovering = False
            self.ml_discover_error = "The console isn't answering."

    def start_moonlight_pair(self, address, port=None, name=None, http_port=None):
        self.ml_auto_route_browse = False
        pair_port = http_port if http_port is not None else port
        self.ml_pair_target = {"address": address, "http_port": pair_port, "name": name or address}
        self.ml_pair_mode = "pin"
        self.ml_pair_state = {
            "state": "starting",
            "pin": "",
            "address": address,
            "setup_url": SUNSHINE_SETUP_URL,
            "host": {"name": name or address, "address": address},
            "steam_app": None,
            "error": "",
        }
        self.ml_pair_post_sel = 0
        self.ml_pair_pinned_steam = False
        req = {"cmd": "moonlight_pair_start", "address": address}
        if pair_port is not None:
            req["http_port"] = pair_port
        if name:
            req["name"] = name
        if not self.sup.send(**req):
            self.ml_pair_mode = "failed"
            self.ml_pair_state["state"] = "failed"
            self.ml_pair_state["error"] = "The console isn't answering."

    def cancel_moonlight_pair(self):
        if self.ml_pair_mode == "pin":
            self.sup.send(cmd="moonlight_pair_cancel")
        self.ml_pair_state = {}
        self.ml_pair_mode = "discover"

    def close_moonlight_pair(self):
        self.ml_auto_route_browse = False
        if self.ml_pair_mode == "pin":
            self.sup.send(cmd="moonlight_pair_cancel")
        self.ml_pair_kb = None
        self.ml_pair_state = {}
        self.ml_pair_mode = "discover"
        back = self.ml_pair_from
        if back == "moonlight_browse" and self.ml_hosts:
            self.open_moonlight_browse(back_to=self.ml_browse_from)
        elif back in ("home", "all", "add", "settings"):
            self.set_screen(back)
            if back == "settings":
                self.refresh_moonlight_hosts()
        else:
            self.set_screen("home")

    def open_moonlight_manual_ip(self):
        self.ml_auto_route_browse = False
        kb = osk.Keyboard("")
        kb.prefill = ""
        self.ml_pair_kb = kb
        self.ml_pair_ip_error = ""
        self.ml_pair_mode = "manual_ip"

    def submit_moonlight_manual_ip(self):
        kb = self.ml_pair_kb
        if not kb:
            return
        raw = kb.value()
        if not raw:
            self.ml_pair_ip_error = "Enter your PC's IP address or hostname first."
            return
        addr, port = parse_host_port(raw)
        if not addr or any(ch.isspace() for ch in addr) or "://" in addr:
            self.ml_pair_ip_error = "Enter an IP address or hostname (for example 192.168.1.50)."
            return
        self.ml_pair_ip_error = ""
        self.ml_pair_kb = None
        self.start_moonlight_pair(addr, http_port=port)

    def _pair_discover_rows(self):
        rows = []
        for h in self.ml_discovered:
            paired = bool(h.get("paired") or self.ml_host(h.get("uuid")))
            addr = h.get("address") or ""
            detail = f"{addr} · Paired" if paired else (addr or "LAN PC")
            rows.append({
                "kind": "host",
                "label": self.safe_text(h.get("name") or addr or "PC", 80),
                "detail": self.safe_text(detail, 120),
                "paired": paired,
                "host": h,
            })
        rows.append({"kind": "manual", "label": "Enter IP manually", "detail": "Type an IP address or hostname"})
        rows.append({"kind": "rescan", "label": "Scan again", "detail": "Look for Sunshine PCs on your network"})
        return rows

    def _pair_post_buttons(self):
        buttons = []
        steam = self.ml_pair_state.get("steam_app")
        if isinstance(steam, dict) and steam.get("app_id") is not None and not self.ml_pair_pinned_steam:
            sname = steam.get("name") or "Steam Big Picture"
            buttons.append(("pin_steam", f"Pin {sname} to Home"))
        buttons.append(("browse", "Browse PC apps"))
        buttons.append(("done", "Done"))
        return buttons

    def press_moonlight_pair(self, action):
        mode = self.ml_pair_mode
        if mode == "discover":
            if action == "back":
                return self.close_moonlight_pair()
            if action == "x":
                return self.start_moonlight_discover()
            rows = self._pair_discover_rows()
            i = max(0, min(self.ml_pair_sel, len(rows) - 1))
            if action in ("up", "down"):
                self.ml_pair_sel = max(0, min(len(rows) - 1, i + (1 if action == "down" else -1)))
            elif action == "confirm":
                row = rows[i]
                if row["kind"] == "manual":
                    self.open_moonlight_manual_ip()
                elif row["kind"] == "rescan":
                    self.start_moonlight_discover()
                else:
                    h = row["host"]
                    if row.get("paired") and h.get("uuid") and self.ml_host(h["uuid"]):
                        self.open_moonlight_browse(host_uuid=h["uuid"], back_to=self.ml_pair_from)
                    else:
                        self.start_moonlight_pair(
                            h.get("address") or "",
                            http_port=h.get("http_port"),
                            name=h.get("name"),
                        )
            return

        if mode == "manual_ip":
            kb = self.ml_pair_kb
            if action == "back":
                self.ml_pair_kb = None
                self.ml_pair_ip_error = ""
                self.ml_pair_mode = "discover"
                return
            if not kb:
                self.ml_pair_mode = "discover"
                return
            before = kb.text
            if action in osk.MOVES:
                kb.move(*osk.MOVES[action])
            elif action == "confirm":
                if kb.press() == "submit":
                    return self.submit_moonlight_manual_ip()
            elif action == "start":
                return self.submit_moonlight_manual_ip()
            elif action == "x":
                kb.backspace()
            elif action == "delete":
                kb.delete()
            elif action == "y":
                kb.toggle_shift()
            elif action in ("lb", "rb"):
                kb.caret(-1 if action == "lb" else 1)
            if kb.text != before:
                self.ml_pair_ip_error = ""
            return

        if mode == "pin":
            if action == "back":
                self.cancel_moonlight_pair()
            return

        if mode == "paired":
            if action == "back":
                return self.close_moonlight_pair()
            buttons = self._pair_post_buttons()
            i = max(0, min(self.ml_pair_post_sel, len(buttons) - 1))
            if action in ("left", "right", "up", "down"):
                step = 1 if action in ("right", "down") else -1
                self.ml_pair_post_sel = max(0, min(len(buttons) - 1, i + step))
            elif action == "confirm":
                what = buttons[i][0]
                host = self.ml_pair_state.get("host") or {}
                huuid = host.get("uuid")
                if what == "pin_steam":
                    steam = self.ml_pair_state.get("steam_app") or {}
                    if huuid and steam.get("app_id") is not None:
                        if self.sup.send(cmd="moonlight_pin_app", host_uuid=huuid,
                                         app_id=steam["app_id"], app_name=steam.get("name") or "Steam Big Picture"):
                            self.ml_pair_pinned_steam = True
                            self.ml_pair_post_sel = 0
                        else:
                            self.say("The console isn't answering. Try again in a moment.")
                elif what == "browse":
                    self.open_moonlight_browse(host_uuid=huuid, back_to=self.ml_pair_from)
                else:
                    self.close_moonlight_pair()
            return

        if mode == "failed":
            if action == "back":
                self.ml_pair_mode = "discover"
                self.ml_pair_state = {}
                return
            i = max(0, min(self.ml_pair_post_sel, 1))
            if action in ("left", "right"):
                self.ml_pair_post_sel = 0 if action == "left" else 1
            elif action == "confirm":
                if i == 0 and self.ml_pair_target.get("address"):
                    self.start_moonlight_pair(
                        self.ml_pair_target["address"],
                        http_port=self.ml_pair_target.get("http_port"),
                        name=self.ml_pair_target.get("name"),
                    )
                else:
                    self.ml_pair_mode = "discover"
                    self.ml_pair_state = {}

    def moonlight_pair_view(self):
        if self.screen != "moonlight_pair":
            return {}
        mode = self.ml_pair_mode
        st = self.ml_pair_state or {}
        setup_url = st.get("setup_url") or SUNSHINE_SETUP_URL
        view = {
            "mode": mode,
            "title": "Stream from PC",
            "discovering": bool(self.ml_discovering),
            "discoverError": self.safe_text(self.ml_discover_error, 200),
            "rows": [],
            "focus": 0,
            "setupUrl": setup_url,
            "qr": safe_qr(setup_url),
            "pin": str(st.get("pin") or ""),
            "pinDisplay": spaced_pin(st.get("pin")),
            "instructions": "Open Sunshine on your PC → PIN → enter this code",
            "address": self.safe_text(st.get("address") or "", 120),
            "hostName": self.safe_text((st.get("host") or {}).get("name") or st.get("address") or "your PC", 80),
            "pairState": str(st.get("state") or ""),
            "error": self.safe_text(st.get("error") or "", 240),
            "steamApp": st.get("steam_app") if isinstance(st.get("steam_app"), dict) else None,
            "pinnedSteam": bool(self.ml_pair_pinned_steam),
            "buttons": [],
            "buttonFocus": 0,
            "kb": {},
        }
        if mode == "discover":
            rows = self._pair_discover_rows()
            sel = max(0, min(self.ml_pair_sel, len(rows) - 1))
            view["rows"] = [{"kind": r["kind"], "label": r["label"], "detail": r["detail"],
                             "paired": bool(r.get("paired")), "focused": k == sel}
                            for k, r in enumerate(rows)]
            view["focus"] = sel
        elif mode == "manual_ip" and self.ml_pair_kb:
            kb = self.ml_pair_kb
            k = kb.focused()
            note = self.ml_pair_ip_error or ("Shift is on: letters are capitals." if kb.shift else "")
            tone = "bad" if self.ml_pair_ip_error else ("accent" if kb.shift else "dim")
            view["kb"] = {
                "text": kb.text, "cursor": kb.cursor, "before": kb.before(), "after": kb.after(),
                "utf16_cursor": kb.utf16_cursor(), "shift": kb.shift,
                "row": -1 if k is None else kb.row, "col": 0 if k is None else k.col,
                "span": osk.COLS if k is None else k.span, "note": note, "tone": tone,
            }
        elif mode == "paired":
            buttons = self._pair_post_buttons()
            view["buttons"] = [label for _, label in buttons]
            view["buttonFocus"] = max(0, min(self.ml_pair_post_sel, len(buttons) - 1))
        elif mode == "failed":
            view["buttons"] = ["Try again", "Back"]
            view["buttonFocus"] = max(0, min(self.ml_pair_post_sel, 1))
        return view

    def moonlight_pair_hints(self):
        mode = self.ml_pair_mode
        if mode == "manual_ip":
            return [("B", "Back"), ("LB/RB", "Move cursor"), ("X", "Delete"), ("Y", "Shift"),
                    ("Start", "Pair"), ("A", "Type")]
        if mode == "pin":
            return [("B", "Cancel")]
        if mode in ("paired", "failed"):
            return [("B", "Back"), ("A", "Select")]
        return [("B", "Back"), ("X", "Scan"), ("A", "Select")]

    # ── Browse screen (MoonlightBrowse.qml) ──
    def open_moonlight_browse(self, host_uuid=None, back_to=None):
        if back_to is not None and back_to != "moonlight_browse":
            self.ml_browse_from = back_to
        elif self.screen in ("home", "all", "add", "settings"):
            self.ml_browse_from = self.screen
        if host_uuid:
            self.ml_browse_host_uuid = host_uuid
        elif self.ml_hosts and not self.ml_host(self.ml_browse_host_uuid):
            self.ml_browse_host_uuid = self.ml_hosts[0].get("uuid")
        self.ml_browse_sel = 0
        self.ml_browse_row = 0
        self.ml_apps_error = ""
        self.set_screen("moonlight_browse")
        self.refresh_moonlight_hosts()
        if self.ml_browse_host_uuid:
            self.fetch_moonlight_apps(self.ml_browse_host_uuid, force=False)

    def close_moonlight_browse(self):
        back = self.ml_browse_from
        self.set_screen(back if back in ("home", "all", "add", "settings") else "home")

    def _active_browse_host(self):
        if not self.ml_hosts:
            return None
        h = self.ml_host(self.ml_browse_host_uuid)
        if h is not None:
            return h
        self.ml_browse_host_uuid = self.ml_hosts[0].get("uuid")
        return self.ml_hosts[0]

    def fetch_moonlight_apps(self, host_uuid, force=False):
        if not host_uuid:
            return
        if not force and host_uuid in self.ml_apps and self.ml_apps[host_uuid]:
            self.ml_apps_loading = False
            self.ml_apps_error = ""
            return
        self.ml_apps_loading = True
        self.ml_apps_error = ""
        if not self.sup.send(cmd="moonlight_apps", host_uuid=host_uuid, force=bool(force)):
            self.ml_apps_loading = False
            self.ml_apps_error = "The console isn't answering."

    def _browse_apps_list(self):
        host = self._active_browse_host()
        if not host:
            return []
        return list(self.ml_apps.get(host["uuid"]) or [])

    def _app_pinned_game_id(self, host_uuid, app):
        if app.get("game_id"):
            return app["game_id"]
        aid = app.get("app_id")
        for g in self.games:
            src = lib.moonlight_source(g)
            if src and src.get("host_uuid") == host_uuid and src.get("app_id") == aid:
                return g.get("id")
        return None

    def press_moonlight_browse(self, action):
        if action == "back":
            return self.close_moonlight_browse()
        if action == "start":
            return self.open_moonlight_pair(back_to="moonlight_browse")
        host = self._active_browse_host()
        if not host:
            if action == "confirm":
                self.open_moonlight_pair(back_to=self.ml_browse_from)
            return
        huuid = host["uuid"]
        if action in ("lb", "rb") and len(self.ml_hosts) > 1:
            uuids = [h["uuid"] for h in self.ml_hosts]
            idx = uuids.index(huuid) if huuid in uuids else 0
            nxt = (idx + (1 if action == "rb" else -1)) % len(uuids)
            self.ml_browse_host_uuid = uuids[nxt]
            self.ml_browse_sel = 0
            self.ml_browse_row = 0
            self.fetch_moonlight_apps(self.ml_browse_host_uuid, force=False)
            return
        if action == "y":
            self.fetch_moonlight_apps(huuid, force=True)
            return
        apps = self._browse_apps_list()
        if not apps:
            return
        i = max(0, min(self.ml_browse_sel, len(apps) - 1))
        app = apps[i]
        if action == "left":
            j = max(0, i - 1)
        elif action == "right":
            j = min(len(apps) - 1, i + 1)
        elif action == "up":
            j = max(0, i - MOONLIGHT_COLS)
        elif action == "down":
            j = min(len(apps) - 1, i + MOONLIGHT_COLS)
        elif action == "x":
            gid = self._app_pinned_game_id(huuid, app)
            pinned = bool(app.get("pinned") or gid)
            if pinned:
                req = {"cmd": "moonlight_unpin_app", "host_uuid": huuid, "app_id": app["app_id"]}
                if gid:
                    req["game_id"] = gid
                pending_unpin = {"host_uuid": huuid, "app_id": app["app_id"], "game_id": gid}
                if self.sup.send(**req):
                    self.ml_pending_unpin = pending_unpin
                    self.ml_pending_unpins.append(pending_unpin)
                else:
                    self.say("The console isn't answering. Try again in a moment.")
            else:
                if not self.sup.send(cmd="moonlight_pin_app", host_uuid=huuid,
                                     app_id=app["app_id"], app_name=app.get("name") or "PC App"):
                    self.say("The console isn't answering. Try again in a moment.")
            return
        elif action == "confirm":
            gid = self._app_pinned_game_id(huuid, app)
            name = app.get("name") or "PC App"
            if gid:
                if self.paused_key():
                    if self.paused_key() == ("game", gid):
                        return self.resume("moonlight_browse")
                    return self.ask_switch(("game", gid), name)
                return self.start_play(gid)
            self.ml_pending_play = {"host_uuid": huuid, "app_id": app["app_id"], "app_name": name}
            if not self.sup.send(cmd="moonlight_pin_app", host_uuid=huuid, app_id=app["app_id"], app_name=name):
                self.ml_pending_play = None
                self.say("The console isn't answering. Try again in a moment.")
            return
        else:
            return
        self.ml_browse_sel = j
        r = j // MOONLIGHT_COLS
        if r < self.ml_browse_row:
            self.ml_browse_row = r
        elif r >= self.ml_browse_row + 2:
            self.ml_browse_row = r - 1

    def moonlight_browse_view(self):
        if self.screen != "moonlight_browse":
            return {}
        host = self._active_browse_host()
        huuid = host["uuid"] if host else ""
        hosts_out = []
        for h in self.ml_hosts:
            st_key, st_label, st_tone = host_status_of(h)
            hosts_out.append({
                "uuid": h.get("uuid") or "",
                "name": self.safe_text(h.get("name") or h.get("address") or "PC", 60),
                "status": st_label,
                "statusKey": st_key,
                "tone": st_tone,
                "online": st_key == "online",
                "currentGame": _safe_int(h.get("current_game"), 0),
                "selected": h.get("uuid") == huuid,
            })
        apps = self._browse_apps_list()
        cur_game = _safe_int(self.ml_apps_current.get(huuid), 0) or _safe_int(host.get("current_game") if host else 0, 0)
        sel = max(0, min(self.ml_browse_sel, len(apps) - 1)) if apps else 0
        tiles = []
        active_name = ""
        for app in apps:
            aid = app.get("app_id")
            gid = self._app_pinned_game_id(huuid, app)
            pinned = bool(app.get("pinned") or gid)
            running = bool(app.get("running") or (cur_game and aid == cur_game))
            name = self.safe_text(app.get("name") or f"App {aid}", 100)
            if running:
                active_name = name
            badge = "Resume" if running else ("Pinned" if pinned else "")
            tone = "accent" if running else ("ok" if pinned else "muted")
            icon = "pause" if running else ""
            tiles.append({
                "app_id": aid,
                "game_id": gid or "",
                "name": name,
                "pinned": pinned,
                "running": running,
                "is_hdr_supported": bool(app.get("is_hdr_supported")),
                "badge": badge,
                "tone": tone,
                "icon": icon,
                "cover": app_cover_view(huuid, app),
            })
        host_status = host_status_of(host)[1] if host else ""
        return {
            "title": "Stream from PC",
            "hosts": hosts_out,
            "multiHost": len(hosts_out) > 1,
            "hostUuid": huuid,
            "hostName": self.safe_text(host.get("name") or host.get("address") or "", 60) if host else "",
            "hostStatus": host_status,
            "currentGame": cur_game,
            "activeAppName": active_name,
            "loading": bool(self.ml_apps_loading),
            "error": self.safe_text(self.ml_apps_error, 200),
            "focus": sel,
            "row": self.ml_browse_row,
            "cols": MOONLIGHT_COLS,
            "apps": tiles,
        }

    def moonlight_browse_hints(self):
        hints = [("B", "Back")]
        if len(self.ml_hosts) > 1:
            hints.append(("LB/RB", "Switch PC"))
        hints.append(("Start", "Add PC"))
        apps = self._browse_apps_list()
        if not apps:
            if self.ml_hosts:
                hints.append(("Y", "Refresh"))
            else:
                hints.append(("A", "Pair a PC"))
            return hints
        host = self._active_browse_host()
        huuid = host["uuid"] if host else ""
        cur_game = _safe_int(self.ml_apps_current.get(huuid), 0) or _safe_int(host.get("current_game") if host else 0, 0)
        app = apps[max(0, min(self.ml_browse_sel, len(apps) - 1))]
        pinned = bool(app.get("pinned") or self._app_pinned_game_id(huuid, app))
        running = bool(app.get("running") or (cur_game and app.get("app_id") == cur_game))
        hints.extend([
            ("Y", "Refresh"),
            ("X", "Unpin" if pinned else "Pin"),
            ("A", "Resume" if running else "Play Now"),
        ])
        return hints

    # ── Settings > PC Streaming ──
    def moonlight_groups(self):
        R, G = self.setting_row, self.setting_group
        host_rows = [R("action", "Pair a PC", "Scan LAN or enter IP", ("ml_pair",), icon="add")]
        for h in self.ml_hosts:
            st_key, st_label, st_tone = host_status_of(h)
            if st_key == "online" and _safe_int(h.get("current_game"), 0) != 0:
                detail = "Online · Running"
            else:
                detail = st_label
            host_rows.append(R("action", h.get("name") or h.get("address") or "PC", detail,
                               ("ml_host", h.get("uuid")), tone="coral" if st_tone == "coral" else "muted"))
        if not self.ml_hosts:
            host_rows.append(R("info", "No paired PCs yet", "", tone="muted"))

        s = self.ml_settings
        eff = self.ml_effective or {}
        preset = s.get("preset") or "auto"
        if preset == "auto" and eff.get("resolution"):
            pdetail = f"{eff.get('resolution')} @ {_safe_int(eff.get('fps'), 60)} fps"
        else:
            pdetail = f"{s.get('resolution', '1920x1080')} @ {_safe_int(s.get('fps'), 60)} fps"
        kbps = _safe_int(s.get("bitrate_kbps"), 20000)
        mbps = f"{kbps // 1000} Mbps" if kbps >= 1000 else f"{kbps} kbps"
        quality_rows = [
            R("picker", "Quality preset", f"{preset_label(preset)} · {pdetail}", ("ml_preset",)),
            R("picker", "Video codec", codec_label(s.get("codec")), ("ml_codec",)),
            R("picker", "Bitrate", mbps, ("ml_bitrate",)),
            R("choice", "Wake-on-LAN", "Wake sleeping PCs on launch", ("ml_wol",), bool(s.get("wol_enabled", True))),
            R("choice", "Stream telemetry overlay", "Decoder, FPS & latency", ("ml_stats",),
              bool(s.get("stats_overlay", False))),
        ]
        return [
            G("Paired PCs", host_rows, window=2),
            G("Stream quality", quality_rows),
        ]

    def moonlight_setting_do(self, act):
        what = act[0]
        if what == "ml_pair":
            self.open_moonlight_pair(back_to="settings")
            return True
        if what == "ml_host":
            self.open_picker("ml_host", host_uuid=act[1])
            return True
        if what in ("ml_preset", "ml_codec", "ml_bitrate"):
            self.open_picker(what)
            return True
        if what == "ml_wol":
            prev = dict(self.ml_settings)
            val = not bool(self.ml_settings.get("wol_enabled", True))
            self.ml_settings["wol_enabled"] = val
            if self.sup.send(cmd="moonlight_settings_set", settings={"wol_enabled": val}):
                self.ml_pending_settings.append({"kind": "global", "game_id": None, "prev": prev})
            else:
                self.ml_settings = prev
                self.say("The console isn't answering. Try again in a moment.")
            return True
        if what == "ml_stats":
            prev = dict(self.ml_settings)
            val = not bool(self.ml_settings.get("stats_overlay", False))
            self.ml_settings["stats_overlay"] = val
            if self.sup.send(cmd="moonlight_settings_set", settings={"stats_overlay": val}):
                self.ml_pending_settings.append({"kind": "global", "game_id": None, "prev": prev})
            else:
                self.ml_settings = prev
                self.say("The console isn't answering. Try again in a moment.")
            return True
        return False

    def moonlight_picker_items(self, kind):
        if kind == "ml_host":
            return [("browse", "Browse apps", ""), ("unpair", "Unpair PC", "")]
        if kind == "ml_preset":
            return list(PRESET_CHOICES)
        if kind == "ml_codec":
            return list(CODEC_CHOICES)
        if kind == "ml_bitrate":
            return list(BITRATE_CHOICES)
        if kind == "ml_game_preset":
            return list(GAME_PRESET_CHOICES)
        return None

    def moonlight_picker_chosen(self, kind):
        if kind == "ml_host":
            return None
        if kind == "ml_preset":
            return self.ml_settings.get("preset") or "auto"
        if kind == "ml_codec":
            return self.ml_settings.get("codec") or "auto"
        if kind == "ml_bitrate":
            return _safe_int(self.ml_settings.get("bitrate_kbps"), 20000)
        if kind == "ml_game_preset":
            gid = (self.picker or {}).get("game_id")
            ov = self.ml_game_overrides.get(gid)
            if isinstance(ov, dict) and ov.get("preset"):
                return ov["preset"]
            return "default"
        return None

    def moonlight_picker_title(self, p):
        kind = p.get("kind")
        if kind == "ml_host":
            h = self.ml_host(p.get("host_uuid"))
            return self.safe_text((h or {}).get("name") or "Paired PC", 60)
        if kind == "ml_preset":
            return "Quality preset"
        if kind == "ml_codec":
            return "Video codec"
        if kind == "ml_bitrate":
            return "Bitrate"
        if kind == "ml_game_preset":
            return "Stream preset"
        return None

    def moonlight_picker_choose(self, p, chosen):
        kind = p.get("kind")
        if kind == "ml_host":
            huuid = p.get("host_uuid")
            if chosen == "browse":
                self.open_moonlight_browse(host_uuid=huuid, back_to="settings")
            elif chosen == "unpair":
                h = self.ml_host(huuid) or {}
                self.confirm = {"cmd": "ml_unpair", "id": huuid, "name": h.get("name") or "this PC"}
                self.log("confirm_open", cmd="ml_unpair", id=huuid)
            return True
        if kind == "ml_preset":
            prev = dict(self.ml_settings)
            patch = dict(PRESET_PARAMS.get(chosen, {"preset": chosen}))
            self.ml_settings.update(patch)
            if self.sup.send(cmd="moonlight_settings_set", settings=patch):
                self.ml_pending_settings.append({"kind": "global", "game_id": None, "prev": prev})
            else:
                self.ml_settings = prev
                self.say("The console isn't answering. Try again in a moment.")
            return True
        if kind == "ml_codec":
            prev = dict(self.ml_settings)
            self.ml_settings["codec"] = chosen
            if self.sup.send(cmd="moonlight_settings_set", settings={"codec": chosen}):
                self.ml_pending_settings.append({"kind": "global", "game_id": None, "prev": prev})
            else:
                self.ml_settings = prev
                self.say("The console isn't answering. Try again in a moment.")
            return True
        if kind == "ml_bitrate":
            prev = dict(self.ml_settings)
            self.ml_settings["bitrate_kbps"] = int(chosen)
            if self.sup.send(cmd="moonlight_settings_set", settings={"bitrate_kbps": int(chosen)}):
                self.ml_pending_settings.append({"kind": "global", "game_id": None, "prev": prev})
            else:
                self.ml_settings = prev
                self.say("The console isn't answering. Try again in a moment.")
            return True
        if kind == "ml_game_preset":
            gid = p.get("game_id")
            had_prev = gid in self.ml_game_overrides
            raw_prev = self.ml_game_overrides.get(gid)
            prev_ov = dict(raw_prev) if isinstance(raw_prev, dict) else raw_prev
            if chosen == "default":
                self.ml_game_overrides[gid] = None
                payload = None
            else:
                patch = dict(PRESET_PARAMS.get(chosen, {"preset": chosen}))
                self.ml_game_overrides[gid] = patch
                payload = patch
            if self.sup.send(cmd="moonlight_settings_set", game_id=gid, settings=payload):
                self.ml_pending_game_preset = {"game_id": gid, "prev": prev_ov, "new": payload}
                self.ml_pending_settings.append({
                    "kind": "game", "game_id": gid, "had_prev": had_prev, "prev": prev_ov, "new": payload,
                })
            else:
                if had_prev:
                    self.ml_game_overrides[gid] = prev_ov
                else:
                    self.ml_game_overrides.pop(gid, None)
                self.say("The console isn't answering. Try again in a moment.")
            return True
        return False

    # ── GamePage & Live-stream overlay helpers ──
    def moonlight_game_preset_label(self, gid):
        ov = self.ml_game_overrides.get(gid)
        if not isinstance(ov, dict):
            rec = self.game_rec(gid) or {}
            ov = rec.get("stream_preset") if isinstance(rec.get("stream_preset"), dict) else None
        if isinstance(ov, dict) and ov.get("preset"):
            return preset_label(ov["preset"])
        return f"Default ({preset_label(self.ml_settings.get('preset'))})"

    def moonlight_page_status_view(self, rec):
        src = lib.moonlight_source(rec)
        host_name = self.safe_text(src.get("host_name") or "PC", 80)
        huuid = src.get("host_uuid")
        app_id = src.get("app_id")
        if ("game", rec.get("id")) == self.paused_key():
            return {"tone": "accent", "status": f"Streaming from {host_name}.", "icon": "pause",
                    "detail": "Choose Resume, Disconnect, or Quit PC Game.", "progress": -2.0}
        host = self.ml_host(huuid)
        st_key, st_label, _ = host_status_of(host) if host else ("asleep" if src.get("mac") else "unreachable",
                                                                  "Asleep" if src.get("mac") else "Unreachable",
                                                                  "muted")
        if st_key == "online":
            cur = _safe_int(host.get("current_game") if host else 0, 0)
            running = bool(cur and cur == _safe_int(app_id, -1))
            detail = "Running on your PC. Ready to resume." if running else "Ready to stream."
            return {"tone": "ok", "status": f"{host_name} · {st_label}", "icon": "", "detail": detail,
                    "progress": -2.0}
        if st_key == "asleep":
            wol = bool(self.ml_settings.get("wol_enabled", True)) and bool(src.get("mac") or (host or {}).get("mac"))
            detail = "Wake-on-LAN will wake your PC when you play." if wol else "Wake your PC to stream."
            return {"tone": "dim", "status": f"{host_name} · {st_label}", "icon": "", "detail": detail,
                    "progress": -2.0}
        return {"tone": "bad", "status": f"{host_name} · {st_label}", "icon": "bad",
                "detail": "Check that your PC and Sunshine are running.", "progress": -2.0}

    def moonlight_host_status_label(self, rec):
        src = lib.moonlight_source(rec)
        host = self.ml_host(src.get("host_uuid"))
        if host:
            return host_status_of(host)[1]
        return "Asleep" if src.get("mac") else "Unreachable"

    def moonlight_is_running_remote(self, rec):
        src = lib.moonlight_source(rec)
        huuid = src.get("host_uuid")
        app_id = _safe_int(src.get("app_id"), 0)
        if not huuid or app_id <= 0:
            return False
        host = self.ml_host(huuid)
        if not host:
            return False
        st_key, _, _ = host_status_of(host)
        if st_key != "online":
            return False
        cur = _safe_int(host.get("current_game"), 0) or _safe_int(self.ml_apps_current.get(huuid), 0)
        return cur == app_id

    def moonlight_quit_remote(self, gid, source="options"):
        rec = self.game_rec(gid) or {}
        src = lib.moonlight_source(rec)
        huuid = src.get("host_uuid")
        is_local_paused = ("game", gid) == self.paused_key()
        self.log("moonlight_quit_remote_press", source=source, game=gid, host_uuid=huuid,
                 close_stream=is_local_paused)
        if not huuid:
            if is_local_paused:
                return self.close_suspended(source)
            return
        req = {"cmd": "moonlight_quit_remote", "host_uuid": huuid}
        if is_local_paused:
            req["close_stream"] = True
        if self.sup.send(**req):
            self.ml_pending_quit_remote = huuid
            if is_local_paused:
                self.closing = True
        else:
            self.say("The console isn't answering. Try again in a moment.")

    # ── Supervisor reply / push event handlers ──
    def on_moonlight_ended(self, msg):
        """Handle Moonlight stream disconnect classification & friendly reconnect dialog.

        Returns True when handled (suppressing generic crash toast).
        """
        self.ml_waking = None
        is_rejected = msg.get("event") == "rejected"
        raw_reason = msg.get("reason") if isinstance(msg.get("reason"), str) else ""
        stream_reason = msg.get("stream_disconnect_reason")
        reconnectable = msg.get("reconnectable") is True
        gid = msg.get("game_id") or msg.get("game") or msg.get("id")
        if not isinstance(gid, str) or not gid:
            gid = (self.starting or {}).get("game") or ""
        gid = gid if isinstance(gid, str) and gid else ""
        rec = self.game_rec(gid) if gid else None
        is_ml = lib.is_moonlight(rec) if rec else False

        ml_reasons = ("host_unreachable", "host_not_paired", "cert_mismatch", "moonlight_offline")
        if not isinstance(stream_reason, str) and not reconnectable:
            if is_rejected and raw_reason in ml_reasons:
                stream_reason = raw_reason
                if raw_reason in ("host_unreachable", "moonlight_offline"):
                    reconnectable = True
            else:
                return False
        elif is_rejected and not isinstance(stream_reason, str) and raw_reason in ml_reasons:
            stream_reason = raw_reason

        src = lib.moonlight_source(rec)
        host_name = msg.get("host_name") if isinstance(msg.get("host_name"), str) and msg.get("host_name") else (
            src.get("host_name") or "your PC")
        if is_rejected:
            self.launch_failed()
        if reconnectable:
            self.confirm = {
                "cmd": "ml_reconnect",
                "id": gid,
                "name": self.name_of(gid) if gid and rec else host_name,
                "host_name": host_name,
                "reason": stream_reason or "network_lost",
                "rejected": is_rejected,
            }
            self.log("moonlight_disconnect_dialog", game=gid, host_name=host_name, reason=stream_reason,
                     rejected=is_rejected)
        elif stream_reason == "clean_disconnect":
            pass  # Player disconnected cleanly; no crash toast.
        elif stream_reason == "remote_closed":
            self.say(f"{self.title_of(msg)} closed on {host_name}.", quiet=True)
        elif stream_reason == "decoder_init_failed":
            self.say(f"Couldn't start video decoder for {host_name}. Try another codec in Settings > PC Streaming.")
        elif stream_reason == "host_not_paired":
            self.say(f"{host_name} isn't paired anymore. Pair it again in Settings > PC Streaming.")
        elif stream_reason == "cert_mismatch":
            self.say(f"Couldn't verify {host_name}'s security certificate. Re-pair it in Settings > PC Streaming.")
        elif stream_reason in ("host_unreachable", "moonlight_offline"):
            self.say(f"Couldn't reach {host_name}. Check that your PC is awake and Sunshine is running.")
        elif is_ml and is_rejected:
            self.say(f"Couldn't connect to {host_name}.")
        else:
            self.say(f"Lost connection to {host_name}.")
        self.sup.send(cmd="list")
        self.refresh_library()
        return True

    def on_moonlight_sup(self, msg):
        ev, rt = msg.get("event"), msg.get("reply_to")

        if ev == "moonlight_waking":
            st = msg.get("state")
            host_name = msg.get("host_name") if isinstance(msg.get("host_name"), str) and msg.get("host_name") else "your PC"
            gid = msg.get("game_id") if isinstance(msg.get("game_id"), str) else (self.starting or {}).get("game")
            elapsed = msg.get("elapsed_s")
            timeout = msg.get("timeout_s")
            elapsed_f = float(elapsed) if isinstance(elapsed, (int, float)) and not isinstance(elapsed, bool) else 0.0
            timeout_f = float(timeout) if isinstance(timeout, (int, float)) and not isinstance(timeout, bool) and timeout > 0 else 45.0
            if st in ("waking", "online"):
                self.ml_waking = {
                    "game_id": gid or "",
                    "host_uuid": msg.get("host_uuid") or "",
                    "host_name": host_name,
                    "state": st,
                    "elapsed_s": elapsed_f,
                    "timeout_s": timeout_f,
                }
                if self.starting is None and gid:
                    self.begin_launch({"game": gid})
            else:
                self.ml_waking = None
                if st == "timeout":
                    self.launch_failed()
                    self.say(f"{host_name} didn't wake up in time.")
                elif st == "cancelled":
                    self.cancelling = False
                    self.launch_failed()
            return True

        if ev == "moonlight_pair":
            st = msg.get("state")
            self.ml_pair_state = {**self.ml_pair_state, **msg}
            if st in ("pin", "pairing"):
                if self.screen == "moonlight_pair":
                    self.ml_pair_mode = "pin"
            elif st == "paired":
                host = msg.get("host")
                if isinstance(host, dict) and host.get("uuid"):
                    self.ml_hosts = [h for h in self.ml_hosts if h.get("uuid") != host["uuid"]] + [dict(host)]
                    self.ml_hosts_loaded = True
                if self.screen == "moonlight_pair":
                    self.ml_pair_mode = "paired"
                    self.ml_pair_post_sel = 0
                    self.ml_pair_pinned_steam = False
                self.refresh_moonlight_hosts()
            elif st == "failed":
                if self.screen == "moonlight_pair":
                    self.ml_pair_mode = "failed"
                    self.ml_pair_post_sel = 0
            elif st == "cancelled":
                if self.screen == "moonlight_pair" and self.ml_pair_mode == "pin":
                    self.ml_pair_mode = "discover"
                    self.ml_pair_state = {}
            return True

        if rt == "moonlight_hosts":
            self.ml_hosts_requested = False
            auto_route = self.ml_auto_route_browse
            self.ml_auto_route_browse = False
            if msg.get("ok"):
                hosts = msg.get("hosts")
                self.ml_hosts = [dict(h) for h in hosts if isinstance(h, dict) and isinstance(h.get("uuid"), str)] \
                    if isinstance(hosts, list) else []
                self.ml_hosts_loaded = True
                if self.ml_browse_host_uuid and not self.ml_host(self.ml_browse_host_uuid):
                    self.ml_browse_host_uuid = self.ml_hosts[0]["uuid"] if self.ml_hosts else None
                if (auto_route and self.ml_hosts and self.screen == "moonlight_pair"
                        and self.ml_pair_mode == "discover"):
                    self.open_moonlight_browse(back_to=self.ml_pair_from)
            return True

        if rt == "moonlight_discover":
            self.ml_discovering = False
            if msg.get("ok"):
                hosts = msg.get("hosts")
                self.ml_discovered = [dict(h) for h in hosts if isinstance(h, dict)] if isinstance(hosts, list) else []
                self.ml_discover_error = ""
            else:
                self.ml_discover_error = msg.get("detail") or msg.get("error") or "Couldn't scan the network."
            return True

        if rt == "moonlight_pair_start":
            if msg.get("ok"):
                self.ml_pair_state = {
                    **self.ml_pair_state,
                    "state": "pin",
                    "pin": str(msg.get("pin") or ""),
                    "address": msg.get("address") or self.ml_pair_state.get("address") or "",
                    "setup_url": msg.get("setup_url") or SUNSHINE_SETUP_URL,
                }
                if self.screen == "moonlight_pair":
                    self.ml_pair_mode = "pin"
            else:
                self.ml_pair_state["state"] = "failed"
                self.ml_pair_state["error"] = msg.get("detail") or msg.get("error") or "Couldn't start pairing."
                if self.screen == "moonlight_pair":
                    self.ml_pair_mode = "failed"
                    self.ml_pair_post_sel = 0
            return True

        if rt == "moonlight_pair_cancel":
            return True

        if rt == "moonlight_unpair":
            if msg.get("ok"):
                self.say("PC unpaired.")
                self.refresh_moonlight_hosts()
                self.refresh_library()
            else:
                self.say(msg.get("detail") or msg.get("error") or "Couldn't unpair that PC.")
            return True

        if rt == "moonlight_apps":
            self.ml_apps_loading = False
            if msg.get("ok"):
                host = msg.get("host") if isinstance(msg.get("host"), dict) else {}
                huuid = host.get("uuid") or self.ml_browse_host_uuid
                if huuid:
                    apps = msg.get("apps")
                    self.ml_apps[huuid] = [dict(a) for a in apps if isinstance(a, dict)] if isinstance(apps, list) else []
                    self.ml_apps_current[huuid] = _safe_int(msg.get("current_game"), 0)
                    if host:
                        for i, h in enumerate(self.ml_hosts):
                            if h.get("uuid") == huuid:
                                self.ml_hosts[i] = {**h, **host}
                self.ml_apps_error = ""
            else:
                self.ml_apps_error = msg.get("detail") or msg.get("error") or "Couldn't load apps from this PC."
            return True

        if rt == "moonlight_pin_app":
            pending = self.ml_pending_play
            self.ml_pending_play = None
            if msg.get("ok"):
                rec = msg.get("game") if isinstance(msg.get("game"), dict) else None
                if rec and rec.get("id"):
                    gid = rec["id"]
                    self.games = [g for g in self.games if g.get("id") != gid] + [dict(rec)]
                    src = lib.moonlight_source(rec)
                    huuid = src.get("host_uuid")
                    aid = src.get("app_id")
                    if huuid and huuid in self.ml_apps:
                        for a in self.ml_apps[huuid]:
                            if a.get("app_id") == aid:
                                a["pinned"] = True
                                a["game_id"] = gid
                    if pending and pending.get("host_uuid") == huuid and pending.get("app_id") == aid:
                        self.refresh_library()
                        if self.paused_key():
                            self.ask_switch(("game", gid), lib.display_name(rec))
                        else:
                            self.start_play(gid)
                        return True
                    self.say(f"Pinned {lib.display_name(rec)} to Library.")
                self.refresh_library()
            else:
                self.say(msg.get("detail") or msg.get("error") or "Couldn't pin that PC app.")
            return True

        if rt == "moonlight_unpin_app":
            pending = self.ml_pending_unpins.pop(0) if self.ml_pending_unpins else self.ml_pending_unpin
            self.ml_pending_unpin = self.ml_pending_unpins[0] if self.ml_pending_unpins else None
            if msg.get("ok"):
                gid = msg.get("game_id") or msg.get("id") or (pending or {}).get("game_id")
                huuid = msg.get("host_uuid") or (pending or {}).get("host_uuid")
                aid = msg.get("app_id")
                if aid is None and pending:
                    aid = pending.get("app_id")
                if gid:
                    rec = self.game_rec(gid)
                    if rec and (not huuid or aid is None):
                        src = lib.moonlight_source(rec)
                        huuid = huuid or src.get("host_uuid")
                        if aid is None:
                            aid = src.get("app_id")
                    self.games = [g for g in self.games if g.get("id") != gid]
                    if self.page == gid and self.screen == "game":
                        self.close_game()
                for u, apps in self.ml_apps.items():
                    for a in apps:
                        if (gid and a.get("game_id") == gid) or (huuid == u and aid is not None and a.get("app_id") == aid):
                            a["pinned"] = False
                            a["game_id"] = None
                self.say("Unpinned from Library.")
                self.refresh_library()
            else:
                self.say(msg.get("detail") or msg.get("error") or "Couldn't unpin that app.")
            return True

        if rt == "moonlight_quit_remote":
            huuid = self.ml_pending_quit_remote
            self.ml_pending_quit_remote = None
            if msg.get("ok"):
                if huuid:
                    self.ml_apps_current[huuid] = 0
                    for h in self.ml_hosts:
                        if h.get("uuid") == huuid:
                            h["current_game"] = 0
                    for a in self.ml_apps.get(huuid, []):
                        a["running"] = False
                if not msg.get("closed_stream"):
                    self.say("Closed the game on your PC.", quiet=True)
                self.refresh_moonlight_hosts()
                if huuid and huuid in self.ml_apps:
                    self.fetch_moonlight_apps(huuid, force=True)
            else:
                self.closing = False
                self.say(msg.get("detail") or msg.get("error") or "Couldn't quit the PC game.")
            return True

        if rt == "moonlight_settings_get":
            if msg.get("ok"):
                if isinstance(msg.get("settings"), dict):
                    self.ml_settings.update(msg["settings"])
                if isinstance(msg.get("effective"), dict) and not msg.get("game_id"):
                    self.ml_effective = dict(msg["effective"])
                gid = msg.get("game_id") or (self.page if self.screen == "game" else None)
                if gid and "game_override" in msg:
                    self.ml_game_overrides[gid] = dict(msg["game_override"]) if isinstance(msg["game_override"], dict) else None
            return True

        if rt == "moonlight_settings_set":
            pending = self.ml_pending_settings.pop(0) if self.ml_pending_settings else None
            if pending and pending.get("kind") == "game":
                self.ml_pending_game_preset = next(
                    ({"game_id": x["game_id"], "prev": x["prev"], "new": x["new"]}
                     for x in self.ml_pending_settings if x.get("kind") == "game"),
                    None,
                )
            gid = msg.get("game_id") or (pending.get("game_id") if pending and pending.get("kind") == "game" else None)
            if msg.get("ok"):
                if gid:
                    if "game_override" in msg:
                        ov = msg.get("game_override")
                        self.ml_game_overrides[gid] = dict(ov) if isinstance(ov, dict) else None
                else:
                    if isinstance(msg.get("settings"), dict):
                        self.ml_settings.update(msg["settings"])
                    if isinstance(msg.get("effective"), dict):
                        self.ml_effective = dict(msg["effective"])
            else:
                if pending:
                    if pending.get("kind") == "global" and isinstance(pending.get("prev"), dict):
                        self.ml_settings = dict(pending["prev"])
                    elif pending.get("kind") == "game":
                        pgid = pending.get("game_id")
                        if pgid:
                            if pending.get("had_prev"):
                                self.ml_game_overrides[pgid] = pending.get("prev")
                            else:
                                self.ml_game_overrides.pop(pgid, None)
                self.refresh_moonlight_settings(game_id=gid)
                self.say(msg.get("detail") or "Couldn't save streaming settings.")
            return True

        return False
