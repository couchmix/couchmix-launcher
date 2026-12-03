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
        with patch.object(self.cli, "ARCHIVE", str(app)):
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
        self.assertEqual((project / "CLAUDE.md").read_text(), "@AGENTS.md\n")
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

    def test_grouped_help_and_first_dev_hint(self):
        with redirect_stdout(io.StringIO()) as output, self.assertRaises(SystemExit):
            self.cli.main(["--help"])
        help_text = output.getvalue()
        for heading in ("Local dev", "Playtest & inspect", "Hardware TV & publishing"):
            self.assertIn(heading, help_text)
        self.assertIn("upgrade", help_text)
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
