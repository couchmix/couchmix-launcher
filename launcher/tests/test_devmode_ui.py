#!/usr/bin/env python3
"""Developer mode's screens in the launcher, headless (milestone 020; as
test_network_ui): the version line's presses from the pad, the Developer
mode screen off, turning on, showing a code, a key sent with it over TCP
on the TV with its fingerprint for Add key, then added, on, Turn off's question, a code run out, a console set up by
setup.sh, and one without developer mode, in light and dark, each on the
window, clear of the hints and readable; and Settings saying it's on.

Against the fake library supervisor's design seed, couchmix-bt's fake,
and the real couchmix-system, its devmode.py over the real root helper's
logic (devhelper.py) behind a pretend systemctl and a pretend root
filesystem. Needs PySide6: in the sim, from the repo root,

  docker run --rm -v "$PWD":/repo -w /repo/launcher m5-sim python3 -m unittest -v tests.test_devmode_ui

With COUCHMIX_SCREENS=<dir> it saves what it renders there.
"""

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
from driver import Driver, CONSOLE, qt  # noqa: E402

sys.path.insert(0, os.path.join(CONSOLE, "tests"))
sys.path.insert(0, os.path.join(REPO, "system"))
sys.path.insert(0, os.path.join(REPO, "system", "tests"))

from couchmix_system import devhelper  # noqa: E402
from test_devhelper import ED, Run  # noqa: E402

if qt:
    from couchmix_launcher import console, devmode, theme
    from test_settings_ui import System
    from test_system_ui import design_tv

PRO = "E4:17:D8:00:00:01"


class DevSystem(System if qt else object):
    """couchmix-system in a thread, as test_settings_ui's, with developer
    mode over a pretend root: systemctl starting the helper's units runs
    the helper's own logic there (held at gate while the test looks at
    the screen turning on)."""

    def __init__(self, tmp, sup_sock, locked=False, installed=True):
        self.paths = devhelper.Paths(os.path.join(tmp, "root"))
        self.home = os.path.join(tmp, "home")
        os.makedirs(self.home, exist_ok=True)
        self.keys = os.path.join(self.home, ".ssh", "authorized_keys")
        helper = os.path.join(tmp, "couchmix-devmode")
        if installed:
            open(helper, "w").close()
        if locked:
            os.makedirs(os.path.dirname(self.paths.marker))
            with open(self.paths.marker, "w") as f:
                f.write("# setup.sh\n")
            devhelper.add_key(self.keys, devhelper.parse_key(ED))
        self.inner = Run()
        self.gate = threading.Event()
        self.gate.set()
        self.ssh = "active" if locked else "inactive"
        super().__init__(tmp, sup_sock, outs=design_tv(), devmode_root=self.paths.root, devmode_helper=helper,
                         devmode_port=0, devmode_keys=self.keys, mdns_publish="true", devmode_groups=[])

    def run(self, args, **kw):
        if args[:3] == ["systemctl", "is-active", "ssh.service"]:
            return subprocess.CompletedProcess(args, 0, self.ssh + "\n", "")
        if args[:3] == ["systemctl", "--no-ask-password", "start"]:
            self.gate.wait(10)
            verb = args[3].split("@")[1].split(".")[0]
            h = devhelper.Helper(self.paths, run=self.inner, user=self.svc.devmode.user, as_user=lambda fn: fn(),
                                 groups=[], out=lambda m: None)
            h.home = lambda: self.home
            getattr(h, verb)()
            self.ssh = "active" if verb == "on" else "inactive"
            return subprocess.CompletedProcess(args, 0, "", "")
        return System.run(args, **kw)


