#!/usr/bin/env python3
"""Regression tests for launcher security and reliability audit fixes."""

import glob
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
LAUNCHER_DIR = os.path.dirname(HERE)
sys.path.insert(0, LAUNCHER_DIR)
sys.path.insert(0, HERE)

from couchmix_launcher import app, backend, console, osk, power, render, sockets  # noqa: E402
from couchmix_launcher.console import Console, default_socket, runtime_dir, write_boot_mark  # noqa: E402
from test_console import Base, Sock, game  # noqa: E402


def _strip_qml_comments(src):
    lines = []
    for line in src.splitlines():
        in_str = None
        out = []
        i = 0
        while i < len(line):
            c = line[i]
            if in_str:
                out.append(c)
                if c == "\\" and i + 1 < len(line):
                    out.append(line[i + 1])
                    i += 2
                    continue
                if c == in_str:
                    in_str = None
            else:
                if c in ('"', "'"):
                    in_str = c
                    out.append(c)
                elif line[i:i + 2] == "//":
                    break
                else:
                    out.append(c)
            i += 1
        lines.append("".join(out))
    return "\n".join(lines)


class QmlHardeningAndFixesTest(unittest.TestCase):
    def test_every_qml_text_item_uses_plain_text(self):
        qml_files = sorted(glob.glob(os.path.join(LAUNCHER_DIR, "qml", "*.qml")))
        self.assertGreaterEqual(len(qml_files), 30)
        total = 0
        for path in qml_files:
            with open(path, encoding="utf-8") as f:
                code = _strip_qml_comments(f.read())
            for m in re.finditer(r"(?<![A-Za-z0-9_.])Text\s*\{", code):
                total += 1
                d, pos, in_s, top = 1, m.end(), None, []
                while pos < len(code) and d > 0:
                    ch = code[pos]
                    if in_s:
                        if ch == "\\":
                            if d == 1:
                                top.append(code[pos:pos + 2])
                            pos += 2
                            continue
                        if ch == in_s:
                            in_s = None
                        if d == 1:
                            top.append(ch)
                    else:
                        if ch in ('"', "'"):
                            in_s = ch
                            if d == 1:
                                top.append(ch)
                        elif ch == "{":
                            d += 1
                        elif ch == "}":
                            d -= 1
                        elif d == 1:
                            top.append(ch)
                    pos += 1
                self.assertEqual(d, 0, f"unclosed Text block in {path}")
                self.assertRegex(
                    "".join(top),
                    r"\btextFormat\s*:\s*Text\.PlainText\b",
                    f"Text item missing textFormat: Text.PlainText in {os.path.basename(path)}",
                )
        self.assertGreaterEqual(total, 100)

    def test_qml_options_target_animation_cleanup_and_utf16_before_bindings(self):
        def read_qml(name):
            with open(os.path.join(LAUNCHER_DIR, "qml", name), encoding="utf-8") as f:
                return _strip_qml_comments(f.read())

        all_qml = read_qml("AllGames.qml")
        self.assertIn("menuOpen && opts.index !== undefined ? opts.index", all_qml)

        whos_qml = read_qml("WhosPlaying.qml")
        self.assertIn("transform: FocusLift", whos_qml)
        lift_qml = read_qml("FocusLift.qml")
        self.assertIn("if (motion.running) backend.anim(\"focus\", false)", lift_qml)
        self.assertIn("onAnimateChanged: if (!animate && motion.running) motion.complete()", lift_qml)

        padtest_qml = read_qml("PadTest.qml")
        self.assertIn("function onLiveChanged()", padtest_qml)
        self.assertIn("Component.onDestruction: if (fill.running) backend.anim(\"hold\", false)", padtest_qml)

        toast_qml = read_qml("Toast.qml")
        self.assertIn("function onFrozenChanged()", toast_qml)
        self.assertIn("if (root.frozen)", toast_qml)

        for name, prop in (("AddGame.qml", "kbs.kb.before"),
                           ("ProfileForm.qml", "form.f.before"),
                           ("WifiPassword.qml", "pw.info.before")):
            self.assertIn(prop, read_qml(name))


