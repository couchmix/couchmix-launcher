"""Makes tick.wav, the sound a volume step plays (milestone 015): 40 ms at
48 kHz, 16-bit stereo, a 1.4 kHz tone with a little of its octave, a 1 ms
rise and a quick fall, at about -10 dBFS, so it sits under a game's sound
rather than over it. Kept so the sound can be made again or changed:

  python3 -m couchmix_system.make_tick      (from system/)
"""

import math
import os
import struct
import wave

RATE = 48000
SECONDS = 0.040
PEAK = 0.32  # of full scale


def samples():
    n = int(RATE * SECONDS)
    for i in range(n):
        t = i / RATE
        rise = min(1.0, t / 0.001)
        fall = math.exp(-t / 0.008)
        v = 0.8 * math.sin(2 * math.pi * 1400 * t) + 0.2 * math.sin(2 * math.pi * 2800 * t)
        yield PEAK * rise * fall * v


def write(path):
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(b"".join(struct.pack("<hh", s, s) for s in (round(x * 32767) for x in samples())))


if __name__ == "__main__":
    write(os.path.join(os.path.dirname(os.path.abspath(__file__)), "tick.wav"))
