"""Game asset credits, as part of the Console (console.py mixes this in).
Without Qt, so a press's effect is testable (tests/test_credits_ui.py).

The Toybox (console/toybox, installed at /usr/share/couchmix/toybox by
console/pi/steps/runner.sh) ships the art, models, sounds and fonts games
are made from. Some of its packs are under licenses that ask for credit
(CC-BY, MIT, Apache, OFL, ...), so the console shows it: Settings > About's
last row, Game asset credits, opens this screen (credits).

Its words are the Toybox's assets/credits.json, which the asset tooling
writes from assets/sources.json:

  {"version": 1,
   "packs": [{"name", "author", "license" (an SPDX id), "license_url",
              "source_url", "attribution" (the credit line, shown whole),
              "categories": [...], "files": n}, ...],
   "license_texts": {"<SPDX id>": "the license's full text"}}

- The list: the packs grouped by license, the licenses that ask for credit
  first, each group under a row with the license's name and how many packs
  are under it. Up and down move along the rows, left and right (LB and
  RB too) a page at a time; A on a license, or on any of its packs, opens
  the license; B goes back to About.
- A license: its full text when credits.json has it (else where to read
  it), scrolled with up and down, a page at a time with left and right;
  B goes back to the list, where it was.
- No credits.json, or one that can't be read: a line saying so, and B.

The words are wrapped here, at WRAP characters (Figtree's widest prose fits
well inside the pane at 28 px), so the rows' heights are known and a page
is cut to what fits, as the pickers are.
"""

import json
import os
import re
import textwrap

HERE = os.path.dirname(os.path.abspath(__file__))
# Where the Toybox is, first found wins: as the runner looks for it
# (console/runner/jail.py's TOYBOX_PLACES), the image's copy, then the dev
# tree's (launcher/../console/toybox).
TOYBOX_PLACES = (
    "/usr/share/couchmix/toybox",
    os.path.join(os.path.dirname(os.path.dirname(HERE)), "console", "toybox"),
)
CREDITS_FILE = os.path.join("assets", "credits.json")
MAX_BYTES = 4 << 20  # a credits.json bigger than this isn't one

TITLE = "Game asset credits"
LIST_LINE = "Art, models, sounds and fonts in the Toybox that games are made with. Press A to read a license."
TEXT_LINE = "Up and down to scroll, left and right a page at a time. B goes back."
MISSING = "This console's Toybox doesn't have its asset credits."
UNREADABLE = "The asset credits couldn't be read."
EMPTY = "The Toybox doesn't list any asset packs."

WRAP = 96  # characters on a line
# The list's layout, at 1080p (qml/Credits.qml draws the same): a row is
# ROW_PAD plus LINE_H a line, ROW_GAP between rows, LIST_H for them all.
LINE_H = 40
ROW_PAD = 24
ROW_GAP = 4
LIST_H = 600
TEXT_SHOWN = LIST_H // LINE_H  # a license's lines on screen at once
TEXT_STEP = 3  # lines up or down scrolls a license by

# Public domain dedications: no credit asked for, so listed last.
NO_ATTRIBUTION = frozenset(("CC0-1.0", "Unlicense", "0BSD"))
LICENSE_NAMES = {
    "CC0-1.0": "CC0 1.0 Universal (public domain)",
    "CC-BY-3.0": "Creative Commons Attribution 3.0",
    "CC-BY-4.0": "Creative Commons Attribution 4.0",
    "MIT": "MIT License",
    "Apache-2.0": "Apache License 2.0",
    "BSD-2-Clause": "BSD 2-Clause License",
    "BSD-3-Clause": "BSD 3-Clause License",
    "Zlib": "zlib License",
    "ISC": "ISC License",
    "OFL-1.1": "SIL Open Font License 1.1",
    "Unlicense": "The Unlicense",
}
LICENSE_URLS = {
    "CC0-1.0": "https://creativecommons.org/publicdomain/zero/1.0/",
    "CC-BY-3.0": "https://creativecommons.org/licenses/by/3.0/",
    "CC-BY-4.0": "https://creativecommons.org/licenses/by/4.0/",
}
SPDX = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+-]{0,39}")


def find_toybox(environ=None, places=TOYBOX_PLACES):
    """The Toybox's directory, or None. COUCHMIX_TOYBOX_DIR first, as the
    runner has it."""
    env = os.environ if environ is None else environ
    for p in (env.get("COUCHMIX_TOYBOX_DIR") or "", *places):
        if p and os.path.isdir(p):
            return p
    return None


