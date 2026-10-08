#!/usr/bin/env python3
"""Sweep a list of carts through the console (milestone 009, task 3).

  cart_sweep.py [--list carts.json] [--only name,name] [--source url|file]
                [--pad uinput|none] [--sound disk:<file>|pipewire|none]
                [--seconds 20] [--results DIR] [--carts DIR] [--socket PATH]

It talks to a running console's supervisor through its socket, as the
bench does, so it runs wherever the bench runs: in the sim
(sim/run-checks.sh sweep, which also sets up the sound) and on the Pi. For
each cart in the list (bench/carts.json):

  validator    --source url (the default) adds the cart to the library by
               its URL, so the download and the install-time validator run
               as they do for a player; the console needs the network.
               --source file copies it into --carts as a dev cart (from
               --cache, fetched there if it's missing), and the validator
               runs at launch. The verdict is the record's state or the
               launch's refusal.
  first frame  seconds from the launch command to the runner's first frame
               (the supervisor's first_frame event).
  input        a second after the first frame, a uinput pad's press shows
               as a changed frame: grim shots before and after each press
               (Start, A, the d-pad, X, Y, B, the left stick, until one
               shows), leaving out the pixels that change on their own. It
               has to show twice, in two rounds: once could be the cart's
               own timed event. Or, for a cart whose list entry names an
               input_log line, that line in the run's log. The runner's L
               line, which gives the pad a slot, is reported too.
  fps          frames over --seconds after the input check (the run's
               .frames), and the worst frame time.
  memory       the runner's peak resident set (VmHWM), read before Quit; the
               scope's memory.peak instead when the supervisor runs games in
               one (the Pi).
  sound        disk:<file>, for the sim: the supervisor runs games with
               SDL's disk audio driver writing to <file>, and the sweep reads
               what the game played. pipewire: pw-record on the default
               sink's monitor while the game runs, the HDMI method of
               milestones 001 and 006, for the Pi (not run there yet).
  home         Home, then Resume: paused, no frames while paused, and a
               frame after the resume.
  save         Quit: terminated as a quit, and the save on disk. The runner
               writes a save only when its region isn't all zeros and has
               changed: every 10 s while playing (the supervisor's
               --save-every), on Home, and on Quit. Each write is reported
               with which of those it came in.

It waits while someone else holds the Pi's claim (pi/claim.py): --who is
yours, --no-wait gives up (exit 75).

A cart the list expects to be refused must be refused for the reason the
list names, with a sentence, and the console must be idle after.

Writes <results>/sweep-<time>/summary.{json,md}, a screenshot of each cart
playing, and the screenshot that showed the input. Exits 1 if a cart
didn't do what the list expects; sound, input and save that didn't show
are reported but don't fail a cart that plays (a cart may have no sound,
or read no pad on its first screen).
"""

import argparse
import array
import hashlib
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
import wave
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from couchmix_bench import Log, Pad, Sup, claim, ms, pct, read_frames  # noqa: E402

PAD_KEY = "couchmix-sweep/pad0"
MASK_PAIRS, NOISE_PAIRS = 6, 3  # input: shot pairs that learn the picture, then measure it
SILENCE_RMS = 1e-3  # -60 dBFS: below it a 100 ms block is silence
# Snowline reads only the left stick.
PRESSES = ["start", "a", "right", "down", "left", "up", "x", "y", "b", "lstick_left", "lstick_right"]



def die_with_parent():
    """In a child, before it runs: SIGTERM when the sweep goes, however it
    goes. A kill skips the finally that stops the recorder: on 2026-10-07 a
    sweep stopped early left pw-record writing a 4 GB file for six hours.
    Linux only (PR_SET_PDEATHSIG); elsewhere a no-op."""
    if sys.platform.startswith("linux"):
        import ctypes
        ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG

def now():
    return time.monotonic()


# ─── screen ───────────────────────────────────────────────────────────────


def grab(path, step=8):
    """A grim shot of the whole output, sampled every step pixels each way:
    (r, g, b) byte strings over the sampled grid. None without grim."""
    if not shutil.which("grim"):
        return None
    r = subprocess.run(["grim", "-t", "ppm", path], capture_output=True)
    if r.returncode != 0:
        return None
    try:
        with open(path, "rb") as f:
            data = f.read()
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    return sample_ppm(data, step)


