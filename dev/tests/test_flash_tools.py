"""Verified native tools, explicit offline overrides and scoped Windows driver binding."""
import hashlib
import io
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cli_common import Fail
from kit import flash_tools as ft
from kit import flash_host
from kit import artifacts


class FlashToolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.cache = self.root / "cache"
        self.enterContext(mock.patch.object(ft, "cache_dir", return_value=self.cache))
        self.enterContext(mock.patch.dict(os.environ, {"COUCHMIX_FLASH_USE_PATH": "", "COUCHMIX_FLASH_TOOLS_DIR": ""}))

    def test_install_and_verify_cached_tool(self):
        self.assertEqual(ft.REPO, "couchmix/flash-tools")
        payload = b"binary"
        asset = "rpiboot-linux-x64"
        path = self.cache / "rpiboot"
        self.enterContext(mock.patch.dict(ft.SHA256, {asset: hashlib.sha256(payload).hexdigest()}))
        with mock.patch.object(ft, "_release_stream", side_effect=lambda url: io.BytesIO(payload)) as fetch:
            self.assertEqual(ft._install(asset, path, executable=True), path)
            self.assertEqual(fetch.call_args.args[0],
                             f"https://github.com/couchmix/flash-tools/releases/download/{ft.RELEASE}/{asset}")
            ft._install(asset, path, executable=True)
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(path.read_bytes(), payload)
            self.assertTrue(os.access(path, os.X_OK))
            path.write_bytes(b"corrupt")
            ft._install(asset, path, executable=True)
            self.assertEqual(fetch.call_count, 2)
        with mock.patch.object(ft, "_release_stream", return_value=io.BytesIO(b"wrong")):
            other = self.cache / "other-tool"
            with self.assertRaisesRegex(Fail, "SHA-256"):
                ft._install(asset, other, executable=True)
            self.assertEqual(list(self.cache.iterdir()), [path])

    @unittest.skipUnless(shutil.which("openssl"), "openssl generates the local mock server certificate")
    def test_release_download_over_tls(self):
        server_key, cert = self.root / "key", self.root / "cert"
        subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "1",
                        "-keyout", server_key, "-out", cert, "-subj", "/CN=localhost",
                        "-addext", "subjectAltName=IP:127.0.0.1"], check=True, capture_output=True)
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"firmware")
            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, server_key)
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=cert)))
        self.enterContext(mock.patch.object(artifacts, "_HTTPS_OPENER", opener))
        local = f"https://127.0.0.1:{server.server_port}/firmware"
        self.enterContext(mock.patch.object(ft, "_release_stream", side_effect=lambda _: artifacts._release_stream(local)))
        self.enterContext(mock.patch.dict(ft.SHA256, {"firmware": hashlib.sha256(b"firmware").hexdigest()}))
        self.assertEqual(ft._install("firmware", self.cache / "file").read_bytes(), b"firmware")

    def test_resolve_board_and_explicit_overrides(self):
        self.enterContext(mock.patch.object(ft, "_target", return_value="linux-arm64"))
        self.enterContext(mock.patch.object(ft.sys, "platform", "linux"))
        with mock.patch.object(ft, "_install", side_effect=lambda asset, path, **kwargs: path) as install:
            selected = ft.resolve("rock5c")
            self.assertEqual(selected.executable.name, "rkdeveloptool")
            self.assertEqual(selected.payload.name, ft.LOADER)
            self.assertEqual([call.args[0] for call in install.call_args_list],
                             ["LICENSES.txt", "rkdeveloptool-linux-arm64", ft.LOADER])
        os.environ["COUCHMIX_FLASH_USE_PATH"] = "1"
        with mock.patch.object(ft, "_install", side_effect=lambda a, p, **k: p), \
             mock.patch.object(shutil, "which", return_value=str(self.root / "local")):
            self.assertEqual(ft.resolve("pi5").executable, self.root / "local")

        os.environ["COUCHMIX_FLASH_TOOLS_DIR"] = str(self.root)
        binary = self.root / "rpiboot"
        binary.touch(mode=0o700)
        payload = self.root / "mass-storage-gadget64"
        payload.mkdir()
        with mock.patch.object(ft, "_release_stream", side_effect=AssertionError("offline")):
            with self.assertRaisesRegex(Fail, "missing file"):
                ft.resolve("pi5")
            for name in ft.PI_FILES:
                (payload / name).write_bytes(b"x")
            self.assertEqual(ft.resolve("pi5"), ft.FlashTools(binary, payload))

    def test_driver_install_only_for_matching_unbound_device(self):
        self.enterContext(mock.patch.object(ft.sys, "platform", "win32"))
        runner = self.enterContext(mock.patch.object(ft, "_install_windows_driver"))
        command = self.enterContext(mock.patch.object(ft, "_driver_command", return_value=["pinned-helper"]))
        bound = flash_host.Recovery("rk3588", "usb-port", True, False)
        unbound = flash_host.Recovery("rk3588", "usb-port", False, True)
        with mock.patch.object(flash_host, "recovery_devices", return_value=[bound]):
            ft.ensure_windows_driver(unbound)
            with self.assertRaisesRegex(Fail, "original USB port"):
                ft.ensure_windows_driver(flash_host.Recovery("rk3588", "other-port", False, True))
        command.assert_not_called()
        with mock.patch.object(flash_host, "recovery_devices", side_effect=[[unbound], [unbound], [bound]]):
            ft.ensure_windows_driver(unbound)
        runner.assert_called_once_with(["pinned-helper"])
        with mock.patch.object(flash_host, "recovery_devices", side_effect=[[unbound], []]):
            with self.assertRaisesRegex(Fail, "changed"):
                ft.ensure_windows_driver(unbound)
        runner.assert_called_once()

    def test_platforms(self):
        for platform, machine, expected in [("win32", "ARM64", "windows-arm64"),
                                            ("darwin", "x86_64", "darwin-x64"),
                                            ("linux", "aarch64", "linux-arm64")]:
            with mock.patch.object(sys, "platform", platform), mock.patch.object(ft.platform, "machine", return_value=machine):
                self.assertEqual(ft._target(), expected)

    def test_flash_tools_release_targets_dedicated_repo(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "flash_tools_release", Path(__file__).resolve().parents[1] / "flash-tools/release.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(mod.SOURCE_REPO, "couchmix/couchmix-launcher")
        self.assertEqual(mod.REPO, "couchmix/flash-tools")

        hashes = {"tool-a": hashlib.sha256(b"payload-a").hexdigest()}
        folder = self.root / "release-in"
        folder.mkdir()
        (folder / "tool-a").write_bytes(b"payload-a")
        calls = []
        remote = None

        def fake_gh(*args, missing_ok=False, token=None):
            nonlocal remote
            calls.append(args)
            if args == ("api", "repos/couchmix/flash-tools", "--jq", ".visibility"):
                return "public"
            if args[:2] == ("release", "create"):
                self.assertIn("-R", args)
                self.assertEqual(args[args.index("-R") + 1], "couchmix/flash-tools")
                self.assertNotIn("--target", args)
                self.assertNotIn("--prerelease", args)
                remote = {"tagName": args[2], "isDraft": True, "body": args[args.index("--notes") + 1], "assets": []}
                return ""
            if args[:2] == ("release", "upload"):
                for path_str in args[5:]:
                    p = Path(path_str)
                    remote["assets"].append({"name": p.name, "digest": "sha256:" + hashlib.sha256(p.read_bytes()).hexdigest()})
                return ""
            if args[:2] == ("release", "edit"):
                self.assertIn("--draft=false", args)
                self.assertNotIn("--prerelease", args)
                remote["isDraft"] = False
                return ""
            raise AssertionError(args)

        with mock.patch.object(mod, "SHA256", hashes), \
             mock.patch.object(mod, "_gh", side_effect=fake_gh), \
             mock.patch.object(mod, "_release", side_effect=lambda repo, tag: None if remote is None else dict(remote)):
            mod.publish(folder, "ab" * 20, hashes)
        self.assertFalse(remote["isDraft"])
        self.assertIn("Build commit: " + "ab" * 20, remote["body"])

    def test_resolve_fastboot_and_openabl(self):
        fb_bin = self.root / "fastboot"
        fb_bin.write_bytes(b"#!/bin/sh\n")
        fb_bin.chmod(0o755)
        with mock.patch.object(shutil, "which", return_value=str(fb_bin)):
            tools = ft.resolve("odin2portal")
        self.assertEqual(tools.executable, fb_bin)
        self.assertEqual(tools.payload, fb_bin.parent)

        abl_payload = b"\x7fELFopenabl"
        abl_sha = hashlib.sha256(abl_payload).hexdigest()
        spec = {"filename": "abl_signed-SM8550.elf", "url": "https://example.invalid/abl.elf", "sha256": abl_sha}
        with mock.patch.object(ft, "cache_root", return_value=self.cache), \
             mock.patch.dict(ft.OPENABL_ASSETS, {"odin2portal": spec}), \
             mock.patch.object(ft, "_release_stream", side_effect=lambda url: io.BytesIO(abl_payload)) as fetch:
            abl = ft.resolve_openabl("odin2portal")
            self.assertEqual(abl.read_bytes(), abl_payload)
            self.assertEqual(ft.resolve_openabl("odin2portal"), abl)
            self.assertEqual(fetch.call_count, 1)
        bad_spec = dict(spec, sha256="0" * 64)
        with mock.patch.object(ft, "cache_root", return_value=self.cache), \
             mock.patch.dict(ft.OPENABL_ASSETS, {"odin2portal": bad_spec}), \
             mock.patch.object(ft, "_release_stream", return_value=io.BytesIO(b"tampered")):
            abl.unlink()
            with self.assertRaisesRegex(Fail, "SHA-256"):
                ft.resolve_openabl("odin2portal")
