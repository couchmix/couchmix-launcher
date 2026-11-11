#!/usr/bin/env python3
"""Sweep a list of carts through the console (milestone 009, task 3; on
native carts since milestone 021).

  cart_sweep.py [--list carts.json] [--only name,name] [--source url|file]
                [--pad uinput|none] [--sound disk:<file>|pipewire|none]
                [--seconds 20] [--port 8720] [--results DIR] [--carts DIR]
                [--saves DIR] [--socket PATH]

It talks to a running console's supervisor through its socket, as the
bench does, so it runs wherever the bench runs: in the sim
(sim/run-checks.sh sweep, which also sets up the sound) and on the Pi. The
list (bench/carts.json) names each cart's .cmx: the ports
(bench/ports/build.py builds them into carts/thirdparty) and our own test
carts. For each cart:

  validator    --source url (the default) serves the list's files over
               http on 127.0.0.1:--port, which the library takes from the
               loopback, and adds the cart by its URL there, so the
               download, the range precheck and the install-time validator
               run as they do for a player. A game already in the library
               from an older build of the file is removed (its saves stay)
               and added again. --source file copies it into --carts as a
               dev cart, and the validator runs at launch. The verdict is
               the record's state or the launch's refusal.
  first frame  seconds from the launch command to the game's first frame
               (the supervisor's first_frame event, from the shim's
               heartbeat).
  input        a second after the first frame, a uinput pad's press shows
               as a changed frame: grim shots before and after each press
               (Start, A, the d-pad, X, Y, B, the left stick, until one
               shows), leaving out the pixels that change on their own. It
               has to show twice, in two rounds: once could be the game's
               own timed event. Or, for a cart whose list entry names an
               input_log line, that line in the run's log; not for one whose
               entry says it reads no pad (input: false). The game sees
               couchmix-input's clone of the pad; the pad's slot is
               reported too, and when no press showed, whether the game
               has the clone open (its fds).
  fps          frames over --seconds after the input check (the run's
               .frames), and the worst frame time.
  memory       the game's peak resident set (VmHWM, its pid from the
               supervisor's game_pid event), read before Quit; the scope's
               memory.peak instead when the supervisor runs games in one
               (the Pi).
  sound        disk:<file>, for the sim: the supervisor runs games with
               SDL's disk audio driver writing to <file>, and the sweep reads
               what the game played, as signed 16-bit or float samples,
               whichever the data is. A game that opened no SDL device (an
               OpenAL one) writes nothing. pipewire: pw-record on the default
               sink's monitor while the game runs, the HDMI method of
               milestones 001 and 006, for the Pi.
  home         Home, then Resume: paused (the shim's S line), no frames
               while paused, and a frame after the resume; for a still
               game (still: true, one that presents only when its picture
               changes), the shim's R line will do, and no frames in the
               fps window aren't a failure.
  save         Quit: terminated as a quit, and the save directory: what
               changed in it while playing, between Home and Quit, and
               after the Quit (a game saves as SDL_QUIT reaches it). The
               sweep looks at the directory itself; the supervisor's saved
               events are counted beside it. Not for a cart whose entry
               says it keeps none (save: false).

It waits while someone else holds the Pi's claim (pi/claim.py): --who is
yours, --no-wait gives up (exit 75).

A cart the list expects refused must be refused for the reason the list
names, with a sentence, and the console must be idle after. One it expects
to end (crash, memhog) must end by itself for the reason it names; one it
expects to hang (hang) must stay running when its frames stop, pause via
Home's SIGSTOP fallback, and end cleanly on Quit.

Writes <results>/sweep-<time>/summary.{json,md}, a screenshot of each cart
playing, and the screenshot that showed the input. Exits 1 if a cart
didn't do what the list expects; sound, input and save that didn't show
are reported but don't fail a cart that plays (a game may have no sound,
or read no pad on its first screen).
"""

import argparse
import array
import email.utils
import hashlib
import http.server
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
from couchmix_bench import Log, Pad, Sup, claim, ms, pct, read_frames  # noqa: E402
from runner.saves import scan as scan_saves  # noqa: E402

