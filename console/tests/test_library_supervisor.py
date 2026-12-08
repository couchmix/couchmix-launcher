#!/usr/bin/env python3
"""The supervisor's Unix socket, directory-game lifecycle, and runtime limits."""

import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit
import zipfile

from game_fixture import (CONSOLE, MiB, Client, Supervisor, counter_program, fake_pids, fake_runner,
                          fake_starts, fake_wlrctl, fake_wlrctl_calls, jail_works, read_counter,
                          set_fake_mode, stage_game)
from supervisor import couchmix_supervisor


def load_supervisor():
    return couchmix_supervisor


def alive(pid):
    return proc_state(pid) not in (None, "Z", "X")


def proc_state(pid):
    """A process's state letter from /proc (T when it's stopped), or None."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return None


def parent_of(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            return int(f.read().rsplit(")", 1)[1].split()[1])
    except (OSError, IndexError, ValueError):
        return None


class Base(unittest.TestCase):
    runner = None  # the fake bwrap unless a class says otherwise
    extra = ()  # more supervisor arguments
    scope = False  # games in systemd user scopes (needs a user manager)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="sup-")
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        runner = self.runner or fake_runner(self.root)
        self.sup = Supervisor(self.root, runner=runner, extra=self.extra, scope=self.scope, env=self.sup_env())
        self.addCleanup(self.sup.cleanup)
        self.c = self.sup.start()

    def sup_env(self):
        return {}

    def install(self, slug="game", manifest=None, program=None):
        stage_game(self.sup.dirs["dev"], slug, manifest, program)
        registered = self.c.call("dev_register", slug=slug, title=slug.title(), pinned=True)
        self.assertTrue(registered["ok"], registered)
        self.assertEqual(registered["id"], "dev:" + slug)
        return registered["id"]

    def game(self, gid):
        r = self.c.call("game", id=gid)
        self.assertTrue(r["ok"], r)
        return r["game"]

    def failures(self, gid):
        return self.c.call("status")["failures"].get(gid, 0)

    def save_file(self, gid, profile="default"):
        """A file in the game's save directory, as a game would write it."""
        return os.path.join(self.sup.save_path(gid, profile), "save.bin")

    def read(self, path):
        with open(path, "rb") as f:
            return f.read()

    def starts(self):
        """Each invocation of the fake bwrap, in order."""
        return fake_starts(self.root)

    def launch_and_quit(self, gid, run_for=1.0, **kw):
        m = self.c.mark()
        r = self.c.call("launch", game=gid, **kw)
        self.assertTrue(r.get("ok"), r)
        st = self.c.wait_event("state", m, timeout=20, state="running")
        self.assertIsNotNone(st, self.sup.output())
        time.sleep(run_for)
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.c.wait_event("terminated", m, timeout=15)
        self.assertIsNotNone(term, self.sup.output())
        self.assertIsNotNone(self.c.wait_event("state", m, timeout=5, state="idle"))
        return term

    def ended(self, m, timeout=15):
        """The terminated event after m, with the state back at idle."""
        term = self.c.wait_event("terminated", m, timeout)
        self.assertIsNotNone(term, self.sup.output())
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))
        return term


class DevDirectories(Base):
    def test_register_list_lookup_and_restart(self):
        manifest = {"title": "Moon Race", "description": "Two laps", "players": 2, "exec": ["bin/game"]}
        gid = self.install("moon-race", manifest)
        detail = self.game(gid)
        self.assertEqual((detail["id"], detail["source"], detail["title"], detail["players"]),
                         (gid, "dev", "Moon Race", 2))
        self.assertEqual(detail["description"], "Two laps")
        self.assertEqual([g["id"] for g in self.c.call("library")["games"]], [gid])
        self.assertEqual(self.install("moon-race", manifest), gid)
        self.sup.kill(signal.SIGTERM)
        self.c = self.sup.start()
        self.assertEqual([g["id"] for g in self.c.call("library")["games"]], [gid])
        self.assertEqual(self.game(gid)["title"], "Moon Race")

    def test_missing_folder_does_not_register(self):
        reply = self.c.call("dev_register", slug="missing", title="Missing", pinned=True)
        self.assertFalse(reply["ok"], reply)
        self.assertFalse(self.c.call("game", id="dev:missing")["ok"])
        self.assertEqual(self.c.call("library")["games"], [])

    def test_an_unknown_command_leaves_the_connection_usable(self):
        self.assertFalse(self.c.call("unknown_command")["ok"])
        self.assertEqual(self.c.call("status")["state"], "idle")


class GitHubReleases(unittest.TestCase):
    """Drive discovery and publication over the console socket with a local transport."""
    repo = "studio/moon-race"
    gid = "github:" + repo
    api_repo = "https://api.github.com/repos/" + repo

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="sup-github-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        args = couchmix_supervisor.arg_parser().parse_args([
            "--home", tmp.name, "--socket", str(self.root / "game.sock"), "--runtime-dir", tmp.name,
            "--no-scope", "--focus", "none", "--drm", "", "--hardware-profile", '{"graphics":{}}',
        ])
        self.sup = couchmix_supervisor.Supervisor(args)
        self.responses = {self.api_repo: {"full_name": self.repo, "name": "moon-race"}}
        self.requests = []
        self.sup.library.store.client.open = self.open_fixture
        self.addCleanup(self.sup.events.close)
        self.addCleanup(self.sup.library.close)

        def serve():
            try:
                self.sup.serve()
            finally:
                self.sup.library.store.close()

        server = threading.Thread(target=serve)
        server.start()
        self.addCleanup(self.stop_server, server)
        self.c = Client(args.socket)
        self.addCleanup(self.c.close)
        self.assertTrue(self.c.call("status")["ok"])

    def stop_server(self, server):
        self.sup.stopping = True
        self.sup.wake_serve()
        server.join(5)
        self.assertFalse(server.is_alive())
        os.close(self.sup.wake_r)
        os.close(self.sup.wake_w)

    def open_fixture(self, request, timeout):
        url = request.full_url
        self.requests.append(url)
        self.assertIsNone(request.get_header("Authorization"))
        if url.startswith("https://api.github.com/search/repositories?"):
            term = parse_qs(urlsplit(url).query)["q"][0]
            self.assertIn("topic:couchmix-game", term)
            data = {"items": [self.responses[self.api_repo]]}
        else:
            data = self.responses[url]
        response = io.BytesIO(data if isinstance(data, bytes) else json.dumps(data).encode())
        response.headers = {}
        return response

    def release(self, tag, platform="linux-arm64"):
        name = f"moon-race-{platform}.zip"
        asset_url = f"https://github.com/{self.repo}/releases/download/{tag}/{name}"
        manifest = {"title": "Moon Race", "description": f"Build {tag}", "players": 2}
        bundle = io.BytesIO()
        program = zipfile.ZipInfo("bin/game")
        program.external_attr = 0o100755 << 16
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.writestr(program, "#!/bin/sh\nexit 0\n")
            archive.writestr("couchmix.json", json.dumps(manifest))
        content = bundle.getvalue()
        self.responses[asset_url] = content
        self.responses[self.api_repo + "/releases/latest"] = {
            "tag_name": tag, "assets": [{"id": tag, "name": name, "browser_download_url": asset_url,
                                         "size": len(content)}],
        }
        raw = f"https://raw.githubusercontent.com/{self.repo}/{tag}"
        self.responses[raw + "/couchmix.json"] = manifest
        self.responses[raw + "/cover.png"] = b"\x89PNG\r\n\x1a\n" + bytes(24)
        return asset_url

    def install_release(self, cmd, expected):
        mark = self.c.mark()
        reply = self.c.call(cmd, id=self.gid)
        self.assertTrue(reply["ok"], reply)
        end = self.c.wait(lambda event: event.get("event") == "download" and event.get("id") == self.gid
                          and event.get("state") in ("installed", "failed"), since=mark)
        self.assertIsNotNone(end)
        self.assertEqual(end["state"], expected, end)

    def test_search_install_update_and_remove(self):
        first_asset = self.release("v1")
        for query in ("", "race", self.repo):
            result = self.c.call("github_search", query=query)
            self.assertTrue(result["ok"], result)
            self.assertEqual([tile["id"] for tile in result["games"]], [self.gid])
        before = self.c.call("game", id=self.gid)["game"]
        self.assertEqual((before["state"], before["title"], before["latest_tag"], before["players"]),
                         ("not_installed", "Moon Race", "v1", 2))
        self.assertTrue(Path(before["cover_file"]).is_file())
        art = self.c.call("github_cover", id=self.gid, ref="v1")
        self.assertTrue(art["ok"], art)
        self.assertTrue(Path(art["cover_file"]).is_file())
        mark = self.c.mark()
        self.install_release("download", "installed")
        progress = self.c.events("download", mark)
        self.assertTrue(any(e.get("got", 0) == e.get("total") and e.get("got", 0) > 0 for e in progress))
        self.assertIn("verifying", [e["state"] for e in progress])
        first = self.c.call("game", id=self.gid)["game"]
        self.assertEqual((first["source"], first["tag"], first["description"]), ("github", "v1", "Build v1"))
        self.assertTrue(os.access(Path(first["install_dir"], "bin/game"), os.X_OK))
        self.assertEqual(self.requests.count(first_asset), 1)
        save = Path(first["save_path"], "slot")
        save.parent.mkdir(parents=True, exist_ok=True)
        save.write_bytes(b"progress")
        self.assertTrue(self.c.call("set_internet", id=self.gid, enabled=True)["ok"])

        second_asset = self.release("v2")
        # The console coalesces repeated checks for the latest release.
        # Advance GitHub's cache clock to when the player next opens the page.
        with mock.patch("library.github.time", wraps=time) as clock:
            clock.time.return_value = time.time() + 3600
            check = self.c.call("check_update", id=self.gid)["game"]
            self.assertEqual((check["tag"], check["latest_tag"], check["update_needed"]), ("v1", "v2", True))
            self.install_release("update", "installed")
            latest = self.c.call("game", id=self.gid)["game"]
        self.assertEqual(self.requests.count(second_asset), 1)
        self.assertEqual((latest["tag"], latest["description"], latest["internet"]), ("v2", "Build v2", True))
        self.assertEqual(latest["save_path"], first["save_path"])
        self.assertEqual(save.read_bytes(), b"progress")
        self.assertEqual([row["id"] for row in self.c.call("library")["games"]], [self.gid])
        self.assertTrue(self.c.call("remove", id=self.gid)["ok"])
        self.assertEqual(self.c.call("library")["games"], [])
        self.assertEqual(save.read_bytes(), b"progress")

    def test_can_cancel_while_validating_the_installed_directory(self):
        self.release("v1")
        self.install_release("download", "installed")
        started = threading.Event()
        resume = threading.Event()
        load = couchmix_supervisor.cartmanifest.load_tree

        def wait_for_sd_card(*args, **kwargs):
            started.set()
            resume.wait(5)
            return load(*args, **kwargs)

        with mock.patch.object(couchmix_supervisor.cartmanifest, "load_tree", wait_for_sd_card):
            mark = self.c.mark()
            self.c.sock.sendall((json.dumps({"cmd": "launch", "game": self.gid}) + "\n").encode())
            try:
                self.assertTrue(started.wait(2))
                self.assertEqual(self.c.call("status", timeout=2)["state"], "launching")
                self.assertTrue(self.c.call("quit", timeout=2)["ok"])
            finally:
                resume.set()
            self.assertIsNotNone(self.c.wait_event("state", mark, 5, state="idle"))

    def test_release_without_an_arm64_build(self):
        wrong_asset = self.release("v1", "linux-x86_64")
        detail = self.c.call("game", id=self.gid)["game"]
        self.assertFalse(detail["installable"])
        self.install_release("download", "failed")
        self.assertNotIn(wrong_asset, self.requests)
        snapshot = self.c.call("library")
        self.assertEqual(snapshot["games"], [])
        self.assertEqual(snapshot["downloads"][self.gid]["error"]["kind"], "not_found")
        self.assertEqual(self.c.call("game", id=self.gid)["game"]["download"]["state"], "failed")

    def test_publication_in_progress_and_mixed_case_failure_reset(self):
        self.release("v1")
        self.install_release("download", "installed")
        store = self.sup.library.store
        with store._publication(self.gid):
            self.assertEqual(self.c.call("launch", game=self.gid)["reason"], "busy")
        with self.sup.lock:
            self.sup.failures[self.gid] = 2
        self.assertTrue(self.c.call("reset_failures", id="github:Studio/Moon-Race")["ok"])
        self.assertNotIn(self.gid, self.c.call("status")["failures"])


class HardwareLaunch(Base):
    extra = ("--hardware-profile", '{"graphics":{"gles":"3.0"},"memory_max_mb":512,"tier":"light"}')

    def test_dev_launch_checks_the_live_profile(self):
        profile = self.c.call("status")["hardware"]
        self.assertEqual(profile["memory_max_mb"], 512)
        self.assertEqual(profile["graphics"], {"gles": "3.0"})
        for requirement, reason in (({"graphics": {"gles": "3.1"}}, "hardware_graphics"),
                                    ({"memory_mb": 513}, "hardware_memory")):
            with self.subTest(reason=reason):
                gid = self.install(reason, {"hardware": requirement, "exec": ["bin/game"]})
                result = self.c.call("launch", game=gid)
                self.assertFalse(result["ok"], result)
                self.assertEqual(result["reason"], reason)


class LowMemoryConsole(Base):
    extra = ("--hardware-profile", '{"graphics":{},"memory_total_mb":511}')

    def test_refuses_even_a_game_without_a_declaration(self):
        gid = self.install("legacy")
        refusal = self.c.call("launch", game=gid)
        self.assertFalse(refusal["ok"], refusal)
        self.assertEqual(refusal["reason"], "hardware_memory")
        self.assertIn("511 MiB", refusal["detail"])


class HeartbeatDeadline(unittest.TestCase):
    def test_deadlines_are_finite_positive_seconds(self):
        mod = load_supervisor()
        self.assertEqual(mod.heartbeat_deadline("0.125"), 0.125)
        for value in ("0", "-1", "nan", "inf"):
            with self.subTest(value=value), self.assertRaises(mod.argparse.ArgumentTypeError):
                mod.heartbeat_deadline(value)


class _StopWatchdog(Exception):
    pass


class CoopPauseFallbackUnit(unittest.TestCase):
    """Direct unit tests for runtime silence tolerance and Home coop -> SIGSTOP
    fallback (--coop-pause-fallback)."""

    def setUp(self):
        self.mod = load_supervisor()
        self.sup = self.mod.Supervisor.__new__(self.mod.Supervisor)
        self.sup.lock = threading.RLock()
        self.sup.args = types.SimpleNamespace(
            coop_pause_fallback=0.3,
            heartbeat_deadline=2.0,
            launch_deadline=15.0,
            load_deadline=30.0,
            launched_after=10.0,
            quit_grace=3.0,
            save_sync_wait=5.0,
            playtime_step=60.0,
            focus="none",
            home="/tmp",
        )
        self.sup.state = "running"
        self.sup.failures = {}
        self.sup.later_slots = None
        self.sup.slots = {}
        self.sup.raise_hold = False
        self.now = 100.0
        self.events = []

        def write_event(kind, **kw):
            rec = {"kind": kind, "t": self.now, **kw}
            self.events.append(rec)
            return rec

        self.sup.events = types.SimpleNamespace(write=write_event)
        self.sup.library = types.SimpleNamespace(
            active="default",
            add_playtime=mock.Mock(),
            playtime=mock.Mock(return_value=0.0),
            record_run=mock.Mock(),
            unmark_played=mock.Mock(),
        )
        for name in ("focus", "set_state", "broadcast", "write_pidfile", "save_failures",
                     "close_network", "read_oom_kills", "read_mem_peak", "read_tasks"):
            setattr(self.sup, name, mock.Mock())
        self.sup.set_state.side_effect = lambda s: setattr(self.sup, "state", s)
        self.sup.game_cgroup = mock.Mock(return_value="/sys/fs/cgroup/fake")
        self.signals = []
        self.sup.to_game = mock.Mock(side_effect=lambda g, sig: self.signals.append(sig))
        self.sup.mute_rumble = mock.Mock(return_value=2)

        self.game = self.mod.Game("dev:test", "unused.log", "unused.frames", game_id="g1", profile="default")
        self.game.proc = mock.Mock(returncode=0)
        self.game.pid = 4242
        self.game.game_pid = 4243
        self.game.started = 90.0
        self.game.first_frame = 91.0
        self.game.last_beat = 95.0
        self.game.frame_beat = 95.0
        self.game.front_since = 91.0
        self.game.frames = mock.Mock()
        self.sup.game = self.game

    def tick_watchdog(self):
        with (mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now),
              mock.patch.object(self.mod, "sd_notify"),
              mock.patch.object(self.mod.time, "sleep", side_effect=[None, _StopWatchdog()])):
            with self.assertRaises(_StopWatchdog):
                self.sup.watchdog()

    def send_heartbeat(self, line):
        with (mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now),
              mock.patch.object(self.sup, "heartbeat_lines", return_value=iter([line]))):
            self.sup.read_heartbeat(self.game)

    def test_cli_exposes_coop_pause_fallback(self):
        r = subprocess.run([sys.executable, os.path.join(CONSOLE, "supervisor", "couchmix_supervisor.py"), "--help"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--coop-pause-fallback", r.stdout)

    def test_running_game_silent_past_deadlines_is_never_auto_killed(self):
        # Silent for 20s (> heartbeat_deadline 2s) and in an endless load for 45s (> load_deadline 30s)
        self.now = 115.0
        self.tick_watchdog()
        self.assertIsNone(self.game.kill_reason)
        self.assertEqual(self.signals, [])

        self.game.in_load = True
        self.game.load = (1, 1 << 20, 2 << 20)
        self.now = 145.0
        self.tick_watchdog()
        self.assertIsNone(self.game.kill_reason)
        self.assertEqual(self.signals, [])
        self.assertEqual(self.sup.state, "running")

    def test_launching_timeout_still_enforced(self):
        self.sup.state = "launching"
        self.game.first_frame = None
        self.game.started = 100.0
        self.now = self.game.started + self.sup.args.launch_deadline
        self.tick_watchdog()
        self.assertEqual(self.signals, [])
        self.now += 0.001
        self.tick_watchdog()
        self.assertEqual(self.game.kill_reason, "launch_timeout")
        self.assertEqual(self.signals, [signal.SIGKILL])

    def test_home_on_frozen_coop_game_falls_back_to_sigstop_and_mutes_rumble(self):
        with mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now):
            self.assertTrue(self.sup.home()["ok"])
        self.assertEqual(self.sup.state, "paused")
        self.assertEqual(self.signals, [signal.SIGUSR1])
        self.assertEqual(self.game.paused_at, 100.0)
        self.assertFalse(self.game.sigstop_fallback)
        self.sup.mute_rumble.assert_not_called()

        # Before --coop-pause-fallback (0.2s < 0.3s): still waiting for S
        self.now = 100.2
        self.tick_watchdog()
        self.assertFalse(self.game.sigstop_fallback)
        self.assertEqual(self.signals, [signal.SIGUSR1])
        self.sup.mute_rumble.assert_not_called()

        # Past --coop-pause-fallback (0.35s > 0.3s): escalates to SIGSTOP + mutes rumble + logs pause_fallback
        self.now = 100.35
        self.tick_watchdog()
        self.assertTrue(self.game.sigstop_fallback)
        self.assertEqual(self.game.stopped_at, 100.35)
        self.assertEqual(self.signals, [signal.SIGUSR1, signal.SIGSTOP])
        self.sup.mute_rumble.assert_called_once_with(True)
        fb = [e for e in self.events if e["kind"] == "pause_fallback"]
        self.assertEqual(len(fb), 1)
        self.assertEqual((fb[0]["mode"], fb[0]["pads"], fb[0]["waited"]), ("sigstop", 2, 0.35))

        # Further ticks while paused do not re-send SIGSTOP or re-mute rumble, nor hang-kill
        self.now = 120.0
        self.tick_watchdog()
        self.assertIsNone(self.game.kill_reason)
        self.assertEqual(self.signals, [signal.SIGUSR1, signal.SIGSTOP])
        self.assertEqual(self.sup.mute_rumble.call_count, 1)

    def test_resume_after_sigstop_fallback_sends_sigusr2_and_sigcont_and_unmutes_rumble(self):
        self.game.frame_beat = 99.0
        with mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now):
            self.sup.home()
        self.now = 100.35
        self.tick_watchdog()
        self.signals.clear()
        self.sup.mute_rumble.reset_mock()

        # Paused under SIGSTOP for 5.0 seconds (100.35 -> 105.35)
        self.now = 105.35
        with mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now):
            self.assertTrue(self.sup.resume()["ok"])
        self.assertEqual(self.sup.state, "running")
        self.assertEqual(self.signals, [signal.SIGUSR2, signal.SIGCONT])
        self.sup.mute_rumble.assert_called_once_with(False)
        self.assertFalse(self.game.paused)
        self.assertIsNone(self.game.paused_at)
        self.assertFalse(self.game.sigstop_fallback)
        self.assertIsNone(self.game.stopped_at)
        self.assertAlmostEqual(self.game.frame_beat, 99.0 + 5.0)

    def test_responsive_coop_game_sending_s_before_fallback_never_gets_sigstop(self):
        with mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now):
            self.sup.home()
        self.now = 100.05
        self.send_heartbeat("S 120 500000\n")
        self.assertTrue(self.game.suspended)

        # Past --coop-pause-fallback and past --heartbeat-deadline while paused
        self.now = 110.0
        self.tick_watchdog()
        self.assertFalse(self.game.sigstop_fallback)
        self.assertIsNone(self.game.stopped_at)
        self.assertIsNone(self.game.kill_reason)
        self.assertEqual(self.signals, [signal.SIGUSR1])
        self.sup.mute_rumble.assert_not_called()
        self.assertEqual([e for e in self.events if e["kind"] == "pause_fallback"], [])

        # Resume sends only SIGUSR2 (no SIGCONT, no mute_rumble)
        self.signals.clear()
        with mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now):
            self.sup.resume()
        self.assertEqual(self.signals, [signal.SIGUSR2])
        self.sup.mute_rumble.assert_not_called()

    def test_quit_after_long_cooperative_pause_allows_load_on_exit(self):
        with (mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now),
              mock.patch.object(self.mod, "later") as later,
              mock.patch.object(self.sup, "close_window", return_value=False)):
            self.sup.home()
            self.send_heartbeat("S 120 500000\n")
            self.now += 60
            reply = self.sup.quit()
            self.assertEqual(reply["within_s"], self.sup.args.load_deadline + self.sup.args.save_sync_wait)
            self.now += 2
            self.sup.load_progress(self.game, 1, 500001, 1, 10)
            self.now += 1  # the ordinary quit grace has elapsed
            self.sup._quit_timeout(self.game)
            later.assert_called_with(2, self.sup._quit_timeout, self.game)
            self.assertNotIn(signal.SIGKILL, self.signals)

    def test_in_flight_s_arriving_after_sigstop_fallback_keeps_state_consistent(self):
        with mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now):
            self.sup.home()
        self.now = 100.35
        self.tick_watchdog()
        self.assertTrue(self.game.sigstop_fallback)
        self.assertEqual(self.game.stopped_at, 100.35)

        # S was already in the pipe when SIGSTOP hit and is read at 100.36
        self.now = 100.36
        self.send_heartbeat("S 120 500000\n")
        self.assertTrue(self.game.suspended)
        self.assertTrue(self.game.sigstop_fallback)
        self.assertEqual(self.game.stopped_at, 100.35)
        self.assertEqual(self.game.frame_beat, 100.35)

        # Resume at 102.35 counts stopped time once (2.0s -> frame_beat 102.35), sends SIGUSR2 + SIGCONT, unmutes
        self.signals.clear()
        self.sup.mute_rumble.reset_mock()
        self.now = 102.35
        with mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now):
            self.sup.resume()
        self.assertEqual(self.signals, [signal.SIGUSR2, signal.SIGCONT])
        self.sup.mute_rumble.assert_called_once_with(False)
        self.assertAlmostEqual(self.game.frame_beat, 102.35)
        self.assertIsNone(self.game.stopped_at)
        self.assertFalse(self.game.sigstop_fallback)
        self.assertFalse(self.game.suspended)

    def test_quit_and_game_ended_from_sigstop_fallback_wake_and_unmute_rumble(self):
        with mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now):
            self.sup.home()
        self.now = 100.35
        self.tick_watchdog()
        self.signals.clear()
        self.sup.mute_rumble.reset_mock()

        self.now = 101.35
        with (mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now),
              mock.patch.object(self.mod, "later") as mock_later):
            self.assertTrue(self.sup.quit()["ok"])
        # SIGTERM + SIGCONT so the stopped process wakes, and stopped_at cleared
        self.assertEqual(self.signals, [signal.SIGTERM, signal.SIGCONT])
        self.assertIsNone(self.game.stopped_at)
        mock_later.assert_called_once_with(self.sup.args.quit_grace, self.sup._quit_timeout, self.game)

        # If still alive past quit_grace, _quit_timeout escalates to SIGKILL (quit_timeout)
        self.signals.clear()
        self.now = 105.0
        with mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now):
            self.sup._quit_timeout(self.game)
        self.assertEqual(self.game.kill_reason, "quit_timeout")
        self.assertEqual(self.signals, [signal.SIGKILL])

        # And game_ended unmutes rumble because sigstop_fallback was active while paused
        with mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: self.now):
            self.sup.game_ended(self.game, -signal.SIGKILL)
        self.sup.mute_rumble.assert_called_once_with(False)


