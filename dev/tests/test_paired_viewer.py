"""Pair-pinned CLI deployment from the viewer with an isolated local SSH server."""
import asyncio
import getpass
import json
import os
from pathlib import Path
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest

try:
    from aiohttp.test_utils import TestClient, TestServer
except ImportError:
    TestClient = None

from test_tool import FakeSupervisor, load_tool

DEV = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEV / "console"))
CID = "aabbccddeeff"
SSHD = shutil.which("sshd") or ("/usr/sbin/sshd" if Path("/usr/sbin/sshd").exists() else None)


@unittest.skipUnless(TestClient, "requires guest aiohttp")
class AttachmentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from viewer_server import application
        tmp = tempfile.TemporaryDirectory(dir=Path.home(), prefix=".couchmix-viewer-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("core", "vendor"):
            (self.root / name).mkdir()
        app = application(self.root, 1, self.root / "input.sock")
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.origin = str(self.client.make_url("/")).rstrip("/")

        tab = await self.client.ws_connect("/ws/viewer", origin=self.origin)
        self.addAsyncCleanup(tab.close)
        self.control_headers = {"Origin": self.origin, "X-Couchmix-Viewer": (await tab.receive_json())["token"]}

    async def push(self):
        return await self.client.post("/api/push-tv", headers=self.control_headers)

    async def test_click_during_rebuild_pushes_latest_successful_snapshot(self):
        from viewer_push import Attachment
        from unittest.mock import Mock
        deploy = Mock()
        host = Attachment(5901, deploy, lambda: True, None, None, lambda msg: None)
        for name in ("first", "second"):
            (self.root / name).mkdir()
        host.remember("first.cmx", str(self.root / "first"), "one")
        headers = {"X-Couchmix-Dev": host.token}
        offer = host.offer
        await self.client.post("/_dev/tv", headers=headers, json={"offer": offer, "result": None})
        self.assertEqual((await self.push()).status, 200)
        host.remember("second.cmx", str(self.root / "second"), "two")
        response = await self.client.post("/_dev/tv", headers=headers,
                                          json={"offer": host.offer, "result": host.result})
        self.assertEqual(await response.json(), {"push": offer})
        host.pending = offer
        host.service()
        deploy.assert_called_once_with("second.cmx", "two")
        await self.client.post("/_dev/tv", headers=headers, json={"offer": host.offer, "result": host.result})
        self.assertEqual(await (await self.client.get("/api/push-tv")).json(), {"state": "pushed"})

    async def test_session_ownership_origin_and_expiry(self):
        from unittest.mock import patch
        token, offer = secrets.token_hex(32), secrets.token_hex(16)
        state = {"offer": offer, "result": None}
        for headers in ({"Origin": self.origin}, {"Origin": "null"}, {"Sec-Fetch-Site": "same-origin"}):
            response = await self.client.post("/_dev/tv", json=state, headers={
                "X-Couchmix-Dev": token, **headers})
            self.assertEqual(response.status, 403)
        self.assertEqual((await self.client.post("/_dev/tv", json=state)).status, 403)
        self.assertEqual((await self.push()).status, 409)
        host = {"X-Couchmix-Dev": token}
        r = await self.client.post("/_dev/tv", json=state, headers=host)
        self.assertEqual(await r.json(), {"push": None})
        self.assertEqual((await self.client.post("/_dev/tv", headers={"X-Couchmix-Dev": "f" * 64},
                                                json={"close": True})).status, 409)
        self.assertEqual((await self.client.post("/api/push-tv", headers={"Origin": "http://stranger.example"})).status, 403)
        self.assertEqual((await self.client.post("/api/push-tv", headers=self.control_headers,
                                                json={"host": "other"})).status, 400)
        self.assertEqual(await (await self.push()).json(), {"state": "pushing"})
        self.assertEqual((await self.push()).status, 409)
        for _ in range(2):
            r = await self.client.post("/_dev/tv", json=state, headers=host)
            self.assertEqual(await r.json(), {"push": offer})
        with patch("viewer_paired_tv.time", monotonic=lambda: time.monotonic() + 5):
            self.assertEqual(await (await self.client.get("/api/push-tv")).json(), {"state": "offline"})
        r = await self.client.post("/_dev/tv", json=state, headers=host)
        self.assertEqual(await r.json(), {"push": None})

    @unittest.skipUnless(os.name == "posix" and SSHD and shutil.which("ssh-keygen"),
                         "requires local OpenSSH client/server")
    async def test_foreground_dev_push_over_pinned_ssh(self):
        root = self.root
        home = root / "tv"
        carts = home / "couchmix/carts"
        carts.mkdir(parents=True)
        (home / "couchmix/results/runs").mkdir(parents=True)
        sup = FakeSupervisor(str(home))
        self.addCleanup(sup.close)
        settings = root / "config %x ${HOME}/couchmix-dev"
        settings.mkdir(parents=True)
        def key(name):
            path = root / name
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", path], check=True)
            return path, Path(str(path) + ".pub").read_text().split()[:2]
        server_key, public = key("host")
        identity, _ = key("client")
        user = getpass.getuser()
        (settings / "known_hosts").write_text(" ".join(["couchmix-" + CID, *public]) + "\n")
        (settings / "consoles.json").write_text(json.dumps({"default": CID, "consoles": {
            CID: {"user": user, "name": "Fixture TV", "key": str(identity), "addrs": ["127.0.0.1"]}}}))
        with socket.socket() as pick:
            pick.bind(("127.0.0.1", 0))
            port = pick.getsockname()[1]
        force = root / "console-login"
        force.write_text("#!/bin/sh\nexport HOME=" + shlex.quote(str(home)) +
                         "\nexport COUCHMIX_SOCKET=" + shlex.quote(str(home / "sup.sock")) +
                         '\nexec /bin/sh -c "$SSH_ORIGINAL_COMMAND"\n')
        force.chmod(0o700)
        cfg = root / "sshd_config"
        cfg.write_text(f"""ListenAddress 127.0.0.1
Port {port}
PidFile {root}/pid
HostKey {server_key}
AuthorizedKeysFile {identity}.pub
AllowUsers {user}
AuthenticationMethods publickey
PasswordAuthentication no
UsePAM no
DisableForwarding yes
PermitTTY no
ForceCommand {force}
""")
        ssh_log = open(root / "ssh.log", "wb")
        self.addCleanup(ssh_log.close)
        sshd = subprocess.Popen([SSHD, "-D", "-e", "-f", cfg], stdout=ssh_log, stderr=ssh_log)
        self.addCleanup(self.stop_process, sshd)
        project = root / "project"
        project.mkdir()
        (project / "game.cmx").write_bytes(b"successfully built")
        (project / "game.cmx.json").write_text("{}")
        (project / "couchmix-dev.json").write_text(json.dumps({
            "name": "sample", "cart": "game.cmx", "watch": ["trigger"]}))
        client_log = open(root / "cli.log", "wb")
        self.addCleanup(client_log.close)
        env = dict(os.environ, XDG_CONFIG_HOME=str(root / "config %x ${HOME}"),
                   COUCHMIX_DEV_SSH=f"-F {os.devnull} -p {port}", VIEWER_TEST_SSH_PORT=str(port))
        viewer_port = str(self.client.make_url("/").port)
        proc = subprocess.Popen([sys.executable, __file__, "--drive", "--target", "console",
                                 "--console", CID, "--viewer-port", viewer_port],
                                cwd=project, env=env, stdin=subprocess.DEVNULL, stdout=client_log, stderr=client_log)
        self.addCleanup(self.stop_process, proc)

        async def wait_state(state):
            for _ in range(150):
                reply = await self.client.get("/api/push-tv")
                if (await reply.json())["state"] == state:
                    return
                if proc.poll() is not None and state != "offline":
                    break
                await asyncio.sleep(.05)
            self.fail((root / "cli.log").read_text() + (root / "ssh.log").read_text())
        await wait_state("ready")
        self.assertEqual(sup.played, [b"successfully built"])
        # Remove only the uploaded test fixture. Its game keeps running, and
        # a broken subsequent build on the host must never become a TV push.
        (carts / "sample.cmx").unlink()
        (project / "game.cmx").write_bytes(b"partly rewritten output")
        sup.fail_prepare = ("bad_tree", "test refusal")
        await self.push()
        await wait_state("failed")
        self.assertFalse((carts / "sample.cmx").exists())
        sup.fail_prepare = None
        await self.push()
        await wait_state("pushed")
        self.assertEqual((carts / "sample.cmx").read_bytes(), b"successfully built")
        self.assertEqual(sup.played, [b"successfully built"])
        # The same address with the wrong server key cannot receive the cart.
        before = len(sup.prepared)
        self.stop_process(sshd)
        wrong_key, _ = key("wrong-host")
        wrong_cfg = root / "wrong.conf"
        wrong_cfg.write_text(cfg.read_text().replace("HostKey " + str(server_key), "HostKey " + str(wrong_key)))
        wrong = subprocess.Popen([SSHD, "-D", "-e", "-f", wrong_cfg], stdout=ssh_log, stderr=ssh_log)
        self.addCleanup(self.stop_process, wrong)
        await self.push()
        await wait_state("failed")
        self.assertEqual(len(sup.prepared), before)
        self.assertIn("HOST IDENTIFICATION HAS CHANGED", (root / "cli.log").read_text())
        self.stop_process(wrong)
        restored = subprocess.Popen([SSHD, "-D", "-e", "-f", cfg], stdout=ssh_log, stderr=ssh_log)
        self.addCleanup(self.stop_process, restored)
        await self.push()
        await wait_state("pushed")
        # Removing the host pin revokes the browser control in this session.
        (settings / "known_hosts").unlink()
        await wait_state("offline")
        self.assertEqual((await self.push()).status, 409)
        proc.send_signal(signal.SIGINT)

    @staticmethod
    def stop_process(proc):
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--drive"]:
        cli = load_tool()
        # The fixture listens on an ephemeral port. All remaining commands
        # are the unmodified CLI and real OpenSSH with a pinned host key.
        open_port = cli.port_open
        cli.port_open = lambda addr: open_port(addr, int(os.environ["VIEWER_TEST_SSH_PORT"]))
        sys.exit(cli.main(["dev", *sys.argv[2:]]))
    unittest.main()
