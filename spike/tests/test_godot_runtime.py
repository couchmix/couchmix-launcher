"""Stock Godot in the real native jail, with Wayland and PulseAudio.

Run with sim/run-godot-checks.sh after carts/godot/build.py. The dedicated
container has its own compositor and PulseAudio null sink; it shares no
host input devices and does not touch a running console. No fake runner,
engine rebuild, or Couchmix extension is involved.

COUCHMIX_TEST_GODOT_CART names the exported probe.cmx. Without it this
optional native suite skips; when it is supplied, missing dependencies
and failed checks are errors. COUCHMIX_GODOT_RESULTS retains diagnostics.
Controller routing and real per-game cgroup limits need the separate Pi
or systemd checks; this no-device, no-scope suite does not claim those.
"""

import array
import json
import math
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import time
import unittest
import zipfile

from test_library_kit import SPIKE, Supervisor, jail_works
from fault_server import FaultServer
from runner import manifest


PREFIX = "GODOT_PROBE "
HEARTBEAT_DEADLINE = 2.0
PULSE_SOURCE = "couchmix_godot.monitor"


class Recording:
    """Monitor samples, independent of whether the game says it is playing."""

    def __init__(self, directory):
        self.path = Path(directory) / "audio.f32"
        self.log = open(Path(directory) / "parec.log", "wb")
        output = open(self.path, "wb")
        self.proc = subprocess.Popen(
            ["parec", "--raw", "--format=float32le", "--rate=48000", "--channels=2",
             "--latency-msec=20", f"--device={PULSE_SOURCE}"],
            stdout=output, stderr=self.log)
        output.close()

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=3)
        self.log.close()

    def rms(self, seconds=0.5):
        start = self.path.stat().st_size
        time.sleep(seconds)
        if self.proc.poll() is not None:
            raise AssertionError(f"parec exited {self.proc.returncode}: {self.path.with_name('parec.log').read_text()}")
        with self.path.open("rb") as samples:
            samples.seek(start - start % 4)
            data = samples.read()
        values = array.array("f")
        values.frombytes(data[:len(data) - len(data) % 4])
        if len(values) < 48000 * 2 * seconds / 2:
            raise AssertionError(f"monitor supplied only {len(values)} samples in {seconds}s")
        return math.sqrt(sum(value * value for value in values) / len(values))


