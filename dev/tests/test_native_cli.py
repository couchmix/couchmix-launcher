"""Native project, pairing and terminal behavior that can be checked offline."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext, redirect_stdout
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import socket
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
    def test_footer_reserves_rows_and_keeps_complete_fields_in_split_pane(self):
        terminal = terminal_ui.Terminal()
        terminal.tty, terminal.color, terminal.rows = True, False, 0
        url = "http://127.0.0.1:5901/"
        with patch.dict(os.environ, TERM="xterm"), redirect_stdout(io.StringIO()) as out, \
                patch.object(shutil, "get_terminal_size", return_value=os.terminal_size((42, 24))):
            terminal.hud("running  60.0 fps  p99 17.3 ms  312 MB", "q quit  r rebuild  p screenshot  t target  c check", url)
            self.assertTrue(out.getvalue().startswith("\n\n\n\033[1;22r"))
            self.assertIn(f"running  60.0 fps  {url}\033", out.getvalue())
            self.assertIn("q quit  r rebuild  p screenshot  t target\0338", out.getvalue())

    def test_windows_arm_host_rejected_before_scaffolding(self):
        with tempfile.TemporaryDirectory() as root:
            cli = load_tool()
            project = Path(root) / "unused"
            with patch.object(sys, "platform", "win32"), patch("sdk.host.windows_arch", return_value="aarch64"), \
                    self.assertRaises(SystemExit) as err, patch("sys.stderr"):
                cli.main(["new", str(project)])
            self.assertEqual(err.exception.code, 1)
            self.assertFalse(project.exists())

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cli = load_tool()

    def test_interactive_pack_and_audit_use_the_installed_kit(self):
        app = self.root / "kit.pyz"
        subprocess.run([sys.executable, DEV / "build-zipapp.py", "-o", app], check=True)
        tree = make_tree(str(self.root / "cart"), files=[("asset", b"sprites")])
        project = argparse.Namespace(cart=tree, tree=True, dir=self.temp.name, cfg={})
        expected = self.cli.cart_audit(project)
        hashes = self.cli.runner_modules()[1].PackHashes()
        with patch.object(self.cli, "ARCHIVE", str(app)), patch.object(sys, "path", sys.path.copy()):
            archive, tmp = self.cli.pack_tree(tree, "demo.cmx", hashes=hashes, tick=lambda: None)
            self.addCleanup(shutil.rmtree, tmp, True)
            self.assertEqual(self.cli.cart_digest(archive), hashes.digest)
            self.assertIn("asset", hashes.members)
            self.assertEqual(self.cli.cart_audit(project, tick=lambda: None), expected)
            project.cart, project.tree = archive, False
            self.assertEqual(self.cli.cart_audit(project, tick=lambda: None), self.cli.cart_audit(project))

    def test_cancelled_pack_removes_partial_output(self):
        self.cli.runner_modules()
        temp = self.root / "stage"
        temp.mkdir()
        (self.root / "build_tasks.py").write_text(
            "import json, sys, time\nfrom pathlib import Path\n"
            "def main():\n"
            "    Path(json.loads(sys.argv[3])['out'] + '.part').touch()\n"
            "    time.sleep(30)\n")
        def quit_after_pack_starts():
            if (temp / "demo.cmx.part").exists():
                raise self.cli.DevQuit()
        with patch.object(self.cli, "ARCHIVE", str(self.root)), \
                patch.object(tempfile, "mkdtemp", return_value=str(temp)), self.assertRaises(self.cli.DevQuit):
            self.cli.pack_tree(self.root, "demo.cmx", tick=quit_after_pack_starts)
        self.assertFalse(temp.exists())

    def test_installed_zipapp_scaffolds_outside_checkout(self):
        app = self.root / "couchmix.pyz"
        subprocess.run([sys.executable, DEV / "build-zipapp.py", "-o", app], check=True)
        version = subprocess.check_output([sys.executable, "-I", app, "--version"], cwd=self.root, text=True)
        self.assertEqual(version.strip(), "couchmix development")
        project = self.root / "sample game"
        command = [sys.executable, "-I", app, "new", str(project), "--template", "sdl3"]
        created = subprocess.run(command, cwd=self.root, check=True, capture_output=True, text=True)
        self.assertIn(" && couchmix dev", created.stdout)
        self.assertIn("cd ", created.stdout)
        simple = subprocess.run([sys.executable, "-I", app, "new", "my-game"], cwd=self.root,
                                check=True, capture_output=True, text=True)
        self.assertIn("cd my-game && couchmix dev", simple.stdout)
        cfg = json.loads((project / "couchmix-dev.json").read_text())
        self.assertIn("assets/**/*", cfg["watch"])
        self.assertTrue((project / "assets").is_dir())
        self.assertEqual(cfg["build"], "python3 build.py")
        self.assertEqual(cfg["toolchain"], "couchmix-1")
        self.assertEqual(json.loads((project / "manifest.json").read_text())["name"], project.name)
        self.assertTrue((project / "cover.png").read_bytes().startswith(b"\x89PNG"))
        agents_text = (project / "AGENTS.md").read_text()
        self.assertFalse((project / "CLAUDE.md").exists())
        steps = ("up --target sim --no-open", "run --target sim", "input --pad", "screenshot -o",
                 "check --json --target sim", "down --target sim", "find --json")
        offsets = [agents_text.index("couchmix " + step) for step in steps]
        self.assertEqual(offsets, sorted(offsets))
        for snippet in ("couchmix pair", "couchmix build", "couchmix check --json",
                        "couchmix screenshot -o frame.png --json", "couchmix input --pad 1",
                        "couchmix serve", "couchmix publish --repo OWNER/REPO"):
            self.assertIn(snippet, agents_text)
        main = project / "src/main.c"
        main.write_text("developer edits")
        r = subprocess.run(command, cwd=self.root, capture_output=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(main.read_text(), "developer edits")

        (project / "CLAUDE.md").write_text("Project-specific guidance\n")
        subprocess.run([sys.executable, "-I", app, "init", "--agents"], cwd=project,
                       check=True, capture_output=True)
        self.assertEqual((project / "CLAUDE.md").read_text(), "Project-specific guidance\n")

    def test_doctor_checks_cold_and_ready_mac_without_booting_or_installing(self):
        import msb_host
        from sdk import toolchain
        reference = "example.com/couchmix/dev-console@sha256:" + "a" * 64
        cache = self.root / "SDK Cache"
        with patch.dict(os.environ, COUCHMIX_CACHE_DIR=str(cache), MSB_HOME=str(self.root / "msb")), \
                patch.object(sys, "platform", "darwin"), patch("platform.machine", return_value="x86_64") as machine, \
                patch.object(msb_host, "_native_arch", return_value="aarch64"), patch.object(socket, "socket"), \
                patch.object(msb_host, "_target", return_value="darwin-aarch64"), \
                patch.object(msb_host, "find_msb", return_value=None) as find, \
                patch.object(msb_host, "ensure_msb", side_effect=AssertionError("download")), \
                patch.object(subprocess, "check_output", return_value=b"0\n") as sysctl, \
                patch.object(self.cli.Sim, "image", return_value=reference), \
                patch.object(subprocess, "run", return_value=Mock(returncode=0, stdout="another/image\n")) as run, \
                patch.object(toolchain, "compiler_pin", return_value=({"sha256": "compiler"}, "zig")), \
                patch.object(toolchain, "_pin", return_value={"sha256": "sysroot"}):
            def invoke(*args):
                output = io.StringIO()
                with redirect_stdout(output):
                    code = self.cli.main(["doctor", *args])
                return code, output.getvalue()

            code, output = invoke("--json")
            report = json.loads(output)
            self.assertEqual(code, 1)
            self.assertFalse(report["ok"])
            checks = report["checks"]
            self.assertEqual(set(checks), {"mac_host", "virtualization", "msb", "sdk_cache", "console_image",
                                           "viewer_port", "disk"})
            self.assertTrue(checks["mac_host"]["rosetta_active"])
            self.assertFalse(checks["virtualization"]["ok"])
            for name in ("msb", "sdk_cache", "console_image"):
                self.assertTrue(checks[name]["ok"])
                self.assertEqual(checks[name]["status"], "pending")
            self.assertGreater(checks["disk"]["volumes"][0]["free_bytes"], 0)
            self.assertEqual([v["paths"] for v in checks["disk"]["volumes"]], [[str(cache), str(self.root / "msb")]])
            with patch.object(shutil, "disk_usage", return_value=Mock(used=1024**3, free=self.cli.RESERVE)):
                disk = json.loads(invoke("--json")[1])["checks"]["disk"]
                self.assertTrue(disk["ok"])
                self.assertIn("Free space", disk["warnings"][0])
            self.assertFalse(cache.exists())
            run.assert_not_called()
            sysctl.return_value = b"1\n"
            machine.return_value = "arm64"
            code, human = invoke()
            self.assertEqual(code, 0)
            self.assertEqual(human.count("ON FIRST USE"), 3)
            find.return_value = "/opt/couchmix/msb"
            zig = cache / "compiler" / ("zig.exe" if os.name == "nt" else "zig")
            zig.parent.mkdir(parents=True)
            zig.touch(mode=0o755)
            headers = cache / "sysroot/usr/include/SDL3"
            headers.mkdir(parents=True)
            (headers / "SDL.h").touch()
            code, output = invoke("--json")
            self.assertEqual(code, 0)  # an unseen image downloads automatically
            self.assertEqual(json.loads(output)["checks"]["console_image"]["status"], "pending")
            run.return_value.stdout = reference + "\n"
            code, output = invoke("--json")
            self.assertEqual(code, 0)
            self.assertTrue(json.loads(output)["ok"])
            self.assertFalse(json.loads(output)["checks"]["mac_host"]["rosetta_active"])
            self.assertEqual(run.call_args.args[0], [find.return_value, "image", "list", "--quiet"])
            code, human = invoke()
            self.assertEqual(code, 0)
            self.assertIn("Apple Silicon with Hypervisor.framework", human)
            self.assertTrue(human.endswith("Local simulator checks passed.\n"))

    def test_doctor_install_prewarms_without_booting(self):
        import msb_host
        from sdk import toolchain
        reference = "example.com/game@sha256:" + "a" * 64
        with patch.dict(os.environ, COUCHMIX_CACHE_DIR=str(self.root / "empty")), patch.object(sys, "platform", "linux"), \
                patch.object(socket, "socket"), patch.object(msb_host, "_target", return_value="linux-aarch64"), \
                patch.object(msb_host, "ensure_msb", return_value="/pinned/msb"), \
                patch.object(self.cli, "build_sdk_environment") as sdk, \
                patch.object(self.cli.Sim, "image", return_value=reference), \
                patch.object(self.cli.Sim, "up", side_effect=AssertionError("boot")), \
                patch.object(self.cli.Sim, "run") as pull, \
                patch.object(subprocess, "run", return_value=Mock(returncode=0, stdout="")) as images, \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(self.cli.main(["doctor", "--install", "--json"]), 0)
            self.assertTrue(json.loads(out.getvalue())["ok"])
            sdk.assert_called_once()
            pull.assert_called_once_with("pull", reference, timeout=1800, progress=sdk.call_args.args[1])

            # Warm archives can still lack the generated host helper and wrappers.
            cache = toolchain._cache()
            compiler = cache / toolchain.compiler_pin()[0]["sha256"] / ("zig.exe" if os.name == "nt" else "zig")
            compiler.parent.mkdir(parents=True)
            compiler.touch(mode=0o755)
            header = cache / toolchain._pin("sysroot.json")["sha256"] / "usr/include/SDL3/SDL.h"
            header.parent.mkdir(parents=True)
            header.touch()
            images.return_value.stdout = reference + "\n"
            sdk.reset_mock()
            pull.reset_mock()
            self.assertEqual(self.cli.main(["doctor", "--install", "--json"]), 0)
            sdk.assert_called_once()
            pull.assert_not_called()

    def test_upgrade_verifies_and_atomically_replaces_the_installed_archive(self):
        from sdk import upgrade
        repo = "example/kit"
        installed = self.root / "couchmix.pyz"

        def archive(version):
            output = io.BytesIO()
            with zipfile.ZipFile(output, "w") as app:
                app.writestr("sdk/kit-version.txt", version)
                url = f"https://github.com/{repo}/releases/download/v{version}/sysroot.tar.zst"
                app.writestr("sdk/sysroot.json", json.dumps({"url": url}))
            return output.getvalue()

        original = archive("1.0.0")
        updated = archive("1.1.0")
        installed.write_bytes(original)
        release = {"tag_name": "v1.1.0", "assets": [
            {"name": "couchmix.pyz", "digest": "sha256:" + hashlib.sha256(updated).hexdigest()}]}
        api = f"https://api.github.com/repos/{repo}/releases/latest"
        url = f"https://github.com/{repo}/releases/download/v1.1.0/couchmix.pyz"
        responses = {api: json.dumps(release).encode(), url: b"interrupted download"}
        with patch.object(upgrade, "_release_stream", side_effect=lambda address: io.BytesIO(responses[address])) as fetch:
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                upgrade.upgrade(installed)
            self.assertEqual(installed.read_bytes(), original)
            responses[url] = updated
            self.assertIn("1.0.0 to 1.1.0", upgrade.upgrade(installed))
            self.assertEqual(installed.read_bytes(), updated)
            fetch.reset_mock()
            self.assertIn("up to date", upgrade.upgrade(installed))
            fetch.assert_called_once_with(api)
            newer_candidate = archive("1.2.0-rc.1")
            installed.write_bytes(newer_candidate)
            self.assertIn("up to date", upgrade.upgrade(installed))
            self.assertEqual(installed.read_bytes(), newer_candidate)
            for broken in (b"[]", b'{"tag_name": null}', b'{"tag_name": "v2.0.0", "assets": null}'):
                responses[api] = broken
                with self.assertRaises(ValueError):
                    upgrade.upgrade(installed)

    @unittest.skipUnless(os.name == "posix", "Unix release installer")
    def test_upgrade_managed_install_uses_verified_platform_installer(self):
        from sdk import upgrade
        data = self.root / "data"
        installed = data / "couchmix" / "couchmix.pyz"
        installed.parent.mkdir(parents=True)
        with zipfile.ZipFile(installed, "w") as archive:
            archive.writestr("sdk/kit-version.txt", "1.0.0")
            archive.writestr("sdk/sysroot.json", json.dumps({
                "url": "https://github.com/example/kit/releases/download/v1.0.0/sysroot.tar.zst"}))
        script = b'#!/bin/sh\nprintf installed > "$XDG_DATA_HOME/wrapper"\n'
        release = {"tag_name": "v1.1.0", "assets": [
            {"name": "install.sh", "digest": "sha256:" + hashlib.sha256(script).hexdigest()}]}
        with patch.dict(os.environ, XDG_DATA_HOME=str(data)), patch.object(
                upgrade, "_release_stream", side_effect=[io.BytesIO(json.dumps(release).encode()), io.BytesIO(script)]):
            self.assertIn("1.0.0 to 1.1.0", upgrade.upgrade(installed))
        self.assertEqual((data / "wrapper").read_text(), "installed")

    def test_completion_reads_paired_ids_and_unique_names(self):
        config = self.root / "couchmix-dev"
        config.mkdir()
        store = config / "consoles.json"
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root)):
            def candidates():
                with redirect_stdout(io.StringIO()) as output:
                    self.cli.main(["completion", "--consoles"])
                return dict(line.split("\t", 1) for line in output.getvalue().splitlines())

            self.assertEqual(candidates(), {})
            store.write_text("{")
            self.assertEqual(candidates(), {})
            store.write_text(json.dumps({"default": "aaaaaaaaaaaa", "consoles": {
                "aaaaaaaaaaaa": {"name": "Living Room"}, "bbbbbbbbbbbb": {"name": "Den"},
                "cccccccccccc": {"name": "DEN"}, "dddddddddddd": {"name": "bad\nname"},
                "not-an-id": {"name": "Invalid"},
            }}))
            items = candidates()
            self.assertEqual(set(items), {"aaaaaaaaaaaa", "bbbbbbbbbbbb", "cccccccccccc",
                                          "dddddddddddd", "Living Room"})
            self.assertEqual(items["Living Room"], "aaaaaaaaaaaa (default)")

    def test_zipapp_generates_completions_from_visible_parser_actions(self):
        app = self.root / "couchmix.pyz"
        subprocess.run([sys.executable, DEV / "build-zipapp.py", "-o", app], check=True)
        for shell in ("bash", "zsh", "fish", "powershell"):
            with self.subTest(shell=shell):
                script = subprocess.check_output([sys.executable, "-I", app, "completion", shell],
                                                 cwd=self.root, text=True)
                for word in ("couchmix", "uninstall", "template", "sdl3", "board", "2GB", "4GB"):
                    self.assertIn(word, script)
                self.assertNotIn("--seconds", script)

    def test_grouped_help_and_first_dev_hint(self):
        with redirect_stdout(io.StringIO()) as output, self.assertRaises(SystemExit):
            self.cli.main(["--help"])
        help_text = output.getvalue()
        for heading in ("Local dev", "Playtest & inspect", "Hardware TV & publishing"):
            self.assertIn(heading, help_text)
        self.assertIn("upgrade", help_text)
        self.assertIn("uninstall", help_text)
        outside = subprocess.run([sys.executable, TOOL, "dev"], cwd=self.root, capture_output=True, text=True)
        self.assertNotEqual(outside.returncode, 0)
        self.assertIn("new my-game && cd my-game && couchmix-dev dev", outside.stderr)

    def test_doctor_distinguishes_occupied_viewer_port_from_running_sim(self):
        import msb_host
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = str(listener.getsockname()[1])
            with patch.dict(os.environ, COUCHMIX_DEV_PORT=port), \
                    patch.object(msb_host, "find_msb", return_value="msb"), \
                    patch.object(self.cli.Sim, "image", side_effect=self.cli.Fail("missing pin")), \
                    patch.object(self.cli.Sim, "record") as record:
                for owner, expected in ((None, False), (("running", {self.cli.Sim.owner + ".port": "5"}), False),
                                        (("running", {self.cli.Sim.owner + ".port": port}), True)):
                    record.return_value = owner
                    output = io.StringIO()
                    with redirect_stdout(output):
                        self.cli.main(["doctor", "--json"])
                    check = json.loads(output.getvalue())["checks"]["viewer_port"]
                    self.assertEqual(check["ok"], expected)
                    self.assertIn("127.0.0.1:" + port, check["detail"])
                    if not expected:
                        self.assertIn("COUCHMIX_DEV_PORT", check["detail"])

    @unittest.skipUnless(os.name == "posix", "POSIX TCP port reuse")
    def test_doctor_accepts_reusable_viewer_port_after_disconnect(self):
        import msb_host
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            address = listener.getsockname()
            with socket.create_connection(address, timeout=2) as client:
                conn, _ = listener.accept()
                conn.close()  # Active close leaves the server port in TIME_WAIT.
                self.assertEqual(client.recv(1), b"")
        with patch.dict(os.environ, COUCHMIX_DEV_PORT=str(address[1])), \
                patch.object(msb_host, "find_msb", return_value=None), redirect_stdout(io.StringIO()) as output:
            self.cli.main(["doctor", "--json"])
        port = json.loads(output.getvalue())["checks"]["viewer_port"]
        self.assertTrue(port["ok"], port["detail"])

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
        cli.dev_modules()
        import msb_host
        with patch.object(msb_host, "ensure_msb", side_effect=AssertionError("hardware path probed the sim")), \
                patch.object(cli, "load_consoles", return_value={"default": None, "consoles": {}}):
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
        path = self.root / "key with a quote ' and spaces"
        with patch.object(subprocess, "run") as run:
            self.cli.secure_windows_key(str(path))
        command, = run.call_args.args
        self.assertEqual(command[:-1], ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"])
        self.assertIn('.SetSecurityDescriptorSddlForm("D:P(A;;FR;;;$sid)"', command[-1])
        self.assertIn("AccessControlSections]::Access", command[-1])
        self.assertNotIn(str(path), command[-1])
        self.assertEqual(run.call_args.kwargs["env"]["COUCHMIX_MANAGED_KEY"], str(path))
        self.assertTrue(run.call_args.kwargs["check"])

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

    @unittest.skipIf(os.name == "nt", "POSIX terminal byte sequences")
    def test_terminal_ignores_split_function_and_cursor_keys(self):
        term = terminal_ui.Terminal()
        term.tty, term.escape = True, ""
        read, write = os.pipe()
        self.addCleanup(os.close, write)
        with os.fdopen(read, "rb") as stream, patch.object(sys, "stdin", stream):
            for byte in b"\x1bOS\x1b[C\x1bOR\x1bOP\x1b[1;5C\x1b[[C":
                os.write(write, bytes([byte]))
                self.assertEqual(term.key(), "")
            with patch.object(terminal_ui.time, "monotonic", return_value=10.0):
                os.write(write, b"\x1b")
                self.assertEqual(term.key(), "")
            with patch.object(terminal_ui.time, "monotonic", return_value=11.0):
                os.write(write, b"r")
                self.assertEqual(term.key(), "r")

    @unittest.skipIf(os.name == "nt", "uses a POSIX pseudo-terminal")
    def test_terminal_styles_respect_color_preferences_and_redirection(self):
        import pty
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        with os.fdopen(slave, "w") as tty, open(os.devnull, "w") as pipe, patch.object(sys, "stdin", tty):
            for output, term, no_color, styled in (
                    (tty, "xterm", "", True), (tty, "xterm", "1", False),
                    (tty, "dumb", "", False), (pipe, "xterm", "", False)):
                with self.subTest(term=term, no_color=no_color, tty=output.isatty()), \
                        patch.object(sys, "stdout", output), patch.dict(os.environ, TERM=term, NO_COLOR=no_color), \
                        terminal_ui.Terminal() as terminal:
                    for kind, code in (("error", 31), ("timing", 32), ("log", 2)):
                        expected = f"\033[{code}mmessage\033[0m" if styled else "message"
                        self.assertEqual(terminal.style("message", kind), expected)

    def test_idle_watcher_reuses_git_result_and_invalidates_on_ignore_edit(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        rules = self.root / ".gitignore"
        rules.write_text("cache\n")
        filt = terminal_ui.WatchFilter(self.root)
        snapshot = {"cache": 1, "src": 1}
        with patch.object(terminal_ui, "visible_files", wraps=terminal_ui.visible_files) as filter_files:
            self.assertEqual(filt.apply(snapshot), {"src": 1})
            self.assertEqual(filt.apply(dict(snapshot, src=2)), {"src": 2})
            filter_files.assert_called_once()
            rules.write_text("src\n")
            self.assertEqual(filt.apply(snapshot), {"cache": 1})

    def test_static_check_builds_project_and_reports_failure(self):
        (self.root / "couchmix-dev.json").write_text(json.dumps({
            "cart": "game.cmx", "build": "python3 build.py"}))
        (self.root / "build.py").write_text('raise SystemExit("intentional build failure")')
        cmd = subprocess.run([sys.executable, TOOL, "-C", self.root, "check", "--static", "--json"],
                             capture_output=True)
        self.assertNotEqual(cmd.returncode, 0)
        self.assertIn("intentional build failure", json.loads(cmd.stdout)["error"])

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

    def test_clean_mac_uses_ignore_rules_without_running_apple_git(self):
        from templates import project_files
        (self.root / ".gitignore").write_text("*.o\n")
        project_files.mac_developer_tools_available.cache_clear()
        self.addCleanup(project_files.mac_developer_tools_available.cache_clear)
        with patch.object(sys, "platform", "darwin"), patch.object(os, "get_exec_path", return_value=["/usr/bin"]), \
                patch.object(shutil, "which", return_value="/usr/bin/git"), \
                patch.object(subprocess, "run", return_value=Mock(returncode=1)) as run:
            filt = terminal_ui.WatchFilter(self.root)
            self.assertEqual(filt.apply({"main.c": 1, "main.o": 1}), {"main.c": 1})
            self.assertEqual([c.args[0] for c in run.call_args_list], [["/usr/bin/xcode-select", "-p"]])

    @unittest.skipUnless(shutil.which("git"), "requires Git")
    def test_scaffold_under_a_dotfiles_repository_uses_project_ignores(self):
        subprocess.run(["git", "init", "-q", self.root], check=True)
        (self.root / ".gitignore").write_text("*\n")
        project = self.root / "game"
        project.mkdir()
        (project / ".gitignore").write_text("*.tmp\n")
        with patch.object(Path, "home", return_value=self.root):
            self.assertEqual(terminal_ui.WatchFilter(project).apply({"assets/tile.png": 1, "tile.tmp": 2}),
                             {"assets/tile.png": 1})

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

    def test_watch_quoted_globs_and_trailing_spaces_without_git(self):
        (self.root / ".gitignore").write_text(
            "cache\\ build/\nliteral\\?.txt\nliteral\\*.txt\ndigit[12].dat\n"
            "tile\\[v1].png\ntrimmed.txt   \nkept-space.txt\\  \n")
        paths = dict.fromkeys(["cache build/a", "literal?.txt", "literal*.txt",
                               "literalA.txt", "tile[v1].png", "tile1.png", "trimmed.txt", "digit2.dat",
                               "kept-space.txt ", "kept-space.txt"])
        with patch.object(terminal_ui.shutil, "which", return_value=None):
            watched = terminal_ui.visible_files(self.root, paths)
        self.assertEqual(set(watched), {"literalA.txt", "tile1.png", "kept-space.txt"})

    @unittest.skipUnless(shutil.which("git"), "needs Git to identify tracked files")
    def test_watch_treats_git_pathspec_syntax_as_a_filename(self):
        subprocess.run(["git", "init", "-q", self.root], check=True)
        (self.root / ".gitignore").write_text("*.o\n")
        (self.root / "keep.o").touch()
        subprocess.run(["git", "-C", self.root, "add", "-f", "keep.o"], check=True)
        paths = dict.fromkeys([":(glob)draft", "keep.o", "ignore.o"])
        self.assertEqual(set(terminal_ui.visible_files(self.root, paths)), {":(glob)draft", "keep.o"})

    def test_uninstall_rejects_checkout_portable_copy_and_non_tty_without_yes(self):
        checkout = subprocess.run([sys.executable, TOOL, "uninstall", "--yes"], cwd=self.root,
                                  capture_output=True, text=True)
        self.assertNotEqual(checkout.returncode, 0)
        self.assertIn("Remove this checkout manually", checkout.stderr)

        portable = self.root / "portable/couchmix.pyz"
        portable.parent.mkdir()
        subprocess.run([sys.executable, DEV / "build-zipapp.py", "-o", portable], check=True)
        env = dict(os.environ, HOME=str(self.root / "home"), XDG_DATA_HOME="", XDG_CONFIG_HOME="",
                   XDG_CACHE_HOME="", XDG_STATE_HOME="", COUCHMIX_CACHE_DIR="", MSB_HOME="")
        (self.root / "home").mkdir()
        res = subprocess.run([sys.executable, "-I", portable, "uninstall", "--yes"], cwd=self.root,
                             env=env, capture_output=True, text=True)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("portable copy", res.stderr)
        self.assertTrue(portable.is_file())

        managed = self.root / "home/.local/share/couchmix/couchmix.pyz"
        managed.parent.mkdir(parents=True)
        shutil.copy2(portable, managed)
        non_tty = subprocess.run([sys.executable, "-I", managed, "uninstall"], cwd=self.root,
                                 env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertNotEqual(non_tty.returncode, 0)
        self.assertIn("Pass --yes to confirm", non_tty.stderr)
        self.assertTrue(managed.is_file())

        # Non-TTY refusal must fail before invoking plan_uninstall / msb discovery.
        from sdk import uninstall as sdk_uninstall
        fake_non_tty = Mock(isatty=Mock(return_value=False))
        with patch.object(self.cli, "ARCHIVE", str(managed)), patch.object(sys, "stdin", fake_non_tty), \
                patch.object(sdk_uninstall, "plan_uninstall", side_effect=AssertionError("should not inspect")):
            with self.assertRaisesRegex(self.cli.Fail, "Pass --yes to confirm"):
                self.cli.cmd_uninstall(argparse.Namespace(yes=False))

    @unittest.skipUnless(os.name == "posix", "POSIX uninstall paths and symlinks")
    def test_uninstall_interactive_cancel_and_full_posix_cleanup(self):
        from sdk import uninstall as sdk_uninstall
        home = self.root / "home"
        install_dir = home / ".local/share/couchmix"
        app = install_dir / "couchmix.pyz"
        install_dir.mkdir(parents=True)
        with zipfile.ZipFile(app, "w") as archive:
            archive.writestr("sdk/kit-version.txt", "1.0.0")
        wrapper = home / ".local/bin/couchmix"
        wrapper.parent.mkdir(parents=True)
        wrapper.write_text(f"#!/bin/sh\nCOUCHMIX_APP='{app}'\nexec python3 -I \"$COUCHMIX_APP\" \"$@\"\n")
        wrapper.chmod(0o755)

        cache_dir = home / ".cache/couchmix"
        readonly_dir = cache_dir / "sdk/readonly"
        readonly_dir.mkdir(parents=True)
        readonly_file = readonly_dir / "header.h"
        readonly_file.write_text("/* locked */")
        readonly_file.chmod(0o444)
        readonly_dir.chmod(0o555)
        self.addCleanup(lambda: readonly_dir.exists() and readonly_dir.chmod(0o755))

        # Mode-000 unreadable nested directory must also be removed cleanly (no os.open TypeError on 3.12+).
        unreadable_dir = cache_dir / "sdk/unreadable"
        unreadable_nested = unreadable_dir / "nested"
        unreadable_nested.mkdir(parents=True)
        (unreadable_nested / "locked.o").write_text("obj")
        unreadable_nested.chmod(0o000)
        unreadable_dir.chmod(0o000)
        def restore_unreadable():
            if unreadable_dir.exists():
                unreadable_dir.chmod(0o755)
            if unreadable_nested.exists():
                unreadable_nested.chmod(0o755)
        self.addCleanup(restore_unreadable)

        config_dir = home / ".config/couchmix-dev"
        config_dir.mkdir(parents=True)
        (config_dir / "consoles.json").write_text("{}\n")
        state_dir = home / ".local/state/couchmix/build-locks"
        state_dir.mkdir(parents=True)
        (state_dir / "lock").touch()

        fish_file = home / ".config/fish/conf.d/couchmix-path.fish"
        fish_file.parent.mkdir(parents=True)
        fish_file.write_text('contains -- "$HOME/.local/bin" $PATH; or set -gx PATH "$HOME/.local/bin" $PATH\n')

        # Non-UTF-8 bytes in .bashrc and a symlinked .zshrc must both survive intact.
        bashrc = home / ".bashrc"
        bashrc_before = b"# keep \xff comment\nexport FOO=1\n"
        bashrc.write_bytes(bashrc_before + b"\n" + sdk_uninstall.PROFILE_PATH_LINE.encode("ascii") + b"\n")
        bashrc.chmod(0o640)

        dotfiles = self.root / "dotfiles"
        dotfiles.mkdir()
        real_zshrc = dotfiles / "zshrc"
        zshrc_before = b"# dotfiles zshrc\n"
        real_zshrc.write_bytes(zshrc_before + b"\n" + sdk_uninstall.PROFILE_PATH_LINE.encode("ascii") + b"\n")
        zshrc_link = home / ".zshrc"
        zshrc_link.symlink_to(real_zshrc)

        custom_cache = self.root / "custom-sdk-cache"
        custom_zig = custom_cache / ("1" * 64)
        custom_zig.mkdir(parents=True)
        (custom_zig / "zig").touch()
        custom_tools = custom_cache / ("tools-" + "2" * 20)
        custom_tools.mkdir()
        (custom_tools / "couchmix-toolchain.cmake").write_text("# cmake\n")
        custom_foreign = custom_cache / "other-app"
        custom_foreign.mkdir()
        (custom_foreign / "keep").touch()

        env = {
            "HOME": str(home), "XDG_DATA_HOME": "", "XDG_CONFIG_HOME": "",
            "XDG_CACHE_HOME": "", "XDG_STATE_HOME": "", "ZDOTDIR": "",
            "COUCHMIX_CACHE_DIR": str(custom_cache), "MSB_HOME": str(home / ".microsandbox"),
        }
        fake_tty = Mock(isatty=Mock(return_value=True))
        with patch.dict(os.environ, env), patch.object(self.cli, "ARCHIVE", str(app)), \
                patch.object(sys, "platform", "linux"), patch.object(sys, "stdin", fake_tty), \
                patch("builtins.input", return_value="n"), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(self.cli.cmd_uninstall(argparse.Namespace(yes=False)), 0)
            self.assertIn("Uninstall cancelled.", out.getvalue())
            self.assertIn(str(wrapper), out.getvalue())
            self.assertIn(str(config_dir), out.getvalue())
            self.assertTrue(app.is_file())
            self.assertTrue(wrapper.is_file())
            self.assertTrue(config_dir.is_dir())

        with patch.dict(os.environ, env), patch.object(self.cli, "ARCHIVE", str(app)), \
                patch.object(sys, "platform", "linux"), patch.object(sys, "stdin", fake_tty), \
                patch("builtins.input", return_value="yes"), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(self.cli.cmd_uninstall(argparse.Namespace(yes=False)), 0)
            self.assertIn("Uninstalled Couchmix.", out.getvalue())
            self.assertIn("PATH changes to take effect", out.getvalue())

        self.assertFalse(wrapper.exists())
        self.assertFalse(install_dir.exists())
        self.assertFalse(cache_dir.exists())
        self.assertFalse(custom_zig.exists())
        self.assertFalse(custom_tools.exists())
        # Custom COUCHMIX_CACHE_DIR itself and non-Couchmix entries must survive intact.
        self.assertTrue(custom_cache.is_dir())
        self.assertTrue((custom_foreign / "keep").is_file())
        self.assertFalse(config_dir.exists())
        self.assertFalse((home / ".local/state/couchmix").exists())
        self.assertFalse(fish_file.exists())
        self.assertEqual(bashrc.read_bytes(), bashrc_before)
        self.assertEqual(bashrc.stat().st_mode & 0o777, 0o640)
        self.assertTrue(zshrc_link.is_symlink())
        self.assertEqual(real_zshrc.read_bytes(), zshrc_before)

    @unittest.skipUnless(os.name == "posix", "POSIX safety checks")
    def test_uninstall_preserves_foreign_wrapper_and_unsafe_custom_cache(self):
        from sdk import uninstall as sdk_uninstall
        home = self.root / "home"
        app = home / ".local/share/couchmix/couchmix.pyz"
        app.parent.mkdir(parents=True)
        with zipfile.ZipFile(app, "w") as archive:
            archive.writestr("sdk/kit-version.txt", "1.0.0")
        foreign = home / ".local/bin/couchmix"
        foreign.parent.mkdir(parents=True)
        foreign.write_text("#!/bin/sh\necho not couchmix\n")
        with patch.dict(os.environ, HOME=str(home), XDG_DATA_HOME="", XDG_CONFIG_HOME="",
                        XDG_CACHE_HOME="", XDG_STATE_HOME="", COUCHMIX_CACHE_DIR=str(home),
                        MSB_HOME=str(home / ".microsandbox")):
            plan = sdk_uninstall.plan_uninstall(app)
            self.assertIsNone(plan.wrapper)
            self.assertEqual(plan.cache_dirs, [])
            sdk_uninstall.execute_uninstall(plan)
        self.assertTrue(foreign.is_file())
        self.assertTrue(home.is_dir())
        self.assertFalse(app.parent.exists())

    def test_uninstall_simulator_cleanup_isolates_shared_microsandbox(self):
        from sdk import uninstall as sdk_uninstall
        import msb_host
        home = self.root / "home"
        app = home / ".local/share/couchmix/couchmix.pyz"
        app.parent.mkdir(parents=True)
        pinned_img = "ghcr.io/couchmix/dev-console@sha256:" + "a" * 64
        old_img = "ghcr.io/couchmix/dev-console@sha256:" + "b" * 64
        foreign_img = "docker.io/library/alpine:latest"
        with zipfile.ZipFile(app, "w") as archive:
            archive.writestr("sdk/kit-version.txt", "1.0.0")
            archive.writestr("sdk/dev-console.json", json.dumps({"reference": pinned_img}))
        cache_dir = home / ".cache/couchmix"
        managed_msb = cache_dir / "sdk/microsandbox/deadbeef/msb"
        managed_msb.parent.mkdir(parents=True)
        managed_msb.touch(mode=0o755)
        msb_home = home / ".microsandbox"
        (msb_home / "db").mkdir(parents=True)
        (msb_home / "volumes").mkdir(parents=True)

        # Case 1: Shared microsandbox with a non-Couchmix sandbox/volume/image -> preserve MSB_HOME & foreign items.
        calls = []

        def fake_run(cmd, **kwargs):
            args = tuple(cmd[1:])
            calls.append(args)
            if args == ("--local", "list", "--format", "json"):
                return subprocess.CompletedProcess(cmd, 0, json.dumps([
                    {"name": "couchmix-dev"}, {"name": "other-vm"}]), "")
            if args == ("--local", "inspect", "--format", "json", "couchmix-dev"):
                return subprocess.CompletedProcess(cmd, 0, json.dumps({
                    "status": "running",
                    "config": {"labels": {
                        "io.couchmix.dev-console": "1",
                        "io.couchmix.dev-console.volume": "couchmix-dev-state",
                        "io.couchmix.dev-console.image": pinned_img,
                    }},
                }), "")
            if args == ("--local", "inspect", "--format", "json", "other-vm"):
                return subprocess.CompletedProcess(cmd, 0, json.dumps({
                    "status": "stopped", "config": {"labels": {}},
                }), "")
            if args == ("--local", "volume", "list", "--quiet"):
                return subprocess.CompletedProcess(cmd, 0, "couchmix-dev-state\nother-vol\n", "")
            if args == ("image", "list", "--quiet"):
                return subprocess.CompletedProcess(cmd, 0, f"{pinned_img}\n{old_img}\n{foreign_img}\n", "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        env = {"HOME": str(home), "XDG_DATA_HOME": "", "XDG_CONFIG_HOME": "", "XDG_CACHE_HOME": "",
               "XDG_STATE_HOME": "", "COUCHMIX_CACHE_DIR": "", "MSB_HOME": str(msb_home)}
        with patch.dict(os.environ, env), patch.object(sys, "platform", "linux"), \
                patch.object(msb_host, "find_msb", return_value=str(managed_msb)), \
                patch.object(shutil, "which", return_value=None), \
                patch.object(subprocess, "run", side_effect=fake_run):
            plan = sdk_uninstall.plan_uninstall(app)
            self.assertEqual(plan.sandboxes, [("couchmix-dev", "running")])
            self.assertEqual(plan.volumes, ["couchmix-dev-state"])
            self.assertEqual(plan.images, [pinned_img, old_img])
            self.assertFalse(plan.remove_msb_home)
            sdk_uninstall.execute_uninstall(plan)

        self.assertIn(("--local", "stop", "-t", "30", "couchmix-dev"), calls)
        self.assertIn(("--local", "remove", "couchmix-dev"), calls)
        self.assertIn(("--local", "volume", "remove", "couchmix-dev-state"), calls)
        self.assertIn(("image", "remove", pinned_img), calls)
        self.assertIn(("image", "remove", old_img), calls)
        self.assertNotIn(("image", "remove", foreign_img), calls)
        self.assertTrue(msb_home.is_dir())

        # Case 2: Couchmix-only microsandbox -> also removes unused MSB_HOME.
        app.parent.mkdir(parents=True)
        with zipfile.ZipFile(app, "w") as archive:
            archive.writestr("sdk/kit-version.txt", "1.0.0")
            archive.writestr("sdk/dev-console.json", json.dumps({"reference": pinned_img}))
        managed_msb.parent.mkdir(parents=True)
        managed_msb.touch(mode=0o755)
        state = {"removed_sbx": False, "removed_vol": False, "removed_img": False}

        def fake_only_couchmix(cmd, **kwargs):
            args = tuple(cmd[1:])
            if args == ("--local", "list", "--format", "json"):
                items = [] if state["removed_sbx"] else [{"name": "couchmix-dev"}]
                return subprocess.CompletedProcess(cmd, 0, json.dumps(items), "")
            if args == ("--local", "inspect", "--format", "json", "couchmix-dev"):
                return subprocess.CompletedProcess(cmd, 0, json.dumps({
                    "status": "stopped",
                    "config": {"labels": {
                        "io.couchmix.dev-console": "1",
                        "io.couchmix.dev-console.volume": "couchmix-dev-state",
                        "io.couchmix.dev-console.image": pinned_img,
                    }},
                }), "")
            if args == ("--local", "remove", "couchmix-dev"):
                state["removed_sbx"] = True
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if args == ("--local", "volume", "list", "--quiet"):
                return subprocess.CompletedProcess(cmd, 0, "" if state["removed_vol"] else "couchmix-dev-state\n", "")
            if args == ("--local", "volume", "remove", "couchmix-dev-state"):
                state["removed_vol"] = True
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if args == ("image", "list", "--quiet"):
                return subprocess.CompletedProcess(cmd, 0, "" if state["removed_img"] else pinned_img + "\n", "")
            if args == ("image", "remove", pinned_img):
                state["removed_img"] = True
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if args == ("--local", "snapshot", "list", "--quiet"):
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if args == ("context", "list", "--format", "json"):
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"profiles": [], "saved_profile": None}), "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with patch.dict(os.environ, env), patch.object(sys, "platform", "linux"), \
                patch.object(msb_host, "find_msb", return_value=str(managed_msb)), \
                patch.object(shutil, "which", return_value=None), \
                patch.object(subprocess, "run", side_effect=fake_only_couchmix):
            plan = sdk_uninstall.plan_uninstall(app)
            self.assertTrue(plan.remove_msb_home)
            sdk_uninstall.execute_uninstall(plan)
        self.assertFalse(msb_home.exists())

    def test_uninstall_windows_path_and_deferred_self_delete(self):
        from sdk import uninstall as sdk_uninstall
        localappdata = self.root / "AppData/Local"
        install_dir = localappdata / "couchmix"
        app = install_dir / "couchmix.pyz"
        install_dir.mkdir(parents=True)
        with zipfile.ZipFile(app, "w") as archive:
            archive.writestr("sdk/kit-version.txt", "1.0.0")
        cache_dir = localappdata / "Couchmix/Cache"
        (cache_dir / "sdk").mkdir(parents=True)
        (cache_dir / "sdk/zig").touch()
        (install_dir / "build-locks").mkdir()
        (install_dir / "build-locks/lock").touch()
        config_dir = self.root / "home/.config/couchmix-dev"
        config_dir.mkdir(parents=True)
        (config_dir / "consoles.json").write_text("{}\n")
        powershell = self.root / "Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
        powershell.parent.mkdir(parents=True)
        powershell.touch()

        reg_state = {"Path": (f"{install_dir};%USERPROFILE%\\bin", 2)}

        class FakeKey:
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False

        fake_winreg = Mock()
        fake_winreg.HKEY_CURRENT_USER = "HKCU"
        fake_winreg.KEY_READ = 1
        fake_winreg.KEY_SET_VALUE = 2
        fake_winreg.OpenKey.return_value = FakeKey()
        fake_winreg.QueryValueEx.side_effect = lambda _k, name: reg_state[name]
        fake_winreg.SetValueEx.side_effect = lambda _k, name, _r, kind, val: reg_state.__setitem__(name, (val, kind))

        fake_user32 = Mock()
        fake_windll = Mock(user32=fake_user32)
        env = {
            "HOME": str(self.root / "home"),
            "LOCALAPPDATA": str(localappdata),
            "XDG_CONFIG_HOME": "",
            "XDG_STATE_HOME": "",
            "COUCHMIX_CACHE_DIR": "",
            "MSB_HOME": str(self.root / "missing-msb"),
            "SystemRoot": str(self.root / "Windows"),
        }
        with patch.dict(os.environ, env), patch.object(sys, "platform", "win32"), \
                patch.dict(sys.modules, winreg=fake_winreg), \
                patch.object(sdk_uninstall.ctypes, "windll", fake_windll, create=True), \
                patch.object(subprocess, "Popen") as popen:
            plan = sdk_uninstall.plan_uninstall(app)
            self.assertTrue(plan.windows_path)
            self.assertIn(str(install_dir), sdk_uninstall.format_plan(plan))
            result = sdk_uninstall.execute_uninstall(plan)

        self.assertTrue(result.removed_path)
        self.assertEqual(reg_state["Path"], ("%USERPROFILE%\\bin", 2))
        fake_user32.SendMessageTimeoutW.assert_called_once()
        self.assertFalse(cache_dir.exists())
        self.assertFalse((install_dir / "build-locks").exists())
        self.assertFalse(config_dir.exists())
        # install_dir itself is handed to the detached PowerShell helper, never interpolated into the script.
        popen.assert_called_once()
        cmd = popen.call_args.args[0]
        self.assertEqual(cmd[0], str(powershell))
        self.assertIn("-WindowStyle", cmd)
        self.assertNotIn(str(install_dir), cmd[-1])
        self.assertEqual(popen.call_args.kwargs["env"]["COUCHMIX_UNINSTALL_DIR"], str(install_dir))
        self.assertEqual(popen.call_args.kwargs["cwd"], str(localappdata))

    @unittest.skipUnless(os.name == "posix", "POSIX cache layout")
    def test_uninstall_custom_cache_dir_pointed_at_shared_cache_only_removes_couchmix_entries(self):
        from sdk import uninstall as sdk_uninstall
        home = self.root / "home"
        app = home / ".local/share/couchmix/couchmix.pyz"
        app.parent.mkdir(parents=True)
        with zipfile.ZipFile(app, "w") as archive:
            archive.writestr("sdk/kit-version.txt", "1.0.0")

        shared_cache = home / ".cache"
        (shared_cache / "pip/wheels").mkdir(parents=True)
        (shared_cache / "pip/wheels/pkg.whl").write_text("keep")
        (shared_cache / "couchmix/sdk").mkdir(parents=True)
        (shared_cache / "couchmix/sdk/default").touch()

        zig_dir = shared_cache / ("a" * 64)
        zig_dir.mkdir()
        (zig_dir / "zig").touch()
        sysroot_dir = shared_cache / ("b" * 64)
        (sysroot_dir / "usr/share/couchmix").mkdir(parents=True)
        real_tools = shared_cache / ("tools-" + "c" * 20)
        real_tools.mkdir()
        (real_tools / "couchmix-toolchain.cmake").write_text("# cmake\n")
        fake_tools = shared_cache / ("tools-" + "d" * 20)
        fake_tools.mkdir()
        (fake_tools / "unrelated").touch()
        msb_dir = shared_cache / "microsandbox" / ("e" * 64)
        msb_dir.mkdir(parents=True)
        (msb_dir / "msb").touch()

        env = {"HOME": str(home), "XDG_DATA_HOME": "", "XDG_CONFIG_HOME": "",
               "XDG_CACHE_HOME": "", "XDG_STATE_HOME": "",
               "COUCHMIX_CACHE_DIR": str(shared_cache), "MSB_HOME": str(home / ".microsandbox")}
        with patch.dict(os.environ, env), patch.object(sys, "platform", "linux"):
            plan = sdk_uninstall.plan_uninstall(app)
            self.assertNotIn(shared_cache, plan.cache_dirs)
            sdk_uninstall.execute_uninstall(plan)

        self.assertTrue(shared_cache.is_dir())
        self.assertTrue((shared_cache / "pip/wheels/pkg.whl").is_file())
        self.assertTrue((fake_tools / "unrelated").is_file())
        self.assertFalse((shared_cache / "couchmix").exists())
        self.assertFalse(zig_dir.exists())
        self.assertFalse(sysroot_dir.exists())
        self.assertFalse(real_tools.exists())
        self.assertFalse(msb_dir.exists())
        self.assertFalse((shared_cache / "microsandbox").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX profile permissions and symlinks")
    def test_uninstall_warns_on_unwritable_profile_and_handles_symlinked_wrapper_and_failed_delete(self):
        from sdk import uninstall as sdk_uninstall
        home = self.root / "home"
        install_dir = home / ".local/share/couchmix"
        app = install_dir / "couchmix.pyz"
        install_dir.mkdir(parents=True)
        with zipfile.ZipFile(app, "w") as archive:
            archive.writestr("sdk/kit-version.txt", "1.0.0")

        # Symlinked wrapper (e.g. managed by a dotfile manager) must be recognized.
        dotfiles = self.root / "dotfiles"
        dotfiles.mkdir()
        real_wrapper = dotfiles / "couchmix"
        real_wrapper.write_text(f"#!/bin/sh\nCOUCHMIX_APP='{app}'\nexec python3 -I \"$COUCHMIX_APP\" \"$@\"\n")
        wrapper_link = home / ".local/bin/couchmix"
        wrapper_link.parent.mkdir(parents=True)
        wrapper_link.symlink_to(real_wrapper)

        bashrc = home / ".bashrc"
        bashrc.write_bytes(b"# bash\n\n" + sdk_uninstall.PROFILE_PATH_LINE.encode("ascii") + b"\n")
        zshrc = home / ".zshrc"
        zshrc.write_bytes(b"# zsh\n\n" + sdk_uninstall.PROFILE_PATH_LINE.encode("ascii") + b"\n")

        env = {"HOME": str(home), "XDG_DATA_HOME": "", "XDG_CONFIG_HOME": "",
               "XDG_CACHE_HOME": "", "XDG_STATE_HOME": "", "ZDOTDIR": "",
               "COUCHMIX_CACHE_DIR": "", "MSB_HOME": str(home / ".microsandbox")}
        with patch.dict(os.environ, env), patch.object(sys, "platform", "linux"):
            plan = sdk_uninstall.plan_uninstall(app)
            self.assertEqual(plan.wrapper, wrapper_link)

            # If removing install_dir fails, wrapper must stay intact and both paths must be named.
            real_rmtree = sdk_uninstall._rmtree
            def fail_install_dir(path):
                if sdk_uninstall._same_path(path, install_dir):
                    raise PermissionError("busy")
                return real_rmtree(path)
            with patch.object(sdk_uninstall, "_rmtree", side_effect=fail_install_dir):
                with self.assertRaises(RuntimeError) as err:
                    sdk_uninstall.execute_uninstall(plan)
            self.assertIn(str(install_dir), str(err.exception))
            self.assertIn(str(wrapper_link), str(err.exception))
            self.assertTrue(wrapper_link.is_symlink())

            # Unwritable .bashrc warns and continues; .zshrc is updated, install_dir and symlinked wrapper go away.
            bashrc.write_bytes(b"# bash\n\n" + sdk_uninstall.PROFILE_PATH_LINE.encode("ascii") + b"\n")
            zshrc.write_bytes(b"# zsh\n\n" + sdk_uninstall.PROFILE_PATH_LINE.encode("ascii") + b"\n")
            plan = sdk_uninstall.plan_uninstall(app)
            orig_remove_line = sdk_uninstall._remove_profile_line
            def fail_bashrc(path):
                if sdk_uninstall._same_path(path, bashrc):
                    raise PermissionError("read-only bind mount")
                return orig_remove_line(path)
            with patch.object(sdk_uninstall, "_remove_profile_line", side_effect=fail_bashrc):
                result = sdk_uninstall.execute_uninstall(plan)

        self.assertTrue(result.removed_path)
        self.assertTrue(any(str(bashrc) in w and "read-only bind mount" in w for w in result.warnings), result.warnings)
        self.assertEqual(zshrc.read_bytes(), b"# zsh\n")
        self.assertFalse(install_dir.exists())
        self.assertFalse(wrapper_link.exists() or wrapper_link.is_symlink())
        self.assertTrue(real_wrapper.is_file())

    def test_uninstall_warns_on_missing_msb_and_failed_msb_listings(self):
        from sdk import uninstall as sdk_uninstall
        import msb_host
        home = self.root / "home"
        app = home / ".local/share/couchmix/couchmix.pyz"
        app.parent.mkdir(parents=True)
        with zipfile.ZipFile(app, "w") as archive:
            archive.writestr("sdk/kit-version.txt", "1.0.0")
        msb_home = home / ".microsandbox"
        (msb_home / "db").mkdir(parents=True)
        broken_msb = home / ".cache/couchmix/sdk/microsandbox/deadbeef/msb"
        broken_msb.parent.mkdir(parents=True)
        broken_msb.touch(mode=0o755)

        env = {"HOME": str(home), "XDG_DATA_HOME": "", "XDG_CONFIG_HOME": "",
               "XDG_CACHE_HOME": "", "XDG_STATE_HOME": "", "COUCHMIX_CACHE_DIR": "",
               "MSB_HOME": str(msb_home)}

        # Case 1: MSB_HOME exists, but no usable msb binary works -> must warn instead of silently skipping.
        with patch.dict(os.environ, env), patch.object(sys, "platform", "linux"), \
                patch.object(msb_host, "find_msb", return_value=None), \
                patch.object(shutil, "which", return_value=None), \
                patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(["msb"], 1, "", "bad")):
            plan = sdk_uninstall.plan_uninstall(app)
        self.assertTrue(any("no usable msb binary" in w and str(msb_home) in w for w in plan.warnings), plan.warnings)

        # Case 2: msb volume list / image list / inspect failures must all surface warnings.
        def failing_listings(cmd, **kwargs):
            args = tuple(cmd[1:])
            if args == ("--local", "list", "--format", "json"):
                return subprocess.CompletedProcess(cmd, 0, json.dumps([{"name": "couchmix-dev"}]), "")
            if args == ("--local", "inspect", "--format", "json", "couchmix-dev"):
                return subprocess.CompletedProcess(cmd, 1, "", "inspect failed")
            if args == ("--local", "volume", "list", "--quiet"):
                return subprocess.CompletedProcess(cmd, 1, "", "volume list failed")
            if args == ("image", "list", "--quiet"):
                return subprocess.CompletedProcess(cmd, 1, "", "image list failed")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with patch.dict(os.environ, env), patch.object(sys, "platform", "linux"), \
                patch.object(msb_host, "find_msb", return_value=str(broken_msb)), \
                patch.object(subprocess, "run", side_effect=failing_listings):
            plan = sdk_uninstall.plan_uninstall(app)
        joined = "\n".join(plan.warnings)
        self.assertIn("inspect failed", joined)
        self.assertIn("volume list failed", joined)
        self.assertIn("image list failed", joined)
        self.assertFalse(plan.remove_msb_home)