def credits_path(environ=None, places=TOYBOX_PLACES):
    box = find_toybox(environ, places)
    return os.path.join(box, CREDITS_FILE) if box else None


def wrap(text, safe, width=WRAP, limit=4000):
    """text as lines of at most width characters: its own line breaks
    kept (blank lines once, as a paragraph's end), each line's indent kept,
    long words broken rather than lost."""
    out = []
    for raw in str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = safe(raw.expandtabs(4), 4000).rstrip()
        if not line.strip():
            if out and out[-1] != "":
                out.append("")
            continue
        indent = " " * min(16, len(line) - len(line.lstrip(" ")))
        out += textwrap.wrap(line.strip(), width=width, initial_indent=indent, subsequent_indent=indent,
                             break_long_words=True, break_on_hyphens=False)
        if len(out) >= limit:
            break
    while out and out[-1] == "":
        out.pop()
    return out[:limit]


def read_credits(path, safe):
    """(packs, license_texts, error): packs [{name, author, license,
    license_url, source_url, attribution, categories, files}], every field
    checked; error, when there's nothing to show, the line saying why."""
    if not path:
        return [], {}, MISSING
    try:
        with open(path, "rb") as f:
            raw = f.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return [], {}, MISSING
    except OSError:
        return [], {}, UNREADABLE
    try:
        if len(raw) > MAX_BYTES:
            raise ValueError("too big")
        d = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return [], {}, UNREADABLE
    if not isinstance(d, dict) or d.get("version") != 1 or not isinstance(d.get("packs"), list):
        return [], {}, UNREADABLE

    def s(v, limit=200):
        return safe(v, limit).strip() if isinstance(v, str) else ""

    packs = []
    for p in d["packs"][:1000]:
        if not isinstance(p, dict):
            continue
        name, lic = s(p.get("name")), s(p.get("license"), 40)
        if not name or not SPDX.fullmatch(lic):
            continue
        author = s(p.get("author"))
        attribution = s(p.get("attribution"), 1000) or (f"{name} by {author}" if author else name)
        files = p.get("files")
        cats = p.get("categories") if isinstance(p.get("categories"), list) else []
        packs.append({"name": name, "author": author, "license": lic,
                      "license_url": s(p.get("license_url"), 300), "source_url": s(p.get("source_url"), 300),
                      "attribution": attribution,
                      "categories": [s(c, 40) for c in cats[:20] if s(c, 40)],
                      "files": files if isinstance(files, int) and not isinstance(files, bool) and files >= 0
                      else 0})
    texts = d.get("license_texts") if isinstance(d.get("license_texts"), dict) else {}
    texts = {k: v[:200_000] for k, v in texts.items() if isinstance(k, str) and isinstance(v, str) and v.strip()}
    if not packs:
        return [], texts, EMPTY if not d["packs"] else UNREADABLE
    return packs, texts, None


def license_name(lic):
    return LICENSE_NAMES.get(lic, lic)


def groups(packs):
    """[(license, [pack, ...])]: the licenses that ask for credit first,
    each alphabetically; the packs by name."""
    by = {}
    for p in packs:
        by.setdefault(p["license"], []).append(p)
    order = sorted(by, key=lambda lic: (lic in NO_ATTRIBUTION, license_name(lic).casefold()))
    return [(lic, sorted(by[lic], key=lambda p: p["name"].casefold())) for lic in order]


def row_height(row):
    return ROW_PAD + LINE_H * max(1, len(row["lines"]))


def window(heights, focus, first, budget=LIST_H, gap=ROW_GAP):
    """The rows in view: (first, end) with the focused one among them,
    starting where they did when it still is, and the end of the list
    filling the page rather than leaving it half empty."""
    n = len(heights)
    if not n:
        return 0, 0
    focus = max(0, min(focus, n - 1))
    first = max(0, min(first, focus))

    def span(a, b):  # rows a..b-1
        return sum(heights[a:b]) + gap * max(0, b - a - 1)
    while first < focus and span(first, focus + 1) > budget:
        first += 1
    end = first + 1
    while end < n and span(first, end + 1) <= budget:
        end += 1
    if end == n:
        while first > 0 and span(first - 1, n) <= budget:
            first -= 1
    return first, end