def sample_ppm(data, step=8):
    """A binary PPM (P6, 8-bit), sampled every step pixels each way."""
    fields, i = [], 0
    while len(fields) < 4:  # P6, width, height, maxval; comments allowed
        while data[i:i + 1].isspace():
            i += 1
        if data[i:i + 1] == b"#":
            i = data.index(b"\n", i) + 1
            continue
        j = i
        while not data[j:j + 1].isspace():
            j += 1
        fields.append(data[i:j])
        i = j
    i += 1
    w, h = int(fields[1]), int(fields[2])
    px = data[i:]
    rows = [px[y * w * 3:(y + 1) * w * 3] for y in range(step // 2, h, step)]
    return tuple(b"".join(row[c::3 * step] for row in rows) for c in range(3))


def changed(a, b, threshold=24):
    """The sampled pixels that differ by more than threshold in a channel."""
    (ra, ga, ba), (rb, gb, bb) = a, b
    return {i for i in range(min(len(ra), len(rb)))
            if abs(ra[i] - rb[i]) > threshold or abs(ga[i] - gb[i]) > threshold
            or abs(ba[i] - bb[i]) > threshold}


def lit_share(a):
    r, g, b = a
    n = sum(1 for i in range(len(r)) if r[i] + g[i] + b[i] > 48)
    return round(100.0 * n / len(r), 1) if r else 0.0


def png(path):
    if shutil.which("grim"):
        subprocess.run(["grim", path], capture_output=True)


# ─── sound ────────────────────────────────────────────────────────────────


def blocks_rms(samples, rate, channels):
    """RMS of each 100 ms block of the first channel."""
    step = max(1, int(rate * 0.1)) * channels
    out = []
    for i in range(0, len(samples) - step + 1, step):
        block = samples[i:i + step:channels * 2]  # every other frame is plenty
        if block:
            out.append(math.sqrt(sum(x * x for x in block) / len(block)))
    return out


def sound_verdict(rms, seconds, peak):
    loud = sum(1 for r in rms if r > SILENCE_RMS)
    res = {"seconds": round(seconds, 1), "sound_s": round(loud / 10, 1),
           "peak_dbfs": round(20 * math.log10(peak), 1) if peak > 0 else None}
    # One block is enough: breakout's only sound until it's played is a
    # 0.2 s bounce as the ball leaves the paddle.
    res["result"] = "yes" if loud else "silent"
    return res


def analyze_disk(path, rate):
    """SDL's disk driver writes what the device was opened with: the
    runner opens it as float stereo (src/main.c)."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return {"result": "no file", "detail": f"{path} wasn't written: no audio device opened"}
    a = array.array("f")
    with open(path, "rb") as f:
        a.frombytes(f.read(size - size % 8))
    if not a:
        return {"result": "silent", "seconds": 0.0}
    peak = max(abs(min(a)), abs(max(a)))
    return sound_verdict(blocks_rms(a, rate, 2), len(a) / 2 / rate, peak)


def analyze_wav(path):
    with wave.open(path) as w:
        ch, rate, width = w.getnchannels(), w.getframerate(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if width != 2:
        return {"result": "error", "detail": f"expected 16-bit, got {width * 8}-bit"}
    a = array.array("h", raw)
    f = [x / 32768.0 for x in a]
    peak = max((abs(x) for x in f), default=0.0)
    return sound_verdict(blocks_rms(f, rate, ch), len(f) / ch / rate, peak)


# ─── the console ──────────────────────────────────────────────────────────


SAVE_WHEN = ("while playing", "on Home", "on Quit")


def save_when(t, t_home, t_quit):
    """Which part of the visit a save written at t came in."""
    if t >= t_quit:
        return "on Quit"
    if t_home is not None and t >= t_home:
        return "on Home"
    return "while playing"


def mem_peak(pid):
    """The runner's VmHWM in bytes. Under systemd-run --scope the pid is
    the runner's own (systemd-run execs it)."""
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Sweep:
    def __init__(self, args):
        self.args = args
        self.out = os.path.join(args.results, "sweep-" + time.strftime("%Y%m%d-%H%M%S"))
        os.makedirs(self.out, exist_ok=True)
        self.events = Log(os.path.join(args.results, "events.jsonl"))
        self.sup = Sup(args.socket)
        self.pad = Pad(phys=PAD_KEY) if args.pad == "uinput" else None

    # ── helpers ──
    def ev(self, kind, since, **match):
        return [e for e in self.events.read(since)
                if e.get("kind") == kind and all(e.get(k) == v for k, v in match.items())]

    def wait_ev(self, kind, since, timeout, **match):
        deadline = now() + timeout
        while now() < deadline:
            found = self.ev(kind, since, **match)
            if found:
                return found[0]
            time.sleep(0.05)
        return None

    def ensure_idle(self):
        st = self.sup.call("status")
        if st.get("state") == "idle":
            return
        m = self.sup.mark()
        self.sup.call("quit")
        if not self.sup.wait_state("idle", m, 10):
            m = self.sup.mark()
            self.sup.call("force_quit")
            self.sup.wait_state("idle", m, 10)

    # ── into the console ──
    def add_by_url(self, cart):
        """(game id, verdict). The verdict is what the library made of it."""
        url = cart["url"]
        if self.args.fresh:
            gid = None
            for g in self.sup.call("library").get("games", []):
                if g.get("url") == url:
                    gid = g["id"]
            if gid:
                self.sup.call("remove", id=gid)
        r = self.sup.call("add", url=url, timeout=10)
        if not r.get("ok"):
            return None, {"result": "refused", "reason": r.get("reason") or r.get("error"),
                          "detail": r.get("detail")}
        gid = r["id"]
        rec = self.sup.call("game", id=gid)["game"]
        if r.get("duplicate") and rec["state"] in ("failed", "not_installed"):
            self.sup.call("download", id=gid)
        t0 = now()
        deadline = t0 + self.args.download_timeout
        while now() < deadline:
            rec = self.sup.call("game", id=gid)["game"]
            if rec["state"] != "downloading" and not rec.get("download"):
                break
            time.sleep(0.5)
        verdict = {"state": rec["state"], "download_s": round(now() - t0, 1), "size": rec.get("size")}
        if rec["state"] == "installed":
            verdict["result"] = "ok"
        elif rec["state"] == "unplayable":
            u = rec.get("unplayable") or {}
            verdict.update(result="refused", reason=u.get("reason"), detail=u.get("detail"),
                           source=u.get("source"))
        else:
            err = rec.get("error") or {}
            verdict.update(result="failed", reason=err.get("kind") or rec["state"],
                           detail=err.get("detail"))
        if cart.get("sha256") and rec.get("sha256") and rec["sha256"] != cart["sha256"]:
            verdict["sha256_differs"] = rec["sha256"]
        return gid, verdict

    def push_file(self, cart):
        """Copy the cart into --carts as <name>.wasc, from --cache (fetched
        there first if it's missing). The validator runs at launch."""
        name = cart["name"] + ".wasc"
        src = cart.get("file") and os.path.join(os.path.dirname(self.args.list), cart["file"])
        if not src:
            src = os.path.join(self.args.cache, os.path.basename(cart["url"]))
            if not os.path.isfile(src):
                os.makedirs(self.args.cache, exist_ok=True)
                with urllib.request.urlopen(cart["url"], timeout=60) as resp, open(src + ".part", "wb") as f:
                    shutil.copyfileobj(resp, f)
                os.replace(src + ".part", src)
        verdict = {"size": os.path.getsize(src)}
        if cart.get("sha256"):
            got = sha256(src)
            if got != cart["sha256"]:
                verdict["sha256_differs"] = got
        dst = os.path.join(self.args.carts, name)
        shutil.copyfile(src, dst + ".part")
        os.replace(dst + ".part", dst)
        self.sup.call("carts_changed")
        return name, verdict

    def clear_dev_save(self, cart):
        path = os.path.join(self.args.saves, f"dev-{cart['name']}.sav")
        if os.path.exists(path):
            os.replace(path, f"{path}.sweep-{int(time.time())}")

    # ── one cart ──
    def run(self, cart):
        a = self.args
        res = {"name": cart["name"], "expect": cart["expect"], "url": cart.get("url")}
        self.ensure_idle()
        if a.source == "url":
            gid, verdict = self.add_by_url(cart)
            launch = {"game": gid}
            res["validator"] = verdict
            if gid is None:
                return self.finish(cart, res)
            self.sup.call("reset_failures", game=gid)
            if not a.keep_saves:
                self.sup.call("clear_save", id=gid)
        else:
            name, verdict = self.push_file(cart)
            launch = {"cart": name}
            res["validator"] = verdict
            self.sup.call("reset_failures", cart=name)
            if not a.keep_saves:
                self.clear_dev_save(cart)

        if a.sound == "disk" and a.sound_file:
            try:
                os.remove(a.sound_file)
            except OSError:
                pass
        rec_proc = None
        wav = os.path.join(self.out, f"{cart['name']}.wav")
        if a.sound == "pipewire" and shutil.which("pw-record"):
            rec_proc = subprocess.Popen(["pw-record", "-P", "{ stream.capture.sink=true }", "--rate", "48000",
                                         "--channels", "2", "--format", "s16", wav],
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        preexec_fn=die_with_parent)
        try:
            self.play(cart, res, launch)
        finally:
            if rec_proc:
                rec_proc.terminate()
                rec_proc.wait()
            self.ensure_idle()
        if res.get("ran"):
            if a.sound == "disk" and a.sound_file:
                res["sound"] = analyze_disk(a.sound_file, res.get("audio_rate") or 48000)
            elif rec_proc:
                res["sound"] = analyze_wav(wav)
            else:
                res["sound"] = {"result": "not checked"}
            if res.get("audio_rate") is None and res["sound"].get("result") != "yes":
                res["sound"]["detail"] = "the cart has no audio buffer (no 'wasmcart: audio' line)"
                res["sound"]["result"] = "none"
        if a.source == "url" and launch.get("game"):
            g = self.sup.call("game", id=launch["game"]).get("game") or {}
            res["record_after"] = {"state": g.get("state"), "unplayable": g.get("unplayable"),
                                   "last_run": g.get("last_run"), "save": g.get("save")}
        return self.finish(cart, res)

    def play(self, cart, res, launch):
        a = self.args
        t0 = now()
        m = self.sup.mark()
        r = self.sup.call("launch", **launch)
        res["launch"] = {k: r.get(k) for k in ("ok", "reason", "detail", "error") if r.get(k) is not None}
        if not r.get("ok"):
            return
        pid = r.get("pid")
        # Running (its first frame), or gone: refused, crashed, killed.
        deadline = t0 + a.launch_timeout
        state = None
        while now() < deadline:
            e = self.sup.wait(lambda e: e.get("event") in ("terminated", "rejected", "disconnected")
                              or (e.get("event") == "state" and e.get("state") == "running"), m, 0.5)
            if e:
                state = e
                break
        info = self.wait_ev("runner_info", t0, 0.5)
        if info:
            res["abi"], res["save_size"] = info.get("abi"), info.get("save_size")
            res["loaded_s"] = round(info["t"] - t0, 2)
        if not state or state.get("event") != "state":
            ended = self.wait_ev("terminated", t0, 5)
            res["ended"] = {k: (ended or state or {}).get(k) for k in ("reason", "detail", "rc")}
            if not state:
                res["ended"]["reason"] = res["ended"].get("reason") or "no first frame"
            res["log_tail"] = self.log_tail()
            png(os.path.join(self.out, f"{cart['name']}-after.png"))
            return
        ff = self.wait_ev("first_frame", t0, 2)
        res["first_frame_s"] = round(ff["launch_s"], 2) if ff else None
        launch_ev = self.wait_ev("launch", t0, 2)
        frames_path = launch_ev["frames"] if launch_ev else None
        log_path = launch_ev["log"] if launch_ev else None
        save_path = launch_ev["save"] if launch_ev else None
        res["ran"] = True

        # Input first, a second after the first frame: what a press starts
        # (a game, its music) then plays during the fps window, where the
        # sound is heard. The press is held for the frame rate so far.
        t_ff = ff["t"] if ff else now()
        time.sleep(max(0.0, t_ff + 1.0 - now()))
        res["audio_rate"] = self.audio_rate(log_path)
        peak = mem_peak(pid)
        if self.sup.call("status").get("state") == "running":
            so_far = self.fps(frames_path, t_ff, now())
            res["input"] = self.guard(self.input_check, cart, t0, so_far, log_path)

        # fps, and the memory high-water mark as it goes
        window = (now(), now() + a.seconds)
        while now() < window[1]:
            peak = max(filter(None, [peak, mem_peak(pid)]), default=None)
            if self.sup.call("status").get("state") not in ("running",):
                break
            time.sleep(1.0)
        res["fps"] = self.fps(frames_path, *window)
        png(os.path.join(self.out, f"{cart['name']}-play.png"))

        if self.sup.call("status").get("state") == "running":
            res["home"] = self.guard(self.home_resume, frames_path)
        peak = max(filter(None, [peak, mem_peak(pid)]), default=None)

        # Quit, and the save
        t_quit = now()
        m = self.sup.mark()
        self.sup.call("quit")
        self.sup.wait_state("idle", m, 15)
        term = self.wait_ev("terminated", t_quit, 5) or self.wait_ev("terminated", t0, 1)
        res["ended"] = {k: (term or {}).get(k) for k in ("reason", "detail", "rc")}
        if term and term.get("memory_peak"):
            res["memory"] = {"peak_mb": round(term["memory_peak"] / 2**20), "from": "scope memory.peak"}
        elif peak:
            res["memory"] = {"peak_mb": round(peak / 2**20), "from": "runner VmHWM"}
        res["save"] = self.save_check(res.get("save_size"), save_path, t0, t_quit,
                                      (res.get("home") or {}).get("t_home"))
        if res["ended"].get("reason") != "quit":
            res["log_tail"] = self.log_tail()

    def guard(self, fn, *args):
        """One check's exception is that check's result, not the cart's."""
        try:
            return fn(*args)
        except Exception as e:  # noqa: BLE001
            return {"result": "error", "detail": f"{type(e).__name__}: {e}"}

    def fps(self, path, t_start, t_end):
        fr = [f for f in read_frames(path) if t_start <= f[1] <= t_end] if path else []
        if len(fr) < 2:
            return {"fps": 0.0, "frames": len(fr)}
        dts = [b[1] - a[1] for a, b in zip(fr, fr[1:])]
        span = fr[-1][1] - fr[0][1]
        return {"fps": round((len(fr) - 1) / span, 1), "frames": len(fr), "seconds": round(span, 1),
                "frame_ms_p99": ms(pct(dts, 99)), "frame_ms_max": ms(max(dts))}

    def audio_rate(self, log_path):
        try:
            with open(log_path, errors="replace") as f:
                for line in f:
                    if line.startswith("wasmcart: audio ") and "Hz" in line:
                        return int(line.split()[2].rstrip("Hz"))
        except (OSError, ValueError, TypeError):
            pass
        return None

    def log_tail(self, n=8):
        launch = self.ev("launch", 0)
        if not launch:
            return []
        try:
            with open(launch[-1]["log"], errors="replace") as f:
                return f.read().strip().splitlines()[-n:]
        except OSError:
            return []

    def log_has(self, path, text):
        try:
            with open(path, errors="replace") as f:
                return text in f.read()
        except (OSError, TypeError):
            return False

    def input_check(self, cart, t0, fps, log_path):
        out = {}
        slots = [e for e in self.ev("slot", t0) if e.get("key") == PAD_KEY and e.get("connected")]
        out["slot"] = slots[-1]["slot"] if slots else None
        if not self.pad:
            out["result"] = "not checked"
            out["detail"] = "no pad (--pad none)"
            return out
        tmp = os.path.join(self.out, ".shot.ppm")
        if grab(tmp) is None:
            out["result"] = "not checked"
            out["detail"] = "no grim"
            return out
        # Hold a press for at least two of the cart's frames: a slow cart
        # reads the pads once a frame and would miss a short tap.
        rate = (fps or {}).get("fps") or 30
        hold = min(0.6, max(0.1, 2.5 / max(rate, 1)))
        gap = max(0.4, hold + 3.0 / max(rate, 1))
        buttons = cart.get("press") or PRESSES
        if cart.get("input_log"):
            # A cart that answers input in its log rather than on screen
            # (hello_defold) names the line in the list.
            for button in buttons:
                self.pad.tap(button, hold=hold)
                time.sleep(gap)
                if self.log_has(log_path, cart["input_log"]):
                    out.update(result="yes", button=button, seen="log", line=cart["input_log"])
                    break
            else:
                out["result"] = "no visible change"
        else:
            # Twice: a cart's own one-off event (apitest putting up its
            # results) can land in a press's window once, but not twice.
            out.update(self.press_round(cart, buttons, tmp, hold, gap, 1))
            if out["result"] == "yes":
                time.sleep(1.0)
                out["then"] = self.press_round(cart, buttons, tmp, hold, gap, 2)
                if out["then"]["result"] != "yes":
                    out["result"] = "once"
        if out["slot"] is None:  # the L line may come after the first look
            slots = [e for e in self.ev("slot", t0) if e.get("key") == PAD_KEY and e.get("connected")]
            out["slot"] = slots[-1]["slot"] if slots else None
        return out

    def press_round(self, cart, buttons, tmp, hold, gap, n):
        """Press each button until one changes the picture. First, where the
        picture changes on its own (an animation, a moving ball): six pairs
        of shots, a gap apart, mark those pixels. Three more pairs, with
        them left out, are the noise: what changes elsewhere by chance
        (apitest's falling boxes keep finding new places). A press counts
        if it changes three times that many pixels outside the marked ones,
        and at least four: a ball leaving a paddle is a few samples on a
        still screen."""
        shots = [grab(tmp)]
        moving, noise = set(), []
        for k in range(MASK_PAIRS + NOISE_PAIRS):
            time.sleep(gap)
            shots.append(grab(tmp))
            c = changed(shots[-2], shots[-1])
            if k >= MASK_PAIRS:
                noise.append(len(c - moving))
            moving |= c
        total = len(shots[-1][0])
        out = {"lit": lit_share(shots[-1]), "moving_pct": round(100.0 * len(moving) / total, 1)}
        tried = []
        for button in buttons:
            before = grab(tmp)
            self.pad.tap(button, hold=hold)
            time.sleep(gap)
            after = grab(tmp)
            c = changed(before, after)
            new, need = len(c - moving), max(4, 3 * max(noise))
            tried.append({"button": button, "pixels": new, "needed": need})
            if new >= need:
                out.update(result="yes", button=button, pixels=new, needed=need,
                           changed_pct=round(100.0 * len(c) / total, 2))
                png(os.path.join(self.out, f"{cart['name']}-input{n}-{button}.png"))
                return out
            moving |= c
            time.sleep(gap)
            c = changed(after, grab(tmp))
            noise.append(len(c - moving))
            moving |= c
        out.update(result="no visible change", tried=tried)
        return out

    def home_resume(self, frames_path):
        m = self.sup.mark()
        t_home = now()
        r = self.sup.call("home", t=t_home)
        if not r.get("ok") or not self.sup.wait_state("paused", m, 5):
            return {"result": "no", "detail": f"never paused: {r}", "t_home": t_home}
        time.sleep(1.0)
        sus = self.wait_ev("runner_suspended", t_home, 1.0)
        start = sus["runner_us"] / 1e6 if sus else t_home
        t_res = now()
        while_paused = [f for f in read_frames(frames_path) if start + 0.005 < f[1] < t_res]
        m = self.sup.mark()
        self.sup.call("resume", t=t_res)
        if not self.sup.wait_state("running", m, 5):
            return {"result": "no", "detail": "never ran again"}
        first = None
        deadline = now() + 3
        while now() < deadline and first is None:
            after = [f for f in read_frames(frames_path) if f[1] > t_res]
            first = after[0][1] - t_res if after else None
            time.sleep(0.02)
        ok = first is not None and not while_paused
        return {"result": "yes" if ok else "no", "suspended": bool(sus),
                "frames_while_paused": len(while_paused),
                "resume_to_frame_ms": ms(first), "t_home": t_home}

    def save_check(self, save_size, path, t0, t_quit, t_home=None):
        """Whether the save reached the disk, and when each write came:
        while playing (the supervisor runs games with --save-every, 10 s by
        default), on Home (from Home to Quit: suspending writes one), or on
        Quit."""
        if not save_size:
            return {"result": "none", "detail": "no save region"}
        saved = self.ev("saved", t0)
        whens = [save_when(e["t"], t_home, t_quit) for e in saved]
        out = {"save_size": save_size, "writes": len(saved), "on_quit": "on Quit" in whens,
               "when": [w for w in SAVE_WHEN if w in whens]}
        try:
            out["file_bytes"] = os.path.getsize(path)
        except (OSError, TypeError):
            out["file_bytes"] = None
        if out["file_bytes"] == save_size and saved:
            out["result"] = "yes"
        elif not saved:
            out["result"] = "nothing written"
            out["detail"] = "the save region stayed all zeros, or unchanged"
        else:
            out["result"] = "no"
        return out

    # ── verdict ──
    def finish(self, cart, res):
        v = res.get("validator") or {}
        problems, notes = [], []
        if cart["expect"] == "refused":
            want = cart.get("reason")
            got = None
            if v.get("result") == "refused":
                got, detail, where = v.get("reason"), v.get("detail"), "validator"
            elif (res.get("launch") or {}).get("ok") is False:
                got, detail, where = res["launch"].get("reason"), res["launch"].get("detail"), "launch"
            elif res.get("ended") and not res.get("ran"):
                got, detail, where = res["ended"].get("reason"), res["ended"].get("detail"), "runner"
            if got is None:
                problems.append("wasn't refused")
            elif want and got != want:
                problems.append(f"refused as {got}, not {want}")
            elif not detail:
                problems.append("refused without a sentence")
            else:
                res["refused"] = {"by": where, "reason": got, "detail": detail}
            if self.sup.call("status").get("state") != "idle":
                problems.append("console not idle after")
        else:
            if v.get("result") not in ("ok", None):
                problems.append(f"validator: {v.get('reason')}: {v.get('detail')}")
            elif not (res.get("launch") or {}).get("ok"):
                problems.append(f"launch: {res.get('launch')}")
            elif not res.get("ran"):
                problems.append(f"no first frame: {(res.get('ended') or {}).get('reason')}")
            else:
                if not (res.get("fps") or {}).get("fps"):
                    problems.append("no frames")
                if (res.get("home") or {}).get("result") != "yes":
                    problems.append(f"home: {res.get('home')}")
                if (res.get("ended") or {}).get("reason") != "quit":
                    problems.append(f"ended as {(res.get('ended') or {}).get('reason')}")
                for k in ("sound", "input", "save"):
                    r = (res.get(k) or {}).get("result")
                    if r not in ("yes", "none", "not checked"):
                        notes.append(f"{k}: {r}")
            if v.get("sha256_differs"):
                notes.append("the download differs from the list's sha256")
        res["problems"], res["notes"] = problems, notes
        if problems:
            res["result"] = "FAIL"
        elif cart["expect"] == "refused":
            res["result"] = "refused, as expected"
        else:
            res["result"] = "plays" + (" (check notes)" if notes else "")
        return res


# ─── report ───────────────────────────────────────────────────────────────


def cell_validator(r):
    v = r.get("validator") or {}
    if v.get("result") == "refused":
        return f"refused: {v.get('reason')}"
    if v.get("result") == "failed":
        return f"download failed: {v.get('reason')}"
    if (r.get("launch") or {}).get("ok") is False:
        return f"refused at launch: {r['launch'].get('reason')}"
    return "ok"


def cell(r, key):
    d = r.get(key) or {}
    res = d.get("result")
    if key == "sound":
        if res == "yes":
            return f"yes ({d['sound_s']} s, peak {d['peak_dbfs']} dBFS)"
        return res or ""
    if key == "input":
        if res == "yes" and d.get("seen") == "log":
            return f"yes ({d['button']}, in its log)"
        if res == "yes":
            return f"yes ({d['button']}, then {(d.get('then') or {}).get('button')})"
        if res == "once":
            return f"once ({d['button']}), not again"
        if res and d.get("slot") is not None:
            return f"{res}; pad in slot {d['slot']}"
        return res or ""
    if key == "save":
        if res == "yes":
            return f"yes ({d['save_size']} B, {', '.join(d.get('when') or ['when unknown'])})"
        return res or ""
    if key == "home":
        if res == "yes":
            return f"yes ({d['resume_to_frame_ms']} ms)"
        return res or ""
    return ""


def table(results):
    lines = ["| Cart | Validator | First frame | fps | Memory | Sound | Input | Save | Home, Resume | Result |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        if not r.get("ran"):
            why = r.get("refused") or {}
            detail = why.get("detail") or "; ".join(r.get("problems") or [])
            lines.append(f"| {r['name']} | {cell_validator(r)} | | | | | | | | {r['result']}: {detail} |")
            continue
        fps = r.get("fps") or {}
        mem = r.get("memory") or {}
        out = r["result"]
        if r.get("problems") or r.get("notes"):
            out += ": " + "; ".join((r.get("problems") or []) + (r.get("notes") or []))
        lines.append(
            f"| {r['name']} | {cell_validator(r)} | {r.get('first_frame_s')} s | {fps.get('fps')} | "
            f"{mem.get('peak_mb', '')} MB | {cell(r, 'sound')} | {cell(r, 'input')} | {cell(r, 'save')} | "
            f"{cell(r, 'home')} | {out} |")
    return lines


def main():
    rt = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--list", default=os.path.join(HERE, "carts.json"))
    p.add_argument("--only", default="", help="comma-separated cart names")
    p.add_argument("--source", choices=["url", "file"], default="url")
    p.add_argument("--fresh", action="store_true",
                   help="url: remove a game already in the library first (its save stays), so it's "
                        "downloaded and validated again")
    p.add_argument("--keep-saves", action="store_true",
                   help="don't move each game's save aside before it runs")
    p.add_argument("--pad", choices=["uinput", "none"], default="none")
    p.add_argument("--sound", default="none", help="disk:<file>, pipewire or none")
    p.add_argument("--seconds", type=float, default=20)
    p.add_argument("--launch-timeout", type=float, default=40)
    p.add_argument("--download-timeout", type=float, default=600)
    p.add_argument("--socket", default=os.path.join(rt, "couchmix.sock"))
    p.add_argument("--results", default=os.path.expanduser("~/couchmix/results"))
    p.add_argument("--carts", default=os.path.expanduser("~/couchmix/carts"))
    p.add_argument("--saves", default=os.path.expanduser("~/couchmix/saves"))
    p.add_argument("--cache", default=os.path.expanduser("~/couchmix/sweep-cache"),
                   help="--source file: where carts are fetched to")
    claim.add_args(p)
    args = p.parse_args()
    args.sound, _, args.sound_file = args.sound.partition(":")
    if args.sound not in ("disk", "pipewire", "none"):
        p.error("--sound is disk:<file>, pipewire or none")

    with open(args.list) as f:
        carts = json.load(f)["carts"]
    only = set(filter(None, args.only.split(",")))
    carts = [c for c in carts if not only or c["name"] in only]

    claim.require(args)
    sweep = Sweep(args)
    results = []
    for cart in carts:
        print(f"== {cart['name']}", flush=True)
        try:
            res = sweep.run(cart)
        except Exception as e:  # noqa: BLE001 -- report and go on to the next cart
            res = {"name": cart["name"], "expect": cart["expect"], "result": "FAIL",
                   "problems": [f"{type(e).__name__}: {e}"], "notes": []}
            try:
                sweep.ensure_idle()
            except Exception:  # noqa: BLE001
                pass
        results.append(res)
        print("   ", json.dumps(res), flush=True)
    if sweep.pad:
        sweep.pad.close()

    with open(os.path.join(sweep.out, "summary.json"), "w") as f:
        json.dump({"source": args.source, "sound": args.sound, "pad": args.pad,
                   "seconds": args.seconds, "carts": results}, f, indent=2)
    lines = [f"# Cart sweep ({time.strftime('%Y-%m-%d %H:%M')}, --source {args.source}, "
             f"--sound {args.sound}, --pad {args.pad})", ""] + table(results)
    with open(os.path.join(sweep.out, "summary.md"), "w") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\nwritten to {sweep.out}")
    sys.exit(1 if any(r["result"] == "FAIL" for r in results) else 0)


if __name__ == "__main__":
    main()
