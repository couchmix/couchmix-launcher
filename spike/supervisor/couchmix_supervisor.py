#!/usr/bin/env python3
"""Spike supervisor for Couchmix milestones 001 and 002.

Owns the game process. Talks to the launcher (and test harness) over a Unix
socket using one JSON object per line.

Commands (client -> supervisor):
  {"cmd": "list"}                      carts available to launch
  {"cmd": "launch", "cart": "x.wasc"}  start a game
  {"cmd": "pad_lost", "key": ..., "why": "silent|removed"}
                                       a pad in a slot dropped mid-game; the
                                       game is paused
  {"cmd": "set_pads", "pads": {"0": key, ...}}  the launcher's player slots;
                                       handed to the next game, and back to
                                       a restarted launcher in "status"
  {"cmd": "home", "t": <monotonic>}    pause the game and raise the launcher
  {"cmd": "resume", "t": <monotonic>}  raise the game and continue it
  {"cmd": "quit"}                      SIGTERM the game (it saves), then SIGKILL
  {"cmd": "force_quit"}                SIGKILL the game
  {"cmd": "status"}
  {"cmd": "reset_failures", "cart": "x.wasc"}
  {"cmd": "mark", "name": "...", ...}  write a marker into the event log
  {"cmd": "set_pause_mode", "mode": "sigstop|coop"}  spike only

Events (supervisor -> every client):
  {"event": "state", "state": "idle|launching|running|paused", "cart": ...}
  {"event": "terminated", "cart": ..., "reason": ..., "detail": ...}
  {"event": "rejected", "cart": ..., "reason": ..., "detail": ...}
  {"event": "pad_lost", "key": ..., "slot": ..., "why": ...}
  {"event": "slots", "slots": {"0": {"key": ..., "connected": true}, ...}}
      while a game runs, every time the runner reports a slot change

Every command and event is also appended to <results>/events.jsonl with a
CLOCK_MONOTONIC timestamp, which is the same clock the runner's heartbeat
uses, so latencies can be computed across processes.
"""

import argparse
import json
import os
import selectors
import signal
import socket
import subprocess
import sys
import threading
import time
import zipfile

PAGE = 64 * 1024


# ─── Cart inspection ──────────────────────────────────────────────────────

def _leb(buf, pos):
    result = shift = 0
    while True:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            return result, pos


def _limits(buf, pos):
    flags = buf[pos]
    pos += 1
    lo, pos = _leb(buf, pos)
    hi = None
    if flags & 0x01:
        hi, pos = _leb(buf, pos)
    return lo, hi, pos


def wasm_facts(wasm):
    """Return (min_pages, max_pages or None, imports_gl) for a wasm module.

    Memory 0 may be defined or imported. A cart is a GL cart iff it imports
    from the "gl" module (the spec's ground truth)."""
    if wasm[:4] != b"\0asm":
        raise ValueError("not a wasm module")
    pos = 8
    mem = (0, 0)
    imports_gl = False
    while pos < len(wasm):
        sid = wasm[pos]
        size, pos = _leb(wasm, pos + 1)
        end = pos + size
        if sid == 2:  # imports
            count, p = _leb(wasm, pos)
            for _ in range(count):
                n, p = _leb(wasm, p)
                if wasm[p:p + n] == b"gl":
                    imports_gl = True
                p += n
                n, p = _leb(wasm, p)
                p += n
                kind = wasm[p]
                p += 1
                if kind == 0:
                    _, p = _leb(wasm, p)
                elif kind == 1:
                    p += 1
                    _, _, p = _limits(wasm, p)
                elif kind == 2:
                    lo, hi, p = _limits(wasm, p)
                    mem = (lo, hi)
                elif kind == 3:
                    p += 2
                elif kind == 4:
                    p += 1
                    _, p = _leb(wasm, p)
        elif sid == 5:  # memory
            count, p = _leb(wasm, pos)
            if count:
                lo, hi, _ = _limits(wasm, p)
                mem = (lo, hi)
        pos = end
    return mem[0], mem[1], imports_gl