PAD_KEY = "couchmix-sweep/pad0"
MASK_PAIRS, NOISE_PAIRS = 6, 3  # input: shot pairs that learn the picture, then measure it
SILENCE_RMS = 1e-3  # -60 dBFS: below it a 100 ms block is silence
PRESSES = ["start", "a", "right", "down", "left", "up", "x", "y", "b", "lstick_left", "lstick_right"]
PORT = 8720  # --source url's server: one port, so a cart's URL (its identity) stays the same
EXPECT = ("plays", "refused", "ends", "hangs")
# The supervisor's saved event for a save written on Quit comes a poll or
# two (0.25 s each) after the game has gone: the sweep waits this long for it.
QUIT_SAVE_WAIT_S = 2.0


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
    # One block is enough: a game's only sound on its first screen can be
    # a short effect.
    res["result"] = "yes" if loud else "silent"
    return res


def disk_format(data):
    """What SDL's disk driver wrote: "f32" if the bytes read as plausible
    float samples (all finite, none past +-16, few of the rest vanishingly
    small), else "s16". SDL writes the format the game opened its device
    with, which the sweep isn't told; 16-bit samples read as floats are
    huge, not numbers, or (quiet ones) denormal."""
    f = array.array("f")
    f.frombytes(data[:len(data) - len(data) % 4])
    if not f or not all(math.isfinite(x) and abs(x) <= 16.0 for x in f):
        return "s16"
    nonzero = [x for x in f if x]
    tiny = sum(1 for x in nonzero if abs(x) < 1e-20)
    return "s16" if nonzero and tiny * 10 > len(nonzero) else "f32"


