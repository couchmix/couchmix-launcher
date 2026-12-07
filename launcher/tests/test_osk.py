#!/usr/bin/env python3
"""Unit tests for the on-screen keyboard (couchmix_launcher/osk.py).

Standard library only:  python3 -m unittest tests.test_osk   (from launcher/)
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from keyboard_driver import plan_password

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