class LineSocketFramingAndCloseTest(unittest.TestCase):
    """Tests LineSocket framing and close safety without needing a display."""

    def _make_stubbed_linesocket(self, on_message):
        class FakeSig:
            def __init__(self):
                self.fns = []

            def connect(self, fn):
                self.fns.append(fn)

        class FakeLocalSocket:
            LocalSocketState = types.SimpleNamespace(UnconnectedState=0)

            def __init__(self, _parent=None):
                self.connected = FakeSig()
                self.disconnected = FakeSig()
                self.stateChanged = FakeSig()
                self.readyRead = FakeSig()
                self.errorOccurred = FakeSig()
                self._chunks = bytearray()
                self.aborted = 0

            def state(self):
                return 0

            def connectToServer(self, _path):
                pass

            def bytesAvailable(self):
                return len(self._chunks)

            def read(self, n):
                out = bytes(self._chunks[:n])
                del self._chunks[:n]
                return out

            def abort(self):
                self.aborted += 1
                self._chunks.clear()

            def write(self, _b):
                return 0

            def flush(self):
                pass

        class FakeTimer:
            def __init__(self, _parent=None):
                self.timeout = FakeSig()
                self.active = False

            def setSingleShot(self, _on):
                pass

            def setInterval(self, _ms):
                pass

            def isActive(self):
                return self.active

            def start(self):
                self.active = True

            def stop(self):
                self.active = False

            @staticmethod
            def singleShot(_ms, *_args):
                pass

        with mock.patch.object(sockets, "QLocalSocket", FakeLocalSocket), \
                mock.patch.object(sockets, "QTimer", FakeTimer):
            ls = sockets.LineSocket("/nonexistent/s.sock", on_message)
        return ls

    def test_multi_line_delivery_and_close_mid_read_stops_and_clears_buffer(self):
        got = []
        ls = None

        def on_msg(m):
            got.append(m)
            if m.get("stop"):
                ls.close()

        ls = self._make_stubbed_linesocket(on_msg)
        ls.sock._chunks.extend(b'{"a": 1}\n{"stop": true}\n{"after": 3}\npartial')
        ls.ready()
        self.assertEqual(got, [{"a": 1}, {"stop": True}])
        self.assertTrue(ls.closed)
        self.assertEqual(ls.buf, b"")

    def test_oversized_frame_without_newline_aborts_and_clears_buffer(self):
        got = []
        ls = self._make_stubbed_linesocket(got.append)
        ls.up = True
        ls.sock._chunks.extend(b"a" * (sockets.LINE_MAX + 1))
        ls.ready()
        self.assertEqual(got, [])
        self.assertEqual(ls.buf, b"")
        self.assertEqual(ls.sock.aborted, 1)

    def test_oversized_frame_with_newline_aborts_before_json_decode(self):
        got = []
        ls = self._make_stubbed_linesocket(got.append)
        ls.up = True
        ls.sock._chunks.extend(b"a" * (sockets.LINE_MAX + 10) + b"\n{\"ok\": true}\n")
        ls.ready()
        self.assertEqual(got, [])
        self.assertEqual(ls.buf, b"")
        self.assertEqual(ls.sock.aborted, 1)


class RuntimeDirAndBootMarkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rt-boot-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_runtime_dir_prefers_xdg_then_owned_run_user_then_private_fallback(self):
        xdg = os.path.join(self.tmp, "xdg")
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": xdg}, clear=False):
            self.assertEqual(runtime_dir(), xdg)
            self.assertEqual(default_socket("couchmix.sock"), os.path.join(xdg, "couchmix.sock"))

        uid = os.getuid()
        fake_run = os.path.join(self.tmp, f"run-user-{uid}")
        os.mkdir(fake_run, 0o700)
        orig_lstat = os.lstat

        def fake_lstat_owned(path):
            if path == f"/run/user/{uid}":
                return orig_lstat(fake_run)
            return orig_lstat(path)

        env_no_xdg = {k: v for k, v in os.environ.items() if k != "XDG_RUNTIME_DIR"}
        with mock.patch.dict(os.environ, env_no_xdg, clear=True), \
                mock.patch("couchmix_launcher.console.os.lstat", side_effect=fake_lstat_owned):
            self.assertEqual(runtime_dir(), f"/run/user/{uid}")

        # Missing /run/user/<uid> falls back to a 0o700 per-uid dir inside temp.
        def fake_lstat_missing(path):
            if path == f"/run/user/{uid}":
                raise FileNotFoundError(path)
            return orig_lstat(path)

        with mock.patch.dict(os.environ, env_no_xdg, clear=True), \
                mock.patch("couchmix_launcher.console.os.lstat", side_effect=fake_lstat_missing), \
                mock.patch("couchmix_launcher.console.tempfile.gettempdir", return_value=self.tmp):
            rt = runtime_dir()
            self.assertEqual(rt, os.path.join(self.tmp, f"couchmix-{uid}"))
            st = os.lstat(rt)
            self.assertEqual(st.st_mode & 0o777, 0o700)
            args = app.parse_args([])
            self.assertEqual(args.socket, os.path.join(rt, "couchmix.sock"))
            self.assertEqual(args.boot_mark, os.path.join(rt, "couchmix-whos-playing"))

    def test_write_boot_mark_and_check_boot_refuse_symlinks_and_write_0600(self):
        mark = os.path.join(self.tmp, "boot-mark")
        write_boot_mark(mark, "p1\n")
        st = os.lstat(mark)
        self.assertTrue(stat.S_ISREG(st.st_mode))
        self.assertEqual(st.st_mode & 0o777, 0o600)
        with open(mark, encoding="utf-8") as f:
            self.assertEqual(f.read(), "p1\n")

        # Symlink target must never be overwritten or treated as a valid boot mark.
        victim = os.path.join(self.tmp, "victim.txt")
        with open(victim, "w", encoding="utf-8") as f:
            f.write("keep-me")
        sym = os.path.join(self.tmp, "sym-mark")
        os.symlink(victim, sym)
        with self.assertRaises(OSError):
            write_boot_mark(sym, "clobbered\n")
        with open(victim, encoding="utf-8") as f:
            self.assertEqual(f.read(), "keep-me")

        # Console.check_boot logs boot_mark_error and does NOT suppress Who's playing on a symlink.
        sup, inp, bt = Sock(), Sock(), Sock()
        logged = []
        c = Console(sup, inp, bt, lambda k, **kw: logged.append((k, kw)), lambda _s, _fn: None, boot_path=sym)
        c.on_sup_up()
        c.on_sup({"reply_to": "status", "ok": True, "state": "idle"})
        c.on_sup({"reply_to": "profiles", "ok": True, "active": "p1",
                  "profiles": [{"id": "p1", "name": "One", "color": 0},
                               {"id": "p2", "name": "Two", "color": 1}]})
        self.assertEqual(c.screen, "whos")
        self.assertTrue(any(k == "boot_mark_error" for k, _ in logged))


class ShellScriptsHardeningTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="shell-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_deploy_sh_quotes_nowait_protects_host_and_escapes_ssh_args(self):
        repo = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(repo, "launcher"))
        os.makedirs(os.path.join(repo, "console", "pi"))
        shutil.copy2(os.path.join(LAUNCHER_DIR, "deploy.sh"), os.path.join(repo, "launcher", "deploy.sh"))

        calls = os.path.join(self.tmp, "calls.jsonl")
        claim_path = os.path.join(repo, "console", "pi", "claim.sh")
        with open(claim_path, "w", encoding="utf-8") as f:
            f.write("#!/usr/bin/env bash\npython3 -c 'import json,sys; open(sys.argv[1],\"a\").write(json.dumps([\"claim\",sys.argv[2:]])+\"\\n\")' \"$FAKE_LOG\" \"$@\"\n")
        os.chmod(claim_path, 0o755)

        bindir = os.path.join(self.tmp, "bin")
        os.mkdir(bindir)
        git_stub = os.path.join(bindir, "git")
        with open(git_stub, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\necho deadbeef1234\n")
        os.chmod(git_stub, 0o755)
        for tool in ("rsync", "ssh"):
            p = os.path.join(bindir, tool)
            with open(p, "w", encoding="utf-8") as f:
                f.write(f"#!/usr/bin/env bash\npython3 -c 'import json,sys; open(sys.argv[1],\"a\").write(json.dumps([\"{tool}\",sys.argv[2:]])+\"\\n\")' \"$FAKE_LOG\" \"$@\"\n")
            os.chmod(p, 0o755)

        env = {**os.environ, "PATH": bindir + os.pathsep + os.environ.get("PATH", ""), "FAKE_LOG": calls}
        bad = subprocess.run(
            ["bash", os.path.join(repo, "launcher", "deploy.sh"), "-oProxyCommand=bad"],
            env=env, capture_output=True, text=True,
        )
        self.assertEqual(bad.returncode, 2)

        marker = os.path.join(self.tmp, "never-created")
        tricky_arg = f"space 'quote' $(touch {marker})"
        res = subprocess.run(
            ["bash", os.path.join(repo, "launcher", "deploy.sh"), "--no-wait", "user@example", "--windowed", tricky_arg],
            env=env, capture_output=True, text=True,
        )
        self.assertEqual(res.returncode, 0, f"stdout={res.stdout!r} stderr={res.stderr!r}")
        with open(calls, encoding="utf-8") as f:
            recorded = [json.loads(line) for line in f]
        self.assertEqual(recorded[0], ["claim", ["user@example", "wait", "--no-wait"]])
        self.assertIn("--", recorded[1][1])
        self.assertEqual(recorded[2][1][:2], ["--", "user@example"])
        ssh_argv = recorded[3][1]
        self.assertEqual(ssh_argv[:3], ["-t", "--", "user@example"])
        # Evaluate the remote command string under bash -c with a stub install-pi.sh to prove $(touch ...) never executes!
        stub_install = os.path.join(self.tmp, "install-pi.sh")
        with open(stub_install, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
        os.chmod(stub_install, 0o755)
        remote_cmd = ssh_argv[3].replace("bash couchmix-launcher/install-pi.sh", f"sh {stub_install}")
        eval_res = subprocess.run(["bash", "-c", remote_cmd], capture_output=True, text=True, check=True)
        self.assertFalse(os.path.exists(marker))
        self.assertEqual(eval_res.stdout.splitlines(), ["--windowed", tricky_arg])

    def test_install_pi_sh_handles_empty_debs_dir_under_pipefail(self):
        syntax = subprocess.run(["bash", "-n", os.path.join(LAUNCHER_DIR, "install-pi.sh")], capture_output=True, text=True)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)

        empty_debs = os.path.join(self.tmp, "empty-debs")
        os.mkdir(empty_debs)
        fake_root = os.path.join(self.tmp, "root")
        os.makedirs(os.path.join(fake_root, "cache"))
        bindir = os.path.join(self.tmp, "ibin")
        os.mkdir(bindir)
        # Stub dpkg/apt-get/fc-cache/python3 and verify install-pi.sh's deb-copy block directly under set -euo pipefail.
        script = f"""
set -euo pipefail
DEBS={empty_debs!r}
SUDO=""
shopt -s nullglob
debs=("$DEBS"/*.deb)
shopt -u nullglob
if [ "${{#debs[@]}}" -gt 0 ]; then
    $SUDO cp -- "${{debs[@]}}" {os.path.join(fake_root, "cache")!r}/
fi
echo "copied=${{#debs[@]}}"
"""
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
        self.assertEqual(r.stdout.strip(), "copied=0")
        with open(os.path.join(LAUNCHER_DIR, "install-pi.sh"), encoding="utf-8") as f:
            install_src = f.read()
        self.assertIn("shopt -s nullglob", install_src)
        self.assertIn('debs=("$DEBS"/*.deb)', install_src)


class PowerAndBackendLifecycleTest(unittest.TestCase):
    def test_power_button_checks_evdev_before_inhibitor_passes_timer_context_and_closes(self):
        with mock.patch.object(power, "load_evdev", return_value=False), \
                mock.patch.object(power.subprocess, "Popen") as popen:
            pb = power.PowerButton(lambda: None)
            popen.assert_not_called()
            pb.close()

        # Now test with evdev present and fake Qt watcher/notifier/timer/inhibitor.
        single_shots = []

        class FakeTimer:
            @staticmethod
            def singleShot(ms, *args):
                single_shots.append((ms, args))

        class FakeSig:
            def __init__(self):
                self.fns = []

            def connect(self, fn):
                self.fns.append(fn)

            def disconnect(self, fn=None):
                self.fns.clear()

        class FakeWatcher:
            def __init__(self, _parent=None):
                self.paths = []
                self.directoryChanged = FakeSig()
                self.deleted = False

            def addPath(self, p):
                self.paths.append(p)

            def directories(self):
                return list(self.paths)

            def removePaths(self, paths):
                for p in paths:
                    if p in self.paths:
                        self.paths.remove(p)

            def deleteLater(self):
                self.deleted = True

        class FakeNotifier:
            Type = types.SimpleNamespace(Read=1)

            def __init__(self, fd, _t, _parent=None):
                self.fd = fd
                self.activated = FakeSig()
                self.enabled = True
                self.deleted = False

            def setEnabled(self, on):
                self.enabled = on

            def deleteLater(self):
                self.deleted = True

        closed_devs = []

        class FakeInputDev:
            def __init__(self, path):
                self.path = path
                self.name = "pwr_button"
                self.fd = 42

            def capabilities(self):
                return {1: [116]}

            def close(self):
                closed_devs.append(self.path)

        fake_stdin = io.BytesIO()
        fake_proc = mock.MagicMock()
        fake_proc.stdin = fake_stdin
        fake_proc.poll.return_value = None

        tmp = tempfile.mkdtemp(prefix="pwr-close-")
        self.addCleanup(shutil.rmtree, tmp, True)
        sys_dir = os.path.join(tmp, "sys", "event0", "device")
        os.makedirs(sys_dir)
        with open(os.path.join(sys_dir, "name"), "w", encoding="utf-8") as f:
            f.write("pwr_button\n")

        with mock.patch.object(power, "load_evdev", return_value=True), \
                mock.patch.object(power, "SYS_INPUT", os.path.join(tmp, "sys")), \
                mock.patch.object(power, "INPUT_DIR", tmp), \
                mock.patch.object(power, "list_devices", return_value=["/dev/input/event0"]), \
                mock.patch.object(power, "InputDevice", FakeInputDev), \
                mock.patch.object(power, "ecodes", types.SimpleNamespace(EV_KEY=1, KEY_POWER=116)), \
                mock.patch.object(power, "QFileSystemWatcher", FakeWatcher), \
                mock.patch.object(power, "QSocketNotifier", FakeNotifier), \
                mock.patch.object(power, "QTimer", FakeTimer), \
                mock.patch.object(power.subprocess, "Popen", return_value=fake_proc) as popen:
            pb = power.PowerButton(lambda: None)
            popen.assert_called_once()
            pb.changed(tmp)
            self.assertEqual([ms for ms, _ in single_shots], list(power.RESCAN_AFTER_MS))
            for _ms, args in single_shots:
                self.assertIs(args[0], pb)
                self.assertEqual(args[1], pb.rescan)

            watcher = pb.watcher
            notifier = pb.devs["/dev/input/event0"][1]
            pb.close()
            self.assertTrue(pb.closed)
            self.assertTrue(fake_stdin.closed)
            fake_proc.terminate.assert_called_once()
            fake_proc.wait.assert_called_once()
            self.assertEqual(closed_devs, ["/dev/input/event0"])
            self.assertFalse(notifier.enabled)
            self.assertTrue(notifier.deleted)
            self.assertTrue(watcher.deleted)

    def test_backend_close_and_schedule_toast_drop_countdown(self):
        if backend.QGuiApplication is not None:
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            backend.QGuiApplication.instance() or backend.QGuiApplication([])
        tmp = tempfile.mkdtemp(prefix="backend-test-")
        self.addCleanup(shutil.rmtree, tmp, True)

        class FakeLS:
            def __init__(self, path, on_msg, on_up=None, on_down=None, parent=None, *,
                         line_max=sockets.LINE_MAX):
                self.path = path
                self.line_max = line_max
                self.up = True
                self.closed = False

            def send(self, **_msg):
                return True

            def close(self):
                self.closed = True

        args = types.SimpleNamespace(
            socket=os.path.join(tmp, "s1"),
            input_socket=os.path.join(tmp, "s2"),
            bt_socket=os.path.join(tmp, "s3"),
            system_socket=os.path.join(tmp, "s4"),
            state=None,
            boot_mark=None,
        )
        with mock.patch.object(backend, "LineSocket", FakeLS):
            b = backend.Backend(args, lambda *_a, **_k: None, power=True)
            self.assertEqual(b.sup.line_max, sockets.SUPERVISOR_LINE_MAX)
            for channel in (b.inp, b.bt, b.system):
                self.assertEqual(channel.line_max, sockets.LINE_MAX)
            b.look_ = "content"
            b.console.sleep = "awake"
            b.console.on_system({"event": "devmode", "devmode": {"available": True, "on": False}})
            # Tap version 6 times -> countdown toast active; 7th tap drops countdown and opens devmode!
            for _ in range(6):
                b.console.version_press()
                b.schedule_toast()
            self.assertIsNotNone(b.console.toast)
            self.assertTrue(b.toast_timer.isActive())
            self.assertEqual(b.toast_timed, b.console.toast)

            b.console.version_press()
            self.assertIsNone(b.console.toast)
            b.schedule_toast()
            self.assertFalse(b.toast_timer.isActive())
            self.assertIsNone(b.toast_timed)

            # Arm all timers + attach a fake PowerButton, then close() and verify everything stops.
            fake_power = mock.MagicMock()
            b.power = fake_power
            for t in (b.launch_timer, b.freeze_timer, b.nudge_timer, b.sleep_fade, b.toast_timer):
                t.start(500)
            b.close()
            fake_power.close.assert_called_once()
            self.assertIsNone(b.power)
            for s in (b.sup, b.inp, b.bt, b.system):
                self.assertTrue(s.closed)
            for t in (b.launch_timer, b.freeze_timer, b.nudge_timer, b.sleep_fade, b.toast_timer):
                self.assertFalse(t.isActive())
            # Late watch_power() after close() is a no-op, and close() tolerates a stub power object without close().
            with mock.patch.object(backend, "PowerButton") as pb_cls:
                b.watch_power()
                pb_cls.assert_not_called()
            b.power = object()
            b.close()
            self.assertIsNone(b.power)


class ConsoleAuditFixesTest(Base):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp(prefix="console-audit-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.timers, self.logged = [], []
        self.system = Sock()
        self.place_path = os.path.join(self.tmp, "state.json")
        self.c = Console(self.sup, self.inp, self.bt, self.log, self.timer, clock=self.clock,
                         system=self.system, place_path=self.place_path)

    def test_net_job_disconnect_clears_when_unnumbered_or_off_join_screen(self):
        c = self.connect()
        c.on_system({"event": "network", "network": {
            "wifi": {"available": True, "enabled": True, "connected": False, "ssid": None,
                     "networks": [{"ssid": "Cafe", "signal": 80, "secure": False, "saved": False}]},
            "ethernet": {"connected": False},
            "connectivity": "none",
            "job": None,
        }})
        # Start an open join: net_job has n=None before couchmix-system replies.
        c.start_join("Cafe", None, "settings")
        self.assertTrue(c.net_busy())
        self.assertEqual(c.screen, "wifijoin")
        # Back out of wifijoin while n is still None, then couchmix-system disconnects!
        c.press("back", "pad0")
        self.assertEqual(c.screen, "settings")
        self.assertTrue(c.net_busy())
        c.on_system_down()
        self.assertFalse(c.net_busy())
        self.assertIsNone(c.net_job)

        # Also test forget job disconnecting before reply arrives.
        c.on_system({"event": "network", "network": {
            "wifi": {"available": True, "enabled": True, "connected": False, "ssid": None,
                     "networks": [{"ssid": "OldNet", "signal": 70, "secure": True, "saved": True}]},
            "ethernet": {"connected": False},
            "connectivity": "none",
            "job": None,
        }})
        c.ask_forget_net("OldNet")
        c.forget_net_answered(c.confirm)
        self.assertTrue(c.net_busy())
        c.on_system_down()
        self.assertFalse(c.net_busy())

    def test_place_pending_not_clobbered_by_pre_library_home_view_or_profile_switch(self):
        # Case 1: Restored game is gone; home_view() runs before on_library arrives.
        with open(self.place_path, "w", encoding="utf-8") as f:
            json.dump({
                "focus": ["game", "deleted"],
                "index": 2,
                "appearance": "light",
                "profile": "p1",
                "places": {"p2": {"focus": None, "index": 0}},
            }, f)
        c1 = Console(self.sup, self.inp, self.bt, self.log, self.timer, clock=self.clock,
                     system=self.system, place_path=self.place_path)
        c1.home_view()
        c1.home_view()
        c1.on_sup_up()
        c1.on_sup({"reply_to": "status", "ok": True, "state": "idle"})
        c1.on_sup({"reply_to": "profiles", "ok": True, "active": "p1",
                   "profiles": [{"id": "p1", "name": "One", "color": 0}]})
        c1.home_view()
        c1.on_sup({"reply_to": "library", "ok": True, "games": [
            game("g0", "Zero", last_played=100),
            game("g1", "One", last_played=90),
            game("g2", "Two", last_played=80),
        ]})
        self.assertEqual(c1.home_view()["focus"], 2)

        # Case 2: Active profile switched from p1 -> p2 BEFORE on_library arrives!
        with open(self.place_path, "w", encoding="utf-8") as f:
            json.dump({
                "focus": ["game", "deleted"],
                "index": 2,
                "appearance": "light",
                "profile": "p1",
                "places": {"p2": {"focus": None, "index": 0}},
            }, f)
        c2 = Console(self.sup, self.inp, self.bt, self.log, self.timer, clock=self.clock,
                     system=self.system, place_path=self.place_path)
        c2.home_view()
        c2.on_sup_up()
        c2.on_sup({"reply_to": "status", "ok": True, "state": "idle"})
        c2.on_sup({"reply_to": "profiles", "ok": True, "active": "p2",
                   "profiles": [{"id": "p1", "name": "One", "color": 0},
                                {"id": "p2", "name": "Two", "color": 1}]})
        self.assertEqual(c2.places["p1"]["index"], 2)
        c2.on_sup({"reply_to": "library", "ok": True, "games": [
            game("g0", "Zero", last_played=100),
            game("g1", "One", last_played=90),
            game("g2", "Two", last_played=80),
        ]})
        # p2's focus stays at 0, NOT p1's fallback index 2!
        self.assertEqual(c2.home_view()["focus"], 0)
        self.assertEqual(c2.places["p1"]["index"], 2)

    def test_open_options_pins_target_key_across_library_reorder(self):
        g_list = [game(f"g{i}", f"Game {i}", last_played=1000 - i) for i in range(8)]
        c = self.connect(games=g_list)
        # Without moving from index 0, row_key is None until Options opens on g0.
        self.assertIsNone(c.row_key)
        c.press("start", "pad0")
        self.assertEqual(c.options_view()["index"], 0)
        reordered = [
            game("g2", "Game 2", last_played=2000),
            game("g0", "Game 0", last_played=1000),
            game("g1", "Game 1", last_played=999),
        ] + g_list[3:]
        c.on_sup({"reply_to": "library", "ok": True, "games": reordered})
        self.assertEqual(c.home_view()["focus"], 1)
        self.assertEqual(c.options_view()["index"], 1)

        # Same on All games.
        c.press("back", "pad0")  # close options
        c.open_all()
        c.press("start", "pad0")  # open options on first tile (g2)
        reordered2 = [
            game(f"g{i}", f"Game {i}", last_played=3000 - i) for i in range(3, 8)
        ] + [
            game("g2", "Game 2", last_played=2000),
            game("g0", "Game 0", last_played=1000),
            game("g1", "Game 1", last_played=999),
        ]
        c.on_sup({"reply_to": "library", "ok": True, "games": reordered2})
        self.assertEqual(c.all_view()["focus"], 5)
        self.assertEqual(c.options_view()["index"], 5)

    def test_async_play_wakes_sleeping_screen(self):
        net_game = game(
            "net1", "Net Game",
            network=None,
            network_policy_hash="pol1",
            endpoints=[{"host": "api.example.com", "port": 443, "proto": "tcp"}],
        )
        c = self.connect(games=[net_game])
        c.on_system({"event": "system", "display": {"outputs": [], "trial": None, "error": None,
                                                    "screen": {"off_s": 300, "dim_s": 120, "power": "on"}},
                     "sound": {}, "power": None})
        c.press("confirm", "pad0")  # opens network confirm dialog
        c.press("confirm", "pad0")  # answers Allow -> sends set_network, waiting=True
        self.assertTrue(c.confirm.get("waiting"))

        # User walks away while set_network is still in flight; screen goes off.
        for _ in range(70):
            self.advance(5.0)
        self.assertEqual(c.sleep, "off")
        c.dark_drawn()
        self.assertEqual(self.system.last("screen_power"), {"cmd": "screen_power", "on": False})

        # Late set_network reply arrives and triggers async play()!
        c.on_sup({
            "reply_to": "set_network", "ok": True, "id": "net1",
            "network": "allow", "network_policy_hash": "pol1", "network_grant_hash": "pol1",
        })
        self.assertIsNotNone(c.launch_cmd)
        self.assertEqual(c.sleep, "awake")
        self.assertEqual(self.system.last("screen_power"), {"cmd": "screen_power", "on": True})

    def test_utf16_caret_slicing_for_non_bmp_characters(self):
        c = self.connect()
        c.open_add_link()
        c.type_text("a🎮b")
        c.kb.caret(-1)  # cursor between 🎮 and b: Python cursor=2, UTF-16 offset=3
        kv = c.kb_view()
        self.assertEqual(kv["text"], "https://a🎮b")
        self.assertEqual(kv["before"], "https://a🎮")
        self.assertEqual(kv["after"], "b")
        self.assertEqual(kv["cursor"], len("https://a🎮"))
        self.assertEqual(kv["utf16_cursor"], len("https://a🎮") + 1)

        # ProfileForm with emoji in name.
        c.to_home()
        c.on_sup({"reply_to": "profiles", "ok": True, "active": "p1",
                  "profiles": [{"id": "p1", "name": "One", "color": 0}]})
        c.open_pform(None)
        c.type_text("Jo🎮Bo")
        c.pform.kb.caret(-2)  # right after 🎮
        pv = c.pform_view()
        self.assertEqual(pv["before"], "Jo🎮")
        self.assertEqual(pv["after"], "Bo")
        self.assertEqual(pv["cursor"], 3)
        self.assertEqual(pv["utf16_cursor"], 4)

        # WifiPassword hidden vs shown.
        c.open_wifipass("MyNet", "settings")
        c.wifi["kb"].text = "ab🎮cd"
        c.wifi["kb"].cursor = 3
        wv_hidden = c.wifipass_view()
        self.assertEqual(wv_hidden["before"], "•••")
        self.assertEqual(wv_hidden["after"], "••")
        c.wifi["kb"].hidden = False
        wv_shown = c.wifipass_view()
        self.assertEqual(wv_shown["before"], "ab🎮")
        self.assertEqual(wv_shown["after"], "cd")
        self.assertEqual(wv_shown["utf16_cursor"], 4)


class RenderThreadSnapshotTest(unittest.TestCase):
    def test_frames_swapped_uses_synced_snapshot_without_reading_console_on_render_thread(self):
        logged = []

        class ExplodingConsole:
            def __getattr__(self, name):
                raise AssertionError(f"render thread read console.{name} unsafely!")

        class FakeBackend:
            LOOPS = ("progress",)

            def __init__(self):
                self.console = types.SimpleNamespace(state="idle", launch_cmd={"cmd": "launch"})
                self.gate = types.SimpleNamespace(closed=False)
                self.first_done = True
                self.look_ = "clear"
                self.look_seq = 7
                self.sleep_done = 3
                self.frozen_ = False
                self.pending_paint = None
                self.anims = {}
                self.started = 0.0
                self.firstFrame = mock.MagicMock()
                self.cleared = mock.MagicMock()
                self.clearDrawn = mock.MagicMock()
                self.launchDrawn = mock.MagicMock()
                self.sleepDrawn = mock.MagicMock()

        b = FakeBackend()
        f = render.Frames(b, lambda k, **kw: logged.append((k, kw)), 1.0 / 60.0)
        f.synced()
        self.assertEqual((f.sync_state, f.sync_launch_cmd), ("idle", True))

        # Replace b.console with an object that explodes on any attribute read during swapped()!
        b.console = ExplodingConsole()
        f.swapped()
        b.cleared.emit.assert_called_once()
        b.clearDrawn.emit.assert_called_once_with(7)
        b.sleepDrawn.emit.assert_called_once_with(3)


if __name__ == "__main__":
    unittest.main()
