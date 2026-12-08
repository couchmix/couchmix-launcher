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
    def test_name_from_record_then_url(self):
        self.assertEqual(lib.display_name({"name": " Probe "}), "Probe")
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
        ]
        self.assertEqual([g["id"] for g in lib.sort_games(games)], ["c", "a", "b", "d", "e"])


class States(unittest.TestCase):
    def test_row_labels(self):
        cases = [
            (None, "Downloading"),
            ({"state": "connecting"}, "Connecting..."),
            ({"state": "downloading", "got": 42, "total": 100}, "Downloading 42%"),
            ({"state": "downloading", "got": 5}, "Downloading"),
            ({"state": "verifying"}, "Checking..."),
            ({"state": "verifying", "checked": 3 << 30, "to_check": 8 << 30}, "Checking 37%"),
            ({"state": "verifying", "checked": 5, "to_check": 0}, "Checking..."),
        ]
        for dl, want in cases:
            self.assertEqual(lib.row_status(dl), want, dl)

    def test_a_newer_event_wins_until_the_record_catches_up(self):
        for rec, dl, want in [({"state": "failed"}, {"state": "connecting"}, "downloading"),
                              ({"state": "downloading"}, {"state": "installed"}, "installed"),
                              ({"state": "downloading"}, {"state": "cancelled"}, "not_installed"),
                              ({"state": "downloading"}, {"state": "interrupted"}, "failed"),
                              ({}, None, "not_installed")]:
            self.assertEqual(lib.state_of(rec, dl), want, (rec, dl))

    def test_old_event_doesnt_override_a_settled_record(self):
        self.assertEqual(lib.state_of({"state": "installed"}, {"state": "failed"}), "installed")

    def test_error_from_event_or_record(self):
        dl = {"state": "failed", "error": {"kind": "offline", "retryable": True}}
        self.assertEqual(lib.error_of({"state": "downloading"}, dl)["kind"], "offline")
        self.assertEqual(lib.error_of({"state": "failed", "error": {"kind": "no_space"}})["kind"], "no_space")
        self.assertEqual(lib.error_of({"state": "downloading"}, {"state": "interrupted"})["kind"], "interrupted")
        self.assertIsNone(lib.error_of({"state": "installed"}))

    def test_a_sentence_for_every_error_kind(self):
        kinds = ["offline", "host_not_found", "publisher_unavailable", "not_found", "access_denied",
                 "secure_connection_failed", "too_many_redirects", "not_a_cart", "too_large",
                 "no_space", "interrupted", "invalid_cart", "invalid_catalog", "addon_needs_game",
                 "addon_ambiguous", "addon_id_taken", "addon_wrong_game", "identity_changed"]
        self.assertEqual(sorted(lib.ERRORS), sorted(kinds))
        self.assertEqual(lib.error_sentence("not_a_cart"), "This address is a web page, not a cartridge.")
        self.assertEqual(lib.error_sentence("something_new"), lib.ERROR_DEFAULT)
        for s in lib.ERRORS.values():
            self.assertTrue(s.endswith("."), s)

    def test_a_sentence_for_every_refusal(self):
        # The library's and the supervisor's reasons, each its own plain
        # sentence but the zip's.
        own = ["format_unsupported", "runtime_unsupported", "bad_exec", "bad_env", "bad_elf", "static_binary",
               "bad_tree", "save_too_large", "missing_library", "jail_failed", "bad_id", "bad_addon"]
        zips = ["not_a_zip", "zip_damaged", "zip_ambiguous", "zip_unsupported", "too_large", "file_too_large",
                "manifest_damaged"]
        for kind in own + zips:
            text = lib.unplayable_sentence(kind)
            self.assertNotEqual(text, lib.UNPLAYABLE_DEFAULT, kind)
            self.assertTrue(text.endswith(".") and len(text) < 80, text)
        self.assertEqual(len({lib.UNPLAYABLE[k] for k in own}), len(own), "each reason says its own thing")
        self.assertEqual(lib.unplayable_sentence("something_new"), lib.UNPLAYABLE_DEFAULT)

    def test_status_lines(self):
        self.assertEqual(lib.status({"state": "installed"})[:2], ("ok", "Ready to play."))
        tone, text, detail, frac = lib.status({"state": "failed", "error": {"kind": "not_found", "detail": "HTTP 404"}})
        self.assertEqual((tone, text, detail, frac), ("bad", lib.ERRORS["not_found"], "HTTP 404", None))
        tone, text, detail, frac = lib.status({"state": "downloading"},
                                             {"state": "downloading", "got": 1_500_000, "total": 6_000_000,
                                              "rate": 2_000_000})
        self.assertEqual((tone, frac), ("busy", 0.25))
        self.assertEqual(text, "Downloading 1.5 MB of 6.0 MB")
        self.assertEqual(detail, "2.0 MB/s  ·  About 3 sec left")
        self.assertEqual(lib.transfer_detail({"rate": 0, "total": 100}), "0 bytes/s  ·  Waiting for data")
        self.assertEqual(lib.transfer_detail({"rate": 2_000_000}), "2.0 MB/s")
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
        """One Delete in every state; Download stays for a game that isn't
        installed."""
        self.assertEqual(self.labels({"state": "installed"}), ["Play", "Check for updates", "Delete"])
        self.assertEqual(self.labels({"state": "installed", "has_save": True}),
                         ["Play", "Check for updates", "Delete", "Clear save data"])
        self.assertEqual(self.labels({"state": "downloading"}), ["Pause download", "Delete"])
        self.assertEqual(self.labels({"state": "failed", "error": {"kind": "offline"}}), ["Retry", "Delete"])
        self.assertEqual(self.labels({"state": "failed", "error": {"kind": "interrupted"}}),
                         ["Resume download", "Delete"])
        self.assertEqual(self.labels({"state": "not_installed", "save": {"state": "saved"}}),
                         ["Download", "Delete", "Clear save data"])
        self.assertEqual(self.labels({"state": "unplayable"}), ["Delete"])
        self.assertEqual(self.labels({"state": "unplayable", "has_cart": True}), ["Delete"])

    def test_commands(self):
        """Delete is the supervisor's remove: the record and the cart go,
        the save stays (store.py), so adding the game again brings it
        back. It asks first."""
        cmds = dict(lib.actions({"state": "installed", "has_save": True}))
        self.assertEqual(cmds, {"Play": "play", "Check for updates": "check_update",
                                "Delete": "remove", "Clear save data": "clear_save"})
        self.assertEqual(dict(lib.actions({"state": "failed"}))["Retry"], "download")
        self.assertEqual(sorted(lib.CONFIRM), ["clear_data", "clear_save", "discard_download", "remove", "unfollow_catalog"])
        title, body, yes = lib.CONFIRM["remove"]
        self.assertEqual((title.format(name="Alpha"), yes), ("Delete Alpha?", "Delete"))
        self.assertIn("save data is kept", body)

    def test_a_kept_part_can_be_resumed_or_discarded(self):
        """Cancel keeps what a download got (partial, from the store), to
        resume: a big game's is hours of Wi-Fi. Discard download deletes
        it, after a question that says how much."""
        part = {"got": 9_800_000_000, "total": 16_000_000_000}
        self.assertEqual(self.labels({"state": "not_installed", "partial": part}),
                         ["Resume download", "Discard download", "Delete"])
        self.assertEqual(self.labels({"state": "failed", "error": {"kind": "interrupted"}, "partial": part}),
                         ["Resume download", "Discard download", "Delete"])
        self.assertEqual(self.labels({"state": "failed", "error": {"kind": "no_space"}, "partial": part}),
                         ["Retry", "Discard download", "Delete"])
        self.assertEqual(self.labels({"state": "downloading", "partial": part}),
                         ["Pause download", "Delete"], "not while it downloads")
        self.assertEqual(self.labels({"state": "not_installed", "partial": {"got": 0, "total": 9}}),
                         ["Download", "Delete"])
        self.assertEqual(dict(lib.actions({"state": "not_installed", "partial": part}))["Discard download"],
                         "discard_download")
        self.assertEqual(lib.kept_size({"partial": part}), "9.8 GB")
        self.assertIsNone(lib.kept_size({"partial": None}))
        title, body, yes = lib.CONFIRM["discard_download"]
        self.assertEqual((title.format(name="Alpha"), yes), ("Discard the download of Alpha?", "Discard"))
        self.assertEqual(body.replace("{size}", lib.DISCARD_SIZE.format(size="9.8 GB")),
                         "It's 9.8 GB so far. Downloading it again starts from the beginning.")