class ClassifyExit(unittest.TestCase):
    """Why a game ended: the loader's line for a library
    the console lacks, bwrap's own for a jail it couldn't build, both only
    before the first frame, else the signal (bwrap exits 128 + n) or the
    exit code."""

    def setUp(self):
        self.mod = load_supervisor()
        self.d = tempfile.mkdtemp(prefix="cmx-exit-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.sup = types.SimpleNamespace(mem_max=1 << 30, unit_result=lambda unit: "")

    def classify(self, rc, log="", first_frame=None, oom_kills=0):
        path = os.path.join(self.d, "run.log")
        with open(path, "w") as f:
            f.write(log)
        game = types.SimpleNamespace(log_path=path, oom_kills=oom_kills, unit=None, first_frame=first_frame)
        return self.mod.Supervisor.classify_exit(self.sup, game, rc)

    def test_the_cases(self):
        loader = ("/app/bin/game: error while loading shared libraries: libfoo.so.1: cannot open shared object "
                  "file: No such file or directory\n")
        jail = "bwrap: Creating new namespace failed: Operation not permitted\n"
        self.assertEqual(self.classify(0), ("exited", None))
        self.assertEqual(self.classify(3), ("crashed", "exit code 3"))
        self.assertEqual(self.classify(139), ("crashed", "signal SIGSEGV"))
        self.assertEqual(self.classify(128 + 6), ("crashed", "signal SIGABRT"))
        self.assertEqual(self.classify(-9), ("crashed", "signal SIGKILL"))  # bwrap itself killed
        self.assertEqual(self.classify(255), ("crashed", "exit code 255"))
        self.assertEqual(self.classify(127, "some start-up chatter\n" + loader),
                         ("missing_library", "the console doesn't have libfoo.so.1, which the game needs"))
        self.assertEqual(self.classify(1, jail),
                         ("jail_failed", "the jail couldn't be set up: Creating new namespace failed: "
                                         "Operation not permitted"))
        # After a first frame they're the game's own lines: a crash.
        self.assertEqual(self.classify(127, loader + jail, first_frame=1.0), ("crashed", "exit code 127"))
        self.assertEqual(self.classify(139, oom_kills=1), ("oom", "killed by the kernel OOM killer"))
        # A run log that's gone is no reason.
        os.remove(os.path.join(self.d, "run.log"))
        game = types.SimpleNamespace(log_path=os.path.join(self.d, "run.log"), oom_kills=0, unit=None,
                                     first_frame=None)
        self.assertEqual(self.mod.Supervisor.classify_exit(self.sup, game, 139), ("crashed", "signal SIGSEGV"))


class CatchesSigterm(unittest.TestCase):
    """Whether a game handles SIGTERM, from its /proc status (close_window
    asks it to close its window if not)."""

    def test_the_cases(self):
        sup = load_supervisor()
        code = ("import signal, sys, time\n"
                "if sys.argv[1] == 'caught': signal.signal(signal.SIGTERM, lambda *_: None)\n"
                "if sys.argv[1] == 'ignored': signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "print('ready', flush=True)\ntime.sleep(30)\n")
        for how, want in (("default", False), ("caught", True), ("ignored", False)):
            p = subprocess.Popen([sys.executable, "-c", code, how], stdout=subprocess.PIPE, text=True)
            try:
                p.stdout.readline()
                self.assertEqual(sup.catches_sigterm(p.pid), want, how)
            finally:
                p.kill()
                p.wait()
                p.stdout.close()
        self.assertIsNone(sup.catches_sigterm(p.pid), "gone")


class SaveWorkerObservations(unittest.TestCase):
    def test_cache_failure_keeps_save_notification_and_cache_checks_remain_bounded(self):
        mod = load_supervisor()
        game = mock.Mock(cart="dev:game", game_id="dev:game", cache_path="/cache")
        game.exited = threading.Event()
        game.save_scan.is_set.return_value = False
        game.proc.poll.return_value = None
        game.saves.total = 7
        game.initial_cache = types.SimpleNamespace(entries=3, bytes=10, allocated=512)
        changed_cache = types.SimpleNamespace(entries=3, bytes=10, allocated=1024)
        sup = mock.Mock(lock=threading.RLock())
        tick = 0
        scanned = []

        def advance(_delay):
            nonlocal tick
            tick += 1
            if tick == mod.PRESSURE_SCAN_INTERVAL + 2:
                game.exited.set()

        def scan_cache(path, entries):
            self.assertEqual((path, entries), (game.cache_path, game.initial_cache.entries))
            scanned.append(tick)
            if len(scanned) == 1:
                sup.broadcast.assert_called_once_with({"event": "saved", "cart": game.cart, "game": game.game_id})
                game.sync_wanted.set.assert_called_once_with()
                raise OSError("cache unavailable")
            return changed_cache

        game.save_scan.wait.side_effect = advance
        game.saves.poll.side_effect = lambda final: (tick == 1, None)
        with (mock.patch.object(mod.time, "monotonic", side_effect=lambda: tick),
              mock.patch("os.statvfs", return_value=types.SimpleNamespace(f_bavail=0, f_frsize=4096)),
              mock.patch.object(mod, "cache_usage", side_effect=scan_cache),
              mock.patch.object(mod, "cache_over", return_value=None)):
            mod.Supervisor._watch_saves(sup, game)
        self.assertEqual(scanned, [1, 1 + mod.PRESSURE_SCAN_INTERVAL, tick])
        sup.events.write.assert_any_call("cache_scan_failed", cart=game.cart, game=game.game_id,
                                         error="cache unavailable")
        sup.enforce_quota.assert_any_call(game, "disk_full", "its shader cache grew with less than 256.0 MiB free", False)

    def test_sync_phases_are_launch_scoped_and_do_not_take_the_control_lock(self):
        mod = load_supervisor()
        with tempfile.TemporaryDirectory() as root:
            watch = mod.SaveWatch(root)
            with open(os.path.join(root, "slot.bin"), "wb") as stream:
                stream.write(b"state")
            watch.poll()
            self.assertEqual(watch.poll(), (True, None))
            game = types.SimpleNamespace(cart="dev:game", game_id="dev:game", game_pid=1234,
                                         unit="couchmix-game-7", stem="007", saves=watch)
            supervisor = types.SimpleNamespace(events=mock.Mock(), lock=threading.RLock())
            with supervisor.lock, mock.patch("runner.saves._fsync", return_value=True):
                worker = threading.Thread(target=mod.Supervisor.sync_saves,
                                          args=(supervisor, game), daemon=True)
                worker.start()
                worker.join(1.0)
                self.assertFalse(worker.is_alive(), "save synchronization took the control lock")
            calls = supervisor.events.write.call_args_list
            phases = [call.kwargs for call in calls if call.args[0] == "save_sync_phase"]
            self.assertTrue(phases)
            self.assertTrue(all(record["pid"] == 1234 and record["unit"] == game.unit
                                and record["run"] == "007" for record in phases))
            self.assertEqual(phases[0]["event"], "start")
            self.assertEqual(phases[-1]["event"], "end")
            summary = next(call.kwargs for call in calls if call.args[0] == "save_synced")
            self.assertEqual(summary["progress"]["current"]["phase"], "batch")
            self.assertEqual(summary["progress"]["current"]["event"], "end")


class ControlPipeClose(unittest.TestCase):
    """wait_game closes the game's control pipe, which to_game and
    close_window write S, R and Q to under the lock, only under the lock:
    never while one of them has it, when the byte would go to a closed fd
    or to whatever reused its number."""

    def test_not_while_the_lock_is_held(self):
        mod = load_supervisor()
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        game = types.SimpleNamespace(proc=types.SimpleNamespace(wait=lambda: 0), pid=1 << 30,
                                     jail=types.SimpleNamespace(release=lambda: None), ctl_w=w, hb_thread=None,
                                     exited=threading.Event(), save_scan=threading.Event(), save_thread=None, sync_thread=None, unit=None)
        ended = threading.Event()
        sup = types.SimpleNamespace(lock=threading.RLock(), args=types.SimpleNamespace(save_sync_wait=5.0),
                                    close_network=lambda g: None,
                                    read_oom_kills=lambda g: None,
                                    read_mem_peak=lambda g: None, read_tasks=lambda g, ended=False: None,
                                    behind=lambda g: 0.0, add_playtime=lambda g, s: None,
                                    game_ended=lambda g, rc: ended.set())
        sup.finish_game_scope = types.MethodType(mod.Supervisor.finish_game_scope, sup)
        t = threading.Thread(target=mod.Supervisor.wait_game, args=(sup, game), daemon=True)
        with sup.lock:
            t.start()
            time.sleep(0.3)  # the game has ended, and wait_game is under way
            self.assertEqual(game.ctl_w, w, "taken while a writer held the lock")
            os.write(w, b"Q")  # a writer under the lock still has it
        t.join(5)
        self.assertTrue(ended.is_set())
        self.assertIsNone(game.ctl_w)
        self.assertEqual(os.read(r, 8), b"Q")
        self.assertEqual(os.read(r, 8), b"", "closed")


class ScopeCleanup(unittest.TestCase):
    """An exited wrapper must not leave an active scope behind the idle launcher."""

    def setUp(self):
        self.mod = load_supervisor()
        self.sup = self.mod.Supervisor.__new__(self.mod.Supervisor)
        self.sup.lock = threading.RLock()
        self.sup.args = types.SimpleNamespace(quit_grace=1.0, save_sync_wait=5.0, load_deadline=30.0)
        self.sup.state = "launching"
        for name in ("close_network", "read_oom_kills", "read_mem_peak", "read_tasks",
                     "add_playtime", "write_pidfile", "broadcast", "game_ended"):
            setattr(self.sup, name, mock.Mock())
        self.sup.behind = lambda game: False
        self.sup.events = mock.Mock()
        self.sup.mem_max = 1 << 30
        self.game = self.mod.Game("dev:input", "unused.log", "unused.frames")
        self.game.proc = mock.Mock()
        self.game.proc.wait.return_value = self.game.proc.returncode = -signal.SIGKILL
        self.game.pid = 1 << 30
        self.game.unit = "couchmix-game-12-3"
        self.game.jail = mock.Mock()
        self.game.kill_reason = "cancelled"
        self.sup.game = self.game
        self.active = "active"
        self.result = "success"
        self.commands = []

    def systemctl(self, command, **arguments):
        self.commands.append(command)
        self.assertGreater(arguments["timeout"], 0)
        if "Result" in command:
            output = self.result
        elif "stop" in command or "reset-failed" in command:
            self.active = "inactive"
            self.result = "success"
            output = ""
        else:
            output = f"LoadState=loaded\nActiveState={self.active}\nTasksCurrent=0\n"
        return types.SimpleNamespace(returncode=0, stdout=output, stderr="")

    def wait_game(self):
        with mock.patch.object(self.mod.subprocess, "run", side_effect=self.systemctl):
            self.sup.wait_game(self.game)

    def test_empty_active_scope_stops_before_termination(self):
        def ended(game, rc):
            self.assertIs(game, self.game)
            self.assertEqual(self.active, "inactive")
            self.assertEqual(rc, -signal.SIGKILL)

        self.sup.game_ended.side_effect = ended
        self.wait_game()
        self.sup.game_ended.assert_called_once()
        self.assertIn(["systemctl", "--user", "stop", self.game.unit + ".scope"], self.commands)
        self.assertIsNone(self.game.scope_cleanup_error)

    def test_active_or_unreadable_scope_retains_ownership_and_nonidle_state(self):
        for failure in ("active", "timeout", "unreadable", "failed-with-tasks"):
            with self.subTest(failure=failure):
                self.commands.clear()
                self.sup.game_ended.reset_mock()
                self.game.scope_cleanup_error = None

                def failed(command, **arguments):
                    reply = self.systemctl(command, **arguments)
                    if "stop" in command:
                        self.active = "active"
                        if failure == "timeout":
                            raise subprocess.TimeoutExpired(command, arguments["timeout"])
                    if "LoadState" in command:
                        if failure == "unreadable":
                            reply.returncode, reply.stdout = 1, ""
                        elif failure == "failed-with-tasks":
                            reply.stdout = "LoadState=loaded\nActiveState=failed\nTasksCurrent=1\n"
                    return reply

                with mock.patch.object(self.mod.subprocess, "run", side_effect=failed):
                    self.sup.wait_game(self.game)
                self.sup.game_ended.assert_not_called()
                self.assertIs(self.sup.game, self.game)
                self.assertEqual(self.sup.state, "launching")
                self.assertIsNotNone(self.game.scope_cleanup_error)
                self.assertEqual(self.sup.events.write.call_args.args, ("scope_cleanup_failed",))

    def test_collected_scope_needs_no_failure_reset(self):
        def collected(command, **arguments):
            reply = self.systemctl(command, **arguments)
            if "LoadState" in command:
                reply.stdout = "LoadState=not-found\nActiveState=inactive\n"
            elif "stop" in command:
                reply.returncode = 1
            return reply

        with mock.patch.object(self.mod.subprocess, "run", side_effect=collected):
            self.sup.wait_game(self.game)
        self.sup.game_ended.assert_called_once()
        self.assertFalse(any("reset-failed" in command for command in self.commands))

    def test_failed_empty_scope_is_inactive_before_termination(self):
        def failed_empty(command, **arguments):
            reply = self.systemctl(command, **arguments)
            if "stop" in command:
                self.active = "failed"
            return reply

        def ended(game, rc):
            self.assertEqual(self.active, "inactive")

        self.sup.game_ended.side_effect = ended
        with mock.patch.object(self.mod.subprocess, "run", side_effect=failed_empty):
            self.sup.wait_game(self.game)
        self.sup.game_ended.assert_called_once()

    def test_scope_stop_does_not_hold_the_supervisor_lock(self):
        entered, finish = threading.Event(), threading.Event()

        def held(command, **arguments):
            if "stop" in command:
                entered.set()
                if not finish.wait(3):
                    raise RuntimeError("test did not release scope stop")
            return self.systemctl(command, **arguments)

        with mock.patch.object(self.mod.subprocess, "run", side_effect=held):
            worker = threading.Thread(target=self.sup.wait_game, args=(self.game,))
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                self.sup.game_ended.assert_not_called()
                self.assertTrue(self.sup.lock.acquire(timeout=0.2))
                self.sup.lock.release()
            finally:
                finish.set()
                worker.join(3)
        self.assertFalse(worker.is_alive())
        self.sup.game_ended.assert_called_once()

    def test_cleanup_targets_the_old_scope_after_a_same_cart_replacement(self):
        replacement = self.mod.Game("dev:input", "unused.log", "unused.frames")
        replacement.unit = "couchmix-game-12-4"
        self.sup.game = replacement
        with mock.patch.object(self.mod.subprocess, "run", side_effect=self.systemctl):
            self.assertTrue(self.sup.stop_game_scope(self.game))
        self.assertIs(self.sup.game, replacement)
        self.assertTrue(all(replacement.unit + ".scope" not in command for command in self.commands))

    def test_quit_retries_cleanup_without_repeating_process_or_save_teardown(self):
        self.result = "oom-kill"

        def timeout(command, **arguments):
            if "stop" in command:
                raise subprocess.TimeoutExpired(command, arguments["timeout"])
            return self.systemctl(command, **arguments)

        with mock.patch.object(self.mod.subprocess, "run", side_effect=timeout):
            self.sup.wait_game(self.game)
        self.assertIsNotNone(self.game.scope_cleanup_error)
        self.assertEqual(self.game.scope_result, "oom-kill")
        with mock.patch.object(self.mod.subprocess, "run", side_effect=self.systemctl):
            reply = self.sup.quit()
            self.game.waiter.join(3)
        self.assertTrue(reply["ok"])
        self.assertGreater(reply["within_s"], 0)
        self.assertFalse(self.game.waiter.is_alive())
        self.sup.game_ended.assert_called_once_with(self.game, -signal.SIGKILL)
        self.game.proc.wait.assert_called_once()
        self.game.jail.release.assert_called_once()
        self.assertEqual(self.game.scope_result, "oom-kill")
        self.assertEqual(self.game.kill_reason, "cancelled")
        self.assertIsNone(self.game.scope_cleanup_error)

    def test_scope_reply_budget_does_not_move_the_process_kill_deadline(self):
        self.game.started, self.game.term_at = 90.0, 100.0
        with mock.patch.object(self.mod.time, "monotonic", return_value=100.0):
            self.assertEqual(self.sup.quit_by(self.game), 101.0)
            self.assertEqual(self.sup.quit_within(self.game), 31.0)
            self.assertEqual(self.sup.quit_by(self.game), 101.0)
        self.assertEqual(self.game.kill_reason, "cancelled")

    def test_stopping_the_scope_preserves_its_oom_result(self):
        self.result = "oom-kill"
        self.game.kill_reason = None
        self.wait_game()
        self.assertEqual(self.game.scope_result, "oom-kill")
        self.assertEqual(self.sup.classify_exit(self.game, -signal.SIGKILL),
                         ("oom", "killed at MemoryMax=1024 MiB"))


class OomCount(unittest.TestCase):
    """Without a scope (--no-scope: the container harness) a game shares
    the supervisor's cgroup, whose OOM count has every earlier game's kills
    in it. The bench's hello_gl, failing to load right after its memhog was
    killed, was said to have run out of memory itself."""

    def test_counted_from_the_launch(self):
        sup = load_supervisor()
        d = tempfile.mkdtemp(prefix="cmx-oom-")
        self.addCleanup(shutil.rmtree, d, True)

        def kills(n):
            with open(os.path.join(d, "memory.events"), "w") as f:
                f.write(f"low 0\nhigh 0\nmax 3\noom 2\noom_kill {n}\noom_group_kill 0\n")
        kills(1)  # an earlier game's
        game = types.SimpleNamespace(cgroup=d, oom_kills=0, oom_base=sup.oom_kills_in(d))
        sup.Supervisor.read_oom_kills(None, game)
        self.assertEqual(game.oom_kills, 0)
        kills(2)  # this one's
        sup.Supervisor.read_oom_kills(None, game)
        self.assertEqual(game.oom_kills, 1)
        self.assertEqual(sup.oom_kills_in(os.path.join(d, "gone")), 0)
        self.assertEqual(sup.oom_kills_in(None), 0)


class GameCgroup(unittest.TestCase):
    """A game's cgroup is looked up from bwrap's pid, and systemd-run is in
    the supervisor's cgroup until it has moved into the scope. On the Pi,
    most games' memory peaks were the supervisor's own."""

    def test_only_the_scope_will_do(self):
        sup = load_supervisor()
        ours = "/sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service/app.slice/couchmix-supervisor.service"
        scope = "/sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service/app.slice/couchmix-game-12-3.scope"
        at = {"path": ours}
        fake = types.SimpleNamespace(cgroup_of=lambda pid: at["path"])
        game = types.SimpleNamespace(pid=42, unit="couchmix-game-12-3")
        self.assertIsNone(sup.Supervisor.game_cgroup(fake, game))
        at["path"] = None  # gone, or not readable
        self.assertIsNone(sup.Supervisor.game_cgroup(fake, game))
        at["path"] = scope
        self.assertEqual(sup.Supervisor.game_cgroup(fake, game), scope)
        # No scope (--no-scope): the game shares our cgroup, which is right.
        game = types.SimpleNamespace(pid=42, unit=None)
        at["path"] = ours
        self.assertEqual(sup.Supervisor.game_cgroup(fake, game), ours)


class TasksCount(unittest.TestCase):
    """What the supervisor reads for TasksMax, on a fake
    cgroup tree: refusals from pids.events' max, the peak from pids.peak,
    and where a refusal is still counted once the scope is gone."""

    def setUp(self):
        self.sup = load_supervisor()
        self.d = tempfile.mkdtemp(prefix="cmx-tasks-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.parent = os.path.join(self.d, "app.slice")
        self.ours = os.path.join(self.parent, "couchmix-supervisor.service")
        self.scope = os.path.join(self.parent, "couchmix-game-12-3.scope")
        for p in (self.ours, self.scope):
            os.makedirs(p)

    def put(self, cgroup, refused=None, peak=None, local=False):
        if refused is not None:
            with open(os.path.join(cgroup, "pids.events"), "w") as f:
                f.write(f"max {refused}\n")
        if peak is not None:
            with open(os.path.join(cgroup, "pids.peak"), "w") as f:
                f.write(f"{peak}\n")
        if local:
            with open(os.path.join(cgroup, "pids.events.local"), "w") as f:
                f.write("max 0\n")

    def game(self, **kw):
        g = dict(pid=os.getpid(), game_pid=None, unit="couchmix-game-12-3", cgroup=self.scope, tasks_refused=0,
                 tasks_where=None, tasks_base=0, tasks_peak=None, tasks_rebased=False)
        g.update(kw)
        return types.SimpleNamespace(**g)

    def test_the_count(self):
        self.assertEqual(self.sup.tasks_refused_in(self.scope), 0)  # no file
        self.put(self.scope, refused=3)
        self.assertEqual(self.sup.tasks_refused_in(self.scope), 3)
        with open(os.path.join(self.scope, "pids.events"), "w") as f:
            f.write("max x\n")
        self.assertEqual(self.sup.tasks_refused_in(self.scope), 0)
        self.assertEqual(self.sup.tasks_refused_in(None), 0)

    def test_the_scopes_refusals_and_peak(self):
        g = self.game()
        self.put(self.scope, refused=0, peak=11)
        self.sup.Supervisor.read_tasks(None, g)
        self.assertEqual((g.tasks_refused, g.tasks_peak), (0, 11))
        self.put(self.scope, refused=2, peak=64)
        self.sup.Supervisor.read_tasks(None, g)
        self.assertEqual((g.tasks_refused, g.tasks_peak), (2, 64))
        shutil.rmtree(self.scope)  # gone with the game: what was read stays
        g.pid = None  # and so is its process: our own threads aren't its peak
        self.sup.Supervisor.read_tasks(None, g)
        self.assertEqual((g.tasks_refused, g.tasks_peak), (2, 64))

    def test_without_a_scope_counted_from_the_launch(self):
        self.put(self.ours, refused=5)  # an earlier game's, in our cgroup
        g = self.game(unit=None, cgroup=self.ours, tasks_where=self.ours, tasks_base=5)
        self.sup.Supervisor.read_tasks(None, g)
        self.assertEqual(g.tasks_refused, 0)
        # Our cgroup's peak would be ours: the game's threads instead.
        if os.path.exists("/proc/self/status"):
            self.assertGreaterEqual(g.tasks_peak, 1)
        self.put(self.ours, refused=6)
        self.sup.Supervisor.read_tasks(None, g)
        self.assertEqual(g.tasks_refused, 1)

    def test_a_game_gone_before_its_scope_was_read(self):
        # Our parent's count takes in its children's (pids.events.local):
        # from the launch, its new refusals are this game's.
        if not os.path.exists("/proc/self/mounts"):
            self.skipTest("no /proc/self/mounts")
        self.put(self.parent, refused=4, local=True)
        where = self.sup.Supervisor.tasks_fallback(None, "couchmix-game-12-3", self.ours)
        self.assertEqual(where, self.parent)
        g = self.game(cgroup=None, tasks_where=where, tasks_base=self.sup.tasks_refused_in(where))
        self.put(self.parent, refused=5)
        self.sup.Supervisor.read_tasks(None, g, ended=True)
        self.assertEqual(g.tasks_refused, 1)

    def test_the_fallback_follows_the_scope(self):
        if not os.path.exists("/proc/self/mounts"):
            self.skipTest("no /proc/self/mounts")
        S = self.sup.Supervisor
        self.assertEqual(S.tasks_fallback(None, None, self.ours), self.ours)  # no scope: ours
        self.assertIsNone(S.tasks_fallback(None, "u", None))
        # A parent whose count is its own (an older kernel) can't say.
        self.assertIsNone(S.tasks_fallback(None, "couchmix-game-12-3", self.ours))
        # The scope found under another parent (a supervisor that isn't a
        # unit beside its scopes): counted there, less what that parent had
        # counted before, but the scope's own refusals so far.
        other = os.path.join(self.d, "user.slice", "app.slice")
        scope = os.path.join(other, "couchmix-game-12-3.scope")
        os.makedirs(scope)
        self.put(other, refused=7, local=True)
        self.put(scope, refused=1, peak=12)
        g = self.game(cgroup=scope, tasks_where=None)
        S.read_tasks(None, g)
        self.assertEqual((g.tasks_where, g.tasks_base, g.tasks_refused), (other, 6, 1))
        self.put(other, refused=9)  # two more, and the scope gone before they were read
        shutil.rmtree(scope)
        S.read_tasks(None, g, ended=True)
        self.assertEqual(g.tasks_refused, 3)
        # Under a parent that counts only its own: no fallback.
        os.remove(os.path.join(other, "pids.events.local"))
        os.makedirs(scope)
        g = self.game(cgroup=scope, tasks_where=self.parent)
        S.read_tasks(None, g)
        self.assertIsNone(g.tasks_where)

    def test_the_reason(self):
        fake = types.SimpleNamespace(args=types.SimpleNamespace(tasks_max=64))
        fake.tasks_detail = lambda game: self.sup.Supervisor.tasks_detail(fake, game)
        g = self.game(tasks_refused=1)
        why = self.sup.Supervisor.tasks_reason
        self.assertEqual(why(fake, g, "crashed", "signal SIGABRT"),
                         ("tasks_max", "a new thread was refused at TasksMax=64; then crashed (signal SIGABRT)",
                          "crashed"))
        self.assertEqual(why(fake, g, "launch_timeout", "no frame within 15.0s")[0], "tasks_max")
        self.assertEqual(why(fake, g, "exited", None)[1], "a new thread was refused at TasksMax=64; then exited")
        for kept in ("oom", "quit", "cancelled", "missing_library"):
            self.assertEqual(why(fake, g, kept, "d"), (kept, "d", None))
        g.tasks_refused = 0
        self.assertEqual(why(fake, g, "crashed", "signal SIGABRT"), ("crashed", "signal SIGABRT", None))


SCOPES = os.environ.get("COUCHMIX_TEST_SCOPE") == "1"


@unittest.skipUnless(SCOPES, "needs a systemd user manager for scopes (tests/run-scope-tests.sh)")
class MemoryMax(Base):
    """The real CLI default and override reach the game's kernel scope.

    Only the installed settings are checked: the systemd sim's parent cgroup
    can have a lower limit, so these small fake games do not prove an OOM
    boundary or allocate the budget.
    """
    scope = True

    def assert_memory_limits(self, expected):
        gid = self.install()
        mark = self.c.mark()
        reply = self.c.call("launch", game=gid)
        self.assertTrue(reply.get("ok"), reply)
        self.assertTrue(reply.get("unit"), reply)
        self.assertIsNotNone(self.c.wait_event("state", mark, 20, state="running"), self.sup.output())
        unit = reply["unit"] + ".scope"
        launch = [e for e in self.sup.events() if e["kind"] == "launch"][-1]
        self.assertEqual(launch["unit"], reply["unit"])
        self.assertEqual([a for a in launch["cmd"] if a.startswith("MemoryMax=")],
                         [f"MemoryMax={expected}"])
        self.assertEqual([a for a in launch["cmd"] if a.startswith("MemorySwapMax=")],
                         ["MemorySwapMax=0"])
        group = subprocess.run(["systemctl", "--user", "show", unit, "--property=ControlGroup", "--value"],
                               check=True, capture_output=True, text=True, timeout=5).stdout.strip()
        self.assertTrue(group.startswith("/") and group.endswith("/" + unit), group)
        cgroup = os.path.join("/sys/fs/cgroup", group.lstrip("/"))
        with open(os.path.join(cgroup, "memory.max")) as f:
            self.assertEqual(f.read().strip(), str(expected))
        with open(os.path.join(cgroup, "memory.swap.max")) as f:
            self.assertEqual(f.read().strip(), "0")
        # Give the supervisor two watchdog ticks to sample the live scope.
        time.sleep(0.15)
        self.assertTrue(self.c.call("quit")["ok"])
        end = self.ended(mark)
        self.assertEqual(end["reason"], "quit")
        self.assertEqual(end["launch_id"], reply["launch_id"])
        self.assertGreater(end["memory_peak"], 0)
        record = [e for e in self.sup.events() if e["kind"] == "terminated"][-1]
        self.assertEqual(end["memory_peak"], record["memory_peak"])

    def test_default_is_three_and_a_half_gib(self):
        self.assert_memory_limits(load_supervisor().resolve_memory_max("auto"))

    def test_explicit_one_gib_overrides_the_default(self):
        self.sup.kill()
        self.sup.cmd.extend(["--memory-max", "1G"])
        self.c = self.sup.start()
        self.assert_memory_limits(1073741824)


class MemoryMaxScaling(unittest.TestCase):
    """Dynamic MemoryMax scaling across 2 GB - 32 GB RAM console variants."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load_supervisor()

    def meminfo(self, kb):
        d = tempfile.mkdtemp(prefix="meminfo-")
        self.addCleanup(shutil.rmtree, d, True)
        p = os.path.join(d, "meminfo")
        with open(p, "w") as f:
            f.write(f"MemTotal:       {kb} kB\nMemFree:        262144 kB\n")
        return p

    def test_auto_scales_for_2gb_4gb_8gb_16gb_and_32gb_boards(self):
        resolve = self.mod.resolve_memory_max
        for mib in (512, 1024, 1945, 1967, 2048, 3788, 4096, 8192, 16384, 32768):
            with self.subTest(mib=mib):
                self.assertEqual(resolve("auto", self.meminfo(mib * 1024)), (mib - 512) << 20)
        self.assertEqual(resolve("auto", "/nonexistent/meminfo"), 3758096384)

    def test_explicit_memory_max_overrides_auto(self):
        resolve = self.mod.resolve_memory_max
        two_gb = self.meminfo(1945 * 1024)
        self.assertEqual(resolve("1G", two_gb), 1 << 30)
        self.assertEqual(resolve("768M", two_gb), 768 << 20)
        self.assertEqual(resolve("3.5G", two_gb), 3758096384)
        self.assertEqual(resolve("536870912", two_gb), 536870912)


@unittest.skipUnless(SCOPES, "needs a systemd user manager for scopes (tests/run-scope-tests.sh)")
class TasksMax(Base):
    """A game's scope at its TasksMax: the fake game starts
    threads until the kernel refuses one, then aborts, hangs or plays on.
    Each ends promptly as tasks_max, never as a hang or a plain crash. Real
    scopes, so only in the systemd sim (run-scope-tests.sh). The scope
    holds the fake bwrap and its jail's first process too: the game has two
    tasks fewer than the scope."""
    scope = True
    extra = ("--tasks-max", "12", "--quit-grace", "1.5", "--heartbeat-deadline", "2",
             "--launch-deadline", "10")

    def ended(self, mode, gid=None):
        gid = gid or self.install()
        set_fake_mode(self.root, mode)
        m = self.c.mark()
        r = self.c.call("launch", game=gid)
        self.assertTrue(r.get("ok"), r)
        self.assertTrue(r.get("unit"), r)  # in a scope
        term = self.c.wait_event("terminated", m, 20)
        self.assertIsNotNone(term, self.sup.output())
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))
        evs = self.sup.events()
        launch = [e for e in evs if e["kind"] == "launch"][-1]
        tterm = [e for e in evs if e["kind"] == "terminated"][-1]
        kills = [e for e in evs if e["kind"] == "kill" and e["t"] >= launch["t"]]
        return gid, term, tterm, kills, launch

    def assert_tasks_max(self, gid, term, tterm, kills):
        self.assertEqual(term["reason"], "tasks_max", (term, kills, self.sup.output()))
        self.assertTrue(term["detail"].startswith("a new thread was refused at TasksMax=12"), term)
        self.assertGreaterEqual(tterm["tasks_refused"], 1, tterm)
        self.assertNotIn("hang", [k["reason"] for k in kills])
        g = self.game(gid)
        self.assertEqual((g["state"], self.failures(gid)), ("installed", 1))

    def test_under_the_limit_nothing_happens(self):
        gid = self.install()
        term = self.launch_and_quit(gid, run_for=0.5)
        self.assertEqual(term["reason"], "quit")
        tterm = [e for e in self.sup.events() if e["kind"] == "terminated"][-1]
        self.assertEqual(tterm["tasks_refused"], 0)
        self.assertGreaterEqual(tterm["tasks_peak"], 3)  # bwrap, the jail's first process, the game
        self.assertLessEqual(tterm["tasks_peak"], 12)

    def test_one_that_plays_on_is_ended_with_the_reason(self):
        gid, term, tterm, kills, launch = self.ended("threads_play")
        self.assert_tasks_max(gid, term, tterm, kills)
        self.assertEqual(term["detail"], "a new thread was refused at TasksMax=12")
        self.assertEqual(tterm["tasks_peak"], 12)
        # SIGTERM, so it saved and went, as Quit does; with what the game's
        # threads were doing.
        self.assertEqual([(k["reason"], k["sig"]) for k in kills], [("tasks_max", "SIGTERM")])
        self.assertEqual(len(kills[0]["diagnostics"]["threads"]["each"]), 12 - 2, kills[0])
        self.assertEqual(kills[0]["diagnostics"]["sample_status"], "ready", kills[0])
        first = [e for e in self.sup.events() if e["kind"] == "first_frame"][-1]
        self.assertLess(kills[0]["t"] - first["t"], 2.0)  # frame 30, then within a tick
        self.assertEqual(tterm["rc"], 0)

    def test_one_that_hangs_after_is_killed_with_the_reason(self):
        gid, term, tterm, kills, launch = self.ended("threads_hang")
        self.assert_tasks_max(gid, term, tterm, kills)
        # It ignores SIGTERM in its loop: SIGKILL at --quit-grace, the
        # reason kept; before the heartbeat deadline would have called it a
        # hang, had the watchdog waited for that.
        self.assertEqual([(k["reason"], k["sig"]) for k in kills], [("tasks_max", "SIGTERM"),
                                                                    ("tasks_max", "SIGKILL")])
        self.assertIn("still running 1.5s after SIGTERM", term["detail"])
        self.assertAlmostEqual(kills[1]["t"] - kills[0]["t"], 1.5, delta=0.3)

    def test_one_that_aborts_at_once(self):
        gid, term, tterm, kills, launch = self.ended("threads_abort")
        self.assert_tasks_max(gid, term, tterm, kills)

    def test_one_refused_mid_load_saves_after_the_load(self):
        # Refused a thread with a 3 s load still to go in its frame: the
        # SIGKILL waits for the load as a quit's does, so it saves and goes.
        gid, term, tterm, kills, launch = self.ended("threads_load")
        self.assert_tasks_max(gid, term, tterm, kills)
        self.assertEqual([(k["reason"], k["sig"]) for k in kills], [("tasks_max", "SIGTERM")])
        self.assertEqual(tterm["rc"], 0)
        self.assertGreater(tterm["t"] - kills[0]["t"], 2.5)

    def test_refused_before_its_first_frame(self):
        # Gone within milliseconds of the refusal, often before the
        # watchdog has read the scope: the scope's parent still counts it.
        gid, term, tterm, kills, launch = self.ended("threads_at_start")
        self.assert_tasks_max(gid, term, tterm, kills)
        self.assertEqual([e for e in self.sup.events() if e["kind"] == "first_frame" and e["t"] > launch["t"]], [])

    def test_a_quit_meanwhile_keeps_the_reason(self):
        gid = self.install()
        set_fake_mode(self.root, "threads_hang")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if [e for e in self.sup.events() if e["kind"] == "kill"]:
                break
            time.sleep(0.02)
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.c.wait_event("terminated", m, 10)
        self.assertEqual(term["reason"], "tasks_max", term)
        kills = [e for e in self.sup.events() if e["kind"] == "kill"]
        self.assertEqual([(k["reason"], k["sig"]) for k in kills], [("tasks_max", "SIGTERM"),
                                                                    ("tasks_max", "SIGKILL")])


@unittest.skipUnless(SCOPES and jail_works(), "needs a user manager for scopes, and the real jail")
class TasksMaxJail(Base):
    """The real jail at a TasksMax too low for it: bwrap and its first
    process take two of the scope's tasks, counter one, and the shim's
    control thread or SDL's threads are refused. Ended as tasks_max at once,
    with SIGKILL after --quit-grace if SIGTERM doesn't do it, not as a
    launch_timeout 15 s on."""
    runner = "bwrap"
    scope = True
    limit = "4"

    def setUp(self):
        self.extra = ("--tasks-max", self.limit, "--quit-grace", "1.5")
        super().setUp()
    def test_ended_as_tasks_max(self):
        gid = self.install("counter", program=counter_program())
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        term = self.c.wait_event("terminated", m, 20)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual(term["reason"], "tasks_max", term)
        self.assertTrue(term["detail"].startswith(f"a new thread was refused at TasksMax={self.limit}"), term)
        evs = self.sup.events()
        launch = [e for e in evs if e["kind"] == "launch"][-1]
        kills = [e for e in evs if e["kind"] == "kill"]
        tterm = [e for e in evs if e["kind"] == "terminated"][-1]
        self.assertEqual({k["reason"] for k in kills}, {"tasks_max"}, kills)
        self.assertLess(kills[0]["t"] - launch["t"], 2.0)
        self.assertLess(tterm["t"] - kills[0]["t"], 1.5 + 0.5)
        self.assertEqual(tterm["tasks_peak"], int(self.limit))
        self.assertEqual(self.failures(gid), 1)


class GameStorage(Base):
    def test_profiles_keep_their_own_saves_and_share_game_data(self):
        gid = self.install()
        self.assertEqual(self.launch_and_quit(gid, run_for=0.3)["reason"], "quit")
        first = self.starts()[-1]["binds"]
        original = Path(first["/save"], "save.bin")
        original.write_bytes(b"player one")
        data = Path(first["/data"], "levels")
        data.write_bytes(b"bonus")
        sam = self.c.call("add_profile", name="Sam")["id"]
        self.assertTrue(self.c.call("set_profile", id=sam)["ok"])
        self.assertFalse(self.game(gid)["has_save"])
        self.assertEqual(self.game(gid)["play_count"], 0)
        self.assertEqual(self.launch_and_quit(gid, run_for=0.3)["reason"], "quit")
        second = self.starts()[-1]["binds"]
        self.assertEqual(second["/save"], self.sup.save_path(gid, sam))
        self.assertNotEqual(first["/save"], second["/save"])
        self.assertEqual(first["/data"], second["/data"])
        self.assertEqual(data.read_bytes(), b"bonus")
        self.assertEqual(original.read_bytes(), b"player one")
        clear = self.c.call("clear_save", id=gid)
        self.assertTrue(clear["ok"] and clear["had_save"], clear)
        self.assertEqual(Path(clear["moved_to"], "save.bin").read_bytes(), b"fakesave")
        self.assertFalse(self.game(gid)["has_save"])
        self.assertTrue(self.c.call("set_profile", id="default")["ok"])
        self.assertEqual(original.read_bytes(), b"player one")
        self.assertEqual(self.game(gid)["play_count"], 1)
        self.assertTrue(self.c.call("remove", id=gid)["ok"])
        self.assertFalse(Path(first["/app"]).exists())
        self.assertEqual(self.install(), gid)
        self.assertEqual(original.read_bytes(), b"player one")
        self.assertTrue(self.game(gid)["has_save"])

    def test_shader_cache_is_separate_from_player_saves(self):
        gid = self.install("small", {"save": {"max_bytes": 64 * 1024}})
        set_fake_mode(self.root, "cache")
        self.assertEqual(self.launch_and_quit(gid, run_for=0.4)["reason"], "quit")
        mounts = self.starts()[-1]["binds"]
        database = Path(mounts["/var/cache/mesa"], "mesa_shader_cache_db/part0/mesa_cache.db")
        self.assertEqual(database.stat().st_size, 128 * 1024)
        self.assertEqual(Path(mounts["/var/cache/xdg"], "app.cache").stat().st_size, 64 * 1024)
        self.assertEqual(self.game(gid)["save"]["bytes"], len(b"fakesave"))
        self.assertTrue(self.c.call("remove", id=gid)["ok"])
        self.assertFalse(database.exists())

    def test_oversized_shader_cache_is_evicted_after_quit(self):
        gid = self.install()
        for mode in ("big_cache", "big_xdg_cache"):
            with self.subTest(mode=mode):
                set_fake_mode(self.root, mode)
                self.assertEqual(self.launch_and_quit(gid, run_for=1.1)["reason"], "quit")
                mounts = self.starts()[-1]["binds"]
                self.assertFalse(Path(mounts["/var/cache/mesa"]).exists())
                self.assertFalse(Path(mounts["/var/cache/xdg"]).exists())
                self.assertTrue(self.game(gid)["has_save"])
        set_fake_mode(self.root, "run")
        self.assertEqual(self.launch_and_quit(gid, run_for=0.2)["reason"], "quit")

    def test_download_limit_and_player_recovery_across_relaunch(self):
        gid = self.install(manifest={"internet": True})
        mark = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", mark, 10, state="running"))
        start = self.starts()[-1]
        self.assertEqual(start["env"]["COUCHMIX_DATA_DIR"], "/data")
        self.assertNotIn("/data", start["ro"])
        self.assertIn("--block-fd", start["flags"])
        data = start["binds"]["/data"]
        self.assertEqual(data, os.path.join(self.root, "data", "dev", "game"))
        self.assertTrue(self.c.call("home")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", mark, 10, state="paused"))
        self.assertEqual(self.c.call("set_internet", id=gid, enabled=False)["error"], "running")
        self.assertEqual(self.c.call("clear_data", id=gid)["error"], "running")
        self.assertTrue(self.c.call("resume")["ok"])
        # A sparse file exercises the real watchdog without filling the test volume.
        with open(os.path.join(data, "large.pack"), "wb") as f:
            f.truncate(int(start["env"]["COUCHMIX_DATA_MAX"]) + 1)
        self.assertEqual(self.ended(mark)["reason"], "data_too_large")
        self.assertTrue(self.game(gid)["has_data"])
        self.assertEqual(self.c.call("launch", game=gid)["reason"], "data_too_large")
        self.assertTrue(self.c.call("clear_data", id=gid)["ok"])
        self.assertTrue(self.c.call("set_internet", id=gid, enabled=False)["ok"])
        self.assertEqual(self.launch_and_quit(gid, 0.1)["reason"], "quit")
        offline = self.starts()[-1]
        self.assertIn("--unshare-net", offline["flags"])
        self.assertNotIn("--block-fd", offline["flags"])
        self.assertEqual(os.listdir(offline["binds"]["/data"]), [])



class Launch(Base):
    """A game in its jail, with the fake bwrap: what it's given, the shim's
    lines, the save watcher, and how it ends."""

    def test_launch_by_id_runs_the_tree_in_its_jail(self):
        gid = self.install()
        m = self.c.mark()
        term = self.launch_and_quit(gid, run_for=0.8)
        self.assertEqual((term["reason"], term["game"]), ("quit", gid))
        [a] = self.starts()
        self.assertEqual((a["binds"]["/app"], a["binds"]["/save"]), (os.path.join(self.sup.dirs["dev"], "game"), self.sup.save_path(gid)))
        self.assertIn("/app", a["ro"])
        self.assertNotIn("/save", a["ro"])
        self.assertEqual(a["cmd"], ["/app/bin/game"])
        for flag in ("--unshare-user", "--unshare-pid", "--unshare-net", "--clearenv"):
            self.assertIn(flag, a["flags"])
        self.assertNotIn("--die-with-parent", a["flags"])  # it outlives a supervisor's crash
        env = a["env"]
        self.assertEqual((env["HOME"], env["COUCHMIX_SAVE_DIR"]), ("/save", "/save"))
        self.assertNotIn("COUCHMIX_SAVE_MAX", env)
        self.assertIn("COUCHMIX_HEARTBEAT_FD", env)
        self.assertIn("COUCHMIX_CONTROL_FD", env)
        self.assertEqual(env["SDL_AUDIODRIVER"], "dummy")  # --game-env
        # Its I line: loaded, which the launcher clears its window on.
        loaded = self.c.events("loaded", m, game=gid)
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["game"], gid)
        # The fake saved at frame 5 (a temp file renamed over save.bin): the
        # watcher's one saved event, once it had settled.
        self.assertEqual(self.read(self.save_file(gid)), b"fakesave")
        saved = self.c.events("saved", m, game=gid)
        self.assertEqual([e["game"] for e in saved], [gid])
        logged = [e for e in self.sup.events() if e["kind"] == "saved"]
        self.assertEqual([e["bytes"] for e in logged], [len(b"fakesave")])
        g = self.game(gid)
        self.assertEqual(g["save"]["state"], "saved")
        self.assertTrue(g["last_played"])
        self.assertEqual(g["play_count"], 1)
        launch = [e for e in self.sup.events() if e["kind"] == "launch"][-1]
        self.assertEqual(launch["save"], self.sup.save_path(gid))

    def test_a_save_as_it_quits_is_said_too(self):
        """Most games save as they quit (SDL's quit, from the SIGTERM), and
        that save is said too: a saved event once the game has gone, before
        the next launch."""
        gid = self.install()
        set_fake_mode(self.root, "save_on_quit")
        m = self.c.mark()
        self.assertEqual(self.launch_and_quit(gid, run_for=0.5)["reason"], "quit")
        self.assertEqual(self.read(self.save_file(gid)), b"quitsave")
        self.assertIsNotNone(self.c.wait_event("saved", m, 3, game=gid), self.sup.output())
        self.assertEqual([e["bytes"] for e in self.sup.events() if e["kind"] == "saved"], [len(b"quitsave")])
        # And not again: the next game starts from that save, unchanged.
        set_fake_mode(self.root, "no_save")
        m = self.c.mark()
        self.launch_and_quit(gid, run_for=0.3)
        time.sleep(0.6)
        self.assertEqual(self.c.events("saved", m), [])

    def drawn_events(self):
        return [(e["width"], e["height"]) for e in self.sup.events() if e["kind"] == "drawn"]

    def test_the_size_the_game_draws_at(self):
        """The shim's D line: the size of the game's buffers, in status at
        once and in events.jsonl as "drawn" when it changes, once a second
        at most (the game holds the fd and could send nothing else): a
        change inside the second is written a second after the last, while
        the game runs. Not a frame, and one that isn't numbers is
        skipped."""
        gid = self.install()
        set_fake_mode(self.root, "drawn")
        m = self.c.mark()
        self.c.call("launch", game=gid)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.5)
        self.assertEqual(self.c.call("status")["drawn"], [1280, 720])
        deadline = time.monotonic() + 5
        while self.drawn_events() != [(1920, 1080), (1280, 720)] and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(self.drawn_events(), [(1920, 1080), (1280, 720)])
        self.assertEqual(self.c.call("status")["state"], "running")
        evs = self.sup.events()
        first, second = [e for e in evs if e["kind"] == "drawn"]
        self.assertGreater(second["t"] - first["t"], 0.99)
        self.assertLess(first["runner_us"], second["runner_us"])
        self.c.call("quit")
        self.ended(m)
        self.assertIsNone(self.c.call("status")["drawn"])
        evs = self.sup.events()
        self.assertEqual(self.drawn_events(), [(1920, 1080), (1280, 720)])
        with open([e for e in evs if e["kind"] == "launch"][-1]["frames"]) as f:
            frames = [int(line.split()[0]) for line in f if line.strip()]
        self.assertEqual(frames, list(range(1, len(frames) + 1)))
        self.assertGreater(len(frames), 5)

    def test_the_last_size_a_game_draws_at_is_written_as_it_ends(self):
        """A change inside the second, and then the game ends: the size
        it last drew at is in events.jsonl before terminated."""
        gid = self.install()
        set_fake_mode(self.root, "drawn_exit")
        m = self.c.mark()
        self.c.call("launch", game=gid)
        self.ended(m)
        kinds = [(e["kind"], e.get("width")) for e in self.sup.events() if e["kind"] in ("drawn", "terminated")]
        self.assertEqual(kinds, [("drawn", 1920), ("drawn", 1280), ("terminated", None)])

    def test_the_pidfile_and_the_game_pid(self):
        """bwrap's pid, its unit, the game's pid and the jail's first
        process, as reap_stale reads them; gone with the game."""
        gid = self.install()
        m = self.c.mark()
        r = self.c.call("launch", game=gid)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("game") and time.monotonic() < deadline:
            time.sleep(0.05)
        [pids] = fake_pids(self.root)
        self.assertEqual(self.sup.pidfile(), {"bwrap": r["pid"], "unit": None, "game": pids["game"],
                                              "jail": pids["jail"]})
        self.assertEqual(self.c.call("status")["pid"], r["pid"])
        ev = [e for e in self.sup.events() if e["kind"] == "game_pid"][-1]
        self.assertEqual((ev["pid"], ev["jail_pid"]), (pids["game"], pids["jail"]))
        self.c.call("quit")
        self.ended(m)
        self.assertIsNone(self.sup.pidfile())

    def test_a_kill_takes_the_whole_jail(self):
        gid = self.install()
        set_fake_mode(self.root, "stall_deaf")
        m = self.c.mark()
        r = self.c.call("launch", game=gid)
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="launching"))
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("jail") and time.monotonic() < deadline:
            time.sleep(0.05)
        [pids] = fake_pids(self.root)
        # B on the starting screen: deaf to SIGTERM, it gets SIGKILL at
        # --quit-grace.
        self.assertTrue(self.c.call("quit")["cancelled"])
        self.assertEqual(self.ended(m)["reason"], "cancelled")
        self.assertEqual([k["sig"] for k in self.sup.events() if k["kind"] == "kill"], ["SIGTERM", "SIGKILL"])
        deadline = time.monotonic() + 3
        while any(alive(p) for p in (r["pid"], pids["jail"], pids["game"])) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual([p for p in (r["pid"], pids["jail"], pids["game"]) if alive(p)], [])

    def test_bwrap_killed_alone_takes_its_jail_with_it(self):
        """bwrap gone by itself (killed, as the OOM killer might) leaves its
        jail's first process and the game running, without a supervisor
        that knows them: they go with it."""
        gid = self.install()
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("game") and time.monotonic() < deadline:
            time.sleep(0.05)
        left = self.sup.pidfile()
        os.kill(left["bwrap"], signal.SIGKILL)
        self.assertEqual(self.ended(m)["detail"], "signal SIGKILL")
        deadline = time.monotonic() + 3
        while any(alive(p) for p in (left["jail"], left["game"])) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual([p for p in (left["jail"], left["game"]) if alive(p)], [])

    def test_recently_played_first(self):
        a = self.install()
        b = self.install("other")
        self.launch_and_quit(a, run_for=0.2)
        self.assertEqual([g["id"] for g in self.c.call("library")["games"]], [a, b])
        self.launch_and_quit(b, run_for=0.2)
        self.assertEqual([g["id"] for g in self.c.call("library")["games"]], [b, a])

    def test_a_jail_that_couldnt_be_built(self):
        """bwrap's own failure, before any game: jail_failed, from its line
        in the run log. The console's trouble, not the cart's: it isn't
        made unplayable, nor counted towards repeated failures, however
        many times it happens."""
        gid = self.install()
        set_fake_mode(self.root, "jail_failed")
        for _ in range(4):  # one more than --max-failures
            m = self.c.mark()
            self.assertTrue(self.c.call("launch", game=gid)["ok"])
            term = self.ended(m)
            self.assertEqual((term["reason"], term["detail"]),
                             ("jail_failed", "the jail couldn't be set up: Creating new namespace failed: "
                                             "Operation not permitted"))
        g = self.game(gid)
        self.assertEqual(g["state"], "installed")
        self.assertEqual(self.failures(gid), 0)
        self.assertEqual([e["consecutive_failures"] for e in self.sup.events() if e["kind"] == "terminated"],
                         [0] * 4)
        set_fake_mode(self.root, "run")
        self.assertEqual(self.launch_and_quit(gid, 0.2)["reason"], "quit")

    def test_the_loaders_line_after_the_first_frame_is_a_crash(self):
        gid = self.install()
        set_fake_mode(self.root, "crash_after_log")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        term = self.ended(m)
        self.assertEqual((term["reason"], term["detail"]), ("crashed", "exit code 127"))
        self.assertEqual(self.game(gid)["state"], "installed")

    def test_a_crash_is_its_signal_and_counts(self):
        gid = self.install()
        set_fake_mode(self.root, "crash")
        for _ in range(3):
            m = self.c.mark()
            self.c.call("launch", game=gid)
            term = self.ended(m)
            self.assertEqual((term["reason"], term["detail"]), ("crashed", "signal SIGSEGV"))
        self.assertEqual([e["rc"] for e in self.sup.events() if e["kind"] == "terminated"], [128 + 11] * 3)
        r = self.c.call("launch", game=gid)
        self.assertEqual(r["reason"], "repeated_failures")
        self.c.call("reset_failures", game=gid)
        set_fake_mode(self.root, "run")
        self.assertEqual(self.launch_and_quit(gid, 0.2)["reason"], "quit")

    def test_a_game_that_exits_on_its_own(self):
        gid = self.install()
        set_fake_mode(self.root, "exit_early")
        m = self.c.mark()
        launch = self.c.call("launch", game=gid)
        self.assertTrue(launch["ok"])
        term = self.ended(m)
        self.assertEqual((term["reason"], term["detail"]), ("exited", None))
        self.assertEqual(term["launch_id"], launch["launch_id"])
        self.assertIsNone(term["memory_peak"])  # This test runs without a game scope.
        self.assertEqual(self.failures(gid), 0)

    def test_large_save_survives_quit_despite_legacy_manifest(self):
        gid = self.install("small", {"save": {"max_bytes": 0}, "exec": ["bin/game"]})
        set_fake_mode(self.root, "big_save")
        self.assertEqual(self.launch_and_quit(gid, run_for=1.1)["reason"], "quit")
        self.assertEqual(Path(self.sup.save_path(gid), "huge.bin").stat().st_size, 257 << 20)

    def test_many_save_files_survive_quit(self):
        gid = self.install()
        set_fake_mode(self.root, "many_saves")
        mark = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        last = Path(self.sup.save_path(gid), "many", "10000")
        deadline = time.monotonic() + 20
        while not last.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(last.exists())
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(mark, timeout=20)["reason"], "quit")

    def test_cant_remove_or_clear_a_running_game(self):
        gid = self.install()
        m = self.c.mark()
        self.c.call("launch", game=gid)
        self.c.wait_event("state", m, 20, state="running")
        for cmd in ("remove", "clear_save"):
            r = self.c.call(cmd, id=gid)
            self.assertEqual((r["ok"], r["error"]), (False, "running"), cmd)
        self.c.call("quit")
        self.c.wait_event("state", m, 15, state="idle")
        self.assertTrue(self.c.call("remove", id=gid)["ok"])


class SaveSync(Base):
    """Saves made durable by the supervisor (SDL games and Defold's
    sys.save don't fsync them): a save
    that settles is fsynced file by file, then its directories, on a
    thread beside the save watcher's (sync_loop), never the game's, the
    loop's or the watcher's; one written as the game quits is synced before
    terminated says it's over, but no longer than --save-sync-wait, which
    here is past both --quit-grace and the heartbeat's deadline: a game
    that has gone is left alone while it waits. COUCHMIX_TEST_FSYNC_LOG
    says what was synced, and COUCHMIX_TEST_FSYNC_GATE holds every fsync,
    as a card behind a big writeback does."""
    extra = ("--save-sync-wait", "3", "--quit-grace", "1.0", "--heartbeat-deadline", "1.0")

    def sup_env(self):
        self.gate = os.path.join(self.root, "fsync-gate")
        self.fsync_log = os.path.join(self.root, "fsync.jsonl")
        self.eio = os.path.join(self.root, "fsync-eio")
        return {"COUCHMIX_TEST_FSYNC_GATE": self.gate, "COUCHMIX_TEST_FSYNC_LOG": self.fsync_log,
                "COUCHMIX_TEST_FSYNC_EIO": self.eio}

    def tearDown(self):
        if os.path.exists(self.gate):
            os.remove(self.gate)
        super().tearDown()

    def synced(self):
        try:
            with open(self.fsync_log) as f:
                return [json.loads(line) for line in f]
        except FileNotFoundError:
            return []

    def wait_kind(self, kind, timeout=10, **match):
        deadline = time.monotonic() + timeout
        while True:
            found = [e for e in self.sup.events() if e["kind"] == kind
                     and all(e.get(k) == v for k, v in match.items())]
            if found or time.monotonic() > deadline:
                return found
            time.sleep(0.05)

    def kills(self):
        return [(e["reason"], e["sig"]) for e in self.sup.events() if e["kind"] == "kill"]

    def frame_now(self, gid):
        frames = next(e["frames"] for e in self.sup.events() if e["kind"] == "launch" and e["game"] == gid)
        with open(frames) as f:
            return int(f.read().split()[-2])

    def test_a_settled_save_is_synced_file_then_directories(self):
        gid = self.install()
        save_dir = self.sup.save_path(gid)
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("saved", m, 20), self.sup.output())
        [ev] = self.wait_kind("save_synced", game=gid)
        # Every directory entry from this save up to the store root must survive a power cut.
        parents = [save_dir]
        while parents[-1] != self.root:
            parents.append(os.path.dirname(parents[-1]))
        self.assertEqual((ev["files"], ev["dirs"]), (1, len(parents)), ev)
        paths = [e["path"] for e in self.synced()]
        want = [os.path.join(save_dir, "save.bin"), *parents]
        self.assertEqual([p for p in paths if p in want], want, paths)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        # Nothing new as it quit: nothing more synced.
        self.assertEqual(len(self.wait_kind("save_synced", 0.5, game=gid)), 1)

    def test_a_save_written_as_it_quits_is_synced_before_terminated(self):
        set_fake_mode(self.root, "save_on_quit")
        gid = self.install()
        save = os.path.join(self.sup.save_path(gid), "save.bin")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.5)
        self.assertEqual(self.wait_kind("save_synced", 0.3, game=gid), [], "it saves only as it quits")
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        evs = self.sup.events()
        [synced] = [e for e in evs if e["kind"] == "save_synced"]
        [term] = [e for e in evs if e["kind"] == "terminated"]
        self.assertLess(synced["t"], term["t"])
        self.assertIn(save, [e["path"] for e in self.synced() if e["t"] <= term["t"]])
        self.assertEqual(self.read(save), b"quitsave")

    def test_a_stalled_sync_holds_neither_the_game_nor_the_console(self):
        gid = self.install()
        open(self.gate, "w").close()
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("saved", m, 20), self.sup.output())
        time.sleep(0.3)
        # The sync waits for the card; the game plays on, pauses and
        # resumes, and the commands are answered at once.
        before = self.frame_now(gid)
        took = []
        for cmd in ("status", "home", "status", "resume", "status"):
            t = time.monotonic()
            self.assertTrue(self.c.call(cmd, timeout=5)["ok"], cmd)
            took.append(time.monotonic() - t)
            time.sleep(0.4)
        time.sleep(0.5)
        self.assertGreater(self.frame_now(gid), before + 30, "frames went on while the sync waited")
        self.assertLess(max(took), 0.5, took)
        self.assertEqual(self.wait_kind("save_synced", 0, game=gid), [])
        self.assertEqual([e["kind"] for e in self.sup.events() if e["kind"] in ("runner_suspended", "runner_resumed")],
                         ["runner_suspended", "runner_resumed"])
        # The quit: terminated waits for the sync, up to --save-sync-wait.
        # The game went at once; the wait outlasts --quit-grace, and it's
        # still a quit: no SIGKILL, no quit_timeout, nothing counted. The
        # quit's within_s has the wait in it (couchmix-system's power-off
        # waits that long for terminated).
        r = self.c.call("quit")
        self.assertTrue(30.0 + 3.0 - 0.5 <= r["within_s"] <= 30.0 + 3.0, r)  # a load it may yet start, and the wait
        self.assertEqual(self.ended(m, timeout=15)["reason"], "quit")
        evs = self.sup.events()
        [term] = [e for e in evs if e["kind"] == "terminated"]
        self.assertEqual((term["reason"], term["consecutive_failures"]), ("quit", 0), term)
        self.assertEqual(self.kills(), [("quit", "SIGTERM")])
        [kill] = [e for e in evs if e["kind"] == "kill"]
        self.assertLessEqual(term["t"] - kill["t"], r["within_s"])
        [late] = [e for e in evs if e["kind"] == "save_sync_late"]
        self.assertAlmostEqual(late["waited"], 3, delta=0.3)
        os.remove(self.gate)
        [ev] = self.wait_kind("save_synced", 5, game=gid)
        self.assertEqual(ev["files"], 1)
        self.assertGreater(ev["s"], 3)

    def test_a_sync_the_card_fails_is_said_and_done_again(self):
        """An fsync that fails (EIO, a failing card) is save_sync_failed,
        not lost; what it covered is synced again at the next sync, here
        the last, as the game quits."""
        gid = self.install()
        with open(self.eio, "w") as f:
            f.write(self.sup.save_path(gid))
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        [failed] = self.wait_kind("save_sync_failed", 20, game=gid)
        self.assertIn("Input/output error", failed["error"])
        self.assertEqual(self.wait_kind("save_synced", 0, game=gid), [])
        os.remove(self.eio)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        [ev] = self.wait_kind("save_synced", 2, game=gid)
        self.assertEqual(ev["files"], 1)

    def test_a_game_that_quits_itself_while_its_sync_waits(self):
        """Its own Quit (exit_early, at frame 12, after its save at frame
        5) while that save's sync waits for the card: it's still the
        console's game until the sync is done or --save-sync-wait is up,
        but gone. Past the heartbeat's deadline it isn't a hang; Home
        doesn't pause it; a Close game changes nothing; no signal goes to
        its reaped pids. It exited, and it isn't a failure."""
        set_fake_mode(self.root, "exit_early")
        gid = self.install()
        open(self.gate, "w").close()
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("saved", m, 20), self.sup.output())
        deadline = time.monotonic() + 10
        while not fake_pids(self.root) and time.monotonic() < deadline:
            time.sleep(0.02)
        [pids] = fake_pids(self.root)
        while time.monotonic() < deadline:
            try:
                os.kill(pids["jail"], 0)
            except ProcessLookupError:
                break  # the jail has gone: bwrap's exit is moments away
            time.sleep(0.02)
        time.sleep(1.5)  # past --heartbeat-deadline, inside --save-sync-wait
        self.assertEqual([e["kind"] for e in self.sup.events() if e["kind"] in ("kill", "terminated")], [])
        r = self.c.call("home")
        self.assertEqual((r["ok"], r.get("error")), (False, "the game has ended"), r)
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(m, timeout=10)["reason"], "exited")
        [term] = [e for e in self.sup.events() if e["kind"] == "terminated"]
        self.assertEqual((term["reason"], term["rc"], term["consecutive_failures"]), ("exited", 0, 0), term)
        self.assertEqual(self.kills(), [])
        self.assertEqual([e["kind"] for e in self.sup.events() if e["kind"] in ("pause", "save_sync_late")],
                         ["save_sync_late"])
        self.assertEqual(self.failures(gid), 0)


    def test_large_save_while_an_earlier_sync_waits(self):
        set_fake_mode(self.root, "big_save_late")
        gid = self.install()
        open(self.gate, "w").close()
        mark = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("saved", mark, 20), self.sup.output())
        later = self.c.mark()
        self.assertIsNotNone(self.c.wait_event("saved", later, 20), self.sup.output())
        self.assertEqual(self.wait_kind("save_synced", 0, game=gid), [])
        os.remove(self.gate)
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(mark)["reason"], "quit")
        self.assertEqual(Path(self.sup.save_path(gid), "huge.bin").stat().st_size, 257 << 20)


class Pause(Base):
    """Home and Resume: S and R go to the shim's control pipe, and the
    paused game waits for resume; the SIGSTOP fallback stops
    bwrap's whole process group, the jail in it."""
    extra = ("--heartbeat-deadline", "1.0")

    def running(self):
        gid = self.install()
        m = self.c.mark()
        r = self.c.call("launch", game=gid)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.3)
        return m, r["pid"]

    def test_coop_pauses_through_the_control_pipe(self):
        m, _ = self.running()
        self.assertTrue(self.c.call("home")["ok"])
        time.sleep(2.5)  # past the heartbeat deadline while paused
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "paused")
        evs = self.sup.events()
        sus = [e for e in evs if e["kind"] == "runner_suspended"]
        self.assertEqual(len(sus), 1, evs)
        frames = next(e["frames"] for e in self.sup.events() if e["kind"] == "launch")
        with open(frames) as f:
            last = int(f.read().split()[-2])
        self.assertEqual(sus[0]["frame"], last, "it stopped at the frame it was on")
        self.assertTrue(self.c.call("resume")["ok"])
        deadline = time.monotonic() + 3
        while not [e for e in self.sup.events() if e["kind"] == "runner_resumed"] and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual([e["frame"] for e in self.sup.events() if e["kind"] == "runner_resumed"], [last])
        time.sleep(0.5)
        with open(frames) as f:
            self.assertGreater(int(f.read().split()[-2]), last, "frames again")
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")

    def test_a_slow_frame_past_fallback_triggers_sigstop_not_hang(self):
        # slow_present takes 1.8 s before sending S, past --coop-pause-fallback
        # (0.3 s): Home escalates to SIGSTOP instead of killing the game.
        set_fake_mode(self.root, "slow_present")
        m, bwrap = self.running()
        [pids] = fake_pids(self.root)
        everyone = (bwrap, pids["jail"], pids["game"])
        self.assertTrue(self.c.call("home")["ok"])
        deadline = time.monotonic() + 3
        while not [e for e in self.sup.events() if e["kind"] == "pause_fallback"] and time.monotonic() < deadline:
            time.sleep(0.05)
        fb = [e for e in self.sup.events() if e["kind"] == "pause_fallback"]
        self.assertEqual(len(fb), 1, self.sup.events())
        self.assertEqual(fb[0]["mode"], "sigstop")
        if os.path.isdir("/proc"):
            self.assertEqual([proc_state(p) for p in everyone], ["T"] * 3)
        time.sleep(1.5)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual([e for e in self.sup.events() if e["kind"] == "kill"], [])
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(0.5)
        if os.path.isdir("/proc"):
            self.assertNotIn("T", [proc_state(p) for p in everyone])
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")


