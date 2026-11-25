"""QR uploads of Godot cartridges from another device on the LAN."""
from . import qr


def safe_qr(url):
    if not isinstance(url, str) or not url:
        return {"size": 0, "modules": []}
    try:
        return qr.encode(url)
    except ValueError:
        return {"size": 0, "modules": []}


def _empty_landrop():
    return {
        "active": False,
        "starting": False,
        "url": "",
        "drops": [],
        "error": "",
    }


class LanDropScreen:
    def init_landrop(self):
        self.landrop_from = "all"
        self.landrop_state = _empty_landrop()

    def on_landrop_sup_down(self):
        if self.landrop_state.get("active") or self.landrop_state.get("starting"):
            self.landrop_state["active"] = False
            self.landrop_state["starting"] = False
            self.landrop_state["error"] = "Lost touch with the console."

    def open_lan_drop(self, back_to):
        self.landrop_from = back_to
        st = _empty_landrop()
        st["starting"] = True
        self.landrop_state = st
        self.set_screen("landrop")
        if not self.sup.send(cmd="lan_drop_start"):
            self.landrop_state["starting"] = False
            self.landrop_state["error"] = "The console isn't answering."

    def stop_lan_drop_server(self):
        if self.landrop_state.get("active") or self.landrop_state.get("starting"):
            self.sup.send(cmd="lan_drop_stop")
        self.landrop_state = _empty_landrop()

    def close_lan_drop(self):
        self.set_screen(self.landrop_from)

    def press_landrop(self, action):
        if action == "back":
            return self.close_lan_drop()
        if action == "x":
            if self.sup.up:
                self.sup.send(cmd="lan_drop_status")
            return
        if action == "confirm" and not self.landrop_state.get("active") and not self.landrop_state.get("starting"):
            self.open_lan_drop(self.landrop_from)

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
            else:
                tone = "muted"
            out.append({
                "id": str(d.get("id") or ""),
                "filename": self.safe_text(d.get("filename") or "", 120),
                "title": self.safe_text(d.get("title") or d.get("name") or d.get("filename") or "Dropped file", 120),
                "status": self.safe_text(d.get("detail") or d.get("reason") or d.get("error") or st, 160),
                "state": low,
                "tone": tone,
            })
        return out

    def _apply_landrop_payload(self, msg):
        st = self.landrop_state
        prev_count = len(st.get("drops") or [])
        if "active" in msg:
            st["active"] = bool(msg.get("active"))
        if isinstance(msg.get("url"), str):
            st["url"] = msg["url"]
        elif msg.get("active") is False:
            st["url"] = ""
        if isinstance(msg.get("drops"), list):
            st["drops"] = [dict(d) for d in msg["drops"] if isinstance(d, dict)]
        if msg.get("error"):
            st["error"] = str(msg.get("detail") or msg.get("error"))
        elif st["active"]:
            st["error"] = ""
        if len(st.get("drops") or []) > prev_count:
            self.refresh_library()

    def landrop_view(self):
        if self.screen != "landrop":
            return {}
        st = self.landrop_state
        active = bool(st.get("active"))
        url = st.get("url") if isinstance(st.get("url"), str) else ""
        return {
            "active": active,
            "starting": bool(st.get("starting")),
            "url": url,
            "qr": safe_qr(url) if active and url else {"size": 0, "modules": []},
            "drops": self._normalize_drops(st.get("drops")),
            "error": self.safe_text(st.get("error") or "", 300),
        }

    def on_landrop_sup(self, msg):
        ev, rt = msg.get("event"), msg.get("reply_to")

        if ev == "lan_drop":
            if self.screen == "landrop" or msg.get("active") is False:
                self._apply_landrop_payload(msg)
                self.landrop_state["starting"] = False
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

        return False