class Facts(unittest.TestCase):
    def test_unknown_until_downloaded(self):
        rec = {"state": "downloading", "url": "https://x.example/g.cmx"}
        for f in (lib.version_text, lib.players_text, lib.size_text):
            self.assertEqual(f(rec), lib.NOT_KNOWN, f.__name__)
        self.assertEqual(lib.size_text(rec, {"total": 2_500_000}), "2.5 MB")

    def test_players(self):
        for p, want in [(1, "1 player"), (2, "Up to 2 players"), (4, "Up to 4 players"),
                        (0, lib.NOT_PROVIDED), (5, lib.NOT_PROVIDED), (1.5, lib.NOT_PROVIDED),
                        (True, lib.NOT_PROVIDED), ("2", lib.NOT_PROVIDED), (None, lib.NOT_PROVIDED)]:
            self.assertEqual(lib.players_text({"validation": {}, "players": p}), want, p)

    def test_save_fact(self):
        """Game info's: left out when there's no save."""
        self.assertIsNone(lib.save_fact({}))
        self.assertIsNone(lib.save_fact({"save": {"state": "none"}, "has_save": True}))
        self.assertEqual(lib.save_fact({"has_save": True}), "On this console")
        self.assertEqual(lib.save_fact({"save": {"state": "saved", "last_saved": NOW - 300}}, NOW),
                         "Last written 5 minutes ago")
        self.assertEqual(lib.save_fact({"save": {"state": "saved", "last_saved": NOW - 30}}, NOW),
                         "Last written just now")
        self.assertEqual(lib.save_fact({"save": {"state": "cleared"}}), "Cleared")
        # A summary's keys, outside "save".
        self.assertEqual(lib.save_fact({"has_save": True, "last_saved": NOW - 7200}, NOW),
                         "Last written 2 hours ago")

    def test_notes(self):
        n = lib.notes({"url": "http://lan:8000/g.cmx", "notes": ["From the supervisor."]})
        self.assertEqual(n[0], "From the supervisor.")
        self.assertIn("isn't secure", n[1])
        self.assertEqual(len(n), 2)
        self.assertEqual(lib.notes({"url": "https://x.example/g.cmx"}), [])
        self.assertEqual(len(lib.notes({"url": "https://x.example/g.cmx", "insecure": True})), 1)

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
        self.assertEqual(lib.to_epoch(60), 60.0)
        self.assertIsNone(lib.to_epoch("yesterday"))