class SlowPauseCheckpoint(Base):
    """A coop pause whose slow frame finishes within --coop-pause-fallback
    stays cooperative (no SIGSTOP fallback), and once stopped a paused game is
    never killed for silence on its heartbeat fd."""
    extra = ("--heartbeat-deadline", "1.0", "--coop-pause-fallback", "2.5")

    def paused(self, mode):
        set_fake_mode(self.root, mode)
        gid = self.install()
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.3)
        self.assertTrue(self.c.call("home")["ok"])
        return m

    def kind(self, kind):
        return [e for e in self.sup.events() if e["kind"] == kind]

    def test_a_slow_frame_within_fallback_stays_coop(self):
        m = self.paused("slow_present")
        deadline = time.monotonic() + 5
        while not self.kind("runner_suspended") and not self.kind("kill") and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.kind("kill"), [], "killed in its slow frame")
        self.assertEqual(self.kind("pause_fallback"), [], "fell back to SIGSTOP before deadline")
        [sus] = self.kind("runner_suspended")
        [pause] = self.kind("pause")
        self.assertGreater(sus["t"] - pause["t"], 1.7, "the slow frame outlasted the heartbeat's deadline")
        time.sleep(1.5)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "paused")
        self.assertEqual(self.kind("kill"), [])
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(0.5)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")

    def test_once_stopped_silence_while_paused_is_not_a_hang(self):
        # Its S, then nothing (and stuck_paused ignores Q/SIGTERM too):
        # cooperatively suspended, so no SIGSTOP fallback and no runtime/paused
        # hang kill, and Close game escalates to quit_timeout.
        m = self.paused("stuck_paused")
        deadline = time.monotonic() + 3
        while not self.kind("runner_suspended") and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(len(self.kind("runner_suspended")), 1)
        time.sleep(2.5)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "paused")
        self.assertEqual(self.kind("kill"), [])
        self.assertEqual(self.kind("pause_fallback"), [])
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit_timeout")


