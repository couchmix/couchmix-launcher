"""Exercise hardware push and run with local SSH transport and a real supervisor."""
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile

from test_library_kit import (CONSOLE, DEFAULT_MANIFEST, Supervisor, cart, cart_manifest,
                              elf, fake_runner, put_tree, write_cart)
from runner import jail, pack
from library import dev_install


class HardwareDelta(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        state = self.home / "couchmix"
        state.mkdir()
        self.sup = Supervisor(str(state), runner=fake_runner(str(state)))
        self.addCleanup(self.sup.cleanup)
        self.client = self.sup.start()
        self.capture = self.home / "wire"
        # The actual CLI selects Console, quotes its SSH command, and runs its
        # normal embedded agent. Record all client bytes before forwarding.
        ssh = self.home / "ssh"
        ssh.write_text('#!/bin/sh\nfor cmd do :; done\ntee "$WIRE" | sh -c "$cmd"\n')
        ssh.chmod(0o755)
        self.env = dict(os.environ, PATH=str(self.home) + ":" + os.environ["PATH"],
                        HOME=str(self.home), XDG_CONFIG_HOME=str(self.home / "config"),
                        WIRE=str(self.capture), COUCHMIX_SOCKET=self.sup.sock)
        self.carts = state / "carts"
        self.base = state / "dev-trees"
        self.cart = self.carts / "probe.cmx"
        self.asset = os.urandom(512 * 1024)
        put_tree(tmp.name, "probe", files=[("assets/level", self.asset), ("code", b"one")])
        self.source = self.home / "probe"
        (self.home / "couchmix-dev.json").write_text(json.dumps({"name": "probe", "cart": "probe"}))

    def command(self, *args):
        tool = Path(CONSOLE).parent / "dev/couchmix-dev"
        return [sys.executable, tool, "--console", "local", *args]

    def cli(self, *args):
        result = subprocess.run(self.command(*args),
                                cwd=self.home, env=self.env, capture_output=True, text=True, timeout=50)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + self.sup.output())
        return self.capture.read_bytes()

    def install(self):
        rec = dev_install.locator_record(self.base, self.cart)
        self.assertEqual(rec["sha256"], dev_install.cart_digest(self.cart))
        return self.base / ".installed-v1" / rec["sha256"] / "root"

    def assert_delta_payloads(self, wire, *expected):
        stream = io.BytesIO(wire)
        payloads = []
        while line := stream.readline():
            request = json.loads(line)
            if request["op"] == "put":
                body = stream.read(request["size"])
                self.assertEqual(json.loads(stream.readline())["sha256"], hashlib.sha256(body).hexdigest())
                if Path(request["path"]).name not in ("manifest.json", "files.json"):
                    payloads.append(body)
        self.assertCountEqual(payloads, expected)

    def test_growing_small_member_retains_large_archive_extents(self):
        # The resized file sorts first by name, as in the Wi-Fi benchmark.
        # Reusing unchanged bytes must also work on ext4 without reflinks.
        (self.source / "a-edited").write_bytes(b"a" * (12 * 1024 + 17))
        self.cli("push", "probe")
        previous_inode = (self.install() / "assets/level").stat().st_ino
        with zipfile.ZipFile(self.cart) as archive:
            self.assertEqual(archive.infolist()[1].filename, "assets/level")
        for byte in (b"b", b"c"):
            new = byte * (32 * 1024 + 19)
            (self.source / "a-edited").write_bytes(new)
            self.assert_delta_payloads(self.cli("push", "probe"), new)
            with zipfile.ZipFile(self.cart) as archive:
                self.assertEqual(archive.read("a-edited"), new)
                self.assertEqual(archive.read("assets/level"), self.asset)
            self.assertEqual((self.install() / "assets/level").stat().st_ino, previous_inode)
            metrics = [e["extraction"] for e in self.sup.events()
                       if e.get("phase") == "installed" and e.get("extraction")][-1]
            self.assertLess(metrics["archive_bytes_written"], 64 * 1024)
            self.assertLess(metrics["archive_bytes_read_for_hash"], 64 * 1024)
            self.assertGreaterEqual(metrics["archive_bytes_reused"], len(self.asset))
            self.assertLess(metrics["archive_bytes_compared"], 64 * 1024)
            self.assertLess(metrics["source_bytes_hashed"], 64 * 1024)

    @unittest.skipIf(jail.seccomp is None, "launch with the test runner needs python3-seccomp")
    def test_push_then_edit_then_run(self):
        cold = self.cli("push", "probe", "--launch")
        self.assert_delta_payloads(cold, self.asset, elf(), b"one")
        old = self.install()
        pid = self.client.call("status")["pid"]
        self.assertIsNotNone(pid)
        receipt = (old.parent / "installed.json").read_bytes()
        (self.source / "code").write_bytes(b"edited version two")
        warm = self.cli("push", "probe")
        self.assert_delta_payloads(warm, b"edited version two")
        current = self.install()
        self.assertNotEqual(old, current)
        self.assertEqual((current / "assets/level").stat().st_ino, (old / "assets/level").stat().st_ino)
        self.assertEqual((old / "code").read_bytes(), b"one")
        self.assertEqual((old.parent / "installed.json").read_bytes(), receipt)
        self.assertEqual(self.client.call("status")["pid"], pid)

        (self.source / "code").write_bytes(b"third version")
        wire = self.cli("run")
        self.assert_delta_payloads(wire, b"third version")
        self.assertEqual(self.client.call("status")["state"], "running")
        self.assertNotEqual(self.client.call("status")["pid"], pid)
        self.assertEqual((self.install() / "code").read_bytes(), b"third version")

    @unittest.skipIf(jail.seccomp is None, "launch with the test runner needs python3-seccomp")
    def test_killing_cli_during_blob_upload_keeps_game_playing(self):
        self.cli("push", "probe", "--launch")
        pid = self.client.call("status")["pid"]
        old = self.install()
        (self.source / "code").write_bytes(b"partial transfer!" * 150000)
        # Pause the SSH transport after it starts forwarding the edited blob.
        # Killing the CLI now closes its pipe in the middle of Agent.send_bytes.
        pause = self.home / "pause-transfer.py"
        pause.write_text("""import os, sys, time
from pathlib import Path
gate = Path(os.environ["HOME"]) / "sending"
while data := os.read(0, 8192):
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
    if b"partial transfer!" in data and not gate.exists():
        gate.touch()
        while not gate.with_suffix(".resume").exists():
            time.sleep(.01)
""")
        ssh = self.home / "ssh"
        ssh.write_text('#!/bin/sh\nfor cmd do :; done\npython3 "$HOME/pause-transfer.py" | sh -c "$cmd"\n')
        with subprocess.Popen(self.command("run"), cwd=self.home, env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                until = time.monotonic() + 10
                while not (self.home / "sending").exists() and time.monotonic() < until:
                    time.sleep(.01)
                self.assertTrue((self.home / "sending").exists(), "client never started edited blob")
            finally:
                process.kill()
                process.wait(timeout=5)
                (self.home / "sending.resume").touch()
                process.communicate(timeout=10)
        frames = next((Path(self.sup.dirs["results"]) / "runs").glob("*.frames"))
        before = frames.stat().st_size
        until = time.monotonic() + 5
        while frames.stat().st_size == before and time.monotonic() < until:
            time.sleep(.02)
        self.assertGreater(frames.stat().st_size, before)
        status = self.client.call("status")
        self.assertEqual((status["pid"], status["state"]), (pid, "running"))
        self.assertEqual(self.install(), old)
        self.assertEqual((old / "code").read_bytes(), b"one")
        self.assertTrue(self.client.call("prepare_dev_cart", cart="probe.cmx")["ready"])

    def stage(self, files, *, manifest=None, wrong_archive_hash=False):
        stage = self.carts / (".push-" + secrets.token_hex(8) + ".delta.tmp")
        stage.mkdir()
        archive = io.BytesIO()
        table = {}
        with zipfile.ZipFile(archive, "w") as z:
            pack.write_prefix(z, pack.embedded_object(manifest or DEFAULT_MANIFEST))
            for name, (data, mode) in sorted(files.items()):
                sha = hashlib.sha256(data).hexdigest()
                table[name] = {"sha256": sha, "size": len(data), "mode": mode}
                z.writestr(pack.stored_info(name, len(data), mode), data)
        data = archive.getvalue()
        desc = cart_manifest(data, manifest or DEFAULT_MANIFEST, cart_url=self.cart.name)
        if wrong_archive_hash:
            desc["cart"]["sha256"] = "0" * 64
        sidecar = json.dumps(desc).encode()
        (stage / "files.json").write_text(json.dumps(table))
        (stage / "manifest.json").write_bytes(sidecar)
        identity = hashlib.sha256(
            (hashlib.sha256(data).hexdigest() + ":" + hashlib.sha256(sidecar).hexdigest()).encode()
        ).hexdigest()
        request = dict(cart=self.cart.name, expected_sha256=identity, expected_size=len(data))
        return stage, request, table

    @unittest.skipIf(jail.seccomp is None, "launch with the test runner needs python3-seccomp")
    def test_rejects_bad_candidates_before_touching_running_install(self):
        self.cli("push", "probe", "--launch")
        old = self.install()
        pid = self.client.call("status")["pid"]
        for fault in ("digest", "symlink", "mode", "path", "elf", "manifest", "archive-hash"):
            with self.subTest(fault=fault):
                files = {"bin/game": (b"bad program" if fault == "elf" else elf(), 0o755),
                         "changed": (b"replacement", 0o644)}
                manifest = {**DEFAULT_MANIFEST, "exec": ["absent"]} if fault == "manifest" else None
                stage, request, table = self.stage(files, manifest=manifest, wrong_archive_hash=fault == "archive-hash")
                if fault == "mode":
                    table["changed"]["mode"] = 0o4777
                if fault == "path":
                    table["../outside"] = table.pop("changed")
                (stage / "files.json").write_text(json.dumps(table))
                for name, (data, _) in files.items():
                    path = stage / hashlib.sha256(data).hexdigest()
                    if name == "changed" and fault == "symlink":
                        (self.home / "outside").write_bytes(data)
                        path.symlink_to(self.home / "outside")
                    else:
                        path.write_bytes(b"forged data" if name == "changed" and fault == "digest" else data)
                reply = self.client.call("prepare_dev_cart", staged_delta=stage.name, **request)
                self.assertFalse(reply["ok"], reply)
                self.assertEqual(self.install(), old)
                self.assertEqual(self.client.call("status")["pid"], pid)
                self.assertEqual((old / "code").read_bytes(), b"one")

    @unittest.skipIf(jail.seccomp is None, "launch with the test runner needs python3-seccomp")
    def test_interleaved_push_and_mode_change(self):
        self.cli("push", "probe", "--launch")
        old = self.install()
        old_asset = old / "assets/level"
        files = {"bin/game": (elf(), 0o755), "assets/level": (self.asset, 0o644),
                 "code": (b"first client", 0o644)}
        stage, request, _ = self.stage(files)
        plan = self.client.call("prepare_dev_cart", delta_plan=stage.name, **request)
        self.assertTrue(plan["ok"], plan)
        first_sha = hashlib.sha256(b"first client").hexdigest()
        self.assertEqual(plan["missing"], [first_sha])
        (stage / first_sha).write_bytes(b"first client")
        # The second session changes the mode of the asset the first session
        # planned to borrow. A stale plan must never chmod a shared inode.
        (self.source / "assets/level").chmod(0o755)
        self.assert_delta_payloads(self.cli("push", "probe"))
        second = self.install()
        self.assertEqual(stat.S_IMODE(old_asset.stat().st_mode), 0o644)
        second_asset = second / "assets/level"
        self.assertEqual(stat.S_IMODE(second_asset.stat().st_mode), 0o755)
        self.assertNotEqual(old_asset.stat().st_ino, second_asset.stat().st_ino)
        result = self.client.call("prepare_dev_cart", staged_delta=stage.name, **request)
        if result["ok"]:
            self.assertEqual(self.install().parent.name, request["expected_sha256"])
            self.assertEqual(stat.S_IMODE((self.install() / "assets/level").stat().st_mode), 0o644)
        else:
            self.assertEqual(self.install(), second)
        self.assertEqual(stat.S_IMODE(old_asset.stat().st_mode), 0o644)

    def test_arbitrary_prepacked_upload_remains_byte_exact(self):
        data = cart(files=[("random.bin", self.asset)])
        prepacked = self.home / "probe.cmx"
        write_cart(str(prepacked), data)
        self.assertIn(data, self.cli("push", str(prepacked)))
        self.assertEqual(self.cart.read_bytes(), data)
        self.assertNotIn(data, self.cli("push", str(prepacked)))
        self.assertEqual((self.install() / "random.bin").read_bytes(), self.asset)
