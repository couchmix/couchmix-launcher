"""Unit tests for Milestone 022 launcher itch.io UI, QR encoder, and purchase polling."""

import os
import sys
import unittest

LAUNCHER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if LAUNCHER not in sys.path:
    sys.path.insert(0, LAUNCHER)

from couchmix_launcher.navigation import LauncherMenus  # noqa: E402
from couchmix_launcher import qr  # noqa: E402


class FakeSock:
    def __init__(self, up=True):
        self.up = up
        self.sent = []

    def send(self, **msg):
        if not self.up:
            return False
        self.sent.append(msg)
        return True

    def last(self, cmd=None):
        items = [m for m in self.sent if cmd is None or m.get("cmd") == cmd]
        return items[-1] if items else None


class FakeClock:
    def __init__(self):
        self.now = 100.0
        self.timers = []

    def __call__(self):
        return self.now

    def timer(self, delay, fn):
        self.timers.append((self.now + delay, fn))

    def advance(self, dt):
        self.now += dt
        ready = [t for t in self.timers if t[0] <= self.now]
        self.timers = [t for t in self.timers if t[0] > self.now]
        for _, fn in ready:
            fn()


def _decode_qr_byte_mode(res):
    """Independent ISO/IEC 18004 verifier & Byte-mode ECC-L decoder.

    Checks finder patterns, timing strips, ALL alignment patterns (including
    (6, k) and (k, 6) for v7+), 18-bit BCH version info for v7+, format strings,
    Reed-Solomon zero syndromes on every block, and decodes the UTF-8 payload.
    """
    n = res["size"]
    mods = res["modules"]
    assert n >= 21 and (n - 17) % 4 == 0 and len(mods) == n * n
    ver = (n - 17) // 4
    grid = [mods[r * n:(r + 1) * n] for r in range(n)]
    reserved = [[False] * n for _ in range(n)]

    # 1. Verify 3 finders + separators
    for r0, c0 in ((0, 0), (0, n - 7), (n - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = r0 + dr, c0 + dc
                if 0 <= r < n and 0 <= c < n:
                    reserved[r][c] = True
                    if 0 <= dr <= 6 and 0 <= dc <= 6:
                        want = 1 if (dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)) else 0
                    else:
                        want = 0
                    assert grid[r][c] == want, f"finder mismatch v{ver} at ({r},{c})"

    # 2. Verify ALL alignment patterns (skipping only the 3 finder corners)
    coords = qr._VERSIONS_L[ver][6]
    for r0 in coords:
        for c0 in coords:
            if (r0 < 9 and c0 < 9) or (r0 < 9 and c0 >= n - 8) or (r0 >= n - 8 and c0 < 9):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    r, c = r0 + dr, c0 + dc
                    reserved[r][c] = True
                    want = 1 if (abs(dr) == 2 or abs(dc) == 2 or (dr == 0 and dc == 0)) else 0
                    assert grid[r][c] == want, f"alignment mismatch v{ver} center ({r0},{c0}) at ({r},{c})"

    # 3. Verify timing strips
    for i in range(8, n - 8):
        want = 1 if i % 2 == 0 else 0
        assert grid[6][i] == want and grid[i][6] == want, f"timing mismatch v{ver} at {i}"
        reserved[6][i] = reserved[i][6] = True

    # 4. Dark module & format info (both copies must match one of _FORMAT_L[0..7])
    assert grid[n - 8][8] == 1
    reserved[n - 8][8] = True
    coords1 = [(8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
               (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8)]
    coords2 = [(n - 1, 8), (n - 2, 8), (n - 3, 8), (n - 4, 8), (n - 5, 8), (n - 6, 8), (n - 7, 8),
               (8, n - 8), (8, n - 7), (8, n - 6), (8, n - 5), (8, n - 4), (8, n - 3), (8, n - 2), (8, n - 1)]
    f1 = f2 = 0
    for r, c in coords1:
        f1 = (f1 << 1) | grid[r][c]
        reserved[r][c] = True
    for r, c in coords2:
        f2 = (f2 << 1) | grid[r][c]
        reserved[r][c] = True
    assert f1 == f2 and f1 in qr._FORMAT_L, f"bad format v{ver}: {f1:#x} vs {f2:#x}"
    mask = qr._FORMAT_L.index(f1)

    # 5. Version info for v >= 7 (both 6x3 blocks)
    if ver >= 7:
        v1 = v2 = 0
        for i in range(18):
            a, b = i // 3, n - 11 + (i % 3)
            v1 |= grid[a][b] << i
            v2 |= grid[b][a] << i
            reserved[a][b] = reserved[b][a] = True
        assert v1 == v2 == qr._VERSION_INFO[ver], f"bad version info v{ver}: {v1:#x} vs {v2:#x}"

    # 6. Extract unmasked bits in zigzag order
    bits = []
    col = n - 1
    up = True
    while col > 0:
        if col == 6:
            col -= 1
        for r in (range(n - 1, -1, -1) if up else range(n)):
            for dc in (0, -1):
                c = col + dc
                if not reserved[r][c]:
                    b = grid[r][c] ^ (1 if qr._mask_fn(mask, r, c) else 0)
                    bits.append(b)
        col -= 2
        up = not up

    total_cw, ec_len, g1b, g1d, g2b, g2d, _ = qr._VERSIONS_L[ver]
    assert len(bits) >= total_cw * 8
    cws = [sum(bits[i * 8 + j] << (7 - j) for j in range(8)) for i in range(total_cw)]

    # 7. De-interleave blocks & verify RS syndromes == 0
    block_lens = [g1d] * g1b + [g2d] * g2b
    data_blocks = [[] for _ in block_lens]
    pos = 0
    for i in range(max(block_lens)):
        for bi, blen in enumerate(block_lens):
            if i < blen:
                data_blocks[bi].append(cws[pos])
                pos += 1
    ec_blocks = [[] for _ in block_lens]
    for _ in range(ec_len):
        for bi in range(len(block_lens)):
            ec_blocks[bi].append(cws[pos])
            pos += 1
    assert pos == total_cw
    for dblk, eblk in zip(data_blocks, ec_blocks):
        assert qr._rs_remainder(dblk, ec_len) == eblk, f"RS parity mismatch v{ver}"

    # 8. Parse Byte-mode payload
    data_bits = []
    for dblk in data_blocks:
        for cw in dblk:
            for i in range(7, -1, -1):
                data_bits.append((cw >> i) & 1)

    def take(k):
        val = 0
        for _ in range(k):
            val = (val << 1) | data_bits.pop(0)
        return val

    mode = take(4)
    assert mode == 0b0100
    length = take(8 if ver < 10 else 16)
    raw = bytes(take(8) for _ in range(length))
    return ver, raw.decode("utf-8")


class QrEncoderTests(unittest.TestCase):
    def test_encodes_and_roundtrips_versions_1_through_14(self):
        # Cover short URLs, v7-v10 (alignment at row/col 6), and ~330-byte PKCE OAuth URLs (v11-v14)
        pkce_url = (
            "https://itch.io/user/oauth?client_id=52aefcf0ac545f58f5906298b2ce0a0c"
            "&scope=profile%3Ame+profile%3Aowned+profile%3Acollections"
            "&response_type=code&redirect_uri=http%3A%2F%2F127.0.0.1%3A8765%2Fcallback"
            "&code_challenge=ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789abcdefg"
            "&code_challenge_method=S256&state=0123456789abcdef012345"
        )
        samples = [
            "https://itch.io/user/oauth/device?code=ABCD-1234",
            "https://morphcat.itch.io/micromages",
            "https://itch.io/a?" + "x" * 130,   # v7 (align includes (6,22) and (22,6))
            "https://itch.io/a?" + "y" * 170,   # v8
            "https://itch.io/a?" + "z" * 210,   # v9
            "https://itch.io/a?" + "w" * 250,   # v10
            pkce_url,                            # v11/v12 (~315 bytes)
            "https://itch.io/p?" + "q" * 420,   # v14
        ]
        seen_versions = set()
        for url in samples:
            with self.subTest(n=len(url)):
                res = qr.encode(url)
                ver, decoded = _decode_qr_byte_mode(res)
                self.assertEqual(decoded, url)
                seen_versions.add(ver)
        self.assertTrue(any(v >= 7 for v in seen_versions))
        self.assertTrue(any(v >= 11 for v in seen_versions))

    def test_empty_and_overlong_input(self):
        self.assertEqual(qr.encode(""), {"size": 0, "modules": []})
        with self.assertRaises(ValueError):
            qr.encode("a" * 500)


class ConsoleItchUiTests(unittest.TestCase):
    def make_console(self):
        sup, inp, bt = FakeSock(), FakeSock(), FakeSock()
        clock = FakeClock()
        logs = []
        c = LauncherMenus(sup, inp, bt, lambda ev, **kw: logs.append((ev, kw)), clock.timer, clock=clock)
        c.on_sup({"reply_to": "status", "ok": True, "state": "idle"})
        c.on_sup({"reply_to": "library", "ok": True, "games": []})
        c.on_sup({"reply_to": "profiles", "ok": True, "active": "default",
                  "profiles": [{"id": "default", "name": "Chris", "avatar": 0}]})
        sup.sent.clear()
        return c, sup, clock

    def test_profile_linked_accounts_qr_auth_flow(self):
        c, sup, _ = self.make_console()
        c.open_pmenu()
        c.press("up", "pad")
        c.press("confirm", "pad")
        c.press("confirm", "pad")
        self.assertEqual(c.screen, "itchauth")
        self.assertEqual(sup.last("itch_auth_start")["method"], "device")

        # Pending QR arrives
        c.on_sup({
            "reply_to": "itch_auth_start", "ok": True,
            "auth": {
                "state": "pending", "method": "device", "user_code": "KX7T-4MPB",
                "verification_uri": "https://itch.io/user/oauth/device",
                "verification_uri_complete": "https://itch.io/user/oauth/device?code=KX7T-4MPB",
            },
        })
        av = c.itchauth_view()
        self.assertEqual(av["user_code"], "KX7T-4MPB")
        self.assertGreaterEqual(av["qr"]["size"], 21)

        # Authorized event returns to Linked accounts and shows @username
        c.on_sup({"event": "itch_auth", "state": "authorized", "profile": "default",
                  "user": {"id": 42, "username": "couchplayer", "display_name": "Couch Player"}})
        self.assertEqual(c.screen, "home")
        self.assertEqual(c.pmenu_view()["linkedAccounts"][0]["detail"], "@couchplayer")
        c.press("confirm", "pad")
        self.assertEqual(c.dialog_view()["focus"], "no")
        c.press("left", "pad")
        c.press("confirm", "pad")
        self.assertIsNotNone(sup.last("itch_sign_out"))

    def test_browse_picks_and_paid_purchase_poll_auto_download(self):
        c, sup, clock = self.make_console()
        c.on_sup({"reply_to": "itch_status", "ok": True, "linked": True,
                  "user": {"id": 42, "username": "couchplayer"}})
        # Open itch.io from the Your Libraries shelf.
        for _ in range(6):
            c.press("down", "pad")
        c.press("confirm", "pad")
        self.assertEqual(c.screen, "itch")
        self.assertIsNotNone(sup.last("itch_picks"))

        # Populate picks with 1 free GBA game + 1 paid NES game (Micro Mages)
        c.on_sup({
            "reply_to": "itch_picks", "ok": True,
            "collections": [{
                "id": 8552871, "title": "Couchmix Test Picks",
                "games": [
                    {"itch_id": 101, "id": "aaaa1111bbbb2222", "title": "Pocket Quest",
                     "creator": "Indie Dev", "page_url": "https://indiedev.itch.io/pocket-quest",
                     "price_text": "Free", "min_price": 0, "purchase_required": False, "can_download": True},
                    {"itch_id": 415749, "id": "cccc3333dddd4444", "title": "Micro Mages",
                     "creator": "Morphcat", "page_url": "https://morphcat.itch.io/micromages",
                     "price_text": "$9.99", "min_price": 999, "purchase_required": True, "can_download": False},
                ],
            }],
        })
        iv = c.itch_view()
        self.assertEqual(len(iv["games"]), 2)
        self.assertEqual(iv["games"][1]["badge"], "$9.99")

        # Move right to Micro Mages and press A -> opens GamePage & lazily queries itch_game_info
        c.press("right", "pad")
        c.press("confirm", "pad")
        self.assertEqual(c.screen, "game")
        self.assertEqual(sup.last("itch_game_info")["game_id"], 415749)

        c.on_sup({
            "reply_to": "itch_game_info", "ok": True, "linked": True,
            "game": {
                "itch_id": 415749, "id": "cccc3333dddd4444", "title": "Micro Mages",
                "creator": "Morphcat", "page_url": "https://morphcat.itch.io/micromages",
                "price_text": "$9.99", "min_price": 999, "purchase_required": True, "can_download": False,
                "playable": True, "runtime": "couchmix-libretro", "adapter": "libretro-nes",
                "runtime_label": "NES", "upload_id": 2001, "upload_size": 40960,
            },
        })
        pv = c.page_view()
        self.assertIn("Get on itch.io ($9.99)", pv["actions"])
        self.assertIn("View on itch.io", pv["actions"])
        self.assertIn({"label": "Source", "value": "itch.io"}, pv["facts"])
        self.assertIn({"label": "Runtime", "value": "NES"}, pv["facts"])

        # Press A on "Get on itch.io ($9.99)" -> opens QR purchase modal
        c.press("confirm", "pad")
        mv = c.itch_modal_view()
        self.assertEqual(mv["kind"], "purchase")
        self.assertGreaterEqual(mv["qr"]["size"], 21)

        # Advance 5s -> automatic ownership poll fires
        sup.sent.clear()
        clock.advance(5.1)
        self.assertEqual(sup.last("itch_check_ownership")["game_id"], 415749)

        # Ownership flips to True -> modal closes & itch_add starts automatically!
        c.on_sup({"reply_to": "itch_check_ownership", "ok": True, "game_id": 415749, "owned": True})
        self.assertEqual(c.itch_modal_view(), {})
        self.assertEqual(sup.last("itch_add")["game_id"], 415749)

    def test_tab_switching_unlinked_library_prompts_link(self):
        c, _sup, _ = self.make_console()
        c.open_itch_browse(back_to="all")
        c.press("rb", "pad")
        self.assertEqual(c.itch_view()["tab"], "library")
        self.assertFalse(c.itch_view()["linked"])
        # Confirm on unlinked library launches QR auth
        c.press("confirm", "pad")
        self.assertEqual(c.screen, "itchauth")

    def test_html5_gamepad_warning_dialog_confirm_and_cancel(self):
        c, sup, _ = self.make_console()
        c.on_sup({"reply_to": "itch_status", "ok": True, "linked": True,
                  "user": {"id": 42, "username": "couchplayer"}})
        c.open_itch_game({
            "itch_id": 104, "id": "eeee5555ffff6666", "title": "Web Jam",
            "creator": "Web Dev", "page_url": "https://webdev.itch.io/web-jam",
            "price_text": "Free", "min_price": 0, "purchase_required": False, "can_download": True,
        })
        c.on_sup({
            "reply_to": "itch_game_info", "ok": True, "linked": True,
            "game": {
                "itch_id": 104, "id": "eeee5555ffff6666", "title": "Web Jam",
                "creator": "Web Dev", "page_url": "https://webdev.itch.io/web-jam",
                "price_text": "Free", "min_price": 0, "purchase_required": False, "can_download": True,
                "playable": True, "runtime": "couchmix-web", "adapter": "web-html5",
                "runtime_label": "HTML5", "upload_id": 1004, "needs_gamepad_warning": True,
            },
        })
        sup.sent.clear()
        # Pressing A on Download opens the gamepad warning confirm dialog
        c.press("confirm", "pad")
        dv = c.dialog_view()
        self.assertEqual(dv["yes"], "Download anyway")
        self.assertIn("keyboard or mouse", dv["body"])
        self.assertIsNone(sup.last("itch_add"))

        # Canceling dismisses without sending itch_add
        c.press("back", "pad")
        self.assertEqual(c.dialog_view(), {})
        self.assertIsNone(sup.last("itch_add"))

        # Opening again and confirming sends itch_add with allow_web=True
        c.press("confirm", "pad")
        c.press("confirm", "pad")
        add = sup.last("itch_add")
        self.assertIsNotNone(add)
        self.assertEqual(add["game_id"], 104)
        self.assertTrue(add["allow_web"])

    def test_profile_switch_clears_itch_library_and_refreshes_status(self):
        c, sup, _ = self.make_console()
        c.itch_lib_games = [{"itch_id": 101, "title": "Pocket Quest"}]
        sup.sent.clear()
        c.on_sup({
            "event": "profiles", "active": "p2",
            "profiles": [
                {"id": "default", "name": "Chris", "avatar": 0},
                {"id": "p2", "name": "Alex", "avatar": 1},
            ],
        })
        self.assertEqual(c.itch_lib_games, [])
        self.assertIsNotNone(sup.last("itch_status"))

    def test_installed_itch_game_update_and_view_page_modal(self):
        c, sup, _ = self.make_console()
        gid = "1111222233334444"
        rec = {
            "id": gid, "name": "Pocket Quest", "state": "installed", "size": 4096,
            "runtime": "couchmix-libretro", "adapter": "libretro-gba",
            "source": {"kind": "itch", "game_id": 101, "page_url": "https://indiedev.itch.io/pocket-quest"},
            "update_available": {"upload_id": 1001, "build_id": 11},
        }
        c.on_sup({"reply_to": "library", "ok": True, "games": [rec]})
        c.open_game(gid)
        c.on_sup({"reply_to": "game", "ok": True, "game": {**rec, "save": {"state": "none"}}})
        pv = c.page_view()
        self.assertIn("Update game", pv["actions"])
        self.assertIn("View on itch.io", pv["actions"])
        self.assertIn({"label": "Source", "value": "itch.io"}, pv["facts"])

        # Trigger Update game
        sup.sent.clear()
        c.game_action("update_game")
        self.assertEqual(sup.last("update_game")["id"], gid)

        # Trigger View on itch.io QR modal
        c.game_action("itch_page")
        mv = c.itch_modal_view()
        self.assertEqual(mv["kind"], "page")
        self.assertEqual(mv["url"], "https://indiedev.itch.io/pocket-quest")
        self.assertGreaterEqual(mv["qr"]["size"], 21)

    def test_itch_preview_and_purchase_modal_survive_library_changed_and_no_such_game(self):
        c, sup, clock = self.make_console()
        c.on_sup({"reply_to": "itch_status", "ok": True, "linked": True,
                  "user": {"id": 42, "username": "couchplayer"}})
        c.open_itch_game({
            "itch_id": 415749, "id": "cccc3333dddd4444", "title": "Micro Mages",
            "creator": "Morphcat", "page_url": "https://morphcat.itch.io/micromages",
            "price_text": "$9.99", "min_price": 999, "purchase_required": True, "can_download": False,
        })
        c.open_itch_purchase_modal(c.itch_preview)
        sup.sent.clear()

        # Background library_changed must NOT send cmd="game" for an itch_preview or close the modal!
        c.on_sup({"event": "library_changed"})
        self.assertIsNone(sup.last("game"))
        self.assertEqual(c.screen, "game")
        self.assertEqual(c.itch_modal_view()["kind"], "purchase")

        # Even if a late no_such_game reply arrives, itch_preview stays open
        c.on_sup({"reply_to": "game", "ok": False, "error": "no_such_game", "id": "cccc3333dddd4444"})
        self.assertEqual(c.screen, "game")
        self.assertEqual(c.itch_modal_view()["kind"], "purchase")

        # If a poll reply is dropped, checking resets after 12s so polling resumes
        clock.advance(5.1)
        self.assertTrue(c.itch_modal["checking"])
        sup.sent.clear()
        clock.advance(15.0)
        self.assertIsNotNone(sup.last("itch_check_ownership"))

    def test_itch_auth_event_for_other_profile_is_ignored(self):
        c, _sup, _ = self.make_console()
        c.on_sup({"reply_to": "itch_status", "ok": True, "linked": True,
                  "profile": "default", "user": {"id": 42, "username": "chris"}})
        c.on_sup({"event": "itch_auth", "state": "signed_out", "profile": "p2"})
        self.assertTrue(c.itch_acct["linked"])
        self.assertEqual(c.itch_acct["user"]["username"], "chris")

    def test_stale_library_and_ownership_replies_are_ignored(self):
        c, sup, _ = self.make_console()
        c.on_sup({
            "event": "profiles", "active": "p2",
            "profiles": [
                {"id": "default", "name": "Chris", "avatar": 0},
                {"id": "p2", "name": "Alex", "avatar": 1},
            ],
        })
        # Late itch_library reply for previous profile "default" must NOT populate p2's library
        c.on_sup({"reply_to": "itch_library", "ok": True, "profile": "default",
                  "games": [{"itch_id": 101, "title": "Chris Secret Game"}]})
        self.assertEqual(c.itch_lib_games, [])

        # Late ownership reply for game 111 while game 222's purchase modal is open must NOT buy/add 222
        c.open_itch_purchase_modal({
            "itch_id": 222, "title": "Game 222", "page_url": "https://a.itch.io/g222",
            "price_text": "$5.00", "purchase_required": True,
        })
        sup.sent.clear()
        c.on_sup({"reply_to": "itch_check_ownership", "ok": True, "game_id": 111, "owned": True})
        self.assertIsNone(sup.last("itch_add"))
        self.assertEqual(c.itch_modal_view()["kind"], "purchase")

        # Partial failure during update check must not claim "Everything is up to date."
        c.on_sup({"reply_to": "itch_check_updates", "ok": True, "updates": [], "checked": 0, "failed": 1})
        self.assertIn("Couldn't check", c.toasts_said[-1])

    def test_add_url_choose_version_sets_add_pending_and_opens_game(self):
        c, sup, clock = self.make_console()
        gid = "aaaa1111bbbb2222"
        versions = [
            {"upload_id": 10, "adapter": "libretro-nes", "filename": "game.nes", "label": "NES"},
            {"upload_id": 11, "adapter": "libretro-gb", "filename": "game.gb", "label": "GB"},
        ]
        c.open_add_link()
        c.type_text("dev.itch.io/multi")
        c.submit_add()
        self.assertIsNotNone(c.add_pending)
        url = c.add_url

        # Supervisor asks user to pick a version
        c.on_sup({
            "reply_to": "add", "ok": False, "error": "choose_version",
            "id": gid, "game_id": 505, "title": "Multi", "versions": versions,
        })
        self.assertIsNone(c.add_pending)
        self.assertEqual(c.itch_modal_view()["kind"], "versions")

        # Pick the second version -> sends versioned add and locks keyboard with add_pending
        sup.sent.clear()
        c.press("down", "pad")
        c.press("confirm", "pad")
        self.assertEqual(c.itch_modal_view(), {})
        add_req = sup.last("add")
        self.assertEqual(add_req, {"cmd": "add", "url": url,
                                   "version": {"upload_id": 11, "adapter": "libretro-gb"}})
        self.assertIsNotNone(c.add_pending)
        self.assertEqual(c.kb_view()["tone"], "busy")
        before = c.kb.text
        c.press("x", "pad")
        self.assertEqual(c.kb.text, before)

        # Reply opens the game page cleanly and clears add_pending
        c.on_sup({"reply_to": "add", "ok": True, "id": gid, "started": True})
        self.assertIsNone(c.add_pending)
        self.assertEqual(c.screen, "game")
        self.assertEqual(c.page, gid)

        # Timeout on versioned add sets add_error and clears add_pending (uses its own timer, not initial submit's)
        c.open_add_link()
        c.type_text("dev.itch.io/slow")
        c.submit_add()
        c.on_sup({
            "reply_to": "add", "ok": False, "error": "choose_version",
            "id": gid, "game_id": 505, "title": "Slow", "versions": versions,
        })
        clock.advance(1.0)
        c.press("confirm", "pad")
        self.assertIsNotNone(c.add_pending)
        clock.advance(9.5)
        self.assertIsNotNone(c.add_pending)
        clock.advance(1.0)
        self.assertIsNone(c.add_pending)
        self.assertIn("didn't answer", c.add_error)

        # Send failure on versioned add sets add_error without setting add_pending
        c.on_sup({
            "reply_to": "add", "ok": False, "error": "choose_version",
            "id": gid, "game_id": 505, "title": "Slow", "versions": versions,
        })
        sup.up = False
        c.press("confirm", "pad")
        self.assertIsNone(c.add_pending)
        self.assertIn("isn't answering", c.add_error)

    def test_choose_version_download_guards_and_itch_add_page_url(self):
        c, _sup, _ = self.make_console()
        gid = "1111222233334444"
        other_gid = "5555666677778888"
        preview_gid = "9999888877776666"
        versions = [{"upload_id": 10, "adapter": "libretro-nes", "filename": "game.nes", "label": "NES"}]
        c.on_sup({"reply_to": "library", "ok": True, "games": [
            {"id": gid, "name": "Game A", "state": "not_installed"},
            {"id": other_gid, "name": "Game B", "state": "installed"},
        ]})

        # Late choose_version for download after navigating to Settings is ignored
        c.download(gid)
        c.open_settings()
        c.on_sup({
            "reply_to": "download", "ok": False, "error": "choose_version",
            "id": gid, "title": "Game A", "versions": versions,
        })
        self.assertIsNone(c.itch_modal)
        self.assertEqual(c.pending.get("download"), [])

        # Late choose_version for download while viewing a different game page is ignored
        c.open_game(other_gid)
        c.download(gid)
        c.on_sup({
            "reply_to": "download", "ok": False, "error": "choose_version",
            "id": gid, "title": "Game A", "versions": versions,
        })
        self.assertIsNone(c.itch_modal)

        # Late choose_version while a confirm dialog is already open is ignored
        c.open_game(gid)
        c.download(gid)
        c.ask_confirm("remove", gid)
        c.on_sup({
            "reply_to": "download", "ok": False, "error": "choose_version",
            "id": gid, "title": "Game A", "versions": versions,
        })
        self.assertIsNone(c.itch_modal)
        self.assertIsNotNone(c.confirm)

        # itch_add choose_version preserves page_url from itch_preview and increments itch_modal_seq
        c.confirm = None
        c.open_itch_game({
            "itch_id": 777, "id": preview_gid, "title": "Preview Game",
            "page_url": "https://dev.itch.io/preview-game", "playable": True,
        })
        seq_before = c.itch_modal_seq
        c.on_sup({
            "reply_to": "itch_add", "ok": False, "error": "choose_version",
            "id": preview_gid, "game_id": 777, "title": "Preview Game", "versions": versions,
        })
        self.assertEqual(c.itch_modal_seq, seq_before + 1)
        self.assertEqual(c.itch_modal["request"].get("page_url"), "https://dev.itch.io/preview-game")

        # Guard empty versions list in press_itch_modal
        c.open_itch_versions("Empty", [], {"cmd": "itch_add", "game_id": 777})
        c.press("down", "pad")
        c.press("confirm", "pad")
        self.assertEqual(c.itch_modal["kind"], "versions")

    def test_preview_download_couchmix_auto_omits_allow_web(self):
        c, sup, _ = self.make_console()
        c.on_sup({"reply_to": "itch_status", "ok": True, "linked": True,
                  "user": {"id": 42, "username": "couchplayer"}})
        c.open_itch_game({
            "itch_id": 303, "id": "9999aaaabbbbcccc", "title": "Mystery Zip",
            "page_url": "https://dev.itch.io/mystery-zip",
            "price_text": "Free", "min_price": 0, "purchase_required": False, "can_download": True,
        })
        c.on_sup({
            "reply_to": "itch_game_info", "ok": True, "linked": True,
            "game": {
                "itch_id": 303, "id": "9999aaaabbbbcccc", "title": "Mystery Zip",
                "page_url": "https://dev.itch.io/mystery-zip",
                "price_text": "Free", "min_price": 0, "purchase_required": False, "can_download": True,
                "playable": True, "runtime": "couchmix-auto", "adapter": "zip-inspect",
                "upload_id": 9003,
            },
        })
        sup.sent.clear()
        c.press("confirm", "pad")
        add = sup.last("itch_add")
        self.assertIsNotNone(add)
        self.assertEqual(add["game_id"], 303)
        self.assertEqual(add["upload_id"], 9003)
        self.assertNotIn("allow_web", add)


if __name__ == "__main__":
    unittest.main()