class CoopPauseFallback(Base):
    """End-to-end verification of console-style Home + SIGSTOP fallback on a
    frozen game."""
    extra = ("--heartbeat-deadline", "0.8", "--coop-pause-fallback", "0.25", "--quit-grace", "0.8")

    def launch_mode(self, mode):
        set_fake_mode(self.root, mode)
        gid = self.install()
        m = self.c.mark()
        r = self.c.call("launch", game=gid)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        return m, gid, r["pid"]

    def test_frozen_running_game_is_not_killed_and_home_resume_quit_work_via_sigstop_fallback(self):
        # (a) Running game silent for >2s (spin stops presenting after 30 frames ~0.5s) is NOT killed.
        m, gid, bwrap = self.launch_mode("spin")
        time.sleep(2.8)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "running")
        self.assertEqual([e for e in self.sup.events() if e["kind"] == "kill"], [])

        # (b) Pressing home() on the frozen game in coop mode triggers SIGSTOP after --coop-pause-fallback.
        [pids] = fake_pids(self.root)
        everyone = (bwrap, pids["jail"], pids["game"])
        self.assertTrue(self.c.call("home")["ok"])
        deadline = time.monotonic() + 3
        while not [e for e in self.sup.events() if e["kind"] == "pause_fallback"] and time.monotonic() < deadline:
            time.sleep(0.05)
        fb = [e for e in self.sup.events() if e["kind"] == "pause_fallback"]
        self.assertEqual(len(fb), 1, self.sup.events())
        self.assertEqual(fb[0]["mode"], "sigstop")
        self.assertGreaterEqual(fb[0]["waited"], 0.25)
        if os.path.isdir("/proc"):
            self.assertEqual([proc_state(p) for p in everyone], ["T"] * 3)

        # (c) resume() after sigstop_fallback sends SIGCONT and resumes execution.
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(0.2)
        self.assertEqual(self.c.call("status")["state"], "running")
        if os.path.isdir("/proc"):
            self.assertNotIn("T", [proc_state(p) for p in everyone])

        # (d) Home again -> sigstop_fallback -> quit() on frozen game escalates cleanly to quit_timeout (SIGKILL).
        self.assertTrue(self.c.call("home")["ok"])
        deadline = time.monotonic() + 3
        while len([e for e in self.sup.events() if e["kind"] == "pause_fallback"]) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(len([e for e in self.sup.events() if e["kind"] == "pause_fallback"]), 2)
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.ended(m)
        self.assertEqual(term["reason"], "quit_timeout", term)
        kills = [e for e in self.sup.events() if e["kind"] == "kill"]
        self.assertEqual([(k["reason"], k["sig"]) for k in kills],
                         [("quit", "SIGTERM"), ("quit_timeout", "SIGKILL")])

    def test_responsive_coop_game_does_not_trigger_sigstop_fallback(self):
        # (e) Responsive coop game sends S before --coop-pause-fallback and never gets SIGSTOP.
        m, _, bwrap = self.launch_mode("normal")
        time.sleep(0.2)
        [pids] = fake_pids(self.root)
        everyone = (bwrap, pids["jail"], pids["game"])
        self.assertTrue(self.c.call("home")["ok"])
        time.sleep(0.6)  # > 2x --coop-pause-fallback
        self.assertEqual([e for e in self.sup.events() if e["kind"] == "pause_fallback"], [])
        self.assertEqual(len([e for e in self.sup.events() if e["kind"] == "runner_suspended"]), 1)
        if os.path.isdir("/proc"):
            self.assertNotIn("T", [proc_state(p) for p in everyone])
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(0.2)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")


