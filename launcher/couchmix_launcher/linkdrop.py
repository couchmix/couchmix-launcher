"""Temporary Wi-Fi QR link-entry server state for the Add Game screen."""
from . import qr


def safe_qr(url):
    if not isinstance(url, str) or not url:
        return {"size": 0, "modules": []}
    try:
        return qr.encode(url)
    except ValueError:
        return {"size": 0, "modules": []}


def _empty_linkdrop():
    return {
        "active": False,
        "starting": False,
        "url": "",
        "links": [],
        "error": "",
    }


class LinkDropScreen:
    def init_linkdrop(self):
        self.linkdrop_state = _empty_linkdrop()
        self.linkdrop_btn = 0

    def on_linkdrop_sup_down(self):
        if self.linkdrop_state.get("active") or self.linkdrop_state.get("starting"):
            self.linkdrop_state["active"] = False
            self.linkdrop_state["starting"] = False
            self.linkdrop_state["error"] = "Lost touch with the console."

    def start_link_drop_server(self):
        st = _empty_linkdrop()
        st["starting"] = True
        self.linkdrop_state = st
        self.linkdrop_btn = 0
        if not self.sup.send(cmd="link_drop_start", scene=self.room_scene()):
            self.linkdrop_state["starting"] = False
            self.linkdrop_state["error"] = "The console isn't answering."

    def stop_link_drop_server(self):
        if self.linkdrop_state.get("active") or self.linkdrop_state.get("starting"):
            self.sup.send(cmd="link_drop_stop")
        self.linkdrop_state = _empty_linkdrop()
        self.linkdrop_btn = 0

    def linkdrop_buttons(self):
        st = self.linkdrop_state
        btns = []
        if not st.get("active") and not st.get("starting"):
            btns.append(("restart", "Restart QR code"))
        btns += [("osk", "Type a game link"), ("catalog", "Type a catalog link")]
        return btns

    def _normalize_links(self, raw_links):
        if not isinstance(raw_links, list):
            return []
        out = []
        for item in raw_links:
            if not isinstance(item, dict):
                continue
            tone = "bad" if item.get("tone") == "bad" else "ok"
            out.append({
                "url": self.safe_text(item.get("url") or "", 160),
                "title": self.safe_text(item.get("title") or item.get("url") or "Link", 120),
                "status": self.safe_text(item.get("status") or ("Added" if tone == "ok" else "Error"), 160),
                "tone": tone,
            })
        return out

    def _apply_linkdrop_payload(self, msg):
        st = self.linkdrop_state
        prev_links = st.get("links") or []
        prev_count = len(prev_links)
        prev_statuses = [
            (item.get("entry_id"), item.get("id"), item.get("status"), item.get("tone"))
            for item in prev_links
        ]
        if "active" in msg:
            st["active"] = bool(msg.get("active"))
        if isinstance(msg.get("url"), str):
            st["url"] = msg["url"]
        elif msg.get("active") is False:
            st["url"] = ""
        if isinstance(msg.get("links"), list):
            st["links"] = [dict(item) for item in msg["links"] if isinstance(item, dict)]
        if msg.get("error"):
            st["error"] = str(msg.get("detail") or msg.get("error"))
        elif st["active"]:
            st["error"] = ""
        btns = self.linkdrop_buttons()
        self.linkdrop_btn = max(0, min(self.linkdrop_btn, len(btns) - 1))
        cur_links = st.get("links") or []
        cur_statuses = [
            (item.get("entry_id"), item.get("id"), item.get("status"), item.get("tone"))
            for item in cur_links
        ]
        if len(cur_links) > prev_count:
            self.refresh_library()
        elif cur_statuses != prev_statuses:
            changed_non_progress = any(
                not str(cur[2] or "").startswith("Uploading ")
                for cur, old in zip(cur_statuses, prev_statuses)
                if cur != old
            )
            if changed_non_progress:
                self.refresh_library()

    def linkdrop_view(self):
        st = self.linkdrop_state
        active = bool(st.get("active"))
        url = st.get("url") if isinstance(st.get("url"), str) else ""
        btns = self.linkdrop_buttons()
        idx = max(0, min(self.linkdrop_btn, len(btns) - 1))
        return {
            "qrMode": True,
            "active": active,
            "starting": bool(st.get("starting")),
            "url": url,
            "qr": safe_qr(url) if active and url else {"size": 0, "modules": []},
            "links": self._normalize_links(st.get("links")),
            "error": self.safe_text(st.get("error") or "", 300),
            "buttons": [{"id": bid, "label": label} for bid, label in btns],
            "buttonIndex": idx,
        }

    def on_linkdrop_sup(self, msg):
        ev, rt = msg.get("event"), msg.get("reply_to")
        in_qr_add = self.screen == "add" and self.kb is None

        if ev == "link_drop":
            if in_qr_add or msg.get("active") is False:
                self._apply_linkdrop_payload(msg)
                self.linkdrop_state["starting"] = False
            return True

        if rt == "link_drop_start":
            if not in_qr_add:
                if msg.get("ok") and msg.get("active"):
                    self.sup.send(cmd="link_drop_stop")
                return True
            self.linkdrop_state["starting"] = False
            if msg.get("ok"):
                self._apply_linkdrop_payload(msg)
                self.linkdrop_state["error"] = ""
            else:
                self.linkdrop_state["active"] = False
                self.linkdrop_state["error"] = str(
                    msg.get("detail") or msg.get("error") or "Couldn't start QR link input."
                )
            return True

        if rt == "link_drop_stop":
            self.linkdrop_state["active"] = False
            self.linkdrop_state["starting"] = False
            return True

        if rt == "link_drop_status":
            if msg.get("ok") and in_qr_add:
                self._apply_linkdrop_payload(msg)
            return True

        return False
