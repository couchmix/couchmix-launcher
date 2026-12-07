"""Home shelves, Library filters and Search navigation for the launcher."""
from . import library_ui as lib, osk
from .console import Console, number
from .steam_ui import controller_ready

TABS = ("home", "library", "search", "avatar", "gear")
# Home with nothing to play yet: one shelf, of how to get a game on.
EMPTY_SHELF = "Get started"


class LauncherMenus(Console):
    def __init__(self, *args, **kwargs):
        self.first_shelf = 0
        self.shelf_positions = {}
        self.shelf = 0
        self.item_index = 0
        self.search_keys = osk.Keyboard("", names=True)
        self.search_keys.max_len = 80
        self.editing_search = False
        self.search_field = True
        super().__init__(*args, **kwargs)

    def to_home(self):
        self.first_shelf = self.shelf = self.item_index = 0
        super().to_home()

    def on_sup(self, msg):
        super().on_sup(msg)
        self.leave_empty_shelves()

    def close_game(self):
        super().close_game()
        self.leave_empty_shelves()

    def leave_empty_shelves(self):
        if (self.screen == "shelves" and not any(self.visible_in_browse(g) for g in self.games)
                and len(self.collections()) == 1):
            self.to_home()

    def press_bar(self, action):
        if action in ("left", "right"):
            i = TABS.index(self.bar)
            j = max(0, min(len(TABS) - 1, i + (1 if action == "right" else -1)))
            if j != i:
                self.focus_tab(TABS[j])
                self.log("focus_moved", screen=self.screen, **{"from": TABS[i], "to": TABS[j]})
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

    def start_search(self):
        self.search_field = True
        self.editing_search = False
        self.search_keys.clear()
        self.item_index = 0
        self.set_screen("search")

    def free_items(self, owned):
        for gid, store in self.steam_free.items():
            local = owned.get(gid)
            if self.visible_in_browse(local or self.steam_history.get(gid) or store):
                yield ("game", gid), local or store

    def collections(self):
        games = self.game_items()
        owned = {g["id"]: g for g in self.games}
        free = list(self.free_items(owned))
        rows = [(EMPTY_SHELF if self.empty_library() else "Continue Playing", self.row_items())]
        if games:
            rows.append(("Library", games))
        coop = [(k, r) for k, r in games if (number(r.get("players")) or 0) > 1]
        if coop:
            rows.append(("Couch Co-op", coop))
        ready = [(k, r) for k, r in games if controller_ready(r)]
        if ready:
            rows.append(("Great with a Controller", ready))
        played = [(k, r) for k, r in games if (number(r.get("playtime_s")) or 0) > 0]
        played.extend((("game", gid), rec) for gid, rec in self.steam_history.items()
                      if gid not in owned and self.visible_in_browse(rec))
        if played:
            played.sort(key=lambda item: item[1]["playtime_s"], reverse=True)
            rows.append(("Most Played", played))
        if free:
            rows.append(("Free on Steam", free))
        return rows

    def entries(self, shelf):
        if self.screen == "search":
            games = self.game_items()
            owned = {g["id"]: g for g in self.games}
            games.extend((key, rec) for key, rec in self.free_items(owned) if key[1] not in owned)
            query = self.search_keys.text.casefold()
            return [(key, rec) for key, rec in games if query in lib.display_name(rec).casefold()]
        rows = self.collections()
        return rows[min(shelf, len(rows) - 1)][1]

    def cards(self, entries):
        return [self.tile(key, rec) for key, rec in entries]

    def home_view(self):
        # Save the selected place once the library has restored it.
        focus = self.row_index()
        if self.place_pending is None:
            self.keep_place()
        if self.screen in ("home", "shelves") and not self.pmenu:
            collections = self.collections()
            self.shelf = min(self.shelf, len(collections) - 1)
            current = 0 if self.screen == "home" else self.shelf
            self.first_shelf = max(current - 1, min(self.first_shelf, current))
            rows = []
            for i, (title, entries) in enumerate(collections):
                selected = focus if i == 0 else self.item_index if i == current else self.shelf_positions.get(i, 0)
                selected = min(selected, max(0, len(entries) - 1))
                first = selected // 6 * 6
                rows.append(dict(title=title, cards=self.cards(entries[first:first + 6]), index=selected - first))
            return {"browse": dict(rows=rows, current=current, first=self.first_shelf,
                                   hint="")}
        if self.screen != "search":
            return {}
        entries = self.entries(self.shelf)
        self.item_index = min(self.item_index, max(0, len(entries) - 1))
        first = self.item_index // 6 * 6
        title = "Search results" if self.search_keys.text else "All games"
        kb = self.search_keys
        return {"browse": dict(title=title, cards=self.cards(entries[first:first + 6]), index=self.item_index - first,
                               count=len(entries), query=kb.text, field=self.search_field, editing=self.editing_search,
                               keyRow=kb.row, keyCol=kb.focused().col if kb.focused() else -1, shift=kb.shift)}

    def press_home(self, action):
        if self.screen not in ("shelves", "search"):
            if self.screen == "home" and not self.bar and action == "down" and len(self.collections()) > 1:
                self.shelf = 1
                self.item_index = self.shelf_positions.get(1, 0)
                return self.set_screen("shelves")
            if self.screen == "home" and not self.bar and action == "up":
                self.log("focus_moved", screen="home", **{"from": self.row_index(), "to": "home"})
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
        items = self.entries(self.shelf)
        if action in ("left", "right"):
            self.item_index = max(0, min(len(items) - 1, self.item_index + (1 if action == "right" else -1)))
        elif action == "confirm" and items:
            key, _ = items[min(self.item_index, len(items) - 1)]
            self.select_entry(key)
        elif search and action == "up":
            self.search_field = True
        elif search and action == "back" and self.search_keys.text:
            self.start_search()
        elif action == "back":
            self.to_home()
        elif self.screen == "shelves" and action in ("up", "down"):
            self.shelf_positions[self.shelf] = self.item_index
            self.shelf = max(0, min(len(self.collections()) - 1, self.shelf + (1 if action == "down" else -1)))
            self.item_index = self.shelf_positions.get(self.shelf, 0)
            if not self.shelf:
                self.set_screen("home")

    def select_entry(self, key):
        if key[0] == "game":
            self.open_game(key[1])

    def typing(self):
        if self.screen == "search" and self.search_field and not self.browsing_tabs:
            return self.at_screens() and not (self.dialog_key() or self.power_menu)
        return super().typing()

    def type_text(self, text, paste=False):
        if self.screen == "search" and self.typing():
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
        self.item_index = 0
