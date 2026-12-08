"""Home shelves, Library filters and Search navigation for the launcher."""
from . import osk
from .console import Console, dicts

TABS = ("home", "library", "search", "avatar", "gear")


class LauncherMenus(Console):
    def __init__(self, *args, **kwargs):
        self.first_shelf = 0
        self.shelf_positions = {}
        self.shelf = 0
        self.item_index = 0
        self.search_keys = osk.Keyboard()
        self.search_from = "home"
        self.repo_search = False
        self.search_query = ""
        self.search_results = []
        self.search_status = ""
        self.discover = []
        self.discover_status = ""
        self.search_pending = set()
        self.editing_search = False
        self.search_field = True
        super().__init__(*args, **kwargs)

    def to_home(self):
        self.first_shelf = self.shelf = self.item_index = 0
        super().to_home()

    def request_search(self, query):
        if query in self.search_pending:
            return
        if self.sup.send(cmd="github_search", query=query):
            self.search_pending.add(query)
        elif query:
            self.search_status = "The console is offline."
        else:
            self.discover_status = "The console is offline."

    def on_sup_up(self):
        super().on_sup_up()
        self.request_search("")
        if self.screen == "search" and self.search_query:
            self.request_search(self.search_query)

    def on_sup_down(self):
        super().on_sup_down()
        self.search_pending.clear()
        self.discover_status = self.search_status = "The console is offline."

    def on_sup(self, msg):
        if msg.get("reply_to") == "github_search":
            query = msg.get("query")
            if not isinstance(query, str) or query not in self.search_pending:
                return
            self.search_pending.remove(query)
            rows = []
            for result in dicts(msg.get("games")):
                gid = result.get("id")
                if isinstance(gid, str) and gid.startswith("github:"):
                    # Whether a search result is installed comes from the live library.
                    rows.append({**result, "state": "not_installed", "tag": None})
            status = "" if rows else "No matching games."
            if not msg.get("ok"):
                status = self.safe_text(msg.get("detail") or "GitHub search is unavailable. Try again later.", 200)
            if not query:
                self.discover, self.discover_status = rows, status
            if query == self.search_query:
                self.search_results, self.search_status = rows, status
            return
        super().on_sup(msg)
        if self.screen == "shelves" and self.shelf >= len(self.collections()):
            self.to_home()

    def game_rec(self, gid):
        rec = super().game_rec(gid)
        if rec:
            return rec
        return next((g for group in (self.search_results, self.discover) for g in group if g["id"] == gid), None)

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

    def start_search(self, repo=False):
        if self.screen != "search":
            self.search_from = self.screen
        self.repo_search = repo
        self.search_field = True
        self.editing_search = repo
        self.search_keys = osk.Keyboard()
        self.search_query, self.search_results, self.search_status = "", self.discover, self.discover_status
        self.item_index = 0
        self.set_screen("search")
        if not self.discover and not repo:
            self.request_search("")

    def submit_search(self):
        query = self.search_keys.value()
        if self.repo_search and (query.count("/") != 1 or not all(query.split("/")) or " " in query):
            self.search_status = "Enter a repository as owner/repo."
            self.search_results = []
            self.search_field, self.editing_search = True, False
            return
        self.search_query = query
        self.search_field = self.editing_search = False
        self.item_index, self.search_results, self.search_status = 0, [], ""
        self.request_search(query)

    def listed(self, rows):
        owned = {g["id"]: g for g in self.games}
        return [(("game", r["id"]), owned.get(r["id"], r)) for r in rows]

    def collections(self):
        games = self.game_items()
        recent = any(g.get("last_played") or key == self.paused_key() for key, g in games)
        first = "Continue Playing" if recent else "Library"
        if self.empty_library():
            first = "Get started"
        rows = [(first, self.row_items())]
        if games and recent:
            rows.append(("Library", games))
        rows.append(("Discover", self.listed(self.discover)))
        dev = [(key, game) for key, game in games if key[1].startswith("dev:")]
        if dev:
            rows.append(("Local Dev", dev))
        return rows

    def entries(self, shelf):
        if self.screen == "search":
            return self.listed(self.search_results)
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
                status = ""
                if title == "Discover":
                    status = "Searching GitHub…" if "" in self.search_pending else self.discover_status
                rows.append(dict(title=title, cards=self.cards(entries[first:first + 6]), index=selected - first,
                                 status=status))
            return {"browse": dict(rows=rows, current=current, first=self.first_shelf)}
        if self.screen != "search":
            return {}
        entries = self.entries(self.shelf)
        self.item_index = min(self.item_index, max(0, len(entries) - 1))
        first = self.item_index // 6 * 6
        title = "Search results" if self.search_query else "Discover"
        status = "Searching GitHub…" if self.search_query in self.search_pending else self.search_status
        kb = self.search_keys
        return {"browse": dict(title=title, cards=self.cards(entries[first:first + 6]), index=self.item_index - first,
                               count=len(entries), query=kb.text, status=status,
                               placeholder="Enter owner/repo" if self.repo_search else "Search GitHub",
                               field=self.search_field, editing=self.editing_search,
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
            if action == "start":
                return self.submit_search()
            if action == "confirm":
                self.editing_search = True
            elif action == "down":
                self.search_field = False
            elif action == "up":
                self.focus_tab("search")
            elif action == "back":
                self.set_screen(self.search_from)
            return
        items = self.entries(self.shelf)
        if action in ("left", "right"):
            self.item_index = max(0, min(len(items) - 1, self.item_index + (1 if action == "right" else -1)))
        elif action == "confirm" and items:
            key, _ = items[min(self.item_index, len(items) - 1)]
            if self.screen == "shelves" and self.collections()[self.shelf][0] != "Discover":
                self.choose(key)
            else:
                self.open_game(key[1])
        elif action == "start" and items:
            key, _ = items[min(self.item_index, len(items) - 1)]
            self.open_game(key[1])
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

    def typing(self):
        if self.screen == "search" and self.search_field and not self.browsing_tabs:
            return self.at_screens() and not (self.dialog_key() or self.power_menu)
        return super().typing()

    def type_text(self, text, paste=False):
        if self.screen == "search" and self.typing():
            self.editing_search = True
            self.search_keys.type_text(text, paste)
            self.search_keys.focus_field()
            self.item_index = 0
        else:
            super().type_text(text, paste)

    def text_kb(self):
        if self.screen == "search" and self.search_field:
            return self.search_keys
        return super().text_kb()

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
        moves = osk.MOVES
        if action in moves:
            kb.move(*moves[action])
        elif action == "start" or (action == "confirm" and kb.press() == "submit"):
            self.submit_search()
        elif action == "back":
            self.editing_search = False
            if self.repo_search and not kb.text:
                self.set_screen(self.search_from)
        elif action == "x":
            kb.backspace()
        elif action == "y":
            kb.toggle_shift()
        self.item_index = 0