def store_record(**kw):
    """A record shaped like the supervisor's library (library/store.py
    new_record, then what a download or a run adds)."""
    rec = {"id": "0123456789abcdef", "url": "https://x.example/blocks.cmx",
           "normalized_url": "https://x.example/blocks.cmx", "state": "not_installed",
           "added": NOW - 60, "name": "blocks", "name_source": "url", "version": None, "players": None,
           "notes": [], "creator": None,
           "description": None, "cover": None, "size": None, "sha256": None, "final_url": None,
           "installed_at": None, "validation": None, "error": None, "unplayable": None,
           "partial": None, "last_played": None, "save": {"state": "none", "last_saved": None},
           "has_save": False, "download": None}
    rec.update(kw)
    return rec


def installed(**kw):
    meta = {"name": "Blocks", "version": "2.0", "players": 2, "notes": []}
    fields = dict(state="installed", size=5_000_000, installed_at=NOW - 30,
                  final_url="https://cdn.x.example/blocks.cmx", validation={"ok": True, "meta": meta},
                  **{k: v for k, v in meta.items() if k != "notes"})
    return store_record(**{**fields, **kw})


class StoreRecords(unittest.TestCase):
    """The supervisor's library records: flattened manifest fields that are
    None until a download, the validator's reasons, unplayable kept apart
    from error."""

    def test_nothing_is_known_before_the_first_download(self):
        rec = store_record(state="failed", error={"kind": "not_found", "retryable": False,
                                                  "detail": "HTTP 404"})
        self.assertFalse(lib.known(rec))
        for f in (lib.version_text, lib.players_text):
            self.assertEqual(f(rec), lib.NOT_KNOWN, f.__name__)

    def test_facts_after_install(self):
        rec = installed()
        self.assertTrue(lib.known(rec))
        self.assertEqual(lib.version_text(rec), "2.0")
        self.assertEqual(lib.players_text(rec), "Up to 2 players")
        # The store's None means the manifest's players wasn't 1 to 4.
        self.assertEqual(lib.players_text(installed(players=None)), lib.NOT_PROVIDED)
        self.assertEqual(lib.version_text(installed(version=None)), lib.NOT_PROVIDED)

    def test_save_times(self):
        rec = installed(save={"state": "saved", "last_saved": NOW - 300, "bytes": 8}, has_save=True)
        self.assertEqual(lib.save_fact(rec, NOW), "Last written 5 minutes ago")
        summary = {"id": "g", "has_save": True, "last_saved": NOW - 7200}
        self.assertEqual(lib.save_fact(summary, NOW), "Last written 2 hours ago")
        self.assertEqual(lib.save_fact(installed(save={"state": "cleared", "last_saved": None})), "Cleared")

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
        self.assertEqual([a[0] for a in lib.actions(rec)], ["Delete"])
        # Refused as it ran: the cart is still there, and Delete takes it.
        rec = installed(state="unplayable", unplayable={"reason": "missing_library", "detail": "libfoo.so.1",
                                                        "source": "runner"})
        self.assertEqual(lib.status(rec)[1], lib.UNPLAYABLE["missing_library"])
        self.assertIn("Delete", [a[0] for a in lib.actions(rec)])
        for reason in ("bad_tree", "zip_ambiguous", "manifest_damaged"):
            rec = store_record(state="unplayable", unplayable={"reason": reason, "detail": "x"})
            self.assertNotEqual(lib.status(rec)[1], lib.UNPLAYABLE_DEFAULT, reason)

    def test_hardware_warning_allows_play_and_download(self):
        warning = "Made for faster consoles — may run slowly on this one."
        for state, action in (("installed", "Play"), ("not_installed", "Download")):
            rec = store_record(state=state, hardware_compat={"status": "warn", "warnings": [warning]})
            self.assertIn(warning, lib.notes(rec))
            self.assertEqual(lib.actions(rec)[0][0], action)
        detail = "Needs 4 GiB of memory."
        rec = store_record(state="unplayable", unplayable={"reason": "hardware_memory", "detail": detail})
        self.assertEqual(lib.status(rec)[1:3], (lib.UNPLAYABLE["hardware_memory"], detail))

    def test_one_file_too_big_isnt_a_game_too_big(self):
        # A 16 GB game installs; what's usually refused is one asset over
        # 512 MiB, which a 0.6 MB cart of deflated zeros can have. "Bigger
        # than this console allows" would be wrong for that.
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

    def test_a_cancelled_download_resumes(self):
        rec = store_record(partial={"got": 1_000_000, "total": 5_000_000})
        self.assertEqual(lib.actions(rec)[0], ("Resume download", "download"))
        self.assertEqual(lib.actions(store_record())[0], ("Download", "download"))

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
        self.assertEqual(lib.add_error({"ok": False, "error": "bad_host"}),
                         lib.ADD_ERRORS["bad_host"])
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
        self.assertEqual(lib.row_status(dl), "Downloading 100%")
        self.assertEqual(lib.fmt_ago(-1e300, NOW), "a long time ago")

    def test_url_stem_and_updatable_sources(self):
        self.assertEqual(lib.url_stem("https://example.com/blocks/game.cmx.json"), "game")
        self.assertEqual(lib.url_stem("https://example.com/blocks/BLOCKS.CMX"), "BLOCKS")
        self.assertTrue(lib.is_updatable({"state": "installed"}))
        self.assertTrue(lib.is_updatable({"state": "installed", "url": "https://example.com/game.cmx.json"}))
        self.assertFalse(lib.is_updatable({"state": "installed", "url": "ftp://example.com/game.cmx"}))
        self.assertFalse(lib.is_updatable({"state": "installed", "normalized_url": "local:com.example.blocks"}))
        self.assertTrue(lib.is_local({"normalized_url": "local:com.example.blocks"}))
        self.assertFalse(lib.is_local({"normalized_url": "https://example.com/blocks.cmx"}))

    def test_local_uploaded_game_hides_http_actions(self):
        local_inst = {"id": "g1", "name": "Blocks", "state": "installed",
                      "normalized_url": "local:com.example.blocks", "url": "local:com.example.blocks"}
        self.assertEqual([a[0] for a in lib.actions(local_inst)], ["Play", "Delete"])

        local_failed = {**local_inst, "state": "failed",
                        "error": {"kind": "interrupted", "retryable": False, "detail": "upload stopped"}}
        self.assertEqual([a[0] for a in lib.actions(local_failed)], ["Delete"])

        local_missing = {**local_inst, "state": "not_installed"}
        self.assertEqual([a[0] for a in lib.actions(local_missing)], ["Delete"])
        self.assertIn("Upload its .cmx file", lib.status(local_missing)[1])

        local_addon = {**local_inst, "kind": "addon", "parent": "p1", "parent_name": "Base"}
        self.assertEqual([a[0] for a in lib.actions(local_addon)], ["Delete"])
        self.assertIn("upload it again", lib.remove_words(local_addon)[1])

    def test_update_states_status_progress_and_actions(self):
        rec = {"state": "installed", "url": "https://example.com/game.json"}
        # Checking
        checking = {**rec, "update": {"state": "checking"}}
        self.assertEqual(lib.status(checking), ("busy", "Checking for updates...", None, -1.0))
        self.assertEqual([a[0] for a in lib.actions(checking)],
                         ["Play", "Checking for updates...", "Delete"])

        # Available (with version + size, and without)
        avail = {**rec, "update": {"state": "available", "version": "1.2.0", "size": 5_000_000}}
        self.assertEqual(lib.status(avail), ("accent", "Update available (1.2.0).", "5.0 MB", None))
        self.assertEqual([a[0] for a in lib.actions(avail)], ["Play", "Update", "Delete"])
        avail_min = {**rec, "update": {"state": "available"}}
        self.assertEqual(lib.status(avail_min), ("accent", "Update available.", None, None))

        # Active updating
        dl_conn = {"state": "connecting", "updating": True}
        self.assertEqual(lib.progress(dl_conn), (None, "Connecting..."))
        self.assertEqual(lib.row_status(dl_conn), "Connecting...")
        dl_prog = {"state": "downloading", "got": 2_000_000, "total": 4_000_000, "rate": 1_000_000, "updating": True}
        self.assertEqual(lib.progress(dl_prog), (0.5, "Updating 2.0 MB of 4.0 MB"))
        self.assertEqual(lib.row_status(dl_prog), "Updating 50%")
        self.assertEqual([a[0] for a in lib.actions(rec, dl_prog)], ["Pause update", "Delete"])
        dl_ver = {"state": "verifying", "checked": 100, "to_check": 400, "updating": True}
        self.assertEqual(lib.progress(dl_ver), (0.25, "Checking the update... 25%"))
        self.assertEqual(lib.row_status(dl_ver), "Checking 25%")

        # Paused update with partial
        paused = {**rec, "update": {"state": "paused", "partial": {"got": 2_000_000, "total": 8_000_000}}}
        self.assertEqual(lib.status(paused), ("dim", "Update paused.", "2.0 MB of 8.0 MB saved", None))
        self.assertEqual(lib.kept_size(paused), "2.0 MB")
        self.assertEqual([a[0] for a in lib.actions(paused)],
                         ["Play", "Resume update", "Discard update", "Delete"])

        # Up to date & unknown (unknown still offers Update so user can pull directly)
        self.assertEqual(lib.status({**rec, "update": {"state": "up_to_date"}}),
                         ("ok", "Ready to play. Up to date.", None, None))
        unk = {**rec, "update": {"state": "unknown"}}
        self.assertEqual(lib.status(unk),
                         ("ok", "Ready to play.", "This server doesn't report updates.", None))
        self.assertEqual([a[0] for a in lib.actions(unk)], ["Play", "Update", "Delete"])

        # Failed update (check vs download phase — Play stays first!)
        chk_fail = {**rec, "update": {"state": "failed", "phase": "check",
                                      "error": {"kind": "not_found", "detail": "HTTP 404"}}}
        self.assertEqual(lib.status(chk_fail), ("bad", f"Update failed: {lib.ERRORS['not_found']}", "HTTP 404", None))
        self.assertEqual([a[0] for a in lib.actions(chk_fail)],
                         ["Play", "Check for updates", "Delete"])

        dl_fail = {**rec, "update": {"state": "failed", "phase": "download",
                                     "error": {"kind": "invalid_cart", "reason": "rollback", "detail": "older"}}}
        self.assertEqual(lib.status(dl_fail), ("bad", f"Update failed: {lib.UNPLAYABLE['rollback']}", "older", None))
        self.assertEqual([a[0] for a in lib.actions(dl_fail)],
                         ["Play", "Retry update", "Delete"])

    def test_update_error_messages(self):
        for reason in ("manifest_damaged", "hash_mismatch", "rollback"):
            self.assertIn(reason, lib.UNPLAYABLE)
            rec = store_record(state="failed", error={"kind": "invalid_cart", "reason": reason, "detail": "x"})
            self.assertEqual(lib.error_sentence(rec["error"]), lib.UNPLAYABLE[reason])
        for err in ("not_installed",):
            self.assertIn(err, lib.COMMAND_ERRORS)
            self.assertTrue(lib.command_error({"error": err}))