class CloseFirst(Base):
    """A quit for a game with no SIGTERM handler (GLFW has
    none, so Defold's engine dies of SIGTERM unsaved): its window is closed
    instead, through wlrctl (the kit's, which tells the fake game), then
    the Q goes, and it saves and goes as on any close. It has the whole
    --quit-grace (the console's 3 s here), and SIGKILL after is still a
    quit. A game that handles SIGTERM, as SDL's does, gets it as before,
    and so does one with no window yet, or whose close wlrctl can't send."""
    extra = ("--focus", "wlrctl", "--quit-grace", "3", "--heartbeat-deadline", "1.0")

    def sup_env(self):
        return {"PATH": fake_wlrctl(self.root) + os.pathsep + os.environ.get("PATH", "")}

    def kills(self):
        return [e for e in self.sup.events() if e["kind"] == "kill"]

    def closes(self):
        return [e["ok"] for e in self.sup.events() if e["kind"] == "close"]

    def q_came(self):
        """What the fake game saw as the Q came: its window "closed", or
        still "open"; None if it was gone before it read the Q."""
        try:
            with open(os.path.join(self.root, "fake-q")) as f:
                return f.read()
        except FileNotFoundError:
            return None

    def running(self, mode):
        gid = self.install()
        set_fake_mode(self.root, mode)
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.3)
        return gid, m

    def test_its_window_is_closed_and_it_saves(self):
        gid, m = self.running("glfw")
        t = time.monotonic()
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(m)["reason"], "quit")
        self.assertEqual(self.read(self.save_file(gid)), b"closesave")
        kills = self.kills()
        self.assertEqual([(k["reason"], k["sig"]) for k in kills], [("quit", "close")])
        self.assertLess(kills[0]["t"] - t, 0.5)
        self.assertEqual(self.closes(), [True])
        self.assertIn("toplevel close app_id:couchmix-game", fake_wlrctl_calls(self.root))
        self.assertIn(self.q_came(), ("closed", None))
        time.sleep(1.0)
        self.assertEqual(len(self.kills()), 1)
        self.assertEqual(self.failures(gid), 0)

    def test_a_slow_save_has_the_whole_quit_grace(self):
        """2.4 s to save after its close: past what --close-grace was (2 s,
        then a SIGTERM that killed it mid-save), within --quit-grace."""
        gid, m = self.running("glfw_slow")
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.ended(m)
        self.assertEqual((term["reason"], term["detail"]), ("quit", None))
        self.assertEqual(self.read(self.save_file(gid)), b"closesave")
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("quit", "close")])

    def test_one_that_takes_no_notice_is_killed_at_the_quit_grace_as_a_quit(self):
        gid, m = self.running("glfw_deaf")
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.ended(m)
        self.assertEqual((term["reason"], term["detail"]), ("quit", "did not close within 3.0s"))
        kills = self.kills()
        self.assertEqual([(k["reason"], k["sig"]) for k in kills], [("quit", "close"), ("quit", "SIGKILL")])
        self.assertEqual(kills[1]["detail"], "did not close within 3.0s")
        self.assertIn("threads", kills[1]["diagnostics"])  # where it was, as for any kill of a game that's stuck
        self.assertGreater(kills[1]["t"] - kills[0]["t"], 2.9)
        self.assertLess(kills[1]["t"] - kills[0]["t"], 3.6)
        self.assertFalse(os.path.exists(self.save_file(gid)), "it took no notice")
        self.assertEqual(self.failures(gid), 0)

    def test_a_load_puts_the_kill_off(self):
        """Closed as a 5 s load starts, which it sees once the load is done,
        past --quit-grace: the load's moving bytes put the SIGKILL off, as
        for a SIGTERMed game (quit_by)."""
        gid, m = self.running("glfw_load")
        deadline = time.monotonic() + 5
        while not [e for e in self.sup.events() if e["kind"] == "loading"] and time.monotonic() < deadline:
            time.sleep(0.05)
        t = time.monotonic()
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.ended(m, 15)
        self.assertGreater(time.monotonic() - t, 3.5)
        self.assertEqual((term["reason"], term["detail"]), ("quit", None))
        self.assertEqual(self.read(self.save_file(gid)), b"closesave")
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("quit", "close")])

    def test_a_wlrctl_that_hangs_is_given_up_for_sigterm(self):
        """No answer from wlrctl in a second: the close didn't go, and the
        game gets SIGTERM, with the Q, as before."""
        gid, m = self.running("glfw")
        open(os.path.join(self.root, "fake-wlrctl-hang"), "w").close()
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(m)["reason"], "quit")
        closes = [e for e in self.sup.events() if e["kind"] == "close"]
        self.assertEqual([c["ok"] for c in closes], [False])
        self.assertTrue(1.0 <= closes[0]["took"] < 1.5, closes[0])
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("quit", "SIGTERM")])
        self.assertFalse(os.path.exists(self.save_file(gid)), "SIGTERM killed it")

    def test_a_game_that_handles_sigterm_gets_it_as_before(self):
        gid, m = self.running("save_on_quit")
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(m)["reason"], "quit")
        self.assertEqual(self.read(self.save_file(gid)), b"quitsave")
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("quit", "SIGTERM")])
        self.assertEqual(self.closes(), [])
        self.assertEqual([c for c in fake_wlrctl_calls(self.root) if "close" in c], [])

    def test_one_with_no_window_yet_gets_sigterm_at_once(self):
        """A cancel before the first frame: nothing to close (wlrctl finds
        no window), so SIGTERM, which kills it at once, as before."""
        gid = self.install()
        set_fake_mode(self.root, "stall")  # no SIGTERM handler, and no frame
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="launching"))
        time.sleep(0.5)
        t = time.monotonic()
        self.assertTrue(self.c.call("quit").get("cancelled"))
        self.assertEqual(self.ended(m)["reason"], "cancelled")
        self.assertLess(time.monotonic() - t, 0.7)
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("cancelled", "SIGTERM")])
        self.assertEqual(self.closes(), [False])

    def test_a_paused_one_lets_go_and_closes(self):
        gid, m = self.running("glfw")
        self.assertTrue(self.c.call("home")["ok"])
        time.sleep(0.5)
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.ended(m)["reason"], "quit")
        self.assertEqual(self.read(self.save_file(gid)), b"closesave")
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("quit", "close")])
        self.assertEqual(self.q_came(), "closed", "the Q, which lets it go, after the close")

    def test_a_second_quit_leaves_a_closing_game_to_save(self):
        """Close game, then another quit while the game, its window already
        down, still saves (the power button, the dev tool): wlrctl would
        find no window, and the SIGTERM after it kill the game mid-save.
        It's closing already; the second quit leaves it to."""
        gid, m = self.running("glfw_gone")
        self.assertTrue(self.c.call("quit")["ok"])
        time.sleep(0.5)  # closed, and its window gone
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.ended(m)
        self.assertEqual((term["reason"], term["detail"]), ("quit", None))
        self.assertEqual(self.read(self.save_file(gid)), b"closesave")
        self.assertEqual([(k["reason"], k["sig"]) for k in self.kills()], [("quit", "close"), ("quit", "close")])
        self.assertEqual(self.closes(), [True])
        self.assertEqual(self.failures(gid), 0)


