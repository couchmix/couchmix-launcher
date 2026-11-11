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

from test_library_kit import CONSOLE, Supervisor, jail_works
from fault_server import FaultServer
from runner import manifest


PREFIX = "GODOT_PROBE "
HEARTBEAT_DEADLINE = 2.0
WARMUP = 10.0
LAUNCH_DEADLINE = 30.0
PROBE_TRANSITION_AFTER = WARMUP + 3
PULSE_SOURCE = "couchmix_godot.monitor"
SOFTWARE_VULKAN_NAMES = ("lavapipe", "llvmpipe", "softpipe", "software")
BOARD_VULKAN_GPUS = {
    "pi5": ("v3d",),
    "rock5c": ("mali", "panfrost", "panvk"),
}


def detect_console_board(release="/etc/couchmix-release", dt_compatible="/proc/device-tree/compatible"):
    """Return 'pi5', 'rock5c', or None when running on an unspecified host."""
    try:
        with open(release, errors="replace") as stream:
            for line in stream:
                if line.startswith("BOARD="):
                    board = line.partition("=")[2].strip().strip("\"'")
                    if board in BOARD_VULKAN_GPUS:
                        return board
    except OSError:
        pass
    try:
        with open(dt_compatible, "rb") as stream:
            compat = stream.read(512).decode("utf-8", "replace").lower()
        if "raspberrypi,5-model-b" in compat:
            return "pi5"
        if "radxa,rock-5c" in compat or "rockchip,rk3588" in compat:
            return "rock5c"
    except OSError:
        pass
    return None


def verify_hardware_vulkan(case, ready, board=None):
    """Assert Godot's Vulkan RenderingDevice opened the board's hardware GPU."""
    adapter = (ready.get("video_adapter_name") or "").lower()
    # Godot's RenderingDevice.DEVICE_TYPE_CPU is 4. GL reports OTHER, so this
    # check deliberately applies only to Vulkan.
    case.assertIsInstance(ready.get("video_adapter_type"), int, ready)
    case.assertNotEqual(ready["video_adapter_type"], 4, f"hardware Vulkan used a CPU adapter: {ready}")
    case.assertFalse(any(name in adapter for name in SOFTWARE_VULKAN_NAMES),
                     f"hardware Vulkan used a software renderer: {ready}")
    resolved = detect_console_board() if board is None else board
    expected = BOARD_VULKAN_GPUS.get(resolved, ("v3d", "mali", "panfrost", "panvk"))
    case.assertTrue(
        any(token in adapter for token in expected),
        f"hardware qualification on {resolved or 'console'} requires {expected} Vulkan adapter: {ready}",
    )


