#!/usr/bin/env python3
"""Reusable SBC benchmark & comparison harness for Defold and Godot on Couchmix.

Subcommands:
  sbc_bench.py run     Run a benchmark matrix against the local live supervisor
                       (Radxa ROCK 5C or Raspberry Pi 5).
  sbc_bench.py remote  Claim a remote console from Mac, stage sbc_bench.py and
                       .cmx carts, run the matrix, pull back results, and
                       release the claim.
  sbc_bench.py compare Generate a side-by-side Markdown comparison report from
                       two summary.json files (e.g. ROCK 5C vs Pi 5, or Defold
                       vs Godot across renderers).

Honors console/pi/claim.py (--who, --no-wait) whenever driving a live console.
Standard library only.
"""

import argparse
import glob
import hashlib
import io
import json
import math
import os
import platform
import re
import shutil
import socket
import statistics
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
for _claim_dir in (
    os.path.join(os.path.dirname(HERE), "pi"),
    HERE,
    os.path.expanduser("~/couchmix-console/pi"),
):
    if os.path.isfile(os.path.join(_claim_dir, "claim.py")):
        if _claim_dir not in sys.path:
            sys.path.insert(0, _claim_dir)
        break
import claim  # noqa: E402

SCHEMA_VERSION = 1
ENGINE_BENCH_PREFIX = "ENGINE_BENCH "

VALID_WORKLOADS = ("sprite2d", "overdraw", "lit3d")
VALID_MODES = ("cold_fixed", "warm_fixed", "warm_uncapped", "warm_ramp", "soak")
DEFAULT_WORKLOADS = "sprite2d,overdraw,lit3d"
DEFAULT_MODES = "cold_fixed,warm_fixed,warm_uncapped,warm_ramp,soak"

WORKLOAD_RAMP_STEPS = {
    "sprite2d": [500, 1500, 3000, 6000, 10000, 15000, 22000],
    "overdraw": [25, 75, 150, 300, 500, 800, 1200],
    "lit3d": [50, 150, 300, 600, 1000, 1500, 2500],
}
WORKLOAD_FIXED_ENTITIES = {
    "sprite2d": 5000,
    "overdraw": 300,
    "lit3d": 500,
}

KNEE_FPS_MIN = 58.0
KNEE_P95_MAX_MS = 17.5
STEP_SETTLE_S = 0.25
POST_DONE_QUIT_GRACE_S = 0.35
PASSIVE_COOLING_TYPES = ("cpufreq", "devfreq", "processor", "gpu")


# ─── small utilities ──────────────────────────────────────────────────────


def default_runtime_dir():
    env_rt = os.environ.get("XDG_RUNTIME_DIR")
    if env_rt:
        return env_rt
    if hasattr(os, "getuid"):
        user_rt = f"/run/user/{os.getuid()}"
        if os.path.isdir(user_rt):
            return user_rt
    return "/tmp"


def console_env():
    """Environment with XDG_RUNTIME_DIR and WAYLAND_DISPLAY populated when
    invoked from a non-graphical SSH session on a running console."""
    env = dict(os.environ)
    rt = default_runtime_dir()
    env.setdefault("XDG_RUNTIME_DIR", rt)
    bus = os.path.join(rt, "bus")
    if os.path.exists(bus):
        env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={bus}")
    if not env.get("WAYLAND_DISPLAY"):
        for cand in ("wayland-0", "wayland-1"):
            if os.path.exists(os.path.join(rt, cand)):
                env["WAYLAND_DISPLAY"] = cand
                break
    return env


def safe_slug(text):
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", str(text).strip()).strip("-_")
    return slug or "cart"


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def dir_bytes(path):
    if not path or not os.path.exists(path):
        return 0
    total = 0
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


def clear_directory(path):
    """Remove all contents under path without failing if path is absent."""
    if not path:
        return
    shutil.rmtree(path, ignore_errors=True)


def pct(xs, p):
    if not xs:
        return None
    ordered = sorted(xs)
    k = min(len(ordered) - 1, max(0, int(round(p / 100.0 * (len(ordered) - 1)))))
    return ordered[k]


def ms(seconds_val, digits=2):
    return None if seconds_val is None else round(seconds_val * 1000.0, digits)


def mib(byte_val, digits=1):
    return None if byte_val is None else round(byte_val / float(1 << 20), digits)


def _read_text(path):
    try:
        with open(path, errors="replace") as f:
            return f.read().strip()
    except OSError:
        return None


def _read_int(path):
    txt = _read_text(path)
    if txt is None or not txt:
        return None
    try:
        return int(txt.split()[0])
    except (ValueError, IndexError):
        return None


# ─── supervisor socket & log helpers ──────────────────────────────────────


class Sup:
    """JSON-lines client for couchmix-supervisor."""

    def __init__(self, path, timeout=20.0, sock=None):
        self.path = path
        self.sock = None
        self.events = []
        self.replies = []
        self.cv = threading.Condition()
        if sock is not None:
            self.sock = sock
            threading.Thread(target=self._read, args=(self.sock,), daemon=True).start()
        else:
            self.connect(timeout)

    def connect(self, timeout):
        deadline = time.monotonic() + timeout
        while True:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                sock.connect(self.path)
                self.sock = sock
                break
            except OSError:
                sock.close()
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.2)
        self.events = []
        self.replies = []
        threading.Thread(target=self._read, args=(self.sock,), daemon=True).start()

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def _read(self, sock):
        buf = b""
        while True:
            try:
                data = sock.recv(65536)
            except OSError:
                data = b""
            if not data:
                with self.cv:
                    self.events.append({"event": "disconnected", "t_recv": time.monotonic()})
                    self.cv.notify_all()
                return
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                msg["t_recv"] = time.monotonic()
                with self.cv:
                    (self.replies if "reply_to" in msg else self.events).append(msg)
                    self.cv.notify_all()

    def call(self, cmd, timeout=10.0, **kw):
        msg = {"cmd": cmd, "t": time.monotonic(), **kw}
        with self.cv:
            n = len(self.replies)
        self.sock.sendall((json.dumps(msg) + "\n").encode())
        deadline = time.monotonic() + timeout
        with self.cv:
            while True:
                for r in self.replies[n:]:
                    if r.get("reply_to") == cmd:
                        return r
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError(f"no reply to {cmd} within {timeout}s")
                self.cv.wait(left)

    def mark(self):
        with self.cv:
            return len(self.events)

    def wait(self, pred, since, timeout):
        deadline = time.monotonic() + timeout
        with self.cv:
            while True:
                for e in self.events[since:]:
                    if pred(e):
                        return e
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self.cv.wait(left)

    def wait_state(self, state, since, timeout=15.0):
        return self.wait(
            lambda e: e.get("event") == "state" and e.get("state") == state,
            since,
            timeout,
        )

    def wait_terminated(self, since, timeout=30.0):
        return self.wait(
            lambda e: e.get("event") in ("terminated", "disconnected"),
            since,
            timeout,
        )


def _read_records(path, since, start, out):
    try:
        with open(path, errors="replace") as f:
            if start <= os.fstat(f.fileno()).st_size:
                f.seek(start)
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("t", 0) >= since:
                    out.append(rec)
    except OSError:
        pass


def read_jsonl(path, since=0.0, start=0, inode=None):
    out = []
    try:
        cur = os.stat(path).st_ino
    except OSError:
        cur = None
    if inode is None or cur == inode:
        _read_records(path, since, start, out)
        return out
    try:
        if os.stat(path + ".1").st_ino == inode:
            _read_records(path + ".1", since, start, out)
    except OSError:
        pass
    _read_records(path, since, 0, out)
    return out


class Log:
    """Tail of a supervisor JSON-lines log across rotations."""

    def __init__(self, path):
        self.path = path
        try:
            st = os.stat(path)
            self.start, self.inode = st.st_size, st.st_ino
        except OSError:
            self.start, self.inode = 0, None

    def read(self, since=0.0):
        return read_jsonl(self.path, since, self.start, self.inode)


# ─── cart specs, manifest inspection & staging ────────────────────────────


def parse_cart_spec(spec):
    """Parse '<label>=<path.cmx>' (or '<path.cmx>' using stem as label)."""
    if "=" in spec:
        label, path = spec.split("=", 1)
        label = label.strip()
        path = path.strip()
    else:
        path = spec.strip()
        label = os.path.splitext(os.path.basename(path))[0]
    if not label or not path:
        raise ValueError(f"invalid --cart specification: {spec!r} (expected <label>=<path.cmx>)")
    return label, os.path.abspath(os.path.expanduser(path))


def inspect_cart(path, arg_prefix_override=None):
    """Inspect a .cmx archive or unpacked cart directory and infer engine/arg_prefix."""
    if not os.path.exists(path):
        raise FileNotFoundError(f"cart not found: {path}")

    build_meta = {}
    if os.path.isdir(path):
        man_path = os.path.join(path, "manifest.json")
        with open(man_path, "rb") as f:
            manifest = json.loads(f.read().decode("utf-8"))
        b_path = os.path.join(path, "gamebox-build.json")
        if os.path.isfile(b_path):
            with open(b_path, "rb") as f:
                build_meta = json.loads(f.read().decode("utf-8"))
        size_bytes = dir_bytes(path)
        digest = None
    else:
        with zipfile.ZipFile(path, "r") as zf:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            if "gamebox-build.json" in zf.namelist():
                try:
                    build_meta = json.loads(zf.read("gamebox-build.json").decode("utf-8"))
                except ValueError:
                    build_meta = {}
        size_bytes = os.path.getsize(path)
        digest = sha256_file(path)

    exec_argv = [str(x) for x in (manifest.get("exec") or [])]
    if not exec_argv:
        raise ValueError(f"{path}: manifest.json missing non-empty 'exec'")
    prog_lower = exec_argv[0].lower()
    joined_exec = " ".join(exec_argv).lower()

    build_engine = str(build_meta.get("engine") or manifest.get("engine") or "").lower()
    if (
        build_engine == "godot"
        or "godot" in prog_lower
        or "--rendering-method" in exec_argv
        or "godot" in build_meta
    ):
        engine = "godot"
    elif (
        build_engine == "defold"
        or "dmengine" in prog_lower
        or "defold" in prog_lower
        or "defold" in build_meta
    ):
        engine = "defold"
    else:
        engine = build_engine or "unknown"

    renderer = build_meta.get("renderer") or manifest.get("renderer")
    graphics_api = build_meta.get("graphics_api") or manifest.get("graphics_api")
    rendering_driver = None
    if "--rendering-driver" in exec_argv:
        d_idx = exec_argv.index("--rendering-driver")
        if d_idx + 1 < len(exec_argv):
            rendering_driver = exec_argv[d_idx + 1]

    if not renderer and "--rendering-method" in exec_argv:
        idx = exec_argv.index("--rendering-method")
        if idx + 1 < len(exec_argv):
            rm = exec_argv[idx + 1]
            if rm == "gl_compatibility":
                renderer = "compatibility_gl" if rendering_driver == "opengl3" else "compatibility"
            else:
                renderer = rm
    if not renderer and engine == "defold":
        if "vulkan" in joined_exec:
            renderer = "vulkan"
        elif "gles" in joined_exec or "opengles" in joined_exec:
            renderer = "opengl_es"
        else:
            renderer = "opengl"

    if not graphics_api:
        if rendering_driver == "opengl3_es" or renderer in ("compatibility", "compatibility_gles", "opengl_es", "opengles"):
            graphics_api = "gles"
        elif rendering_driver == "opengl3" or renderer in ("compatibility_gl", "opengl"):
            graphics_api = "opengl"
        elif renderer in ("mobile", "forward_plus", "vulkan"):
            graphics_api = "vulkan"

    if arg_prefix_override is not None:
        arg_prefix = list(arg_prefix_override)
    elif isinstance(build_meta.get("arg_prefix"), list):
        arg_prefix = [str(x) for x in build_meta["arg_prefix"]]
    elif isinstance(manifest.get("arg_prefix"), list):
        arg_prefix = [str(x) for x in manifest["arg_prefix"]]
    elif engine == "godot" and "--" not in exec_argv:
        arg_prefix = ["--"]
    else:
        arg_prefix = []

    save_cfg = manifest.get("save") or {}
    return {
        "path": path,
        "is_dir": os.path.isdir(path),
        "size_bytes": size_bytes,
        "sha256": digest,
        "name": manifest.get("name"),
        "version": manifest.get("version"),
        "runtime": manifest.get("runtime"),
        "save_max_bytes": save_cfg.get("max_bytes"),
        "exec": exec_argv,
        "engine": engine,
        "renderer": renderer,
        "graphics_api": graphics_api,
        "arg_prefix": arg_prefix,
        "build": build_meta,
    }


def unpack_cart_to_dir(src_path, dest_dir):
    """Unpack a .cmx archive or copy an unpacked tree into dest_dir with executable bits intact."""
    clear_directory(dest_dir)
    if os.path.isdir(src_path):
        shutil.copytree(src_path, dest_dir)
    else:
        os.makedirs(dest_dir, exist_ok=True)
        dest_real = os.path.realpath(dest_dir)
        with zipfile.ZipFile(src_path, "r") as zf:
            for zinfo in zf.infolist():
                if zinfo.is_dir():
                    continue
                rel = os.path.normpath(zinfo.filename).lstrip("/")
                if rel.startswith(".."):
                    raise ValueError(f"unsafe path in cart archive: {zinfo.filename!r}")
                target = os.path.join(dest_dir, rel)
                if not os.path.realpath(os.path.dirname(target)).startswith(dest_real):
                    raise ValueError(f"archive entry escapes destination: {zinfo.filename!r}")
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with zf.open(zinfo, "r") as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                unix_mode = (zinfo.external_attr >> 16) & 0o777
                if unix_mode:
                    os.chmod(target, unix_mode)

    man_path = os.path.join(dest_dir, "manifest.json")
    with open(man_path, "rb") as f:
        man = json.loads(f.read().decode("utf-8"))
    prog = os.path.join(dest_dir, man["exec"][0])
    if os.path.isfile(prog):
        st_mode = os.stat(prog).st_mode
        os.chmod(prog, st_mode | 0o755)