class CreditsScreen:
    """Mixed into Console: About's Game asset credits row, the list, and a
    license's text."""

    def init_credits(self):
        self.credits_ui = None  # the screen's, while it's up
        self.credits_places = TOYBOX_PLACES

    def open_credits(self):
        path = credits_path(places=self.credits_places)
        packs, texts, error = read_credits(path, self.safe_text)
        rows = []
        for lic, ps in groups(packs):
            n = len(ps)
            rows.append({"kind": "license", "license": lic, "lines": [license_name(lic)],
                         "detail": f"{n} pack{'s' if n != 1 else ''}"})
            rows += [{"kind": "pack", "license": lic, "lines": wrap(p["attribution"], self.safe_text, WRAP - 4, 12),
                      "detail": ""} for p in ps]
        self.credits_ui = {"rows": rows, "texts": texts, "packs": packs, "error": error, "focus": 0, "first": 0,
                           "reading": None, "lines": [], "top": 0}
        self.picker = None
        self.set_screen("credits")
        self.log("credits_open", path=path, packs=len(packs), licenses=sorted({p["license"] for p in packs}),
                 error=error)

    def close_credits(self):
        self.log("credits_close")
        self.set_screen("settings")  # About, on its credits row

    def credits_left(self):
        self.credits_ui = None

    def open_license(self, lic):
        c = self.credits_ui
        text = c["texts"].get(lic)
        url = next((p["license_url"] for p in c["packs"] if p["license"] == lic and p["license_url"]),
                   LICENSE_URLS.get(lic, ""))
        if text:
            lines = wrap(text, self.safe_text)
        else:
            lines = ["The full text of this license is at:", url] if url else \
                ["The Toybox doesn't have this license's text."]
        c.update(reading=lic, lines=lines, top=0, url=url)
        self.log("credits_license", license=lic, lines=len(lines), text=bool(text))

    def credits_heights(self):
        return [row_height(r) for r in self.credits_ui["rows"]]

    def press_credits(self, action):
        c = self.credits_ui
        if c is None:
            return self.close_credits()
        if c["reading"] is not None:
            last = max(0, len(c["lines"]) - TEXT_SHOWN)
            step = {"up": -TEXT_STEP, "down": TEXT_STEP, "left": 1 - TEXT_SHOWN, "lb": 1 - TEXT_SHOWN,
                    "right": TEXT_SHOWN - 1, "rb": TEXT_SHOWN - 1}.get(action)
            if step:
                c["top"] = max(0, min(last, c["top"] + step))
            elif action == "back":
                self.log("credits_license_close", license=c["reading"])
                c["reading"] = None
            return
        rows = c["rows"]
        if action == "back" or (not rows and action == "confirm"):
            return self.close_credits()
        if not rows:
            return
        i = c["focus"]
        if action in ("up", "down"):
            j = i + (1 if action == "down" else -1)
        elif action in ("left", "right", "lb", "rb"):
            first, end = window(self.credits_heights(), i, c["first"])
            page = max(1, end - first - 1)
            j = i + (page if action in ("right", "rb") else -page)
        elif action == "confirm":
            return self.open_license(rows[i]["license"])
        else:
            return
        j = max(0, min(len(rows) - 1, j))
        if j != i:
            c["focus"] = j
            self.log("focus_moved", screen="credits", **{"from": i, "to": j})

    def credits_view(self):
        c = self.credits_ui
        if self.screen != "credits" or c is None or not self.at_screens():
            return {}
        v = {"title": TITLE, "line": "", "message": "", "rows": [], "more": "", "text": [], "reading": False}
        if c["error"]:
            v["message"] = c["error"]
            return v
        if c["reading"] is not None:
            n = len(c["lines"])
            top = c["top"] = max(0, min(c["top"], n - TEXT_SHOWN))
            v.update(title=license_name(c["reading"]), reading=True, line=TEXT_LINE,
                     text=c["lines"][top:top + TEXT_SHOWN],
                     more=f"Lines {top + 1}–{min(n, top + TEXT_SHOWN)} of {n}" if n > TEXT_SHOWN else "")
            return v
        rows = c["rows"]
        first, end = window(self.credits_heights(), c["focus"], c["first"])
        c["first"] = first
        v["line"] = LIST_LINE
        v["rows"] = [{"kind": r["kind"], "lines": list(r["lines"]), "detail": r["detail"],
                      "focused": k == c["focus"]} for k, r in enumerate(rows)][first:end]
        if first > 0 or end < len(rows):
            v["more"] = f"{first + 1}–{end} of {len(rows)}"
        return v