def read_probe_profile(cart):
    """Use the exported fixture's request, not the checkout's default renderer."""
    with zipfile.ZipFile(cart) as bundle:
        cart_manifest = json.loads(bundle.read("manifest.json"))
        build = json.loads(bundle.read("gamebox-build.json"))
    arguments = cart_manifest["exec"][1:]
    if "--" in arguments:
        arguments = arguments[:arguments.index("--")]

    def option(name):
        values = [arguments[index + 1] for index, value in enumerate(arguments[:-1]) if value == name]
        if len(values) > 1:
            raise ValueError(f"the probe manifest repeats {name}: {arguments}")
        return values[0] if values else None

    method, driver = option("--rendering-method"), option("--rendering-driver")
    if (method, driver) not in (("gl_compatibility", "opengl3_es"),
                                ("gl_compatibility", "opengl3"),
                                ("mobile", "vulkan"), ("forward_plus", "vulkan")):
        raise ValueError(f"unsupported or missing probe rendering profile: {method}/{driver}")
    if build.get("graphics") != f"{method}/{driver}":
        raise ValueError(f"manifest renderer {method}/{driver} disagrees with build metadata: {build}")
    thread_model = build.get("rendering_thread_model")
    render_thread = option("--render-thread")
    if driver == "vulkan" and (
        thread_model not in (1, 2)
        or render_thread not in (None, "safe", "separate")
        or (thread_model == 1 and render_thread == "separate")
        or (thread_model == 2 and render_thread == "safe")
    ):
        raise ValueError("Vulkan qualification requires safe (model 1) or separate (model 2) thread_model")
    if driver == "vulkan" and build.get("fallback_to_opengl3") is not False:
        raise ValueError("the Vulkan fixture must disable fallback to OpenGL")
    return cart_manifest, build, {"method": method, "driver": driver, "thread_model": thread_model}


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
    require_hardware_vulkan = False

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
        cls.pin = json.loads((Path(CONSOLE) / "carts/godot/pin.json").read_text())
        cls.cart_manifest, cls.cart_build, cls.render_profile = read_probe_profile(cls.cart)
        with zipfile.ZipFile(cls.cart) as bundle:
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
        self.drawn_by_launch = {}
        self.scene_window_by_launch = {}
        self.startup_by_launch = {}
        (self.root / "fixture.json").write_text(json.dumps(self.cart_build, indent=2) + "\n")
        self.sup = Supervisor(str(self.root), extra=(
            "--focus", "wlrctl", "--video-driver", "wayland", "--warmup", str(WARMUP),
            "--heartbeat-deadline", str(HEARTBEAT_DEADLINE), "--launch-deadline", str(LAUNCH_DEADLINE),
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
        events = [event for event in self.sup.events() if event.get("kind") in ("launch", "drawn", "kill", "terminated")][-8:]
        return (self.sup.output() + "\n" + tail + "\nLaunch/resource events: "
                + json.dumps(events, default=str) + f"\nArtifacts: {self.root}")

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

    def graphics_metrics(self, ready):
        return {"requested": self.render_profile,
                "actual": {key: ready.get(key) for key in (
                    "render_method", "render_driver", "scene", "lighting", "force_vertex_shading",
                    "render_thread_model", "render_on_main_thread", "video_adapter_name",
                    "video_adapter_vendor", "video_adapter_type", "video_adapter_api_version", "window_size")},
                "drawn": self.drawn_by_launch.get(ready["launches"]),
                "scene_window_size": self.scene_window_by_launch.get(ready["launches"]),
                "startup": self.startup_by_launch.get(ready["launches"]),
                "hardware_vulkan_required": self.require_hardware_vulkan,
                "resize_recreate_tested": False}

    def qualify_graphics(self, ready, maps):
        expected = self.render_profile
        self.assertEqual(ready["render_method"], expected["method"],
                         f"Godot changed the requested rendering method: {ready}")
        self.assertEqual(ready["render_driver"], expected["driver"],
                         f"Godot fell back from the requested graphics API: {ready}")
        if "lighting" in self.cart_build:
            self.assertEqual(ready.get("lighting"), self.cart_build["lighting"],
                             f"Godot changed the requested lighting profile: {ready}")
        if "force_vertex_shading" in self.cart_build:
            self.assertIsInstance(ready.get("force_vertex_shading"), bool,
                                  f"Godot vertex-shading telemetry must be a boolean: {ready}")
            self.assertIs(ready["force_vertex_shading"], self.cart_build["force_vertex_shading"],
                          f"Godot changed the requested vertex-shading override: {ready}")
        if expected["thread_model"] is not None:
            self.assertEqual(ready.get("render_thread_model"), expected["thread_model"],
                             f"Godot changed the requested rendering thread profile: {ready}")
            expected_on_main = not (expected["driver"] == "vulkan" and expected["thread_model"] == 2)
            self.assertIs(ready.get("render_on_main_thread"), expected_on_main,
                          f"Godot rendering thread placement disagrees with thread_model: {ready}")
        if expected["driver"] == "vulkan":
            self.assertIn("libvulkan.so", maps, "the Vulkan loader was not mapped in the game")
            self.assertTrue(ready.get("video_adapter_name"), f"Vulkan adapter telemetry is missing: {ready}")
            self.assertTrue(ready.get("video_adapter_api_version"), f"Vulkan API telemetry is missing: {ready}")
            if self.require_hardware_vulkan:
                verify_hardware_vulkan(self, ready)

    def launch(self, mode="normal", after=PROBE_TRANSITION_AFTER):
        mark = self.client.mark()
        launch_count = len(self.kind("launch"))
        self.log_path = self.frames_path = None
        user_args = [f"--probe-mode={mode}", f"--probe-after={after}"]
        if "--" not in self.cart_manifest["exec"]:
            user_args.insert(0, "--")
        launch_started = time.monotonic()
        reply = self.client.call("launch", game=self.gid, args=user_args)
        self.assertTrue(reply.get("ok"), reply)
        launch = self.until(lambda: self.kind("launch")[launch_count:], description="launch log")[-1]
        self.log_path = Path(launch["log"])
        self.frames_path = Path(launch["frames"])
        outcome = self.client.wait(lambda event: event.get("event") == "terminated"
                                   or (event.get("event") == "state" and event.get("state") == "running"),
                                   mark, LAUNCH_DEADLINE)
        self.assertIsNotNone(outcome, self.diagnostics())
        self.assertEqual(outcome.get("state"), "running",
                         f"Godot failed before its first frame: {outcome}\n{self.diagnostics()}")
        ready = self.until(lambda: self.records("ready"), timeout=LAUNCH_DEADLINE,
                           description="Godot ready log after cold initialization")[-1]
        startup = {"ready_s": round(time.monotonic() - launch_started, 3),
                   "warmup_s": WARMUP, "heartbeat_deadline_s": HEARTBEAT_DEADLINE,
                   "probe_transition_after_s": after}
        # The first presentation can be Godot's splash. Cold shader
        # compilation runs before normal scene processing and must use
        # the same warmup allowance as the production supervisor.
        scene = self.until(lambda: self.records("frame"), timeout=LAUNCH_DEADLINE,
                           description="first scene telemetry after cold shader compilation")[-1]
        startup["scene_ready_s"] = round(time.monotonic() - launch_started, 3)
        self.startup_by_launch[ready["launches"]] = startup
        (self.root / f"startup-{ready['launches']}.json").write_text(json.dumps(startup, indent=2) + "\n")
        self.assertTrue(ready["version"].startswith(self.pin["version"]), ready)
        self.assertEqual(ready["display"].lower(), "wayland", ready)
        self.assertEqual(ready["audio_driver"], "PulseAudio", ready)
        self.assertTrue(ready["save_path"].startswith("/save/"), ready)
        self.assertEqual(self.records("error"), [], self.diagnostics())
        self.until(lambda: (self.sup.pidfile() or {}).get("game"), description="game pid")
        pid = self.sup.pidfile()["game"]
        maps = Path(f"/proc/{pid}/maps").read_text()
        self.assertNotIn("libSDL2", maps, "the fixture must use its bundled SDL")
        self.assertNotIn("libSDL3", maps, "the fixture must use its bundled SDL")
        self.qualify_graphics(ready, maps)
        status = Path(f"/proc/{pid}/status").read_text()
        (self.root / f"process-{ready['launches']}.status").write_text(status)
        windows = subprocess.check_output(["wlrctl", "toplevel", "list"], text=True, timeout=5)
        self.assertIn("couchmix-game:", windows)
        self.until(self.frames, description="recorded presentation frames")
        # D telemetry arrives independently of the first presentation.
        # The compositor can configure fullscreen after _ready. Compare
        # with the latest scene report, not the initial requested size.
        # The cold-start wait above already supplied a scene report, so
        # this short asynchronous wait never waits for initial shaders.
        def drawn_dimensions():
            latest = (self.records("frame") or [scene])[-1]
            expected_size = latest.get("window_size")
            self.assertTrue(isinstance(expected_size, list) and len(expected_size) == 2
                            and all(isinstance(v, int) and v > 0 for v in expected_size),
                            f"the fixture must report configured frame.window_size; rebuild it: {latest}")
            self.scene_window_by_launch[ready["launches"]] = expected_size
            drawn = self.client.call("status").get("drawn")
            if drawn == expected_size:
                return drawn
            return None
        self.drawn_by_launch[ready["launches"]] = self.until(
            drawn_dimensions, description="the shim's drawn buffer dimensions to match the configured scene window")
        (self.root / f"graphics-{ready['launches']}.json").write_text(
            json.dumps(self.graphics_metrics(ready), indent=2) + "\n")
        return mark, ready

    def screenshot(self, name):
        path = self.root / f"{name}.ppm"
        capture = subprocess.run(["grim", "-t", "ppm", str(path)], capture_output=True, timeout=5)
        self.assertEqual(capture.returncode, 0, capture.stderr.decode(errors="replace"))
        # The sample helper ignores PPM headers/comments and returns RGB
        # planes at a regular grid. No image-analysis package is needed.
        import sys
        if str(Path(CONSOLE) / "bench") not in sys.path:
            sys.path.insert(0, str(Path(CONSOLE) / "bench"))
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
                   "controller_input_tested": False, "graphics": self.graphics_metrics(ready)}
        (self.root / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n")

    def test_idle_without_presents_stays_alive_and_can_pause(self):
        mark, _ = self.launch("idle")
        self.until(lambda: self.records("mode"), timeout=WARMUP + 15, description="idle transition after warmup")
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
        self.until(lambda: self.records("mode"), timeout=WARMUP + 15, description="hang transition after warmup")
        time.sleep(HEARTBEAT_DEADLINE * 2 + 0.5)
        self.assertEqual(self.client.call("status")["state"], "running", self.diagnostics())
        self.assertEqual(self.client.events("terminated", mark), [], self.diagnostics())
        pids = self.sup.pidfile()
        fallback_count = len(self.kind("pause_fallback"))
        kill_count = len(self.kind("kill"))
        self.assertTrue(self.client.call("home")["ok"])
        self.assertEqual(self.client.call("status")["state"], "paused", self.diagnostics())
        fallback = self.until(lambda: self.kind("pause_fallback")[fallback_count:], timeout=3,
                              description="SIGSTOP pause fallback for hung game")[-1]
        self.assertEqual(fallback.get("mode"), "sigstop", fallback)
        self.assertTrue(self.client.call("quit")["ok"])
        ended = self.client.wait_event("terminated", mark, 10)
        self.assertIsNotNone(ended, self.diagnostics())
        self.assertIn(ended["reason"], ("quit", "quit_timeout"), ended)
        self.assertIsNotNone(self.client.wait_event("state", mark, 5, state="idle"))
        self.assertEqual(self.records("close"), [], "the deliberate main-thread hang unexpectedly handled close")
        killed = [event for event in self.kind("kill")[kill_count:] if event.get("sig") == "SIGKILL"]
        self.assertTrue(killed, f"hung quit did not escalate to SIGKILL after --quit-grace: {self.diagnostics()}")
        if pids:
            self.until(lambda: not any(Path(f"/proc/{pid}").exists() for key, pid in pids.items()
                                       if key in ("game", "jail", "bwrap") and pid),
                       description="all game processes to exit")


class ProbeProfile(unittest.TestCase):
    def make_cart(self, exec_args, thread_model=1, graphics="mobile/vulkan", fallback=False):
        directory = tempfile.mkdtemp(prefix="godot-profile-")
        self.addCleanup(shutil.rmtree, directory, True)
        path = Path(directory) / "probe.cmx"
        with zipfile.ZipFile(path, "w") as bundle:
            bundle.writestr("manifest.json", json.dumps({"exec": exec_args}))
            bundle.writestr("gamebox-build.json", json.dumps({
                "graphics": graphics,
                "rendering_thread_model": thread_model,
                "fallback_to_opengl3": fallback,
            }))
        return path

    def test_accepts_safe_and_separate_vulkan_thread_models(self):
        base = ["bin/godot-probe", "--rendering-method", "mobile", "--rendering-driver", "vulkan"]
        _, _, safe = read_probe_profile(self.make_cart(base, thread_model=1))
        self.assertEqual(safe, {"method": "mobile", "driver": "vulkan", "thread_model": 1})
        _, _, separate = read_probe_profile(self.make_cart(base + ["--render-thread", "separate"], thread_model=2))
        self.assertEqual(separate, {"method": "mobile", "driver": "vulkan", "thread_model": 2})

    def test_rejects_unsupported_or_mismatched_vulkan_thread_model(self):
        base = ["bin/godot-probe", "--rendering-method", "mobile", "--rendering-driver", "vulkan"]
        with self.assertRaises(ValueError):
            read_probe_profile(self.make_cart(base, thread_model=0))
        with self.assertRaises(ValueError):
            read_probe_profile(self.make_cart(base + ["--render-thread", "separate"], thread_model=1))
        with self.assertRaises(ValueError):
            read_probe_profile(self.make_cart(base + ["--render-thread", "safe"], thread_model=2))


class HardwareVulkanAdapterCheck(unittest.TestCase):
    def test_accepts_pi5_v3d_and_rock5c_mali_panvk_and_rejects_software(self):
        verify_hardware_vulkan(self, {"video_adapter_name": "V3D 7.1.10.2", "video_adapter_type": 1}, board="pi5")
        verify_hardware_vulkan(self, {"video_adapter_name": "Mali-G610 (Panfrost)", "video_adapter_type": 1},
                               board="rock5c")
        verify_hardware_vulkan(self, {"video_adapter_name": "Arm Mali-G610 MC4", "video_adapter_type": 1},
                               board="")
        for bad, board in (
            ({"video_adapter_name": "llvmpipe (LLVM 19.1.7, 128 bits)", "video_adapter_type": 4}, "rock5c"),
            ({"video_adapter_name": "lavapipe", "video_adapter_type": 1}, "pi5"),
            ({"video_adapter_name": "softpipe", "video_adapter_type": 1}, "rock5c"),
            ({"video_adapter_name": "V3D 7.1.10.2", "video_adapter_type": 1}, "rock5c"),
            ({"video_adapter_name": "Mali-G610", "video_adapter_type": 1}, "pi5"),
        ):
            with self.subTest(bad=bad, board=board), self.assertRaises(AssertionError):
                verify_hardware_vulkan(self, bad, board=board)


if __name__ == "__main__":
    unittest.main()