def build_cart_args(
    cart_info,
    workload,
    bench_mode,
    *,
    fixed_seconds=8.0,
    step_seconds=2.5,
    soak_seconds=180.0,
    entities=None,
    lighting=None,
    extra_args=(),
):
    """Translate a harness mode into the shared ENGINE_BENCH CLI flags."""
    if bench_mode not in VALID_MODES:
        raise ValueError(f"unsupported benchmark mode: {bench_mode!r}")
    if bench_mode == "warm_ramp":
        cart_mode = "ramp"
        vsync = "on"
    elif bench_mode == "warm_uncapped":
        cart_mode = "fixed"
        vsync = "off"
    else:
        cart_mode = "fixed"
        vsync = "on"

    flags = [
        f"--workload={workload}",
        f"--mode={cart_mode}",
        f"--vsync={vsync}",
    ]
    if cart_info.get("engine") == "defold" and vsync == "off":
        flags.extend([
            "--config=display.vsync=0",
            "--config=display.swap_interval=0",
        ])
    if cart_mode == "ramp":
        flags.append(f"--step-seconds={step_seconds:g}")
    else:
        dur = soak_seconds if bench_mode == "soak" else fixed_seconds
        flags.append(f"--duration={dur:g}")
        if entities is not None:
            flags.append(f"--entities={int(entities)}")
    if lighting:
        flags.append(f"--lighting={lighting}")
    flags.extend(str(a) for a in extra_args)
    return list(cart_info.get("arg_prefix") or []) + flags


def expected_run_seconds(bench_mode, workload, *, fixed_seconds=8.0, step_seconds=2.5, soak_seconds=180.0):
    if bench_mode == "soak":
        return float(soak_seconds)
    if bench_mode == "warm_ramp":
        n_steps = len(WORKLOAD_RAMP_STEPS.get(workload, WORKLOAD_RAMP_STEPS["sprite2d"]))
        return n_steps * (float(step_seconds) + STEP_SETTLE_S)
    return float(fixed_seconds)


# ─── ENGINE_BENCH stdout & supervisor .frames telemetry ───────────────────


def parse_engine_bench_line(line):
    """Parse one ENGINE_BENCH JSON stdout line, or return None if not a bench record."""
    if not isinstance(line, str):
        return None
    stripped = line.strip()
    if stripped.startswith(ENGINE_BENCH_PREFIX):
        payload = stripped[len(ENGINE_BENCH_PREFIX):]
    else:
        idx = stripped.find(ENGINE_BENCH_PREFIX + "{")
        if idx < 0:
            return None
        payload = stripped[idx + len(ENGINE_BENCH_PREFIX):]
    rec = json.loads(payload)
    if not isinstance(rec, dict) or "event" not in rec:
        raise ValueError("ENGINE_BENCH record missing 'event'")
    return rec


def parse_engine_bench_events(lines_or_text, host_mono_by_line=None):
    """Parse ENGINE_BENCH records from log lines or full log text."""
    if isinstance(lines_or_text, str):
        lines = lines_or_text.splitlines()
    else:
        lines = list(lines_or_text)
    host_mono_by_line = host_mono_by_line or {}

    ready = None
    steps = []
    step_summaries = []
    done = None
    all_events = []
    parse_errors = 0

    for idx, line in enumerate(lines):
        if ENGINE_BENCH_PREFIX not in line:
            continue
        try:
            rec = parse_engine_bench_line(line)
        except ValueError:
            parse_errors += 1
            continue
        if rec is None:
            continue
        entry = dict(rec)
        if idx in host_mono_by_line:
            entry["_host_mono_s"] = host_mono_by_line[idx]
        all_events.append(entry)
        ev = rec.get("event")
        if ev == "ready":
            ready = rec
        elif ev == "step":
            steps.append(rec)
        elif ev == "step_summary":
            step_summaries.append(rec)
        elif ev == "done":
            done = rec

    steps.sort(key=lambda r: r.get("step", 0))
    step_summaries.sort(key=lambda r: r.get("step", 0))
    return {
        "ready": ready,
        "steps": steps,
        "step_summaries": step_summaries,
        "done": done,
        "all_events": all_events,
        "parse_errors": parse_errors,
    }


class EngineLogTail:
    """Live tailer for a cart's stdout log that timestamps ENGINE_BENCH lines
    with host CLOCK_MONOTONIC as soon as they flush."""

    def __init__(self, path):
        self.path = path
        self.offset = 0
        self.lines = []
        self.host_mono_by_line = {}
        self.done_seen_mono = None

    def poll(self, stamp_mono=True):
        if not self.path or not os.path.isfile(self.path):
            return []
        try:
            size = os.path.getsize(self.path)
            if size < self.offset:
                # Supervisor cut_run_log truncated a huge log; keep what we already saw
                self.offset = size
                return []
            with open(self.path, "rb") as f:
                f.seek(self.offset)
                chunk = f.read()
        except OSError:
            return []
        end = chunk.rfind(b"\n") + 1
        if end <= 0:
            return []
        self.offset += end
        t_now = time.monotonic()
        added = []
        for raw_line in chunk[:end].splitlines():
            text = raw_line.decode("utf-8", "replace")
            line_idx = len(self.lines)
            self.lines.append(text)
            if ENGINE_BENCH_PREFIX in text:
                if stamp_mono:
                    self.host_mono_by_line[line_idx] = t_now
                try:
                    rec = parse_engine_bench_line(text)
                    if rec is not None:
                        if rec.get("event") == "done" and self.done_seen_mono is None:
                            self.done_seen_mono = t_now
                        added.append(rec)
                except ValueError:
                    pass
        return added

    def parsed(self):
        self.poll(stamp_mono=False)
        return parse_engine_bench_events(self.lines, self.host_mono_by_line)


def read_frames(path):
    """Read supervisor .frames ('<frame> <us>' or 'F <frame> <us>') as [(frame, mono_s)]."""
    out = []
    if not path:
        return out
    try:
        with open(path, errors="replace") as f:
            for line in f:
                p = line.split()
                if len(p) == 3 and p[0] == "F":
                    p = p[1:]
                if len(p) == 2 and p[0].isdigit() and p[1].isdigit():
                    out.append((int(p[0]), int(p[1]) / 1e6))
    except OSError:
        pass
    return out


def frame_stats(frames, skip_s=0.0):
    """Compute presentation FPS and frame-time percentiles from [(frame, mono_s)]."""
    if len(frames) < 3:
        return None
    t0 = frames[0][1] + max(0.0, float(skip_s))
    fr = [f for f in frames if f[1] >= t0 - 1e-9]
    if len(fr) < 3:
        return None
    dts = [b[1] - a[1] for a, b in zip(fr, fr[1:]) if b[1] >= a[1]]
    span = fr[-1][1] - fr[0][1]
    if not dts or span <= 0:
        return None
    return {
        "frames": len(fr),
        "seconds": round(span, 3),
        "fps": round((len(fr) - 1) / span, 2),
        "frame_ms_min": ms(min(dts)),
        "frame_ms_avg": ms(sum(dts) / len(dts)),
        "frame_ms_p50": ms(pct(dts, 50)),
        "frame_ms_p95": ms(pct(dts, 95)),
        "frame_ms_p99": ms(pct(dts, 99)),
        "frame_ms_max": ms(max(dts)),
        "over_16_8ms": sum(1 for d in dts if d > 0.0168),
        "over_20ms": sum(1 for d in dts if d > 0.0200),
    }


def _infer_engine_to_mono_offset(frames, parsed_bench):
    """Return additive offset_s mapping (engine_time_ms / 1000.0) -> CLOCK_MONOTONIC s."""
    all_events = parsed_bench.get("all_events") or []
    live_pairs = [
        ev["_host_mono_s"] - (ev["time_ms"] / 1000.0)
        for ev in all_events
        if isinstance(ev.get("time_ms"), (int, float)) and isinstance(ev.get("_host_mono_s"), (int, float))
    ]
    if live_pairs:
        # Host observation happens just after stdout flush (delay >= 0), so min
        # is the tightest estimate of the cart's emission instant.
        return min(live_pairs)
    if not frames:
        return None
    done = parsed_bench.get("done")
    if isinstance(done, dict) and isinstance(done.get("time_ms"), (int, float)):
        return frames[-1][1] - (done["time_ms"] / 1000.0)
    summaries = parsed_bench.get("step_summaries") or []
    if summaries and isinstance(summaries[-1].get("time_ms"), (int, float)):
        return frames[-1][1] - (summaries[-1]["time_ms"] / 1000.0)
    ready = parsed_bench.get("ready")
    if isinstance(ready, dict) and isinstance(ready.get("time_ms"), (int, float)):
        return frames[0][1] - (ready["time_ms"] / 1000.0)
    steps = parsed_bench.get("steps") or []
    if steps and isinstance(steps[0].get("time_ms"), (int, float)):
        return frames[0][1] - (steps[0]["time_ms"] / 1000.0)
    return None


def slice_frames_by_steps(frames, parsed_bench, settle_s=STEP_SETTLE_S):
    """Slice supervisor .frames across ENGINE_BENCH step windows so presentation
    FPS/p95 per entity step is measured independently of engine _process/update delta."""
    steps_by_idx = {s["step"]: s for s in (parsed_bench.get("steps") or []) if "step" in s}
    summaries_by_idx = {s["step"]: s for s in (parsed_bench.get("step_summaries") or []) if "step" in s}
    step_indices = sorted(set(steps_by_idx) | set(summaries_by_idx))
    if not step_indices:
        return []

    offset_s = _infer_engine_to_mono_offset(frames, parsed_bench)
    ordered_steps = [steps_by_idx.get(i) for i in step_indices]
    out = []

    for pos, step_idx in enumerate(step_indices):
        step_ev = steps_by_idx.get(step_idx)
        sum_ev = summaries_by_idx.get(step_idx)
        entities = (
            sum_ev.get("entities")
            if isinstance(sum_ev, dict) and sum_ev.get("entities") is not None
            else (step_ev.get("entities") if isinstance(step_ev, dict) else None)
        )
        workload = (
            (sum_ev or {}).get("workload")
            or (step_ev or {}).get("workload")
        )

        start_eng_s = None
        end_eng_s = None
        if isinstance(sum_ev, dict) and isinstance(sum_ev.get("time_ms"), (int, float)):
            end_eng_s = sum_ev["time_ms"] / 1000.0
            if isinstance(sum_ev.get("duration_s"), (int, float)) and sum_ev["duration_s"] > 0:
                start_eng_s = end_eng_s - float(sum_ev["duration_s"])
        if start_eng_s is None and isinstance(step_ev, dict) and isinstance(step_ev.get("time_ms"), (int, float)):
            start_eng_s = (step_ev["time_ms"] / 1000.0) + float(settle_s)
        if end_eng_s is None:
            next_step = ordered_steps[pos + 1] if pos + 1 < len(ordered_steps) else None
            done_ev = parsed_bench.get("done")
            if isinstance(next_step, dict) and isinstance(next_step.get("time_ms"), (int, float)):
                end_eng_s = next_step["time_ms"] / 1000.0
            elif isinstance(done_ev, dict) and isinstance(done_ev.get("time_ms"), (int, float)):
                end_eng_s = done_ev["time_ms"] / 1000.0

        pres_stats = None
        win_mono = None
        if offset_s is not None and start_eng_s is not None and end_eng_s is not None and end_eng_s > start_eng_s:
            if isinstance(step_ev, dict) and isinstance(step_ev.get("time_ms"), (int, float)):
                start_eng_s = max(start_eng_s, step_ev["time_ms"] / 1000.0)
            w0 = start_eng_s + offset_s
            w1 = end_eng_s + offset_s
            win_mono = [round(w0, 4), round(w1, 4)]
            sliced = [fr for fr in frames if (w0 - 1e-6) <= fr[1] <= (w1 + 1e-6)]
            pres_stats = frame_stats(sliced, skip_s=0.0)

        engine_metrics = None
        if isinstance(sum_ev, dict):
            engine_metrics = {
                k: sum_ev.get(k)
                for k in (
                    "duration_s",
                    "frames",
                    "fps",
                    "frame_ms_p50",
                    "frame_ms_p95",
                    "frame_ms_p99",
                    "frame_ms_max",
                    "over_16_8ms",
                    "over_20ms",
                )
            }

        out.append({
            "step": step_idx,
            "workload": workload,
            "entities": entities,
            "window_mono_s": win_mono,
            "engine": engine_metrics,
            "presentation": pres_stats,
        })
    return out


