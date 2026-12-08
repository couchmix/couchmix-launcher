#!/usr/bin/env python3
"""Volume and mute against what PipeWire hears.

Run on the Pi with the console up. The probe game plays a 440 Hz sine at
amplitude 0.2; pw-record records the default sink's monitor for a few
seconds at each setting, set through couchmix-system's socket, and prints
each one's RMS.
Ends at volume 80, not muted.

  python3 check_sound.py [--seconds 3] [--steps 80,40,mute] [--source probe|tone]

--source tone plays the same sine from a WAV with pw-play instead of the
probe game, to tell the sink's volume apart from the runner's audio.

A sink's monitor is taken before its volume and mute by default
(monitor.channel-volumes is false), so a recording of it hears neither.
This turns monitor.channel-volumes on for the HDMI sink while it records,
at run time (it's gone when PipeWire restarts), and off again after.

wpctl's volume is cubic: 80% is a gain of 0.512 and 40% of 0.064, so the
RMS at 40 should be 1/8 of the one at 80 (-18.1 dB), and muted silent.
"""

import argparse
import array
import json
import math
import os
import socket
import subprocess
import sys
import time
import wave

RT = os.environ.get("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
FULL_SCALE_RMS = 0.2 * 32767 / math.sqrt(2)  # the probe's sine at a gain of 1


def call(path, msg, timeout=10):
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout)
    s.connect(path)
    s.sendall((json.dumps(msg) + "\n").encode())
    f = s.makefile("rb")
    while True:
        line = f.readline()
        if not line:
            raise RuntimeError(f"no reply to {msg}")
        m = json.loads(line)
        if m.get("reply_to") == msg["cmd"]:
            s.close()
            if not m.get("ok"):
                raise RuntimeError(f"{msg} failed: {m}")
            return m


def set_volume(path, level):
    sound = call(path, {"cmd": "status"})["sound"]
    target = min(100, max(0, round(level / sound["step"]) * sound["step"]))
    steps = round((target - sound["volume"]) / sound["step"])
    reply = call(path, {"cmd": "volume", "step": steps})
    if reply.get("volume") != target:
        raise RuntimeError(f"wanted volume {target}, got {reply}")


def set_muted(path, muted):
    if call(path, {"cmd": "status"})["sound"]["muted"] != muted:
        call(path, {"cmd": "mute"})


def wait_state(path, state, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if call(path, {"cmd": "status"}).get("state") == state:
            return True
        time.sleep(0.2)
    return False


def level(path, skip_s=0.3):
    """(RMS, peak, seconds) of the left channel, past the first skip_s."""
    with wave.open(path) as w:
        ch, rate, width = w.getnchannels(), w.getframerate(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if width != 2:
        raise ValueError("expected 16-bit")
    left = array.array("h", raw)[0::ch][int(skip_s * rate):]
    if not left:
        return 0.0, 0, 0.0
    return math.sqrt(sum(x * x for x in left) / len(left)), max(abs(x) for x in left), len(left) / rate


def record(path, seconds):
    rec = subprocess.Popen(["pw-record", "-P", "{ stream.capture.sink=true }", "--rate", "48000",
                            "--channels", "2", "--format", "s16", path])
    time.sleep(seconds + 0.3)
    rec.terminate()
    rec.wait()


def tone_wav(path, seconds=60, rate=48000, amp=0.2):
    """The probe's tone: a 440 Hz sine at amplitude 0.2, 16-bit stereo."""
    one = array.array("h")
    for i in range(rate // 40):  # 1/40 s holds 11 whole cycles of 440 Hz
        v = int(round(amp * 32767 * math.sin(2 * math.pi * 440 * i / rate)))
        one.extend((v, v))
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(one.tobytes() * (seconds * 40))


def wpctl_volume():
    r = subprocess.run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], capture_output=True, text=True)
    return r.stdout.strip()


def monitor_follows_volume(on):
    """monitor.channel-volumes on the default sink: its monitor then hears
    the sink's volume and mute. Returns the sink's id, or None."""
    r = subprocess.run(["wpctl", "inspect", "@DEFAULT_AUDIO_SINK@"], capture_output=True, text=True)
    first = r.stdout.split(",", 1)[0].split()
    if len(first) < 2 or first[0] != "id" or not first[1].isdigit():
        return None
    props = '{ params = [ "monitor.channel-volumes", %s ] }' % ("true" if on else "false")
    subprocess.run(["pw-cli", "set-param", first[1], "Props", props], capture_output=True)
    return int(first[1])


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--seconds", type=float, default=3.0)
    p.add_argument("--out", default=os.path.expanduser("~/couchmix/results/hardware-checks"))
    p.add_argument("--steps", default="80,40,mute")
    p.add_argument("--source", choices=["probe", "tone"], default="probe")
    p.add_argument("--sup", default=os.path.join(RT, "couchmix.sock"))
    p.add_argument("--system", default=os.path.join(RT, "couchmix-system.sock"))
    args = p.parse_args()
    os.makedirs(args.out, exist_ok=True)

    player = None
    if args.source == "tone":
        wav = os.path.join(args.out, "tone-440.wav")
        tone_wav(wav)
        player = subprocess.Popen(["pw-play", "--volume", "1.0", wav])
    else:
        if call(args.sup, {"cmd": "status"}).get("state") != "idle":
            call(args.sup, {"cmd": "quit"})
            wait_state(args.sup, "idle")
        registration = call(args.sup, {"cmd": "dev_register", "slug": "probe"})
        if not registration.get("ok"):
            sys.exit(f"could not register ~/couchmix/dev/probe: {registration}")
        r = call(args.sup, {"cmd": "launch", "game": registration["id"]})
        if not wait_state(args.sup, "running"):
            sys.exit(f"probe didn't start: {r}")
    time.sleep(1.0)
    out = {}
    sink = monitor_follows_volume(True)
    print("sink", sink, "monitor follows its volume", flush=True)
    try:
        for step in args.steps.split(","):
            if step == "mute":
                set_muted(args.system, True)
            else:
                set_volume(args.system, int(step))
            time.sleep(0.5)
            wav = os.path.join(args.out, f"sound-{args.source}-{step}.wav")
            record(wav, args.seconds)
            rms, peak, secs = level(wav)
            out[step] = {"rms": round(rms, 1), "peak": peak, "seconds": round(secs, 2),
                         "gain": round(rms / FULL_SCALE_RMS, 4),
                         "dbfs": round(20 * math.log10(rms / 32767), 1) if rms else None,
                         "wpctl": wpctl_volume()}
            print(step, json.dumps(out[step]), flush=True)
    finally:
        try:
            set_volume(args.system, 80)
        finally:
            monitor_follows_volume(False)
            if player:
                player.terminate()
                player.wait()
            else:
                call(args.sup, {"cmd": "quit"})
                wait_state(args.sup, "idle")
    loud = [s for s in out if s != "mute" and out[s]["rms"] < 1]
    if loud:
        print(f"SILENT at {', '.join(loud)}: nothing reached the sink"
              + (" (the probe's audio: compare --source tone)" if args.source == "probe" else ""))
    if out.get("80", {}).get("rms") and out.get("40", {}).get("rms"):
        ratio = out["80"]["rms"] / out["40"]["rms"]
        print("80 vs 40: %.2fx, %.1f dB (cubic volume: 8x, 18.1 dB)" % (ratio, 20 * math.log10(ratio)))
    print("after:", wpctl_volume())
    with open(os.path.join(args.out, f"sound-{args.source}.json"), "w") as f:
        json.dump(out, f, indent=2)


if __name__ == "__main__":
    main()
