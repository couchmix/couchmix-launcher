#!/usr/bin/env python3
"""Volume and mute against what PipeWire hears.

Play a 440 Hz sine through PipeWire and record the default sink's monitor
at each volume setting. Each step reports its measured RMS. The check
restores the original volume and mute state.

  python3 check_sound.py --seconds 3 --steps 80,40,mute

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
    p.add_argument("--system", default=os.path.join(RT, "couchmix-system.sock"))
    args = p.parse_args()
    os.makedirs(args.out, exist_ok=True)

    initial = call(args.system, {"cmd": "status"})["sound"]
    wav = os.path.join(args.out, "tone-440.wav")
    tone_wav(wav, seconds=math.ceil((args.seconds + 1) * len(args.steps.split(","))) + 5)
    player = subprocess.Popen(["pw-play", "--volume", "1.0", wav])
    time.sleep(1.0)
    out = {}
    sink = monitor_follows_volume(True)
    print("sink", sink, "monitor follows its volume", flush=True)
    try:
        for step in args.steps.split(","):
            if step == "mute":
                set_muted(args.system, True)
            else:
                set_muted(args.system, False)
                set_volume(args.system, int(step))
            time.sleep(0.5)
            wav = os.path.join(args.out, f"sound-tone-{step}.wav")
            record(wav, args.seconds)
            rms, peak, secs = level(wav)
            out[step] = {"rms": round(rms, 1), "peak": peak, "seconds": round(secs, 2),
                         "gain": round(rms / FULL_SCALE_RMS, 4),
                         "dbfs": round(20 * math.log10(rms / 32767), 1) if rms else None,
                         "wpctl": wpctl_volume()}
            print(step, json.dumps(out[step]), flush=True)
    finally:
        try:
            set_volume(args.system, initial["volume"])
            set_muted(args.system, initial["muted"])
        finally:
            monitor_follows_volume(False)
            player.terminate()
            player.wait()
    loud = [s for s in out if s != "mute" and out[s]["rms"] < 1]
    if loud:
        print(f"SILENT at {', '.join(loud)}: nothing reached the sink")
    if out.get("80", {}).get("rms") and out.get("40", {}).get("rms"):
        ratio = out["80"]["rms"] / out["40"]["rms"]
        print("80 vs 40: %.2fx, %.1f dB (cubic volume: 8x, 18.1 dB)" % (ratio, 20 * math.log10(ratio)))
    print("after:", wpctl_volume())
    with open(os.path.join(args.out, "sound-tone.json"), "w") as f:
        json.dump(out, f, indent=2)


if __name__ == "__main__":
    main()
