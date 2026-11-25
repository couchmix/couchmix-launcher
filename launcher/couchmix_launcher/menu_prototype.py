"""Opt-in menu exploration. Uses the current player's records and the existing service screens."""
from . import library_ui as lib, osk
from .console import Console, SECTIONS
from .wave34_ui import is_stream_only

TABS = ("home", "library", "search", "avatar", "gear")
SHELVES = ("Continue Playing", "Featured Picks", "Couch Co-op", "Old School Classics",
           "Indie Gems & Quick Play", "Console Streaming", "Your Libraries", "Browse by Genre")
GENRES = {
    "Arcade": ("breakout", "planetoid", "exolon", "sub-strike"),
    "Adventure": ("mansion", "pathfinder", "pixelcrypt", "lantern-keep"),
    "Puzzle": ("blocks4", "columns", "blocks-party"),
    "Action": ("unit-4", "knights", "exolon"),
    "Racing": ("neon-drift", "starfield-racer"),
    "Platformer": ("snowline", "pixelcrypt"),
}
SERVICES = {"pc": "PC", "playstation": "PlayStation", "xcloud": "Xbox Cloud Gaming", "gfn": "GeForce NOW"}


class MenuPrototype(Console):
    def __init__(self, *args, **kwargs):
        self.first_shelf = 0
        self.shelf_positions = {}
        self.shelf = 0
        self.item_index = 0
        self.library_filter = "All games"
        self.library_sort = "Recently played"
        self.search_genre = ""
        self.search_keys = osk.Keyboard("", names=True)
        self.search_keys.max_len = 80
        self.editing_search = False
        self.search_field = True
        super().__init__(*args, **kwargs)

    def to_home(self):
        self.first_shelf = self.shelf = self.item_index = 0
        super().to_home()

    def press_bar(self, action):
        if action in ("left", "right"):
            i = TABS.index(self.bar)
            self.focus_tab(TABS[max(0, min(len(TABS) - 1, i + (1 if action == "right" else -1)))])
        elif action in ("down", "back") and self.bar in ("home", "search"):
            self.browsing_tabs = False
            self.bar = None
            if action == "back":
                self.to_home()
        elif action == "confirm" and self.bar in ("home", "search"):
            target = self.bar
            self.to_home()
            if target == "search":
                self.start_search()
        elif self.bar not in ("home", "search"):
            super().press_bar(action)

    def load_catalogs(self):
        if self.has_library and self.sup.up:
            for tab in self.catalog_games:
                if not self.catalog_loading.get(tab):
                    self.fetch_catalog_tab(catalog=tab)

    def on_library(self, msg):
        first = not self.has_library
        super().on_library(msg)
        if first and self.has_library:
            self.load_catalogs()

    def start_search(self, genre=""):
        self.load_catalogs()
        self.search_genre = genre
        self.search_field = not genre
        self.editing_search = False
        self.search_keys.clear()
        self.item_index = 0
        self.set_screen("search")

    def all_items(self):
        games = self.game_items()
        if self.library_filter == "Streamed":
            games = [(k, r) for k, r in games if r and self.is_stream(r)]
        elif self.library_filter == "Installed":
            games = [(k, r) for k, r in games if not r or
                     (r.get("state") == "installed" and not self.is_stream(r))]
        if self.library_sort == "A–Z":
            games.sort(key=lambda item: (lib.display_name(item[1]) if item[1] else item[0][-1]).casefold())
        elif self.library_sort == "Most played":
            games.sort(key=lambda item: (item[1] or {}).get("playtime_s") or 0, reverse=True)
        return games + ([(("add",), None)] if self.has_library else [])

    def all_actions(self):
        return [{"id": "filter", "label": self.library_filter, "glyph": self.glyph("X")},
                {"id": "sort", "label": self.library_sort, "glyph": self.glyph("Y")}]

    def all_extra_actions(self):
        return []

    def press_all(self, action):
        if action == "x":
            filters = ("All games", "Installed", "Streamed")
            self.library_filter = filters[(filters.index(self.library_filter) + 1) % len(filters)]
        elif action == "y":
            sorts = ("Recently played", "A–Z", "Most played")
            self.library_sort = sorts[(sorts.index(self.library_sort) + 1) % len(sorts)]
        else:
            return super().press_all(action)
        self.all_key = None
        self.all_idx = self.all_row = 0

    def catalog_entries(self):
        sources = [(tab, games) for tab, games in self.catalog_games.items()]
        sources += [("itch", self.itch_lib_games), ("gog", self.gog_games)]
        sources.extend(("itch", group.get("games", [])) for group in self.itch_picks)
        sources.extend(self.cloud_games.items())
        seen = {r["id"] for r in self.games}
        entries = []
        for source, games in sources:
            for game in games:
                gid = str(game.get("id") or game.get("item_id") or game.get("title") or "")
                if gid and gid not in seen:
                    seen.add(gid)
                    entries.append((("listing", source, gid), game))
        return entries

    def entries(self, shelf):
        games = self.game_items()
        if self.screen == "search":
            if self.search_keys.text or self.search_genre:
                return [(k, r) for k, r in games + self.catalog_entries() if r and
                        self.search_keys.text.casefold() in (r.get("title") or lib.display_name(r)).casefold() and
                        (not self.search_genre or self.matches_genre(r, self.search_genre))]
            shelf = 7
        if shelf == 0:
            return self.row_items()
        if shelf == 5:
            connected = [(("host", h["uuid"]), {"name": h.get("name") or "PC"}) for h in self.ml_hosts if h.get("uuid")]
            connected += [(("service", "playstation"), {"name": h.get("host_name") or "PlayStation"})
                          for h in self.ps_consoles]
            connected += [(("service", p), {"name": SERVICES[p]}) for p in ("xcloud", "gfn")
                          if self.cloud_accts[p].get("linked")]
            if connected:
                return connected + [(k, r) for k, r in games if r and self.is_stream(r)] + [(("connect",), {"name": "Connect another…"})]
            return [(("service", k), {"name": v}) for k, v in SERVICES.items()]
        if shelf == 6:
            return [(("store", s), {"name": s}) for s in ("itch.io", "GOG.com")]
        if shelf == 7:
            return [(("genre", g), {"name": g}) for g in GENRES]
        if shelf == 2:
            return [(k, r) for k, r in games if r and isinstance(r.get("players"), int) and r["players"] > 1]
        if shelf == 3:
            return [(k, r) for k, r in games if r and any(self.matches_genre(r, g) for g in ("Arcade", "Puzzle"))]
        if shelf == 4:
            return [(k, r) for k, r in games if r and k[-1] in ("pixelcrypt", "snowline", "planetoid", "blocks4")]
        picks = self.catalog_entries()
        if picks:
            return picks + games
        featured = {"mansion", "pathfinder", "exolon"}
        return sorted(games, key=lambda item: (item[0][-1] not in featured, item[0][-1]))

    @staticmethod
    def matches_genre(rec, genre):
        tags = rec.get("genres") or rec.get("tags") or []
        return rec.get("id") in GENRES.get(genre, ()) or genre.casefold() in [str(t).casefold() for t in tags]

    @staticmethod
    def is_stream(rec):
        return lib.is_moonlight(rec) or is_stream_only(rec) or str(rec.get("adapter", "")).startswith(("cloud-", "chiaki"))

    def tile(self, key, rec):
        t = super().tile(key, rec)
        if key[0] == "add":
            t["name"] = "Add your own games"
        if t["badge"] == "Not installed":
            t.update(brief="", icon="busy")
        elif rec and self.is_stream(rec) and not t["badge"]:
            t.update(badge="Stream", brief="", icon="cast")
        return t

    def cards(self, entries):
        cards = []
        for key, rec in entries:
            if key[0] in ("cart", "game", "all"):
                cards.append(self.tile(key, rec))
            elif key[0] == "listing":
                cloud = key[1] in ("xcloud", "gfn")
                cards.append(dict(kind="game", name=rec.get("title") or rec.get("name") or key[-1],
                                  cover=self._tile_cover(rec, key[-1]), badge="Stream" if cloud else "Download",
                                  icon="cast" if cloud else "busy", brief=""))
            else:
                cards.append({"kind": key[0], "name": rec["name"]})
        return cards

    def home_view(self):
        view = super().home_view()
        view["prototype"] = True
        if self.screen in ("home", "shelves") and not self.pmenu:
            current = 0 if self.screen == "home" else self.shelf
            self.first_shelf = max(current - 1, min(self.first_shelf, current))
            rows = []
            for i, title in enumerate(SHELVES):
                entries = self.entries(i)
                selected = view["focus"] if i == 0 else self.item_index if i == current else self.shelf_positions.get(i, 0)
                selected = min(selected, max(0, len(entries) - 1))
                first = selected // 6 * 6
                rows.append(dict(title=title, cards=self.cards(entries[first:first + 6]), index=selected - first))
            view["browse"] = dict(rows=rows, current=current, first=self.first_shelf)
            return view
        if self.screen not in ("search", "connections"):
            return view
        entries = self.visible_entries()
        self.item_index = min(self.item_index, max(0, len(entries) - 1))
        first = self.item_index // 6 * 6
        title = SHELVES[self.shelf]
        if self.screen == "search":
            title = self.search_genre or ("Search results" if self.search_keys.text else "Browse by Genre")
        elif self.screen == "connections":
            title = "Connect a device or service"
        kb = self.search_keys
        view["browse"] = dict(title=title, cards=self.cards(entries[first:first + 6]), index=self.item_index - first,
                              count=len(entries), query=kb.text, field=self.search_field, editing=self.editing_search,
                              keyRow=kb.row, keyCol=kb.focused().col if kb.focused() else -1, shift=kb.shift)
        return view

    def visible_entries(self):
        if self.screen == "connections":
            return [(("service", k), {"name": v}) for k, v in SERVICES.items()]
        return self.entries(self.shelf)

    def press_home(self, action):
        if self.screen not in ("shelves", "search", "connections"):
            if self.screen == "home" and not self.bar and action == "down":
                self.shelf = 1
                self.item_index = self.shelf_positions.get(1, 0)
                return self.set_screen("shelves")
            if self.screen == "home" and not self.bar and action == "up":
                return self.focus_tab("home")
            return super().press_home(action)
        search = self.screen == "search"
        if search and self.editing_search:
            return self.press_search_keys(action)
        if search and self.search_field:
            if action == "x":
                self.search_keys.backspace()
                return
            if action == "confirm":
                self.editing_search = True
            elif action == "down":
                self.search_field = False
            elif action == "up":
                self.focus_tab("search")
            elif action == "back":
                self.to_home()
            return
        items = self.visible_entries()
        if action in ("left", "right"):
            self.item_index = max(0, min(len(items) - 1, self.item_index + (1 if action == "right" else -1)))
        elif action == "confirm" and items:
            self.select_entry(*items[min(self.item_index, len(items) - 1)])
        elif search and action == "up":
            self.search_field = True
        elif search and action == "back" and (self.search_genre or self.search_keys.text):
            self.start_search()
        elif action == "back":
            if self.screen == "connections":
                self.set_screen("shelves")
            else:
                self.to_home()
        elif self.screen == "shelves" and action in ("up", "down"):
            self.shelf_positions[self.shelf] = self.item_index
            self.shelf = max(0, min(len(SHELVES) - 1, self.shelf + (1 if action == "down" else -1)))
            self.item_index = self.shelf_positions.get(self.shelf, 0)
            if not self.shelf:
                self.set_screen("home")
            elif self.shelf == 5:
                self.refresh_streaming_status()

    def select_entry(self, key, rec):
        kind = key[0]
        if kind == "game":
            self.page_from = self.screen
            self.open_game(key[1])
        elif kind == "listing":
            origin = self.screen
            source = key[1]
            if source in ("xcloud", "gfn"):
                self.open_cloud_game(source, rec)
            elif source == "itch":
                self.open_itch_game(rec)
            elif source == "gog":
                self.open_gog_game(rec)
            else:
                self.open_catalog_game(rec)
            self.page_from = origin
        elif kind == "cart":
            self.choose(key)
        elif kind == "genre":
            self.start_search(key[1])
        elif kind == "connect":
            self.item_index = 0
            self.set_screen("connections")
        elif kind == "store":
            if key[1] == "itch.io":
                self.open_itch_browse(back_to="home")
            else:
                self.open_gog_browse(back_to="home")
        elif kind == "host":
            self.open_moonlight_browse(key[1], back_to="home")
        elif key[1] == "pc":
            self.open_moonlight_pair(back_to="home")
        else:
            self.open_streaming_browse(back_to="home", tab=key[1])

    def typing(self):
        if self.screen == "search" and self.search_field and not self.browsing_tabs:
            return self.at_screens() and not (self.dialog_key() or self.power_menu)
        return super().typing()

    def type_text(self, text, paste=False):
        if self.screen == "search" and self.typing():
            self.search_genre = ""
            self.search_keys.type_text(text, paste)
            self.item_index = 0
        else:
            super().type_text(text, paste)

    def caret_home_end(self, end):
        if self.screen == "search":
            if end:
                self.search_keys.caret_end()
            else:
                self.search_keys.caret_home()
        else:
            super().caret_home_end(end)

    def press_search_keys(self, action):
        kb = self.search_keys
        moves = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}
        if action in moves:
            kb.move(*moves[action])
        elif action in ("start", "back") or (action == "confirm" and kb.press() == "submit"):
            self.editing_search = False
            self.search_field = False
        elif action == "x":
            kb.backspace()
        elif action == "y":
            kb.toggle_shift()
        self.search_genre = ""
        self.item_index = 0

    def pmenu_view(self):
        view = super().pmenu_view()
        if view:
            view["linkedRow"] = self.pmenu.get("linkedRow", 0)
            view["linkedAccounts"] += [dict(id=p, label=SERVICES[p], detail="Linked" if self.cloud_accts[p].get("linked")
                                           else "Link account") for p in ("xcloud", "gfn")]
        return view

    def press_pmenu(self, action):
        m = self.pmenu
        if m["inside"] and m["section"] == 1:
            i = m.get("linkedRow", 0)
            if action in ("up", "down"):
                m["linkedRow"] = max(0, min(4, i + (1 if action == "down" else -1)))
                return
            if action == "confirm" and i >= 3:
                self.pmenu = None
                return self.open_streaming_browse(back_to="home", tab=("xcloud", "gfn")[i - 3])
        return super().press_pmenu(action)

    def moonlight_groups(self):
        devices, quality = super().moonlight_groups()
        rows = [r for r in devices["rows"] if r.get("kind") != "info"]
        rows.append(self.setting_row("action", "PlayStation Remote Play", "Pair or manage", ("ps_devices",)))
        return [self.setting_group("Devices", rows, window=3), quality]

    def settings_view(self):
        view = super().settings_view()
        if view:
            view["sections"][next(i for i, sec in enumerate(SECTIONS) if sec[0] == "moonlight")]["label"] = "Console Streaming"
        return view

    def setting_do(self, act):
        if act[0] == "ps_devices":
            return self.open_streaming_browse(back_to="settings", tab="playstation")
        return super().setting_do(act)

    def hints_for(self):
        if self.screen in ("shelves", "search", "connections") and not (self.browsing_tabs or self.dialog_key() or self.power_menu):
            if self.screen == "search" and self.editing_search:
                return [("B", "Back"), ("X", "Delete"), ("Start", "Search"), ("A", "Type")]
            return [("B", "Back"), ("A", "Select")]
        return super().hints_for()