def inspect_cart(path):
    """Read what the pre-launch checks need without instantiating anything."""
    info = {"bytes": os.path.getsize(path)}
    if path.endswith(".wasm"):
        wasm = open(path, "rb").read()
        manifest = {}
    else:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            manifest = json.loads(z.read("manifest.json")) if "manifest.json" in names else {}
            wasm = z.read(manifest.get("entry", "cart.wasm"))
    lo, hi, info["gl"] = wasm_facts(wasm)
    info["manifest"] = manifest
    info["mem_min_bytes"] = lo * PAGE
    # No declared maximum means the wasm32 ceiling.
    info["mem_max_bytes"] = (hi if hi is not None else 65536) * PAGE
    info["mem_max_declared"] = hi is not None
    info["net_domains"] = (manifest.get("net") or {}).get("domains", [])
    return info


# ─── Small helpers ────────────────────────────────────────────────────────

def parse_bytes(s):
    s = str(s).strip().upper()
    mult = {"K": 1 << 10, "M": 1 << 20, "G": 1 << 30}
    if s and s[-1] in mult:
        return int(float(s[:-1]) * mult[s[-1]])
    return int(s)


def sd_notify(msg):
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(msg.encode(), addr)
    except OSError:
        pass


class EventLog:
    def __init__(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.f = open(path, "a", buffering=1)
        self.lock = threading.Lock()

    def write(self, kind, **fields):
        rec = {"t": time.monotonic(), "kind": kind, **fields}
        with self.lock:
            self.f.write(json.dumps(rec) + "\n")
        return rec


# ─── Game process ─────────────────────────────────────────────────────────

class Game:
    def __init__(self, cart, proc, hb_read_fd, unit, log_path, frames_path):
        self.cart = cart
        self.proc = proc
        self.pid = proc.pid
        self.hb = os.fdopen(hb_read_fd, "r", buffering=1)
        self.unit = unit
        self.log_path = log_path
        self.frames = open(frames_path, "w", buffering=1)  # the bench reads it live
        self.started = time.monotonic()
        self.first_frame = None
        self.last_beat = None
        self.paused = False
        self.kill_reason = None  # set when the supervisor decides to kill
        self.kill_detail = None
        self.cgroup = None
        self.oom_kills = 0


class Supervisor:
    def __init__(self, args):
        self.args = args
        self.events = EventLog(os.path.join(args.results, "events.jsonl"))
        self.lock = threading.RLock()
        self.clients = []
        # Player slots: {"0": {"key": ..., "connected": bool}}. The launcher
        # owns them in the library; the runner owns them during a game.
        self.slots = {}
        self.state = "idle"
        self.game = None
        self.failures = {}  # cart -> consecutive abnormal exits
        self.launch_seq = 0
        self.mem_max = parse_bytes(args.memory_max)
        self.mem_budget = parse_bytes(args.memory_budget or args.memory_max)
        self.max_cart = parse_bytes(args.max_cart_bytes)

    # ── client I/O ──
    def broadcast(self, msg):
        line = (json.dumps(msg) + "\n").encode()
        for c in list(self.clients):
            try:
                c.sendall(line)
            except OSError:
                self.drop_client(c)

    def reply(self, conn, msg):
        try:
            conn.sendall((json.dumps(msg) + "\n").encode())
        except OSError:
            self.drop_client(conn)

    def drop_client(self, c):
        if c in self.clients:
            self.clients.remove(c)
        try:
            c.close()
        except OSError:
            pass

    def set_state(self, state):
        self.state = state
        cart = self.game.cart if self.game else None
        self.events.write("state", state=state, cart=cart)
        self.broadcast({"event": "state", "state": state, "cart": cart})

    # ── focus ──
    def focus(self, app_id):
        t0 = time.monotonic()
        ok = True
        if self.args.focus == "wlrctl":
            r = subprocess.run(["wlrctl", "toplevel", "focus", f"app_id:{app_id}"],
                               capture_output=True, text=True)
            ok = r.returncode == 0
        self.events.write("focus", app_id=app_id, ok=ok, took=time.monotonic() - t0)
        return ok

    # ── launch ──
    def precheck(self, cart, path):
        try:
            info = inspect_cart(path)
        except Exception as e:  # noqa: BLE001 -- any parse failure is a reject
            return None, ("malformed", f"could not read cart: {e}")
        if info["bytes"] > self.max_cart:
            return info, ("cart_too_large", f"{info['bytes']} bytes > {self.max_cart}")
        # Most carts declare no memory maximum, so the declared maximum can't
        # gate launches; the cgroup's MemoryMax is the real limit. A cart whose
        # INITIAL memory is over budget can never run, so that one is rejected.
        if info["mem_min_bytes"] > self.mem_budget:
            return info, ("memory_over_budget",
                          f"needs {info['mem_min_bytes'] >> 20} MiB at start > budget {self.mem_budget >> 20} MiB")
        if self.args.reject_declared_max and info["mem_max_bytes"] > self.mem_budget:
            what = "declares" if info["mem_max_declared"] else "has no maximum, so may use"
            return info, ("memory_over_budget",
                          f"{what} {info['mem_max_bytes'] >> 20} MiB > budget {self.mem_budget >> 20} MiB")
        if self.failures.get(cart, 0) >= self.args.max_failures:
            return info, ("repeated_failures",
                          f"failed {self.failures[cart]} times in a row; reset to try again")
        return info, None

    def launch(self, cart, extra_args=(), pads=None):
        with self.lock:
            if self.game:
                return {"ok": False, "error": "a game is already running"}
            path = os.path.join(self.args.carts, os.path.basename(cart))
            if not os.path.exists(path):
                return {"ok": False, "error": f"no such cart: {cart}"}
            info, problem = self.precheck(cart, path)
            self.events.write("precheck", cart=cart, info=info, problem=problem)
            if problem:
                reason, detail = problem
                self.broadcast({"event": "rejected", "cart": cart, "reason": reason, "detail": detail})
                return {"ok": False, "reason": reason, "detail": detail}

            self.launch_seq += 1
            run_dir = os.path.join(self.args.results, "runs")
            os.makedirs(run_dir, exist_ok=True)
            stem = f"{self.launch_seq:03d}-{os.path.splitext(cart)[0]}"
            log_path = os.path.join(run_dir, stem + ".log")
            frames_path = os.path.join(run_dir, stem + ".frames")

            r, w = os.pipe()
            env = dict(os.environ)
            env["COUCHMIX_HEARTBEAT_FD"] = str(w)
            env["SDL_VIDEO_WAYLAND_WMCLASS"] = "couchmix-game"
            env["SDL_VIDEO_X11_WMCLASS"] = "couchmix-game"
            # SDL drops gamepad input for a window without keyboard focus, and
            # a seat with only gamepads attached has no keyboard to focus.
            env["SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS"] = "1"
            # Read pads through evdev and the kernel drivers only. With
            # hidraw access SDL would switch to its HIDAPI drivers, and the
            # launcher and the game would each send the pad their own init,
            # LED and rumble commands.
            env["SDL_JOYSTICK_HIDAPI"] = "0"
            # The bottom face button is A, whatever is printed on it, as the
            # cart ABI says. The launcher does the same.
            env["SDL_GAMECONTROLLER_USE_BUTTON_LABELS"] = "0"
            # Sticky player slots, seeded with the launcher's numbering.
            pads = self.slots if pads is None else pads
            env["COUCHMIX_PAD_SLOTS"] = ",".join(
                f"{slot}={v['key'] if isinstance(v, dict) else v}" for slot, v in sorted(pads.items())
                if (v['key'] if isinstance(v, dict) else v))
            env["COUCHMIX_KEYBOARD_PAD"] = "1" if self.args.keyboard_pad else "0"
            # Explicit, because SDL2 prefers X11 whenever DISPLAY is set and
            # labwc exports one for Xwayland: left alone, every game would run
            # through Xwayland.
            if self.args.video_driver:
                env["SDL_VIDEODRIVER"] = self.args.video_driver
            if info.get("gl") and self.args.gl_video_driver:
                env["SDL_VIDEODRIVER"] = self.args.gl_video_driver
            for kv in self.args.game_env:
                k, _, v = kv.partition("=")
                env[k] = v
            cmd = [self.args.runner, path] + self.args.runner_arg + list(extra_args)
            unit = None
            if self.args.scope:
                unit = f"couchmix-game-{os.getpid()}-{self.launch_seq}"
                cmd = ["systemd-run", "--user", "--scope", "--quiet", f"--unit={unit}",
                       "-p", f"MemoryMax={self.mem_max}",
                       "-p", "MemorySwapMax=0",
                       "-p", f"TasksMax={self.args.tasks_max}",
                       "-p", f"CPUWeight={self.args.game_cpu_weight}",
                       "--"] + cmd
            logf = open(log_path, "w")
            proc = subprocess.Popen(cmd, env=env, pass_fds=(w,), stdout=logf,
                                    stderr=subprocess.STDOUT, start_new_session=True)
            os.close(w)
            logf.close()
            self.game = Game(cart, proc, r, unit, log_path, frames_path)
            self.write_pidfile()
            self.events.write("launch", cart=cart, pid=proc.pid, unit=unit, cmd=cmd, gl=info.get("gl"),
                              video_driver=env.get("SDL_VIDEODRIVER"),
                              log=log_path, frames=frames_path)
            threading.Thread(target=self.read_heartbeat, args=(self.game,), daemon=True).start()
            threading.Thread(target=self.wait_game, args=(self.game,), daemon=True).start()
            self.set_state("launching")
            return {"ok": True, "pid": proc.pid, "unit": unit}

    def read_heartbeat(self, game):
        for line in game.hb:
            parts = line.split()
            if len(parts) == 5 and parts[0] == "L":
                self.slot_changed(game, int(parts[1]), parts[3] == "1", parts[4], int(parts[2]))
                continue
            if len(parts) != 3:
                continue
            kind, frame, us = parts[0], int(parts[1]), int(parts[2])
            now = time.monotonic()
            game.last_beat = now
            if kind == "F":
                game.frames.write(f"{frame} {us}\n")
                if game.first_frame is None:
                    game.first_frame = now
                    self.events.write("first_frame", cart=game.cart,
                                      launch_s=now - game.started, runner_us=us)
                    with self.lock:
                        if self.game is game and self.state == "launching":
                            self.set_state("running")
                            if self.args.focus_game_on_launch:
                                self.focus("couchmix-game")
            elif kind in "SR":
                self.events.write("runner_" + {"S": "suspended", "R": "resumed"}[kind],
                                  frame=frame, runner_us=us)
        game.frames.flush()

    def slot_changed(self, game, slot, connected, key, us):
        """The runner gave a pad a slot, or saw the pad in a slot leave."""
        game.last_beat = time.monotonic()
        with self.lock:
            self.slots[str(slot)] = {"key": key, "connected": connected}
            self.events.write("slot", cart=game.cart, slot=slot, key=key,
                              connected=connected, runner_us=us)
            self.broadcast({"event": "slots", "slots": self.slots})

    def pad_lost(self, key, why, t_seen=None):
        """A pad playing this game dropped: pause, as a console does.

        Pausing also stops the game acting on the input the pad was holding
        when it went, which it would otherwise keep until the kernel gave up
        on the link.
        """
        with self.lock:
            slot = next((int(s) for s, v in self.slots.items() if v["key"] == key), None)
            self.events.write("pad_lost", key=key, slot=slot, why=why, t_seen=t_seen)
            if slot is None or self.state != "running":
                return {"ok": True, "paused": False}
            r = self.home(t_seen)
            self.broadcast({"event": "pad_lost", "key": key, "slot": slot, "why": why})
            return {"ok": True, "paused": r.get("ok", False)}

    def mute_rumble(self, mute):
        """Silence every pad's force feedback, or bring it back.

        A runner stopped with SIGSTOP can't stop a rumble it started. FF_GAIN
        scales every effect on the device, from every process, and any
        process allowed to open the node can set it.
        """
        try:
            from evdev import InputDevice, ecodes, list_devices
        except ImportError:
            return 0
        n = 0
        for path in list_devices():
            try:
                dev = InputDevice(path)
                if ecodes.FF_GAIN in dev.capabilities().get(ecodes.EV_FF, []):
                    dev.write(ecodes.EV_FF, ecodes.FF_GAIN, 0 if mute else 0xFFFF)
                    n += 1
                dev.close()
            except OSError:
                pass
        return n

    def cgroup_of(self, pid):
        try:
            for line in open(f"/proc/{pid}/cgroup"):
                if line.startswith("0::"):
                    return "/sys/fs/cgroup" + line[3:].strip()
        except OSError:
            pass
        return None

    def read_oom_kills(self, game):
        if not game.cgroup:
            return
        try:
            for line in open(os.path.join(game.cgroup, "memory.events")):
                k, v = line.split()
                if k == "oom_kill":
                    game.oom_kills = max(game.oom_kills, int(v))
        except OSError:
            pass

    def wait_game(self, game):
        rc = game.proc.wait()
        self.read_oom_kills(game)
        with self.lock:
            reason, detail = game.kill_reason, game.kill_detail
            if not reason:
                reason, detail = self.classify_exit(game, rc)
            normal = reason in ("exited", "quit")
            self.failures[game.cart] = 0 if normal else self.failures.get(game.cart, 0) + 1
            rec = self.events.write("terminated", cart=game.cart, rc=rc, reason=reason,
                                    detail=detail, ran_s=time.monotonic() - game.started,
                                    consecutive_failures=self.failures[game.cart])
            if game.unit:
                subprocess.run(["systemctl", "--user", "reset-failed", game.unit + ".scope"],
                               capture_output=True)
            self.game = None
            if game.paused and self.args.pause == "sigstop":
                self.mute_rumble(False)
            self.write_pidfile()
            self.broadcast({"event": "terminated", "cart": rec["cart"], "reason": reason,
                            "detail": detail})
            self.focus("couchmix-launcher")
            self.set_state("idle")

    def classify_exit(self, game, rc):
        log = ""
        try:
            log = open(game.log_path, errors="replace").read()[-20000:]
        except OSError:
            pass
        if game.oom_kills or (game.unit and self.unit_result(game.unit) == "oom-kill"):
            if game.unit:
                return "oom", f"killed at MemoryMax={self.mem_max >> 20} MiB"
            return "oom", "killed by the kernel OOM killer"
        if "cart trapped" in log:
            return "trap", "the cart hit a WebAssembly trap"
        if "failed to load" in log:
            return "load_failed", "the runner could not load the cart"
        if rc == 0:
            return "exited", None
        if rc < 0:
            return "crashed", f"signal {signal.Signals(-rc).name}"
        return "crashed", f"exit code {rc}"

    def unit_result(self, unit):
        r = subprocess.run(["systemctl", "--user", "show", "-p", "Result", "--value",
                            unit + ".scope"], capture_output=True, text=True)
        return r.stdout.strip()

    # ── control ──
    def kill_game(self, reason, detail, sig=signal.SIGKILL):
        game = self.game
        if not game:
            return
        game.kill_reason, game.kill_detail = reason, detail
        self.events.write("kill", cart=game.cart, reason=reason, detail=detail, sig=sig.name)
        try:
            os.kill(game.pid, sig)
            if game.paused and sig != signal.SIGKILL:
                os.kill(game.pid, signal.SIGCONT)
        except ProcessLookupError:
            pass

    def home(self, t_press=None):
        with self.lock:
            game = self.game
            if not game or self.state != "running":
                return {"ok": False, "error": f"no running game (state {self.state})"}
            t0 = time.monotonic()
            os.kill(game.pid, signal.SIGSTOP if self.args.pause == "sigstop" else signal.SIGUSR1)
            game.paused = True
            self.events.write("pause", mode=self.args.pause, t_press=t_press)
            self.set_state("paused")
            self.focus("couchmix-launcher")
            self.events.write("home_done", t_press=t_press, took=time.monotonic() - t0)
            # After the menu is up: scanning the input devices takes ~80 ms
            # on the Pi, and the menu matters more than a short buzz.
            if self.args.pause == "sigstop":
                self.events.write("rumble_muted", pads=self.mute_rumble(True))
            return {"ok": True}

    def resume(self, t_press=None):
        with self.lock:
            game = self.game
            if not game or self.state != "paused":
                return {"ok": False, "error": f"no paused game (state {self.state})"}
            self.focus("couchmix-game")
            os.kill(game.pid, signal.SIGCONT if self.args.pause == "sigstop" else signal.SIGUSR2)
            game.paused = False
            game.last_beat = time.monotonic()  # the watchdog restarts from now
            self.events.write("resume", mode=self.args.pause, t_press=t_press)
            self.set_state("running")
            if self.args.pause == "sigstop":
                self.mute_rumble(False)
            return {"ok": True}

    def quit(self, force=False):
        with self.lock:
            if not self.game:
                return {"ok": False, "error": "no game"}
            if force:
                self.kill_game("force_quit", "force quit from the Home menu")
            else:
                self.kill_game("quit", None, signal.SIGTERM)
                game = self.game
                threading.Timer(self.args.quit_grace, self._quit_timeout, args=(game,)).start()
            return {"ok": True}

    def _quit_timeout(self, game):
        with self.lock:
            if self.game is game:
                self.kill_game("quit_timeout", f"did not exit within {self.args.quit_grace}s of SIGTERM")

    # ── watchdog ──
    def watchdog(self):
        a = self.args
        last_ping = 0.0
        while True:
            time.sleep(0.05)
            if time.monotonic() - last_ping > 1.0:
                sd_notify("WATCHDOG=1")
                last_ping = time.monotonic()
            with self.lock:
                game = self.game
                if not game or game.kill_reason:
                    continue
                if game.cgroup is None:
                    game.cgroup = self.cgroup_of(game.pid)
                self.read_oom_kills(game)
                now = time.monotonic()
                if self.state == "launching" and now - game.started > a.launch_deadline:
                    self.kill_game("launch_timeout", f"no frame within {a.launch_deadline}s")
                elif self.state == "running" and game.last_beat and now - game.last_beat > self.deadline(game, now):
                    self.kill_game("hang", f"no frame for {now - game.last_beat:.1f}s")
                elif (self.state == "paused" and a.pause == "coop" and game.last_beat
                      and now - game.last_beat > a.heartbeat_deadline):
                    self.kill_game("hang", f"no heartbeat while paused for {now - game.last_beat:.1f}s")

    def deadline(self, game, now):
        """Heartbeat deadline for a running game. Engines compile shaders and
        stream assets during their first frames (a Godot cart on the Pi 5 went
        2s+ between its first and second frame), so the launch deadline still
        applies for --warmup seconds after the first frame."""
        a = self.args
        if game.first_frame and now - game.first_frame < a.warmup:
            return max(a.heartbeat_deadline, a.launch_deadline)
        return a.heartbeat_deadline

    # ── stale games from a previous supervisor ──
    def pidfile(self):
        return os.path.join(self.args.runtime_dir, "couchmix-game.pid")

    def write_pidfile(self):
        try:
            if self.game:
                with open(self.pidfile(), "w") as f:
                    f.write(f"{self.game.pid} {self.game.unit or ''}\n")
            elif os.path.exists(self.pidfile()):
                os.remove(self.pidfile())
        except OSError:
            pass

    def reap_stale(self):
        """A game left over from a crashed supervisor has no watchdog and no
        heartbeat reader. Stop it (SIGTERM, so it saves) and start clean."""
        if self.args.scope:
            r = subprocess.run(["systemctl", "--user", "list-units", "--plain", "--no-legend",
                                "couchmix-game-*.scope"], capture_output=True, text=True)
            for line in r.stdout.splitlines():
                unit = line.split()[0]
                self.events.write("reap_stale", unit=unit)
                subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True)
        try:
            pid = int(open(self.pidfile()).read().split()[0])
            os.kill(pid, signal.SIGCONT)
            os.kill(pid, signal.SIGTERM)
            self.events.write("reap_stale", pid=pid)
            for _ in range(30):
                time.sleep(0.1)
                os.kill(pid, 0)
            os.kill(pid, signal.SIGKILL)
        except (OSError, ValueError, IndexError):
            pass
        self.write_pidfile()

    # ── main loop ──
    def handle(self, conn, msg):
        cmd = msg.get("cmd")
        self.events.write("cmd", **{k: v for k, v in msg.items() if k != "t"}, t_client=msg.get("t"))
        if cmd == "list":
            carts = sorted(c for c in os.listdir(self.args.carts) if c.endswith((".wasc", ".wasm")))
            return {"ok": True, "carts": carts, "failures": self.failures}
        if cmd == "launch":
            return self.launch(msg.get("cart", ""), msg.get("args", []), msg.get("pads"))
        if cmd == "home":
            return self.home(msg.get("t"))
        if cmd == "resume":
            return self.resume(msg.get("t"))
        if cmd == "quit":
            return self.quit(force=False)
        if cmd == "force_quit":
            return self.quit(force=True)
        if cmd == "status":
            g = self.game
            return {"ok": True, "state": self.state, "cart": g.cart if g else None,
                    "pid": g.pid if g else None, "pause_mode": self.args.pause,
                    "slots": self.slots}
        if cmd == "pad_lost":
            return self.pad_lost(msg.get("key"), msg.get("why"), msg.get("t"))
        if cmd == "set_pads":
            if self.game:
                return {"ok": False, "error": "the game owns the slots while it runs"}
            pads = msg.get("pads") or {}
            self.slots = {str(k): (v if isinstance(v, dict) else {"key": v, "connected": True})
                          for k, v in pads.items()}
            return {"ok": True}
        if cmd == "reset_failures":
            self.failures.pop(msg.get("cart"), None)
            return {"ok": True}
        if cmd == "mark":
            return {"ok": True}
        if cmd == "set_pause_mode":  # spike only: lets the bench compare modes
            if self.game:
                return {"ok": False, "error": "a game is running"}
            if msg.get("mode") not in ("sigstop", "coop"):
                return {"ok": False, "error": "mode must be sigstop or coop"}
            self.args.pause = msg["mode"]
            return {"ok": True, "pause_mode": self.args.pause}
        return {"ok": False, "error": f"unknown command {cmd!r}"}

    def serve(self):
        path = self.args.socket
        if os.path.exists(path):
            os.remove(path)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(path)
        srv.listen(8)
        sel = selectors.DefaultSelector()
        sel.register(srv, selectors.EVENT_READ)
        bufs = {}
        self.reap_stale()
        threading.Thread(target=self.watchdog, daemon=True).start()
        self.events.write("supervisor_start", pid=os.getpid(), args=vars(self.args))
        sd_notify("READY=1")
        print(f"couchmix-supervisor: listening on {path}", flush=True)
        while True:
            for key, _ in sel.select(timeout=1.0):
                if key.fileobj is srv:
                    conn, _ = srv.accept()
                    sel.register(conn, selectors.EVENT_READ)
                    bufs[conn] = b""
                    with self.lock:
                        self.clients.append(conn)
                    continue
                conn = key.fileobj
                try:
                    data = conn.recv(65536)
                except OSError:
                    data = b""
                if not data:
                    sel.unregister(conn)
                    bufs.pop(conn, None)
                    with self.lock:
                        self.drop_client(conn)
                    continue
                bufs[conn] += data
                while b"\n" in bufs[conn]:
                    line, bufs[conn] = bufs[conn].split(b"\n", 1)
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        self.reply(conn, {"ok": False, "error": "bad json"})
                        continue
                    with self.lock:
                        resp = self.handle(conn, msg)
                    resp["reply_to"] = msg.get("cmd")
                    self.reply(conn, resp)


