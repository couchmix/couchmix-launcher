"""Unit tests for console/bench/sbc_bench.py (stdlib unittest only)."""

import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import zipfile

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
BENCH_DIR = os.path.join(REPO_ROOT, "console", "bench")
PI_DIR = os.path.join(REPO_ROOT, "console", "pi")
for _p in (BENCH_DIR, PI_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import claim  # noqa: E402
import sbc_bench  # noqa: E402

_REAL_SUP = sbc_bench.Sup


def _write(path, content, binary=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mode = "wb" if binary else "w"
    with open(path, mode) as f:
        f.write(content)


def _make_cmx(path, manifest, build_meta=None, extra_files=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        if build_meta is not None:
            zf.writestr("gamebox-build.json", json.dumps(build_meta))
        prog = manifest["exec"][0]
        zi = zipfile.ZipInfo(prog)
        zi.external_attr = (0o755 & 0xFFFF) << 16
        zf.writestr(zi, b"#!/bin/sh\nexit 0\n")
        for rel, payload in (extra_files or {}).items():
            zf.writestr(rel, payload)
    return path


class TestEngineBenchParsing(unittest.TestCase):
    def test_parse_events_and_prefixed_lines(self):
        lines = [
            "Godot Engine v4.6.stable.custom_build - https://godotengine.org",
            'ENGINE_BENCH {"event":"ready","engine":"godot","engine_version":"4.6-stable","renderer":"mobile","workload":"sprite2d","mode":"ramp","vsync":true,"entities":500,"step_seconds":2.5,"window_size":[1920,1080],"adapter_name":"Mali-G610 (Panthor)","time_ms":180}',
            'INFO:SCRIPT: ENGINE_BENCH {"event":"step","workload":"sprite2d","step":1,"entities":1500,"time_ms":2930}',
            'ENGINE_BENCH {"event":"step","workload":"sprite2d","step":0,"entities":500,"time_ms":180}',
            "ENGINE_BENCH {truncated_json",
            'ENGINE_BENCH {"not_an_event": 1}',
            'ENGINE_BENCH {"event":"step_summary","workload":"sprite2d","step":1,"entities":1500,"duration_s":2.5,"frames":150,"fps":60.0,"frame_ms_p50":16.66,"frame_ms_p95":16.9,"frame_ms_p99":17.1,"frame_ms_max":17.4,"over_16_8ms":4,"over_20ms":0,"time_ms":5680}',
            'ENGINE_BENCH {"event":"step_summary","workload":"sprite2d","step":0,"entities":500,"duration_s":2.5,"frames":150,"fps":60.0,"frame_ms_p50":16.65,"frame_ms_p95":16.8,"frame_ms_p99":17.0,"frame_ms_max":17.2,"over_16_8ms":2,"over_20ms":0,"time_ms":2930}',
            'ENGINE_BENCH {"event":"done","workload":"sprite2d","mode":"ramp","total_frames":330,"time_ms":5685}',
        ]
        parsed = sbc_bench.parse_engine_bench_events("\n".join(lines))
        self.assertEqual(parsed["parse_errors"], 2)
        self.assertEqual(parsed["ready"]["adapter_name"], "Mali-G610 (Panthor)")
        self.assertEqual([s["step"] for s in parsed["steps"]], [0, 1])
        self.assertEqual([s["entities"] for s in parsed["step_summaries"]], [500, 1500])
        self.assertEqual(parsed["done"]["total_frames"], 330)

    def test_engine_log_tail_incremental_and_truncation(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, "cart.log")
            tail = sbc_bench.EngineLogTail(log_path)
            self.assertEqual(tail.poll(), [])

            # Partial line without trailing newline must wait for flush
            _write(log_path, 'ENGINE_BENCH {"event":"ready","engine":"defold"')
            self.assertEqual(tail.poll(), [])

            with open(log_path, "a") as f:
                f.write(',"renderer":"vulkan","workload":"lit3d","mode":"fixed","vsync":true,"time_ms":95}\n')
            recs = tail.poll()
            self.assertEqual(len(recs), 1)
            self.assertEqual(recs[0]["engine"], "defold")
            self.assertIn(0, tail.host_mono_by_line)

            # Simulate supervisor log truncation followed by final line drained post-exit
            _write(log_path, "")
            self.assertEqual(tail.poll(), [])
            _write(log_path, 'ENGINE_BENCH {"event":"done","workload":"lit3d","mode":"fixed","total_frames":480,"time_ms":8095}\n')
            parsed = tail.parsed()
            self.assertEqual(parsed["ready"]["renderer"], "vulkan")
            self.assertEqual(parsed["done"]["total_frames"], 480)
            # Post-exit drain via parsed() should not stamp fake host_mono on line 1
            self.assertNotIn(1, tail.host_mono_by_line)


class TestFramesSlicingAndSoak(unittest.TestCase):
    def test_read_frames_and_slice_by_steps_independent_of_engine_fps(self):
        # Build synthetic .frames on CLOCK_MONOTONIC starting at t=1000.0s,
        # while engine time_ms starts at 0 ms (true offset = 1000.0s).
        # Step 0 (500 entities):
        #   0.00..0.25s settle at 25 FPS (40ms) -> MUST be skipped!
        #   0.25..2.25s steady at 60 FPS (16.667ms)
        # Step 1 (3000 entities):
        #   2.25..2.50s settle at 25 FPS (40ms)
        #   2.50..4.50s compositor only presents 40 FPS (25ms), even though
        #   engine's internal step_summary claims 60.0 FPS!
        frames_lines = []
        frame_idx = 0
        t = 1000.0

        def emit_interval(duration_s, dt_s, use_f_prefix=False):
            nonlocal frame_idx, t
            end_t = t + duration_s
            while t <= end_t + 1e-6:
                us = int(round(t * 1e6))
                if use_f_prefix:
                    frames_lines.append(f"F {frame_idx} {us}")
                else:
                    frames_lines.append(f"{frame_idx} {us}")
                frame_idx += 1
                t += dt_s

        emit_interval(0.25, 0.040, use_f_prefix=True)
        t = 1000.25
        emit_interval(2.00, 1.0 / 60.0)
        t = 1002.25
        emit_interval(0.25, 0.040)
        t = 1002.50
        emit_interval(2.00, 1.0 / 40.0)

        with tempfile.TemporaryDirectory() as tmp:
            fpath = os.path.join(tmp, "run.frames")
            _write(fpath, "\n".join(frames_lines) + "\n")
            frames = sbc_bench.read_frames(fpath)

        done_ms = int(round((frames[-1][1] - 1000.0) * 1000.0))
        bench_log = "\n".join([
            json.dumps({"event": "ready", "engine": "godot", "time_ms": 0}),
            json.dumps({"event": "step", "workload": "sprite2d", "step": 0, "entities": 500, "time_ms": 0}),
            json.dumps({
                "event": "step_summary",
                "workload": "sprite2d",
                "step": 0,
                "entities": 500,
                "duration_s": 2.0,
                "frames": 120,
                "fps": 60.0,
                "frame_ms_p50": 16.67,
                "frame_ms_p95": 16.8,
                "frame_ms_p99": 16.9,
                "frame_ms_max": 17.0,
                "over_16_8ms": 0,
                "over_20ms": 0,
                "time_ms": 2250,
            }),
            json.dumps({"event": "step", "workload": "sprite2d", "step": 1, "entities": 3000, "time_ms": 2250}),
            json.dumps({
                "event": "step_summary",
                "workload": "sprite2d",
                "step": 1,
                "entities": 3000,
                "duration_s": 2.0,
                "frames": 120,
                "fps": 60.0,
                "frame_ms_p50": 16.67,
                "frame_ms_p95": 16.8,
                "frame_ms_p99": 16.9,
                "frame_ms_max": 17.0,
                "over_16_8ms": 0,
                "over_20ms": 0,
                "time_ms": done_ms,
            }),
            json.dumps({"event": "done", "workload": "sprite2d", "mode": "ramp", "total_frames": 240, "time_ms": done_ms}),
        ])
        bench_log = "\n".join("ENGINE_BENCH " + ln for ln in bench_log.splitlines())
        parsed = sbc_bench.parse_engine_bench_events(bench_log)
        sliced = sbc_bench.slice_frames_by_steps(frames, parsed)

        self.assertEqual(len(sliced), 2)
        # Step 0 presentation should be ~60 FPS with p95 < 17.5ms (40ms settle excluded!)
        s0_pres = sliced[0]["presentation"]
        self.assertAlmostEqual(s0_pres["fps"], 60.0, delta=1.0)
        self.assertLessEqual(s0_pres["frame_ms_p95"], 17.5)

        # Step 1 presentation reflects actual compositor 40 FPS, NOT internal 60 FPS!
        s1_pres = sliced[1]["presentation"]
        self.assertAlmostEqual(s1_pres["fps"], 40.0, delta=1.0)
        self.assertGreater(s1_pres["frame_ms_p95"], 24.0)
        self.assertEqual(sliced[1]["engine"]["fps"], 60.0)

        pres_knee = sbc_bench.compute_knee_60fps(sliced, source="presentation")
        eng_knee = sbc_bench.compute_knee_60fps(sliced, source="engine")
        self.assertEqual(pres_knee["knee_60fps_entities"], 500)
        self.assertEqual(eng_knee["knee_60fps_entities"], 3000)

    def test_soak_drift_detection(self):
        frames = []
        t = 10.0
        idx = 0
        # First 40s at 60 FPS, last 40s throttled to 45 FPS
        while t < 50.0:
            frames.append((idx, t))
            idx += 1
            t += 1.0 / 60.0
        while t < 90.0:
            frames.append((idx, t))
            idx += 1
            t += 1.0 / 45.0
        drift = sbc_bench.compute_soak_drift(frames, window_s=20.0, skip_s=2.0)
        self.assertIsNotNone(drift)
        self.assertAlmostEqual(drift["early_fps"], 60.0, delta=0.5)
        self.assertAlmostEqual(drift["late_fps"], 45.0, delta=0.5)
        self.assertLess(drift["fps_drift_pct"], -20.0)


class TestKneeCalculation(unittest.TestCase):
    def test_normal_knee_and_p95_rejection(self):
        steps = [
            {"step": 0, "entities": 500, "fps": 60.0, "frame_ms_p95": 16.7},
            {"step": 1, "entities": 1500, "fps": 59.8, "frame_ms_p95": 17.2},
            # High avg FPS, but p95 exceeds 17.5ms budget -> must NOT qualify!
            {"step": 2, "entities": 3000, "fps": 59.1, "frame_ms_p95": 18.9},
            {"step": 3, "entities": 6000, "fps": 42.0, "frame_ms_p95": 24.5},
        ]
        res = sbc_bench.compute_knee_60fps(steps)
        self.assertEqual(res["status"], "found")
        self.assertEqual(res["knee_60fps_entities"], 1500)
        self.assertFalse(res["step0_missed_60fps"])
        self.assertFalse(res["highest_step_holds_60fps"])
        self.assertEqual(sbc_bench.format_knee_cell(res), "1500")

    def test_step0_misses_60fps(self):
        steps = [
            {"step": 0, "entities": 50, "fps": 48.5, "frame_ms_p95": 21.2},
            {"step": 1, "entities": 150, "fps": 31.0, "frame_ms_p95": 33.4},
        ]
        res = sbc_bench.compute_knee_60fps(steps)
        self.assertEqual(res["status"], "below_min_step")
        self.assertEqual(res["knee_60fps_entities"], 0)
        self.assertTrue(res["step0_missed_60fps"])
        self.assertIn("even step 0", res["note"])
        self.assertEqual(sbc_bench.format_knee_cell(res), "0 (<50)")

    def test_highest_step_holds_60fps(self):
        steps = [
            {"step": 0, "entities": 500, "fps": 60.0, "frame_ms_p95": 16.6},
            {"step": 1, "entities": 10000, "fps": 59.9, "frame_ms_p95": 16.8},
            {"step": 2, "entities": 22000, "fps": 58.6, "frame_ms_p95": 17.3},
        ]
        res = sbc_bench.compute_knee_60fps(steps)
        self.assertEqual(res["status"], "above_max_step")
        self.assertEqual(res["knee_60fps_entities"], 22000)
        self.assertTrue(res["highest_step_holds_60fps"])
        self.assertIn("highest step", res["note"])
        self.assertEqual(sbc_bench.format_knee_cell(res), ">=22000")

    def test_empty_steps(self):
        res = sbc_bench.compute_knee_60fps([])
        self.assertEqual(res["status"], "no_steps")
        self.assertIsNone(res["knee_60fps_entities"])
        self.assertEqual(sbc_bench.format_knee_cell(res), "—")


class TestCartInspectionAndArgs(unittest.TestCase):
    def test_godot_and_defold_arg_prefix_inference(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Godot cart whose manifest exec ALREADY ends with "--" (GLES driver)
            gd_with_sep = _make_cmx(
                os.path.join(tmp, "godot-compat.cmx"),
                {
                    "name": "Godot Bench",
                    "version": "0.1.0",
                    "runtime": "native",
                    "exec": [
                        "bin/godot", "--main-pack", "game.pck",
                        "--rendering-method", "gl_compatibility",
                        "--rendering-driver", "opengl3_es",
                        "--",
                    ],
                },
            )
            info1 = sbc_bench.inspect_cart(gd_with_sep)
            self.assertEqual(info1["engine"], "godot")
            self.assertEqual(info1["renderer"], "compatibility")
            self.assertEqual(info1["graphics_api"], "gles")
            self.assertEqual(info1["arg_prefix"], [])

            # 1b. Godot Desktop OpenGL 3.3 Core cart (--rendering-driver opengl3)
            gd_gl = _make_cmx(
                os.path.join(tmp, "godot-compat-gl.cmx"),
                {
                    "name": "Godot Bench GL",
                    "version": "0.1.0",
                    "runtime": "native",
                    "exec": [
                        "bin/godot", "--main-pack", "game.pck",
                        "--rendering-method", "gl_compatibility",
                        "--rendering-driver", "opengl3",
                        "--",
                    ],
                },
            )
            info1b = sbc_bench.inspect_cart(gd_gl)
            self.assertEqual(info1b["renderer"], "compatibility_gl")
            self.assertEqual(info1b["graphics_api"], "opengl")

            # 2. Godot cart WITHOUT "--" in manifest exec -> harness prepends ["--"]
            gd_no_sep = _make_cmx(
                os.path.join(tmp, "godot-mobile.cmx"),
                {
                    "name": "Godot Bench Mobile",
                    "version": "0.1.0",
                    "runtime": "native",
                    "exec": ["bin/godot", "--main-pack", "game.pck", "--rendering-method", "mobile"],
                },
            )
            info2 = sbc_bench.inspect_cart(gd_no_sep)
            self.assertEqual(info2["engine"], "godot")
            self.assertEqual(info2["renderer"], "mobile")
            self.assertEqual(info2["arg_prefix"], ["--"])

            # 3. Defold cart -> arg_prefix == []
            df_vk = _make_cmx(
                os.path.join(tmp, "defold-vk.cmx"),
                {
                    "name": "Defold Bench Vulkan",
                    "version": "0.1.0",
                    "runtime": "native",
                    "exec": ["bin/dmengine_vulkan"],
                },
            )
            info3 = sbc_bench.inspect_cart(df_vk)
            self.assertEqual(info3["engine"], "defold")
            self.assertEqual(info3["renderer"], "vulkan")
            self.assertEqual(info3["arg_prefix"], [])

            self.assertEqual(
                sbc_bench.build_cart_args(info2, "lit3d", "warm_ramp", step_seconds=2.5),
                ["--", "--workload=lit3d", "--mode=ramp", "--vsync=on", "--step-seconds=2.5"],
            )
            self.assertEqual(
                sbc_bench.build_cart_args(info2, "lit3d", "warm_uncapped", fixed_seconds=8.0),
                ["--", "--workload=lit3d", "--mode=fixed", "--vsync=off", "--duration=8"],
            )
            self.assertEqual(
                sbc_bench.build_cart_args(info3, "overdraw", "warm_uncapped", fixed_seconds=8.0, entities=400),
                [
                    "--workload=overdraw",
                    "--mode=fixed",
                    "--vsync=off",
                    "--config=display.vsync=0",
                    "--config=display.swap_interval=0",
                    "--duration=8",
                    "--entities=400",
                ],
            )
            self.assertEqual(
                sbc_bench.build_cart_args(info3, "lit3d", "warm_fixed", fixed_seconds=8.0),
                ["--workload=lit3d", "--mode=fixed", "--vsync=on", "--duration=8"],
            )
            self.assertEqual(
                sbc_bench.build_cart_args(info1, "lit3d", "soak", soak_seconds=180.0),
                ["--workload=lit3d", "--mode=fixed", "--vsync=on", "--duration=180"],
            )

    def test_unpack_rejects_zip_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_zip = os.path.join(tmp, "bad.cmx")
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("../../escape.txt", "nope")
            with self.assertRaises(ValueError):
                sbc_bench.unpack_cart_to_dir(bad_zip, os.path.join(tmp, "dest"))


class TestHardwareAndDisplayTelemetry(unittest.TestCase):
    def test_rock5c_fake_sysfs_and_4k_wlr_randr(self):
        with tempfile.TemporaryDirectory() as root:
            _write(os.path.join(root, "etc", "couchmix-release"), "BOARD=rock5c\n")
            _write(
                os.path.join(root, "proc", "device-tree", "compatible"),
                b"radxa,rock-5c\x00rockchip,rk3588\x00",
                binary=True,
            )
            _write(os.path.join(root, "proc", "device-tree", "model"), b"Radxa ROCK 5C\x00", binary=True)
            _write(
                os.path.join(root, "proc", "meminfo"),
                "MemTotal:        2014660 kB\nMemAvailable:    1468006 kB\nCmaTotal:         262144 kB\nSwapTotal:       1006632 kB\n",
            )

            # RK3588S2 CPU policies: policy0 (A55), policy4 (A76), policy6 (A76)
            for pol, cpus, cur, mx in (
                ("policy0", "0 1 2 3", "1800000", "1800000"),
                ("policy4", "4 5", "2208000", "2352000"),
                ("policy6", "6 7", "2352000", "2352000"),
            ):
                pdir = os.path.join(root, "sys", "devices", "system", "cpu", "cpufreq", pol)
                _write(os.path.join(pdir, "scaling_governor"), "ondemand\n")
                _write(os.path.join(pdir, "related_cpus"), cpus + "\n")
                _write(os.path.join(pdir, "scaling_cur_freq"), cur + "\n")
                _write(os.path.join(pdir, "scaling_max_freq"), mx + "\n")
                _write(os.path.join(pdir, "cpuinfo_max_freq"), mx + "\n")
                _write(os.path.join(pdir, "cpuinfo_min_freq"), "408000\n")

            # Live ROCK 5C Panthor GPU devfreq (/sys/class/devfreq/fb000000.gpu-panthor) + DMC (/sys/class/devfreq/dmc)
            gdir = os.path.join(root, "sys", "class", "devfreq", "fb000000.gpu-panthor")
            _write(os.path.join(gdir, "governor"), "simple_ondemand\n")
            _write(os.path.join(gdir, "cur_freq"), "800000000\n")
            _write(os.path.join(gdir, "min_freq"), "200000000\n")
            _write(os.path.join(gdir, "max_freq"), "1000000000\n")
            _write(os.path.join(gdir, "load"), "76@800000000Hz\n")

            dmc_dir = os.path.join(root, "sys", "class", "devfreq", "dmc")
            _write(os.path.join(dmc_dir, "governor"), "dmc_ondemand\n")
            _write(os.path.join(dmc_dir, "cur_freq"), "1560000000\n")
            _write(os.path.join(dmc_dir, "min_freq"), "528000000\n")
            _write(os.path.join(dmc_dir, "max_freq"), "2112000000\n")
            _write(os.path.join(dmc_dir, "load"), "52@1560000000Hz\n")

            # Thermal zones + cooling device
            _write(os.path.join(root, "sys", "class", "thermal", "thermal_zone0", "type"), "soc-thermal\n")
            _write(os.path.join(root, "sys", "class", "thermal", "thermal_zone0", "temp"), "61500\n")
            _write(os.path.join(root, "sys", "class", "thermal", "thermal_zone1", "type"), "gpu-thermal\n")
            _write(os.path.join(root, "sys", "class", "thermal", "thermal_zone1", "temp"), "64250\n")
            _write(os.path.join(root, "sys", "class", "thermal", "cooling_device0", "type"), "cpufreq-cpu4\n")
            _write(os.path.join(root, "sys", "class", "thermal", "cooling_device0", "cur_state"), "0\n")
            _write(os.path.join(root, "sys", "class", "thermal", "cooling_device1", "type"), "pwm-fan\n")
            _write(os.path.join(root, "sys", "class", "thermal", "cooling_device1", "cur_state"), "3\n")

            wlr_text = (
                'HDMI-A-1 "LG Electronics LG TV SSCR2 0x01010101 (HDMI-A-1)"\n'
                "  Enabled: yes\n"
                "  Modes:\n"
                "    3840x2160 px, 60.000000 Hz (preferred, current)\n"
                "    1920x1080 px, 60.000000 Hz\n"
                "  Position: 0,0\n"
                "  Transform: normal\n"
                "  Scale: 2.000000\n"
            )
            prof = sbc_bench.collect_system_profile(
                root=root,
                wlr_randr_text=wlr_text,
                mesa_version="25.0.7-2",
                kernel_release="6.12.25+rockchip",
            )
            self.assertEqual(prof["board"], "rock5c")
            self.assertEqual(prof["board_model"], "Radxa ROCK 5C")
            self.assertEqual(prof["cma_total_mb"], 256.0)
            self.assertIsNotNone(prof["mem_available_mb"])
            self.assertEqual(prof["active_display"]["mode"], "3840x2160@60.00Hz")
            self.assertEqual(prof["active_display"]["scale"], 2.0)
            self.assertEqual(prof["active_display"]["logical_size"], [1920, 1080])

            s1 = sbc_bench.sample_hardware_once(root=root)
            self.assertEqual(s1["cpu_policies"]["policy0"]["cluster"], "Cortex-A55")
            self.assertEqual(s1["cpu_policies"]["policy4"]["cluster"], "Cortex-A76")
            self.assertEqual(s1["cpu_policies"]["policy6"]["cluster"], "Cortex-A76")
            self.assertEqual(s1["gpu"]["node"], "fb000000.gpu-panthor")
            self.assertEqual(s1["gpu"]["mhz"], 800.0)
            self.assertEqual(s1["gpu"]["load_pct"], 76.0)
            self.assertEqual(s1["dmc"]["node"], "dmc")
            self.assertEqual(s1["dmc"]["mhz"], 1560.0)
            self.assertFalse(s1["throttled"])  # pwm-fan cur_state=3 is active cooling, NOT throttling

            # Simulate thermal throttling on sample 2
            _write(os.path.join(gdir, "cur_freq"), "1000000000\n")
            _write(os.path.join(gdir, "load"), "94@1000000000Hz\n")
            _write(os.path.join(dmc_dir, "cur_freq"), "2112000000\n")
            _write(os.path.join(root, "sys", "class", "thermal", "thermal_zone1", "temp"), "82500\n")
            _write(os.path.join(root, "sys", "class", "thermal", "cooling_device0", "cur_state"), "2\n")
            s2 = sbc_bench.sample_hardware_once(root=root)
            self.assertTrue(s2["throttled"])

            agg = sbc_bench.summarize_hardware_samples([s1, s2])
            self.assertEqual(agg["samples"], 2)
            self.assertEqual(agg["gpu"]["mhz_avg"], 900.0)
            self.assertEqual(agg["gpu"]["load_pct_max"], 94.0)
            self.assertEqual(agg["dmc"]["mhz_max"], 2112.0)
            self.assertEqual(agg["temp_c_start"], 64.25)
            self.assertEqual(agg["temp_c_max"], 82.5)
            self.assertAlmostEqual(agg["temp_c_delta"], 18.25, places=2)
            self.assertTrue(agg["throttled_any"])
            self.assertEqual(agg["throttled_samples"], 1)

    def test_pi5_fake_sysfs_device_tree_detection(self):
        with tempfile.TemporaryDirectory() as root:
            _write(
                os.path.join(root, "proc", "device-tree", "compatible"),
                b"raspberrypi,5-model-b\x00brcm,bcm2712\x00",
                binary=True,
            )
            _write(os.path.join(root, "proc", "device-tree", "model"), b"Raspberry Pi 5 Model B Rev 1.0\x00", binary=True)
            _write(os.path.join(root, "proc", "meminfo"), "MemTotal:        8249344 kB\n")

            pdir = os.path.join(root, "sys", "devices", "system", "cpu", "cpufreq", "policy0")
            _write(os.path.join(pdir, "scaling_governor"), "ondemand\n")
            _write(os.path.join(pdir, "related_cpus"), "0 1 2 3\n")
            _write(os.path.join(pdir, "scaling_cur_freq"), "2400000\n")
            _write(os.path.join(pdir, "scaling_max_freq"), "2400000\n")
            _write(os.path.join(pdir, "cpuinfo_max_freq"), "2400000\n")
            _write(os.path.join(pdir, "cpuinfo_min_freq"), "1500000\n")

            # Pi 5 v3d devfreq path (/sys/devices/platform/axi/*.gpu/devfreq/*)
            gdir = os.path.join(
                root, "sys", "devices", "platform", "axi", "1002000000.gpu", "devfreq", "1002000000.gpu"
            )
            _write(os.path.join(gdir, "governor"), "simple_ondemand\n")
            _write(os.path.join(gdir, "cur_freq"), "910000000\n")
            _write(os.path.join(gdir, "min_freq"), "500000000\n")
            _write(os.path.join(gdir, "max_freq"), "910000000\n")
            _write(os.path.join(gdir, "load"), "65@910000000Hz\n")

            _write(os.path.join(root, "sys", "class", "thermal", "thermal_zone0", "type"), "cpu-thermal\n")
            _write(os.path.join(root, "sys", "class", "thermal", "thermal_zone0", "temp"), "56400\n")

            self.assertEqual(sbc_bench.detect_board(root=root), "pi5")
            snap = sbc_bench.sample_hardware_once(root=root)
            self.assertEqual(snap["board"], "pi5")
            self.assertEqual(snap["cpu_policies"]["policy0"]["cluster"], "Cortex-A76")
            self.assertEqual(snap["cpu_policies"]["policy0"]["mhz"], 2400.0)
            self.assertEqual(snap["gpu"]["node"], "1002000000.gpu")
            self.assertEqual(snap["gpu"]["mhz"], 910.0)
            self.assertEqual(snap["gpu"]["load_pct"], 65.0)
            self.assertEqual(snap["temp_max_c"], 56.4)
            self.assertFalse(snap["throttled"])


class _FakeSupervisor:
    """Minimal stream-socket couchmix-supervisor for end-to-end BenchRunner tests."""

    def __init__(self, base_dir, *, post_done_hang_after_s=None, hang_launch_pred=None):
        self.base_dir = base_dir
        self.post_done_hang_after_s = post_done_hang_after_s
        self.hang_launch_pred = hang_launch_pred
        self.sock_path = os.path.join(base_dir, "couchmix.sock")
        self.results_dir = os.path.join(base_dir, "results")
        self.carts_dir = os.path.join(base_dir, "carts")
        self.saves_dir = os.path.join(base_dir, "saves")
        self.caches_dir = os.path.join(base_dir, "caches")
        for d in (self.results_dir, self.carts_dir, self.saves_dir, self.caches_dir):
            os.makedirs(d, exist_ok=True)
        self.events_path = os.path.join(self.results_dir, "events.jsonl")
        self.state = "idle"
        self.profile = "default"
        self.run_counter = 0
        self.launches = []
        self._clients = []
        self._lock = threading.Lock()
        self._stop_run = threading.Event()
        self._closed = False

    def make_client_sup(self, path, timeout=20.0):
        client_sock, server_sock = socket.socketpair()
        with self._lock:
            self._clients.append(server_sock)
        threading.Thread(target=self._client_loop, args=(server_sock,), daemon=True).start()
        return _REAL_SUP(path, timeout=timeout, sock=client_sock)

    def close(self):
        self._closed = True
        self._stop_run.set()
        with self._lock:
            for c in list(self._clients):
                try:
                    c.close()
                except OSError:
                    pass

    def _log_event(self, **kw):
        rec = {"t": time.monotonic(), **kw}
        with open(self.events_path, "a") as f:
            f.write(json.dumps(rec) + "\n")

    def _broadcast(self, msg):
        raw = (json.dumps(msg) + "\n").encode()
        with self._lock:
            for c in list(self._clients):
                try:
                    c.sendall(raw)
                except OSError:
                    pass

    def _client_loop(self, conn):
        buf = b""
        while not self._closed:
            try:
                chunk = conn.recv(4096)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                req = json.loads(line.decode("utf-8"))
                reply = self._handle(req)
                conn.sendall((json.dumps(reply) + "\n").encode())
        try:
            conn.close()
        except OSError:
            pass

    def _handle(self, req):
        cmd = req["cmd"]
        if cmd == "status":
            return {"reply_to": "status", "ok": True, "state": self.state, "profile": self.profile, "game_pid": os.getpid()}
        if cmd in ("reset_failures", "carts_changed", "sync_log"):
            return {"reply_to": cmd, "ok": True}
        if cmd == "launch":
            cart = req["cart"]
            args = req.get("args") or []
            self.run_counter += 1
            run_id = self.run_counter
            # Mirror couchmix_supervisor.py:1194 (`label = os.path.splitext(cart)[0]`)
            sup_label = os.path.splitext(cart)[0]
            save_dir = os.path.join(self.saves_dir, self.profile, f"dev-{sup_label}")
            cache_dir = os.path.join(self.caches_dir, f"dev-{sup_label}")
            was_cache_empty = sbc_bench.dir_bytes(cache_dir) == 0
            was_save_empty = sbc_bench.dir_bytes(save_dir) == 0
            should_hang = bool(self.hang_launch_pred and self.hang_launch_pred(len(self.launches), cart, args))
            self.launches.append({
                "cart": cart,
                "args": args,
                "was_cache_empty": was_cache_empty,
                "was_save_empty": was_save_empty,
                "should_hang": should_hang,
            })
            os.makedirs(save_dir, exist_ok=True)
            os.makedirs(cache_dir, exist_ok=True)
            if not should_hang:
                # Populate shader cache & user cache during run
                _write(os.path.join(cache_dir, "mesa_shader_cache_db"), b"x" * 4096, binary=True)
                _write(os.path.join(save_dir, "vulkan_pso.cache"), b"y" * 2048, binary=True)

            frames_path = os.path.join(self.results_dir, f"run-{run_id}.frames")
            log_path = os.path.join(self.results_dir, f"run-{run_id}.log")
            self._stop_run.clear()
            self.state = "launching"
            self._active_frames_path = frames_path
            self._active_cart = cart
            t_launch = time.monotonic()
            self._log_event(kind="launch", cart=cart, frames=frames_path, log=log_path, t=t_launch)
            threading.Thread(
                target=self._simulate_cart,
                args=(cart, args, frames_path, log_path, t_launch, was_cache_empty, should_hang),
                daemon=True,
            ).start()
            return {"reply_to": "launch", "ok": True}
        if cmd == "home":
            t0 = req.get("t", time.monotonic())
            self.state = "paused"
            now = time.monotonic()
            self._log_event(kind="runner_suspended", runner_us=int(now * 1e6))
            self._log_event(kind="home_done", took=max(0.005, now - t0))
            self._broadcast({"event": "state", "state": "paused"})
            return {"reply_to": "home", "ok": True}
        if cmd == "resume":
            self.state = "running"
            # Emit an immediate resumed frame
            now = time.monotonic() + 0.008
            with open(self._active_frames_path, "a") as f:
                f.write(f"999 {int(now * 1e6)}\n")
            self._broadcast({"event": "state", "state": "running"})
            return {"reply_to": "resume", "ok": True}
        if cmd in ("quit", "force_quit"):
            self._stop_run.set()
            self.state = "idle"
            self._log_event(
                kind="terminated",
                cart=getattr(self, "_active_cart", ""),
                reason="quit",
                memory_peak=148 * 1024 * 1024,
                tasks_peak=14,
            )
            self._broadcast({"event": "terminated", "reason": "quit"})
            self._broadcast({"event": "state", "state": "idle"})
            return {"reply_to": cmd, "ok": True}
        return {"reply_to": cmd, "ok": False}

    def _simulate_cart(self, cart, args, frames_path, log_path, t_launch, was_cold, should_hang=False):
        if should_hang:
            time.sleep(0.05)
            if not self._stop_run.is_set():
                self.state = "idle"
                self._log_event(kind="terminated", cart=cart, reason="hang", detail="no first frame")
                self._broadcast({"event": "terminated", "reason": "hang", "detail": "no first frame"})
                self._broadcast({"event": "state", "state": "idle"})
            return

        joined = " ".join(args)
        is_ramp = "--mode=ramp" in joined
        is_long = "--duration=25" in joined or "--duration=20" in joined
        startup_delay = 0.08 if was_cold else 0.02
        time.sleep(startup_delay)
        t0 = time.monotonic()

        # Write presented frames
        lines = []
        n_frames = 36
        for i in range(n_frames):
            ft = t0 + i * (1.0 / 60.0)
            lines.append(f"{i} {int(ft * 1e6)}")
        _write(frames_path, "\n".join(lines) + "\n")

        self._log_event(kind="first_frame", cart=cart, launch_s=t0 - t_launch)
        self._log_event(kind="drawn", cart=cart, width=1920, height=1080)
        self.state = "running"
        self._broadcast({"event": "state", "state": "running"})

        if is_long:
            # Stay alive for Home/Resume lifecycle test until quit
            self._stop_run.wait(timeout=10.0)
            return

        dur_ms = int(round((n_frames - 1) * (1000.0 / 60.0)))
        eb = [
            {"event": "ready", "engine": "defold", "engine_version": "1.12.2", "renderer": "vulkan",
             "workload": "sprite2d", "mode": "ramp" if is_ramp else "fixed", "vsync": True,
             "entities": 500, "step_seconds": 0.3, "window_size": [1920, 1080],
             "adapter_name": "Mali-G610", "time_ms": 15},
            {"event": "step", "workload": "sprite2d", "step": 0, "entities": 500, "time_ms": 15},
            {"event": "step_summary", "workload": "sprite2d", "step": 0, "entities": 500,
             "duration_s": round(dur_ms / 1000.0, 3), "frames": n_frames, "fps": 60.0,
             "frame_ms_p50": 16.67, "frame_ms_p95": 16.85, "frame_ms_p99": 17.0, "frame_ms_max": 17.1,
             "over_16_8ms": 1, "over_20ms": 0, "time_ms": 15 + dur_ms},
            {"event": "done", "workload": "sprite2d", "mode": "ramp" if is_ramp else "fixed",
             "total_frames": n_frames, "time_ms": 15 + dur_ms},
        ]
        _write(log_path, "".join(f"ENGINE_BENCH {json.dumps(r)}\n" for r in eb))
        if self.post_done_hang_after_s is not None:
            # Simulate slow Godot Wayland/Vulkan pipeline teardown: if harness doesn't send
            # 'quit' before post_done_hang_after_s (2.0s supervisor heartbeat_deadline),
            # supervisor kills with reason='hang'!
            if self._stop_run.wait(timeout=self.post_done_hang_after_s):
                return
            self.state = "idle"
            self._log_event(kind="terminated", cart=cart, reason="hang", detail="no frame")
            self._broadcast({"event": "terminated", "reason": "hang", "detail": "no frame"})
            self._broadcast({"event": "state", "state": "idle"})
            return

        time.sleep(0.05)
        if not self._stop_run.is_set():
            self.state = "idle"
            self._log_event(
                kind="terminated",
                cart=cart,
                reason="exited",
                memory_peak=132 * 1024 * 1024,
                tasks_peak=12,
            )
            self._broadcast({"event": "terminated", "reason": "exited"})
            self._broadcast({"event": "state", "state": "idle"})


class TestRunnerCompareAndRemote(unittest.TestCase):
    def test_end_to_end_run_cold_warm_isolation_and_compare(self):
        # Unix domain socket paths on macOS have a 104-byte sun_path limit, so root at /tmp.
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="sbc-ut-") as tmp:
            sup = _FakeSupervisor(tmp)
            try:
                cart_cmx = _make_cmx(
                    os.path.join(tmp, "defold-vk.cmx"),
                    {"name": "Defold VK", "version": "1.12.2", "runtime": "native", "exec": ["bin/dmengine_vulkan"]},
                )
                # Pre-seed stale cache & save files to prove cold_fixed wipes BOTH
                stale_cache = os.path.join(sup.caches_dir, "dev-sbc-defold-vk", "old_shader.bin")
                stale_save = os.path.join(sup.saves_dir, "default", "dev-sbc-defold-vk", "old_pso.bin")
                _write(stale_cache, b"stale", binary=True)
                _write(stale_save, b"stale", binary=True)

                claim_file = os.path.join(tmp, "claim.json")
                _write(
                    claim_file,
                    json.dumps({
                        "holder": "unit-test",
                        "since": "2026-11-11T00:00:00Z",
                        "until_epoch": int(time.time()) + 3600,
                        "purpose": "test_sbc_bench",
                    }),
                )
                out_b = os.path.join(tmp, "out-rock5c")

                with mock.patch.dict(os.environ, {"COUCHMIX_CLAIM_FILE": claim_file}), \
                     mock.patch("sbc_bench.Sup", side_effect=sup.make_client_sup):
                    rc = sbc_bench.main([
                        "run",
                        "--socket", sup.sock_path,
                        "--results", sup.results_dir,
                        "--carts-dir", sup.carts_dir,
                        "--saves-dir", sup.saves_dir,
                        "--caches-dir", sup.caches_dir,
                        "--cart", f"defold-vk={cart_cmx}",
                        "--workloads", "sprite2d",
                        "--modes", "warm_fixed,cold_fixed,warm_ramp",
                        "--fixed-seconds", "0.6",
                        "--step-seconds", "0.3",
                        "--cooldown-seconds", "0",
                        "--home-cycles", "2",
                        "--allow-headless",
                        "--out-dir", out_b,
                        "--who", "unit-test",
                        "--no-wait",
                    ])
                self.assertEqual(rc, 0)

                # Verify cold_fixed ran BEFORE warm_fixed and wiped both stale dirs,
                # while warm_fixed reused the populated shader caches!
                self.assertGreaterEqual(len(sup.launches), 3)
                self.assertTrue(sup.launches[0]["was_cache_empty"])
                self.assertTrue(sup.launches[0]["was_save_empty"])
                self.assertFalse(sup.launches[1]["was_cache_empty"])
                self.assertFalse(sup.launches[1]["was_save_empty"])

                with open(os.path.join(out_b, "summary.json")) as f:
                    doc_b = json.load(f)
                self.assertTrue(os.path.isfile(os.path.join(out_b, "summary.md")))
                self.assertEqual(len(doc_b["runs"]), 3)
                self.assertTrue(doc_b["lifecycle"]["defold-vk"]["passed"])
                self.assertEqual(doc_b["lifecycle"]["defold-vk"]["frames_rendered_while_paused"], 0)

                by_mode = {r["mode"]: r for r in doc_b["runs"]}
                self.assertEqual(by_mode["cold_fixed"]["cache"]["mesa_cache_bytes_before"], 0)
                self.assertGreater(by_mode["cold_fixed"]["cache"]["mesa_cache_bytes_after"], 0)
                self.assertGreater(by_mode["warm_fixed"]["cache"]["mesa_cache_bytes_before"], 0)
                self.assertEqual(by_mode["warm_ramp"]["knee_60fps"]["knee_60fps_entities"], 500)

                # Build synthetic Pi 5 baseline summary and run `compare`
                doc_a = json.loads(json.dumps(doc_b))
                doc_a["system"]["board"] = "pi5"
                doc_a["system"]["board_model"] = "Raspberry Pi 5 Model B"
                doc_a["system"]["hostname"] = "couchmix-pi5"
                doc_b["system"]["board"] = "rock5c"
                doc_b["system"]["board_model"] = "Radxa ROCK 5C"
                doc_b["system"]["hostname"] = "couchmix-rock5c"
                for r in doc_a["runs"]:
                    if r.get("presentation"):
                        r["presentation"]["fps"] = 45.0
                        r["presentation"]["frame_ms_p95"] = 23.5
                    r["startup"]["bwrap_to_first_frame_s"] = 1.20 if r["mode"] == "cold_fixed" else 0.45
                    r["resources"]["memory_peak_mb"] = 160.0
                    if r["mode"] == "warm_ramp":
                        r["knee_60fps"]["presentation"]["knee_60fps_entities"] = 250
                        r["knee_60fps"]["presentation"]["status"] = "found"
                for r in doc_b["runs"]:
                    r["startup"]["bwrap_to_first_frame_s"] = 0.60 if r["mode"] == "cold_fixed" else 0.30

                path_a = os.path.join(tmp, "pi5.json")
                path_b = os.path.join(tmp, "rock5c.json")
                cmp_md = os.path.join(tmp, "comparison.md")
                _write(path_a, json.dumps(doc_a))
                _write(path_b, json.dumps(doc_b))

                rc_cmp = sbc_bench.main(["compare", path_a, path_b, "-o", cmp_md])
                self.assertEqual(rc_cmp, 0)
                with open(cmp_md) as f:
                    md = f.read()
                self.assertIn("# SBC Benchmark Comparison:", md)
                self.assertIn("1.33x", md)       # 60.0 / 45.0 FPS speedup
                self.assertIn("2.00x", md)       # 500 / 250 knee ratio
                self.assertIn("2.00x faster", md)  # 1.20s -> 0.60s cold-start speedup
                self.assertIn("-28.0 MiB", md)   # 132.0 - 160.0 MiB memory delta
                self.assertIn("## Cross-Engine & Cross-Renderer Matrix", md)
            finally:
                sup.close()

    def test_dotted_cart_label_and_per_workload_prewarm(self):
        self.assertEqual(sbc_bench.safe_slug("godot-4.7-compat"), "godot-4-7-compat")
        self.assertNotIn(".", sbc_bench.safe_slug("defold.1.12.vk"))

        with tempfile.TemporaryDirectory(dir="/tmp", prefix="sbc-ut-pw-") as tmp:
            sup = _FakeSupervisor(tmp)
            try:
                cart_cmx = _make_cmx(
                    os.path.join(tmp, "godot-compat.cmx"),
                    {"name": "Godot 4.7", "version": "4.7.2", "runtime": "native", "exec": ["bin/godot", "--"]},
                )
                # Pre-seed stale cache at the exact supervisor path for `godot-4.7-compat`
                # (`sbc-godot-4-7-compat`) to prove dotted labels map identically.
                stale_cache = os.path.join(sup.caches_dir, "dev-sbc-godot-4-7-compat", "stale.bin")
                _write(stale_cache, b"stale", binary=True)

                claim_file = os.path.join(tmp, "claim.json")
                _write(
                    claim_file,
                    json.dumps({
                        "holder": "unit-test",
                        "since": "2026-11-11T00:00:00Z",
                        "until_epoch": int(time.time()) + 3600,
                        "purpose": "test_prewarm",
                    }),
                )

                # 1. Verify dotted label cold_fixed wipes the exact supervisor cache path
                out_cold = os.path.join(tmp, "out-dotted-cold")
                with mock.patch.dict(os.environ, {"COUCHMIX_CLAIM_FILE": claim_file}), \
                     mock.patch("sbc_bench.Sup", side_effect=sup.make_client_sup):
                    rc = sbc_bench.main([
                        "run",
                        "--socket", sup.sock_path,
                        "--results", sup.results_dir,
                        "--carts-dir", sup.carts_dir,
                        "--saves-dir", sup.saves_dir,
                        "--caches-dir", sup.caches_dir,
                        "--cart", f"godot-4.7-compat={cart_cmx}",
                        "--workloads", "sprite2d",
                        "--modes", "cold_fixed",
                        "--fixed-seconds", "0.3",
                        "--cooldown-seconds", "0",
                        "--home-cycles", "0",
                        "--allow-headless",
                        "--out-dir", out_cold,
                        "--who", "unit-test",
                        "--no-wait",
                    ])
                self.assertEqual(rc, 0)
                self.assertTrue(sup.launches[0]["was_cache_empty"])
                self.assertTrue(sup.launches[0]["was_save_empty"])

                # 2. Run warm_fixed,warm_ramp across sprite2d,overdraw,lit3d (no cold_fixed):
                # Each of the 3 workloads must prewarm ONCE before its warm_fixed run, and NOT
                # prewarm again on its subsequent warm_ramp run!
                sup.launches.clear()
                out_warm = os.path.join(tmp, "out-multi-warm")
                with mock.patch.dict(os.environ, {"COUCHMIX_CLAIM_FILE": claim_file}), \
                     mock.patch("sbc_bench.Sup", side_effect=sup.make_client_sup):
                    rc2 = sbc_bench.main([
                        "run",
                        "--socket", sup.sock_path,
                        "--results", sup.results_dir,
                        "--carts-dir", sup.carts_dir,
                        "--saves-dir", sup.saves_dir,
                        "--caches-dir", sup.caches_dir,
                        "--cart", f"godot-4.7-compat={cart_cmx}",
                        "--workloads", "sprite2d,overdraw,lit3d",
                        "--modes", "warm_fixed,warm_ramp",
                        "--fixed-seconds", "0.3",
                        "--step-seconds", "0.2",
                        "--cooldown-seconds", "0",
                        "--home-cycles", "0",
                        "--allow-headless",
                        "--out-dir", out_warm,
                        "--who", "unit-test",
                        "--no-wait",
                    ])
                self.assertEqual(rc2, 0)
                with open(os.path.join(out_warm, "summary.json")) as f:
                    warm_doc = json.load(f)
                runs_by_wm = {(r["workload"], r["mode"]): r for r in warm_doc["runs"]}
                for wl in ("sprite2d", "overdraw", "lit3d"):
                    self.assertTrue(runs_by_wm[(wl, "warm_fixed")]["cache"]["prewarmed"], wl)
                    self.assertFalse(runs_by_wm[(wl, "warm_ramp")]["cache"]["prewarmed"], wl)
                # 3 prewarm launches + 6 measured cell launches = 9 total launches
                self.assertEqual(len(sup.launches), 9)
            finally:
                sup.close()

    def test_cmd_remote_claims_stages_without_literal_tilde_and_releases(self):
        with tempfile.TemporaryDirectory() as tmp:
            cart_cmx = _make_cmx(
                os.path.join(tmp, "godot-compat.cmx"),
                {"name": "Godot", "version": "0.1.0", "runtime": "native", "exec": ["bin/godot", "--"]},
            )
            out_dir = os.path.join(tmp, "pulled")
            calls = []

            def fake_run(cmd, check=False, **kwargs):
                calls.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 0, "", "")

            import subprocess
            with mock.patch("sbc_bench.subprocess.run", side_effect=fake_run):
                rc = sbc_bench.main([
                    "remote",
                    "--host", "couchmix@rock-5c.local",
                    "--cart", f"godot-compat={cart_cmx}",
                    "--workloads", "sprite2d",
                    "--modes", "warm_fixed",
                    "--out-dir", out_dir,
                    "--who", "mac-runner",
                    "--no-wait",
                ])
            self.assertEqual(rc, 0)
            # First call acquires claim via claim.sh; final call releases claim
            self.assertTrue(calls[0][0].endswith("claim.sh"))
            self.assertIn("--no-wait", calls[0])
            self.assertTrue(calls[-1][0].endswith("claim.sh"))
            self.assertEqual(calls[-1][1:], ["couchmix@rock-5c.local", "release", "mac-runner"])

            # Verify remote python3 invocation does not pass an unexpanded literal '~/...'
            ssh_bench_calls = [c for c in calls if c[0] == "ssh" and "sbc_bench.py" in c[-1]]
            self.assertEqual(len(ssh_bench_calls), 1)
            remote_cmd = ssh_bench_calls[0][-1]
            self.assertNotIn("'~/", remote_cmd)
            self.assertIn("'couchmix-bench-staging/sbc_bench.py'", remote_cmd)
            self.assertIn("'--who' 'mac-runner'", remote_cmd)

            # Also verify --transport ssh uses ONLY claim.sh + ssh (tar.gz stream, no rsync/scp)
            calls_ssh = []
            import io
            import tarfile
            tar_buf = io.BytesIO()
            with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
                info = tarfile.TarInfo("summary.json")
                payload = b'{"ok":true}\n'
                info.size = len(payload)
                tf.addfile(info, io.BytesIO(payload))
            tar_bytes = tar_buf.getvalue()

            def fake_ssh_only(cmd, check=False, **kwargs):
                calls_ssh.append(list(cmd))
                out = tar_bytes if (cmd[0] == "ssh" and "tar -czf -" in cmd[-1]) else b""
                return subprocess.CompletedProcess(cmd, 0, out, b"")

            out_ssh = os.path.join(tmp, "pulled-ssh")
            with mock.patch("sbc_bench.subprocess.run", side_effect=fake_ssh_only):
                rc2 = sbc_bench.main([
                    "remote",
                    "--host", "couchmix@couchmix.local",
                    "--transport", "ssh",
                    "--cart", f"godot-compat={cart_cmx}",
                    "--workloads", "sprite2d",
                    "--modes", "warm_fixed",
                    "--allow-headless",
                    "--out-dir", out_ssh,
                    "--who", "mac-runner",
                    "--no-wait",
                ])
            self.assertEqual(rc2, 0)
            self.assertTrue(all(c[0] == "ssh" or c[0].endswith("claim.sh") for c in calls_ssh))
            ssh_run_cmd = [c for c in calls_ssh if c[0] == "ssh" and "sbc_bench.py" in c[-1]][0][-1]
            self.assertIn("'--allow-headless'", ssh_run_cmd)
            self.assertTrue(os.path.isfile(os.path.join(out_ssh, "summary.json")))

    def test_slow_post_done_teardown_sends_quit_before_supervisor_hang(self):
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="sbc-ut-td-") as tmp:
            # Supervisor will fire reason='hang' at 1.2s after 'done' unless harness sends 'quit' first (~0.35s)
            sup = _FakeSupervisor(tmp, post_done_hang_after_s=1.2)
            try:
                cart_cmx = _make_cmx(
                    os.path.join(tmp, "godot-mobile.cmx"),
                    {"name": "Godot Mobile", "version": "4.7.2", "runtime": "native", "exec": ["bin/godot", "--"]},
                )
                claim_file = os.path.join(tmp, "claim.json")
                _write(
                    claim_file,
                    json.dumps({
                        "holder": "unit-test",
                        "since": "2026-11-11T00:00:00Z",
                        "until_epoch": int(time.time()) + 3600,
                        "purpose": "test_post_done",
                    }),
                )
                out_dir = os.path.join(tmp, "out-td")
                with mock.patch.dict(os.environ, {"COUCHMIX_CLAIM_FILE": claim_file}), \
                     mock.patch("sbc_bench.Sup", side_effect=sup.make_client_sup):
                    rc = sbc_bench.main([
                        "run",
                        "--socket", sup.sock_path,
                        "--results", sup.results_dir,
                        "--carts-dir", sup.carts_dir,
                        "--saves-dir", sup.saves_dir,
                        "--caches-dir", sup.caches_dir,
                        "--cart", f"godot-mobile={cart_cmx}",
                        "--workloads", "lit3d",
                        "--modes", "cold_fixed",
                        "--fixed-seconds", "0.4",
                        "--cooldown-seconds", "0",
                        "--home-cycles", "0",
                        "--allow-headless",
                        "--out-dir", out_dir,
                        "--who", "unit-test",
                        "--no-wait",
                    ])
                self.assertEqual(rc, 0)
                with open(os.path.join(out_dir, "summary.json")) as f:
                    doc = json.load(f)
                rec = doc["runs"][0]
                self.assertEqual(rec["status"], "ok")
                self.assertEqual(rec["terminated_reason"], "quit")
                self.assertTrue(rec["quit_sent_by_harness"])
                self.assertIsNotNone(rec["engine_bench"]["done"])
            finally:
                sup.close()

    def test_preflight_blocks_headless_unless_allow_headless(self):
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="sbc-ut-hl-") as tmp:
            sup = _FakeSupervisor(tmp)
            try:
                cart_cmx = _make_cmx(
                    os.path.join(tmp, "defold-gl.cmx"),
                    {"name": "Defold GL", "version": "1.14.1", "runtime": "native", "exec": ["bin/dmengine"]},
                )
                claim_file = os.path.join(tmp, "claim.json")
                _write(
                    claim_file,
                    json.dumps({
                        "holder": "unit-test",
                        "since": "2026-11-11T00:00:00Z",
                        "until_epoch": int(time.time()) + 3600,
                        "purpose": "test_headless",
                    }),
                )
                out_dir = os.path.join(tmp, "out-hl")
                real_which = sbc_bench.shutil.which
                with mock.patch.dict(os.environ, {"COUCHMIX_CLAIM_FILE": claim_file}), \
                     mock.patch("sbc_bench.Sup", side_effect=sup.make_client_sup), \
                     mock.patch("sbc_bench.shutil.which", side_effect=lambda b: "/usr/bin/wlr-randr" if b == "wlr-randr" else real_which(b)), \
                     mock.patch("sbc_bench.query_display_outputs", return_value=[]):
                    with self.assertRaises(SystemExit) as ctx:
                        sbc_bench.main([
                            "run",
                            "--socket", sup.sock_path,
                            "--results", sup.results_dir,
                            "--carts-dir", sup.carts_dir,
                            "--saves-dir", sup.saves_dir,
                            "--caches-dir", sup.caches_dir,
                            "--cart", f"defold-gl={cart_cmx}",
                            "--workloads", "sprite2d",
                            "--modes", "cold_fixed",
                            "--home-cycles", "0",
                            "--out-dir", out_dir,
                            "--who", "unit-test",
                            "--no-wait",
                        ])
                    self.assertIn("no active Wayland display output", str(ctx.exception))
                    self.assertEqual(len(sup.launches), 0)

                    # With --allow-headless, proceeds cleanly
                    rc = sbc_bench.main([
                        "run",
                        "--socket", sup.sock_path,
                        "--results", sup.results_dir,
                        "--carts-dir", sup.carts_dir,
                        "--saves-dir", sup.saves_dir,
                        "--caches-dir", sup.caches_dir,
                        "--cart", f"defold-gl={cart_cmx}",
                        "--workloads", "sprite2d",
                        "--modes", "cold_fixed",
                        "--fixed-seconds", "0.3",
                        "--cooldown-seconds", "0",
                        "--home-cycles", "0",
                        "--allow-headless",
                        "--out-dir", out_dir,
                        "--who", "unit-test",
                        "--no-wait",
                    ])
                    self.assertEqual(rc, 0)
                    self.assertEqual(len(sup.launches), 1)
            finally:
                sup.close()

    def test_failed_cold_skips_redundant_prewarm_and_failed_prewarm_returns_false(self):
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="sbc-ut-fc-") as tmp:
            # Launch 0 (cold_fixed) hangs with 0 cache bytes written; Launch 1 (warm_fixed) succeeds
            sup = _FakeSupervisor(tmp, hang_launch_pred=lambda idx, cart, args: idx == 0)
            try:
                cart_cmx = _make_cmx(
                    os.path.join(tmp, "godot-fplus.cmx"),
                    {"name": "Godot FPlus", "version": "4.7.2", "runtime": "native", "exec": ["bin/godot", "--"]},
                )
                claim_file = os.path.join(tmp, "claim.json")
                _write(
                    claim_file,
                    json.dumps({
                        "holder": "unit-test",
                        "since": "2026-11-11T00:00:00Z",
                        "until_epoch": int(time.time()) + 3600,
                        "purpose": "test_failed_cold",
                    }),
                )
                out_a = os.path.join(tmp, "out-a")
                with mock.patch.dict(os.environ, {"COUCHMIX_CLAIM_FILE": claim_file}), \
                     mock.patch("sbc_bench.Sup", side_effect=sup.make_client_sup):
                    rc = sbc_bench.main([
                        "run",
                        "--socket", sup.sock_path,
                        "--results", sup.results_dir,
                        "--carts-dir", sup.carts_dir,
                        "--saves-dir", sup.saves_dir,
                        "--caches-dir", sup.caches_dir,
                        "--cart", f"godot-fplus={cart_cmx}",
                        "--workloads", "lit3d",
                        "--modes", "cold_fixed,warm_fixed",
                        "--fixed-seconds", "0.3",
                        "--cooldown-seconds", "0",
                        "--home-cycles", "0",
                        "--allow-headless",
                        "--out-dir", out_a,
                        "--who", "unit-test",
                        "--no-wait",
                    ])
                self.assertEqual(rc, 0)
                # Only 2 launches (cold_fixed + warm_fixed); NO redundant _prewarm_cart in between!
                self.assertEqual(len(sup.launches), 2)
                with open(os.path.join(out_a, "summary.json")) as f:
                    doc_a = json.load(f)
                by_mode = {r["mode"]: r for r in doc_a["runs"]}
                self.assertEqual(by_mode["cold_fixed"]["status"], "failed")
                self.assertEqual(by_mode["cold_fixed"]["terminated_reason"], "hang")
                self.assertFalse(by_mode["warm_fixed"]["cache"]["prewarmed"])
                self.assertEqual(by_mode["warm_fixed"]["status"], "ok")
            finally:
                sup.close()

            # Part B: warm-only modes where _prewarm_cart itself hangs -> returns False and does not repeat on warm_ramp
            sup_b = _FakeSupervisor(os.path.join(tmp, "b"), hang_launch_pred=lambda idx, cart, args: idx == 0)
            try:
                out_b = os.path.join(tmp, "out-b")
                with mock.patch.dict(os.environ, {"COUCHMIX_CLAIM_FILE": claim_file}), \
                     mock.patch("sbc_bench.Sup", side_effect=sup_b.make_client_sup):
                    rc_b = sbc_bench.main([
                        "run",
                        "--socket", sup_b.sock_path,
                        "--results", sup_b.results_dir,
                        "--carts-dir", sup_b.carts_dir,
                        "--saves-dir", sup_b.saves_dir,
                        "--caches-dir", sup_b.caches_dir,
                        "--cart", f"godot-fplus={cart_cmx}",
                        "--workloads", "lit3d",
                        "--modes", "warm_fixed,warm_ramp",
                        "--fixed-seconds", "0.3",
                        "--step-seconds", "0.2",
                        "--cooldown-seconds", "0",
                        "--home-cycles", "0",
                        "--allow-headless",
                        "--out-dir", out_b,
                        "--who", "unit-test",
                        "--no-wait",
                    ])
                self.assertEqual(rc_b, 0)
                # 1 failed prewarm + 2 measured runs = 3 launches (warm_ramp did not re-hang prewarm)
                self.assertEqual(len(sup_b.launches), 3)
                with open(os.path.join(out_b, "summary.json")) as f:
                    doc_b = json.load(f)
                self.assertFalse(doc_b["runs"][0]["cache"]["prewarmed"])
                self.assertFalse(doc_b["runs"][1]["cache"]["prewarmed"])
            finally:
                sup_b.close()


if __name__ == "__main__":
    unittest.main()