@unittest.skipIf(qt is None, "needs PySide6 (run it in the m5-sim image)")
class DevModeScreens(Driver, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="m20ui-")
        self.sock = os.path.join(self.tmp, "sup.sock")

    def tearDown(self):
        self.assertEqual(self.qml_warnings(), [])

    def ready(self, **dev):
        import fake_bt
        import fake_library_supervisor as fls
        self.bt = fake_bt.FakeBt(os.path.join(self.tmp, "bt.sock"))
        self.addCleanup(self.bt.close)
        self.bt.paired[PRO] = {"name": "Pro Controller", "connected": True}
        self.fake = fls.Fake(types.SimpleNamespace(socket=self.sock, carts=None, seed="design", play_seconds=600,
                                                   launch_seconds=0.2))
        threading.Thread(target=self.fake.serve, daemon=True).start()
        for _ in range(100):
            if os.path.exists(self.sock):
                break
            time.sleep(0.02)
        self.dsys = DevSystem(self.tmp, self.sock, **dev)
        self.addCleanup(self.dsys.close)
        la = self.launcher(bt_socket=self.bt.path, system_socket=self.dsys.path)
        self.input({"event": "pads", "pads": [{"key": PRO.lower(), "slot": 0, "name": "Pro Controller",
                                               "battery": None, "has_home": True, "silent": False,
                                               "layout": "nintendo"}]})
        self.assertTrue(self.pump(lambda: la.has_library and la.look() == "content" and la.output()
                                  and la.dev.get("available") is not None and la.sys_info, timeout=10))
        self.backend.wrap(self.no_toasts)()
        return la

    def no_toasts(self):
        self.la.toast_queue.clear()
        self.la.toast = None

    def look(self, mode):
        self.backend.wrap(self.la.set_appearance)(mode)

    def both(self, name, then=None):
        self.backend.wrap(self.no_toasts)()
        for mode in ("light", "dark"):
            self.look(mode)
            self.shot(f"{name}-{mode}")
            if then:
                then(mode)
        self.look("light")

    def checked(self, name):
        """The screen's page on the window, under the top bar, clear of
        the hints, and every word readable."""
        def check(mode):
            self.draw()
            w, h = self.view.width(), self.view.height()
            bar = self.box(self.item("topBar"))
            hints = self.box(self.item("hints"))
            for it, (left, top, right, bottom) in self.drawn(self.item("devPage")):
                where = f"{name} ({mode}): {it.objectName() or type(it).__name__} at {(left, top, right, bottom)}"
                self.assertTrue(left >= 0 and top >= bar[3] and right <= w and bottom <= h, where)
                self.assertLessEqual(bottom, hints[1], f"{where} reaches the hints at {hints[1]}")
            self.readable("devPage")
        self.both(name, check)

    def readable(self, name):
        """Every word holds 4.5:1 against what's under it: the ground, or
        a raised panel."""
        t = self.backend.views["theme"]
        seen = []

        def walk(it, fill):
            if it.objectName() in ("devCode", "devKey", "devStatus", "devRows") or it.objectName() == "devButton":
                fill = t["raised"]
            if not it.isVisible():
                return
            if it.inherits("QQuickText") and it.property("text"):
                c = it.property("color").name()
                seen.append(it.property("text"))
                self.assertGreaterEqual(theme.contrast(c, fill or t["ground"]), 4.5,
                                        f"{it.property('text')!r}: {c} on {fill or t['ground']}")
            for child in it.childItems():
                walk(child, fill)
        walk(self.item(name), None)
        self.assertTrue(seen, name)

    def to_about(self):
        la = self.la
        self.tap("up")
        self.tap("right")
        self.tap("a")
        self.assertEqual(la.screen, "settings")
        self.tap("down", [s for s, _ in console.SECTIONS].index("about"))
        self.assertEqual(la.section(), "about")
        return la

    def seven(self):
        la = self.la
        self.tap("a")  # in, on the version line
        for n in range(devmode.VERSION_TAPS):
            self.tap("a")
            if n == 3:
                self.assertTrue(self.pump(lambda: self.backend.views["toast"] ==
                                          "Press A 3 more times for developer mode."))
                self.shot("devmode-count-down")
        self.assertTrue(self.pump(lambda: la.screen == "devmode"))
        self.assertTrue(self.pump(lambda: self.backend.views["devmode"].get("title") == "Developer mode"))

    def send_key(self, code, key=ED, keep=False):
        """One try from "the Mac": its first reply (and, keep, the
        connection, for the last once the TV has answered)."""
        port = self.dsys.svc.devmode.enroller.port
        s = socket.create_connection(("127.0.0.1", port), timeout=10)
        s.sendall((json.dumps({"code": code, "key": key}) + "\n").encode())
        f = s.makefile("rb")
        first = json.loads(f.readline())
        if keep:
            return first, s, f
        s.close()
        return first

    def test_from_off_to_a_key_and_back_off(self):
        la = self.ready()
        self.to_about()
        self.both("settings-about-devmode-off", lambda m: self.assertEqual(
            self.backend.views["hints"], [["B", "Back"]]))
        self.seven()
        self.assertFalse(self.backend.views["toast"].startswith("Press A"), "the count-down is gone")
        self.assertEqual(self.backend.views["devmode"]["buttons"], ["Turn on", "Cancel"])
        self.checked("devmode-off")
        # Turn on, held a moment to see it turning.
        self.dsys.gate.clear()
        self.tap("left")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.dev.get("busy") == "on"))
        self.assertEqual(self.backend.views["devmode"]["status"]["text"], "Turning on...")
        self.assertTrue(self.pump(lambda: "devmode" in self.backend.anims), "the spinner turns")
        self.checked("devmode-turning-on")
        self.dsys.gate.set()
        self.assertTrue(self.pump(lambda: (la.dev.get("enroll") or {}).get("code"), timeout=10))
        code = la.dev["enroll"]["code"]
        self.assertEqual(self.backend.views["devmode"]["code"], code[:3] + " " + code[3:])
        self.assertTrue(os.path.exists(self.dsys.paths.sudoers))
        self.checked("devmode-code")
        # A wrong one, then the right one, from "the Mac".
        self.assertEqual(self.send_key("000000" if code != "000000" else "111111")["error"], "wrong_code")
        self.assertTrue(self.pump(lambda: "2 tries left" in self.backend.views["devmode"]["note"]))
        time.sleep(1.05)
        r, conn, reply = self.send_key(code, keep=True)
        self.addCleanup(conn.close)
        self.assertEqual(r, {"ok": True, "pending": True, "fingerprint": devhelper.parse_key(ED).fingerprint()})
        # On the TV: the key's fingerprint, whole, and nothing added until Add key.
        self.assertTrue(self.pump(lambda: self.backend.views["devmode"].get("key", {}).get("fingerprint")))
        v = self.backend.views["devmode"]
        self.assertEqual((v["key"]["fingerprint"], v["buttons"], v["focus"]),
                         (devhelper.parse_key(ED).fingerprint(), ["Add key", "Don't add"], 1))
        self.assertFalse(os.path.exists(self.dsys.keys))
        self.checked("devmode-key-on-tv")
        fp = self.item("devKeyFingerprint")
        self.assertEqual(fp.property("text"), devhelper.parse_key(ED).fingerprint())
        self.assertLessEqual(fp.property("contentWidth"), fp.property("width") + 0.5, "whole, not cut")
        self.tap("left")
        time.sleep(devmode.CONFIRM_SETTLE_S)
        self.tap("a")  # Add key
        self.assertTrue(json.loads(reply.readline())["ok"])
        self.assertTrue(self.pump(lambda: (la.dev.get("enroll") or {}).get("ended") == "enrolled"))
        self.assertEqual(self.backend.views["devmode"]["status"]["detail"], devhelper.parse_key(ED).fingerprint())
        self.checked("devmode-key-added")
        with open(self.dsys.keys) as f:
            self.assertEqual(f.read(), ED + "\n")
        self.tap("a")  # Done
        self.assertTrue(self.pump(lambda: self.backend.views["devmode"].get("rows")))
        self.assertEqual([r["detail"] for r in self.backend.views["devmode"]["rows"]][:3],
                         ["On", f"{la.dev['user']}@{la.dev['host']}.local", "1"])
        self.checked("devmode-on")
        # Turn off: asked first, on Cancel.
        self.tap("right")
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.backend.views["dialog"].get("title") == "Turn off developer mode?"))
        self.assertEqual(self.backend.views["dialog"]["focus"], "no")
        self.both("devmode-turn-off-dialog")
        self.tap("left")
        self.tap("a")
        self.assertTrue(self.pump(lambda: not la.dev.get("on") and not la.dev.get("busy"), timeout=10))
        self.assertFalse(os.path.exists(self.dsys.keys))
        self.assertFalse(os.path.exists(self.dsys.paths.sudoers))
        self.tap("b")
        self.assertTrue(self.pump(lambda: la.screen == "settings"))
        self.assertEqual({s["label"]: s["detail"] for s in la.settings_view()["sections"]}["About"], "")

    def test_a_code_run_out(self):
        import couchmix_system.devmode as sysdev
        old = sysdev.CODE_S
        sysdev.CODE_S = 0.6
        self.addCleanup(setattr, sysdev, "CODE_S", old)
        la = self.ready()
        self.to_about()
        self.seven()
        self.tap("left")
        self.tap("a")
        self.assertTrue(self.pump(lambda: (la.dev.get("enroll") or {}).get("ended") == "expired", timeout=10))
        self.assertEqual(self.backend.views["devmode"]["buttons"], ["New code", "Done"])
        self.checked("devmode-expired")

    def test_set_up_by_setup_sh(self):
        la = self.ready(locked=True)
        self.to_about()
        sections = {s["label"]: s["detail"] for s in la.settings_view()["sections"]}
        self.assertEqual(sections["About"], "Developer mode on")
        self.both("settings-about-devmode-on")
        self.tap("a")
        self.assertEqual(self.backend.views["hints"], [["B", "Back"], ["A", "Developer mode"]])
        self.tap("a")  # once: it's on
        self.assertTrue(self.pump(lambda: la.screen == "devmode"))
        v = self.backend.views["devmode"]
        self.assertEqual((v["rows"][0]["detail"], v["buttons"]), ("On, set up by setup.sh", ["Add a key", "Done"]))
        self.checked("devmode-setup-sh")

    def test_a_console_without_it(self):
        self.ready(installed=False)
        self.to_about()
        self.seven()
        self.assertEqual(self.backend.views["devmode"]["line"], devmode.NOT_INSTALLED)
        self.checked("devmode-unavailable")


if __name__ == "__main__":
    unittest.main()
