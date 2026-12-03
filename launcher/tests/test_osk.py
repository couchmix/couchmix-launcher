#!/usr/bin/env python3
"""Unit tests for the on-screen keyboard (couchmix_launcher/osk.py).

Standard library only:  python3 -m unittest tests.test_osk   (from launcher/)
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from keyboard_driver import plan_password, plan_url

from couchmix_launcher import osk  # noqa: E402
from couchmix_launcher.osk import FIELD, Keyboard  # noqa: E402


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
        while ch.isalpha() and kb.shift != want_shift:
            kb.toggle_shift()
        focus_label(kb, ch.lower())
        assert kb.press() is None


class Layout(unittest.TestCase):
    def test_every_url_character_is_on_the_grid(self):
        labels = {k.label for row in osk.LAYOUT for k in row}
        for ch in "abcdefghijklmnopqrstuvwxyz0123456789-_.~/:?=&%#+@":
            self.assertIn(ch, labels)

    def test_shortcuts_and_actions(self):
        labels = {k.label for k in osk.layout_keys(osk.LAYOUT)}
        for s in ("github.com/", "/releases/download/", "/raw/", ".cmx", ".com", ".io"):
            self.assertIn(s, labels)
        actions = {k.action for k in osk.layout_keys(osk.LAYOUT) if k.action}
        self.assertEqual(actions, {osk.SHIFT, osk.DELETE, osk.CLEAR, osk.DONE, osk.CARET_LEFT, osk.CARET_RIGHT})

    def test_rows_fill_the_columns(self):
        for layout in (osk.LAYOUT, osk.NAMES, osk.PASSWORD, osk.PASSWORD_SYMBOLS):
            for row in layout:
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
        focus_label(kb, ".cmx")
        kb.press()
        self.assertEqual(kb.value(), "https://github.com/me/Game/releases/download/v1/Game.cmx")
        self.assertTrue(kb.ready())

    def test_shift_only_capitalizes_letters(self):
        # One-shot Shift auto-releases after a single character.
        kb = Keyboard("")
        kb.toggle_shift()
        self.assertEqual(kb.shift_mode, osk.SHIFT_ONCE)
        focus_label(kb, "a")
        kb.press()
        focus_label(kb, "b")
        kb.press()
        self.assertEqual((kb.text, kb.shift_mode, kb.shift), ("Ab", osk.SHIFT_OFF, False))
        # Second tap locks Caps Lock, which stays on across letters, digits, punctuation and shortcuts.
        kb = Keyboard("")
        kb.toggle_shift()
        kb.toggle_shift()
        self.assertEqual(kb.shift_mode, osk.SHIFT_LOCK)
        for label in ("a", "1", "-", "github.com/"):
            focus_label(kb, label)
            kb.press()
        self.assertEqual(kb.text, "A1-github.com/")
        self.assertEqual(kb.shift_mode, osk.SHIFT_LOCK, "caps lock stays on until toggled off")
        kb.toggle_shift()
        self.assertEqual((kb.shift_mode, kb.shift), (osk.SHIFT_OFF, False))

    def test_names_auto_cap_and_caps_lock(self):
        kb = Keyboard("", names=True)
        self.assertEqual(kb.shift_mode, osk.SHIFT_ONCE)
        kb.insert("S")
        self.assertEqual(kb.shift_mode, osk.SHIFT_OFF)
        kb.insert("a")
        kb.insert("m")
        kb.insert(" ")
        self.assertEqual(kb.shift_mode, osk.SHIFT_ONCE, "capital after space")
        # Tapping Shift while auto-capped locks Caps Lock, which survives typing and spaces.
        kb.toggle_shift()
        self.assertEqual(kb.shift_mode, osk.SHIFT_LOCK)
        for ch in ("D", "J", " ", "M", "A", "X"):
            kb.insert(ch)
        self.assertEqual((kb.text, kb.shift_mode), ("Sam DJ MAX", osk.SHIFT_LOCK))
        kb.toggle_shift()
        self.assertEqual(kb.shift_mode, osk.SHIFT_OFF)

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
        kb = Keyboard("https://example.com/x.cmx")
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
        self.assertEqual(kb.type_text("example.com/x.cmx"), 17)
        self.assertEqual(kb.value(), "https://example.com/x.cmx")
        self.assertEqual(kb.typed, 17)

    def test_typing_a_whole_url_over_the_prefill(self):
        # A key at a time, as TEXTINPUT delivers it.
        kb = Keyboard()
        for ch in "https://example.com/a.cmx":
            kb.type_text(ch)
        self.assertEqual(kb.value(), "https://example.com/a.cmx")
        kb = Keyboard()
        for ch in "http://lan:8000/a.cmx":
            kb.type_text(ch)
        self.assertEqual(kb.value(), "http://lan:8000/a.cmx")

    def test_paste_over_the_prefill(self):
        kb = Keyboard()
        kb.type_text("  https://github.com/me/g/releases/download/v1/g.cmx\n", paste=True)
        self.assertEqual(kb.value(), "https://github.com/me/g/releases/download/v1/g.cmx")
        self.assertEqual(kb.cursor, len(kb.text))
        self.assertEqual(kb.pasted, len(kb.text))

    def test_paste_of_another_scheme_replaces_the_prefill(self):
        # So the supervisor can refuse it with a clear reason.
        kb = Keyboard()
        kb.type_text("ftp://example.com/x.cmx", paste=True)
        self.assertEqual(kb.value(), "ftp://example.com/x.cmx")

    def test_whitespace_and_control_characters_are_dropped(self):
        kb = Keyboard()
        kb.type_text("exa mple.com/\tx\r\n.cm\x00x\x7f", paste=True)
        self.assertEqual(kb.value(), "https://example.com/x.cmx")
        self.assertEqual(kb.type_text(" "), 0)
        self.assertEqual(kb.type_text("\x16"), 0)  # Ctrl+V as text

    def test_non_ascii_is_kept(self):
        kb = Keyboard()
        kb.type_text("bücher.example/ü.cmx")
        self.assertEqual(kb.value(), "https://bücher.example/ü.cmx")

    def test_url_in_the_query_doesnt_drop_the_prefill(self):
        kb = Keyboard()
        kb.type_text("example.com/x.cmx?from=https://other")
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
        self.assertEqual(kb.focused().action, osk.DELETE)
        kb.move(1, 0)
        self.assertEqual(kb.focused().label, "1")

    def test_up_from_the_top_row_is_the_field_and_wraps(self):
        kb = Keyboard()
        kb.move(0, -1)
        self.assertEqual(kb.row, FIELD)
        self.assertIsNone(kb.focused())
        kb.move(0, -1)
        self.assertEqual(kb.row, len(osk.LAYOUT) - 1)  # the bottom row: shortcuts & Add game
        kb.move(0, 1)
        self.assertEqual(kb.row, FIELD)
        kb.move(0, 1)
        self.assertEqual(kb.row, 0)

    def test_columns_hold_across_wide_keys(self):
        kb = Keyboard()
        focus_label(kb, "e")  # column 2 (row 1)
        kb.move(0, 4)  # down to bottom shortcut row (row 5): /releases/download/ spans cols 2–4
        self.assertEqual(kb.focused().label, "/releases/download/")
        kb.move(0, -4)
        self.assertEqual(kb.focused().label, "e")

    def test_moving_along_a_wide_row_then_up_and_tall_keys(self):
        kb = Keyboard()
        focus_label(kb, "github.com/")
        kb.move(1, 0)
        self.assertEqual(kb.focused().label, "/releases/download/")  # cols 2–4, middle col 3
        kb.move(0, -1)
        self.assertEqual(kb.focused().label, "?")  # row 4, col 3
        kb.move(0, -1)
        self.assertEqual(kb.focused().label, "c")  # row 3, col 3
        # Tall right-rail keys skip their duplicate row on vertical navigation.
        focus_label(kb, "Add game")  # col 10
        kb.move(0, -1)
        self.assertEqual(kb.focused().action, osk.CARET_LEFT)
        kb.move(0, 1)
        self.assertEqual(kb.focused().action, osk.DONE)
        kb.move(0, 1)
        self.assertEqual(kb.row, FIELD)
        kb.move(0, 1)
        self.assertEqual(kb.focused().action, osk.DELETE)
        kb.move(0, 1)
        self.assertEqual(kb.focused().action, osk.CLEAR)

    def test_left_right_on_the_field_move_the_caret(self):
        kb = Keyboard("https://ab")
        kb.focus_field()
        kb.move(-1, 0)
        self.assertEqual(kb.cursor, 9)
        kb.move(1, 0)
        kb.move(1, 0)
        self.assertEqual(kb.cursor, 10)

    def test_a_on_the_field_submits(self):
        kb = Keyboard("https://a.example/x.cmx")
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
                         ("https://a", True), ("example.com/x.cmx", True), ("ftp://x", True)]:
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
        "https://github.com/me/Space-Demo/releases/download/v1.2.0/Space_Demo.cmx",
        "https://raw.githubusercontent.com/me/carts/main/out/probe.cmx",
        "https://github.com/me/carts/raw/main/probe.cmx",
        "http://192.168.1.20:8000/knights.cmx",
        "https://example.io/a~b/c%20d.cmx?x=1&y=2#top",
        "https://me@example.com/+x.cmx",
        "ftp://example.com/x.cmx",
    ]

    def test_plans_type_the_url(self):
        for url in self.URLS:
            got, kb = drive(plan_url(url))
            self.assertEqual(got, url)
            self.assertEqual(kb.inputs, len(plan_url(url)) - 1, "start isn't counted")

    def test_shortcuts_save_presses(self):
        url = self.URLS[0]
        actions = plan_url(url)
        self.assertLess(actions.count("confirm"), len(url) - len("https://"))
        # Roughly a minute of pressing at three presses a second.
        self.assertLess(len(actions), 200)

    def test_off_grid_characters_are_refused(self):
        with self.assertRaises(ValueError):
            plan_url("https://example.com/é.cmx")


class Password(unittest.TestCase):
    """The Wi-Fi password keyboard."""

    def press(self, kb, actions):
        for a in actions:
            if a in osk.MOVES:
                kb.move(*osk.MOVES[a])
            elif a == "confirm":
                kb.press()
            elif a == "y":
                kb.toggle_shift()

    def test_every_printable_character_and_a_space(self):
        every = "".join(chr(c) for c in range(32, 127))
        for text in (every[:60], every[60:]):  # 64 at most in one
            kb = osk.Keyboard("", password=True)
            actions = plan_password(text)
            self.assertEqual(actions[-1], "start")
            self.press(kb, actions[:-1])
            self.assertEqual(kb.value(), text, "spaces and all")

    def test_hidden_until_show(self):
        kb = osk.Keyboard("", password=True)
        self.assertEqual((kb.text, kb.hidden, kb.shift), ("", True, False), "no prefill, no capital first")
        kb.insert("open sesame")
        self.assertEqual(kb.shown(), "•" * 11)
        # Reach Show/Hide eye toggle by moving up from top-right Backspace.
        kb.move(-1, 0)  # wraps to top-right Delete (cols 10-11)
        self.assertEqual(kb.focused().action, osk.DELETE)
        kb.move(0, -1)  # up into FIELD on right rail -> Show toggle
        self.assertEqual((kb.row, kb.field_show), (osk.FIELD, True))
        self.assertIsNone(kb.press())
        self.assertEqual((kb.hidden, kb.shown()), (False, "open sesame"))
        # Moving left from Show returns to the text field; moving right past the end returns to Show.
        kb.move(-1, 0)
        self.assertEqual((kb.row, kb.field_show, kb.cursor), (osk.FIELD, False, 11))
        kb.move(1, 0)
        self.assertEqual((kb.row, kb.field_show), (osk.FIELD, True))
        self.assertIsNone(kb.press())
        self.assertEqual((kb.hidden, kb.shown()), (True, "•" * 11))

    def test_symbols_layer_toggle_and_full_ascii_coverage(self):
        kb = osk.Keyboard("", password=True)
        kb.toggle_shift()
        self.assertEqual(kb.shift_mode, osk.SHIFT_ONCE)
        # Switch to #+= symbols layer: Shift clears and layout switches to PASSWORD_SYMBOLS.
        self._focus(kb, lambda k: k.action == osk.SYMBOLS)
        kb.press()
        self.assertEqual((kb.symbols, kb.shift_mode, kb.layout is osk.PASSWORD_SYMBOLS), (True, osk.SHIFT_OFF, True))
        self.assertEqual(kb.focused().label, "abc")
        # Pressing Y on symbols layer is a no-op.
        kb.toggle_shift()
        self.assertEqual(kb.shift_mode, osk.SHIFT_OFF)
        # Every symbol is visibly labelled on PASSWORD_SYMBOLS.
        sym_chars = {k.label for k in osk.layout_keys(osk.PASSWORD_SYMBOLS) if not k.action}
        for ch in "0123456789!@#$%^&*()-_=+[]{}\\|;:'\",.<>/?`~":
            self.assertIn(ch, sym_chars)
        # Toggle back to letters with abc.
        kb.press()
        self.assertEqual((kb.symbols, kb.layout is osk.PASSWORD, kb.focused().label), (False, True, "#+="))

    def test_a_real_keyboard_and_paste(self):
        kb = osk.Keyboard("", password=True)
        kb.type_text("café au lait\n", paste=True)
        self.assertEqual(kb.text, "caf au lait ", "ASCII only; whitespace as a space")
        kb.type_text("x" * 100)
        self.assertEqual(len(kb.text), osk.PASSWORD_MAX)

    def test_before_after_for_astral_plane_chars(self):
        kb = osk.Keyboard("a🎮b")
        kb.caret(-1)
        self.assertEqual(kb.cursor, 2)
        self.assertEqual(kb.before(), "a🎮")
        self.assertEqual(kb.after(), "b")

    def _focus(self, kb, predicate):
        for r, row in enumerate(osk.PASSWORD):
            for k in row:
                if predicate(k):
                    kb.row, kb.goal = r, k.col
                    return k
        raise AssertionError("key not found")

    def test_peek_single_char_via_osk_and_real_keyboard(self):
        kb = osk.Keyboard("", password=True)
        # Typing 'a' via OSK reveals only 'a'.
        self._focus(kb, lambda k: k.label == "a")
        kb.press()
        self.assertEqual((kb.peek, kb.shown(), kb.before(), kb.after()), (0, "a", "a", ""))
        # Grid navigation and Shift keep the peek active while aiming for the next key.
        kb.move(1, 0)
        kb.toggle_shift()
        self.assertEqual((kb.peek, kb.shown()), (0, "a"))
        # Typing 'S' (shifted 's') immediately masks 'a' and peeks 'S'.
        self._focus(kb, lambda k: k.label == "s")
        kb.press()
        self.assertEqual((kb.peek, kb.shown(), kb.before(), kb.after()), (1, "•S", "•S", ""))
        # Space key via OSK also peeks as a single character.
        self._focus(kb, lambda k: k.action == osk.SPACE)
        kb.press()
        self.assertEqual((kb.peek, kb.shown()), (2, "•• "))
        # Real keyboard single char replaces the peek.
        self.assertEqual(kb.type_text("7"), 1)
        self.assertEqual((kb.peek, kb.shown()), (3, "•••7"))
        # Explicit hide_peek masks it.
        self.assertTrue(kb.hide_peek())
        self.assertFalse(kb.hide_peek())
        self.assertEqual((kb.peek, kb.shown()), (None, "••••"))

    def test_peek_mid_text_insertion(self):
        kb = osk.Keyboard("", password=True)
        kb.type_text("abcd", paste=True)
        self.assertEqual(kb.shown(), "••••")
        kb.caret(-2)
        self.assertEqual(kb.type_text("X"), 1)
        self.assertEqual((kb.text, kb.cursor, kb.peek), ("abXcd", 3, 2))
        self.assertEqual((kb.shown(), kb.before(), kb.after()), ("••X••", "••X", "••"))
        kb.hide_peek()
        self.assertEqual((kb.shown(), kb.before(), kb.after()), ("•••••", "•••", "••"))

    def test_peek_never_reveals_on_paste_burst_or_max_len(self):
        kb = osk.Keyboard("", password=True)
        kb.type_text("a")
        self.assertEqual(kb.shown(), "a")
        # Single-char paste never peeks and clears any existing peek.
        self.assertEqual(kb.type_text("b", paste=True), 1)
        self.assertEqual((kb.peek, kb.shown()), (None, "••"))
        # Multi-char paste never peeks.
        self.assertEqual(kb.type_text("cd", paste=True), 2)
        self.assertEqual((kb.peek, kb.shown()), (None, "••••"))
        # Multi-char real keyboard burst clears existing peek and never peeks.
        kb.type_text("e")
        self.assertEqual(kb.shown(), "••••e")
        self.assertEqual(kb.type_text("fg"), 2)
        self.assertEqual((kb.peek, kb.shown()), (None, "•••••••"))
        # A 2-char burst truncated to 1 char at PASSWORD_MAX still does not peek.
        kb.type_text("x" * (osk.PASSWORD_MAX - len(kb.text) - 1), paste=True)
        self.assertEqual(len(kb.text), osk.PASSWORD_MAX - 1)
        self.assertEqual(kb.type_text("yz"), 1)
        self.assertEqual((len(kb.text), kb.peek, kb.shown()), (osk.PASSWORD_MAX, None, "•" * osk.PASSWORD_MAX))
        # Typing at PASSWORD_MAX clears any existing peek.
        kb.backspace()
        kb.type_text("z")
        self.assertEqual(kb.peek, osk.PASSWORD_MAX - 1)
        self.assertEqual(kb.type_text("q"), 0)
        self.assertEqual((kb.peek, kb.shown()), (None, "•" * osk.PASSWORD_MAX))

    def test_peek_cleared_by_edits_caret_show_hide_and_submit(self):
        kb = osk.Keyboard("", password=True)
        # Backspace clears peek and does not reveal previous char.
        kb.type_text("a")
        kb.type_text("b")
        self.assertEqual(kb.shown(), "•b")
        kb.backspace()
        self.assertEqual((kb.peek, kb.shown()), (None, "•"))
        # Caret moves (LB/RB, Home/End, field left/right) clear peek.
        kb.type_text("c")
        self.assertEqual(kb.shown(), "•c")
        kb.caret(-1)
        self.assertEqual((kb.peek, kb.shown()), (None, "••"))
        kb.type_text("d")
        self.assertEqual(kb.shown(), "•d•")
        kb.caret_home()
        self.assertEqual((kb.peek, kb.shown()), (None, "•••"))
        kb.type_text("e")
        self.assertEqual(kb.shown(), "e•••")
        kb.caret_end()
        self.assertEqual((kb.peek, kb.shown()), (None, "••••"))
        kb.type_text("f")
        self.assertEqual(kb.shown(), "••••f")
        kb.focus_field()
        kb.move(-1, 0)
        self.assertEqual((kb.peek, kb.shown()), (None, "•••••"))
        # Forward delete clears peek and never reveals.
        kb.type_text("g")
        self.assertEqual(kb.shown(), "••••g•")
        kb.delete()
        self.assertEqual((kb.peek, kb.shown()), (None, "•••••"))
        # Show/Hide eye toggle clears peek so hiding again does not show an old peek.
        kb.type_text("h")
        self.assertEqual(kb.shown(), "•••••h")
        kb.focus_field()
        kb.move(1, 0)
        kb.press()
        self.assertEqual((kb.hidden, kb.peek, kb.shown()), (False, None, kb.text))
        kb.type_text("i")
        self.assertIsNone(kb.peek)
        kb.focus_field()
        kb.move(1, 0)
        kb.press()  # Hide again
        self.assertEqual((kb.hidden, kb.peek, kb.shown()), (True, None, "•" * len(kb.text)))
        # Clear key clears peek.
        kb.type_text("j")
        self._focus(kb, lambda k: k.action == osk.CLEAR)
        kb.press()
        self.assertEqual((kb.text, kb.peek, kb.shown()), ("", None, ""))
        # Submit via Join clears peek.
        kb.type_text("k")
        self._focus(kb, lambda k: k.action == osk.DONE)
        self.assertEqual(kb.press(), "submit")
        self.assertEqual((kb.peek, kb.shown()), (None, "•"))

    def test_non_password_keyboards_never_peek(self):
        for kb in (osk.Keyboard(""), osk.Keyboard("", names=True)):
            kb.insert("a")
            self.assertIsNone(kb.peek)
            kb.type_text("b")
            self.assertIsNone(kb.peek)


if __name__ == "__main__":
    unittest.main()