def compute_knee_60fps(steps, *, source=None, fps_min=KNEE_FPS_MIN, p95_max_ms=KNEE_P95_MAX_MS):
    """Compute highest entities step where fps >= 58.0 and frame_ms_p95 <= 17.5.

    Accepts either flat step dicts ({entities, fps, frame_ms_p95}) or combined
    step dicts from slice_frames_by_steps with source='presentation'|'engine'.
    """
    normalized = []
    for item in steps or ():
        if not isinstance(item, dict):
            continue
        metrics = item.get(source) if source else item
        if not isinstance(metrics, dict):
            continue
        entities = item.get("entities") if item.get("entities") is not None else metrics.get("entities")
        fps = metrics.get("fps")
        p95 = metrics.get("frame_ms_p95")
        if isinstance(entities, (int, float)) and isinstance(fps, (int, float)) and isinstance(p95, (int, float)):
            normalized.append({
                "step": item.get("step", len(normalized)),
                "entities": int(entities),
                "fps": float(fps),
                "frame_ms_p95": float(p95),
            })

    normalized.sort(key=lambda s: (s["entities"], s["step"]))
    if not normalized:
        return {
            "knee_60fps_entities": None,
            "status": "no_steps",
            "step0_missed_60fps": False,
            "highest_step_holds_60fps": False,
            "min_entities_tested": None,
            "max_entities_tested": None,
            "note": "no valid step metrics recorded",
        }

    def holds_60(s):
        return s["fps"] >= fps_min and s["frame_ms_p95"] <= p95_max_ms

    passing = [s for s in normalized if holds_60(s)]
    step0 = normalized[0]
    top = normalized[-1]
    step0_ok = holds_60(step0)
    top_ok = holds_60(top)

    if not passing:
        return {
            "knee_60fps_entities": 0,
            "status": "below_min_step",
            "step0_missed_60fps": True,
            "highest_step_holds_60fps": False,
            "min_entities_tested": step0["entities"],
            "max_entities_tested": top["entities"],
            "note": (
                f"even step 0 ({step0['entities']} entities) missed 60 FPS "
                f"({step0['fps']:.1f} fps, p95 {step0['frame_ms_p95']:.2f} ms)"
            ),
        }

    knee_entities = max(s["entities"] for s in passing)
    if top_ok and step0_ok:
        status = "above_max_step"
        note = (
            f"highest step ({top['entities']} entities) still holds 60 FPS "
            f"({top['fps']:.1f} fps, p95 {top['frame_ms_p95']:.2f} ms)"
        )
    elif not step0_ok:
        status = "found"
        note = (
            f"{knee_entities} entities (note: step 0 at {step0['entities']} entities dipped to "
            f"{step0['fps']:.1f} fps / p95 {step0['frame_ms_p95']:.2f} ms)"
        )
    else:
        status = "found"
        note = f"{knee_entities} entities held 60 FPS before dropping below threshold"

    return {
        "knee_60fps_entities": knee_entities,
        "status": status,
        "step0_missed_60fps": not step0_ok,
        "highest_step_holds_60fps": top_ok,
        "min_entities_tested": step0["entities"],
        "max_entities_tested": top["entities"],
        "note": note,
    }


def compute_soak_drift(frames, window_s=30.0, skip_s=2.0):
    """Compare early vs late presentation FPS/p95 across a soak run."""
    if len(frames) < 10:
        return None
    t_start = frames[0][1] + skip_s
    t_end = frames[-1][1]
    span = t_end - t_start
    if span <= 4.0:
        return None
    w = min(float(window_s), span / 2.0)
    early = [f for f in frames if t_start <= f[1] <= t_start + w]
    late = [f for f in frames if t_end - w <= f[1] <= t_end]
    es = frame_stats(early, skip_s=0.0)
    ls = frame_stats(late, skip_s=0.0)
    if not es or not ls or not es["fps"]:
        return None
    drift_pct = round((ls["fps"] - es["fps"]) / es["fps"] * 100.0, 2)
    return {
        "window_s": round(w, 1),
        "early_fps": es["fps"],
        "late_fps": ls["fps"],
        "fps_drift_pct": drift_pct,
        "early_p95_ms": es["frame_ms_p95"],
        "late_p95_ms": ls["frame_ms_p95"],
    }


# ─── hardware, display & process telemetry ────────────────────────────────


def detect_board(root="/", release_path=None, dt_compatible_path=None):
    """Detect 'rock5c', 'pi5', or 'unknown' from /etc/couchmix-release or device-tree."""
    rel = release_path or os.path.join(root, "etc", "couchmix-release")
    compat_file = dt_compatible_path or os.path.join(root, "proc", "device-tree", "compatible")

    try:
        with open(rel, errors="replace") as f:
            for line in f:
                if line.startswith("BOARD="):
                    val = line.partition("=")[2].strip().strip("\"'")
                    if val in ("rock5c", "pi5"):
                        return val
    except OSError:
        pass

    try:
        with open(compat_file, "rb") as f:
            compat = f.read(512).replace(b"\x00", b" ").decode("utf-8", "replace").lower()
        if "radxa,rock-5c" in compat or "rockchip,rk3588" in compat or "rockchip,rk3582" in compat:
            return "rock5c"
        if "raspberrypi,5-model-b" in compat or "raspberrypi," in compat:
            return "pi5"
    except OSError:
        pass

    return "unknown"


def read_board_model(root="/"):
    model_file = os.path.join(root, "proc", "device-tree", "model")
    try:
        with open(model_file, "rb") as f:
            return f.read(256).replace(b"\x00", b"").decode("utf-8", "replace").strip() or None
    except OSError:
        return None


def read_meminfo_bytes(root="/"):
    meminfo = os.path.join(root, "proc", "meminfo")
    fields = {}
    try:
        with open(meminfo, errors="replace") as f:
            for line in f:
                for key in ("MemTotal:", "MemAvailable:", "CmaTotal:", "SwapTotal:"):
                    if line.startswith(key):
                        fields[key[:-1]] = int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return fields


def read_ram_total_bytes(root="/"):
    return read_meminfo_bytes(root=root).get("MemTotal")


def detect_mesa_version():
    for pkg in ("libegl-mesa0", "mesa-vulkan-drivers", "libgl1-mesa-dri"):
        if shutil.which("dpkg-query"):
            try:
                r = subprocess.run(
                    ["dpkg-query", "-W", "-f=${Version}", pkg],
                    capture_output=True,
                    text=True,
                    timeout=3,
                )
                if r.returncode == 0 and r.stdout.strip():
                    return r.stdout.strip()
            except (OSError, subprocess.SubprocessError):
                pass
    return None


def parse_wlr_randr(text):
    """Parse `wlr-randr` stdout into a list of display outputs with active mode & scale."""
    if not text:
        return []
    outputs = []
    current = None
    in_modes = False

    header_re = re.compile(r'^(\S+)\s+"([^"]*)"')
    mode_re = re.compile(r"^\s*(\d+)x(\d+)\s+px,\s+([\d.]+)\s+Hz\s*(?:\(([^)]*)\))?")
    scale_re = re.compile(r"^\s*Scale:\s*([\d.]+)")
    enabled_re = re.compile(r"^\s*Enabled:\s*(\S+)")

    for raw in text.splitlines():
        if not raw.strip():
            continue
        if not raw[0].isspace():
            m = header_re.match(raw)
            name = m.group(1) if m else raw.split()[0]
            desc = m.group(2) if m else ""
            current = {
                "name": name,
                "description": desc,
                "enabled": True,
                "mode": None,
                "width": None,
                "height": None,
                "refresh_hz": None,
                "scale": 1.0,
                "logical_size": None,
            }
            outputs.append(current)
            in_modes = False
            continue
        if current is None:
            continue
        stripped = raw.strip()
        m_en = enabled_re.match(raw)
        if m_en:
            current["enabled"] = m_en.group(1).lower() == "yes"
            in_modes = False
            continue
        if stripped == "Modes:":
            in_modes = True
            continue
        m_scale = scale_re.match(raw)
        if m_scale:
            try:
                current["scale"] = float(m_scale.group(1))
            except ValueError:
                pass
            in_modes = False
            continue
        if in_modes:
            m_mode = mode_re.match(raw)
            if m_mode:
                flags = (m_mode.group(4) or "").lower()
                if "current" in flags or current["mode"] is None and "preferred" in flags:
                    w, h = int(m_mode.group(1)), int(m_mode.group(2))
                    hz = round(float(m_mode.group(3)), 2)
                    if "current" in flags or current["mode"] is None:
                        current["width"] = w
                        current["height"] = h
                        current["refresh_hz"] = hz
                        current["mode"] = f"{w}x{h}@{hz:.2f}Hz"
                continue
            if not raw.startswith("    "):
                in_modes = False

    for out in outputs:
        if out["width"] and out["height"] and out["scale"] and out["scale"] > 0:
            out["logical_size"] = [
                int(round(out["width"] / out["scale"])),
                int(round(out["height"] / out["scale"])),
            ]
    return outputs


def query_display_outputs():
    if not shutil.which("wlr-randr"):
        return []
    try:
        r = subprocess.run(
            ["wlr-randr"],
            env=console_env(),
            capture_output=True,
            text=True,
            timeout=5,
        )
        if r.returncode == 0:
            return parse_wlr_randr(r.stdout)
    except (OSError, subprocess.SubprocessError):
        pass
    return []


def _policy_sort_key(name):
    m = re.search(r"(\d+)$", name)
    return (int(m.group(1)) if m else 999, name)


def _cpu_cluster_hint(board, policy_name, related_cpus):
    if board == "rock5c":
        if policy_name == "policy0":
            return "Cortex-A55"
        if policy_name in ("policy4", "policy6"):
            return "Cortex-A76"
    elif board == "pi5" and policy_name == "policy0":
        return "Cortex-A76"
    return None


def _discover_gpu_devfreq_dirs(root="/"):
    """Locate GPU devfreq sysfs directories on ROCK 5C (panthor) and Pi 5 (v3d)."""
    patterns = [
        os.path.join(root, "sys", "class", "devfreq", "*gpu*"),
        os.path.join(root, "sys", "class", "devfreq", "*panthor*"),
        os.path.join(root, "sys", "class", "devfreq", "*mali*"),
        os.path.join(root, "sys", "devices", "platform", "axi", "*.gpu", "devfreq", "*"),
        os.path.join(root, "sys", "devices", "platform", "soc", "*.gpu*", "devfreq", "*"),
    ]
    found = []
    seen_real = set()
    for pat in patterns:
        for match in sorted(glob.glob(pat)):
            if not os.path.isdir(match):
                continue
            real = os.path.realpath(match)
            if real in seen_real:
                continue
            seen_real.add(real)
            found.append(match)
    return found


def _discover_dmc_devfreq_dirs(root="/"):
    """Locate LPDDR memory controller (DMC) devfreq directories (e.g. /sys/class/devfreq/dmc on ROCK 5C)."""
    found = []
    seen_real = set()
    for match in sorted(glob.glob(os.path.join(root, "sys", "class", "devfreq", "*dmc*"))):
        if not os.path.isdir(match):
            continue
        real = os.path.realpath(match)
        if real not in seen_real:
            seen_real.add(real)
            found.append(match)
    return found


def _freq_hz_to_mhz(raw_val):
    if raw_val is None or raw_val <= 0:
        return None
    # Linux devfreq uses Hz (e.g. 800000000), while cpufreq uses kHz (e.g. 2400000).
    if raw_val >= 10_000_000:
        return round(raw_val / 1e6, 2)
    return round(raw_val / 1e3, 2)


def parse_devfreq_load(raw_text):
    """Parse devfreq load strings like '74@800000000Hz', '74%', or '74' -> float %."""
    if raw_text is None:
        return None
    s = str(raw_text).strip()
    if not s:
        return None
    head = s.split("@", 1)[0].rstrip("%").strip()
    try:
        val = float(head)
    except ValueError:
        return None
    if not math.isfinite(val) or val < 0:
        return None
    return round(val, 2)


def _read_gpu_devfreq(devfreq_dir):
    cur_raw = _read_int(os.path.join(devfreq_dir, "cur_freq"))
    if cur_raw is None:
        cur_raw = _read_int(os.path.join(devfreq_dir, "target_freq"))
    min_raw = _read_int(os.path.join(devfreq_dir, "min_freq"))
    max_raw = _read_int(os.path.join(devfreq_dir, "max_freq"))
    gov = _read_text(os.path.join(devfreq_dir, "governor"))

    load_pct = None
    for rel in ("load", "utilization", "gpu_busy_percent", os.path.join("device", "utilization"),
                os.path.join("device", "gpu_busy_percent")):
        cand = _read_text(os.path.join(devfreq_dir, rel))
        load_pct = parse_devfreq_load(cand)
        if load_pct is not None:
            break

    return {
        "node": os.path.basename(devfreq_dir),
        "governor": gov,
        "mhz": _freq_hz_to_mhz(cur_raw),
        "min_mhz": _freq_hz_to_mhz(min_raw),
        "max_mhz": _freq_hz_to_mhz(max_raw),
        "load_pct": load_pct,
    }


def _detect_throttling(root="/"):
    thermal_root = os.path.join(root, "sys", "class", "thermal")
    cpufreq_root = os.path.join(root, "sys", "devices", "system", "cpu", "cpufreq")
    seen = False

    if os.path.isdir(thermal_root):
        for entry in sorted(os.listdir(thermal_root)):
            if not entry.startswith("cooling_device"):
                continue
            cdir = os.path.join(thermal_root, entry)
            ctype = (_read_text(os.path.join(cdir, "type")) or "").lower()
            if not ctype or "fan" in ctype or not any(k in ctype for k in PASSIVE_COOLING_TYPES):
                continue
            cur = _read_int(os.path.join(cdir, "cur_state"))
            if cur is not None:
                seen = True
                if cur > 0:
                    return True

    if os.path.isdir(cpufreq_root):
        for entry in sorted(os.listdir(cpufreq_root)):
            if not entry.startswith("policy"):
                continue
            pdir = os.path.join(cpufreq_root, entry)
            smax = _read_int(os.path.join(pdir, "scaling_max_freq"))
            cmax = _read_int(os.path.join(pdir, "cpuinfo_max_freq"))
            if smax is not None and cmax is not None and cmax > 0:
                seen = True
                if smax < cmax:
                    return True

    if os.path.abspath(root) == "/" and shutil.which("vcgencmd"):
        try:
            r = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=2)
            if r.returncode == 0 and "=" in r.stdout:
                flags = int(r.stdout.strip().split("=", 1)[1], 16)
                seen = True
                # Low bits 0..3 indicate currently active undervoltage / freq cap / throttling
                if flags & 0xF:
                    return True
        except (OSError, ValueError, subprocess.SubprocessError):
            pass

    return False if seen else None


