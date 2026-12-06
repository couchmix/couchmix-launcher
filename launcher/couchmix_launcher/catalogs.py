"""Controller browsing for followed catalogs. Fetch one visible row at a time."""

from . import library_ui as lib

CATALOG_WINDOW = 6


class CatalogScreen:
    def init_catalogs(self):
        self.catalogs = {}
        self.catalog_id = None
        self.catalog_back = "all"
        self.catalog_index = 0
        self.catalog_action = None
        self.catalog_offset = 0
        self.catalog_entries = []
        self.catalog_request = None
        self.catalog_dirty = False
        self.catalog_install = None

    def catalog_tiles(self):
        return [(("catalog", cid), rec) for cid, rec in self.catalogs.items()]

    def open_catalog(self, cid):
        self.catalog_back = self.screen if self.screen in ("home", "shelves") else "all"
        if self.catalog_back == "all":
            self.all_key = ("catalog", cid)
        self.bar = None
        self.set_screen("catalog")
        self.catalog_id = cid
        self.catalog_index = self.catalog_offset = 0
        self.catalog_entries = []
        self.catalog_action = None
        self.request_catalog_page()

    def request_catalog_page(self):
        if self.screen != "catalog":
            return
        offset = self.catalog_index // CATALOG_WINDOW * CATALOG_WINDOW
        if offset != self.catalog_offset:
            self.catalog_entries = []
        self.catalog_offset = offset
        if self.catalog_request:
            # While a row is in flight, scrolling or metadata events may ask
            # for another. Request the newest visible row when this one lands.
            self.catalog_dirty = True
            return
        if self.sup.send(cmd="catalog", id=self.catalog_id, offset=offset, limit=CATALOG_WINDOW):
            self.catalog_request = (self.catalog_id, offset)

    def on_catalog_sup(self, msg):
        cmd, ev = msg.get("reply_to"), msg.get("event")
        if ev == "catalogs_changed":
            self.sup.send(cmd="catalogs")
            if msg.get("id") == self.catalog_id:
                self.request_catalog_page()
        elif ev == "catalog_promoted":
            from_id = msg.get("from_id")
            cid = msg.get("id")
            summary = msg.get("catalog")
            if isinstance(from_id, str):
                self.downloads.pop(from_id, None)
                self.games = [g for g in self.games if g.get("id") != from_id]
            if isinstance(summary, dict) and isinstance(cid, str):
                self.catalogs[cid] = summary
            if self.screen == "game" and from_id and self.page == from_id and isinstance(cid, str):
                self.close_game()
                self.open_catalog(cid)
            self.sup.send(cmd="catalogs")
        elif ev == "catalog_metadata_changed":
            opening_row = self.catalog_request and not self.catalog_entries
            if opening_row or any(e["manifest"] == msg.get("manifest") for e in self.catalog_entries):
                self.request_catalog_page()
        elif cmd == "catalogs":
            if msg.get("ok"):
                self.catalogs = {rec["id"]: rec for rec in msg.get("catalogs") or []
                                 if isinstance(rec, dict) and isinstance(rec.get("id"), str)}
                if self.catalog_id not in self.catalogs:
                    if self.screen == "catalog":
                        self.confirm = None
                        self.set_screen(self.catalog_back)
                    elif self.screen == "game" and self.page_from == "catalog":
                        self.page_from = self.catalog_back
        elif cmd == "catalog":
            pending, self.catalog_request = self.catalog_request, None
            dirty, self.catalog_dirty = self.catalog_dirty, False
            if self.screen != "catalog":
                return True
            summary = msg.get("catalog") or {}
            offset = self.catalog_index // CATALOG_WINDOW * CATALOG_WINDOW
            if pending == (self.catalog_id, offset):
                if msg.get("ok") and summary.get("id") == self.catalog_id and msg.get("offset") == offset:
                    self.catalogs[self.catalog_id] = summary
                    self.catalog_offset = offset
                    self.catalog_entries = [g for g in msg.get("games") or []
                                            if isinstance(g, dict) and g.get("id") and g.get("manifest")]
                    self.catalog_index = min(self.catalog_index, max(0, summary["count"] - 1))
                    dirty |= self.catalog_index // CATALOG_WINDOW * CATALOG_WINDOW != offset
                elif not msg.get("ok"):
                    self.say(self.safe_text(msg.get("detail") or "Couldn't open this catalog."))
            if dirty:
                self.request_catalog_page()
        elif cmd == "unfollow_catalog":
            self.replied(cmd)
            if msg.get("ok"):
                self.sup.send(cmd="catalogs")
            else:
                self.say(self.safe_text(msg.get("detail") or "Couldn't unfollow this catalog."))
        else:
            return False
        return True

    def on_catalog_add(self, msg):
        installing, self.catalog_install = self.catalog_install, None
        if installing:
            if not msg.get("ok"):
                self.say(lib.add_error(msg))
                return True
            self.sup.send(cmd="library")
            selected = self.selected_catalog_entry() or {}
            if (self.screen == "catalog" and installing == (self.catalog_id, selected.get("id"))
                    and msg.get("id") == installing[1]):
                self.page_from = "catalog"
                self.open_game(installing[1])
            return True

        summary = msg.get("catalog")
        if not msg.get("ok") or not isinstance(summary, dict) or not summary.get("id"):
            return False
        self.catalogs[summary["id"]] = summary
        if self.screen == "add" and self.kb and self.kb.value() == self.add_url:
            self.close_add()
            if self.typing_catalog:
                self.catalog_draft = None
            else:
                self.add_draft = None
            self.open_catalog(summary["id"])
        return True

    def selected_catalog_entry(self):
        i = self.catalog_index - self.catalog_offset
        if 0 <= i < len(self.catalog_entries):
            return self.catalog_entries[i]
        return None

    def press_catalog(self, action):
        rec = self.catalogs.get(self.catalog_id) or {}
        count = rec.get("count", 0)
        if action == "back":
            return self.set_screen(self.catalog_back)
        if (not count or action == "down") and self.catalog_action is None:
            self.catalog_action = "refresh"
        if self.catalog_action:
            if action == "left":
                self.catalog_action = "refresh"
            elif action == "right":
                self.catalog_action = "unfollow"
            elif action == "up" and count:
                self.catalog_action = None
            elif action == "confirm":
                if self.catalog_action == "refresh":
                    if not self.sup.send(cmd="refresh_catalog", id=self.catalog_id):
                        self.say("The console isn't answering.")
                else:
                    self.confirm = {"cmd": "unfollow_catalog", "id": self.catalog_id, "name": rec.get("name", "")}
            return
        if action in ("left", "right", "lb", "rb"):
            step = {"left": -1, "right": 1, "lb": -CATALOG_WINDOW, "rb": CATALOG_WINDOW}[action]
            self.catalog_index = min(max(0, count - 1), max(0, self.catalog_index + step))
            if self.catalog_index // CATALOG_WINDOW * CATALOG_WINDOW != self.catalog_offset:
                self.request_catalog_page()
        elif action == "confirm":
            entry = self.selected_catalog_entry()
            if not entry:
                return
            if self.game_rec(entry["id"]) or entry.get("state"):
                self.page_from = "catalog"
                self.open_game(entry["id"])
            elif (entry.get("hardware_compat") or {}).get("status") == "refuse":
                compat = entry["hardware_compat"]
                self.say(self.safe_text(compat.get("detail") or lib.unplayable_sentence(compat["reason"])))
            elif self.catalog_install is None and self.add_pending is None:
                if self.send_add(cmd="add", url=entry["manifest"], kind="game"):
                    self.catalog_install = (self.catalog_id, entry["id"])
                else:
                    self.say(self.add_error)

    def catalog_view(self):
        if self.screen != "catalog":
            return {}
        rec = self.catalogs.get(self.catalog_id) or {}
        count = rec.get("count", 0)
        cards = []
        for entry in self.catalog_entries:
            record = {**entry, "url": entry["manifest"], **(self.game_rec(entry["id"]) or {})}
            card = self.tile(("game", entry["id"]), record)
            if record.get("state") == "installed" and not card["badge"]:
                card.update(badge="Installed", brief="Installed", icon="check")
            elif not record.get("state") and lib.state_of(record, self.downloads.get(entry["id"])) == "not_installed":
                if (entry.get("hardware_compat") or {}).get("status") == "refuse":
                    card.update(badge="Can't run", brief="Can't run", tone="coral", icon="bad")
                elif entry.get("available") is False:
                    card.update(badge="Game details unavailable", brief="Unavailable", tone="coral", icon="bad")
                else:
                    card.update(badge="", brief="", icon="", tone="text")
            cards.append(card)
        entry = self.selected_catalog_entry() or {}
        err = rec.get("error") or {}
        status = ""
        if rec.get("loading"):
            status = "Refreshing catalog…"
        elif err:
            status = self.safe_text(err.get("detail") or "Couldn't refresh the catalog.")
        elif not self.sup.up:
            status = "The console isn't answering."
        elif not count:
            status = "This catalog has no games yet."
        elif not cards:
            status = "Loading games…"
        add = "Add add-on" if entry.get("kind") == "addon" else "Add game"  # an add-on attaches to its game
        owned = entry and (entry.get("state") or self.game_rec(entry["id"]))
        choice = "Game info" if owned else add
        compat = entry.get("hardware_compat") or {}
        notes = []
        if compat.get("status") == "refuse" and not owned:
            choice = "Why it can't run"
            notes.append(compat.get("detail") or lib.unplayable_sentence(compat["reason"]))
        elif compat.get("status") == "warn":
            notes.extend(compat.get("warnings", []))
        if entry.get("note"):
            notes.append(entry["note"])
        return {
            "title": self.safe_text(rec.get("name") or "Catalog"),
            "description": self.safe_text(rec.get("description") or ""),
            "status": status, "error": bool(err), "count": count,
            "cards": cards, "index": self.catalog_index - self.catalog_offset,
            "position": self.catalog_index + 1 if count else 0,
            "action": self.catalog_action or ("" if count else "refresh"),
            "note": self.safe_text(" ".join(notes)),
            "gameDescription": self.safe_text(entry.get("description") or ""),
            "confirmHint": f"{self.glyph('A')}  {choice}",
            "pageHint": f"{self.glyph('LB')}/{self.glyph('RB')}  Page",
            "adding": bool(self.catalog_install),
        }