class GodotRuntime(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cart = os.environ.get("COUCHMIX_TEST_GODOT_CART")
        if not cart:
            raise unittest.SkipTest("set COUCHMIX_TEST_GODOT_CART, or use sim/run-godot-checks.sh")
        if platform.system() != "Linux" or platform.machine() not in ("aarch64", "arm64"):
            raise RuntimeError("the stock fixture requires native Linux ARM64")
        if not jail_works():
            raise RuntimeError("the native jail is unavailable; use sim/run-godot-checks.sh")
        for program in ("grim", "wlrctl", "parec", "pactl"):
            if not shutil.which(program):
                raise RuntimeError(f"missing {program}; use the Godot sim image")
        if not os.environ.get("WAYLAND_DISPLAY"):
            raise RuntimeError("a Wayland compositor is required")
        sources = subprocess.check_output(["pactl", "list", "short", "sources"], text=True, timeout=5)
        if PULSE_SOURCE not in sources:
            raise RuntimeError(f"the dedicated {PULSE_SOURCE} monitor is missing")
        cls.cart = Path(cart)
        cls.pin = json.loads((Path(SPIKE) / "carts/godot/pin.json").read_text())
        with zipfile.ZipFile(cls.cart) as bundle:
            cls.cart_manifest = json.loads(bundle.read("manifest.json"))
            program = cls.cart_manifest["exec"][0]
            with bundle.open(program) as binary:
                def read(offset, count):
                    binary.seek(offset)
                    return binary.read(count)
                cls.elf = manifest.elf_info(read, bundle.getinfo(program).file_size)
        cls.server = FaultServer().start()
        cls.addClassCleanup(cls.server.stop)
        cls.server.put("/probe.cmx", cls.cart.read_bytes())

    def setUp(self):
        results = os.environ.get("COUCHMIX_GODOT_RESULTS")
        if results:
            Path(results).mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(prefix=self._testMethodName + "-", dir=results))
        self.sup = Supervisor(str(self.root), extra=(
            "--focus", "wlrctl", "--video-driver", "wayland", "--warmup", "0",
            "--heartbeat-deadline", str(HEARTBEAT_DEADLINE), "--launch-deadline", "30",
            "--quit-grace", "5", "--tasks-max", "64", "--memory-max", "1G"))
        self.addCleanup(self.cleanup)
        self.client = self.sup.start()
        mark = self.client.mark()
        added = self.client.call("add", url=self.server.url("/probe.cmx"))
        self.assertTrue(added["ok"], added)
        self.gid = added["id"]
        downloaded = self.client.wait(
            lambda event: event.get("event") == "download" and event.get("id") == self.gid
            and event.get("state") in ("installed", "failed", "cancelled", "interrupted"),
            mark, 60)
        self.assertIsNotNone(downloaded, self.diagnostics())
        self.assertEqual(downloaded["state"], "installed", downloaded)
        self.log_path = None
        self.frames_path = None

    def cleanup(self):
        self.sup.cleanup()
        if not os.environ.get("COUCHMIX_GODOT_RESULTS"):
            shutil.rmtree(self.root, ignore_errors=True)
        else:
            # Retain logs, sound, pictures, metrics and saves, not repeated
            # copies of the stock engine and Mesa's disposable cache.
            for name in ("library", "downloads", "carts", "dev-trees", "caches"):
                shutil.rmtree(self.root / name, ignore_errors=True)

    def diagnostics(self):
        log = getattr(self, "log_path", None)
        tail = log.read_text(errors="replace")[-6000:] if log and log.exists() else ""
        return self.sup.output() + "\n" + tail + f"\nArtifacts: {self.root}"

    def until(self, predicate, timeout=5, description="condition"):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(0.05)
        self.fail(f"Timed out waiting for {description}.\n{self.diagnostics()}")

    def records(self, event=None):
        if not self.log_path or not self.log_path.exists():
            return []
        result = []
        for line in self.log_path.read_text(errors="replace").splitlines():
            if not line.startswith(PREFIX):
                continue
            try:
                record = json.loads(line[len(PREFIX):])
            except ValueError:
                continue  # the logger may be halfway through its latest line
            if event is None or record.get("event") == event:
                result.append(record)
        return result

    def kind(self, kind):
        return [event for event in self.sup.events() if event.get("kind") == kind]

    def frames(self):
        if not self.frames_path or not self.frames_path.exists():
            return []
        result = []
        for line in self.frames_path.read_text().splitlines():
            fields = line.split()
            if len(fields) == 2:
                result.append((int(fields[0]), int(fields[1])))
        return result

    def launch(self, mode="normal", after=3):
        mark = self.client.mark()
        launch_count = len(self.kind("launch"))
        self.log_path = self.frames_path = None
        user_args = [f"--probe-mode={mode}", f"--probe-after={after}"]
        if "--" not in self.cart_manifest["exec"]:
            user_args.insert(0, "--")
        reply = self.client.call("launch", game=self.gid, args=user_args)
        self.assertTrue(reply.get("ok"), reply)
        launch = self.until(lambda: self.kind("launch")[launch_count:], description="launch log")[-1]
        self.log_path = Path(launch["log"])
        self.frames_path = Path(launch["frames"])
        running = self.client.wait_event("state", mark, 30, state="running")
        self.assertIsNotNone(running, self.diagnostics())
        ready = self.until(lambda: self.records("ready"), description="Godot ready log")[-1]
        self.assertTrue(ready["version"].startswith(self.pin["version"]), ready)
        self.assertEqual(ready["display"].lower(), "wayland", ready)
        self.assertTrue(ready["render_driver"].startswith("opengl3"), ready)
        self.assertEqual(ready["audio_driver"], "PulseAudio", ready)
        self.assertTrue(ready["save_path"].startswith("/save/"), ready)
        self.assertEqual(self.records("error"), [], self.diagnostics())
        self.until(lambda: (self.sup.pidfile() or {}).get("game"), description="game pid")
        pid = self.sup.pidfile()["game"]
        maps = Path(f"/proc/{pid}/maps").read_text()
        self.assertNotIn("libSDL2", maps, "the fixture must use its bundled SDL")
        self.assertNotIn("libSDL3", maps, "the fixture must use its bundled SDL")
        status = Path(f"/proc/{pid}/status").read_text()
        (self.root / f"process-{ready['launches']}.status").write_text(status)
        windows = subprocess.check_output(["wlrctl", "toplevel", "list"], text=True, timeout=5)
        self.assertIn("couchmix-game:", windows)
        self.until(self.frames, description="recorded presentation frames")
        return mark, ready

    def screenshot(self, name):
        path = self.root / f"{name}.ppm"
        capture = subprocess.run(["grim", "-t", "ppm", str(path)], capture_output=True, timeout=5)
        self.assertEqual(capture.returncode, 0, capture.stderr.decode(errors="replace"))
        # The sample helper ignores PPM headers/comments and returns RGB
        # planes at a regular grid. No image-analysis package is needed.
        import sys
        if str(Path(SPIKE) / "bench") not in sys.path:
            sys.path.insert(0, str(Path(SPIKE) / "bench"))
        from cart_sweep import sample_ppm
        return sample_ppm(path.read_bytes())

    def suspend(self):
        count = len(self.kind("runner_suspended"))
        self.assertTrue(self.client.call("home")["ok"])
        suspended = self.until(lambda: self.kind("runner_suspended")[count:], description="shim suspension")[-1]
        self.assertEqual(self.client.call("status")["state"], "paused")
        return suspended

    def resume(self):
        count = len(self.kind("runner_resumed"))
        self.assertTrue(self.client.call("resume")["ok"])
        return self.until(lambda: self.kind("runner_resumed")[count:], description="shim resume")[-1]

    def quit(self, launch_mark):
        pids = self.sup.pidfile()
        self.assertTrue(self.client.call("quit")["ok"])
        ended = self.client.wait_event("terminated", launch_mark, 10)
        self.assertIsNotNone(ended, self.diagnostics())
        self.assertEqual(ended["reason"], "quit", ended)
        self.assertIsNotNone(self.client.wait_event("state", launch_mark, 5, state="idle"))
        self.until(lambda: self.records("close"), description="Godot window-close callback")
        saved = self.until(lambda: [record for record in self.records("saved") if record["reason"] == "close"],
                           description="clean-close save")[-1]
        killed = [event for event in self.kind("kill") if event.get("sig") == "SIGKILL"]
        self.assertEqual(killed, [], "quit timed out and the supervisor had to kill the engine")
        if pids:
            self.until(lambda: not any(Path(f"/proc/{pid}").exists() for key, pid in pids.items()
                                       if key in ("game", "jail", "bwrap") and pid),
                       description="all game processes to exit")
        return saved

    def save(self, ready):
        relative = Path(ready["save_path"]).relative_to("/save")
        return json.loads((Path(self.sup.save_path(self.gid)) / relative).read_text())

    def test_stock_graphics_audio_pause_resume_and_clean_saves(self):
        direct = {"libSDL2-2.0.so.0", "libSDL3.so.0", "libEGL.so.1", "libvulkan.so.1"}
        self.assertFalse(direct.intersection(self.elf["needed"]), self.elf)
        recording = Recording(self.root)
        self.addCleanup(recording.close)
        mark, ready = self.launch()
        self.assertEqual((ready["launches"], ready["quits"]), (1, 0))
        self.until(lambda: len(self.records("frame")) >= 2, description="frame telemetry")
        first = self.screenshot("playing")
        first_frame = self.frames()[-1][0]
        self.until(lambda: self.frames()[-1][0] > first_frame and self.screenshot("playing-later") != first,
                   description="a new frame with a changed game picture")
        playing_rms = recording.rms()
        self.assertGreater(playing_rms, 0.001, "Godot reports playing but the monitor is silent")
        before = self.records("frame")[-1]
        suspended = self.suspend()
        self.until(lambda: self.frames() and self.frames()[-1][0] >= suspended["frame"],
                   description="the presentation log to reach the suspended frame")
        time.sleep(0.4)  # drain the fade and the audio server's queued samples
        still_frames = self.frames()
        self.assertEqual(still_frames[-1][0], suspended["frame"])
        still_records = self.records("frame")
        picture = self.screenshot("paused")
        paused_rms = recording.rms()
        self.assertLess(paused_rms, max(0.00001, playing_rms * 0.01), "audio continues under Home")
        time.sleep(HEARTBEAT_DEADLINE * 2 + 0.5)
        self.assertEqual(self.client.call("status")["state"], "paused", self.diagnostics())
        self.assertEqual(self.client.events("terminated", mark), [], self.diagnostics())
        self.assertEqual(self.frames(), still_frames, "presentations continue while suspended")
        self.assertEqual(self.records("frame"), still_records, "Godot processing continues while suspended")
        self.assertEqual(self.screenshot("paused-later"), picture, "the paused picture changed")
        resumed = self.resume()
        self.assertEqual(resumed["frame"], suspended["frame"])
        after = self.until(lambda: [record for record in self.records("frame")
                                   if record["frames"] > still_records[-1]["frames"]],
                           description="resumed game telemetry")[-1]
        self.assertLess(after["interval_ms"], 2000, "Godot's clock included the Home pause")
        self.assertLess(after["max_delta"], 0.5, "resume created a large simulation step")
        self.assertGreater(after["ticks"], before["ticks"])
        self.assertGreater(recording.rms(), playing_rms * 0.25, "audio did not resume")
        # The probe reports a looping playback position. Compare its
        # phase with game time; long probe loops make an advancing mixer
        # during Home directly visible instead of hiding whole seconds.
        audio = self.records("audio")[-1]
        period = audio["samples"] / audio["sample_rate"]
        self.assertGreaterEqual(period, 20, "the probe loop must be longer than the pause under test")
        elapsed = (after["time_ms"] - before["time_ms"]) / 1000
        expected = elapsed % period
        advanced = (after["playback_position"] - before["playback_position"]) % period
        phase_error = abs((advanced - expected + period / 2) % period - period / 2)
        self.assertLess(phase_error, 0.25, "the audio timeline advanced while game time was paused")
        saved = self.quit(mark)
        self.assertEqual((saved["launches"], saved["quits"]), (1, 1))
        persisted = self.save(ready)
        self.assertEqual((persisted["launches"], persisted["quits"]), (1, 1))
        self.assertGreater(persisted["frames"], 0)
        second_mark, second_ready = self.launch()
        loaded = self.records("loaded")[-1]
        self.assertEqual(loaded, {**persisted, "event": "loaded", "time_ms": loaded["time_ms"]})
        self.assertEqual((second_ready["launches"], second_ready["quits"]), (2, 1))
        self.suspend()
        self.quit(second_mark)
        self.assertEqual(self.save(second_ready)["quits"], 2)
        metrics = {"playing_rms": playing_rms, "paused_rms": paused_rms,
                   "resume_interval_ms": after["interval_ms"], "resume_delta": after["delta"],
                   "audio_phase_error_s": phase_error, "scope_limits_tested": False,
                   "controller_input_tested": False}
        (self.root / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n")

    def test_idle_without_presents_stays_alive_and_can_pause(self):
        mark, _ = self.launch("idle")
        self.until(lambda: self.records("mode"), timeout=8, description="idle transition")
        time.sleep(0.5)
        before = self.frames()
        time.sleep(HEARTBEAT_DEADLINE * 2 + 0.5)
        self.assertEqual(self.client.call("status")["state"], "running", self.diagnostics())
        self.assertEqual(self.client.events("terminated", mark), [], self.diagnostics())
        self.assertLessEqual(len(self.frames()) - len(before), 1, "the idle fixture kept presenting")
        self.suspend()
        time.sleep(HEARTBEAT_DEADLINE + 0.5)
        self.assertEqual(self.client.call("status")["state"], "paused", self.diagnostics())
        self.resume()
        self.quit(mark)

    def test_a_real_main_thread_hang_is_not_mistaken_for_idle(self):
        mark, _ = self.launch("hang")
        self.until(lambda: self.records("mode"), timeout=8, description="hang transition")
        ended = self.client.wait_event("terminated", mark, HEARTBEAT_DEADLINE + 8)
        self.assertIsNotNone(ended, self.diagnostics())
        self.assertEqual(ended["reason"], "hang", ended)
        self.assertIsNotNone(self.client.wait_event("state", mark, 5, state="idle"))
        self.assertEqual(self.records("close"), [], "the deliberate main-thread hang unexpectedly handled close")


if __name__ == "__main__":
    unittest.main()
