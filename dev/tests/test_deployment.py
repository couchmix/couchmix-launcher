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
        (self.game / "main.lua").write_text("function love.draw() end")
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
        inode = (self.target / "main.lua").stat().st_ino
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
        self.assertEqual({p.name for p in self.target.iterdir()}, {"cover.jpg", "main.lua"})
        self.assertEqual((self.target / "main.lua").stat().st_ino, inode)
        self.assertEqual(self.sync(True), 0)
        cmdev.play(self.agent, self.project)
        self.assertEqual(self.server.game, "dev:star-haul")

    def test_refusal_and_partial_upload_keep_the_last_accepted_game(self):
        self.sync()
        previous = (self.target / "main.lua").read_bytes()
        (self.game / "main.lua").write_text("changed")
        self.server.reject = True
        with self.assertRaisesRegex(cmdev.Fail, "invalid game"):
            self.sync()
        self.assertEqual((self.target / "main.lua").read_bytes(), previous)
        self.agent.op("begin", slug="star-haul", files={"game": ["a"*64, 0o755]})
        with self.assertRaises(cmdev.Fail):
            self.agent.op("put", path="game", data=b"wrong digest")
        self.agent.close()
        self.assertEqual((self.target / "main.lua").read_bytes(), previous)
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
        old_payload = (self.target / "main.lua").read_bytes()
        fd = os.open(self.target, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
            for change in ("second version", "third version"):
                (self.game / "main.lua").write_text(change)
                self.sync()
                kept, = self.target.parent.glob(".star-haul.stage-*")
                self.assertEqual((kept / "main.lua").read_bytes(), old_payload)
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
        self.assertEqual({p.name for p in self.target.iterdir()}, {".gitignore", "main.lua"})

    def test_native_scripts_without_unix_modes_become_executable_on_the_console(self):
        source = self.game / "game"
        source.write_text("#!/bin/sh\nexit 0\n")
        source.chmod(0o644)
        (self.game / ".itch.toml").write_text('[[actions]]\nname="play"\npath="game"\n')
        self.sync()
        self.assertEqual((self.target / "game").stat().st_mode & 0o777, 0o755)
        self.assertEqual(source.stat().st_mode & 0o777, 0o644)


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

    def test_scaffold_and_check_every_runtime_from_checkout_and_release_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "couchmix.pyz"
            subprocess.run([sys.executable, Path(TOOL).with_name("build-zipapp.py"), "-o", app], check=True)
            for cli in (Path(TOOL), app):
                for template in ("love", "godot", "web", "native"):
                    project = root / (cli.name + "-" + template)
                    subprocess.run([sys.executable, cli, "new", str(project), "--template", template],
                                   check=True, capture_output=True)
                    report = json.loads(subprocess.check_output([sys.executable, cli, "-C", str(project),
                                                                "check", "--json"]))
                    self.assertEqual(report["runtime"], template)
                    self.assertTrue((project / ".itch.toml").is_file())
                    self.assertTrue((project / "cover.png").is_file())
                    self.assertFalse((project / "couchmix-dev.json").exists())