def analyze_disk(path, rate=48000, channels=2, fmt=None):
    """The game's sound from SDL's disk driver: an empty file is a game
    that opened no device (the jail makes the file before the game runs).
    rate and channels are the list's, or a guess: they only scale the
    seconds."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return {"result": "no file", "detail": f"{path} wasn't written"}
    if not data:
        return {"result": "none", "detail": "the game opened no SDL audio device"}
    fmt = fmt or disk_format(data)
    if fmt == "f32":
        a = array.array("f")
        a.frombytes(data[:len(data) - len(data) % 4])
    else:
        a = array.array("h")
        a.frombytes(data[:len(data) - len(data) % 2])
        a = [x / 32768.0 for x in a]
    peak = max((abs(x) for x in a), default=0.0)
    res = sound_verdict(blocks_rms(a, rate, channels), len(a) / channels / rate, peak)
    res["format"] = fmt
    return res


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


# ─── the carts ────────────────────────────────────────────────────────────


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def cart_file(cart, list_path):
    """The cart's .cmx, from the list's path (relative to the list)."""
    return os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(list_path)), cart["file"]))


def add_cart(sup, url, have, fresh=False, timeout=600):
    """The cart at url in the library, its download over: (add's reply, the
    game's record, seconds the download took). The record is None when add
    refused. have is the served file's sha256.

    The library's list has no URLs, so a game it has from url already is
    found by adding it again: add says it's a duplicate. That game is kept
    only if it's this build of the file, installed; another build, one that
    didn't install, or any with fresh, is removed (its saves stay) and
    added again. Kept as it was, a new build of a cart would never come in."""
    r = sup.call("add", url=url, timeout=10)
    if r.get("ok") and r.get("duplicate"):
        rec = sup.call("game", id=r["id"]).get("game") or {}
        if fresh or rec.get("state") != "installed" or rec.get("sha256") != have:
            sup.call("remove", id=r["id"])
            r = sup.call("add", url=url, timeout=10)
    if not r.get("ok"):
        return r, None, 0.0
    gid = r["id"]
    rec = sup.call("game", id=gid)["game"]
    if r.get("duplicate") and rec["state"] in ("failed", "not_installed"):
        sup.call("download", id=gid)
    t0 = now()
    deadline = t0 + timeout
    while now() < deadline:
        rec = sup.call("game", id=gid)["game"]
        if rec["state"] != "downloading" and not rec.get("download"):
            break
        time.sleep(0.5)
    return r, rec, now() - t0


class CartServer:
    """The list's carts over http on the loopback, for --source url: the
    library takes plain http from 127.0.0.1. With Range requests, a strong
    ETag and Last-Modified, as a real host has, so a big cart's range
    precheck runs as it would. files: {"/name.cmx": path}."""

    def __init__(self, files, port=PORT):
        files = dict(files)

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_HEAD(self):  # noqa: N802 -- the stdlib's name
                self.serve(False)

            def do_GET(self):  # noqa: N802
                self.serve(True)

            def serve(self, body):
                path = files.get(self.path.split("?", 1)[0])
                if not path or not os.path.isfile(path):
                    self.send_error(404)
                    return
                st = os.stat(path)
                size = st.st_size
                etag = f'"{st.st_size:x}-{st.st_mtime_ns:x}"'
                start, end, partial = 0, size - 1, False
                rng, if_range = self.headers.get("Range"), self.headers.get("If-Range")
                m = re.fullmatch(r"\s*bytes=(\d*)-(\d*)\s*", rng or "")
                if m and (m.group(1) or m.group(2)) and (if_range is None or if_range == etag):
                    if m.group(1):
                        start = int(m.group(1))
                        end = min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
                    else:
                        start = max(0, size - int(m.group(2)))
                    if start >= size or start > end:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    partial = True
                self.send_response(206 if partial else 200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("ETag", etag)
                self.send_header("Last-Modified", email.utils.formatdate(st.st_mtime, usegmt=True))
                self.send_header("Content-Length", str(end - start + 1))
                if partial:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                if not body:
                    return
                with open(path, "rb") as f:
                    f.seek(start)
                    left = end - start + 1
                    while left > 0:
                        chunk = f.read(min(left, 1 << 20))
                        if not chunk:
                            break
                        try:
                            self.wfile.write(chunk)
                        except OSError:  # the client stopped reading (a precheck's range)
                            return
                        left -= len(chunk)

            def log_message(self, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.httpd.daemon_threads = True
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def url(self, name):
        return f"{self.base}/{name}.cmx"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


# ─── saves ────────────────────────────────────────────────────────────────


def save_verdict(start, home, quit_, end, saved_times, t_quit):
    """What the game saved and when, from scans (runner.saves.scan: total
    bytes, files, fingerprint) of its save directory at the launch, at Home
    (None without one), as Quit was sent and once the game was gone; and
    the supervisor's saved events' times."""
    before_quit = home if home is not None else quit_
    when = []
    if before_quit[2] != start[2]:
        when.append("while playing")
    if home is not None and quit_[2] != home[2]:
        when.append("on Home")
    if end[2] != quit_[2]:
        when.append("on Quit")
    out = {"files": end[1], "bytes": end[0], "when": when, "on_quit": "on Quit" in when,
           "saved_events": len(saved_times)}
    if when and end[1]:
        out["result"] = "yes"
    elif not when:
        out["result"] = "nothing written"
        out["detail"] = "the save directory didn't change"
    else:
        out["result"] = "no"
        out["detail"] = "the save directory changed and was left empty"
    if out["on_quit"] and not any(t >= t_quit for t in saved_times):
        out["watcher"] = "the supervisor sent no saved event for the save on Quit"
    return out


def size_text(n):
    return f"{n / (1 << 20):.1f} MiB" if n >= 1 << 20 else f"{n / 1024:.1f} KiB"


# ─── the console ──────────────────────────────────────────────────────────


def pad_nodes_open(pid):
    """The pad nodes (/dev/input/event*, in the jail: couchmix-input's
    clones) the game holds open, or None if its fds can't be read."""
    try:
        fds = os.listdir(f"/proc/{pid}/fd")
    except OSError:
        return None
    out = set()
    for fd in fds:
        try:
            target = os.readlink(f"/proc/{pid}/fd/{fd}")
        except OSError:
            continue
        if target.startswith("/dev/input/event"):
            out.add(target)
    return sorted(out)


def mem_peak(pid):
    """A process's VmHWM in bytes: the game's own, its pid outside the jail."""
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


class Sweep:
    def __init__(self, args):
        self.args = args
        self.out = os.path.join(args.results, "sweep-" + time.strftime("%Y%m%d-%H%M%S"))
        os.makedirs(self.out, exist_ok=True)
        self.events = Log(os.path.join(args.results, "events.jsonl"))
        self.sup = Sup(args.socket)
        self.pad = Pad(phys=PAD_KEY) if args.pad == "uinput" else None
        self.server = None
        self.key = None  # the running cart's key in the supervisor's events: its game id or file name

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

    def ours(self):
        """Whether the game this cart launched is still the one running. A
        game that has died leaves the launcher in front, and a press meant
        for it would land there (on 2026-10-16 an A after memhog's OOM kill
        launched another cart)."""
        st = self.sup.call("status")
        return st.get("state") == "running" and st.get("cart") == self.key

    def pad_slot(self):
        """The sweep's pad's slot, as the supervisor has it from
        couchmix-input, or None."""
        slots = self.sup.call("status").get("slots") or {}
        return next((int(s) for s, v in slots.items() if isinstance(v, dict) and v.get("key") == PAD_KEY), None)

    # ── into the console ──
    def serve(self, carts):
        files = {f"/{c['name']}.cmx": cart_file(c, self.args.list) for c in carts}
        self.server = CartServer(files, self.args.port)

    def add_by_url(self, cart, path):
        """(game id, verdict). The verdict is what the library made of it."""
        url = self.server.url(cart["name"])
        have = sha256(path)
        r, rec, took = add_cart(self.sup, url, have, self.args.fresh, self.args.download_timeout)
        if not r.get("ok"):
            return None, {"result": "refused", "reason": r.get("reason") or r.get("error"),
                          "detail": r.get("detail")}
        verdict = {"url": url, "state": rec["state"], "download_s": round(took, 1), "size": rec.get("size")}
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
        if cart.get("sha256") and have != cart["sha256"]:
            verdict["sha256_differs"] = have
        return r["id"], verdict

    def push_file(self, cart, path):
        """Copy the cart into --carts as <name>.cmx. The validator runs at
        launch."""
        name = cart["name"] + ".cmx"
        verdict = {"size": os.path.getsize(path)}
        if cart.get("sha256"):
            got = sha256(path)
            if got != cart["sha256"]:
                verdict["sha256_differs"] = got
        dst = os.path.join(self.args.carts, name)
        shutil.copyfile(path, dst + ".part")
        os.replace(dst + ".part", dst)
        self.sup.call("carts_changed")
        return name, verdict

    def clear_dev_save(self, cart):
        """A dev cart's saves are <saves>/<profile>/dev-<name>/: moved aside."""
        profile = self.sup.call("status").get("profile")
        if not profile:
            return
        path = os.path.join(self.args.saves, profile, f"dev-{cart['name']}")
        if os.path.exists(path):
            os.replace(path, f"{path}.sweep-{int(time.time())}")

    # ── one cart ──
    def run(self, cart):
        a = self.args
        res = {"name": cart["name"], "kind": cart.get("kind"), "expect": cart["expect"], "file": cart.get("file")}
        path = cart_file(cart, a.list)
        if not os.path.isfile(path):
            res["validator"] = {"result": "missing", "detail": f"{path} isn't there"
                                + (": build it with bench/ports/build.py" if cart.get("kind") == "port" else "")}
            return self.finish(cart, res)
        self.ensure_idle()
        if a.source == "url":
            gid, verdict = self.add_by_url(cart, path)
            launch = {"game": gid}
            res["validator"] = verdict
            if gid is None:
                return self.finish(cart, res)
            self.sup.call("reset_failures", game=gid)
            if not a.keep_saves:
                self.sup.call("clear_save", id=gid)
        else:
            name, verdict = self.push_file(cart, path)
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
            audio = cart.get("audio") or {}
            if a.sound == "disk" and a.sound_file:
                if audio.get("api") == "openal":
                    res["sound"] = {"result": "not checked",
                                    "detail": "OpenAL: SDL's disk driver doesn't hear it (--sound pipewire does)"}
                else:
                    res["sound"] = analyze_disk(a.sound_file, audio.get("rate", 48000), audio.get("channels", 2),
                                                audio.get("format"))
            elif rec_proc:
                res["sound"] = analyze_wav(wav)
            else:
                res["sound"] = {"result": "not checked"}
        if a.source == "url" and launch.get("game"):
            g = self.sup.call("game", id=launch["game"]).get("game") or {}
            res["record_after"] = {"state": g.get("state"), "unplayable": g.get("unplayable"),
                                   "last_run": g.get("last_run"), "save": g.get("save")}
        return self.finish(cart, res)

    def play(self, cart, res, launch):
        a = self.args
        t0 = now()
        m = self.sup.mark()
        self.key = key = launch.get("game") or launch.get("cart")
        r = self.sup.call("launch", **launch)
        res["launch"] = {k: r.get(k) for k in ("ok", "reason", "detail", "error") if r.get(k) is not None}
        if not r.get("ok"):
            return
        # The save directory as the game starts: empty, unless --keep-saves.
        launch_ev = self.wait_ev("launch", t0, 2, cart=key)
        save_dir = launch_ev.get("save") if launch_ev else None
        save_start = scan_saves(save_dir) if save_dir else None
        # Running (its first frame), or gone: refused, crashed, killed.
        deadline = t0 + a.launch_timeout
        state = None
        while now() < deadline:
            e = self.sup.wait(lambda e: e.get("event") == "disconnected" or (e.get("cart") == key and (
                e.get("event") in ("terminated", "rejected")
                or (e.get("event") == "state" and e.get("state") == "running"))), m, 0.5)
            if e:
                state = e
                break
        info = self.wait_ev("runner_info", t0, 0.5, cart=key)
        if info:
            res["format"], res["save_max"] = info.get("format"), info.get("save_size")
            res["loaded_s"] = round(info["t"] - t0, 2)
        if not state or state.get("event") != "state":
            ended = self.wait_ev("terminated", t0, 5, cart=key)
            res["ended"] = {k: (ended or state or {}).get(k) for k in ("reason", "detail", "rc")}
            if not state:
                res["ended"]["reason"] = res["ended"].get("reason") or "no first frame"
            res["log_tail"] = self.log_tail()
            png(os.path.join(self.out, f"{cart['name']}-after.png"))
            return
        ff = self.wait_ev("first_frame", t0, 2, cart=key)
        res["first_frame_s"] = round(ff["launch_s"], 2) if ff else None
        frames_path = launch_ev["frames"] if launch_ev else None
        log_path = launch_ev["log"] if launch_ev else None
        gp = self.wait_ev("game_pid", t0, 2, cart=key)
        pid = gp.get("pid") if gp else None
        res["ran"] = True

        # Input first, a second after the first frame (or the list's
        # input_after, past a game's intro): what a press starts (a game,
        # its music) then plays during the fps window, where the sound is
        # heard. The press is held for the frame rate so far.
        t_ff = ff["t"] if ff else now()
        time.sleep(max(0.0, t_ff + cart.get("input_after", 1.0) - now()))
        peak = mem_peak(pid) if pid else None
        if self.ours():
            so_far = self.fps(frames_path, t_ff, now())
            res["input"] = self.guard(self.input_check, cart, so_far, log_path)
            if pid and res["input"].get("result") not in ("yes", "not checked"):
                # Whether the pad reached the game at all, when no press
                # showed: a game whose whole screen moves hides its menu's.
                res["input"]["pad_open"] = pad_nodes_open(pid)

        # fps, and the memory high-water mark as it goes
        play_seconds = max(a.seconds, 17.0) if cart["expect"] == "hangs" else a.seconds
        window = (now(), now() + play_seconds)
        while now() < window[1]:
            peak = max(filter(None, [peak, mem_peak(pid) if pid else None]), default=None)
            if not self.ours():
                break
            time.sleep(1.0)
        res["fps"] = self.fps(frames_path, *window)
        png(os.path.join(self.out, f"{cart['name']}-play.png"))

        save_home = None
        if self.ours():
            save_home = scan_saves(save_dir) if save_dir else None
            res["home"] = self.guard(self.home_resume, frames_path, cart.get("still"))
        peak = max(filter(None, [peak, mem_peak(pid) if pid else None]), default=None)

        # Quit, and the save. Only our game: one that has ended is left to
        # run's ensure_idle.
        save_quit = scan_saves(save_dir) if save_dir else None
        t_quit = now()
        if self.sup.call("status").get("cart") == key:
            m = self.sup.mark()
            self.sup.call("quit")
            self.sup.wait_state("idle", m, 15)
        term = self.wait_ev("terminated", t_quit, 5, cart=key) or self.wait_ev("terminated", t0, 1, cart=key)
        res["ended"] = {k: (term or {}).get(k) for k in ("reason", "detail", "rc")}
        if term and term.get("memory_peak"):
            res["memory"] = {"peak_mb": round(term["memory_peak"] / 2**20), "from": "scope memory.peak"}
        elif peak:
            res["memory"] = {"peak_mb": round(peak / 2**20), "from": "game VmHWM"}
        if save_dir:
            save_end = self.save_after_quit(save_dir, save_quit, t_quit, key)
            res["save"] = save_verdict(save_start, save_home, save_quit, save_end,
                                       [e["t"] for e in self.ev("saved", t0, cart=key)], t_quit)
            res["save"]["dir"] = save_dir
            if cart.get("save") is False and res["save"]["result"] == "nothing written":
                res["save"].update(result="none", detail="the cart keeps no save")
        else:
            res["save"] = {"result": "not checked", "detail": "no launch event with the save directory"}
        if res["ended"].get("reason") != "quit":
            res["log_tail"] = self.log_tail()

    def save_after_quit(self, save_dir, save_quit, t_quit, key):
        """The save directory's scan once the game has gone. The
        supervisor's watcher says a save the game wrote as it quit once it
        has settled, a poll after the game has gone, which can be after
        terminated: when the directory changed, a moment's wait for that
        saved event, or the note that the watcher missed it would be the
        sweep's own haste."""
        save_end = scan_saves(save_dir)
        if save_end[2] != save_quit[2]:
            self.wait_ev("saved", t_quit, QUIT_SAVE_WAIT_S, cart=key)
        return save_end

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

    def input_check(self, cart, fps, log_path):
        out = {"slot": self.pad_slot()}
        if cart.get("input") is False:
            out["result"] = "not checked"
            out["detail"] = "the cart reads no pad"
            return out
        if not self.pad:
            out["result"] = "not checked"
            out["detail"] = "no pad (--pad none)"
            return out
        tmp = os.path.join(self.out, ".shot.ppm")
        if grab(tmp) is None:
            out["result"] = "not checked"
            out["detail"] = "no grim"
            return out
        # Hold a press for at least two of the game's frames: a slow game
        # reads the pads once a frame and would miss a short tap.
        rate = (fps or {}).get("fps") or 30
        hold = min(0.6, max(0.1, 2.5 / max(rate, 1)))
        gap = max(0.4, hold + 3.0 / max(rate, 1))
        buttons = cart.get("press") or PRESSES
        if cart.get("input_log"):
            # A cart that answers input in its log rather than on screen
            # names the line in the list.
            for button in buttons:
                if not self.ours():
                    out.update(result="game gone")
                    break
                self.pad.tap(button, hold=hold)
                time.sleep(gap)
                if self.log_has(log_path, cart["input_log"]):
                    out.update(result="yes", button=button, seen="log", line=cart["input_log"])
                    break
            else:
                out["result"] = "no visible change"
        else:
            # Twice: a game's own one-off event can land in a press's
            # window once, but not twice.
            out.update(self.press_round(cart, buttons, tmp, hold, gap, 1))
            if out["result"] == "yes":
                time.sleep(1.0)
                out["then"] = self.press_round(cart, buttons, tmp, hold, gap, 2)
                if out["then"]["result"] != "yes":
                    out["result"] = "once" if out["then"]["result"] != "game gone" else "game gone"
        if out["slot"] is None:
            out["slot"] = self.pad_slot()
        return out

    def press_round(self, cart, buttons, tmp, hold, gap, n):
        """Press each button until one changes the picture. First, where the
        picture changes on its own (an animation, a moving ball): six pairs
        of shots, a gap apart, mark those pixels. Three more pairs, with
        them left out, are the noise: what changes elsewhere by chance
        (falling boxes keep finding new places). A press counts if it
        changes three times that many pixels outside the marked ones, and
        at least four: a ball leaving a paddle is a few samples on a still
        screen. A game whose whole background moves (Neverball's title)
        takes more pairs to learn it: the list's mask_pairs."""
        learn = cart.get("mask_pairs") or MASK_PAIRS
        shots = [grab(tmp)]
        moving, noise = set(), []
        for k in range(learn + NOISE_PAIRS):
            time.sleep(gap)
            shots.append(grab(tmp))
            c = changed(shots[-2], shots[-1])
            if k >= learn:
                noise.append(len(c - moving))
            moving |= c
        total = len(shots[-1][0])
        out = {"lit": lit_share(shots[-1]), "moving_pct": round(100.0 * len(moving) / total, 1)}
        tried = []
        for button in buttons:
            if not self.ours():
                out.update(result="game gone", tried=tried)
                return out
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

    def home_resume(self, frames_path, still=False):
        m = self.sup.mark()
        t_home = now()
        r = self.sup.call("home", t=t_home)
        if not r.get("ok") or not self.sup.wait_state("paused", m, 5):
            return {"result": "no", "detail": f"never paused: {r}", "t_home": t_home}
        time.sleep(1.0)
        sus = self.wait_ev("runner_suspended", t_home, 1.0)
        fb = self.wait_ev("pause_fallback", t_home, 0.2)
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
        # A still game (one that presents only when its picture changes)
        # may show no frame after the resume: the shim's R line says it
        # was let go.
        r = self.wait_ev("runner_resumed", t_res, 0.1)
        resumed = r["runner_us"] / 1e6 - t_res if r else None
        ok = not while_paused and (first is not None or (still and resumed is not None))
        return {"result": "yes" if ok else "no", "suspended": bool(sus), "fallback": bool(fb),
                "frames_while_paused": len(while_paused),
                "resume_to_frame_ms": ms(first), "resumed_ms": ms(resumed), "t_home": t_home}

    # ── verdict ──
    def finish(self, cart, res):
        v = res.get("validator") or {}
        problems, notes = [], []
        if v.get("result") == "missing":
            problems.append(f"no cart: {v.get('detail')}")
        elif cart["expect"] == "refused":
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
        elif cart["expect"] == "ends":
            ended = res.get("ended") or {}
            if v.get("result") not in ("ok", None):
                problems.append(f"validator: {v.get('reason')}: {v.get('detail')}")
            elif not (res.get("launch") or {}).get("ok"):
                problems.append(f"launch: {res.get('launch')}")
            elif ended.get("reason") != cart.get("reason"):
                problems.append(f"ended as {ended.get('reason')}, not {cart.get('reason')}")
            elif not ended.get("detail") and ended.get("reason") != "exited":
                problems.append("ended without a sentence")
            if self.sup.call("status").get("state") != "idle":
                problems.append("console not idle after")
        elif cart["expect"] == "hangs":
            ended = res.get("ended") or {}
            home = res.get("home") or {}
            if v.get("result") not in ("ok", None):
                problems.append(f"validator: {v.get('reason')}: {v.get('detail')}")
            elif not (res.get("launch") or {}).get("ok"):
                problems.append(f"launch: {res.get('launch')}")
            elif not res.get("ran"):
                problems.append(f"no first frame: {ended.get('reason')}")
            elif not home.get("fallback"):
                problems.append(f"home did not fall back to SIGSTOP: {home}")
            elif ended.get("reason") not in ("quit", "quit_timeout"):
                problems.append(f"ended as {ended.get('reason')}, not quit/quit_timeout")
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
                if not (res.get("fps") or {}).get("fps") and not cart.get("still"):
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
            notes.append("the file isn't the list's build (its sha256 differs)")
        res["problems"], res["notes"] = problems, notes
        if problems:
            res["result"] = "FAIL"
        elif cart["expect"] == "refused":
            res["result"] = "refused, as expected"
        elif cart["expect"] == "ends":
            res["result"] = f"ended ({cart.get('reason')}), as expected"
        elif cart["expect"] == "hangs":
            res["result"] = f"hung and recovered ({(res.get('ended') or {}).get('reason')}), as expected"
        else:
            res["result"] = "plays" + (" (check notes)" if notes else "")
        return res

    def close(self):
        if self.pad:
            self.pad.close()
        if self.server:
            self.server.close()


# ─── report ───────────────────────────────────────────────────────────────


def cell_validator(r):
    v = r.get("validator") or {}
    if v.get("result") == "refused":
        return f"refused: {v.get('reason')}"
    if v.get("result") == "failed":
        return f"download failed: {v.get('reason')}"
    if v.get("result") == "missing":
        return "no file"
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
            res = f"{res}; pad in slot {d['slot']}"
        if res and d.get("pad_open"):
            res += ", which the game has open"
        elif res and d.get("pad_open") == []:
            res += ", which the game hasn't opened"
        return res or ""
    if key == "save":
        if res == "yes":
            return (f"yes ({d['files']} files, {size_text(d['bytes'])}, "
                    f"{', '.join(d.get('when') or ['when unknown'])})")
        return res or ""
    if key == "home":
        if res == "yes" and d.get("resume_to_frame_ms") is None:
            return f"yes (resumed in {d.get('resumed_ms')} ms, no frame)"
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
            ended = r.get("ended") or {}
            detail = (why.get("detail") or "; ".join(r.get("problems") or [])
                      or (f"{ended.get('reason')}: {ended.get('detail')}" if ended else ""))
            lines.append(f"| {r['name']} | {cell_validator(r)} | | | | | | | | {r['result']}: {detail} |")
            continue
        fps = r.get("fps") or {}
        mem = r.get("memory") or {}
        out = r["result"]
        if r.get("problems") or r.get("notes"):
            out += ": " + "; ".join((r.get("problems") or []) + (r.get("notes") or []))
        lines.append(
            f"| {r['name']} | {cell_validator(r)} | {r.get('first_frame_s')} s | {fps.get('fps')} | "
            f"{str(mem['peak_mb']) + ' MB' if mem.get('peak_mb') else ''} | {cell(r, 'sound')} | {cell(r, 'input')} | {cell(r, 'save')} | "
            f"{cell(r, 'home')} | {out} |")
    return lines


def main():
    rt = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--list", default=os.path.join(HERE, "carts.json"))
    p.add_argument("--only", default="", help="comma-separated cart names")
    p.add_argument("--source", choices=["url", "file"], default="url")
    p.add_argument("--port", type=int, default=PORT, help="url: the loopback port the carts are served on")
    p.add_argument("--fresh", action="store_true",
                   help="url: remove a game already in the library first (its saves stay), so it's "
                        "downloaded and validated again")
    p.add_argument("--keep-saves", action="store_true",
                   help="don't move each game's saves aside before it runs")
    p.add_argument("--pad", choices=["uinput", "none"], default="none")
    p.add_argument("--sound", default="none", help="disk:<file>, pipewire or none")
    p.add_argument("--seconds", type=float, default=20)
    p.add_argument("--launch-timeout", type=float, default=40)
    p.add_argument("--download-timeout", type=float, default=600)
    p.add_argument("--socket", default=os.path.join(rt, "couchmix.sock"))
    p.add_argument("--results", default=os.path.expanduser("~/couchmix/results"))
    p.add_argument("--carts", default=os.path.expanduser("~/couchmix/carts"))
    p.add_argument("--saves", default=os.path.expanduser("~/couchmix/saves"))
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
    try:
        if args.source == "url":
            sweep.serve(carts)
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
    finally:
        sweep.close()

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
