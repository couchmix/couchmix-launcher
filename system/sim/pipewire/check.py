#!/usr/bin/env python3
"""couchmix-system's sound against real PipeWire (check.sh sets it up):

  first          the HDMI sink of HDMI-A-1 made the default at the
                 player's volume; volume and mute changes read back;
                 pw-dump --monitor says so within a second, and ends when
                 PipeWire goes
  after_restart  PipeWire came back with other ids and WirePlumber's own
                 idea of the volume: the settings are put back

Exits non-zero on the first thing that's wrong.
"""

import json
import math
import os
import select
import struct
import subprocess
import sys
import time
import wave

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from couchmix_system.sound import Sound, Wpctl  # noqa: E402

HDMI0 = "alsa_output.platform-107c701400.hdmi.hdmi-stereo"


class Settings:
    def __init__(self, volume):
        self.data = {"display": {"overrides": {}}, "sound": {"volume": volume, "muted": False}}

    def save(self):
        pass


def expect(what, got, want):
    print(f"{'ok  ' if got == want else 'FAIL'} {what}: {got!r}" + ("" if got == want else f", wanted {want!r}"))
    if got != want:
        sys.exit(1)


def drain(p, seconds):
    """(bytes the monitor printed within seconds, whether it ended)."""
    n, end = 0, time.monotonic() + seconds
    while time.monotonic() < end:
        if select.select([p.stdout], [], [], max(0, end - time.monotonic()))[0]:
            data = os.read(p.stdout.fileno(), 1 << 16)
            if not data:
                return n, True
            n += len(data)
    return n, False


def first():
    w = Wpctl()
    sinks, default = w.state()
    expect("sinks", sorted(s.card for s in sinks if s.hdmi), ["vc4-hdmi-0", "vc4-hdmi-1"])
    expect("default before", default != HDMI0, True)
    s = Sound(w, Settings(80), lambda *a, **k: None)
    expect("sync changed something", s.sync("HDMI-A-1"), True)
    expect("sink for HDMI-A-1", s.sink.name, HDMI0)
    expect("default after", w.state()[1], HDMI0)
    expect("volume", w.volume(s.sink.id), (80, False))
    s.change(volume=55)
    s.change(muted=True)
    expect("55% and muted", w.volume(s.sink.id), (55, True))
    s.change(volume=60)
    expect("a volume change unmutes", w.volume(s.sink.id), (60, False))
    expect("nothing left to do", s.sync("HDMI-A-1"), False)
    # The volume's tick: pw-play on the HDMI sink, by name.
    expect("a tick plays", s.tick(), True)
    expect("not a second over it", s.tick(), False)
    try:
        code = s.ticking.wait(5)
    except subprocess.TimeoutExpired:
        code = "still playing after 5 s"
    expect("pw-play played tick.wav on the sink", code, 0)
    expect("switch to DisplayPort", s.sync("DP-1"), True)
    expect("USB-C dock default", w.state()[1], "usb-c-dock")
    expect("volume follows the TV", w.volume(s.sink.id), (60, False))
    p = w.monitor()
    os.set_blocking(p.stdout.fileno(), False)
    expect("monitor's first dump", drain(p, 2.0)[0] > 0, True)
    w.set_volume(s.sink.id, 70)
    expect("monitor saw a change within 1 s", drain(p, 1.0)[0] > 0, True)
    subprocess.run(["pkill", "-x", "wireplumber"])
    subprocess.run(["pkill", "-x", "pipewire"])
    expect("monitor ended with PipeWire", drain(p, 5.0)[1], True)


def after_restart():
    w = Wpctl()
    s = Sound(w, Settings(60), lambda *a, **k: None)
    s.sync("HDMI-A-1")
    expect("default", w.state()[1], HDMI0)
    expect("volume put back", w.volume(s.sink.id), (60, False))


def tone(path):
    with wave.open(path, "wb") as f:
        f.setnchannels(2)
        f.setsampwidth(2)
        f.setframerate(48000)
        f.writeframes(b"".join(struct.pack("<hh", v, v) for v in
                               (int(8000 * math.sin(i / 10)) for i in range(4800))))


def sink_id(card):
    objs = json.loads(subprocess.run(["pw-dump"], capture_output=True, text=True).stdout)
    print(next(o["id"] for o in objs if ((o.get("info") or {}).get("props") or {}).get("alsa.card_name") == card))


if __name__ == "__main__":
    {"first": first, "after_restart": after_restart, "tone": lambda: tone(sys.argv[2]),
     "id": lambda: sink_id(sys.argv[2])}[sys.argv[1]]()
