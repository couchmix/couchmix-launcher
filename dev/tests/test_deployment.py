"""Drive the real CLI, SSH guest and Unix socket against a temporary console."""
from contextlib import closing
import json
import os
from pathlib import Path
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from test_tool import TOOL, cmdev


class Peer(socketserver.StreamRequestHandler):
    def handle(self):
        console = self.server
        for line in self.rfile:
            msg = json.loads(line)
            cmd = msg["cmd"]
            reply = {"reply_to": cmd, "ok": True}
            if cmd == "dev_register":
                if console.reject:
                    reply.update(ok=False, error="invalid game")
                else:
                    console.record = msg
            elif cmd == "status":
                reply.update(game=console.game, state="running" if console.game else "idle")
            elif cmd == "launch":
                console.game = msg["id"]
                self.wfile.write((json.dumps({"event": "state", "state": "running", "game": console.game}) + "\n").encode())
            elif cmd == "quit":
                console.game = None
                self.wfile.write(b'{"event":"state","state":"idle"}\n')
            self.wfile.write((json.dumps(reply) + "\n").encode())


@unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux atomic directory exchange")
class DirectoryDeployment(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.game = self.root / "star-haul"
        self.game.mkdir()
        (self.game / "game").write_text("#!/bin/sh\nexit 0\n")
        (self.game / "game").chmod(0o755)
        socket = self.root / "supervisor.sock"
        from socketserver import ThreadingUnixStreamServer
        server = self.server = ThreadingUnixStreamServer(str(socket), Peer)
        server.daemon_threads = True
        server.record, server.reject, server.game = {}, False, None
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        class LocalSSH:
            def python(_, script, *args):
                return ["env", "HOME=" + tmp.name, "COUCHMIX_SOCKET=" + str(socket), sys.executable, "-c", script, *args]
        self.agent = cmdev.Agent(LocalSSH())
        self.addCleanup(self.agent.close)
        self.target = self.root / "couchmix/dev/star-haul"
        self.project = cmdev.Project(self.game)

    def sync(self, pinned=False):
        return cmdev.sync_game(self.agent, self.project, pinned)

    def test_sync_and_relaunch_preserve_files_and_apply_removals(self):
        (self.game / "obsolete").write_text("gone")
        self.assertEqual(self.sync(), 2)
        inode = (self.target / "game").stat().st_ino
        self.assertEqual(self.server.record["title"], "Star Haul")
        self.assertFalse(self.server.record["pinned"])
        cmdev.play(self.agent, self.project)
        (self.game / "obsolete").unlink()
        (self.game / "cover.jpg").write_bytes(b"new cover")
        (self.game / "couchmix-dev.json").write_text('{"name":"Test display title"}')
        self.project = cmdev.Project(self.game)
        self.assertEqual(self.sync(True), 1)
        self.assertEqual(self.server.record["title"], "Test display title")
        self.assertTrue(self.server.record["pinned"])
        self.assertEqual({p.name for p in self.target.iterdir()}, {"cover.jpg", "game"})
        self.assertEqual((self.target / "game").stat().st_ino, inode)
        self.assertEqual(self.sync(True), 0)
        cmdev.play(self.agent, self.project)
        self.assertEqual(self.server.game, "dev:star-haul")

    def test_refusal_and_partial_upload_keep_the_last_accepted_game(self):
        self.sync()
        previous = (self.target / "game").read_bytes()
        (self.game / "game").write_text("#!/bin/sh\necho changed\n")
        self.server.reject = True
        with self.assertRaisesRegex(cmdev.Fail, "invalid game"):
            self.sync()
        self.assertEqual((self.target / "game").read_bytes(), previous)
        self.agent.op("begin", slug="star-haul", files={"game": ["a"*64, 0o755]})
        with self.assertRaises(cmdev.Fail):
            self.agent.op("put", path="game", data=b"wrong digest")
        self.agent.close()
        self.assertEqual((self.target / "game").read_bytes(), previous)
        self.assertFalse(list(self.target.parent.glob(".star-haul.stage-*")))

    def test_concurrent_push_cannot_replace_unfinished_snapshot(self):
        self.agent.op("begin", slug="star-haul", files={})
        with closing(cmdev.Agent(self.agent.target)) as other:
            with self.assertRaisesRegex(cmdev.Fail, "Another deployment"):
                other.op("begin", slug="star-haul", files={})

        self.agent.op("finish")
        self.assertEqual(self.sync(), 1)

    def test_in_use_directory_survives_swaps_until_its_game_exits(self):
        import fcntl
        self.sync()
        old_payload = (self.target / "game").read_bytes()
        fd = os.open(self.target, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
            for change in ("second version", "third version"):
                (self.game / "game").write_text("#!/bin/sh\necho " + change + "\n")
                self.sync()
                kept, = self.target.parent.glob(".star-haul.stage-*")
                self.assertEqual((kept / "game").read_bytes(), old_payload)
        finally:
            os.close(fd)
        self.sync()
        self.assertFalse(list(self.target.parent.glob(".star-haul.stage-*")))

    def test_link_outside_project_refused_before_upload(self):
        (self.game / "bad-link").symlink_to(self.root)
        with self.assertRaisesRegex(cmdev.Fail, "escapes"):
            self.sync()
        self.assertFalse(self.target.exists())

    def test_new_project_inside_ignored_parent_keeps_its_own_file_rules(self):
        subprocess.run(["git", "init", "-q", self.root], check=True)
        (self.root / ".gitignore").write_text("star-haul/\n")
        (self.game / ".gitignore").write_text(".venv/\n*.bak\n")
        (self.game / ".venv").mkdir()
        (self.game / ".venv/python").symlink_to(sys.executable)
        (self.game / "scratch.bak").touch()
        self.sync()
        self.assertEqual({p.name for p in self.target.iterdir()}, {".gitignore", "game"})

    def test_native_scripts_without_unix_modes_become_executable_on_the_console(self):
        source = self.game / "game"
        source.write_text("#!/bin/sh\nexit 0\n")
        source.chmod(0o644)
        (self.game / "couchmix.json").write_text('{"exec":["game"]}')
        self.sync()
        self.assertEqual((self.target / "game").stat().st_mode & 0o777, 0o755)
        self.assertEqual(source.stat().st_mode & 0o777, 0o644)


@unittest.skipUnless(sys.platform.startswith("linux"), "the SSH guest runs on the console")
class FrameStats(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.guest = {"__name__": "guest"}
        exec(cmdev.AGENT, self.guest)

    def test_stats_from_the_newest_run(self):
        # Called here, at a set time. The Mac's python3 (3.9) starts each
        # process's time.monotonic() at its first call, so an agent in a
        # process of its own doesn't read this one's clock. On the console
        # its time.monotonic() is CLOCK_MONOTONIC, the frames' clock.
        ns = self.guest
        ns["CM"] = os.path.join(str(self.root), "couchmix")
        now = 1000.0
        ns["time"] = mock.Mock(monotonic=lambda: now)
        ns["screen_now"] = lambda: None
        runs = os.path.join(ns["CM"], "results", "runs")
        os.makedirs(runs)
        with open(os.path.join(runs, "000009-old.frames"), "w") as f:
            f.write("1 1\n")
        # The newest run: 60 fps for 3 s, one 50 ms frame, then the latest.
        ts = [now - 3.1 + i / 60 for i in range(180)]
        ts.append(ts[-1] + 0.05)
        with open(os.path.join(runs, "000010-game.frames"), "w") as f:
            f.writelines(f"{i} {int(t * 1e6)}\n" for i, t in enumerate(ts))
        s = ns["op_stats"]({"window": 5})
        self.assertEqual((s["run"], s["frames"]), ("000010-game.frames", 181))
        self.assertAlmostEqual(s["fps"], 180 / (179 / 60 + 0.05), delta=0.1)
        self.assertAlmostEqual(s["p50_ms"], 16.7, delta=0.2)
        self.assertAlmostEqual(s["max_ms"], 50.0, delta=0.2)
        self.assertLess(s["last_frame_age"], 1.0)
        # A window is the last so many seconds of frames.
        self.assertLess(ns["op_stats"]({"window": 1})["frames"], 70)

        # Concurrent presents can share a microsecond or arrive out of order.
        # A future/corrupt timestamp cannot provide a valid frame-rate sample.
        path = os.path.join(runs, "000010-game.frames")
        with open(path, "w") as f:
            f.write("1 999000000\n2 999000000\n3 9999999999\n4 " + "9" * 5000 + "\n")
        single_time = ns["op_stats"]({})
        self.assertEqual(single_time["frames"], 2)
        self.assertEqual(single_time["last_frame_age"], 1)
        self.assertNotIn("fps", single_time)
        with open(path, "a") as f:
            f.write("5 998500000\n")
        self.assertEqual(ns["op_stats"]({})["fps"], 4.0)

    def test_memory_from_the_scope_or_the_resident_set(self):
        game_memory = self.guest["game_memory"]
        proc, cg = os.path.join(str(self.root), "proc"), os.path.join(str(self.root), "cg")
        scope = "/user.slice/user-1000.slice/user@1000.service/app.slice/couchmix-game-77-3.scope"
        os.makedirs(os.path.join(proc, "42"))
        os.makedirs(cg + scope)
        for name, v in (("memory.current", "52428800\n"), ("memory.peak", "62914560\n"), ("memory.max", "1073741824\n")):
            with open(cg + scope + "/" + name, "w") as f:
                f.write(v)
        with open(os.path.join(proc, "42", "cgroup"), "w") as f:
            f.write("0::" + scope + "\n")
        with open(os.path.join(proc, "42", "status"), "w") as f:
            f.write("Name:\tgame\nVmHWM:\t  300000 kB\nVmRSS:\t  200000 kB\n")
        self.assertEqual(game_memory(42, proc, cg), {"source": "scope", "current": 52428800, "peak": 62914560,
                                                     "max": 1073741824})
        with open(os.path.join(proc, "42", "cgroup"), "w") as f:
            f.write("0::/\n")  # no scope: the sim's --no-scope
        self.assertEqual(game_memory(42, proc, cg), {"source": "rss", "current": 200000 * 1024,
                                                     "peak": 300000 * 1024})
        # 42 is the jail (bwrap), and the game is under it: theirs together.
        for pid, ppid, rss in ((42, 1, 2000), (50, 42, 1000), (77, 50, 120000), (90, 1, 5)):
            os.makedirs(os.path.join(proc, str(pid)), exist_ok=True)
            with open(os.path.join(proc, str(pid), "stat"), "w") as f:
                f.write(f"{pid} (a (b) c) S {ppid} 1 1 0\n")
            with open(os.path.join(proc, str(pid), "status"), "w") as f:
                f.write(f"Name:\tx\nVmHWM:\t  {rss * 2} kB\nVmRSS:\t  {rss} kB\n")
        self.assertEqual(game_memory(42, proc, cg), {"source": "rss", "current": 123000 * 1024,
                                                     "peak": 246000 * 1024})
        self.assertIsNone(game_memory(43, proc, cg))


class Templates(unittest.TestCase):
    def test_asset_preparation_extends_the_first_window_wait(self):
        project = mock.Mock(game="dev:pilot", title="Pilot")
        agent = mock.Mock()
        agent.sup.side_effect = [
            {"ok": True, "state": "idle"}, {"ok": True},
            {"ok": True, "state": "launching", "game": project.game, "preparing": True},
            {"ok": True, "state": "running", "game": project.game},
        ]
        def wait_for_timeout(_predicate, _mark, timeout):
            time.sleep(timeout)
        agent.wait.side_effect = wait_for_timeout
        with mock.patch.object(cmdev, "LAUNCH_WAIT", 0.01):
            cmdev.play(agent, project)
        self.assertEqual(agent.wait.call_count, 2)

    def test_scaffold_and_check_native_game_from_checkout_and_release_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "couchmix.pyz"
            subprocess.run([sys.executable, Path(TOOL).with_name("build-zipapp.py"), "-o", app], check=True)
            for cli in (Path(TOOL), app):
                project = root / (cli.name + "-game")
                subprocess.run([sys.executable, cli, "new", str(project)], check=True, capture_output=True)
                report = json.loads(subprocess.check_output([sys.executable, cli, "-C", str(project),
                                                            "check", "--json"]))
                self.assertEqual((report["runtime"], report["path"]), ("native", "bin/game"))
                self.assertTrue((project / "couchmix.json").is_file())
                self.assertTrue((project / "cover.png").is_file())
                self.assertTrue((project / ".github/workflows/release.yml").is_file())