class LaunchDeadline(Base):
    """A game that never finishes starting is killed at --launch-deadline,
    and that counts as a failure."""
    extra = ("--launch-deadline", "1.5")

    def stalled_launch(self, gid):
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        return self.ended(m)

    def test_no_frame_by_the_deadline(self):
        gid = self.install()
        set_fake_mode(self.root, "stall")
        term = self.stalled_launch(gid)
        self.assertEqual((term["reason"], term["detail"]), ("launch_timeout", "no frame within 1.5s"))
        evs = self.sup.events()
        launch = [e for e in evs if e["kind"] == "launch"][-1]
        kill = [e for e in evs if e["kind"] == "kill"][-1]
        self.assertEqual((kill["reason"], kill["sig"]), ("launch_timeout", "SIGKILL"))
        # It was waiting, not spinning: the game's main thread asleep.
        main = kill["diagnostics"]["threads"]["main"]
        self.assertEqual(main["state"], "S", kill)
        self.assertNotEqual(main["wchan"], "0", kill)
        self.assertEqual(kill["diagnostics"]["threads"]["running"], [], kill)
        # The watchdog starts at process launch and checks every 50 ms.
        # The launch and kill log entries are both written later.
        elapsed = kill["diagnostics"]["signal_ns"] / 1e9 - launch["started"]
        self.assertGreaterEqual(elapsed, 1.5)
        self.assertLess(elapsed, 2.5)
        self.assertEqual([e for e in evs if e["kind"] == "first_frame"], [])
        self.assertEqual(self.c.events("state", 0, state="running"), [])
        g = self.game(gid)
        self.assertEqual((g["state"], self.failures(gid)), ("installed", 1))

    def test_three_in_a_row_block_it(self):
        gid = self.install()
        set_fake_mode(self.root, "stall")
        for _ in range(3):
            self.assertEqual(self.stalled_launch(gid)["reason"], "launch_timeout")
        r = self.c.call("launch", game=gid)
        self.assertEqual((r["ok"], r["reason"]), (False, "repeated_failures"))

    def test_a_slow_start_inside_the_deadline_is_fine(self):
        gid = self.install()
        set_fake_mode(self.root, "slow_start")  # its first frame after 1 s
        self.assertEqual(self.launch_and_quit(gid, run_for=2.0)["reason"], "quit")
        first = [e for e in self.sup.events() if e["kind"] == "first_frame"][-1]
        self.assertGreater(first["launch_s"], 1.0)
        self.assertEqual(self.failures(gid), 0)


class QuitTimeout(Base):
    """A game that doesn't exit after Quit's SIGTERM is killed at
    --quit-grace, and the kill event says what each of its threads was
    waiting in."""
    extra = ("--quit-grace", "1")

    def test_stuck_exit_is_killed_with_its_threads(self):
        gid = self.install()
        set_fake_mode(self.root, "stuck_exit")
        term = self.launch_and_quit(gid, run_for=0.3)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual(term["reason"], "quit_timeout")
        kill = [e for e in self.sup.events() if e["kind"] == "kill"][-1]
        self.assertEqual((kill["reason"], kill["sig"]), ("quit_timeout", "SIGKILL"))
        # The fake game's threads, its main one and its control pipe's
        # reader, asleep: "python3 S <wchan>". The game's, not bwrap's.
        each = kill["diagnostics"]["threads"]["each"]
        self.assertEqual(len(each), 2, kill)
        for t in each:
            name, state, wchan = t.split(" ", 2)
            self.assertEqual(state, "S", each)
            self.assertTrue(name and wchan, each)
        self.assertEqual(kill["diagnostics"]["threads"]["main"]["state"], "S", kill)

    def test_a_paused_game_on_its_way_out_isnt_resumed(self):
        """Close game on the suspended game, then Home before it has gone
        (couchmix-input sends resume for any paused state): refused, so
        the closing game never comes back in front, and it goes from
        paused to idle."""
        gid = self.install()
        set_fake_mode(self.root, "stuck_exit")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.2)
        self.assertTrue(self.c.call("home")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="paused"))
        m = self.c.mark()
        self.assertTrue(self.c.call("quit")["ok"])
        r = self.c.call("resume")
        self.assertEqual((r["ok"], r["error"]), (False, "the game is closing (quit)"))
        self.assertEqual(self.c.call("status")["state"], "paused")
        term = self.c.wait_event("terminated", m, 15)
        self.assertEqual(term["reason"], "quit_timeout")
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))
        self.assertEqual([e["state"] for e in self.c.events("state", m)], ["idle"])

    def test_a_quit_that_exits_records_no_threads(self):
        gid = self.install()
        self.assertEqual(self.launch_and_quit(gid, run_for=0.3)["reason"], "quit")
        kill = [e for e in self.sup.events() if e["kind"] == "kill"][-1]
        self.assertEqual((kill["reason"], kill["sig"]), ("quit", "SIGTERM"))
        self.assertNotIn("diagnostics", kill)


class StopAfterQuit(Base):
    """Stopped right after a Quit, the supervisor goes at once. Quit's
    --quit-grace timer was a thread the interpreter joined at exit: on the
    Pi the supervisor's stop took 2.4 s of a restart with a game running."""
    extra = ("--quit-grace", "5")

    def stop_takes(self):
        t = time.monotonic()
        self.sup.proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.sup.proc.wait(timeout=15), 0)
        return time.monotonic() - t

    def test_after_a_quit(self):
        gid = self.install()
        self.assertEqual(self.launch_and_quit(gid, run_for=0.3)["reason"], "quit")
        self.assertLess(self.stop_takes(), 2.0)


class HangThreads(Base):
    """A stuck game's quit_timeout kill record says whose hang it was. Planetoid
    stopped drawing in the soak with nothing logged; once the
    player closes a spinning game, the kill evidence shows its main thread
    spinning in the cart, every other thread asleep."""
    extra = ("--heartbeat-deadline", "1.0", "--quit-grace", "1.0")

    def test_a_game_spinning_on_the_main_thread(self):
        gid = self.install()
        set_fake_mode(self.root, "spin")  # 30 frames, then a loop that never ends
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(2.6)  # >2s spinning silently: never auto-killed while running
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.c.wait_event("terminated", m, 15)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual(term["reason"], "quit_timeout")
        kill = [e for e in self.sup.events() if e["kind"] == "kill"][-1]
        main = kill["diagnostics"]["threads"]["main"]
        self.assertEqual((main["state"], main["wchan"]), ("R", "0"), kill)
        self.assertGreater(main["cpu_s"], 0.5, kill)  # a second of spinning, at least
        self.assertEqual(kill["diagnostics"]["threads"]["states"], {"R": 1, "S": 1}, kill)  # the control pipe's reader asleep
        self.assertEqual(len(kill["diagnostics"]["threads"]["running"]), 1, kill)


class LongLoad(Base):
    """A long asset load. While a game loads without
    presenting it may write "A <load> <us> <done> <total>" to its heartbeat
    fd instead of frames. Running games are never auto-killed for silence or
    long loads; moving loads extend Close game's grace up to --load-deadline
    (6 s here), while Home falls back to SIGSTOP after --coop-pause-fallback."""
    extra = ("--heartbeat-deadline", "1.0", "--quit-grace", "1.5", "--load-deadline", "6")

    def start(self, mode):
        gid = self.install()
        set_fake_mode(self.root, mode)
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, timeout=20, state="running"), self.sup.output())
        return m

    def frames(self):
        """The run's frames as (frame, the game's seconds)."""
        d = os.path.join(self.sup.dirs["results"], "runs")
        out = []
        for name in sorted(n for n in os.listdir(d) if n.endswith(".frames")):
            with open(os.path.join(d, name)) as f:
                out += [(int(a), int(b) / 1e6) for a, b in (line.split() for line in f)]
        return out

    def loading(self):
        return [e for e in self.sup.events() if e["kind"] == "loading"]

    def until_loading(self):
        deadline = time.monotonic() + 5
        while not self.loading() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(self.loading(), self.sup.output())

    def quit_timed_out(self, m):
        """A quit_timeout's terminated event, and how long after the last
        frame its SIGKILL came."""
        term = self.c.wait_event("terminated", m, 15)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual(term["reason"], "quit_timeout", term)
        kills = [e for e in self.sup.events() if e["kind"] == "kill"]
        self.assertEqual([k["sig"] for k in kills], ["SIGTERM", "SIGKILL"], kills)
        return term, kills[-1]["t"] - self.frames()[-1][1]

    def test_a_load_that_moves_is_alive(self):
        m = self.start("load")
        time.sleep(4.5)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "running")
        gaps = [b[1] - a[1] for a, b in zip(self.frames(), self.frames()[1:])]
        self.assertGreater(max(gaps), 2.8)  # the load: three deadlines without a frame
        ev = self.loading()
        # About a line a second of the twelve, and the end.
        self.assertTrue(3 <= len(ev) <= 5, ev)
        self.assertEqual({(e["load"], e["total"]) for e in ev}, {(1, 256 << 20)})
        self.assertEqual([e["done"] for e in ev], sorted(e["done"] for e in ev))
        self.assertEqual(ev[-1]["done"], 256 << 20)
        self.assertTrue(all(b["t"] - a["t"] >= 0.95 for a, b in zip(ev, ev[1:-1])), ev)
        self.assertEqual(self.c.call("quit")["ok"], True)
        self.assertEqual(self.c.wait_event("terminated", m, 10)["reason"], "quit")

    def test_two_loads_back_to_back(self):
        m = self.start("load_twice")
        time.sleep(5.5)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        gaps = [b[1] - a[1] for a, b in zip(self.frames(), self.frames()[1:])]
        self.assertGreater(max(gaps), 4.3)
        self.assertEqual({e["load"] for e in self.loading()}, {1, 2})

    def test_a_load_whose_bytes_stop_is_not_auto_killed(self):
        # Moving for 1 s, then the same line four times a second: never
        # auto-killed while running; Close game reports where it stopped.
        m = self.start("load_stall")
        self.until_loading()
        time.sleep(2.5)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "running")
        self.assertTrue(self.c.call("quit")["ok"])
        term, _ = self.quit_timed_out(m)
        self.assertIn("loading stopped at 85 of 256 MiB", term["detail"])

    def test_a_load_whose_lines_stop_is_not_auto_killed(self):
        m = self.start("load_quiet")
        self.until_loading()
        time.sleep(2.5)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "running")
        self.assertTrue(self.c.call("quit")["ok"])
        term, _ = self.quit_timed_out(m)
        self.assertIn("loading stopped at 85 of 256 MiB", term["detail"])

    def test_progress_that_never_moves_is_not_logged_or_auto_killed(self):
        # Lines from the start of the load, every one at 0 bytes: never logged
        # as progress, and never auto-killed while running.
        m = self.start("load_flat")
        time.sleep(2.8)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.loading(), [])
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.c.wait_event("terminated", m, 10)["reason"], "quit_timeout")

    def test_a_game_stuck_in_its_own_code_stays_running_until_quit(self):
        m = self.start("spin")
        time.sleep(2.8)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "running")
        self.assertTrue(self.c.call("quit")["ok"])
        term, _ = self.quit_timed_out(m)
        self.assertNotIn("loading", term["detail"])

    def test_home_during_a_load(self):
        # Pressing Home mid-load falls back to SIGSTOP once --coop-pause-fallback
        # (0.3 s) passes without an S; Resume sends R + SIGCONT so the load
        # finishes cleanly without ever suspending.
        m = self.start("load")
        self.until_loading()
        self.assertTrue(self.c.call("home")["ok"])
        sus = self.c.wait(lambda e: e.get("event") == "state" and e.get("state") == "paused", m, 5)
        self.assertIsNotNone(sus)
        deadline = time.monotonic() + 3
        while not [e for e in self.sup.events() if e["kind"] == "pause_fallback"] and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(len([e for e in self.sup.events() if e["kind"] == "pause_fallback"]), 1)
        time.sleep(1.5)  # stopped mid-load: no hang kill
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(3.5)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.loading()[-1]["done"], 256 << 20)
        self.assertLess(time.monotonic() - self.frames()[-1][1], 0.5)
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.c.wait_event("terminated", m, 10)["reason"], "quit")

    def test_quit_during_a_load(self):
        # Close game a quarter of the way in: the fake, like a game,
        # quits once the load and its frame are done, 2.25 s later, past
        # the grace of 1.5 s. The grace runs from the load's progress.
        m = self.start("load")
        deadline = time.monotonic() + 5
        while not self.loading() and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.5)
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.c.wait_event("terminated", m, 10)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual(term["reason"], "quit", term)
        self.assertEqual(self.loading()[-1]["done"], 256 << 20)

    def test_quit_during_a_stalled_load(self):
        # The bytes stop 1 s in: the grace runs out 1.5 s after the last.
        m = self.start("load_stall")
        deadline = time.monotonic() + 5
        while not self.loading() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(self.c.call("quit")["ok"])
        term = self.c.wait_event("terminated", m, 10)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual(term["reason"], "quit_timeout", term)
        self.assertIn("loading stopped at 85 of 256 MiB", term["detail"])
        kill = [e for e in self.sup.events() if e["kind"] == "kill"][-1]
        self.assertTrue(1.45 + 1.0 <= kill["t"] - self.frames()[-1][1] <= 1.5 + 1.0 + 0.6, kill)

    def test_home_during_a_stalled_load(self):
        m = self.start("load_stall")
        self.until_loading()
        self.assertTrue(self.c.call("home")["ok"])
        deadline = time.monotonic() + 3
        while not [e for e in self.sup.events() if e["kind"] == "pause_fallback"] and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(len([e for e in self.sup.events() if e["kind"] == "pause_fallback"]), 1)
        time.sleep(1.5)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertTrue(self.c.call("quit")["ok"])
        term, _ = self.quit_timed_out(m)
        self.assertIn("loading stopped at 85 of 256 MiB", term["detail"])

    def test_loads_that_never_end_stay_running_past_the_load_deadline(self):
        # A game stuck in a loop around a load inside one frame is never
        # auto-killed while running, even past --load-deadline (6 s).
        m = self.start("load_endless")
        self.until_loading()
        time.sleep(6.5)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "running")
        self.assertGreater(max(e["load"] for e in self.loading()), 12)
        self.assertTrue(self.c.call("quit")["ok"])
        term, _ = self.quit_timed_out(m)
        self.assertIn("loading for ", term["detail"])

    def test_close_game_while_loads_never_end(self):
        # The quit waits for the load as ever, but no longer than the load
        # deadline: then SIGKILL, as quit_timeout, which counts.
        m = self.start("load_endless")
        self.until_loading()
        r = self.c.call("quit")
        self.assertTrue(r["ok"], r)
        self.assertTrue(1.5 + 5.0 <= r["within_s"] <= 6.0 + 5.0, r)  # and --save-sync-wait's 5 s
        term, after_frame = self.quit_timed_out(m)
        self.assertTrue(term["detail"].startswith("did not exit within 1.5s of SIGTERM; loading for "), term)
        self.assertTrue(6.0 <= after_frame <= 6.6, after_frame)
        self.assertEqual(self.failures(self.c.events("terminated", m)[0]["game"]), 1)

    def test_home_then_close_game_while_loads_never_end(self):
        m = self.start("load_endless")
        self.until_loading()
        self.assertTrue(self.c.call("home")["ok"])
        time.sleep(1.0)  # ~0.7 s of SIGSTOP after the 0.3 s coop fallback
        self.assertEqual(self.c.call("status")["state"], "paused")
        self.assertEqual(len([e for e in self.sup.events() if e["kind"] == "pause_fallback"]), 1)
        self.assertTrue(self.c.call("quit")["ok"])
        term, after_frame = self.quit_timed_out(m)
        self.assertIn("loading for ", term["detail"])
        self.assertTrue(6.5 <= after_frame <= 7.5, after_frame)
        # It never got to the end of its frame to suspend.
        self.assertEqual([e for e in self.sup.events() if e["kind"] == "runner_suspended"], [])

    def test_paused_while_loads_never_end_falls_back_to_sigstop(self):
        m = self.start("load_endless")
        self.until_loading()
        self.assertTrue(self.c.call("home")["ok"])
        time.sleep(6.5)  # past --load-deadline while SIGSTOPped: not killed
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "paused")
        self.assertEqual(len([e for e in self.sup.events() if e["kind"] == "pause_fallback"]), 1)
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertIsNotNone(self.c.wait_event("terminated", m, 15), self.sup.output())

    def test_resume_before_the_load_ends(self):
        # Home, then Resume while the load is still going: the game hasn't
        # got to the end of its frame, so it never suspends, and plays on
        # once the load is done.
        m = self.start("load")
        self.until_loading()
        self.assertTrue(self.c.call("home")["ok"])
        time.sleep(0.3)
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(4.0)
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        self.assertEqual(self.c.call("status")["state"], "running")
        kinds = {e["kind"] for e in self.sup.events()}
        self.assertNotIn("runner_suspended", kinds)
        self.assertEqual(self.loading()[-1]["done"], 256 << 20)
        self.assertLess(time.monotonic() - self.frames()[-1][1], 0.5)  # frames again


