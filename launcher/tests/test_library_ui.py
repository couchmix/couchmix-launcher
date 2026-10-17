#!/usr/bin/env python3
"""Tests for couchmix_launcher/library_ui.py: what the library and game
pages say, from the supervisor's records. Standard library only.

  python3 -m unittest tests.test_library_ui     (from launcher/)
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from couchmix_launcher import library_ui as lib  # noqa: E402

NOW = 1_800_000_000.0


class Names(unittest.TestCase):
    def test_name_from_record_then_manifest_then_url(self):
        self.assertEqual(lib.display_name({"name": " Probe "}), "Probe")
        self.assertEqual(lib.display_name({"name": "", "manifest": {"name": "Blocks"}}), "Blocks")
        self.assertEqual(lib.display_name({"url": "https://x.example/a/My%20Game.cmx?x=1"}), "My Game")
        self.assertEqual(lib.display_name({"url": "https://x.example/"}), "Untitled game")
        self.assertEqual(lib.display_name({"name": 7, "url": "https://x.example/g.CMX"}), "g")


class Sorting(unittest.TestCase):
    def test_recently_played_first_then_newest_added(self):
        games = [
            {"id": "a", "name": "Old", "last_played": NOW - 9000, "added": NOW - 99999},
            {"id": "b", "name": "New", "added": NOW - 10},
            {"id": "c", "name": "Recent", "last_played": NOW - 10},
            {"id": "d", "name": "alpha", "added": NOW - 500},
            {"id": "e", "name": "Beta", "added": NOW - 500},
            {"id": "f", "name": "Iso", "last_played": "2027-01-15T05:00:00+00:00"},  # NOW - 3 h
        ]
        self.assertEqual([g["id"] for g in lib.sort_games(games)], ["c", "a", "f", "b", "d", "e"])


class States(unittest.TestCase):
    def test_row_labels(self):
        cases = [
            ({"state": "installed"}, None, ("Installed", "ok")),
            ({"state": "not_installed"}, None, ("Not installed", "dim")),
            ({"state": "unplayable"}, None, ("Can't be played", "bad")),
            ({"state": "failed", "error": {"kind": "not_found"}}, None, ("Download failed", "bad")),
            ({"state": "failed", "error": {"kind": "interrupted"}}, None, ("Download interrupted", "bad")),
            ({"state": "downloading"}, None, ("Downloading", "busy")),
            ({"state": "downloading"}, {"state": "connecting"}, ("Connecting...", "busy")),
            ({"state": "downloading"}, {"state": "downloading", "got": 42, "total": 100},
             ("Downloading 42%", "busy")),
            ({"state": "downloading"}, {"state": "downloading", "got": 5}, ("Downloading", "busy")),
            ({"state": "downloading"}, {"state": "verifying"}, ("Checking...", "busy")),
            ({"state": "downloading"}, {"state": "verifying", "checked": 3 << 30, "to_check": 8 << 30},
             ("Checking 37%", "busy")),
            ({"state": "downloading"}, {"state": "verifying", "checked": 5, "to_check": 0}, ("Checking...", "busy")),
            # A newer event wins over the record until the record catches up.
            ({"state": "failed"}, {"state": "connecting"}, ("Connecting...", "busy")),
            ({"state": "downloading"}, {"state": "installed"}, ("Installed", "ok")),
            ({"state": "downloading"}, {"state": "cancelled"}, ("Not installed", "dim")),
            ({"state": "downloading"}, {"state": "interrupted"}, ("Download interrupted", "bad")),
            ({}, None, ("Not installed", "dim")),
        ]
        for rec, dl, want in cases:
            self.assertEqual(lib.row_status(rec, dl), want, (rec, dl))

    def test_old_event_doesnt_override_a_settled_record(self):
        self.assertEqual(lib.state_of({"state": "installed"}, {"state": "failed"}), "installed")

    def test_error_from_event_or_record(self):
        dl = {"state": "failed", "error": {"kind": "offline", "retryable": True}}
        self.assertEqual(lib.error_of({"state": "downloading"}, dl)["kind"], "offline")
        self.assertEqual(lib.error_of({"state": "failed", "error": {"kind": "no_space"}})["kind"], "no_space")
        self.assertEqual(lib.error_of({"state": "unplayable", "reason": "bad_elf", "detail": "x86-64"}),
                         {"kind": "bad_elf", "detail": "x86-64"})
        self.assertEqual(lib.error_of({"state": "downloading"}, {"state": "interrupted"})["kind"], "interrupted")
        self.assertIsNone(lib.error_of({"state": "installed"}))

    def test_a_sentence_for_every_error_kind(self):
        kinds = ["offline", "host_not_found", "publisher_unavailable", "not_found", "access_denied",
                 "secure_connection_failed", "too_many_redirects", "not_a_cart", "too_large",
                 "no_space", "interrupted", "invalid_cart"]
        self.assertEqual(sorted(lib.ERRORS), sorted(kinds))
        self.assertEqual(lib.error_sentence("not_a_cart"), "This address is a web page, not a cartridge.")
        self.assertEqual(lib.error_sentence("something_new"), lib.ERROR_DEFAULT)
        for s in lib.ERRORS.values():
            self.assertTrue(s.endswith("."), s)

    def test_a_sentence_for_every_refusal(self):
        # The library's and the supervisor's reasons (MILESTONE_021, "The
        # runner contract"), each its own plain sentence but the zip's.
        new = ["format_unsupported", "runtime_unsupported", "bad_exec", "bad_env", "bad_elf", "static_binary",
               "no_present", "bad_tree", "save_too_large", "missing_library", "jail_failed"]
        kept = ["not_a_zip", "zip_damaged", "zip_ambiguous", "zip_unsupported", "too_large", "file_too_large",
                "manifest_damaged"]
        for kind in new + kept:
            text = lib.unplayable_sentence(kind)
            self.assertNotEqual(text, lib.UNPLAYABLE_DEFAULT, kind)
            self.assertTrue(text.endswith(".") and len(text) < 80, text)
        self.assertEqual(len({lib.UNPLAYABLE[k] for k in new}), len(new), "each new reason says its own thing")
        for gone in ("abi_unsupported", "abi_too_new", "wasm_frame_yield", "wasm_bad_import", "wasm_memory",
                     "wasm_missing_export", "wasm_damaged", "no_wasm", "save_invalid", "bad_net_domains"):
            self.assertNotIn(gone, lib.UNPLAYABLE)
            self.assertEqual(lib.unplayable_sentence(gone), lib.UNPLAYABLE_DEFAULT)
        for text in lib.UNPLAYABLE.values():
            self.assertNotIn("wasm", text.lower())

    def test_status_lines(self):
        self.assertEqual(lib.status({"state": "installed"})[:2], ("ok", "Ready to play."))
        tone, text, detail, frac = lib.status({"state": "failed", "error": {"kind": "not_found", "detail": "HTTP 404"}})
        self.assertEqual((tone, text, detail, frac), ("bad", lib.ERRORS["not_found"], "HTTP 404", None))
        tone, text, _, frac = lib.status({"state": "downloading"},
                                         {"state": "downloading", "got": 1_500_000, "total": 6_000_000,
                                          "rate": 2_000_000})
        self.assertEqual((tone, frac), ("busy", 0.25))
        self.assertEqual(text, "Downloading 1.5 MB of 6.0 MB  ·  2.0 MB/s")
        self.assertEqual(lib.status({"state": "downloading"}, {"state": "connecting"})[3], -1.0)
        # Checking a big cart is minutes on the Pi: how far it's got.
        tone, text, _, frac = lib.status({"state": "downloading"},
                                         {"state": "verifying", "checked": 1 << 30, "to_check": 4 << 30})
        self.assertEqual((tone, text, frac), ("busy", "Checking the cartridge... 25%", 0.25))
        self.assertEqual(lib.status({"state": "downloading"}, {"state": "verifying"})[1:4:2],
                         ("Checking the cartridge...", 1.0), "a worker that doesn't say")
        self.assertIn("save data is kept", lib.status({"state": "not_installed", "has_save": True})[1])
        self.assertEqual(lib.status({"state": "unplayable", "error": {"kind": "runtime_unsupported"}})[1],
                         lib.UNPLAYABLE["runtime_unsupported"])


class NoSpace(unittest.TestCase):
    def test_says_what_it_needs_and_whats_free(self):
        e = {"kind": "no_space", "retryable": True, "need": 17_400_000_000, "free": 4_100_000_000,
             "detail": "needs 16 GiB more and 256 MiB kept free; 3.8 GiB is free"}
        tone, text, detail, _ = lib.status({"state": "failed", "error": e})
        self.assertEqual(text, "Not enough free space: it needs 17.4 GB, and 4.1 GB is free. "
                               "Delete a game to make room.")
        self.assertIsNone(detail, "the sizes are in the sentence, in the units Storage uses")
        self.assertEqual(lib.status({"state": "not_installed", "error": e})[1], text)

    def test_without_sizes_the_plain_sentence(self):
        # A disk that filled up with no size known (no Content-Length).
        e = {"kind": "no_space", "free": 100, "detail": "the disk filled up"}
        self.assertEqual(lib.status({"state": "failed", "error": e})[1:3],
                         (lib.ERRORS["no_space"], "the disk filled up"))
        self.assertEqual(lib.error_sentence("no_space"), lib.ERRORS["no_space"])
        self.assertEqual(lib.error_sentence({"kind": "no_space", "need": True, "free": 1}),
                         lib.ERRORS["no_space"])


class Actions(unittest.TestCase):
    def labels(self, rec, dl=None):
        return [a[0] for a in lib.actions(rec, dl)]

    def test_by_state(self):
        """One Delete in every state (milestone 015), where Uninstall and
        Remove from library were; Download stays for a game that isn't
        installed."""
        self.assertEqual(self.labels({"state": "installed"}), ["Play", "Delete", "Back"])
        self.assertEqual(self.labels({"state": "installed", "has_save": True}),
                         ["Play", "Delete", "Clear save data", "Back"])
        self.assertEqual(self.labels({"state": "downloading"}), ["Cancel download", "Delete", "Back"])
        self.assertEqual(self.labels({"state": "failed", "error": {"kind": "offline"}}), ["Retry", "Delete", "Back"])
        self.assertEqual(self.labels({"state": "failed", "error": {"kind": "interrupted"}}),
                         ["Resume download", "Delete", "Back"])
        self.assertEqual(self.labels({"state": "not_installed", "save": {"state": "saved"}}),
                         ["Download", "Delete", "Clear save data", "Back"])
        self.assertEqual(self.labels({"state": "unplayable"}), ["Delete", "Back"])
        self.assertEqual(self.labels({"state": "unplayable", "has_cart": True}), ["Delete", "Back"])

    def test_commands(self):
        """Delete is the supervisor's remove: the record and the cart go,
        the save stays (store.py), so adding the game again brings it
        back. It asks first."""
        cmds = dict(lib.actions({"state": "installed", "has_save": True}))
        self.assertEqual(cmds, {"Play": "play", "Delete": "remove", "Clear save data": "clear_save", "Back": "back"})
        self.assertEqual(dict(lib.actions({"state": "failed"}))["Retry"], "download")
        self.assertEqual(sorted(lib.CONFIRM), ["clear_save", "discard_download", "remove"])
        title, body, yes = lib.CONFIRM["remove"]
        self.assertEqual((title.format(name="Alpha"), yes), ("Delete Alpha?", "Delete"))
        self.assertIn("save data is kept", body)

    def test_a_kept_part_can_be_resumed_or_discarded(self):
        """Cancel keeps what a download got (partial, from the store), to
        resume: a big game's is hours of Wi-Fi. Discard download deletes
        it, after a question that says how much."""
        part = {"got": 9_800_000_000, "total": 16_000_000_000}
        self.assertEqual(self.labels({"state": "not_installed", "partial": part}),
                         ["Resume download", "Discard download", "Delete", "Back"])
        self.assertEqual(self.labels({"state": "failed", "error": {"kind": "interrupted"}, "partial": part}),
                         ["Resume download", "Discard download", "Delete", "Back"])
        self.assertEqual(self.labels({"state": "failed", "error": {"kind": "no_space"}, "partial": part}),
                         ["Retry", "Discard download", "Delete", "Back"])
        self.assertEqual(self.labels({"state": "downloading", "partial": part}),
                         ["Cancel download", "Delete", "Back"], "not while it downloads")
        self.assertEqual(self.labels({"state": "not_installed", "partial": {"got": 0, "total": 9}}),
                         ["Download", "Delete", "Back"])
        self.assertEqual(dict(lib.actions({"state": "not_installed", "partial": part}))["Discard download"],
                         "discard_download")
        self.assertEqual(lib.kept_size({"partial": part}), "9.8 GB")
        self.assertIsNone(lib.kept_size({"partial": None}))
        title, body, yes = lib.CONFIRM["discard_download"]
        self.assertEqual((title.format(name="Alpha"), yes), ("Discard the download of Alpha?", "Discard"))
        self.assertEqual(body.replace("{size}", lib.DISCARD_SIZE.format(size="9.8 GB")),
                         "It's 9.8 GB so far. Downloading it again starts from the beginning.")


NET_ENDPOINTS = [{"host": "s.example", "port": 443, "proto": "tcp"}]
NET_POLICY = "sha256:" + "a" * 64


class Network(unittest.TestCase):
    """Consent applies to a particular endpoint set, including port and protocol."""

    def record(self, **kw):
        return {"state": "installed", "endpoints": NET_ENDPOINTS, "network": None,
                "network_policy_hash": NET_POLICY, "network_grant_hash": NET_POLICY, **kw}

    def labels(self, **kw):
        return [a[0] for a in lib.actions(self.record(**kw))]

    def test_buttons_by_answer(self):
        self.assertEqual(self.labels(network=None), ["Play", "Allow network", "Deny network", "Delete", "Back"])
        self.assertEqual(self.labels(network="allow"), ["Play", "Deny network", "Delete", "Back"])
        self.assertEqual(self.labels(network="deny"), ["Play", "Allow network", "Delete", "Back"])

    def test_not_for_every_game(self):
        self.assertNotIn("Allow network", self.labels(endpoints=[]))
        self.assertNotIn("Allow network", self.labels(network_policy_hash=None))
        self.assertNotIn("Allow network", self.labels(state="unplayable"))
        self.assertIn("Allow network", self.labels(network="deny", state="not_installed"))
        self.assertFalse(lib.wants_network({"state": "installed", "domains": ["s.example"], "network": None}))

    def test_asks_first_without_a_matching_answer(self):
        self.assertTrue(lib.asks_first(self.record()))
        self.assertFalse(lib.asks_first(self.record(network="deny")))
        self.assertFalse(lib.asks_first(self.record(network="allow")))
        self.assertTrue(lib.asks_first(self.record(network="allow", network_grant_hash=None)))
        self.assertTrue(lib.asks_first(self.record(network="allow", network_grant_hash="changed")))
        self.assertFalse(lib.asks_first(self.record(endpoints=[])))
        self.assertFalse(lib.asks_first(self.record(state="unplayable")))

    def test_words(self):
        self.assertEqual(lib.network_use_text(self.record()), "Asks the first time you play")
        self.assertEqual(lib.network_use_text(self.record(network="allow")), "Allowed")
        self.assertEqual(lib.network_use_text(self.record(network="deny")), "Not allowed. It plays offline.")
        self.assertEqual(lib.network_use_text(self.record(network=5)), "Asks the first time you play")
        self.assertEqual(lib.endpoint_labels(self.record()), ["s.example:443 (TCP)"])

    def test_malformed_endpoints_cannot_break_display(self):
        for value in (None, "x", 1, [{"host": []}], [{"host": "x", "port": True, "proto": "tcp"}],
                      [{"host": "x", "port": 443, "proto": []}]):
            self.assertEqual(lib.endpoints({"endpoints": value}), [])

    def test_long_host_has_its_own_page_and_every_endpoint_is_kept(self):
        host = ".".join(["a" * 63] * 3 + ["b" * 61])
        endpoints = NET_ENDPOINTS + [{"host": host, "port": 65535, "proto": "udp"}] + NET_ENDPOINTS
        pages = lib.endpoint_pages({"endpoints": endpoints})
        self.assertEqual(len(pages), 3)
        self.assertEqual(pages[1], [f"{host}:65535 (UDP)"])
        self.assertEqual([label for page in pages for label in page],
                         lib.endpoint_labels({"endpoints": endpoints}))


class Facts(unittest.TestCase):
    def test_unknown_until_downloaded(self):
        rec = {"state": "downloading", "url": "https://x.example/g.cmx"}
        for f in (lib.version_text, lib.players_text, lib.network_text, lib.size_text):
            self.assertEqual(f(rec), lib.NOT_KNOWN, f.__name__)
        self.assertEqual(lib.size_text(rec, {"total": 2_500_000}), "2.5 MB")

    def test_manifest_defaults(self):
        rec = {"manifest": {}}
        self.assertEqual(lib.version_text(rec), lib.NOT_PROVIDED)
        self.assertEqual(lib.players_text(rec), "1 player")
        self.assertEqual(lib.network_text(rec), "None. It plays offline.")

    def test_players(self):
        for p, want in [(1, "1 player"), (2, "Up to 2 players"), (4, "Up to 4 players"),
                        (0, lib.NOT_PROVIDED), (5, lib.NOT_PROVIDED), (1.5, lib.NOT_PROVIDED),
                        (True, lib.NOT_PROVIDED), ("2", lib.NOT_PROVIDED), (None, "1 player")]:
            self.assertEqual(lib.players_text({"manifest": {"players": p}}), want, p)
        self.assertEqual(lib.players_text({"players": 3, "manifest": {"players": 1}}), "Up to 3 players")

    def test_network(self):
        self.assertEqual(lib.network_text({"endpoints": NET_ENDPOINTS}), "s.example:443 (TCP)")
        self.assertEqual(lib.network_text({"manifest": {"net": {"endpoints": NET_ENDPOINTS}}}),
                         "s.example:443 (TCP)")
        self.assertEqual(lib.network_text({"manifest": {"net": {"domains": ["m.example"]}}}),
                         "None. It plays offline.")

    def test_save_text(self):
        self.assertEqual(lib.save_text({}), "No save data")
        self.assertEqual(lib.save_text({"has_save": True}), "Save data")
        self.assertEqual(lib.save_text({"save": {"state": "saved", "mtime": NOW - 30}}, NOW),
                         "Save data, last written just now")
        self.assertEqual(lib.save_text({"save": {"state": "saved", "mtime": NOW - 300}}, NOW),
                         "Save data, last written 5 minutes ago")
        self.assertEqual(lib.save_text({"has_save": True, "save_mtime": NOW - 7200}, NOW),
                         "Save data, last written 2 hours ago")
        self.assertEqual(lib.save_text({"save": {"state": "cleared"}}), "Cleared")
        self.assertEqual(lib.save_text({"save_cleared": True}), "Cleared")
        self.assertEqual(lib.save_text({"save": {"state": "none"}, "has_save": True}), "No save data")

    def test_save_fact(self):
        """Game info's: left out when there's no save."""
        self.assertIsNone(lib.save_fact({}))
        self.assertIsNone(lib.save_fact({"save": {"state": "none"}, "has_save": True}))
        self.assertEqual(lib.save_fact({"has_save": True}), "On this console")
        self.assertEqual(lib.save_fact({"save": {"state": "saved", "last_saved": NOW - 300}}, NOW),
                         "Last written 5 minutes ago")
        self.assertEqual(lib.save_fact({"save": {"state": "saved", "mtime": NOW - 30}}, NOW), "Last written just now")
        self.assertEqual(lib.save_fact({"save": {"state": "cleared"}}), "Cleared")

    def test_notes(self):
        stubs = ["glA", "glB", "glC", "glD", "glE", "glF"]
        n = lib.notes({"validation": {"gl_stubbed": stubs}, "url": "http://lan:8000/g.cmx",
                       "notes": ["From the supervisor."]})
        self.assertEqual(n[0], "From the supervisor.")
        self.assertIn("glA, glB, glC, glD and 2 more", n[1])
        self.assertIn("isn't secure", n[2])
        self.assertEqual(lib.notes({"url": "https://x.example/g.cmx"}), [])
        self.assertEqual(len(lib.notes({"url": "https://x.example/g.cmx", "not_secure": True})), 1)

    def test_formatting(self):
        self.assertEqual([lib.fmt_size(n) for n in (0, 999, 37_412, 1_500_000, 2_500_000_000)],
                         ["0 bytes", "999 bytes", "37 KB", "1.5 MB", "2.5 GB"])
        self.assertIsNone(lib.fmt_size(None))
        self.assertEqual(lib.fmt_ago(NOW - 59, NOW), "just now")
        self.assertEqual(lib.fmt_ago(NOW - 60, NOW), "1 minute ago")
        self.assertEqual(lib.fmt_ago(NOW - 3600, NOW), "1 hour ago")
        self.assertEqual(lib.fmt_ago(NOW - 100_000, NOW), "yesterday")
        self.assertEqual(lib.fmt_ago(NOW - 3 * 86400, NOW), "3 days ago")
        self.assertTrue(lib.fmt_ago(NOW - 30 * 86400, NOW).startswith("on "))
        self.assertEqual(lib.to_epoch("1970-01-01T00:01:00Z"), 60.0)
        self.assertIsNone(lib.to_epoch("yesterday"))


def store_record(**kw):
    """A record shaped like the supervisor's library (library/store.py
    new_record, then what a download or a run adds)."""
    rec = {"id": "0123456789abcdef", "url": "https://x.example/blocks.cmx",
           "normalized_url": "https://x.example/blocks.cmx", "state": "not_installed",
           "added": NOW - 60, "name": "blocks", "name_source": "url", "version": None, "players": None,
           "endpoints": [], "notes": [], "gl": None, "stubbed_gl": [], "runtime": None, "creator": None,
           "description": None, "cover": None, "size": None, "sha256": None, "final_url": None,
           "installed_at": None, "validation": None, "error": None, "unplayable": None,
           "partial": None, "last_played": None, "save": {"state": "none", "last_saved": None},
           "has_save": False, "download": None, "network": None}
    rec.update(kw)
    return rec


def installed(**kw):
    meta = {"name": "Blocks", "version": "2.0", "players": 2, "endpoints": [{"host": "scores.example", "port": 443, "proto": "tcp"}],
            "notes": [], "stubbed_gl": []}
    fields = dict(state="installed", size=5_000_000, installed_at=NOW - 30,
                  final_url="https://cdn.x.example/blocks.cmx", validation={"ok": True, "meta": meta},
                  **{k: v for k, v in meta.items() if k != "notes"})
    return store_record(**{**fields, **kw})


class StoreRecords(unittest.TestCase):
    """The supervisor's library writes its records differently from the
    fake: flattened manifest fields that are None until a download, the
    validator's reasons, unplayable kept apart from error."""

    def test_nothing_is_known_before_the_first_download(self):
        rec = store_record(state="failed", error={"kind": "not_found", "retryable": False,
                                                  "detail": "HTTP 404"})
        self.assertFalse(lib.known(rec))
        for f in (lib.version_text, lib.players_text, lib.network_text):
            self.assertEqual(f(rec), lib.NOT_KNOWN, f.__name__)

    def test_facts_after_install(self):
        rec = installed()
        self.assertTrue(lib.known(rec))
        self.assertEqual(lib.version_text(rec), "2.0")
        self.assertEqual(lib.players_text(rec), "Up to 2 players")
        self.assertEqual(lib.network_text(rec), "scores.example:443 (TCP)")
        # The store's None means the manifest's players wasn't 1 to 4.
        self.assertEqual(lib.players_text(installed(players=None)), lib.NOT_PROVIDED)
        self.assertEqual(lib.version_text(installed(version=None)), lib.NOT_PROVIDED)

    def test_save_times(self):
        rec = installed(save={"state": "saved", "last_saved": NOW - 300, "bytes": 8}, has_save=True)
        self.assertEqual(lib.save_text(rec, NOW), "Save data, last written 5 minutes ago")
        summary = {"id": "g", "has_save": True, "last_saved": NOW - 7200}
        self.assertEqual(lib.save_text(summary, NOW), "Save data, last written 2 hours ago")
        self.assertEqual(lib.save_text(installed(save={"state": "cleared", "last_saved": None})), "Cleared")

    def test_unplayable_says_why(self):
        # Refused at validation: the store keeps the reason in unplayable,
        # and the download's error says only invalid_cart.
        why = "the program bin/game is statically linked; a cart's program is dynamically linked, so the " \
              "console can see its frames"
        rec = store_record(state="unplayable", unplayable={"reason": "static_binary", "detail": why,
                                                           "source": "validation"},
                           error={"kind": "invalid_cart", "reason": "static_binary", "detail": why})
        tone, text, detail, _ = lib.status(rec)
        self.assertEqual((tone, text, detail), ("bad", lib.UNPLAYABLE["static_binary"], why))
        self.assertEqual([a[0] for a in lib.actions(rec)], ["Delete", "Back"])
        # Refused as it ran: the cart is still there, and Delete takes it.
        rec = installed(state="unplayable", unplayable={"reason": "missing_library", "detail": "libfoo.so.1",
                                                        "source": "runner"})
        self.assertEqual(lib.status(rec)[1], lib.UNPLAYABLE["missing_library"])
        self.assertIn("Delete", [a[0] for a in lib.actions(rec)])
        for reason in ("bad_tree", "zip_ambiguous", "no_present", "manifest_damaged"):
            rec = store_record(state="unplayable", unplayable={"reason": reason, "detail": "x"})
            self.assertNotEqual(lib.status(rec)[1], lib.UNPLAYABLE_DEFAULT, reason)

    def test_one_file_too_big_isnt_a_game_too_big(self):
        # With the caps raised (2026-10-07), a 16 GB game installs; what's
        # usually refused is one asset over 512 MiB, which a 0.6 MB cart of
        # deflated zeros can have. "Bigger than this console allows" was
        # wrong for that.
        detail = "'video.bin' unpacks to 600 MiB; the limit is 512 MiB"
        rec = store_record(state="unplayable", unplayable={"reason": "file_too_large", "detail": detail,
                                                           "source": "validation"},
                           error={"kind": "invalid_cart", "reason": "file_too_large", "detail": detail})
        self.assertEqual(lib.status(rec)[1:3],
                         ("A file in this game is too big for this console to load.", detail))
        self.assertNotEqual(lib.UNPLAYABLE["file_too_large"], lib.UNPLAYABLE["too_large"])
        self.assertEqual(lib.error_sentence(rec["error"]), lib.UNPLAYABLE["file_too_large"])

    def test_a_cart_that_changed_on_disk(self):
        rec = store_record(state="failed", error={"kind": "invalid_cart", "retryable": False,
                                                  "reason": "cart_changed", "detail": "download it again"})
        self.assertEqual(lib.status(rec)[1], lib.UNPLAYABLE["cart_changed"])
        self.assertEqual(lib.actions(rec)[0], ("Retry", "download"))

    def test_added_while_offline(self):
        # The store files it under not_installed, with the error.
        rec = store_record(error={"kind": "offline", "retryable": True, "detail": "no route"})
        tone, text, detail, _ = lib.status(rec)
        self.assertEqual((tone, text, detail), ("bad", lib.ERRORS["offline"], "no route"))
        self.assertEqual(lib.actions(rec)[0], ("Retry", "download"))
        self.assertEqual(lib.row_status(rec), ("Not installed", "dim"))

    def test_a_cancelled_download_resumes(self):
        rec = store_record(partial={"got": 1_000_000, "total": 5_000_000})
        self.assertEqual(lib.actions(rec)[0], ("Resume download", "download"))
        self.assertEqual(lib.actions(store_record())[0], ("Download", "download"))

    def test_gl_note_once_in_the_launchers_words(self):
        note = "uses 2 GL function(s) this console only stubs (glReadPixels, glFoo); it may not draw correctly"
        rec = installed(stubbed_gl=["glReadPixels", "glFoo"],
                        notes=[note, "players is 7 in the manifest; the console treats it as 1"])
        n = lib.notes(rec)
        self.assertEqual(n[0], "Players is 7 in the manifest; the console treats it as 1.")
        self.assertIn("only stubs here (glReadPixels, glFoo)", n[1])
        self.assertEqual(len(n), 2)

    def test_redirected_to_plain_http(self):
        self.assertEqual(lib.notes(installed()), [])
        n = lib.notes(installed(final_url="http://cdn.x.example/blocks.cmx"))
        self.assertEqual(n, ["It was downloaded over plain http, which isn't secure."])
        n = lib.notes(installed(url="http://x.example/blocks.cmx"))
        self.assertEqual(n, ["Its address is plain http, which isn't secure."])

    def test_add_refusals(self):
        self.assertEqual(lib.add_error({"ok": False, "error": "bad_url", "reason": "bad_scheme",
                                        "detail": "ftp: addresses aren't supported"}),
                         lib.ADD_ERRORS["bad_scheme"])
        self.assertEqual(lib.add_error({"ok": False, "error": "unsupported_scheme"}),
                         lib.ADD_ERRORS["unsupported_scheme"])
        self.assertEqual(lib.add_error({"ok": False, "error": "bad_url", "reason": "new_rule"}), lib.ADD_DEFAULT)

    def test_command_refusals(self):
        names = {"b": "Starfield"}.get
        self.assertEqual(lib.command_error({"error": "busy", "busy": "b"}, names),
                         "Starfield is downloading. Wait for it to finish, or cancel it first.")
        self.assertEqual(lib.command_error({"error": "running", "detail": "quit the game first"}),
                         "Close the game first.")
        self.assertEqual(lib.command_error({"error": "odd", "detail": "the disk said no"}), "The disk said no.")
        self.assertEqual(lib.command_error({"error": "odd"}), lib.COMMAND_DEFAULT)

    def test_malformed_values_dont_raise(self):
        rec = {"id": "g", "url": "http://[::1/broken.cmx"}
        self.assertEqual(lib.display_name(rec), "Untitled game")
        self.assertEqual(lib.notes(rec), [])
        dl = {"state": "downloading", "got": 7_000, "total": 5_000}
        self.assertEqual(lib.row_status({"state": "downloading"}, dl), ("Downloading 100%", "busy"))
        self.assertEqual(lib.fmt_ago(-1e300, NOW), "a long time ago")


if __name__ == "__main__":
    unittest.main()