def addon(state="installed", **kw):
    """An add-on's full record, attached to Blocks (b1)."""
    return {"id": "w1", "name": "Winter Levels", "state": state, "kind": "addon", "parent": "b1",
            "parent_name": "Blocks", "version": "1.0.0", "size": 48_211_968, "url": "https://x.example/w.cmx.json",
            **kw}


class Addons(unittest.TestCase):
    """An add-on is played from inside its game: no Play, no save data;
    the rest as a game's."""

    def labels(self, rec, dl=None):
        return [a[0] for a in lib.actions(rec, dl)]

    def test_what_makes_one(self):
        self.assertTrue(lib.is_addon(addon()))
        self.assertTrue(lib.is_addon({"id": "w1", "parent": "b1"}), "added to a game, before its manifest was read")
        self.assertTrue(lib.is_addon({"id": "w1", "kind": "addon", "parent": None}), "one that couldn't attach")
        for rec in ({"id": "b1"}, {"id": "b1", "kind": "game"}, {"id": "b1", "kind": None, "parent": None}, None):
            self.assertFalse(lib.is_addon(rec), rec)

    def test_no_play_and_no_save_data(self):
        self.assertEqual(self.labels(addon(has_save=True, save={"state": "saved"})), ["Check for updates", "Delete"])
        self.assertEqual(self.labels(addon(update={"state": "available", "version": "1.1.0"})), ["Update", "Delete"])
        part = {"state": "paused", "partial": {"got": 5, "total": 10}}
        self.assertEqual(self.labels(addon(update=part)), ["Resume update", "Discard update", "Delete"])
        self.assertEqual(self.labels(addon(state="not_installed")), ["Download", "Delete"])
        self.assertEqual(self.labels(addon(state="failed", error={"kind": "addon_needs_game"})), ["Retry", "Delete"])
        self.assertEqual(self.labels(addon(state="downloading"), {"state": "downloading", "got": 1, "total": 9}),
                         ["Pause download", "Delete"])
        self.assertEqual(self.labels(addon(state="unplayable")), ["Delete"])
        # A game keeps them.
        self.assertEqual(self.labels({"id": "b1", "state": "installed", "has_save": True}),
                         ["Play", "Check for updates", "Delete", "Clear save data"])

    def test_status_says_installed_not_ready_to_play(self):
        self.assertEqual(lib.status(addon())[:2], ("ok", "Installed."))
        self.assertEqual(lib.status(addon(update={"state": "up_to_date"}))[1], "Installed. Up to date.")
        self.assertEqual(lib.status(addon(update={"state": "unknown"}))[1], "Installed.")
        self.assertEqual(lib.status(addon(state="not_installed"))[1],
                         "Not installed. Download it to add it to its game.")
        self.assertEqual(lib.status({"id": "b1", "state": "installed"})[1], "Ready to play.")

    def test_the_line_under_its_name(self):
        self.assertEqual(lib.addon_title(addon()), "Add-on for Blocks")
        self.assertEqual(lib.addon_title(addon(parent=None, parent_name=None)), "Add-on")
        self.assertEqual(lib.addon_title(addon(parent_name="  ")), "Add-on")

    def test_its_row_in_its_games_list(self):
        self.assertEqual(lib.addon_row(addon()), ("Winter Levels", "1.0.0  ·  48.2 MB  ·  Installed"))
        self.assertEqual(lib.addon_row(addon(update={"state": "available"}))[1],
                         "1.0.0  ·  48.2 MB  ·  Update available")
        self.assertEqual(lib.addon_row(addon(state="downloading", version=None, size=None),
                                       {"state": "downloading", "got": 25, "total": 100}),
                         ("Winter Levels", "Downloading 25%"))
        self.assertEqual(lib.addon_row(addon(state="failed", version=True))[1], "48.2 MB  ·  Download failed")
        self.assertEqual(lib.addon_row(addon(state="unplayable"))[1], "1.0.0  ·  48.2 MB  ·  Can't be used")
        self.assertEqual(lib.addon_row({"id": "w2", "state": "not_installed", "partial": {"got": 3}}),
                         ("Untitled game", "Paused"))

    def test_a_games_list_of_them(self):
        a = [{"id": "w1", "name": "W"}, {"name": "no id"}, "junk", {"id": ""}]
        self.assertEqual(lib.addons_of({"addons": a}), [{"id": "w1", "name": "W"}])
        self.assertEqual(lib.addons_of({"addons": None}), [])
        self.assertEqual(lib.addons_of(None), [])

    def test_delete_says_what_goes(self):
        title, body, yes = lib.remove_words(addon())
        self.assertEqual((title, body, yes), ("Delete the add-on Winter Levels?",
                                              "It's taken out of Blocks. You can add it again from its link.",
                                              "Delete"))
        self.assertEqual(lib.remove_words(addon(parent_name=None), "Blocks")[1],
                         "It's taken out of Blocks. You can add it again from its link.")
        self.assertEqual(lib.remove_words(addon(parent=None, parent_name=None))[1],
                         "You can add it again from its link.")
        plain = lib.CONFIRM["remove"][1]
        game = {"id": "b1", "name": "Blocks"}
        self.assertEqual(lib.remove_words(game), ("Delete Blocks?", plain, "Delete"))
        self.assertIn("clears downloaded content and sign-ins", lib.remove_words({**game, "has_data": True})[1])
        self.assertEqual(lib.remove_words({**game, "addons": [addon()]})[1],
                         "Its add-on, Winter Levels, is deleted too. " + plain)
        self.assertEqual(lib.remove_words({**game, "addons": [addon(), addon(id="h1")]})[1],
                         "Its 2 add-ons are deleted too. " + plain)

    def test_why_one_didnt_download(self):
        e = {"kind": "addon_needs_game", "retryable": True,
             "detail": "this add-on is for com.example.blocks: install that game first"}
        self.assertEqual(lib.status(addon(state="failed", parent=None, error=e)),
                         ("bad", lib.ERRORS["addon_needs_game"], e["detail"], None))
        self.assertIn("Install the game", lib.ERRORS["addon_needs_game"])
        for kind in ("addon_ambiguous", "addon_id_taken", "addon_wrong_game", "identity_changed"):
            self.assertEqual(lib.error_sentence({"kind": kind}), lib.ERRORS[kind])
        # A cart refused for its id or its add-on details.
        for reason in ("bad_id", "bad_addon"):
            self.assertEqual(lib.error_sentence({"kind": "invalid_cart", "reason": reason}), lib.UNPLAYABLE[reason])
            self.assertEqual(lib.unplayable_sentence({"reason": reason}), lib.UNPLAYABLE[reason])
        # An update that turned into something else.
        upd = {"state": "failed", "phase": "check", "error": {"kind": "identity_changed", "detail": "id changed"}}
        self.assertEqual(lib.status(addon(update=upd))[1:3],
                         (f"Update failed: {lib.ERRORS['identity_changed']}", "id changed"))
        self.assertEqual(lib.status({"id": "b1", "state": "installed", "update": upd})[1],
                         f"Update failed: {lib.ERRORS['identity_changed']}")

    def test_every_download_error_the_worker_has(self):
        """Each kind the fetch worker fails with says its own thing."""
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "console"))
        try:
            from library import fetch
        except ImportError as e:
            self.skipTest(f"the console's fetch worker doesn't import here: {e}")
        self.assertEqual(sorted(fetch.RETRYABLE), sorted(lib.ERRORS))


if __name__ == "__main__":
    unittest.main()