def sample_hardware_once(root="/", board=None):
    """Take one snapshot of CPU policy clocks/governors, GPU devfreq, and SoC thermal zones."""
    resolved_board = board or detect_board(root=root)
    cpufreq_root = os.path.join(root, "sys", "devices", "system", "cpu", "cpufreq")
    cpu_policies = {}
    if os.path.isdir(cpufreq_root):
        policies = sorted(
            (e for e in os.listdir(cpufreq_root) if e.startswith("policy")),
            key=_policy_sort_key,
        )
        for pol in policies:
            pdir = os.path.join(cpufreq_root, pol)
            cur_khz = _read_int(os.path.join(pdir, "scaling_cur_freq"))
            if cur_khz is None:
                cur_khz = _read_int(os.path.join(pdir, "cpuinfo_cur_freq"))
            max_khz = _read_int(os.path.join(pdir, "cpuinfo_max_freq"))
            min_khz = _read_int(os.path.join(pdir, "cpuinfo_min_freq"))
            gov = _read_text(os.path.join(pdir, "scaling_governor"))
            cpus = _read_text(os.path.join(pdir, "related_cpus")) or _read_text(
                os.path.join(pdir, "affected_cpus")
            )
            cpu_policies[pol] = {
                "governor": gov,
                "cpus": cpus,
                "cluster": _cpu_cluster_hint(resolved_board, pol, cpus),
                "mhz": round(cur_khz / 1000.0, 2) if cur_khz is not None else None,
                "min_mhz": round(min_khz / 1000.0, 2) if min_khz is not None else None,
                "max_mhz": round(max_khz / 1000.0, 2) if max_khz is not None else None,
            }

    gpu_dirs = _discover_gpu_devfreq_dirs(root=root)
    gpu = _read_gpu_devfreq(gpu_dirs[0]) if gpu_dirs else None
    dmc_dirs = _discover_dmc_devfreq_dirs(root=root)
    dmc = _read_gpu_devfreq(dmc_dirs[0]) if dmc_dirs else None

    thermal_root = os.path.join(root, "sys", "class", "thermal")
    zones = {}
    if os.path.isdir(thermal_root):
        zone_names = sorted(
            (e for e in os.listdir(thermal_root) if e.startswith("thermal_zone")),
            key=_policy_sort_key,
        )
        for zname in zone_names:
            zdir = os.path.join(thermal_root, zname)
            raw_temp = _read_int(os.path.join(zdir, "temp"))
            if raw_temp is None or raw_temp <= 0:
                continue
            ztype = _read_text(os.path.join(zdir, "type")) or zname
            zones[ztype] = round(raw_temp / 1000.0, 2)

    throttled = _detect_throttling(root=root)
    max_temp_c = max(zones.values()) if zones else None

    return {
        "t_mono": round(time.monotonic(), 3),
        "board": resolved_board,
        "cpu_policies": cpu_policies,
        "gpu": gpu,
        "dmc": dmc,
        "thermal_zones_c": zones,
        "temp_max_c": max_temp_c,
        "throttled": throttled,
    }


def summarize_hardware_samples(samples):
    """Aggregate 1 Hz hardware telemetry snapshots into min/avg/max & thermal deltas."""
    if not samples:
        return None

    policy_names = []
    for s in samples:
        for p in (s.get("cpu_policies") or {}):
            if p not in policy_names:
                policy_names.append(p)
    policy_names.sort(key=_policy_sort_key)

    cpu_summary = {}
    for pol in policy_names:
        mhz_vals = [
            s["cpu_policies"][pol]["mhz"]
            for s in samples
            if pol in (s.get("cpu_policies") or {}) and isinstance(s["cpu_policies"][pol].get("mhz"), (int, float))
        ]
        first_meta = next(
            (s["cpu_policies"][pol] for s in samples if pol in (s.get("cpu_policies") or {})),
            {},
        )
        govs = sorted({
            s["cpu_policies"][pol]["governor"]
            for s in samples
            if pol in (s.get("cpu_policies") or {}) and s["cpu_policies"][pol].get("governor")
        })
        cpu_summary[pol] = {
            "cpus": first_meta.get("cpus"),
            "cluster": first_meta.get("cluster"),
            "governor": govs[0] if len(govs) == 1 else ("/".join(govs) if govs else None),
            "hw_max_mhz": first_meta.get("max_mhz"),
            "mhz_min": round(min(mhz_vals), 1) if mhz_vals else None,
            "mhz_avg": round(statistics.mean(mhz_vals), 1) if mhz_vals else None,
            "mhz_max": round(max(mhz_vals), 1) if mhz_vals else None,
        }

    def _agg_devfreq(dev_samples):
        if not dev_samples:
            return None
        d_mhz = [g["mhz"] for g in dev_samples if isinstance(g.get("mhz"), (int, float))]
        d_load = [g["load_pct"] for g in dev_samples if isinstance(g.get("load_pct"), (int, float))]
        govs = sorted({g["governor"] for g in dev_samples if g.get("governor")})
        return {
            "node": dev_samples[0].get("node"),
            "governor": govs[0] if len(govs) == 1 else ("/".join(govs) if govs else None),
            "hw_max_mhz": dev_samples[0].get("max_mhz"),
            "mhz_min": round(min(d_mhz), 1) if d_mhz else None,
            "mhz_avg": round(statistics.mean(d_mhz), 1) if d_mhz else None,
            "mhz_max": round(max(d_mhz), 1) if d_mhz else None,
            "load_pct_avg": round(statistics.mean(d_load), 1) if d_load else None,
            "load_pct_max": round(max(d_load), 1) if d_load else None,
        }

    gpu_summary = _agg_devfreq([s["gpu"] for s in samples if isinstance(s.get("gpu"), dict)])
    dmc_summary = _agg_devfreq([s["dmc"] for s in samples if isinstance(s.get("dmc"), dict)])

    zone_names = []
    for s in samples:
        for z in (s.get("thermal_zones_c") or {}):
            if z not in zone_names:
                zone_names.append(z)

    zones_summary = {}
    for z in zone_names:
        z_vals = [
            s["thermal_zones_c"][z]
            for s in samples
            if z in (s.get("thermal_zones_c") or {}) and isinstance(s["thermal_zones_c"][z], (int, float))
        ]
        if z_vals:
            zones_summary[z] = {
                "c_start": round(z_vals[0], 2),
                "c_min": round(min(z_vals), 2),
                "c_avg": round(statistics.mean(z_vals), 2),
                "c_max": round(max(z_vals), 2),
                "c_end": round(z_vals[-1], 2),
                "c_delta": round(z_vals[-1] - z_vals[0], 2),
            }

    peak_series = [s["temp_max_c"] for s in samples if isinstance(s.get("temp_max_c"), (int, float))]
    throttled_count = sum(1 for s in samples if s.get("throttled") is True)

    return {
        "samples": len(samples),
        "cpu_policies": cpu_summary,
        "gpu": gpu_summary,
        "dmc": dmc_summary,
        "thermal_zones": zones_summary,
        "temp_c_start": round(peak_series[0], 2) if peak_series else None,
        "temp_c_avg": round(statistics.mean(peak_series), 2) if peak_series else None,
        "temp_c_max": round(max(peak_series), 2) if peak_series else None,
        "temp_c_end": round(peak_series[-1], 2) if peak_series else None,
        "temp_c_delta": round(peak_series[-1] - peak_series[0], 2) if peak_series else None,
        "throttled_any": throttled_count > 0,
        "throttled_samples": throttled_count,
    }


def collect_system_profile(
    root="/",
    *,
    wlr_randr_text=None,
    mesa_version=None,
    kernel_release=None,
):
    """Collect static board, kernel, Mesa, RAM, display, CPU policy, GPU, and thermal profile."""
    board = detect_board(root=root)
    model = read_board_model(root=root)
    mem_fields = read_meminfo_bytes(root=root)
    ram_bytes = mem_fields.get("MemTotal")
    snap = sample_hardware_once(root=root, board=board)
    displays = (
        parse_wlr_randr(wlr_randr_text)
        if wlr_randr_text is not None
        else (query_display_outputs() if os.path.abspath(root) == "/" else [])
    )
    active_displays = [d for d in displays if d.get("enabled", True)]
    primary_display = active_displays[0] if active_displays else (displays[0] if displays else None)

    return {
        "board": board,
        "board_model": model,
        "hostname": socket.gethostname(),
        "arch": platform.machine(),
        "kernel": kernel_release or platform.release(),
        "mesa_version": mesa_version if mesa_version is not None else (
            detect_mesa_version() if os.path.abspath(root) == "/" else None
        ),
        "ram_total_bytes": ram_bytes,
        "ram_total_mb": mib(ram_bytes),
        "mem_available_mb": mib(mem_fields.get("MemAvailable")),
        "cma_total_mb": mib(mem_fields.get("CmaTotal")),
        "swap_total_mb": mib(mem_fields.get("SwapTotal")),
        "display_outputs": displays,
        "active_display": primary_display,
        "idle_snapshot": snap,
    }


class HardwareSampler:
    """Background 1 Hz hardware & process RSS/VmHWM sampler for a single benchmark cell."""

    def __init__(self, interval_s=1.0, root="/", board=None):
        self.interval_s = float(interval_s)
        self.root = root
        self.board = board or detect_board(root=root)
        self.samples = []
        self.proc_vmhwm_bytes = None
        self.proc_threads_peak = None
        self._game_pid = None
        self._stop = threading.Event()
        self._thread = None

    def set_game_pid(self, pid):
        if isinstance(pid, int) and pid > 0:
            self._game_pid = pid

    def _sample_proc(self):
        pid = self._game_pid
        if not pid:
            return
        status_path = os.path.join(self.root, "proc", str(pid), "status")
        try:
            with open(status_path, errors="replace") as f:
                for line in f:
                    if line.startswith("VmHWM:"):
                        kb = int(line.split()[1])
                        self.proc_vmhwm_bytes = max(self.proc_vmhwm_bytes or 0, kb * 1024)
                    elif line.startswith("VmRSS:"):
                        kb = int(line.split()[1])
                        self.proc_vmhwm_bytes = max(self.proc_vmhwm_bytes or 0, kb * 1024)
                    elif line.startswith("Threads:"):
                        th = int(line.split()[1])
                        self.proc_threads_peak = max(self.proc_threads_peak or 0, th)
        except (OSError, ValueError, IndexError):
            pass

    def _loop(self):
        while not self._stop.is_set():
            t0 = time.monotonic()
            self.samples.append(sample_hardware_once(root=self.root, board=self.board))
            self._sample_proc()
            elapsed = time.monotonic() - t0
            self._stop.wait(max(0.05, self.interval_s - elapsed))

    def start(self):
        self._thread = threading.Thread(target=self._loop, daemon=True, name="sbc-hw-sampler")
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
        self._sample_proc()
        if not self.samples:
            self.samples.append(sample_hardware_once(root=self.root, board=self.board))
        return summarize_hardware_samples(self.samples)


# ─── live benchmark runner ────────────────────────────────────────────────


