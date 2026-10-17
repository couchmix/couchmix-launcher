#!/usr/bin/env python3
"""Isolated stock-Godot acceptance run on a claimed, idle Pi.

The caller must stop the normal launcher, supervisor and input services
first, then restore them afterward. This script never changes services or
installs files. It uses the existing Wayland/PipeWire session, a temporary
supervisor/library with real 64-task/1-GiB scopes, and its own input and
UHID fake-pad processes. The system's /dev/couchmix-pads publication path
is used, so another input daemon must not run concurrently.

Run as the console user with XDG_RUNTIME_DIR and WAYLAND_DISPLAY from its
session, after compiling the current shim and exporting COUCHMIX_SHIM:

  python3 spike/tests/godot_pi_check.py --who UNIQUE_CLAIM_OWNER \
      --cart /tmp/godot/probe.cmx --results /tmp/godot/results \
      --fake-python "$HOME/couchmix/venv/bin/python"

Requires python3-seccomp/evdev, bwrap, SDL2, grim, wlrctl, /dev/uinput and
/dev/uhid access; --fake-python must have hid-tools. pw-record enables the
real audio-monitor checks; otherwise audio is explicitly untested.
"""

import argparse
import array
import json
import math
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import wave
import zipfile

from test_godot_runtime import GodotRuntime
from test_library_kit import Client, SPIKE, Supervisor
from fault_server import FaultServer

sys.path.insert(0, str(Path(SPIKE) / "pi"))
sys.path.insert(0, str(Path(SPIKE) / "bench"))
import claim
from cart_sweep import die_with_parent
from task_count import Sampler, scope_of


class FakePads:
    def __init__(self, path):
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.socket.settimeout(8)
        self.socket.connect(path)
        self.file = self.socket.makefile("r")

    def call(self, command, **fields):
        self.socket.sendall((json.dumps({"cmd": command, **fields}) + "\n").encode())
        reply = json.loads(self.file.readline())
        if not reply.get("ok"):
            raise AssertionError(reply)
        return reply

    def close(self):
        self.file.close()
        self.socket.close()