class LaunchLoad(Base):
    """Loads before the first frame: moving bytes hold off
    --launch-deadline (1.5 s here), up to
    --load-deadline (5 s) from the launch. The fake's load_first is a 3 s
    load before anything else."""
    extra = ("--launch-deadline", "1.5", "--heartbeat-deadline", "1.0", "--quit-grace", "1.5",
             "--load-deadline", "5")

    def launch(self, mode):
        gid = self.install()
        set_fake_mode(self.root, mode)
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        return gid, m

    def test_a_launch_that_loads_past_the_deadline(self):
        gid, m = self.launch("load_first")
        self.assertIsNotNone(self.c.wait_event("state", m, 10, state="running"), self.sup.output())
        evs = self.sup.events()
        first = [e for e in evs if e["kind"] == "first_frame"][-1]
        self.assertGreater(first["launch_s"], 2.9)
        loads = [e for e in evs if e["kind"] == "loading"]
        self.assertTrue(loads and all(e["t"] < first["t"] for e in loads), loads)
        self.assertEqual(loads[-1]["done"], 256 << 20)
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.c.wait_event("terminated", m, 10)["reason"], "quit")

    def test_a_launch_whose_loads_never_end(self):
        gid, m = self.launch("load_first_endless")
        term = self.c.wait_event("terminated", m, 15)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual((term["reason"], term["detail"]),
                         ("launch_timeout", "no frame within 5.0s; still loading (--load-deadline 5.0s)"))
        evs = self.sup.events()
        launch = [e for e in evs if e["kind"] == "launch"][-1]
        kill = [e for e in evs if e["kind"] == "kill"][-1]
        elapsed = kill["diagnostics"]["signal_ns"] / 1e9 - launch["started"]
        self.assertTrue(5.0 <= elapsed <= 5.6, kill)
        self.assertEqual(self.failures(gid), 1)

    def test_cancel_during_a_launch_load(self):
        # B on the starting screen mid-load: SIGTERM, and the game goes
        # once its load is done, past the grace. Cancelled, not a failure.
        gid, m = self.launch("load_first")
        deadline = time.monotonic() + 5
        while not [e for e in self.sup.events() if e["kind"] == "loading"] and time.monotonic() < deadline:
            time.sleep(0.05)
        r = self.c.call("quit")
        self.assertTrue(r.get("cancelled"), r)
        term = self.c.wait_event("terminated", m, 10)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual(term["reason"], "cancelled", term)
        kills = [e for e in self.sup.events() if e["kind"] == "kill"]
        self.assertEqual([k["sig"] for k in kills], ["SIGTERM"], kills)
        self.assertEqual(self.failures(gid), 0)


class RaiseHold(Base):
    """hold_raise: the launcher's starting screen is over the game's window,
    which maps below it, so the game is raised only once the launcher says
    "cleared", or --raise-hold after its first frame."""
    extra = ("--raise-hold", "0.4")

    def held_launch(self, gid):
        set_fake_mode(self.root, "slow_start")  # its first frame after 1 s
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertTrue(self.c.call("hold_raise")["ok"])
        st = self.c.wait_event("state", m, 20, state="running")
        self.assertIsNotNone(st, self.sup.output())
        return st

    def raised(self):
        evs = self.sup.events()
        first = [e for e in evs if e["kind"] == "first_frame"][-1]
        after = [e for e in evs if e["t"] >= first["t"]]
        return ([e for e in after if e["kind"] == "raise"],
                [e["app_id"] for e in after if e["kind"] == "focus"])

    def test_raised_when_the_launcher_says_cleared(self):
        gid = self.install()
        self.held_launch(gid)
        self.assertEqual(self.raised(), ([], []), "held below the launcher")
        self.assertTrue(self.c.call("cleared")["ok"])
        raises, focus = self.raised()
        self.assertEqual(([r["via"] for r in raises], focus), (["cleared"], ["couchmix-game"]))
        self.assertLess(raises[0]["waited"], 0.4)
        self.assertTrue(self.c.call("cleared")["ok"], "a second one is no harm")
        time.sleep(0.5)
        self.assertEqual(len(self.raised()[0]), 1)
        self.c.call("quit")

    def test_raised_anyway_if_the_launcher_never_clears(self):
        gid = self.install()
        self.held_launch(gid)
        time.sleep(0.7)
        raises, focus = self.raised()
        self.assertEqual(([r["via"] for r in raises], focus), (["timeout"], ["couchmix-game"]))
        self.assertGreaterEqual(raises[0]["waited"], 0.4)
        self.c.call("quit")

    def test_home_before_the_raise_leaves_the_launcher_up(self):
        gid = self.install()
        self.held_launch(gid)
        self.assertTrue(self.c.call("home")["ok"])
        self.assertTrue(self.c.call("cleared")["ok"])
        raises, focus = self.raised()
        self.assertEqual(([r["via"] for r in raises], focus), (["cleared"], ["couchmix-launcher"]))
        self.c.call("quit")

    def test_without_a_hold_the_game_is_raised_with_its_first_frame(self):
        gid = self.install()
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"))
        time.sleep(0.1)
        self.assertEqual(self.raised(), ([], ["couchmix-game"]))
        self.c.call("quit")

    def test_only_while_launching(self):
        r = self.c.call("hold_raise")
        self.assertEqual((r["ok"], r["error"]), (False, "no game launching (state idle)"))
        self.assertTrue(self.c.call("cleared")["ok"])

    def test_refocus_leaves_a_held_game_below(self):
        """A launcher restarted while the game waits below it for "cleared":
        the raise is still to come, from the hold."""
        gid = self.install()
        self.held_launch(gid)
        r = self.c.call("refocus")
        self.assertEqual((r["ok"], r["focused"]), (True, False))
        self.assertEqual(self.raised(), ([], []))
        self.c.call("quit")


class Refocus(Base):
    """A launcher (re)started with a game in front: labwc focused its new
    window and raised it as it mapped, so it asks for "refocus". The game
    gets the focus back only while it's still in front, decided under the
    same lock as Home, so a Home that came first keeps the menu up."""

    def focused(self, since):
        return [e["app_id"] for e in self.sup.events() if e["kind"] == "focus" and e["t"] >= since]

    def running(self):
        gid = self.install()
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.1)

    def test_the_game_gets_it_back(self):
        self.running()
        t = time.monotonic()
        r = self.c.call("refocus")
        self.assertEqual((r["ok"], r["focused"]), (True, True))
        self.assertEqual(self.focused(t), ["couchmix-game"])
        self.c.call("quit")

    def test_not_after_home(self):
        self.running()
        self.assertTrue(self.c.call("home")["ok"])
        t = time.monotonic()
        r = self.c.call("refocus")
        self.assertEqual((r["ok"], r["focused"]), (True, False))
        self.assertEqual(self.focused(t), [], "the menu stays up")
        self.c.call("quit")

    def test_nothing_without_a_game(self):
        r = self.c.call("refocus")
        self.assertEqual((r["ok"], r["focused"]), (True, False))


class Playtime(Base):
    """Each library game's time in front: while the state
    is running for it, not launching, paused or suspended. In its record,
    and right to the step (a minute; 1 s here) across a supervisor that's
    killed."""
    extra = ("--playtime-step", "1")

    def front_time(self, gid):
        """Seconds the state was running for gid, from events.jsonl, and
        when the last stretch began if it's running still."""
        total, since = 0.0, None
        for e in self.sup.events():
            if e["kind"] != "state":
                continue
            if since is not None:
                total, since = total + e["t"] - since, None
            if e["state"] == "running" and e.get("game") == gid:
                since = e["t"]
        return total, since

    def playtime(self, gid):
        return self.game(gid)["playtime_s"]

    def test_running_only(self):
        gid = self.install()
        self.assertEqual(self.playtime(gid), 0)
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(1.3)
        self.assertTrue(self.c.call("home")["ok"])  # Home's reply is after the write
        p = self.playtime(gid)
        self.assertAlmostEqual(p, self.front_time(gid)[0], delta=0.1)
        self.assertGreater(p, 1.2)
        time.sleep(1.0)  # paused: not counted
        self.assertEqual(self.playtime(gid), p)
        m = self.c.mark()
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(1.2)
        self.c.call("quit")
        self.assertEqual(self.c.wait_event("terminated", m, 15)["reason"], "quit")
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))
        p = self.playtime(gid)
        self.assertAlmostEqual(p, self.front_time(gid)[0], delta=0.15)
        self.assertLess(p, 3.0, "the second paused isn't in it")
        self.assertTrue(self.c.call("sync")["ok"])
        self.assertEqual([g["playtime_s"] for g in self.c.call("library")["games"]], [p])

    def test_a_crash_counts_to_the_end(self):
        gid = self.install()
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(1.2)
        os.kill(self.sup.pidfile()["game"], signal.SIGKILL)
        self.assertIsNotNone(self.c.wait_event("state", m, 15, state="idle"), self.sup.output())
        self.assertEqual(self.c.events("terminated", m)[0]["detail"], "signal SIGKILL")
        p = self.playtime(gid)
        self.assertAlmostEqual(p, self.front_time(gid)[0], delta=0.15)
        self.assertGreater(p, 1.1)


class LaterSlots(Base):
    """Change player order with a game suspended:
    couchmix-input sends set_pads with later, which the supervisor keeps
    for after this game, and says in status, so the next game gets it even
    if couchmix-input has restarted or is down by then."""

    def paused(self, gid):
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.assertTrue(self.c.call("home")["ok"])

    def ended(self):
        m = self.c.mark()
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 15, state="idle"), self.sup.output())

    def slots(self, *keys):
        return {str(i): {"key": k, "connected": True} for i, k in enumerate(keys)}

    def test_kept_for_after_the_game(self):
        gid = self.install()
        self.assertTrue(self.c.call("set_pads", pads={"0": "pad-a", "1": "pad-b"})["ok"])
        self.assertIsNone(self.c.call("status")["later_slots"])
        self.paused(gid)
        r = self.c.call("set_pads", pads={"0": "pad-b", "1": "pad-a"}, later=True)
        self.assertEqual((r["ok"], r.get("later")), (True, True))
        st = self.c.call("status")
        self.assertEqual((st["slots"], st["later_slots"]), (self.slots("pad-a", "pad-b"), self.slots("pad-b", "pad-a")))
        self.ended()
        st = self.c.call("status")
        self.assertEqual((st["slots"], st["later_slots"]), (self.slots("pad-b", "pad-a"), None))
        self.launch_and_quit(gid, run_for=0.2)
        st = self.c.call("status")
        self.assertEqual((st["slots"], st["later_slots"]), (self.slots("pad-b", "pad-a"), None))

    def test_while_launching_and_after_a_cancel(self):
        gid = self.install()
        self.assertTrue(self.c.call("set_pads", pads={"0": "pad-a", "1": "pad-b"})["ok"])
        set_fake_mode(self.root, "stall")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="launching"))
        self.assertTrue(self.c.call("set_pads", pads={"0": "pad-b"}, later=True)["ok"])
        self.ended()
        self.assertEqual(self.c.call("status")["slots"], self.slots("pad-b"))

    def test_a_plain_set_pads_clears_it(self):
        gid = self.install()
        self.assertTrue(self.c.call("set_pads", pads={"0": "pad-a", "1": "pad-b"})["ok"])
        self.paused(gid)
        self.assertTrue(self.c.call("set_pads", pads={"0": "pad-b", "1": "pad-a"}, later=True)["ok"])
        r = self.c.call("set_pads", pads={"0": "pad-c"})
        self.assertEqual((r["ok"], r["error"]), (False, "the game owns the slots while it runs"))
        self.assertIsNone(self.c.call("status")["later_slots"])
        self.ended()
        self.assertEqual(self.c.call("status")["slots"], self.slots("pad-a", "pad-b"))

    def test_with_no_game_its_for_now(self):
        r = self.c.call("set_pads", pads={"0": "pad-b", "1": "pad-a"}, later=True)
        self.assertEqual((r["ok"], r.get("later")), (True, None))
        st = self.c.call("status")
        self.assertEqual((st["slots"], st["later_slots"]), (self.slots("pad-b", "pad-a"), None))