class BenchRunner:
    def __init__(self, args):
        self.args = args
        self.results_dir = os.path.abspath(os.path.expanduser(args.results))
        self.carts_dir = os.path.abspath(os.path.expanduser(args.carts_dir))
        self.saves_dir = os.path.abspath(os.path.expanduser(args.saves_dir))
        self.caches_dir = os.path.abspath(
            os.path.expanduser(
                args.caches_dir
                or os.path.join(os.path.dirname(self.saves_dir), "caches")
            )
        )
        self.out_dir = os.path.abspath(
            os.path.expanduser(
                args.out_dir
                or os.path.join(self.results_dir, "sbc-bench-" + time.strftime("%Y%m%d-%H%M%S"))
            )
        )
        self.raw_dir = os.path.join(self.out_dir, "raw")
        os.makedirs(self.raw_dir, exist_ok=True)
        os.makedirs(self.carts_dir, exist_ok=True)

        self.sup_log = Log(os.path.join(self.results_dir, "events.jsonl"))
        self.sup = Sup(os.path.expanduser(args.socket))
        self.system_profile = collect_system_profile()
        self.staged_dirs = []
        self.warmed_workloads = set()
        self.cold_attempted_workloads = set()
        self.prewarm_attempted_workloads = set()

    def close(self):
        try:
            self.ensure_idle()
        except Exception:  # noqa: BLE001
            pass
        if not self.args.keep_installed:
            for d in self.staged_dirs:
                clear_directory(d)
            try:
                self.sup.call("carts_changed")
            except Exception:  # noqa: BLE001
                pass
        self.sup.close()

    def sup_events(self, since=0.0):
        try:
            self.sup.call("sync_log", timeout=5.0)
        except (OSError, TimeoutError):
            pass
        return self.sup_log.read(since)

    def ensure_idle(self):
        st = self.sup.call("status")
        if st.get("state") != "idle":
            m = self.sup.mark()
            self.sup.call("force_quit")
            self.sup.wait_state("idle", m, timeout=15.0)

    def active_profile(self):
        st = self.sup.call("status")
        return st.get("profile") or "default"

    def stage_cart(self, label, src_path, prefix_override=None):
        info = inspect_cart(src_path, arg_prefix_override=prefix_override)
        slug = safe_slug(label)
        cart_name = f"sbc-{slug}"
        dest = os.path.join(self.carts_dir, cart_name)
        unpack_cart_to_dir(src_path, dest)
        self.staged_dirs.append(dest)
        self.sup.call("reset_failures", cart=cart_name)
        self.sup.call("carts_changed")
        info["label"] = label
        info["slug"] = slug
        info["dev_cart"] = cart_name
        info["staged_dir"] = dest
        return info

    def cart_state_dirs(self, cart_info):
        profile = self.active_profile()
        stem = cart_info["dev_cart"]
        save_dir = os.path.join(self.saves_dir, profile, f"dev-{stem}")
        cache_dir = os.path.join(self.caches_dir, f"dev-{stem}")
        return save_dir, cache_dir

    def _prewarm_cart(self, cart_info, workload):
        """Short 2s launch to populate Mesa & engine shader caches when a warm_*
        mode is requested without a preceding cold run."""
        self.ensure_idle()
        self.sup.call("reset_failures", cart=cart_info["dev_cart"])
        warm_args = build_cart_args(
            cart_info,
            workload,
            "warm_fixed",
            fixed_seconds=2.0,
            lighting=self.args.lighting,
            extra_args=self.args.extra_arg,
        )
        m = self.sup.mark()
        r = self.sup.call("launch", cart=cart_info["dev_cart"], args=warm_args, timeout=30.0)
        if not r.get("ok"):
            return False
        outcome = self.sup.wait(
            lambda e: e.get("event") in ("terminated", "disconnected")
            or (e.get("event") == "state" and e.get("state") == "running"),
            m,
            self.args.launch_timeout,
        )
        term = None
        if outcome and outcome.get("event") in ("terminated", "disconnected"):
            term = outcome
        elif outcome and outcome.get("state") == "running":
            term = self.sup.wait_terminated(m, timeout=2.2)
            if term is None:
                # Disarm supervisor 2.0s no-frame watchdog on slow engine teardown
                self.sup.call("quit")
                term = self.sup.wait_terminated(m, timeout=10.0)
        self.ensure_idle()
        return bool(term and term.get("reason") in ("exited", "quit"))

    def run_cell(self, cart_info, workload, bench_mode):
        self.ensure_idle()
        dev_cart = cart_info["dev_cart"]
        self.sup.call("reset_failures", cart=dev_cart)
        save_dir, cache_dir = self.cart_state_dirs(cart_info)

        is_cold = bench_mode.startswith("cold")
        prewarmed = False
        if is_cold:
            clear_directory(save_dir)
            clear_directory(cache_dir)
            self.warmed_workloads = {w for w in self.warmed_workloads if w[0] != dev_cart}
            self.cold_attempted_workloads = {w for w in self.cold_attempted_workloads if w[0] != dev_cart}
            self.prewarm_attempted_workloads = {w for w in self.prewarm_attempted_workloads if w[0] != dev_cart}
            self.cold_attempted_workloads.add((dev_cart, workload))
        else:
            caches_empty = dir_bytes(cache_dir) == 0 and dir_bytes(save_dir) == 0
            if (
                (dev_cart, workload) not in self.cold_attempted_workloads
                and (dev_cart, workload) not in self.prewarm_attempted_workloads
                and ((dev_cart, workload) not in self.warmed_workloads or caches_empty)
            ):
                self.prewarm_attempted_workloads.add((dev_cart, workload))
                prewarmed = self._prewarm_cart(cart_info, workload)
                if prewarmed:
                    self.warmed_workloads.add((dev_cart, workload))

        save_before = dir_bytes(save_dir)
        cache_before = dir_bytes(cache_dir)

        user_args = build_cart_args(
            cart_info,
            workload,
            bench_mode,
            fixed_seconds=self.args.fixed_seconds,
            step_seconds=self.args.step_seconds,
            soak_seconds=self.args.soak_seconds,
            entities=self.args.entities,
            lighting=self.args.lighting,
            extra_args=self.args.extra_arg,
        )
        exp_seconds = expected_run_seconds(
            bench_mode,
            workload,
            fixed_seconds=self.args.fixed_seconds,
            step_seconds=self.args.step_seconds,
            soak_seconds=self.args.soak_seconds,
        )

        hw = HardwareSampler(interval_s=1.0, board=self.system_profile["board"]).start()
        m = self.sup.mark()
        t_call = time.monotonic()
        reply = self.sup.call("launch", cart=dev_cart, args=user_args, timeout=30.0)
        if not reply.get("ok"):
            hw_summary = hw.stop()
            return {
                "cart": cart_info["label"],
                "engine": cart_info["engine"],
                "renderer": cart_info["renderer"],
                "workload": workload,
                "mode": bench_mode,
                "status": "rejected",
                "error": reply.get("detail") or reply.get("reason") or reply.get("error") or str(reply),
                "args": user_args,
                "hardware": hw_summary,
            }

        # Wait for supervisor launch event so we can live-tail stdout immediately.
        launch_ev = None
        t_wait_launch = time.monotonic() + 5.0
        while time.monotonic() < t_wait_launch and launch_ev is None:
            evs = [e for e in self.sup_events(t_call - 0.05) if e.get("kind") == "launch" and e.get("cart") == dev_cart]
            if evs:
                launch_ev = evs[-1]
                break
            time.sleep(0.05)

        log_path = launch_ev.get("log") if launch_ev else None
        frames_path = launch_ev.get("frames") if launch_ev else None
        tail = EngineLogTail(log_path)

        # Wait for first frame ("running") or early termination while polling ENGINE_BENCH log.
        outcome = None
        launch_deadline = time.monotonic() + self.args.launch_timeout
        while time.monotonic() < launch_deadline:
            tail.poll()
            st_status = self.sup.call("status")
            if st_status.get("game_pid"):
                hw.set_game_pid(st_status["game_pid"])
            outcome = self.sup.wait(
                lambda e: e.get("event") in ("terminated", "disconnected")
                or (e.get("event") == "state" and e.get("state") == "running"),
                m,
                0.1,
            )
            if outcome is not None:
                break

        quit_sent = False
        term_ev = None
        if outcome is None:
            # Client launch timeout; ask supervisor to quit cleanly.
            quit_sent = True
            self.sup.call("force_quit")
            term_ev = self.sup.wait_terminated(m, timeout=10.0)
        elif outcome.get("event") in ("terminated", "disconnected"):
            term_ev = outcome
        else:
            # Game is running; poll stdout & status until cart exits after 'done' (or deadline).
            # Note: couchmix-supervisor enforces a 2.0s no-frame heartbeat_deadline once past
            # warmup, and Godot's Wayland/Vulkan pipeline-cache teardown after get_tree().quit(0)
            # can take 2–5s without presenting frames. Sending 'quit' at +POST_DONE_QUIT_GRACE_S
            # (0.35s) lets fast exits (<0.35s) finish as 'exited' while disarming the supervisor
            # hang watchdog (game.kill_reason = 'quit') for slower teardowns.
            run_deadline = time.monotonic() + exp_seconds + 35.0
            while time.monotonic() < run_deadline:
                tail.poll()
                done_seen_at = tail.done_seen_mono
                st_status = self.sup.call("status")
                if st_status.get("game_pid"):
                    hw.set_game_pid(st_status["game_pid"])
                poll_s = 0.05 if done_seen_at is not None else 0.1
                term_ev = self.sup.wait_terminated(m, timeout=poll_s)
                if term_ev is not None:
                    break
                done_seen_at = tail.done_seen_mono
                if done_seen_at is not None and (time.monotonic() - done_seen_at) > POST_DONE_QUIT_GRACE_S:
                    quit_sent = True
                    self.sup.call("quit")
                    term_ev = self.sup.wait_terminated(m, timeout=10.0)
                    break
            if term_ev is None:
                quit_sent = True
                self.sup.call("quit")
                term_ev = self.sup.wait_terminated(m, timeout=10.0)
                if term_ev is None:
                    self.sup.call("force_quit")
                    term_ev = self.sup.wait_terminated(m, timeout=10.0)

        self.sup.wait_state("idle", m, timeout=10.0)
        hw_summary = hw.stop()

        sup_evs = self.sup_events(t_call - 0.05)
        if launch_ev is None:
            launches = [e for e in sup_evs if e.get("kind") == "launch" and e.get("cart") == dev_cart]
            launch_ev = launches[-1] if launches else {}
            log_path = launch_ev.get("log")
            frames_path = launch_ev.get("frames")
            tail.path = log_path

        first_frame_ev = next(
            (e for e in sup_evs if e.get("kind") == "first_frame" and e.get("cart") == dev_cart),
            None,
        )
        term_log_evs = [e for e in sup_evs if e.get("kind") == "terminated" and e.get("cart") == dev_cart]
        term_log = term_log_evs[-1] if term_log_evs else {}
        drawn_evs = [e for e in sup_evs if e.get("kind") == "drawn" and e.get("cart") == dev_cart]
        drawn_size = [drawn_evs[-1]["width"], drawn_evs[-1]["height"]] if drawn_evs else None

        parsed_bench = tail.parsed()
        frames = read_frames(frames_path)

        # Copy raw artifacts into <out-dir>/raw/ so remote pulls everything cleanly.
        run_slug = f"{cart_info['slug']}__{workload}__{bench_mode}"
        raw_frames_copy = None
        raw_log_copy = None
        raw_hw_copy = os.path.join(self.raw_dir, f"{run_slug}.hw.jsonl")
        with open(raw_hw_copy, "w") as f:
            for s in hw.samples:
                f.write(json.dumps(s) + "\n")
        if frames_path and os.path.isfile(frames_path):
            raw_frames_copy = os.path.join(self.raw_dir, f"{run_slug}.frames")
            shutil.copy2(frames_path, raw_frames_copy)
        if log_path and os.path.isfile(log_path):
            raw_log_copy = os.path.join(self.raw_dir, f"{run_slug}.log")
            shutil.copy2(log_path, raw_log_copy)

        call_to_first_frame_s = round(frames[0][1] - t_call, 4) if frames else None
        bwrap_t = launch_ev.get("t") if isinstance(launch_ev, dict) else None
        bwrap_to_first_frame_s = (
            round(frames[0][1] - bwrap_t, 4)
            if (frames and isinstance(bwrap_t, (int, float)))
            else (round(first_frame_ev["launch_s"], 4) if first_frame_ev and "launch_s" in first_frame_ev else None)
        )

        pres_overall = frame_stats(frames, skip_s=STEP_SETTLE_S)
        step_slices = slice_frames_by_steps(frames, parsed_bench, settle_s=STEP_SETTLE_S)

        pres_knee = compute_knee_60fps(step_slices, source="presentation") if bench_mode == "warm_ramp" else None
        eng_knee = compute_knee_60fps(step_slices, source="engine") if bench_mode == "warm_ramp" else None
        soak_drift = compute_soak_drift(frames) if bench_mode == "soak" else None

        cgroup_mem_peak = term_log.get("memory_peak")
        mem_peak_bytes = cgroup_mem_peak if cgroup_mem_peak is not None else hw.proc_vmhwm_bytes
        tasks_peak = term_log.get("tasks_peak") or hw.proc_threads_peak

        save_after = dir_bytes(save_dir)
        cache_after = dir_bytes(cache_dir)

        term_reason = term_log.get("reason") or (term_ev.get("reason") if term_ev else None)
        ok_exit = term_reason in ("exited", "quit") and bool(frames)
        if ok_exit:
            self.warmed_workloads.add((dev_cart, workload))

        ready_rec = parsed_bench.get("ready") or {}
        primary_eng_summary = (parsed_bench["step_summaries"][-1] if parsed_bench["step_summaries"] else None)

        return {
            "cart": cart_info["label"],
            "cart_slug": cart_info["slug"],
            "engine": ready_rec.get("engine") or cart_info["engine"],
            "engine_version": ready_rec.get("engine_version") or cart_info.get("version"),
            "renderer": ready_rec.get("renderer") or cart_info["renderer"],
            "graphics_api": ready_rec.get("graphics_api") or cart_info.get("graphics_api"),
            "adapter_name": ready_rec.get("adapter_name"),
            "window_size": ready_rec.get("window_size") or drawn_size,
            "drawn_size": drawn_size,
            "workload": workload,
            "mode": bench_mode,
            "vsync": ready_rec.get("vsync"),
            "args": user_args,
            "status": "ok" if ok_exit else "failed",
            "terminated_reason": term_reason,
            "terminated_detail": term_log.get("detail") or (term_ev.get("detail") if term_ev else None),
            "quit_sent_by_harness": quit_sent,
            "cache": {
                "cold_isolated": is_cold,
                "prewarmed": prewarmed,
                "mesa_cache_bytes_before": cache_before,
                "mesa_cache_bytes_after": cache_after,
                "save_dir_bytes_before": save_before,
                "save_dir_bytes_after": save_after,
            },
            "startup": {
                "launch_call_to_first_frame_s": call_to_first_frame_s,
                "bwrap_to_first_frame_s": bwrap_to_first_frame_s,
                "supervisor_first_frame_s": (
                    round(first_frame_ev["launch_s"], 4) if first_frame_ev and "launch_s" in first_frame_ev else None
                ),
                "engine_ready_time_ms": ready_rec.get("time_ms"),
            },
            "resources": {
                "memory_peak_bytes": mem_peak_bytes,
                "memory_peak_mb": mib(mem_peak_bytes),
                "cgroup_memory_peak_bytes": cgroup_mem_peak,
                "proc_vmhwm_bytes": hw.proc_vmhwm_bytes,
                "tasks_peak": tasks_peak,
                "tasks_refused": term_log.get("tasks_refused", 0),
            },
            "presentation": pres_overall,
            "engine_summary": primary_eng_summary,
            "steps": step_slices,
            "knee_60fps": {
                "presentation": pres_knee,
                "engine": eng_knee,
                "knee_60fps_entities": (
                    pres_knee["knee_60fps_entities"]
                    if (pres_knee and pres_knee["knee_60fps_entities"] is not None)
                    else (eng_knee["knee_60fps_entities"] if eng_knee else None)
                ),
            } if bench_mode == "warm_ramp" else None,
            "soak_drift": soak_drift,
            "engine_bench": {
                "ready": parsed_bench["ready"],
                "done": parsed_bench["done"],
                "step_count": len(parsed_bench["step_summaries"]),
                "parse_errors": parsed_bench["parse_errors"],
            },
            "hardware": hw_summary,
            "raw_files": {
                "frames": os.path.relpath(raw_frames_copy, self.out_dir) if raw_frames_copy else None,
                "log": os.path.relpath(raw_log_copy, self.out_dir) if raw_log_copy else None,
                "hardware_jsonl": os.path.relpath(raw_hw_copy, self.out_dir),
            },
        }

    def run_lifecycle_check(self, cart_info, cycles=3):
        """Measure Home pause latency, 0 frames while paused, Resume-to-frame latency, and clean Quit."""
        if cycles <= 0:
            return None
        self.ensure_idle()
        dev_cart = cart_info["dev_cart"]
        self.sup.call("reset_failures", cart=dev_cart)

        lc_args = build_cart_args(
            cart_info,
            "sprite2d",
            "warm_fixed",
            fixed_seconds=max(25.0, cycles * 5.0 + 10.0),
            extra_args=self.args.extra_arg,
        )
        m = self.sup.mark()
        t_call = time.monotonic()
        r = self.sup.call("launch", cart=dev_cart, args=lc_args, timeout=30.0)
        if not r.get("ok"):
            return {"passed": False, "error": f"launch rejected: {r}"}
        ev = self.sup.wait_state("running", m, timeout=self.args.launch_timeout)
        if not ev:
            self.ensure_idle()
            return {"passed": False, "error": "did not reach running state"}

        time.sleep(1.0)
        sup_evs = self.sup_events(t_call - 0.05)
        launches = [e for e in sup_evs if e.get("kind") == "launch" and e.get("cart") == dev_cart]
        frames_path = launches[-1]["frames"] if launches else None

        home_sup_s = []
        resume_frame_s = []
        frames_while_paused = 0

        for i in range(cycles):
            m_home = self.sup.mark()
            t_home = time.monotonic()
            hr = self.sup.call("home", t=t_home)
            if not hr.get("ok") or not self.sup.wait_state("paused", m_home, timeout=4.0):
                self.ensure_idle()
                return {"passed": False, "error": f"cycle {i}: failed to pause"}
            done_evs = [e for e in self.sup_events(t_home - 0.01) if e.get("kind") == "home_done"]
            if done_evs:
                home_sup_s.append(done_evs[-1].get("took") or (done_evs[-1]["t"] - t_home))

            time.sleep(0.45)
            t_pause_end = time.monotonic()
            evs_pause = self.sup_events(t_home - 0.01)
            susp = [e["runner_us"] / 1e6 for e in evs_pause if e.get("kind") == "runner_suspended"]
            p_start = susp[-1] if susp else t_home
            if frames_path:
                frames_while_paused += sum(
                    1 for fr in read_frames(frames_path) if (p_start + 0.005) < fr[1] < t_pause_end
                )

            m_res = self.sup.mark()
            t_res = time.monotonic()
            self.sup.call("resume", t=t_res)
            if not self.sup.wait_state("running", m_res, timeout=4.0):
                self.ensure_idle()
                return {"passed": False, "error": f"cycle {i}: failed to resume"}

            if frames_path:
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    after = [fr for fr in read_frames(frames_path) if fr[1] > t_res]
                    if after:
                        resume_frame_s.append(after[0][1] - t_res)
                        break
                    time.sleep(0.02)
            time.sleep(0.4)

        m_quit = self.sup.mark()
        t_quit = time.monotonic()
        self.sup.call("quit")
        term = self.sup.wait_terminated(m_quit, timeout=15.0)
        idle = self.sup.wait_state("idle", m_quit, timeout=5.0)
        quit_ms_val = ms(idle["t_recv"] - t_quit) if idle else None
        quit_reason = term.get("reason") if term else None

        passed = (
            bool(term and quit_reason == "quit" and idle)
            and frames_while_paused == 0
            and len(resume_frame_s) == cycles
        )
        return {
            "passed": passed,
            "cycles": cycles,
            "home_to_paused_ms_p50": ms(pct(home_sup_s, 50)),
            "home_to_paused_ms_p95": ms(pct(home_sup_s, 95)),
            "resume_to_frame_ms_p50": ms(pct(resume_frame_s, 50)),
            "resume_to_frame_ms_p95": ms(pct(resume_frame_s, 95)),
            "frames_rendered_while_paused": frames_while_paused,
            "quit_ms": quit_ms_val,
            "quit_reason": quit_reason,
        }