class PiCheck(GodotRuntime):
    def start_process(self, name, command):
        with (self.root / f"{name}.log").open("wb") as log:
            process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                                       preexec_fn=die_with_parent)
        self.processes.append(process)
        return process

    def prepare(self, args):
        self.processes = []
        self.client = None
        self.pads = self.input = self.sampler = self.server = self.sup = None
        self.root = Path(tempfile.mkdtemp(prefix="godot-pi-", dir=args.results))
        self.metrics = {"ok": False, "results": str(self.root), "audio_monitor_tested": False,
                        "controller_axes_tested": False, "physical_radio_tested": False}
        self.pin = json.loads((Path(SPIKE) / "carts/godot/pin.json").read_text())
        with zipfile.ZipFile(args.cart) as bundle:
            self.cart_manifest = json.loads(bundle.read("manifest.json"))
        self.server = FaultServer().start()
        self.server.put("/probe.cmx", Path(args.cart).read_bytes())
        self.sup = Supervisor(str(self.root), scope=True, extra=(
            "--focus", "wlrctl", "--video-driver", "wayland", "--tasks-max", "64", "--memory-max", "1G",
            "--launch-deadline", "30", "--quit-grace", "5"))
        self.client = self.sup.start()
        self.log_path = self.frames_path = None
        added = self.client.call("add", url=self.server.url("/probe.cmx"))
        self.assertTrue(added.get("ok"), added)
        self.gid = added["id"]
        installed = self.client.wait(lambda event: event.get("event") == "download"
                                     and event.get("id") == self.gid
                                     and event.get("state") in ("installed", "failed"), timeout=60)
        self.assertIsNotNone(installed, self.diagnostics())
        self.assertEqual(installed["state"], "installed", installed)
        input_socket = str(self.root / "input.sock")
        fake_socket = str(self.root / "fakepads.sock")
        self.start_process("input", [sys.executable, str(Path(SPIKE) / "input/couchmix_input.py"),
                                     "--listen", input_socket, "--socket", self.sup.sock,
                                     "--results", str(self.root / "input-results")])
        self.until(lambda: Path(input_socket).exists(), description="isolated input socket")
        self.input = Client(input_socket)
        self.until(lambda: self.input.call("status").get("supervisor"), description="input connection")
        self.start_process("fakepads", [args.fake_python, str(Path(SPIKE) / "bench/fake_pads.py"),
                                        "serve", "--socket", fake_socket])
        self.until(lambda: Path(fake_socket).exists(), description="isolated UHID socket")
        self.pads = FakePads(fake_socket)
        self.primary = f"aa:bb:ce:{os.getpid() >> 8 & 255:02x}:{os.getpid() & 255:02x}:01"
        self.secondary = self.primary[:-2] + "02"
        self.pads.call("add", id="godot1", kind="ds4", mac=self.primary)
        self.until(lambda: any(pad["key"] == self.primary for pad in self.input.call("pads")["pads"]),
                   timeout=10, description="first controller discovery")
        self.assertTrue(self.input.call("set_slots", slots={"0": self.primary})["ok"])

    def record_rms(self, name):
        if not shutil.which("pw-record"):
            return None
        path = self.root / f"{name}.wav"
        process = self.start_process("audio-" + name, ["pw-record", "-P", "{ stream.capture.sink=true }",
                                                       "--rate", "48000", "--channels", "2", "--format", "s16",
                                                       str(path)])
        time.sleep(1.0)
        process.terminate()
        process.wait(timeout=5)
        with wave.open(str(path), "rb") as audio:
            self.assertEqual((audio.getsampwidth(), audio.getnchannels()), (2, 2))
            samples = array.array("h", audio.readframes(audio.getnframes()))
        self.assertGreater(len(samples), 24000, "the PipeWire monitor returned too few samples")
        # Discard recorder startup; the final half-second describes this phase.
        samples = samples[-48000:]
        return math.sqrt(sum(value * value for value in samples) / len(samples)) / 32768

    def motors(self, since, playing):
        return [row for row in self.pads.call("rumble", id="godot1")["rumble"]
                if row[0] >= since and bool(row[1] or row[2]) == playing]

    def run_acceptance(self):
        mark, ready = self.launch()
        self.sampler = Sampler(0.005)
        self.sampler.start()
        pid = self.sup.pidfile()["game"]
        self.sampler.follow(pid, "play")
        cg = Path(self.until(lambda: scope_of(pid), description="real game cgroup"))
        self.assertEqual((cg / "pids.max").read_text().strip(), "64")
        self.assertEqual((cg / "memory.max").read_text().strip(), str(1 << 30))
        self.assertEqual((cg / "memory.swap.max").read_text().strip(), "0")
        self.until(lambda: any(record["connected"] and record["device"] == 0
                               for record in self.records("pad_connection")), description="Godot's first pad")
        self.until(lambda: self.records("frame"), description="scene frame telemetry")
        before_picture = self.screenshot("playing")
        self.until(lambda: self.screenshot("playing-later") != before_picture, description="animated graphics")
        playing_rms = self.record_rms("playing")
        if playing_rms is not None:
            self.assertGreater(playing_rms, 0.001, "the HDMI monitor is silent while Godot plays")
        before_time = self.records("frame")[-1]
        button_mark = len(self.records("pad_button"))
        down = self.pads.call("hold", id="godot1", button="south", down=True)["t"]
        self.until(lambda: any(record["device"] == 0 and record["button"] == 0 and record["pressed"]
                               for record in self.records("pad_button")[button_mark:]), description="A button")
        loud = self.until(lambda: self.motors(down, True), description="actual force-feedback motor output")[0]
        suspended_count = len(self.kind("runner_suspended"))
        home_pad_mark = len(self.records("pad_button"))
        home = self.pads.call("press", id="godot1", button="home", hold_ms=80)["t"]
        suspended = self.until(lambda: self.kind("runner_suspended")[suspended_count:], description="controller Home")[-1]
        silent = self.until(lambda: self.motors(home, False), description="rumble stopping on Home")[0]
        self.assertLess(silent[0] - home, 0.25, "Home did not stop rumble promptly")
        self.assertLess(silent[0] - loud[0], 0.35, "the effect expired naturally instead of stopping on Home")
        self.sampler.follow(pid, "paused")
        self.until(lambda: self.frames() and self.frames()[-1][0] >= suspended["frame"], description="paused frame log")
        time.sleep(0.4)
        still = self.frames()
        record_count = len(self.records("frame"))
        paused_rms = self.record_rms("paused")
        if paused_rms is not None:
            self.assertLess(paused_rms, max(0.00001, playing_rms * 0.01), "audio continues under Home")
        time.sleep(2.5)
        self.assertEqual(self.client.call("status")["state"], "paused", self.diagnostics())
        self.assertEqual(self.frames(), still)
        self.assertEqual(len(self.records("frame")), record_count)
        # A stays physically held. Its clone must release it and must not
        # replay a new press when the game regains the controllers.
        pad_mark = len(self.records("pad_button"))
        self.resume()
        self.sampler.follow(pid, "resumed")
        after = self.until(lambda: self.records("frame")[record_count:], description="resumed frame telemetry")[-1]
        self.assertLess(after["interval_ms"], 2000)
        self.assertLess(after["max_delta"], 0.5)
        resumed_buttons = self.records("pad_button")[pad_mark:]
        self.assertFalse(any(record["device"] == 0 and record["button"] == 0 and record["pressed"]
                             for record in resumed_buttons), "held A was replayed on resume")
        self.assertTrue(any(record["device"] == 0 and record["button"] == 0 and not record["pressed"]
                            for record in self.records("pad_button")[home_pad_mark:]),
                        "held A never became neutral")
        self.assertFalse(any(record["button"] == 5 for record in self.records("pad_button")),
                         "the controller's Home reached the game")
        self.pads.call("hold", id="godot1", button="south", down=False)
        resumed_rms = self.record_rms("resumed")
        if resumed_rms is not None:
            self.assertGreater(resumed_rms, playing_rms * 0.25)
        elapsed = (after["time_ms"] - before_time["time_ms"]) / 1000
        audio_advance = (after["playback_position"] - before_time["playback_position"]) % 30
        self.assertLess(abs((audio_advance - elapsed + 15) % 30 - 15), 0.25,
                        "audio time advanced under Home")
        # A new pad must appear through the jail's inotify path, not udev.
        connections = len(self.records("pad_connection"))
        self.pads.call("add", id="godot2", kind="ds5", mac=self.secondary)
        joined = self.until(lambda: [record for record in self.records("pad_connection")[connections:]
                                    if record["connected"]], timeout=10, description="midgame pad hotplug")[-1]
        button_mark = len(self.records("pad_button"))
        self.pads.call("press", id="godot2", button="east", hold_ms=120)
        self.until(lambda: any(record["device"] == joined["device"] and record["button"] == 1 and record["pressed"]
                               for record in self.records("pad_button")[button_mark:]), description="hotplugged pad B")
        self.metrics.update(scope_limits_tested=True, tasks_peak=int((cg / "pids.peak").read_text()),
                            memory_peak=int((cg / "memory.peak").read_text()),
                            pids_events=(cg / "pids.events").read_text(),
                            memory_events=(cg / "memory.events").read_text(),
                            rumble_start_ms=round((loud[0] - down) * 1000, 2),
                            rumble_home_stop_ms=round((silent[0] - home) * 1000, 2),
                            pad_hotplug_device=joined["device"], playing_rms=playing_rms,
                            paused_rms=paused_rms, resumed_rms=resumed_rms,
                            audio_monitor_tested=playing_rms is not None)
        self.assertEqual(dict(line.split() for line in self.metrics["pids_events"].splitlines()).get("max"), "0")
        self.quit(mark)
        persisted = self.save(ready)
        self.assertEqual((persisted["launches"], persisted["quits"]), (1, 1))
        self.sampler.follow(None, "finished")
        second_mark, second_ready = self.launch()
        self.assertEqual((second_ready["launches"], second_ready["quits"]), (2, 1))
        self.suspend()
        self.quit(second_mark)
        self.assertEqual(self.save(second_ready)["quits"], 2)
        self.metrics.update(ok=True, phases=self.sampler.stats)

    def finish(self):
        errors = []

        def clean(name, action):
            try:
                action()
            except Exception as error:
                errors.append(f"{name}: {type(error).__name__}: {error}")

        if self.sampler:
            self.sampler.stop = True
            clean("sampler", lambda: self.sampler.join(timeout=2))
        if self.sup and self.client:
            try:
                if self.client.call("status").get("state") != "idle":
                    mark = self.client.mark()
                    self.client.call("quit")
                    self.client.wait_event("state", mark, 7, state="idle")
            except (OSError, TimeoutError):
                pass
        if self.input:
            clean("input connection", self.input.close)
        if self.pads:
            clean("fake-pad connection", self.pads.close)
        for process in reversed(self.processes):
            if process.poll() is None:
                try:
                    process.terminate()
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    clean(f"child {process.pid} kill", process.kill)
                    clean(f"child {process.pid} reap", lambda: process.wait(timeout=3))
                except OSError as error:
                    errors.append(f"child {process.pid}: {error}")
        if self.sup:
            clean("supervisor and game", self.sup.cleanup)
        if self.server:
            clean("fixture server", self.server.stop)
        if errors:
            self.metrics.update(ok=False, cleanup_errors=errors)
        (self.root / "summary.json").write_text(json.dumps(self.metrics, indent=2) + "\n")
        print(json.dumps(self.metrics, indent=2), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cart", required=True)
    parser.add_argument("--results", required=True)
    parser.add_argument("--fake-python", default=os.path.expanduser("~/couchmix/venv/bin/python"))
    claim.add_args(parser)
    args = parser.parse_args()
    current = claim.holder()
    if not current or not args.who or current.get("who") != args.who:
        parser.error("hold your own Pi claim and pass its exact --who before running this check")
    active = subprocess.run(["systemctl", "--user", "is-active", "couchmix-supervisor.service",
                             "couchmix-input.service", "couchmix-launcher.service"],
                            capture_output=True, text=True, timeout=5)
    if "active" in active.stdout.splitlines():
        parser.error("the caller must stop the normal supervisor, input and launcher services first")
    scopes = subprocess.check_output(["systemctl", "--user", "list-units", "--plain", "--no-legend",
                                      "couchmix-game-*.scope"], text=True, timeout=5)
    if scopes.strip():
        parser.error("game scopes still exist; this check must not reap another game")
    for executable in ("grim", "wlrctl", "bwrap", args.fake_python):
        if not shutil.which(executable):
            parser.error(f"required executable is unavailable: {executable}")
    if not os.environ.get("WAYLAND_DISPLAY") or not os.environ.get("XDG_RUNTIME_DIR"):
        parser.error("run with the console user's Wayland and XDG runtime environment")
    if not os.environ.get("COUCHMIX_SHIM") or not Path(os.environ["COUCHMIX_SHIM"]).is_file():
        parser.error("COUCHMIX_SHIM must name the freshly built shim from this checkout")
    Path(args.results).mkdir(parents=True, exist_ok=True)

    def terminated(*_):
        raise SystemExit(128 + signal.SIGTERM)

    signal.signal(signal.SIGTERM, terminated)
    check = PiCheck(methodName="runTest")
    try:
        check.prepare(args)
        check.run_acceptance()
    except BaseException as error:
        if hasattr(check, "metrics"):
            check.metrics["error"] = f"{type(error).__name__}: {error}"
            if check.sup:
                check.metrics["diagnostics"] = check.diagnostics()
        raise
    finally:
        if hasattr(check, "root"):
            check.finish()
    return 0 if check.metrics["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
