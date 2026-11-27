"""Home shelves, Library filters and Search navigation for the launcher."""
from . import library_ui as lib, osk
from .console import Console

TABS = ("home", "library", "search", "avatar", "gear")
SHELVES = ("Continue Playing", "Library", "Couch Co-op", "Create & Popular", "Browse by Genre")
CREATE_SHELF = SHELVES.index("Create & Popular")
GENRES = ("Arcade", "Adventure", "Puzzle", "Action", "Racing", "Platformer")


def game_tags(rec):
    tags = set()
    for field in ("tags", "genres"):
        values = rec.get(field)
        if isinstance(values, list):
            for value in values:
                name = value.get("name") if isinstance(value, dict) else value
                if isinstance(name, str):
                    tags.add(name.strip().casefold())
    return tags


class LauncherMenus(Console):
    def __init__(self, *args, **kwargs):
        self.first_shelf = 0
        self.shelf_positions = {}
        self.shelf = 0
        self.item_index = 0
        self.search_genre = ""
        self.search_keys = osk.Keyboard("", names=True)
        self.search_keys.max_len = 80
        self.editing_search = False
        self.search_field = True
        super().__init__(*args, **kwargs)

    def to_home(self):
        self.first_shelf = self.shelf = self.item_index = 0
        super().to_home()

    def visible_shelves(self):
        """The shelves Home shows, as SHELVES indexes. With no games yet,
        only Continue Playing and Create & Popular: Make a game (and the
        Popular games) are how a fresh console gets its first one."""
        if self.games or self.carts:
            return list(range(len(SHELVES)))
        return [0, CREATE_SHELF]

    def on_sup(self, msg):
        super().on_sup(msg)
        if self.screen == "shelves" and self.shelf not in self.visible_shelves():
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

    def start_search(self, genre=""):
        self.search_genre = genre
        self.search_field = not genre
        self.editing_search = False
        self.search_keys.clear()
        self.item_index = 0
        self.set_screen("search")

    def entries(self, shelf):
        games = self.game_items()
        if self.screen == "search":
            if self.search_keys.text or self.search_genre:
                return [(k, r) for k, r in games if r and
                        self.search_keys.text.casefold() in (r.get("title") or lib.display_name(r)).casefold() and
                        (not self.search_genre or self.search_genre.casefold() in game_tags(r))]
            shelf = 4
        if shelf == 0:
            return self.row_items()
        if shelf == 2:
            return [(k, r) for k, r in games if r
                    and isinstance(r.get("players"), int) and r["players"] > 1]
        if shelf == 3:
            popular = [(("catalog", g.get("id", "")), g) for g in (self.catalog_games or [])]
            return [(("create", "new"), {"name": "Make a game"})] + popular
        if shelf == 4:
            return [(("genre", g), {"name": g}) for g in GENRES]
        return games

    def tile(self, key, rec):
        t = super().tile(key, rec)
        if key[0] == "add":
            t["name"] = "Add your own games"
        if t["badge"] == "Not installed":
            t.update(brief="", icon="busy")
        return t

    def cards(self, entries):
        cards = []
        for key, rec in entries:
            if key[0] in ("cart", "game", "all"):
                cards.append(self.tile(key, rec))
            elif key[0] == "catalog":
                plays = int(rec.get("play_count") or 0)
                badge = f"{plays} play{'s' if plays != 1 else ''}" if plays else "Popular"
                cards.append({
                    "kind": "catalog",
                    "name": rec.get("title") or "Untitled Game",
                    "badge": badge,
                    "brief": rec.get("creator_name") or "",
                    "tone": "",
                    "icon": "",
                    "progress": -2.0,
                    "cover": {},
                })
            else:
                cards.append({"kind": key[0], "name": rec["name"]})
        return cards

    def home_view(self):
        view = super().home_view()
        if self.screen in ("home", "shelves") and not self.pmenu:
            shelves = self.visible_shelves()
            # Rows count the visible shelves; self.shelf is a SHELVES index.
            current = 0 if self.screen == "home" or self.shelf not in shelves else shelves.index(self.shelf)
            self.first_shelf = max(current - 1, min(self.first_shelf, current))
            rows = []
            for row, i in enumerate(shelves):
                title = SHELVES[i]
                entries = self.entries(i)
                selected = view["focus"] if i == 0 else self.item_index if row == current else self.shelf_positions.get(i, 0)
                selected = min(selected, max(0, len(entries) - 1))
                first = selected // 6 * 6
                rows.append(dict(title=title, cards=self.cards(entries[first:first + 6]), index=selected - first))
            view["browse"] = dict(rows=rows, current=current, first=self.first_shelf)
            return view
        if self.screen != "search":
            return view
        entries = self.entries(self.shelf)
        self.item_index = min(self.item_index, max(0, len(entries) - 1))
        first = self.item_index // 6 * 6
        title = self.search_genre or ("Search results" if self.search_keys.text else "Browse by Genre")
        kb = self.search_keys
        view["browse"] = dict(title=title, cards=self.cards(entries[first:first + 6]), index=self.item_index - first,
                              count=len(entries), query=kb.text, field=self.search_field, editing=self.editing_search,
                              keyRow=kb.row, keyCol=kb.focused().col if kb.focused() else -1, shift=kb.shift)
        return view

    def press_home(self, action):
        if self.screen not in ("shelves", "search"):
            if self.screen == "home" and not self.bar and action == "down":
                self.shelf = self.visible_shelves()[1]
                self.item_index = self.shelf_positions.get(self.shelf, 0)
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
            self.select_entry(*items[min(self.item_index, len(items) - 1)])
        elif search and action == "up":
            self.search_field = True
        elif search and action == "back" and (self.search_genre or self.search_keys.text):
            self.start_search()
        elif action == "back":
            self.to_home()
        elif self.screen == "shelves" and action in ("up", "down"):
            self.shelf_positions[self.shelf] = self.item_index
            shelves = self.visible_shelves()
            row = shelves.index(self.shelf) if self.shelf in shelves else 0
            self.shelf = shelves[max(0, min(len(shelves) - 1, row + (1 if action == "down" else -1)))]
            self.item_index = self.shelf_positions.get(self.shelf, 0)
            if not self.shelf:
                self.set_screen("home")

    def select_entry(self, key, rec):
        kind = key[0]
        if kind == "game":
            self.page_from = self.screen
            self.open_game(key[1])
        elif kind == "cart":
            self.choose(key)
        elif kind == "genre":
            self.start_search(key[1])
        elif kind == "create":
            self.open_studio("create", back_to=self.screen)
        elif kind == "catalog":
            self.open_catalog_game(rec, back_to=self.screen)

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