# ─── markdown report & side-by-side comparison ────────────────────────────


def _fmt_num(val, suffix="", digits=1, na="—"):
    if val is None:
        return na
    if isinstance(val, int):
        return f"{val}{suffix}"
    if isinstance(val, float):
        return f"{val:.{digits}f}{suffix}"
    return f"{val}{suffix}"


def format_knee_cell(knee_dict):
    if not isinstance(knee_dict, dict):
        return "—"
    ent = knee_dict.get("knee_60fps_entities")
    st = knee_dict.get("status")
    if ent is None or st == "no_steps":
        return "—"
    if st == "below_min_step":
        mn = knee_dict.get("min_entities_tested")
        return f"0 (<{mn})" if mn else "0 (missed step 0)"
    if st == "above_max_step":
        return f">={ent}"
    return str(ent)


def _format_cpu_summary(hw):
    if not isinstance(hw, dict):
        return "—"
    pols = hw.get("cpu_policies") or {}
    parts = []
    for pname, pinfo in pols.items():
        avg_v = pinfo.get("mhz_avg")
        max_v = pinfo.get("mhz_max")
        tag = f"{pname}({pinfo['cluster']})" if pinfo.get("cluster") else pname
        if avg_v is not None:
            parts.append(f"{tag}: {avg_v:.0f}/{max_v:.0f} MHz")
    return "; ".join(parts) if parts else "—"


def _format_gpu_summary(hw):
    if not isinstance(hw, dict) or not isinstance(hw.get("gpu"), dict):
        return "—"
    g = hw["gpu"]
    clk = f"{g['mhz_avg']:.0f}/{g['mhz_max']:.0f} MHz" if g.get("mhz_avg") is not None else "—"
    base = f"{clk} ({g['load_pct_avg']:.0f}% avg, {g['load_pct_max']:.0f}% max)" if g.get("load_pct_avg") is not None else clk
    dmc = hw.get("dmc")
    if isinstance(dmc, dict) and dmc.get("mhz_avg") is not None:
        base += f"; DMC {dmc['mhz_avg']:.0f}/{dmc['mhz_max']:.0f} MHz"
    return base


