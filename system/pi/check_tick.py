#!/usr/bin/env python3
"""The volume's tick against what PipeWire hears (milestone 015).

Run on the Pi with the console up and nothing playing. It records the HDMI
sink's monitor (check_sound.py's way, with the monitor following the
sink's volume) while it steps the volume through couchmix-system's socket:

  - single steps, a second apart, down then up: one tick each, its level
    following the volume (wpctl's cubic scale);
  - a held direction: ten steps 80 ms apart, as couchmix-input repeats a
    held button: the ticks don't stack (at most one every 0.12 s, never
    over one still playing).

Then it puts the volume back where it was. Prints and writes JSON.

  python3 check_tick.py [--out DIR]
"""

import argparse
import array
import json
import math
import os
import subprocess
import sys
import time
import wave

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from check_sound import RT, call, monitor_follows_volume, wpctl_volume  # noqa: E402


def bursts(path, window_ms=5, quiet_ms=60, floor=300):
    """[(start s, peak)] of each sound in the recording: windows whose peak
    clears floor, a new one after quiet_ms of quiet."""
    with wave.open(path) as w:
        ch, rate = w.getnchannels(), w.getframerate()
        left = array.array("h", w.readframes(w.getnframes()))[0::ch]
    n = rate * window_ms // 1000
    out, last = [], None
    for i in range(0, len(left) - n, n):
        peak = max(abs(x) for x in left[i:i + n])
        t = i / rate
        if peak >= floor:
            if last is None or t - last > quiet_ms / 1000:
                out.append([round(t, 3), peak])
            else:
                out[-1][1] = max(out[-1][1], peak)
            last = t
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", default=os.path.expanduser("~/couchmix/results/m015-tick"))
    p.add_argument("--system", default=os.path.join(RT, "couchmix-system.sock"))
    args = p.parse_args()
    os.makedirs(args.out, exist_ok=True)
    before = call(args.system, {"cmd": "status"})["sound"]
    print("before:", before, wpctl_volume(), flush=True)
    sink = monitor_follows_volume(True)
    wav = os.path.join(args.out, "ticks.wav")
    rec = subprocess.Popen(["pw-record", "-P", "{ stream.capture.sink=true }", "--rate", "48000",
                            "--channels", "2", "--format", "s16", wav])
    out = {"sink": sink, "before": before, "steps": []}
    try:
        call(args.system, {"cmd": "volume", "set": 60})
        time.sleep(1.5)
        t0 = time.monotonic()
        for step in (-1, -1, -1, 1, 1, 1):
            r = call(args.system, {"cmd": "volume", "step": step})
            out["steps"].append({"at": round(time.monotonic() - t0, 3), "volume": r.get("volume"),
                                 "ticked": r.get("ticked")})
            time.sleep(1.0)
        held_at = round(time.monotonic() - t0, 3)
        held = []
        for _ in range(10):
            r = call(args.system, {"cmd": "volume", "step": -1})
            held.append(r.get("ticked"))
            time.sleep(0.08)
        out["held"] = {"at": held_at, "steps": 10, "ticked": sum(bool(x) for x in held)}
        time.sleep(1.0)
    finally:
        rec.terminate()
        rec.wait()
        call(args.system, {"cmd": "volume", "set": before["volume"]})
        if before.get("muted"):
            call(args.system, {"cmd": "mute", "on": True})
        monitor_follows_volume(False)
    # The recording started before t0: line its bursts up with the steps by
    # the first one, the set to 60's own tick, 1.5 s before the first step.
    heard = bursts(wav)
    out["heard"] = heard
    start = heard[0][0] if heard else 0
    singles = [b for b in heard if start + 1.0 < b[0] < start + 1.5 + out["held"]["at"] - 0.5]
    out["single_ticks_heard"] = len(singles)
    if len(singles) >= 6:
        peaks = [b[1] for b in singles[:6]]
        out["single_peaks"] = peaks
        # 55, 50, 45, then 50, 55, 60: cubic gains.
        out["quieter_then_louder"] = peaks[0] > peaks[1] > peaks[2] < peaks[3] < peaks[4] < peaks[5]
        want = (60 / 45) ** 3
        out["peak_60_vs_45"] = {"heard": round(peaks[5] / peaks[2], 2), "cubic": round(want, 2)}
    held_ticks = [b for b in heard if b[0] >= (singles[-1][0] + 0.5 if singles else 0)]
    out["held_ticks_heard"] = len(held_ticks)
    out["after"] = wpctl_volume()
    print(json.dumps(out, indent=1))
    with open(os.path.join(args.out, "ticks.json"), "w") as f:
        json.dump(out, f, indent=1)


if __name__ == "__main__":
    main()
