"""Tests for Add Game QR link-entry mode + OSK fallback in launcher Console."""
import unittest

from couchmix_launcher import console as con, osk, theme
from library import link_drop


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
        self.assertEqual(sup.last("link_drop_start"), {"cmd": "link_drop_start", "scene": c.room_scene()})
        kv = c.kb_view()
        self.assertTrue(kv["qrMode"])
        self.assertTrue(kv["starting"])
        self.assertEqual([b["id"] for b in kv["buttons"]], ["osk", "catalog"])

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
        self.assertEqual(sup.last("link_drop_start"), {"cmd": "link_drop_start", "scene": c.room_scene()})

        # Pressing B from QR mode closes Add Game and stops server
        c.press("back", "pad")
        self.assertEqual(c.screen, "all")
        self.assertEqual(sup.last("link_drop_stop"), {"cmd": "link_drop_stop"})

    def test_explicit_catalog_entry_accepts_github_shorthand_and_keeps_drafts_separate(self):
        c, sup = make_console()
        c.open_add()
        c.press("down", "pad")
        c.press("confirm", "pad")
        self.assertEqual(c.kb_view()["text"], "")
        c.type_text("org/repo", paste=True)
        c.press("back", "pad")
        c.press("confirm", "pad")
        self.assertEqual(c.kb_view()["text"], osk.PREFILL)
        c.press("back", "pad")
        c.press("down", "pad")
        c.press("confirm", "pad")
        self.assertEqual(c.kb_view()["text"], "org/repo")
        c.press("start", "pad")
        self.assertEqual(sup.last(), {"cmd": "follow_catalog", "url": "org/repo"})
        summary = {"id": "ac1", "url": "https://example.org/catalog.json", "name": "Studio", "count": 0}
        c.on_sup({"reply_to": "follow_catalog", "ok": True, "catalog": summary})
        self.assertEqual(sup.last(), {"cmd": "catalog", "id": "ac1", "limit": 6, "offset": 0})
        self.assertEqual((c.screen, c.catalog_draft), ("catalog", None))
        self.assertIn((("catalog", "ac1"), summary), c.all_items())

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
        self.assertEqual([b["id"] for b in kv["buttons"]], ["restart", "osk", "catalog"])
        self.assertEqual(kv["buttonIndex"], 0)

        # Confirm on button 0 restarts QR server
        c.press("confirm", "pad")
        self.assertEqual(sup.last("link_drop_start"), {"cmd": "link_drop_start", "scene": c.room_scene()})
        self.assertTrue(c.kb_view()["starting"])

    def test_link_drop_forwards_active_room_scene_and_matches_launcher_palette(self):
        c, sup = make_console()
        for scene in link_drop.ROOM_SCENES:
            c.background = scene
            c.open_add()
            self.assertEqual(sup.last("link_drop_start"), {"cmd": "link_drop_start", "scene": scene})
            c.press("back", "pad")

            expected = theme.room_theme(scene)
            actual = link_drop._SCENE_THEMES[scene]
            self.assertEqual(actual["scheme"], "light" if expected["light"] else "dark", scene)
            for ld_key, th_key in (
                ("ground", "ground"),
                ("raised", "raised"),
                ("raised2", "raised2"),
                ("text", "text"),
                ("muted", "muted"),
                ("accent", "accent"),
                ("on_accent", "onAccent"),
                ("ring", "ring"),
                ("focus_tint", "focusTint"),
                ("focus_text", "focusText"),
                ("focus_detail", "focusDetail"),
                ("sky", "sky"),
                ("coral", "coral"),
                ("coral_on_panel", "coralOnPanel"),
            ):
                self.assertEqual(actual[ld_key], expected[th_key], f"{scene}.{ld_key}")

    def test_catalog_promoted_transitions_from_game_page_to_catalog(self):
        c, sup = make_console()
        c.open_add()
        c.press("confirm", "pad")  # OSK game link mode
        c.type_text("https://studio.example/picks", paste=True)
        c.press("start", "pad")
        c.on_sup({"reply_to": "add", "ok": True, "id": "g_tmp", "duplicate": False, "started": True})
        self.assertEqual((c.screen, c.page), ("game", "g_tmp"))
        c.on_sup({"event": "download", "id": "g_tmp", "state": "connecting"})
        self.assertIn("g_tmp", c.downloads)

        summary = {"id": "c_picks", "url": "https://studio.example/picks", "name": "Studio Picks",
                   "description": "", "count": 2, "loading": False, "error": None}
        c.on_sup({"event": "catalog_promoted", "from_id": "g_tmp", "id": "c_picks", "catalog": summary})
        self.assertEqual((c.screen, c.catalog_id), ("catalog", "c_picks"))
        self.assertNotIn("g_tmp", c.downloads)
        self.assertEqual(c.catalogs["c_picks"]["name"], "Studio Picks")
        self.assertEqual(sup.last("catalog"), {"cmd": "catalog", "id": "c_picks", "limit": 6, "offset": 0})

    def test_upload_status_transitions_refresh_library_without_progress_spam(self):
        c, sup = make_console()
        c.open_add()
        url = "http://192.168.1.50:43210/tok123"
        c.on_sup({"reply_to": "link_drop_start", "ok": True, "active": True, "url": url, "links": []})

        def lib_count():
            return sum(1 for m in sup.sent if m.get("cmd") == "library")

        # Initial upload entry triggers one refresh.
        before = lib_count()
        c.on_sup({
            "event": "link_drop", "active": True, "url": url,
            "links": [{"entry_id": 1, "id": "g1", "url": "game.cmx", "title": "Game",
                       "status": "Uploading 20%", "tone": "ok"}],
        })
        self.assertEqual(lib_count(), before + 1)

        # Progress ticks do not spam library refresh.
        c.on_sup({
            "event": "link_drop", "active": True, "url": url,
            "links": [{"entry_id": 1, "id": "g1", "url": "game.cmx", "title": "Game",
                       "status": "Uploading 75%", "tone": "ok"}],
        })
        self.assertEqual(lib_count(), before + 1)

        # Transition to Installed refreshes library.
        c.on_sup({
            "event": "link_drop", "active": True, "url": url,
            "links": [{"entry_id": 1, "id": "g1", "url": "game.cmx", "title": "Game",
                       "status": "Installed", "tone": "ok"}],
        })
        self.assertEqual(lib_count(), before + 2)

    def test_local_game_info_source_and_multi_download_power_dialog(self):
        c, _ = make_console()
        rec = {
            "id": "g_local", "name": "Blocks", "state": "installed",
            "url": "local:com.example.blocks", "normalized_url": "local:com.example.blocks",
            "version": "1.0", "players": 2, "size": 4096, "kind": "game", "addons": [],
        }
        c.on_sup({"reply_to": "library", "ok": True, "games": [rec]})
        c.screen = "game"
        c.page = "g_local"
        c.page_rec = rec
        pv = c.page_view()
        facts = {f["label"]: f["value"] for f in pv["facts"]}
        self.assertEqual(facts.get("Source"), "Uploaded over Wi-Fi")
        self.assertNotIn("Address", facts)

        # Two concurrent active downloads in power confirm dialog
        c.downloads = {
            "a": {"id": "a", "state": "downloading"},
            "b": {"id": "b", "state": "verifying"},
        }
        c.power_ask = "poweroff"
        dlg = c.system_dialog()
        self.assertIn("2 downloads stop", dlg["body"])


if __name__ == "__main__":
    unittest.main()