def render_run_markdown(summary):
    """Render summary.md for a single `sbc_bench.py run` output."""
    sys_prof = summary.get("system") or {}
    disp = sys_prof.get("active_display") or {}
    disp_str = (
        f"{disp.get('name')} {disp.get('mode')} (scale {disp.get('scale')}, logical {disp.get('logical_size')})"
        if disp.get("mode")
        else "unknown"
    )

    lines = [
        f"# SBC Engine Benchmark Report — `{sys_prof.get('board', 'unknown')}` ({summary.get('created_utc', '')})",
        "",
        "## Hardware & Software Profile",
        "",
        "| Field | Value |",
        "|---|---|",
        f"| Board | `{sys_prof.get('board')}` ({sys_prof.get('board_model') or 'n/a'}) |",
        f"| Hostname / Arch | `{sys_prof.get('hostname')}` / `{sys_prof.get('arch')}` |",
        f"| Kernel | `{sys_prof.get('kernel')}` |",
        f"| Mesa | `{sys_prof.get('mesa_version') or 'unknown'}` |",
        f"| RAM Total | {_fmt_num(sys_prof.get('ram_total_mb'), ' MiB', 0)} |",
        f"| Active Display | {disp_str} |",
        "",
        "## Staged Carts & Lifecycle (Home / Resume / Clean Quit)",
        "",
        "| Cart | Engine | Renderer | Size | Home Pause p95 | Resume Frame p95 | Paused Frames | Clean Quit |",
        "|---|---|---|---|---|---|---|---|",
    ]

    for label, cmeta in (summary.get("carts") or {}).items():
        lc = (summary.get("lifecycle") or {}).get(label) or {}
        q_str = (
            f"{_fmt_num(lc.get('quit_ms'), ' ms', 1)} ({lc.get('quit_reason')})"
            if lc
            else "skipped"
        )
        lines.append(
            f"| `{label}` | `{cmeta.get('engine')}` | `{cmeta.get('renderer')}` | "
            f"{_fmt_num(mib(cmeta.get('size_bytes')), ' MiB', 1)} | "
            f"{_fmt_num(lc.get('home_to_paused_ms_p95'), ' ms', 1)} | "
            f"{_fmt_num(lc.get('resume_to_frame_ms_p95'), ' ms', 1)} | "
            f"{_fmt_num(lc.get('frames_rendered_while_paused'), '', 0)} | {q_str} |"
        )

    runs = summary.get("runs") or []

    # Cold vs Warm startup table
    by_cw = {}
    for r in runs:
        if r.get("mode") in ("cold_fixed", "warm_fixed"):
            by_cw.setdefault((r["cart"], r["workload"]), {})[r["mode"]] = r
    if by_cw:
        lines += [
            "",
            "## Cold vs Warm Startup & Shader Cache Isolation",
            "",
            "| Cart | Workload | Cold 1st Frame | Warm 1st Frame | Cold Compile Penalty | Mesa Cache Written | Save/User Cache |",
            "|---|---|---|---|---|---|---|",
        ]
        for (cart, wl), pair in sorted(by_cw.items()):
            cold = pair.get("cold_fixed") or {}
            warm = pair.get("warm_fixed") or {}
            c_ff = (cold.get("startup") or {}).get("bwrap_to_first_frame_s")
            w_ff = (warm.get("startup") or {}).get("bwrap_to_first_frame_s")
            delta = (c_ff - w_ff) if (isinstance(c_ff, (int, float)) and isinstance(w_ff, (int, float))) else None
            c_cache = (cold.get("cache") or {}).get("mesa_cache_bytes_after")
            c_save = (cold.get("cache") or {}).get("save_dir_bytes_after")
            lines.append(
                f"| `{cart}` | `{wl}` | {_fmt_num(c_ff, ' s', 3)} | {_fmt_num(w_ff, ' s', 3)} | "
                f"{_fmt_num(delta, ' s', 3)} | {_fmt_num(mib(c_cache, 2), ' MiB', 2)} | "
                f"{_fmt_num(mib(c_save, 2), ' MiB', 2)} |"
            )

    # Full run matrix table
    lines += [
        "",
        "## Benchmark Matrix Results",
        "",
        "| Cart | Workload | Mode | Status | 1st Frame | Pres FPS | Pres p95 | Engine FPS | Engine p95 | Mem Peak | Tasks | Peak Temp |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in runs:
        pres = r.get("presentation") or {}
        eng = r.get("engine_summary") or {}
        res = r.get("resources") or {}
        hw = r.get("hardware") or {}
        st = r.get("startup") or {}
        lines.append(
            f"| `{r.get('cart')}` | `{r.get('workload')}` | `{r.get('mode')}` | "
            f"`{r.get('status')}` | {_fmt_num(st.get('bwrap_to_first_frame_s'), ' s', 3)} | "
            f"{_fmt_num(pres.get('fps'), '', 1)} | {_fmt_num(pres.get('frame_ms_p95'), ' ms', 2)} | "
            f"{_fmt_num(eng.get('fps'), '', 1)} | {_fmt_num(eng.get('frame_ms_p95'), ' ms', 2)} | "
            f"{_fmt_num(res.get('memory_peak_mb'), ' MiB', 1)} | {_fmt_num(res.get('tasks_peak'), '', 0)} | "
            f"{_fmt_num(hw.get('temp_c_max'), ' C', 1)} |"
        )

    # Ramp 60 FPS knees
    ramp_runs = [r for r in runs if r.get("mode") == "warm_ramp" and r.get("knee_60fps")]
    if ramp_runs:
        lines += [
            "",
            "## 60 FPS Ramp Knee Detection (`fps >= 58.0` and `p95 <= 17.5 ms`)",
            "",
            "| Cart | Workload | Presentation Knee (`.frames`) | Engine Knee (`ENGINE_BENCH`) | Notes |",
            "|---|---|---|---|---|",
        ]
        for r in ramp_runs:
            pk = (r["knee_60fps"] or {}).get("presentation") or {}
            ek = (r["knee_60fps"] or {}).get("engine") or {}
            lines.append(
                f"| `{r['cart']}` | `{r['workload']}` | **{format_knee_cell(pk)}** | "
                f"{format_knee_cell(ek)} | {pk.get('note') or ek.get('note') or ''} |"
            )

    # Hardware clocks & thermals
    lines += [
        "",
        "## Hardware Clocks & Thermal Behavior",
        "",
        "| Cart | Workload | Mode | CPU Avg/Max | GPU Avg/Max (Load) | Temp Start -> Peak (Delta) | Throttled |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in runs:
        hw = r.get("hardware") or {}
        t_str = (
            f"{hw['temp_c_start']:.1f} -> {hw['temp_c_max']:.1f} C ({hw['temp_c_delta']:+.1f} C)"
            if hw.get("temp_c_start") is not None and hw.get("temp_c_max") is not None
            else "—"
        )
        thr = "YES" if hw.get("throttled_any") else "no"
        lines.append(
            f"| `{r.get('cart')}` | `{r.get('workload')}` | `{r.get('mode')}` | "
            f"{_format_cpu_summary(hw)} | {_format_gpu_summary(hw)} | {t_str} | {thr} |"
        )

    return "\n".join(lines) + "\n"


def _ratio_str(num_b, num_a, higher_is_better=True):
    if not isinstance(num_a, (int, float)) or not isinstance(num_b, (int, float)) or num_a <= 0 or num_b <= 0:
        return "—"
    ratio = num_b / num_a
    if higher_is_better:
        return f"{ratio:.2f}x"
    # For latency/time where lower is better, report speedup = A / B alongside delta
    speedup = num_a / num_b
    return f"{speedup:.2f}x faster" if speedup >= 1.0 else f"{1.0 / speedup:.2f}x slower"


def _summary_label(doc, fallback):
    sys_p = doc.get("system") or {}
    board = sys_p.get("board") or "unknown"
    carts = sorted((doc.get("carts") or {}).keys())
    if board != "unknown":
        return f"{board} ({sys_p.get('hostname') or fallback})"
    if len(carts) == 1:
        return carts[0]
    return fallback


def render_comparison_markdown(doc_a, doc_b, label_a=None, label_b=None):
    """Generate a side-by-side Markdown comparison report between two summary.json payloads."""
    la = label_a or _summary_label(doc_a, "Result A")
    lb = label_b or _summary_label(doc_b, "Result B")
    if la == lb:
        la, lb = f"A: {la}", f"B: {lb}"

    sys_a = doc_a.get("system") or {}
    sys_b = doc_b.get("system") or {}
    disp_a = (sys_a.get("active_display") or {}).get("mode") or "unknown"
    disp_b = (sys_b.get("active_display") or {}).get("mode") or "unknown"
    scale_a = (sys_a.get("active_display") or {}).get("scale")
    scale_b = (sys_b.get("active_display") or {}).get("scale")

    lines = [
        f"# SBC Benchmark Comparison: {la} vs {lb}",
        "",
        "## 1. System & Hardware Comparison",
        "",
        f"| Property | {la} | {lb} |",
        "|---|---|---|",
        f"| Board | `{sys_a.get('board')}` ({sys_a.get('board_model') or 'n/a'}) | `{sys_b.get('board')}` ({sys_b.get('board_model') or 'n/a'}) |",
        f"| Kernel | `{sys_a.get('kernel')}` | `{sys_b.get('kernel')}` |",
        f"| Mesa | `{sys_a.get('mesa_version') or 'unknown'}` | `{sys_b.get('mesa_version') or 'unknown'}` |",
        f"| RAM Total | {_fmt_num(sys_a.get('ram_total_mb'), ' MiB', 0)} | {_fmt_num(sys_b.get('ram_total_mb'), ' MiB', 0)} |",
        f"| Active Display | `{disp_a}` (scale {scale_a}) | `{disp_b}` (scale {scale_b}) |",
    ]

    runs_a = {(r.get("cart"), r.get("workload"), r.get("mode")): r for r in (doc_a.get("runs") or [])}
    runs_b = {(r.get("cart"), r.get("workload"), r.get("mode")): r for r in (doc_b.get("runs") or [])}
    shared_keys = sorted(set(runs_a) & set(runs_b))

    if shared_keys:
        # Throughput speedup table across shared (cart, workload, mode)
        perf_keys = [k for k in shared_keys if k[2] in ("warm_fixed", "warm_uncapped", "cold_fixed", "soak")]
        if perf_keys:
            lines += [
                "",
                f"## 2. Frame Rate & Pacing Speedups ({lb} vs {la})",
                "",
                f"| Cart | Workload | Mode | {la} Pres FPS (p95) | {lb} Pres FPS (p95) | FPS Speedup ({lb}/{la}) |",
                "|---|---|---|---|---|---|",
            ]
            for key in perf_keys:
                ra, rb = runs_a[key], runs_b[key]
                pa, pb = ra.get("presentation") or {}, rb.get("presentation") or {}
                fa, fb = pa.get("fps"), pb.get("fps")
                lines.append(
                    f"| `{key[0]}` | `{key[1]}` | `{key[2]}` | "
                    f"{_fmt_num(fa, '', 1)} ({_fmt_num(pa.get('frame_ms_p95'), ' ms', 2)}) | "
                    f"{_fmt_num(fb, '', 1)} ({_fmt_num(pb.get('frame_ms_p95'), ' ms', 2)}) | "
                    f"**{_ratio_str(fb, fa, higher_is_better=True)}** |"
                )

        # 60 FPS Knee Ratios
        ramp_keys = [k for k in shared_keys if k[2] == "warm_ramp"]
        if ramp_keys:
            lines += [
                "",
                f"## 3. 60 FPS Entity Knee Ratios ({lb} / {la})",
                "",
                f"| Cart | Workload | {la} Knee | {lb} Knee | Knee Ratio ({lb}/{la}) |",
                "|---|---|---|---|---|",
            ]
            for key in ramp_keys:
                ka = ((runs_a[key].get("knee_60fps") or {}).get("presentation")) or {}
                kb = ((runs_b[key].get("knee_60fps") or {}).get("presentation")) or {}
                ea = ka.get("knee_60fps_entities")
                eb = kb.get("knee_60fps_entities")
                lines.append(
                    f"| `{key[0]}` | `{key[1]}` | {format_knee_cell(ka)} | {format_knee_cell(kb)} | "
                    f"**{_ratio_str(eb, ea, higher_is_better=True)}** |"
                )

        # Cold-start shader compilation deltas
        cold_keys = [k for k in shared_keys if k[2] == "cold_fixed"]
        if cold_keys:
            lines += [
                "",
                "## 4. Cold-Start & Shader Compilation Deltas",
                "",
                f"| Cart | Workload | {la} Cold / Warm (Penalty) | {lb} Cold / Warm (Penalty) | Cold-Start Speedup |",
                "|---|---|---|---|---|",
            ]
            for cart, wl, _ in cold_keys:
                ca = (runs_a[(cart, wl, "cold_fixed")].get("startup") or {}).get("bwrap_to_first_frame_s")
                wa = (runs_a.get((cart, wl, "warm_fixed"), {}).get("startup") or {}).get("bwrap_to_first_frame_s")
                cb = (runs_b[(cart, wl, "cold_fixed")].get("startup") or {}).get("bwrap_to_first_frame_s")
                wb = (runs_b.get((cart, wl, "warm_fixed"), {}).get("startup") or {}).get("bwrap_to_first_frame_s")
                pen_a = (ca - wa) if (isinstance(ca, (int, float)) and isinstance(wa, (int, float))) else None
                pen_b = (cb - wb) if (isinstance(cb, (int, float)) and isinstance(wb, (int, float))) else None
                lines.append(
                    f"| `{cart}` | `{wl}` | "
                    f"{_fmt_num(ca, 's', 2)} / {_fmt_num(wa, 's', 2)} ({_fmt_num(pen_a, 's', 2)}) | "
                    f"{_fmt_num(cb, 's', 2)} / {_fmt_num(wb, 's', 2)} ({_fmt_num(pen_b, 's', 2)}) | "
                    f"**{_ratio_str(cb, ca, higher_is_better=False)}** |"
                )

        # Memory & Thermal side-by-side
        lines += [
            "",
            "## 5. Memory Footprint & Thermal / Clock Comparison",
            "",
            f"| Cart | Workload | Mode | {la} Mem Peak | {lb} Mem Peak | Mem Delta | {la} Peak Temp / GPU | {lb} Peak Temp / GPU |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for key in shared_keys:
            ra, rb = runs_a[key], runs_b[key]
            ma = (ra.get("resources") or {}).get("memory_peak_mb")
            mb = (rb.get("resources") or {}).get("memory_peak_mb")
            mdelta = f"{mb - ma:+.1f} MiB" if (isinstance(ma, (int, float)) and isinstance(mb, (int, float))) else "—"
            hwa = ra.get("hardware") or {}
            hwb = rb.get("hardware") or {}
            ta = f"{_fmt_num(hwa.get('temp_c_max'), ' C', 1)} / {_format_gpu_summary(hwa)}"
            tb = f"{_fmt_num(hwb.get('temp_c_max'), ' C', 1)} / {_format_gpu_summary(hwb)}"
            lines.append(
                f"| `{key[0]}` | `{key[1]}` | `{key[2]}` | "
                f"{_fmt_num(ma, ' MiB', 1)} | {_fmt_num(mb, ' MiB', 1)} | {mdelta} | {ta} | {tb} |"
            )

    # Cross-Engine / Cross-Renderer Matrix across all carts in A and B
    combined_by_wm = {}
    for src_tag, doc in ((la, doc_a), (lb, doc_b)):
        for r in (doc.get("runs") or []):
            combined_by_wm.setdefault((r.get("workload"), r.get("mode")), []).append((src_tag, r))

    if combined_by_wm:
        lines += [
            "",
            "## Cross-Engine & Cross-Renderer Matrix",
            "",
            "| Workload | Mode | Source | Cart (Engine / Renderer) | 1st Frame | Pres FPS | Pres p95 | 60 FPS Knee | Mem Peak | Peak Temp |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
        for (wl, mode), entries in sorted(combined_by_wm.items()):
            for src_tag, r in entries:
                pres = r.get("presentation") or {}
                res = r.get("resources") or {}
                hw = r.get("hardware") or {}
                st = r.get("startup") or {}
                pk = ((r.get("knee_60fps") or {}).get("presentation")) if r.get("knee_60fps") else None
                lines.append(
                    f"| `{wl}` | `{mode}` | {src_tag} | "
                    f"`{r.get('cart')}` (`{r.get('engine')}`/`{r.get('renderer')}`) | "
                    f"{_fmt_num(st.get('bwrap_to_first_frame_s'), ' s', 3)} | "
                    f"{_fmt_num(pres.get('fps'), '', 1)} | {_fmt_num(pres.get('frame_ms_p95'), ' ms', 2)} | "
                    f"{format_knee_cell(pk)} | {_fmt_num(res.get('memory_peak_mb'), ' MiB', 1)} | "
                    f"{_fmt_num(hw.get('temp_c_max'), ' C', 1)} |"
                )

    return "\n".join(lines) + "\n"


# ─── subcommands ──────────────────────────────────────────────────────────


def _parse_csv_choices(raw, valid, flag_name):
    items = [x.strip() for x in str(raw).split(",") if x.strip()]
    if not items:
        raise ValueError(f"{flag_name} must not be empty")
    bad = [x for x in items if x not in valid]
    if bad:
        raise ValueError(f"invalid {flag_name} {bad!r}; valid values: {', '.join(valid)}")
    return items


def _parse_arg_prefixes(raw_list):
    out = {}
    for entry in raw_list or ():
        if "=" not in entry:
            raise ValueError(f"invalid --cart-arg-prefix {entry!r}; expected <label>=<prefix>")
        label, pref = entry.split("=", 1)
        out[label.strip()] = [pref] if pref else []
    return out


def cmd_run(args):
    if not args.cart:
        raise SystemExit("error: at least one --cart <label>=<path.cmx> is required")
    workloads = _parse_csv_choices(args.workloads, VALID_WORKLOADS, "--workloads")
    modes = _parse_csv_choices(args.modes, VALID_MODES, "--modes")
    prefix_overrides = _parse_arg_prefixes(args.cart_arg_prefix)

    if args.soak_workloads.strip().lower() == "all":
        soak_wls = set(workloads)
    else:
        requested_soak = {x.strip() for x in args.soak_workloads.split(",") if x.strip()}
        soak_wls = requested_soak & set(workloads)
        if not soak_wls:
            soak_wls = set(workloads)

    claim.require(args)
    runner = BenchRunner(args)
    try:
        if (
            not args.allow_headless
            and shutil.which("wlr-randr")
            and runner.system_profile.get("active_display") is None
        ):
            raise SystemExit(
                "error: no active Wayland display output reported by wlr-randr "
                "(TV asleep or disconnected); wake HDMI output or pass --allow-headless"
            )
        staged_carts = []
        carts_meta = {}
        for spec in args.cart:
            label, cpath = parse_cart_spec(spec)
            cinfo = runner.stage_cart(label, cpath, prefix_override=prefix_overrides.get(label))
            staged_carts.append(cinfo)
            carts_meta[label] = {
                k: cinfo.get(k)
                for k in (
                    "path",
                    "size_bytes",
                    "sha256",
                    "name",
                    "version",
                    "runtime",
                    "save_max_bytes",
                    "engine",
                    "renderer",
                    "graphics_api",
                    "arg_prefix",
                    "exec",
                )
            }

        # Ensure cold_* runs execute before warm_* runs for each cart so warm runs
        # naturally reuse the populated cache without extra prewarming overhead.
        ordered_modes = sorted(modes, key=lambda m: (0 if m.startswith("cold") else 1, modes.index(m)))

        runs = []
        lifecycle = {}
        for cinfo in staged_carts:
            label = cinfo["label"]
            for workload in workloads:
                for mode in ordered_modes:
                    if mode == "soak" and workload not in soak_wls:
                        continue
                    print(f"== [{label}] workload={workload} mode={mode}", flush=True)
                    rec = runner.run_cell(cinfo, workload, mode)
                    runs.append(rec)
                    pres_fps = (rec.get("presentation") or {}).get("fps")
                    ff = (rec.get("startup") or {}).get("bwrap_to_first_frame_s")
                    print(
                        f"   status={rec['status']} first_frame={ff}s pres_fps={pres_fps} "
                        f"mem={rec.get('resources', {}).get('memory_peak_mb')}MiB",
                        flush=True,
                    )
                    if args.cooldown_seconds > 0:
                        time.sleep(args.cooldown_seconds)

            if args.home_cycles > 0:
                print(f"== [{label}] lifecycle Home/Resume/Quit ({args.home_cycles} cycles)", flush=True)
                lc = runner.run_lifecycle_check(cinfo, cycles=args.home_cycles)
                lifecycle[label] = lc
                print(f"   lifecycle={json.dumps(lc)}", flush=True)

        summary = {
            "schema_version": SCHEMA_VERSION,
            "kind": "sbc_bench",
            "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "config": {
                "workloads": workloads,
                "modes": modes,
                "fixed_seconds": args.fixed_seconds,
                "step_seconds": args.step_seconds,
                "soak_seconds": args.soak_seconds,
                "entities": args.entities,
                "lighting": args.lighting,
                "home_cycles": args.home_cycles,
            },
            "system": runner.system_profile,
            "carts": carts_meta,
            "lifecycle": lifecycle,
            "runs": runs,
        }

        json_path = os.path.join(runner.out_dir, "summary.json")
        md_path = os.path.join(runner.out_dir, "summary.md")
        with open(json_path, "w") as f:
            json.dump(summary, f, indent=2)
            f.write("\n")
        md_text = render_run_markdown(summary)
        with open(md_path, "w") as f:
            f.write(md_text)

        print(f"\nWrote {json_path} and {md_path}", flush=True)
        return 0
    finally:
        runner.close()


def _normalize_remote_path(path):
    """Normalize remote path so ~/... becomes relative to the SSH login $HOME
    (avoiding literal unexpanded '~' inside single-quoted remote argv)."""
    cleaned = str(path).strip().rstrip("/")
    if cleaned in ("", "~", "~/"):
        return "couchmix-bench-staging"
    if cleaned.startswith("~/"):
        rel = cleaned[2:].rstrip("/")
        return rel or "couchmix-bench-staging"
    return cleaned


def _copy_to_remote(host, local_files, remote_dir, transport="auto"):
    if transport == "ssh":
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for lf in local_files:
                tf.add(lf, arcname=os.path.basename(lf))
        subprocess.run(
            ["ssh", host, f"mkdir -p {_shell_quote(remote_dir)} && tar -xzf - -C {_shell_quote(remote_dir)}"],
            input=buf.getvalue(),
            check=True,
        )
        return
    subprocess.run(["ssh", host, f"mkdir -p {_shell_quote(remote_dir)}"], check=True)
    if transport == "rsync" or (transport == "auto" and shutil.which("rsync")):
        subprocess.run(["rsync", "-az", *local_files, f"{host}:{remote_dir}/"], check=True)
    else:
        subprocess.run(["scp", "-q", *local_files, f"{host}:{remote_dir}/"], check=True)


def _copy_from_remote(host, remote_dir, local_dir, transport="auto"):
    os.makedirs(local_dir, exist_ok=True)
    if transport == "ssh":
        proc = subprocess.run(
            ["ssh", host, f"tar -czf - -C {_shell_quote(remote_dir)} ."],
            stdout=subprocess.PIPE,
            check=True,
        )
        local_real = os.path.realpath(local_dir)
        with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:gz") as tf:
            for member in tf.getmembers():
                dest = os.path.realpath(os.path.join(local_dir, member.name))
                if dest != local_real and not dest.startswith(local_real + os.sep):
                    raise ValueError(f"unsafe path in remote archive: {member.name!r}")
                if member.isdir():
                    os.makedirs(dest, exist_ok=True)
                elif member.isfile():
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    src = tf.extractfile(member)
                    if src is not None:
                        with src, open(dest, "wb") as dst:
                            shutil.copyfileobj(src, dst)
        return
    if transport == "rsync" or (transport == "auto" and shutil.which("rsync")):
        subprocess.run(["rsync", "-az", f"{host}:{remote_dir}/", f"{local_dir}/"], check=True)
    else:
        subprocess.run(["scp", "-rq", f"{host}:{remote_dir}/.", local_dir], check=True)


def _shell_quote(word):
    return "'" + str(word).replace("'", "'\\''") + "'"


def cmd_remote(args):
    if not args.host:
        raise SystemExit("error: --host couchmix@<host> is required")
    if not args.cart:
        raise SystemExit("error: at least one --cart <label>=<path.cmx> is required")

    claim_sh = os.path.join(os.path.dirname(HERE), "pi", "claim.sh")
    if not os.path.isfile(claim_sh):
        raise SystemExit(f"error: claim.sh not found at {claim_sh}")

    who = args.who or f"sbc-bench/{socket.gethostname()}-{os.getpid()}"
    what = args.what or "sbc_bench remote matrix"
    host = args.host
    stamp = time.strftime("%Y%m%d-%H%M%S")
    host_slug = safe_slug(host.split("@")[-1])
    local_out = os.path.abspath(
        os.path.expanduser(args.out_dir or f"/tmp/sbc-bench-{host_slug}-{stamp}")
    )
    remote_stage = _normalize_remote_path(args.staging_dir)
    remote_out = f"{remote_stage}/results-{stamp}"

    parsed_carts = [parse_cart_spec(spec) for spec in args.cart]
    for _, cpath in parsed_carts:
        if not os.path.exists(cpath):
            raise SystemExit(f"error: local cart not found: {cpath}")

    claim_cmd = [claim_sh, host, who, what, str(args.claim_minutes)]
    if args.no_wait:
        claim_cmd.append("--no-wait")

    rc = subprocess.run(claim_cmd).returncode
    if rc != 0:
        return rc

    try:
        claim_py = os.path.join(os.path.dirname(HERE), "pi", "claim.py")
        stage_files = [os.path.abspath(__file__)]
        if os.path.isfile(claim_py):
            stage_files.append(claim_py)

        remote_cart_specs = []
        with tempfile.TemporaryDirectory(prefix="sbc-bench-stage-") as tmp_stage:
            for label, cpath in parsed_carts:
                slug = safe_slug(label)
                staged_name = f"{slug}.cmx"
                staged_local = os.path.join(tmp_stage, staged_name)
                if os.path.isdir(cpath):
                    # Pack directory into a standard .cmx zip for clean single-file transfer
                    with zipfile.ZipFile(staged_local, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                        for root_d, _, files in os.walk(cpath):
                            for fn in files:
                                full = os.path.join(root_d, fn)
                                rel = os.path.relpath(full, cpath)
                                zf.write(full, rel)
                else:
                    shutil.copy2(cpath, staged_local)
                stage_files.append(staged_local)
                remote_cart_specs.append(f"{label}={remote_stage}/{staged_name}")

            _copy_to_remote(host, stage_files, remote_stage, transport=args.transport)

        remote_argv = [
            "python3",
            f"{remote_stage}/sbc_bench.py",
            "run",
            "--workloads",
            args.workloads,
            "--modes",
            args.modes,
            "--soak-seconds",
            str(args.soak_seconds),
            "--soak-workloads",
            args.soak_workloads,
            "--fixed-seconds",
            str(args.fixed_seconds),
            "--step-seconds",
            str(args.step_seconds),
            "--home-cycles",
            str(args.home_cycles),
            "--cooldown-seconds",
            str(args.cooldown_seconds),
            "--launch-timeout",
            str(args.launch_timeout),
            "--out-dir",
            remote_out,
            "--who",
            who,
        ]
        if args.no_wait:
            remote_argv.append("--no-wait")
        if args.allow_headless:
            remote_argv.append("--allow-headless")
        if args.entities is not None:
            remote_argv.extend(["--entities", str(args.entities)])
        if args.lighting:
            remote_argv.extend(["--lighting", args.lighting])
        for ea in args.extra_arg:
            remote_argv.extend(["--extra-arg", ea])
        for cp in args.cart_arg_prefix:
            remote_argv.extend(["--cart-arg-prefix", cp])
        for rspec in remote_cart_specs:
            remote_argv.extend(["--cart", rspec])

        remote_cmd_str = " ".join(_shell_quote(x) for x in remote_argv)
        run_rc = subprocess.run(["ssh", host, remote_cmd_str]).returncode
        # Pull results back even if a cell failed so logs/diagnostics are preserved locally.
        try:
            _copy_from_remote(host, remote_out, local_out, transport=args.transport)
            print(f"Pulled remote benchmark artifacts to {local_out}", flush=True)
        except subprocess.SubprocessError as pull_err:
            if run_rc == 0:
                raise pull_err
        return run_rc
    finally:
        subprocess.run([claim_sh, host, "release", who], check=False)


def cmd_compare(args):
    with open(os.path.expanduser(args.result_a)) as fa:
        doc_a = json.load(fa)
    with open(os.path.expanduser(args.result_b)) as fb:
        doc_b = json.load(fb)
    report = render_comparison_markdown(doc_a, doc_b, label_a=args.label_a, label_b=args.label_b)
    if args.output:
        out_path = os.path.abspath(os.path.expanduser(args.output))
        os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
        with open(out_path, "w") as f:
            f.write(report)
        print(f"Wrote comparison report to {out_path}", flush=True)
    else:
        sys.stdout.write(report)
    return 0


# ─── CLI parser ───────────────────────────────────────────────────────────


def _add_shared_bench_flags(p):
    p.add_argument(
        "--cart",
        action="append",
        default=[],
        help="benchmark cart '<label>=<path.cmx>' (repeatable)",
    )
    p.add_argument("--workloads", default=DEFAULT_WORKLOADS, help="comma-separated workloads")
    p.add_argument("--modes", default=DEFAULT_MODES, help="comma-separated benchmark modes")
    p.add_argument("--soak-seconds", type=float, default=180.0, help="duration for soak mode (s)")
    p.add_argument(
        "--soak-workloads",
        default="lit3d",
        help="comma-separated workloads to run in soak mode, or 'all' (default: lit3d)",
    )
    p.add_argument("--fixed-seconds", type=float, default=8.0, help="duration for fixed modes (s)")
    p.add_argument("--step-seconds", type=float, default=2.5, help="duration per ramp step (s)")
    p.add_argument("--entities", type=int, default=None, help="override fixed-mode entity count")
    p.add_argument("--lighting", default=None, help="optional lit3d lighting flag (pbr|lambert|vertex)")
    p.add_argument("--extra-arg", action="append", default=[], help="extra user CLI arg passed to carts")
    p.add_argument(
        "--cart-arg-prefix",
        action="append",
        default=[],
        help="override arg prefix for a cart '<label>=<prefix>' (e.g. godot-compat=--)",
    )
    p.add_argument("--home-cycles", type=int, default=3, help="Home/Resume latency cycles per cart (0 to skip)")
    p.add_argument("--cooldown-seconds", type=float, default=2.0, help="pause between runs (s)")
    p.add_argument("--launch-timeout", type=float, default=45.0, help="max wait for cold first frame (s)")
    p.add_argument(
        "--allow-headless",
        action="store_true",
        help="proceed even when wlr-randr reports no active Wayland display output",
    )
    p.add_argument("--out-dir", default=None, help="output directory for summary.json, summary.md, and raw logs")


def build_parser():
    rt = default_runtime_dir()
    p = argparse.ArgumentParser(
        prog="sbc_bench.py",
        description=(__doc__ or "").splitlines()[0],
    )
    sub = p.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="run benchmark matrix against local couchmix-supervisor")
    _add_shared_bench_flags(p_run)
    p_run.add_argument("--socket", default=os.path.join(rt, "couchmix.sock"))
    p_run.add_argument("--results", default=os.path.expanduser("~/couchmix/results"))
    p_run.add_argument("--carts-dir", default=os.path.expanduser("~/couchmix/carts"))
    p_run.add_argument("--saves-dir", default=os.path.expanduser("~/couchmix/saves"))
    p_run.add_argument("--caches-dir", default=None, help="Mesa shader caches dir (default: ~/couchmix/caches)")
    p_run.add_argument("--keep-installed", action="store_true", help="leave staged dev carts in --carts-dir")
    claim.add_args(p_run)

    p_rem = sub.add_parser("remote", help="claim remote console, stage carts, run matrix, and pull results")
    p_rem.add_argument("--host", required=True, help="SSH target, e.g. couchmix@rock-5c.local")
    _add_shared_bench_flags(p_rem)
    p_rem.add_argument("--staging-dir", default="~/couchmix-bench-staging", help="staging directory on remote host")
    p_rem.add_argument(
        "--transport",
        choices=("auto", "rsync", "scp", "ssh"),
        default="auto",
        help="file transfer transport (use 'ssh' when only ssh+claim.sh are pre-approved)",
    )
    p_rem.add_argument("--claim-minutes", type=int, default=45, help="claim duration in minutes")
    p_rem.add_argument("--what", default="sbc_bench remote run", help="claim description")
    claim.add_args(p_rem)

    p_cmp = sub.add_parser("compare", help="compare two summary.json files into a Markdown report")
    p_cmp.add_argument("result_a", help="baseline summary.json (e.g. Pi 5 or Engine A)")
    p_cmp.add_argument("result_b", help="target summary.json (e.g. ROCK 5C or Engine B)")
    p_cmp.add_argument("-o", "--output", default=None, help="write Markdown report to file instead of stdout")
    p_cmp.add_argument("--label-a", default=None, help="display label override for result A")
    p_cmp.add_argument("--label-b", default=None, help="display label override for result B")

    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "run":
        return cmd_run(args)
    if args.command == "remote":
        return cmd_remote(args)
    if args.command == "compare":
        return cmd_compare(args)
    parser.error(f"unknown subcommand: {args.command!r}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
