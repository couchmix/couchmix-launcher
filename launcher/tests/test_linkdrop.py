"""Tests for Add Game QR link-entry mode + OSK fallback in launcher Console."""
import unittest

from couchmix_launcher import console as con, osk


class FakeConn:
    def __init__(self, up=True):
        self.up = up
        self.sent = []

    def send(self, **msg):
        if not self.up:
            return False
        self.sent.append(msg)
        return True

    def last(self, cmd=None):
        if cmd is None:
            return self.sent[-1] if self.sent else None
        for m in reversed(self.sent):
            if m.get("cmd") == cmd:
                return m
        return None


def make_console():
    sup, inp, bt, sysd = FakeConn(), FakeConn(), FakeConn(), FakeConn()
    c = con.Console(sup, inp, bt, lambda *a, **kw: None, lambda *a: None, clock=lambda: 100.0)
    c.on_sup({"reply_to": "status", "ok": True, "state": "idle"})
    c.on_sup({"reply_to": "library", "ok": True, "games": []})
    return c, sup


class LinkDropLauncherTests(unittest.TestCase):
    def test_open_add_starts_qr_link_server_and_shows_osk_fallback(self):
        c, sup = make_console()
        c.open_add()
        self.assertEqual(c.screen, "add")
        self.assertEqual(sup.last("link_drop_start"), {"cmd": "link_drop_start"})
        kv = c.kb_view()
        self.assertTrue(kv["qrMode"])
        self.assertTrue(kv["starting"])
        self.assertEqual([b["id"] for b in kv["buttons"]], ["osk"])

        url = "http://192.168.1.50:43210/tok123"
        c.on_sup({
            "reply_to": "link_drop_start",
            "ok": True,
            "active": True,
            "url": url,
            "links": [],
        })
        kv = c.kb_view()
        self.assertTrue(kv["active"])
        self.assertFalse(kv["starting"])
        self.assertEqual(kv["url"], url)
        self.assertGreater(kv["qr"]["size"], 0)

        # Incoming submitted link updates list and refreshes library
        before_lib = sum(1 for m in sup.sent if m.get("cmd") == "library")
        c.on_sup({
            "event": "link_drop",
            "active": True,
            "url": url,
            "links": [{"url": "https://example.com/blocks.cmx.json", "title": "blocks", "status": "Added", "tone": "ok"}],
        })
        kv = c.kb_view()
        self.assertEqual(len(kv["links"]), 1)
        self.assertEqual(kv["links"][0]["status"], "Added")
        after_lib = sum(1 for m in sup.sent if m.get("cmd") == "library")
        self.assertGreater(after_lib, before_lib)

        # Pressing A on "Type link on TV" stops server and enters OSK mode
        c.press("confirm", "pad")
        self.assertEqual(sup.last("link_drop_stop"), {"cmd": "link_drop_stop"})
        kv = c.kb_view()
        self.assertFalse(kv.get("qrMode"))
        self.assertEqual(kv["text"], osk.PREFILL)

        # Pressing B from OSK returns to QR mode and restarts server
        c.press("back", "pad")
        self.assertEqual(c.screen, "add")
        self.assertTrue(c.kb_view()["qrMode"])
        self.assertEqual(sup.last("link_drop_start"), {"cmd": "link_drop_start"})

        # Pressing B from QR mode closes Add Game and stops server
        c.press("back", "pad")
        self.assertEqual(c.screen, "all")
        self.assertEqual(sup.last("link_drop_stop"), {"cmd": "link_drop_stop"})

    def test_idle_timeout_offers_restart_and_osk(self):
        c, sup = make_console()
        c.open_add()
        c.on_sup({
            "reply_to": "link_drop_start",
            "ok": True,
            "active": True,
            "url": "http://192.168.1.50:43210/tok123",
            "links": [],
        })
        c.on_sup({
            "event": "link_drop",
            "active": False,
            "url": "",
            "links": [],
        })
        kv = c.kb_view()
        self.assertFalse(kv["active"])
        self.assertEqual([b["id"] for b in kv["buttons"]], ["restart", "osk"])
        self.assertEqual(kv["buttonIndex"], 0)

        # Confirm on button 0 restarts QR server
        c.press("confirm", "pad")
        self.assertEqual(sup.last("link_drop_start"), {"cmd": "link_drop_start"})
        self.assertTrue(c.kb_view()["starting"])


if __name__ == "__main__":
    unittest.main()
