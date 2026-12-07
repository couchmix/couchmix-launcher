#!/usr/bin/env python3
"""settings.json (loading what's there, writing it atomically) and the
About facts. Standard library only."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from couchmix_system import info  # noqa: E402
from couchmix_system.settings import DEFAULTS, Settings, load  # noqa: E402


class SettingsFile(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="couchmix-settings-")
        self.path = os.path.join(self.dir, "couchmix", "settings.json")

    def write(self, text):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w") as f:
            f.write(text)

    def test_missing_or_broken_is_the_defaults(self):
        self.assertEqual(load(self.path), DEFAULTS)
        for text in ("", "{", "[]", '"x"', '{"sound": 5, "display": []}'):
            self.write(text)
            self.assertEqual(load(self.path), DEFAULTS, text)

    def test_what_makes_sense_is_kept(self):
        self.write(json.dumps({"sound": {"volume": 42, "muted": "yes"},
                               "display": {"overrides": {"TV": "1280x720@60000", "Bad": 5}}, "extra": 1}))
        self.assertEqual(load(self.path), {"display": {"overrides": {"TV": "1280x720@60000"},
                                                       "screen_off_s": 900},
                                           "sound": {"volume": 40, "muted": False}})
        self.write(json.dumps({"sound": {"volume": 300, "muted": True}}))
        self.assertEqual(load(self.path)["sound"], {"volume": 80, "muted": True})

    def test_the_screen_off_timer(self):
        def screen(display):
            self.write(json.dumps({"display": display}))
            d = load(self.path)["display"]
            return d["screen_off_s"]
        self.assertEqual(screen({}), 900)
        self.assertEqual(screen({"screen_off_s": 3600}), 3600)
        self.assertEqual(screen({"screen_off_s": 0}), 0, "never")
        for bad in (5, 86401, -1, 900.0, True, "900", None):
            self.assertEqual(screen({"screen_off_s": bad}), 900, bad)

    def test_saved_and_read_back(self):
        s = Settings(self.path, lambda *a, **k: None)
        s.data["sound"]["volume"] = 35
        s.save()
        s.data["sound"]["muted"] = True
        s.data["display"]["screen_off_s"] = 60
        s.save()
        self.assertTrue(s.flush())
        self.assertEqual(load(self.path)["sound"], {"volume": 35, "muted": True})
        self.assertEqual(load(self.path)["display"], {"overrides": {}, "screen_off_s": 60})
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ["settings.json"], "no temporary file left")

    def test_a_write_that_fails_is_logged(self):
        logged = []
        os.makedirs(self.path)  # a directory where the file goes
        s = Settings(self.path, lambda kind, **f: logged.append(kind))
        s.save()
        self.assertTrue(s.flush())
        self.assertEqual(logged, ["settings_unreadable", "settings_error"])
        self.assertFalse(os.path.exists(self.path + ".tmp"), "no half-written copy left")

    def test_a_full_disk_keeps_the_old_file(self):
        self.write('{"sound": {"volume": 35, "muted": false}}')
        logged = []
        s = Settings(self.path, lambda kind, **f: logged.append(kind))
        real = os.fsync

        def full(fd):
            raise OSError(28, "No space left on device")
        os.fsync = full
        try:
            s.data["sound"]["volume"] = 50
            s.save()
            self.assertTrue(s.flush())
        finally:
            os.fsync = real
        self.assertEqual(logged, ["settings_error"])
        self.assertEqual(load(self.path)["sound"]["volume"], 35)
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ["settings.json"])

    def test_a_broken_file_is_logged_and_replaced(self):
        self.write('{"sound": {"volu')
        logged = []
        s = Settings(self.path, lambda kind, **f: logged.append(kind))
        self.assertEqual(s.data, DEFAULTS)
        self.assertEqual(logged, ["settings_unreadable"])
        s.save()
        self.assertTrue(s.flush())
        self.assertEqual(load(self.path), DEFAULTS)


def runner(replies):
    def run(args, **kw):
        out = replies.get(tuple(args))
        if out is None:
            raise FileNotFoundError(args[0])
        return subprocess.CompletedProcess(args, out[0], out[1], "")
    return run


class About(unittest.TestCase):
    def test_hud_sensor_units_and_missing_readings(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.assertEqual(info.telemetry(d), dict(temperature_c=None, gpu_busy_percent=None, power_w=None))
            connector = root / "class/drm/card0-HDMI-A-1/device"
            connector.mkdir(parents=True)
            (connector / "gpu_busy_percent").write_text("99")
            hw = root / "class/drm/card10/device/hwmon/hwmon3"
            hw.mkdir(parents=True)
            (hw / "name").write_text("amdgpu\n")
            (hw / "power1_input").write_text("9400000\n")
            cpu = root / "class/hwmon/hwmon2"
            cpu.mkdir(parents=True)
            (cpu / "name").write_text("k10temp\n")
            (cpu / "temp1_input").write_text("50500\n")
            busy = hw.parents[1] / "gpu_busy_percent"
            busy.write_text("broken")
            self.assertEqual(info.telemetry(d), dict(temperature_c=50.5, gpu_busy_percent=None, power_w=9.4))
            (hw / "power1_average").write_text("10300000\n")
            busy.write_text("47\n")
            self.assertEqual(info.telemetry(d), dict(temperature_c=50.5, gpu_busy_percent=47, power_w=10.3))
            (cpu / "name").write_text("coretemp\n")
            (cpu / "temp2_label").write_text("Package id 0\n")
            (cpu / "temp2_input").write_text("54000\n")
            self.assertEqual(info.telemetry(d)["temperature_c"], 54)

    def test_revisions(self):
        d = tempfile.mkdtemp(prefix="couchmix-rev-")
        with open(os.path.join(d, "REVISION"), "w") as f:
            f.write("11c2ae0f00ba-dirty\n")
        self.assertEqual(info.revision(d, runner({})), "11c2ae0f00ba-dirty")
        e = tempfile.mkdtemp(prefix="couchmix-rev-")
        run = runner({("git", "-C", e, "describe", "--always", "--dirty", "--abbrev=12"): (0, "8d7ccbd0a1b2\n")})
        self.assertEqual(info.revision(e, run), "8d7ccbd0a1b2")
        self.assertIsNone(info.revision(e, runner({})))

    def test_versions(self):
        d = tempfile.mkdtemp(prefix="couchmix-ver-")
        stamp = os.path.join(d, "REVISION")
        with open(stamp, "w") as f:
            f.write("440d811b6b0a\n")
        with open(os.path.join(d, "sys_vendor"), "w") as f:
            f.write("wo-we\n")
        with open(os.path.join(d, "product_name"), "w") as f:
            f.write("H7\n")
        run = runner({("labwc", "--version"): (0, "labwc 0.8.4\n")})
        v = info.versions({"console": d}, run, model_path=d)
        self.assertEqual((v["runner"], v["console"], v["model"]), ("440d811b6b0a", "440d811b6b0a", "wo-we H7"))
        self.assertEqual(v["labwc"], "0.8.4")
        self.assertTrue(v["kernel"])
        self.assertIsNone(info.versions({"console": None}, run, model_path=d)["runner"])

    def test_os_release(self):
        d = tempfile.mkdtemp(prefix="couchmix-os-")
        p = os.path.join(d, "os-release")
        with open(p, "w") as f:
            f.write('NAME="Debian GNU/Linux"\nPRETTY_NAME="Debian GNU/Linux 13 (trixie)"\n')
        self.assertEqual(info.os_name(p), "Debian GNU/Linux 13 (trixie)")
        self.assertIsNone(info.os_name(os.path.join(d, "none")))

    def test_console_id(self):
        d = tempfile.mkdtemp(prefix="couchmix-id-")
        p = os.path.join(d, "machine-id")
        with open(p, "w") as f:
            f.write("0123456789abcdef0123456789abcdef\n")
        self.assertEqual(info.console_id(p), "21a43c32dcb2")
        for text in ("", "\n", "uninitialized\n"):
            with open(p, "w") as f:
                f.write(text)
            self.assertIsNone(info.console_id(p), text)
        self.assertIsNone(info.console_id(os.path.join(d, "missing")))

    def test_uptime_and_temperature(self):
        d = tempfile.mkdtemp(prefix="couchmix-facts-")
        up, temp = os.path.join(d, "uptime"), os.path.join(d, "temp")
        with open(up, "w") as f:
            f.write("8123.45 31000.00\n")
        with open(temp, "w") as f:
            f.write("57350\n")
        self.assertEqual((info.uptime_s(up), info.temperature_c(temp)), (8123.45, 57.4))
        self.assertEqual((info.uptime_s(temp + "x"), info.temperature_c(up)), (None, None))

    def test_cpu_sensor_selection_and_unreadable_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def sensor(directory, **fields):
                path = root / directory
                path.mkdir(parents=True)
                for field, value in fields.items():
                    (path / field).write_text(value)
                return path

            thermal = sensor("thermal/thermal_zone0", type="acpitz", temp="45000")
            package = sensor("thermal/thermal_zone4", type="x86_pkg_temp", temp="52500")
            intel = sensor("hwmon/hwmon0", name="coretemp", temp1_input="44000",
                           temp2_label="Package id 0", temp2_input="54000")
            zen = sensor("hwmon/hwmon1", name="zenpower", temp1_input="53000")
            amd = sensor("hwmon/hwmon3", name="k10temp", temp1_input="56000")
            self.assertEqual(info.temperature_c(sys_class=root), 56)
            (amd / "temp1_input").write_text("invalid")
            self.assertEqual(info.temperature_c(sys_class=root), 53)
            (zen / "temp1_input").unlink()
            self.assertEqual(info.temperature_c(sys_class=root), 54)
            (intel / "temp2_input").unlink()
            self.assertEqual(info.temperature_c(sys_class=root), 44)
            (intel / "temp1_input").unlink()
            self.assertEqual(info.temperature_c(sys_class=root), 52.5)
            (package / "temp").unlink()
            self.assertEqual(info.temperature_c(sys_class=root), 45)
            (thermal / "temp").unlink()
            self.assertIsNone(info.temperature_c(sys_class=root))


if __name__ == "__main__":
    unittest.main()