def main():
    rt = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--socket", default=os.path.join(rt, "couchmix.sock"))
    p.add_argument("--runtime-dir", default=rt)
    p.add_argument("--carts", default=os.path.expanduser("~/couchmix/carts"))
    p.add_argument("--results", default=os.path.expanduser("~/couchmix/results"))
    p.add_argument("--runner", default="wasmcart-run")
    p.add_argument("--runner-arg", action="append", default=[],
                   help="extra runner argument (repeatable), e.g. --runner-arg=--fullscreen")
    p.add_argument("--game-env", action="append", default=[], help="KEY=VALUE for the game")
    p.add_argument("--video-driver", default="wayland" if os.environ.get("WAYLAND_DISPLAY") else "",
                   help="SDL video driver for games (default: wayland when WAYLAND_DISPLAY is set)")
    p.add_argument("--gl-video-driver", default="",
                   help="SDL video driver for GL carts ('' to leave unchanged; x11 sends "
                        "them through Xwayland, which runners before wasmcart-native#3 needed)")
    p.add_argument("--pause", choices=["sigstop", "coop"], default="coop")
    p.add_argument("--keyboard-pad", action=argparse.BooleanOptionalAction, default=False,
                   help="let the keyboard drive pad 0 (off by default: on the Pi the only "
                        "keyboard is usually the TV remote over HDMI-CEC)")
    p.add_argument("--focus", choices=["wlrctl", "none"], default="wlrctl")
    p.add_argument("--focus-game-on-launch", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--scope", action=argparse.BooleanOptionalAction, default=True,
                   help="run each game in a systemd user scope (default on)")
    p.add_argument("--memory-max", default="1G")
    p.add_argument("--memory-budget", default=None,
                   help="largest declared wasm memory allowed (default: --memory-max)")
    p.add_argument("--reject-declared-max", action=argparse.BooleanOptionalAction, default=False,
                   help="also reject carts whose declared (or absent) memory maximum is over budget")
    p.add_argument("--max-cart-bytes", default="256M")
    p.add_argument("--tasks-max", type=int, default=256)
    p.add_argument("--game-cpu-weight", type=int, default=50)
    p.add_argument("--heartbeat-deadline", type=float, default=2.0)
    p.add_argument("--launch-deadline", type=float, default=15.0)
    p.add_argument("--warmup", type=float, default=10.0,
                   help="seconds after the first frame during which the launch deadline still applies")
    p.add_argument("--quit-grace", type=float, default=3.0)
    p.add_argument("--max-failures", type=int, default=3)
    args = p.parse_args()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    Supervisor(args).serve()


if __name__ == "__main__":
    main()
