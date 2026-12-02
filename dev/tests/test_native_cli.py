"""Native project, pairing and terminal behavior that can be checked offline."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import errno
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

from test_tool import TOOL, elf, load_tool, make_tree

DEV = Path(TOOL).parent
sys.path.insert(0, str(DEV))
import terminal_ui


class NativeCLI(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cli = load_tool()

    def test_installed_zipapp_scaffolds_outside_checkout(self):
        app = self.root / "couchmix.pyz"
        subprocess.run([sys.executable, DEV / "build-zipapp.py", "-o", app], check=True)
        project = self.root / "sample game"
        command = [sys.executable, "-I", app, "new", str(project), "--template", "sdl3"]
        subprocess.run(command, cwd=self.root, check=True, capture_output=True)
        cfg = json.loads((project / "couchmix-dev.json").read_text())
        self.assertEqual(cfg["build"], "python3 build.py")
        self.assertEqual(cfg["toolchain"], "couchmix-1")
        self.assertEqual(json.loads((project / "manifest.json").read_text())["name"], project.name)
        self.assertTrue((project / "cover.png").read_bytes().startswith(b"\x89PNG"))
        self.assertIn("couchmix pair", (project / "AGENTS.md").read_text())
        main = project / "src/main.c"
        main.write_text("developer edits")
        r = subprocess.run(command, cwd=self.root, capture_output=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(main.read_text(), "developer edits")

    def test_pairing_and_discovery_show_the_installed_command(self):
        from test_pair import CLIENT_KEY, FakeConsole, ID
        app = self.root / "couchmix.pyz"
        subprocess.run([sys.executable, DEV / "build-zipapp.py", "-o", app], check=True)
        pub = self.root / "example.pub"
        pub.write_text(CLIENT_KEY)
        console = FakeConsole()
        self.addCleanup(console.close)
        label = "Living room couchmix-dev pair"
        for tool, name in ((app, "couchmix"), (TOOL, "couchmix-dev")):
            with self.subTest(name):
                config = self.root / name
                def cli(*args):
                    return subprocess.run(
                        [sys.executable, "-I", tool, *args], cwd=self.root,
                        capture_output=True, text=True, timeout=10,
                        env={**os.environ, "XDG_CONFIG_HOME": str(config)},
                    )
                failure = cli("use", label)
                self.assertEqual(failure.returncode, 1)
                self.assertEqual(failure.stderr.strip(),
                                 f"{name}: no paired console {label!r}: {name} find, then {name} pair")
                missing = json.loads(cli("pair", "--finish", "--json").stdout)
                self.assertEqual(missing, {"status": "failed", "error": f"no pairing is waiting: run {name} pair first"})
                reply = cli("pair", "--json", "--key", str(pub), "--console", "127.0.0.1",
                            "--port", str(console.port))
                self.assertEqual(reply.returncode, 0, reply.stderr)
                self.assertIn(f"run {name} pair --code <code>", json.loads(reply.stdout)["instruction"])
                self.assertTrue((config / "couchmix-dev/pairing.json").is_file())
                matched = cli("pair", "--code", console.code, "--no-wait", "--json")
                self.assertIn(f"{name} pair --finish", json.loads(matched.stdout)["instruction"])
                paired = cli("pair", "--finish")
                self.assertEqual(paired.returncode, 0, paired.stderr)
                self.assertIn(f"{name} push game.cmx", paired.stdout)
                hint = runpy.run_path(str(tool))["find_hint"]
                found = {"name": label, "id": ID, "next": "pair", "default": False}
                self.assertEqual(hint([found], {}, [], {}), f"{label}: pair with it: {name} pair --console {ID}")

    def test_sim_host_diagnostics_are_lazy(self):
        cli = self.cli
        with patch.object(cli.platform, "system", return_value="Linux"), patch.object(
                cli.os, "access", return_value=False):
            self.assertIn("/dev/kvm", cli.sim_unavailable())
        with patch.object(cli.platform, "system", return_value="Darwin"), patch.object(
                cli.platform, "machine", return_value="x86_64"), patch.object(cli.subprocess, "run") as run:
            run.return_value.stdout = b"0\n"
            self.assertIn("Apple Silicon", cli.sim_unavailable())
            run.return_value.stdout = b"1\n"
            self.assertIsNone(cli.sim_host_issue())
        with patch.object(cli.platform, "system", return_value="Windows"), patch.object(
                cli, "windows_hypervisor_present", return_value=False):
            self.assertIn("Windows Hypervisor Platform", cli.sim_unavailable())
            self.assertIn("msb doctor", cli.sim_unavailable())
        with patch.object(cli, "sim_host_issue", side_effect=AssertionError("hardware path probed the sim")), \
                patch.object(cli, "load_consoles", return_value={"default":None, "consoles":{}}):
            from argparse import Namespace
            self.assertIsInstance(cli.make_target(Namespace(target="console", console="devbox"), {}), cli.Console)

    @unittest.skipUnless(shutil.which("ssh-keygen"), "requires OpenSSH")
    def test_first_pair_creates_its_own_key_and_recovers_missing_public_file(self):
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root)):
            line, pub, private = self.cli.pair_key(None)
            self.assertTrue(line.startswith("ssh-ed25519 "))
            self.assertEqual(Path(private), self.root / "couchmix-dev/id_ed25519")
            original = Path(private).read_bytes()
            Path(pub).unlink()
            self.assertEqual(line, self.cli.pair_key(None)[0])
            self.assertEqual(original, Path(private).read_bytes())

    def test_windows_acl_replaces_all_explicit_and_inherited_rules(self):
        path = self.root / "private key"
        def restore(command, *, check, stdout):
            self.assertEqual(command[:3], ["icacls.exe", str(self.root), "/restore"])
            self.assertEqual(command[4:], ["/q"])
            self.assertTrue(check)
            acl = Path(command[3]).read_bytes().decode("utf-16")
            self.assertEqual(acl, "private key\r\nD:P(A;;FR;;;S-1-5-21-33)\r\n")
        with patch.object(subprocess, "check_output", return_value=b'"DOMAIN\\\xff","S-1-5-21-33"\r\n') as who, \
                patch.object(subprocess, "run", side_effect=restore) as command:
            self.cli.secure_windows_key(str(path))
        who.assert_called_once_with(["whoami.exe", "/user", "/fo", "csv", "/nh"])
        command.assert_called_once()

    @unittest.skipUnless(shutil.which("ssh-keygen"), "requires OpenSSH")
    def test_repair_secures_existing_managed_key_and_skips_custom_key(self):
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root)):
            line, pub, private = self.cli.pair_key(None)
            custom = self.root / "custom.pub"
            custom.write_text(line)
            original = Path(private).read_bytes()
            with patch.object(sys, "platform", "win32"), \
                    patch.object(self.cli, "windows_key_lock", return_value=nullcontext()), \
                    patch.object(self.cli, "secure_windows_key") as secure:
                for case in ("existing", "no public key", "stale public key"):
                    if case == "no public key":
                        Path(pub).unlink()
                    elif case == "stale public key":
                        Path(pub).write_text("stale public key")
                    self.assertEqual(self.cli.pair_key(None)[0], line)
                    secure.assert_called_once_with(private)
                    secure.reset_mock()
                self.assertEqual(self.cli.pair_key(str(custom))[0], line)
                secure.assert_not_called()
            self.assertEqual(Path(private).read_bytes(), original)

    @unittest.skipUnless(shutil.which("ssh-keygen"), "requires OpenSSH")
    def test_concurrent_first_pairs_use_same_key(self):
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root)):
            with ThreadPoolExecutor(max_workers=6) as pool:
                keys = list(pool.map(self.cli.pair_key, [None] * 6))
            self.assertEqual(len(set(keys)), 1)
            line, _, private = keys[0]
            derived = subprocess.check_output(["ssh-keygen", "-y", "-f", private], text=True)
            self.assertEqual(line.split()[:2], derived.split()[:2])

    def test_windows_nics_keep_direct_ethernet(self):
        result = subprocess.CompletedProcess(["powershell"], 0, "127.0.0.1\n169.254.19.2\n192.168.1.9\n")
        with patch.object(sys, "platform", "win32"), patch.object(subprocess, "run", return_value=result) as run:
            self.assertEqual(self.cli.local_ipv4s(), ["169.254.19.2", "192.168.1.9"])
        self.assertIn("Get-NetIPAddress", run.call_args.args[0][-1])

    def test_macos_direct_pair_shows_privacy_pane_when_network_access_fails(self):
        args = argparse.Namespace(key=None, name=None, console="192.168.1.18", port=7979)
        target = {"id": None, "name": args.console, "addrs": [args.console], "port": args.port}
        with patch.object(sys, "platform", "darwin"), patch.object(self.cli, "load_consoles"), \
                patch.object(self.cli, "pair_key", return_value=("key", "pub", "private")), \
                patch.object(self.cli, "pick_console", return_value=target), \
                patch.object(self.cli, "pair_exchange", side_effect=OSError(errno.EHOSTUNREACH, "No route")):
            with self.assertRaisesRegex(self.cli.Fail, "Privacy_LocalNetwork"):
                self.cli.pair_begin(args)

    def test_windows_authored_project_paths_are_canonical_in_cart(self):
        tree = self.root / "cart"
        make_tree(str(tree), manifest={"couchmix": 1, "exec": [r"bin\game"]})
        (self.root / "couchmix-dev.json").write_text(json.dumps({
            "cart": "cart", "watch": [r"cart\**\*"], "build": "example"}))
        project = self.cli.find_project(self.root)
        self.assertEqual(project.built(), "cart/bin/game")
        self.assertIn("cart/manifest.json", project.scan())
        packed, temp = project.packed()
        self.addCleanup(shutil.rmtree, temp)
        self.assertEqual(json.loads(Path(packed + ".json").read_text())["exec"], ["bin/game"])
        with zipfile.ZipFile(packed) as archive:
            self.assertIn("bin/game", archive.namelist())
        ns = {}
        exec(self.cli.AGENT, ns)
        self.assertTrue(ns["inside"](r"carts\test.cmx").endswith("/carts/test.cmx"))
        with self.assertRaises(ValueError):
            ns["inside"](r"..\outside")

    def test_build_can_bundle_dependencies_for_an_existing_cart(self):
        tree = self.root / "cart"
        make_tree(tree, program=elf(needed=("libexample.so.1",)))
        vendor = self.root / "vendor"
        vendor.mkdir()
        (vendor / "libexample.so.1").write_bytes(elf(interp=False))
        (self.root / "couchmix-dev.json").write_text(json.dumps({
            "cart": "cart", "bundle_from": ["vendor"]}))
        command = [sys.executable, TOOL, "-C", str(self.root)]
        report = subprocess.run(command + ["check", "--static", "--json"], capture_output=True)
        self.assertNotEqual(report.returncode, 0)
        self.assertFalse((tree / "lib").exists())
        subprocess.run(command + ["build"], check=True, capture_output=True)
        self.assertEqual((tree / "lib/libexample.so.1").read_bytes(), (vendor / "libexample.so.1").read_bytes())

    def test_windows_terminal_hotkey(self):
        term = terminal_ui.Terminal()
        term.tty = True
        keyboard = Mock()
        keyboard.getwch.return_value = "R"
        with patch.object(os, "name", "nt"), patch.dict(sys.modules, msvcrt=keyboard):
            self.assertEqual(term.key(), "r")
            keyboard.getwch.return_value = "\x03"
            with self.assertRaises(KeyboardInterrupt):
                term.key()

    def test_watch_ignores_build_and_nested_patterns(self):
        (self.root / "src").mkdir()
        (self.root / ".gitignore").write_text("/build/\n*.o\n")
        (self.root / "src/.gitignore").write_text("generated.c\n")
        paths = dict.fromkeys(["build/cart/bin/game", "src/a.o", "src/generated.c", "src/main.c"])
        self.assertEqual(list(terminal_ui.visible_files(self.root, paths)), ["src/main.c"])

    def test_watch_patterns_without_git_respect_directory_boundaries(self):
        (self.root / ".gitignore").write_text(
            "/generated/*.c\ncache/\n!cache/keep\nsrc/**/draft.*\n"
            "assets/*\n!assets/cover.png\n" + r"\#scratch" + "\n")
        paths = dict.fromkeys(["generated/main.c", "generated/menu/main.c", "cache/keep",
                               "src/draft.c", "src/menu/draft.h", "src/main.c",
                               "assets/demo.png", "assets/cover.png", "#scratch"])
        with patch.object(terminal_ui.shutil, "which", return_value=None):
            visible = terminal_ui.visible_files(self.root, paths)
        self.assertEqual(set(visible), {"generated/menu/main.c", "src/main.c", "assets/cover.png"})