class PadsBeforeTheGame(Base):
    """A game's pads are couchmix-input's clones, made as the state goes to
    launching. Neverball opens a pad only right after
    SDL_Init: with bwrap started at once, its SDL looked before the first
    clone was there. With couchmix-input connected (makes_pads) and pads in
    the slots, bwrap starts once pads_ready has come and its nodes are
    there, or --pads-wait (3 s here) after the launch. A fake couchmix-input
    client says pads_ready here, by hand."""
    extra = ("--pads-wait", "3")

    def setUp(self):
        super().setUp()
        self.gid = self.install()
        self.pads_dir = os.path.join(self.root, "pads")
        os.makedirs(self.pads_dir)
        self.inp = self.input_client(["pad-a", "pad-b"])

    def input_client(self, keys):
        inp = self.sup.client()
        self.assertTrue(inp.call("status", makes_pads=True)["ok"])
        self.assertTrue(inp.call("set_pads", pads={str(i): k for i, k in enumerate(keys)})["ok"])
        return inp

    def node(self, name, make=True):
        path = os.path.join(self.pads_dir, name)
        if make:
            open(path, "w").close()
        return path

    def send_launch(self):
        """The launch, its reply not waited for. -> (mark, when it was sent)."""
        m = self.c.mark()
        t = time.monotonic()
        self.c.sock.sendall(b'{"cmd": "launch", "game": "%s"}\n' % self.gid.encode())
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="launching"))
        return m, t

    def reply(self, m, timeout=0):
        return self.c.wait(lambda x: x.get("reply_to") == "launch", m, timeout)

    def test_the_launch_waits_for_pads_ready(self):
        m, t = self.send_launch()
        time.sleep(0.5)
        self.assertEqual(self.starts(), [], "bwrap waits for the pads")
        self.assertIsNone(self.reply(m), "the launch is answered once bwrap has started")
        self.assertEqual(self.c.call("status")["state"], "launching")
        nodes = [self.node("event7"), self.node("event9")]
        r = self.inp.call("pads_ready", pads=[{"slot": 0, "node": nodes[0]}, {"slot": 1, "node": nodes[1]}])
        self.assertEqual((r["ok"], r["waited"]), (True, True))
        r = self.reply(m, 5)
        self.assertTrue(r and r["ok"] and r["pid"], r)
        took = time.monotonic() - t
        self.assertLess(took, 2.0, "it went once the pads were there, not at --pads-wait")
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual([e["state"] for e in self.c.events("state", m)], ["launching", "running"])
        evs = self.sup.events()
        [pads] = [e for e in evs if e["kind"] == "pads"]
        self.assertEqual((pads["ready"], pads["nodes"], pads["missing"]), (True, nodes, []))
        self.assertGreater(pads["waited"], 0.4)
        launch = [e for e in evs if e["kind"] == "launch"][-1]
        self.assertGreater(launch["t"], pads["t"])
        self.assertEqual(launch["pid"], r["pid"])
        # Too late now: nothing.
        self.assertEqual(self.inp.call("pads_ready", pads=[])["waited"], False)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        self.assertEqual(self.game(self.gid)["play_count"], 1)

    def test_a_node_udev_hasnt_made_yet(self):
        """On the console udev makes each clone's node in /dev/couchmix-pads
        a moment after couchmix-input made the clone: bwrap waits for it
        too."""
        m, t = self.send_launch()
        node = self.node("event7", make=False)
        self.assertTrue(self.inp.call("pads_ready", pads=[{"slot": 0, "node": node}])["ok"])
        time.sleep(0.4)
        self.assertEqual(self.starts(), [])
        made = time.monotonic()
        open(node, "w").close()
        r = self.reply(m, 5)
        self.assertTrue(r and r["ok"], r)
        self.assertLess(time.monotonic() - made, 1.0)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.assertEqual(len(self.starts()), 1)
        self.c.call("quit")
        self.ended(m)

    def test_a_node_the_slots_last_clone_left(self):
        """A clone's node is named for its slot (event0 for slot 0), so the
        slot's last clone's can still be there, udev's remove for it not
        run yet: bwrap waits for the node of the device pads_ready names
        (/dev/null's here, through a symlink: the test can't mknod)."""
        m, t = self.send_launch()
        node = self.node("event0")  # the last clone's: not the device
        null = os.stat("/dev/null").st_rdev
        r = self.inp.call("pads_ready", pads=[{"slot": 0, "node": node, "dev": [os.major(null), os.minor(null)]}])
        self.assertTrue(r["ok"])
        time.sleep(0.4)
        self.assertEqual(self.starts(), [])
        os.remove(node)
        os.symlink("/dev/null", node)
        r = self.reply(m, 5)
        self.assertTrue(r and r["ok"], r)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        [pads] = [e for e in self.sup.events() if e["kind"] == "pads"]
        self.assertEqual((pads["nodes"], pads["missing"]), ([node], []))
        self.c.call("quit")
        self.ended(m)

    def test_without_pads_ready_it_goes_ahead_at_the_timeout(self):
        m, t = self.send_launch()
        r = self.reply(m, 10)
        took = time.monotonic() - t
        self.assertTrue(r and r["ok"] and r["pid"], r)
        self.assertGreater(took, 2.8)
        self.assertLess(took, 4.5)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        [pads] = [e for e in self.sup.events() if e["kind"] == "pads"]
        self.assertEqual((pads["ready"], pads["nodes"]), (False, []))
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")

    def test_no_wait_without_pads_in_the_slots(self):
        self.assertTrue(self.inp.call("set_pads", pads={})["ok"])
        m, t = self.send_launch()
        r = self.reply(m, 5)
        self.assertTrue(r and r["ok"], r)
        self.assertLess(time.monotonic() - t, 1.0)
        self.assertEqual([e for e in self.sup.events() if e["kind"] == "pads"], [])
        self.c.call("quit")
        self.ended(m)

    def test_no_wait_without_couchmix_input(self):
        """Pads in the slots, but no client that makes them: the one that
        said makes_pads went (a restart of couchmix-input, or none on this
        console). The slots stay, and a launch doesn't wait."""
        self.inp.close()
        time.sleep(0.3)  # the supervisor has seen it go
        m, t = self.send_launch()
        r = self.reply(m, 5)
        self.assertTrue(r and r["ok"], r)
        self.assertLess(time.monotonic() - t, 1.0)
        self.assertEqual(len(self.c.call("status")["slots"]), 2)
        self.c.call("quit")
        self.ended(m)

    def test_a_cancel_while_it_waits(self):
        """B on the starting screen before the pads came: the launch ends,
        cancelled, with no bwrap ever started; neither a failure nor a
        play."""
        m, t = self.send_launch()
        r = self.c.call("quit")
        self.assertEqual((r["ok"], r.get("cancelled")), (True, True), r)
        term = self.ended(m)
        self.assertEqual((term["reason"], term["detail"]), ("cancelled", "cancelled while starting"))
        r = self.reply(m, 5)
        self.assertEqual((r["ok"], r["pid"], r["ended"]), (True, None, "cancelled"))
        self.assertLess(time.monotonic() - t, 2.0, "not held to --pads-wait")
        self.assertEqual([e["state"] for e in self.c.events("state", m)], ["launching", "idle"])
        self.assertEqual(self.inp.call("pads_ready", pads=[])["waited"], False)
        time.sleep(0.3)
        self.assertEqual(self.starts(), [])
        g = self.game(self.gid)
        self.assertEqual((self.failures(self.gid), g["play_count"]), (0, 0))
        self.assertTrue(self.c.call("sync")["ok"])
        evs = self.sup.events()
        self.assertEqual([(e["reason"], e["sig"], e.get("started")) for e in evs if e["kind"] == "kill"],
                         [("cancelled", None, False)])
        self.assertEqual([e for e in evs if e["kind"] in ("launch", "pads")], [])
        # And the next launch is a launch like any other.
        m, t = self.send_launch()
        self.assertTrue(self.inp.call("pads_ready", pads=[])["ok"])
        self.assertTrue(self.reply(m, 5)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")

    def in_the_way(self, n):
        """A directory where launch n's run log goes: opening it fails, as
        nothing in start_game expects. -> its path."""
        path = os.path.join(self.sup.dirs["results"], "runs", f"{n:06d}-dev-game.log")
        os.makedirs(path)
        return path

    def test_a_launch_that_goes_wrong_after_the_wait(self):
        """Something start_game didn't expect is an internal_error, and the
        launch is gone with it: the reply says so, the state goes back to
        idle, and the next launch is a launch. Not a Game left with no
        process, launching for ever, and "a game is already running" to
        every launch after it."""
        path = self.in_the_way(1)
        m, t = self.send_launch()
        self.assertTrue(self.inp.call("pads_ready", pads=[])["ok"])
        r = self.reply(m, 5)
        self.assertEqual((r and r["ok"], r and r["error"]), (False, "internal_error"), r)
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="idle"))
        self.assertEqual(self.starts(), [])
        self.assertEqual([e["cmd"] for e in self.sup.events() if e["kind"] == "command_crashed"], ["launch"])
        os.rmdir(path)
        m, t = self.send_launch()
        self.assertTrue(self.inp.call("pads_ready", pads=[])["ok"])
        self.assertTrue(self.reply(m, 5)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")

    def test_a_launch_that_goes_wrong_at_once(self):
        """The same with no wait (no couchmix-input): the Game is made before
        bwrap starts, and goes again."""
        self.inp.close()
        time.sleep(0.3)  # the supervisor has seen it go
        path = self.in_the_way(1)
        r = self.c.call("launch", game=self.gid)
        self.assertEqual((r["ok"], r["error"]), (False, "internal_error"), r)
        st = self.c.call("status")
        self.assertEqual((st["state"], st["game"]), ("idle", None))
        os.rmdir(path)
        self.assertEqual(self.launch_and_quit(self.gid, run_for=0.2)["reason"], "quit")

    def test_hold_raise_and_a_slow_start_while_it_waits(self):
        """The launcher's hold_raise comes as the state goes to launching,
        before bwrap: it holds. The launch deadline counts from bwrap's
        start, not the launch: a game that starts slowly isn't short of
        the time it had."""
        set_fake_mode(self.root, "slow_start")  # a second before its first frame
        m, t = self.send_launch()
        self.assertTrue(self.c.call("hold_raise")["ok"])
        time.sleep(2.0)  # under --pads-wait, and far more than the fake's start takes
        self.assertTrue(self.inp.call("pads_ready", pads=[])["ok"])
        self.assertTrue(self.reply(m, 5)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        self.assertTrue(self.c.call("cleared")["ok"])
        evs = self.sup.events()
        first = [e for e in evs if e["kind"] == "first_frame"][-1]
        self.assertGreater(first["launch_s"], 0.9)
        self.assertLess(first["launch_s"], 2.6, "counted from bwrap's start, not the launch (3 s and more)")
        self.assertEqual([e["via"] for e in evs if e["kind"] == "raise"], ["cleared"])
        self.c.call("quit")
        self.ended(m)


class PadLost(Base):
    """A pad that drops mid-game pauses the game. Its slot
    is couchmix-input's, the game's numbering: a pad that
    came mid-game took the next free one, which the supervisor's slots, the
    library's, never had."""

    def test_a_pad_that_came_mid_game_and_went(self):
        gid = self.install()
        self.assertTrue(self.c.call("set_pads", pads={"0": "pad-a"})["ok"])
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        r = self.c.call("pad_lost", key="pad-b", why="silent", slot=1)
        self.assertEqual((r["ok"], r["paused"]), (True, True), r)
        self.assertEqual(self.c.call("status")["state"], "paused")
        self.assertEqual([(e["key"], e["slot"], e["why"]) for e in self.c.events("pad_lost", m)],
                         [("pad-b", 1, "silent")])
        self.assertTrue(self.c.call("resume")["ok"])
        # Without a slot, the library's slots say:
        # a pad in none of them isn't playing, and one in them is.
        self.assertEqual(self.c.call("pad_lost", key="pad-z", why="removed")["paused"], False)
        self.assertEqual(self.c.call("status")["state"], "running")
        self.assertEqual(self.c.call("pad_lost", key="pad-a", why="removed")["paused"], True)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")


class Logs(Base):
    """Logs that survive restarts and stay bounded, with small limits."""
    extra = ("--log-max", "40K", "--runs-keep", "5", "--runs-max-bytes", "200K", "--frames-max", "1K",
             "--run-log-max", "100K")

    def runs(self):
        """By run number, then name: 027-old.log before 000031-x.log."""
        names = os.listdir(os.path.join(self.sup.dirs["results"], "runs"))
        return sorted(names, key=lambda n: (int(n.split("-")[0]) if n.split("-")[0].isdigit() else 0, n))

    def test_run_numbers_carry_on_across_a_restart(self):
        gid = self.install()
        self.launch_and_quit(gid, run_for=0.2)
        self.sup.kill()
        self.c = self.sup.start()
        self.launch_and_quit(gid, run_for=0.2)
        logs = [n for n in self.runs() if n.endswith(".log")]
        self.assertEqual(logs, ["000001-dev-game.log", "000002-dev-game.log"])
        launches = [e for e in self.sup.events() if e["kind"] == "launch"]
        self.assertTrue(launches[-1]["log"].endswith("000002-dev-game.log"))

    def test_the_oldest_runs_go(self):
        d = os.path.join(self.sup.dirs["results"], "runs")
        os.makedirs(d, exist_ok=True)
        for n in range(1, 31):
            for ext in (".log", ".frames"):
                with open(os.path.join(d, f"{n:03d}-old{ext}"), "wb") as f:
                    f.write(b"x" * 100)
        with open(os.path.join(d, "notes.txt"), "w") as f:
            f.write("not a run")
        self.sup.kill()
        self.c = self.sup.start()  # picks the numbering up from 30
        gid = self.install()
        m = self.c.mark()
        self.launch_and_quit(gid, run_for=0.3)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and len([n for n in self.runs() if n.endswith(".log")]) > 5:
            time.sleep(0.05)
        logs = [n for n in self.runs() if n.endswith(".log")]
        self.assertEqual(logs, ["027-old.log", "028-old.log", "029-old.log", "030-old.log", "000031-dev-game.log"])
        self.assertIn("notes.txt", self.runs(), "only runs are pruned")
        pruned = [e for e in self.sup.events() if e["kind"] == "runs_pruned"]
        self.assertEqual((pruned[-1]["oldest"], pruned[-1]["newest"]), (1, 26))
        del m

    def test_and_no_more_than_runs_max_bytes(self):
        d = os.path.join(self.sup.dirs["results"], "runs")
        os.makedirs(d, exist_ok=True)
        for n in range(1, 4):
            with open(os.path.join(d, f"{n:06d}-big.frames"), "wb") as f:
                f.write(b"x" * 90 * 1024)  # 90K each: two fit in 200K
        self.sup.kill()
        self.c = self.sup.start()
        gid = self.install()
        self.launch_and_quit(gid, run_for=0.3)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and "000001-big.frames" in self.runs():
            time.sleep(0.05)
        self.assertEqual([n for n in self.runs() if "big" in n], ["000002-big.frames", "000003-big.frames"])

    def test_frames_rotate_and_events_rotate(self):
        gid = self.install()
        for _ in range(1000):
            self.c.call("status")
        self.sup.sync_log()  # the log's thread has written them all
        res = self.sup.dirs["results"]
        self.assertTrue(os.path.exists(os.path.join(res, "events.jsonl.1")))
        self.assertLessEqual(os.path.getsize(os.path.join(res, "events.jsonl")), 40 * 1024)
        self.launch_and_quit(gid, run_for=2.5)  # about 100 frames of ~18 bytes
        frames = [n for n in self.runs() if ".frames" in n]
        self.assertEqual(frames, ["000001-dev-game.frames", "000001-dev-game.frames.1"])
        self.assertLessEqual(os.path.getsize(os.path.join(res, "runs", frames[0])), 1024)

    def test_a_chatty_games_log_is_cut_back_to_its_start(self):
        gid = self.install()
        set_fake_mode(self.root, "chatty")  # 2 KB a frame, 120 KB a second
        self.launch_and_quit(gid, run_for=3.5)
        path = [e for e in self.sup.events() if e["kind"] == "launch"][-1]["log"]
        with open(path, "rb") as f:
            log = f.read()
        self.assertTrue(log.startswith(b"fake: a chatty game\n"), log[:80])
        self.assertIn(b"couchmix-supervisor: log cut back to its first", log)
        self.assertLess(len(log), 100 * 1024 + 130 * 1024 + 64 * 1024)
        self.assertTrue([e for e in self.sup.events() if e["kind"] == "run_log_cut"])
        self.assertEqual([e["reason"] for e in self.sup.events() if e["kind"] == "terminated"], ["quit"])

    def test_cut_during_a_long_load(self):
        # 64 KB every quarter second of a 3 s load, and no frame meanwhile:
        # the log is cut on the load's progress as on frames.
        gid = self.install()
        set_fake_mode(self.root, "load_log")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        deadline = time.monotonic() + 5
        while not [e for e in self.sup.events() if e["kind"] == "loading"] and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(2.0)  # still loading
        evs = self.sup.events()
        loads = [e for e in evs if e["kind"] == "loading"]
        self.assertTrue(loads and loads[-1]["done"] < loads[-1]["total"], loads)
        self.assertTrue([e for e in evs if e["kind"] == "run_log_cut"], self.sup.output())
        self.assertTrue(self.c.call("quit")["ok"])
        self.assertEqual(self.c.wait_event("terminated", m, 10)["reason"], "quit")


class Restart(Base):
    def test_consecutive_failures_survive_restart_until_a_new_push(self):
        gid = self.install()
        set_fake_mode(self.root, "crash")
        for count in range(1, 4):
            mark = self.c.mark()
            self.assertTrue(self.c.call("launch", game=gid)["ok"])
            self.assertEqual(self.ended(mark)["reason"], "crashed")
            self.assertEqual(self.failures(gid), count)
        self.sup.kill(signal.SIGTERM)
        self.c = self.sup.start()
        refusal = self.c.call("launch", game=gid)
        self.assertEqual((refusal["ok"], refusal["reason"]), (False, "repeated_failures"))
        self.assertEqual(self.install(program=b"#!/bin/sh\n# revised build\nexit 0\n"), gid)
        self.assertEqual(self.failures(gid), 0)
        set_fake_mode(self.root, "run")
        self.assertEqual(self.launch_and_quit(gid, run_for=0.2)["reason"], "quit")

    def test_a_game_left_running_is_stopped_at_the_next_start(self):
        """A supervisor that died with a game running: the game plays on
        (it doesn't die of its heartbeat's EPIPE), and the next supervisor
        sends it SIGTERM (it saves, as on a quit), from the pidfile, then
        its jail SIGKILL."""
        gid = self.install()
        set_fake_mode(self.root, "save_on_quit")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("game") and time.monotonic() < deadline:
            time.sleep(0.05)
        left = self.sup.pidfile()
        self.sup.kill()
        self.assertTrue(alive(left["game"]), "a game outlives its supervisor")
        self.assertFalse(os.path.exists(self.save_file(gid)))
        self.c = self.sup.start()
        self.assertEqual([p for p in (left["bwrap"], left["jail"], left["game"]) if alive(p)], [])
        self.assertTrue(os.path.exists(self.save_file(gid)), "a SIGTERM, which it saved on, not a SIGKILL")
        self.assertEqual(self.read(self.save_file(gid)), b"quitsave")
        reaped = [e for e in self.sup.events() if e["kind"] == "reap_stale"]
        self.assertEqual([(e["pid"], e["game_pid"]) for e in reaped], [(left["bwrap"], left["game"])])
        self.assertIsNone(self.sup.pidfile())
        self.assertEqual(self.c.call("status")["state"], "idle")

    def test_a_game_left_before_its_pid_was_known_is_stopped_too(self):
        """The supervisor died moments into a launch, before bwrap said its
        jail's pid: the pidfile has bwrap's alone. The game is in bwrap's
        process group, which the next supervisor stops; bwrap's pid alone
        would leave the jail running with nothing to stop it (without a
        scope: the container harness)."""
        gid = self.install()
        set_fake_mode(self.root, "slow_info")
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 5, state="launching"))
        deadline = time.monotonic() + 5
        while not fake_pids(self.root) and time.monotonic() < deadline:
            time.sleep(0.05)
        left = self.sup.pidfile()
        self.assertEqual((left["game"], left["jail"]), (0, 0))
        self.sup.kill()
        [pids] = fake_pids(self.root)
        self.assertTrue(alive(pids["game"]))
        self.c = self.sup.start()
        self.assertEqual([p for p in (left["bwrap"], pids["jail"], pids["game"]) if alive(p)], [])
        reaped = [e for e in self.sup.events() if e["kind"] == "reap_stale"]
        self.assertEqual([(e["pid"], e["game_pid"]) for e in reaped], [(left["bwrap"], 0)])

    def test_sigterm_is_a_clean_stop(self):
        gid = self.install()
        self.sup.kill(signal.SIGTERM)
        self.assertEqual(self.sup.proc.returncode, 0)
        self.c = self.sup.start()
        self.assertEqual(self.game(gid)["state"], "installed")


@unittest.skipUnless(jail_works(), "needs the real jail: bwrap with user namespaces, python3-seccomp, the shim, "
                                   "and cc with SDL2 (the sim, as run-library-tests.sh starts it)")
class RealJail(Base):
    """The real bwrap, the shim and counter: an SDL2 game that counts
    its frames in /save/counter, saving every 30 frames and on quit."""
    runner = "bwrap"

    def counter(self, gid, profile="default"):
        n = read_counter(self.sup.save_path(gid, profile))
        self.assertIsNotNone(n, "no save")
        return n

    def test_a_library_game_saves_under_saves(self):
        gid = self.install("counter", program=counter_program())
        m = self.c.mark()
        term = self.launch_and_quit(gid, run_for=2.5)
        self.assertEqual(term["reason"], "quit", self.sup.output())
        first = self.counter(gid)
        self.assertGreater(first, 10)
        # The shim's I line, and the watcher's saved events: every 30
        # frames, so a few.
        self.assertEqual([e["game"] for e in self.c.events("loaded", m)], [gid])
        self.assertGreaterEqual(len(self.c.events("saved", m, game=gid)), 2)
        g = self.game(gid)
        self.assertEqual(g["save"]["state"], "saved")
        self.launch_and_quit(gid, run_for=0.8)
        second = self.counter(gid)
        self.assertGreater(second, first)
        log = [e for e in self.sup.events() if e["kind"] == "launch"][-1]["log"]
        with open(log) as f:
            self.assertIn(f"counter: from {first}\n", f.read())

    def test_its_save_on_quit_is_said(self):
        # Under 30 frames: counter's one save is the one on quit.
        gid = self.install("counter", program=counter_program())
        m = self.c.mark()
        self.assertEqual(self.launch_and_quit(gid, run_for=0.2)["reason"], "quit")
        n = self.counter(gid)
        self.assertLess(n, 30)
        self.assertIsNotNone(self.c.wait_event("saved", m, 3, game=gid), self.sup.output())
        self.assertEqual(len(self.c.events("saved", m, game=gid)), 1)

    def test_remove_and_add_again_keeps_playing_from_the_save(self):
        gid = self.install("counter", program=counter_program())
        self.launch_and_quit(gid, run_for=1.5)
        before = self.counter(gid)
        removed = self.c.call("remove", id=gid)
        self.assertTrue(removed["ok"], removed)
        self.assertTrue(removed["save_kept"], removed)
        self.assertEqual(self.counter(gid), before)
        self.assertEqual(self.install("counter", program=counter_program()), gid)
        self.launch_and_quit(gid, run_for=0.5)
        self.assertGreater(self.counter(gid), before)

    def test_the_jail_and_its_pids(self):
        gid = self.install("counter", program=counter_program())
        self.assertTrue(self.c.call("set_internet", id=gid, enabled=False)["ok"])
        m = self.c.mark()
        r = self.c.call("launch", game=gid)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("game") and time.monotonic() < deadline:
            time.sleep(0.05)
        p = self.sup.pidfile()
        self.assertEqual(p["bwrap"], r["pid"])
        self.assertEqual((parent_of(p["jail"]), parent_of(p["game"])), (p["bwrap"], p["jail"]))
        with open(f"/proc/{p['game']}/cmdline", "rb") as f:
            self.assertEqual(f.read().split(b"\0")[0], b"/app/bin/game")
        # Its own network namespace, with nothing in it but loopback (and
        # the kernel's fallback tunnels a new namespace gets, down).
        self.assertNotEqual(os.readlink(f"/proc/{p['game']}/ns/net"), os.readlink("/proc/self/ns/net"))
        with open(f"/proc/{p['game']}/net/dev") as f:
            ifaces = {line.split(":")[0].strip() for line in f.readlines()[2:]}
        self.assertIn("lo", ifaces)
        fallback_tunnels = {"tunl0", "gre0", "gretap0", "erspan0", "ip_vti0", "ip6_vti0", "sit0", "ip6tnl0", "ip6gre0"}
        self.assertLessEqual(ifaces - {"lo"}, fallback_tunnels, ifaces)
        with open(f"/proc/{p['game']}/environ", "rb") as f:
            env = dict(kv.split(b"=", 1) for kv in f.read().split(b"\0") if b"=" in kv)
        self.assertEqual((env[b"HOME"], env[b"COUCHMIX_SAVE_DIR"]), (b"/save", b"/save"))
        self.assertTrue(env[b"LD_PRELOAD"].endswith(b"couchmix-shim.so"), env)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        deadline = time.monotonic() + 3
        while any(alive(x) for x in (p["bwrap"], p["jail"], p["game"])) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual([x for x in (p["bwrap"], p["jail"], p["game"]) if alive(x)], [])

    def test_a_game_left_running_saves_as_the_next_supervisor_stops_it(self):
        """The supervisor killed with a game running: the shim's heartbeat
        stops, not the game, and the next supervisor's SIGTERM is SDL's
        quit, so the game saves as it goes."""
        gid = self.install("counter", program=counter_program())
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("game") and time.monotonic() < deadline:
            time.sleep(0.05)
        left = self.sup.pidfile()
        log = [e for e in self.sup.events() if e["kind"] == "launch"][-1]["log"]
        self.sup.kill()
        time.sleep(1.0)  # frames meanwhile, each a write to a heartbeat nobody reads
        self.assertTrue(alive(left["game"]), "the game plays on without its supervisor")
        self.c = self.sup.start()
        self.assertEqual([p for p in (left["bwrap"], left["jail"], left["game"]) if alive(p)], [])
        with open(log) as f:
            quit_at = [line.split()[-1] for line in f if line.startswith("counter: quit at ")]
        self.assertEqual(len(quit_at), 1, "it saved on SDL's quit")
        self.assertEqual(self.counter(gid), int(quit_at[0]))
        self.assertIsNone(self.sup.pidfile())

    def test_bwrap_killed_alone_takes_its_jail_with_it(self):
        gid = self.install("counter", program=counter_program())
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("game") and time.monotonic() < deadline:
            time.sleep(0.05)
        left = self.sup.pidfile()
        os.kill(left["bwrap"], signal.SIGKILL)
        self.assertEqual(self.ended(m)["detail"], "signal SIGKILL")
        deadline = time.monotonic() + 3
        while any(alive(p) for p in (left["jail"], left["game"])) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual([p for p in (left["jail"], left["game"]) if alive(p)], [])

    def test_coop_pause_through_the_shim(self):
        gid = self.install("counter", program=counter_program())
        m = self.c.mark()
        self.c.call("launch", game=gid)
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        time.sleep(0.5)
        self.assertTrue(self.c.call("home")["ok"])
        time.sleep(3.0)  # past the heartbeat deadline (2 s) while paused
        self.assertEqual(self.c.events("terminated", m), [], self.sup.output())
        sus = [e for e in self.sup.events() if e["kind"] == "runner_suspended"]
        self.assertEqual(len(sus), 1, self.sup.output())
        self.assertTrue(self.c.call("resume")["ok"])
        time.sleep(1.0)
        self.assertEqual(len([e for e in self.sup.events() if e["kind"] == "runner_resumed"]), 1)
        self.c.call("quit")
        self.assertEqual(self.ended(m)["reason"], "quit")
        self.assertGreater(self.counter(gid), sus[0]["frame"], "it played on after the pause")



if __name__ == "__main__":
    unittest.main()
