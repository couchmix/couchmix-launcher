#!/usr/bin/env python3
"""Unit tests for the launcher's on-screen keyboard (launcher/osk.py).

Standard library only:  python3 tests/test_osk.py   (from spike/)
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "launcher"))

import osk  # noqa: E402
from osk import FIELD, Keyboard, Repeater, view  # noqa: E402


def focus_label(kb, label):
    """Move focus onto the key with this label, the way a player would."""
    for r, row in enumerate(osk.LAYOUT):
        for k in row:
            if k.label == label:
                kb.row, kb.goal = r, k.col
                return k
    raise KeyError(label)


def type_on_grid(kb, text):
    """Press keys on the grid to type text, shifting for capitals."""
    for ch in text:
        want_shift = ch.isupper()
        if kb.shift != want_shift:
            kb.toggle_shift()
        focus_label(kb, ch.lower())
        assert kb.press() is None


class Layout(unittest.TestCase):
    def test_every_url_character_is_on_the_grid(self):
        labels = {k.label for row in osk.LAYOUT for k in row}
        for ch in "abcdefghijklmnopqrstuvwxyz0123456789-_.~/:?=&%#+@":
            self.assertIn(ch, labels)

    def test_shortcuts_and_actions(self):
        labels = {k.label for row in osk.LAYOUT for k in row}
        for s in ("github.com/", "/releases/download/", "/raw/", ".wasc", ".com", ".io"):
            self.assertIn(s, labels)
        actions = {k.action for row in osk.LAYOUT for k in row if k.action}
        self.assertEqual(actions, {osk.SHIFT, osk.DELETE, osk.CLEAR, osk.DONE})

    def test_rows_fill_the_columns(self):
        for row in osk.LAYOUT:
            self.assertEqual(sum(k.span for k in row), osk.COLS)
            self.assertEqual(row[0].col, 0)


class Editing(unittest.TestCase):
    def test_prefilled(self):
        kb = Keyboard()
        self.assertEqual(kb.text, "https://")
        self.assertEqual(kb.cursor, len("https://"))
        self.assertFalse(kb.ready())

    def test_type_a_url_on_the_grid(self):
        kb = Keyboard()
        focus_label(kb, "github.com/")
        kb.press()
        type_on_grid(kb, "me/Game")
        focus_label(kb, "/releases/download/")
        kb.press()
        type_on_grid(kb, "v1/Game")
        focus_label(kb, ".wasc")
        kb.press()
        self.assertEqual(kb.value(), "https://github.com/me/Game/releases/download/v1/Game.wasc")
        self.assertTrue(kb.ready())

    def test_shift_only_capitalizes_letters(self):
        kb = Keyboard("")
        kb.toggle_shift()
        for label in ("a", "1", "-", "github.com/"):
            focus_label(kb, label)
            kb.press()
        self.assertEqual(kb.text, "A1-github.com/")
        self.assertTrue(kb.shift, "shift stays on until toggled")

    def test_shift_key_on_the_grid(self):
        kb = Keyboard("")
        focus_label(kb, "Shift")
        kb.press()
        self.assertTrue(kb.shift)
        self.assertEqual(kb.text, "")
        self.assertEqual(focus_label(kb, "q").caption(kb.shift), "Q")

    def test_backspace_and_delete_at_the_caret(self):
        kb = Keyboard("https://abc")
        kb.caret(-1)
        kb.backspace()
        self.assertEqual((kb.text, kb.cursor), ("https://ac", 9))
        kb.delete()
        self.assertEqual((kb.text, kb.cursor), ("https://a", 9))
        kb.delete()  # nothing after the caret
        self.assertEqual(kb.text, "https://a")

    def test_backspace_at_the_start_does_nothing(self):
        kb = Keyboard("ab")
        kb.caret_home()
        kb.backspace()
        self.assertEqual((kb.text, kb.cursor), ("ab", 0))

    def test_delete_key_on_the_grid(self):
        kb = Keyboard("https://x")
        focus_label(kb, "Delete")
        kb.press()
        self.assertEqual(kb.text, "https://")

    def test_caret_moves_and_stops_at_the_ends(self):
        kb = Keyboard("abc")
        for _ in range(5):
            kb.caret(1)
        self.assertEqual(kb.cursor, 3)
        for _ in range(5):
            kb.caret(-1)
        self.assertEqual(kb.cursor, 0)
        kb.caret_end()
        self.assertEqual(kb.cursor, 3)

    def test_insert_mid_text(self):
        kb = Keyboard("https://ac")
        kb.caret(-1)
        focus_label(kb, "b")
        kb.press()
        self.assertEqual((kb.text, kb.cursor), ("https://abc", 10))

    def test_clear_goes_back_to_the_prefill(self):
        kb = Keyboard("https://example.com/x.wasc")
        focus_label(kb, "Clear")
        kb.press()
        self.assertEqual((kb.text, kb.cursor), ("https://", 8))

    def test_shortcuts_dont_double_slashes_or_dots(self):
        kb = Keyboard("https://github.com/")
        focus_label(kb, "/raw/")
        kb.press()
        self.assertEqual(kb.text, "https://github.com/raw/")
        kb = Keyboard("https://example.")
        focus_label(kb, ".com")
        kb.press()
        self.assertEqual(kb.text, "https://example.com")
        kb = Keyboard("https://github.com/me/repo")
        focus_label(kb, "/releases/download/")
        kb.press()
        self.assertEqual(kb.text, "https://github.com/me/repo/releases/download/")

    def test_single_keys_always_type(self):
        kb = Keyboard("")
        for label in ("f", "t", "p", ":", "/", "/", ".", "."):
            focus_label(kb, label)
            kb.press()
        self.assertEqual(kb.text, "ftp://..")

    def test_length_cap(self):
        kb = Keyboard("https://" + "a" * (osk.MAX_LEN - 9))
        kb.type_text("bcd")
        self.assertEqual(len(kb.text), osk.MAX_LEN)
        self.assertTrue(kb.text.endswith("ab"))
        focus_label(kb, "/releases/download/")
        kb.press()
        self.assertEqual(len(kb.text), osk.MAX_LEN)


class RealKeyboard(unittest.TestCase):
    def test_typed_text_goes_in_at_the_caret(self):
        kb = Keyboard()
        self.assertEqual(kb.type_text("example.com/x.wasc"), 18)
        self.assertEqual(kb.value(), "https://example.com/x.wasc")
        self.assertEqual(kb.typed, 18)

    def test_typing_a_whole_url_over_the_prefill(self):
        # A key at a time, as TEXTINPUT delivers it.
        kb = Keyboard()
        for ch in "https://example.com/a.wasc":
            kb.type_text(ch)
        self.assertEqual(kb.value(), "https://example.com/a.wasc")
        kb = Keyboard()
        for ch in "http://lan:8000/a.wasc":
            kb.type_text(ch)
        self.assertEqual(kb.value(), "http://lan:8000/a.wasc")

    def test_paste_over_the_prefill(self):
        kb = Keyboard()
        kb.type_text("  https://github.com/me/g/releases/download/v1/g.wasc\n", paste=True)
        self.assertEqual(kb.value(), "https://github.com/me/g/releases/download/v1/g.wasc")
        self.assertEqual(kb.cursor, len(kb.text))
        self.assertEqual(kb.pasted, len(kb.text))

    def test_paste_of_another_scheme_replaces_the_prefill(self):
        # So the supervisor can refuse it with a clear reason.
        kb = Keyboard()
        kb.type_text("ftp://example.com/x.wasc", paste=True)
        self.assertEqual(kb.value(), "ftp://example.com/x.wasc")

    def test_whitespace_and_control_characters_are_dropped(self):
        kb = Keyboard()
        kb.type_text("exa mple.com/\tx\r\n.wa\x00sc\x7f", paste=True)
        self.assertEqual(kb.value(), "https://example.com/x.wasc")
        self.assertEqual(kb.type_text(" "), 0)
        self.assertEqual(kb.type_text("\x16"), 0)  # Ctrl+V as text

    def test_non_ascii_is_kept(self):
        kb = Keyboard()
        kb.type_text("bücher.example/ü.wasc")
        self.assertEqual(kb.value(), "https://bücher.example/ü.wasc")

    def test_url_in_the_query_doesnt_drop_the_prefill(self):
        kb = Keyboard()
        kb.type_text("example.com/x.wasc?from=https://other")
        self.assertTrue(kb.value().startswith("https://example.com/"))

    def test_a_huge_paste_is_cut_before_its_cleaned(self):
        """A clipboard can hold megabytes; cleaning all of it, a character at
        a time, would freeze the launcher."""
        import time
        kb = Keyboard()
        t0 = time.monotonic()
        n = kb.type_text("a" * 50_000_000, paste=True)
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual((len(kb.text), n), (osk.MAX_LEN, osk.MAX_LEN - len(osk.PREFILL)))


class Focus(unittest.TestCase):
    def test_starts_on_the_grid(self):
        kb = Keyboard()
        self.assertEqual(kb.focused().label, "1")

    def test_left_right_wrap_within_a_row(self):
        kb = Keyboard()
        kb.move(-1, 0)
        self.assertEqual(kb.focused().label, "_")
        kb.move(1, 0)
        self.assertEqual(kb.focused().label, "1")

    def test_up_from_the_top_row_is_the_field_and_wraps(self):
        kb = Keyboard()
        kb.move(0, -1)
        self.assertEqual(kb.row, FIELD)
        self.assertIsNone(kb.focused())
        kb.move(0, -1)
        self.assertEqual(kb.row, len(osk.LAYOUT) - 1)  # the bottom row: Add game is near
        kb.move(0, 1)
        self.assertEqual(kb.row, FIELD)
        kb.move(0, 1)
        self.assertEqual(kb.row, 0)

    def test_columns_hold_across_wide_keys(self):
        kb = Keyboard()
        focus_label(kb, "e")  # column 2
        kb.move(0, 3)
        self.assertEqual(kb.focused().label, "github.com/")
        kb.move(0, -3)
        self.assertEqual(kb.focused().label, "e")

    def test_moving_along_a_wide_row_then_down(self):
        kb = Keyboard()
        focus_label(kb, "github.com/")
        kb.move(1, 0)
        self.assertEqual(kb.focused().label, "/releases/download/")
        kb.move(0, 1)  # its middle column lands on Delete
        self.assertEqual(kb.focused().label, "Delete")
        kb.move(0, -2)
        self.assertEqual(kb.focused().label, "b")

    def test_left_right_on_the_field_move_the_caret(self):
        kb = Keyboard("https://ab")
        kb.focus_field()
        kb.move(-1, 0)
        self.assertEqual(kb.cursor, 9)
        kb.move(1, 0)
        kb.move(1, 0)
        self.assertEqual(kb.cursor, 10)

    def test_a_on_the_field_submits(self):
        kb = Keyboard("https://a.example/x.wasc")
        kb.focus_field()
        self.assertEqual(kb.press(), "submit")

    def test_add_game_key_submits(self):
        kb = Keyboard()
        focus_label(kb, "Add game")
        self.assertEqual(kb.press(), "submit")

    def test_inputs_are_counted(self):
        kb = Keyboard()
        kb.move(1, 0)
        kb.press()
        kb.backspace()
        kb.toggle_shift()
        kb.caret(-1)
        self.assertEqual(kb.inputs, 5)


class Ready(unittest.TestCase):
    def test_ready(self):
        for text, ok in [("", False), ("https://", False), ("http://", False), ("  https://  ", False),
                         ("https://a", True), ("example.com/x.wasc", True), ("ftp://x", True)]:
            self.assertEqual(Keyboard(text).ready(), ok, text)


def drive(actions):
    """Play controller presses into a fresh keyboard, as the launcher maps them."""
    kb = Keyboard()
    for a in actions:
        if a in osk.MOVES:
            kb.move(*osk.MOVES[a])
        elif a == "confirm":
            if kb.press() == "submit":
                return kb.value(), kb
        elif a == "start":
            return kb.value(), kb
        else:
            {"y": kb.toggle_shift, "x": kb.backspace,
             "lb": lambda: kb.caret(-1), "rb": lambda: kb.caret(1)}[a]()
    return None, kb


class Plan(unittest.TestCase):
    URLS = [
        "https://github.com/me/Space-Demo/releases/download/v1.2.0/Space_Demo.wasc",
        "https://raw.githubusercontent.com/me/carts/main/out/probe.wasc",
        "https://github.com/me/carts/raw/main/probe.wasc",
        "http://192.168.1.20:8000/knights.wasc",
        "https://example.io/a~b/c%20d.wasc?x=1&y=2#top",
        "https://me@example.com/+x.wasc",
        "ftp://example.com/x.wasc",
    ]

    def test_plans_type_the_url(self):
        for url in self.URLS:
            got, kb = drive(osk.plan(url))
            self.assertEqual(got, url)
            self.assertEqual(kb.inputs, len(osk.plan(url)) - 1, "start isn't counted")

    def test_shortcuts_save_presses(self):
        url = self.URLS[0]
        actions = osk.plan(url)
        self.assertLess(actions.count("confirm"), len(url) - len("https://"))
        # Roughly a minute of pressing at three presses a second.
        self.assertLess(len(actions), 200)

    def test_off_grid_characters_are_refused(self):
        with self.assertRaises(ValueError):
            osk.plan("https://example.com/é.wasc")


class View(unittest.TestCase):
    def test_everything_fits(self):
        self.assertEqual(view([10] * 5, 5, 100), (0, 5))

    def test_caret_at_the_end_shows_the_end(self):
        self.assertEqual(view([10] * 30, 30, 100), (20, 30))

    def test_scrolls_only_when_the_caret_leaves(self):
        w = [10] * 30
        start, end = view(w, 30, 100)
        # Caret moves left inside the view: no scrolling.
        self.assertEqual(view(w, 25, 100, start), (20, 30))
        # Past the left edge: the view follows.
        self.assertEqual(view(w, 15, 100, start), (15, 25))
        # Back right within the view, from there: stays.
        self.assertEqual(view(w, 20, 100, 15), (15, 25))
        # Past the right edge.
        self.assertEqual(view(w, 27, 100, 15), (17, 27))

    def test_no_wasted_room_after_deleting(self):
        # The text got shorter: fill the field from the left again.
        self.assertEqual(view([10] * 12, 12, 100, 10), (2, 12))

    def test_caret_always_inside(self):
        w = [7, 13, 9, 21, 5, 11, 8, 17, 6, 10] * 6
        start = 0
        for cursor in list(range(len(w) + 1)) + list(range(len(w), -1, -3)):
            start, end = view(w, cursor, 50, start)
            self.assertLessEqual(start, cursor)
            self.assertGreaterEqual(end, min(cursor, len(w)))
            self.assertLessEqual(sum(w[start:end]), 50)


class Repeats(unittest.TestCase):
    def test_repeats_after_the_delay(self):
        r = Repeater(delay=0.4, interval=0.1)
        r.down("k", "left", 0.0)
        self.assertEqual(r.due(0.2), [])
        self.assertEqual(r.due(0.41), ["left"])
        self.assertEqual(r.due(0.45), [])
        self.assertEqual(r.due(0.52), ["left"])

    def test_up_stops_it(self):
        r = Repeater(delay=0.4, interval=0.1)
        r.down("k", "x", 0.0)
        r.up("k")
        self.assertEqual(r.due(1.0), [])

    def test_a_stall_doesnt_fire_a_burst(self):
        r = Repeater(delay=0.4, interval=0.1)
        r.down("k", "down", 0.0)
        self.assertEqual(r.due(5.0), ["down"])
        self.assertEqual(r.due(5.05), [])

    def test_sources_are_separate(self):
        r = Repeater(delay=0.4, interval=0.1)
        r.down("pad", "down", 0.0)
        r.down("key", "x", 0.2)
        self.assertEqual(r.due(0.45), ["down"])
        self.assertEqual(sorted(r.due(0.65)), ["down", "x"])
        r.clear()
        self.assertEqual(r.due(2.0), [])


if __name__ == "__main__":
    unittest.main()
