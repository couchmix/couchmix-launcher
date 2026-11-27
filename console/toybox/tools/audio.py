"""Re-encodes music and sounds to Ogg Vorbis with ffmpeg, optionally cut to
a part of the file (with a short fade so a cut doesn't click). build.py
calls encode(); nothing on the console runs this.

encode(src, dst, start=None, length=None, quality=2, mono=False)
"""
import os
import shutil
import subprocess

FFMPEG = shutil.which("ffmpeg") or "ffmpeg"


def encode(src, dst, start=None, length=None, quality=2, mono=False, rate=44100):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    cmd = [FFMPEG, "-nostdin", "-v", "error", "-y"]
    if start is not None:
        cmd += ["-ss", str(start)]
    cmd += ["-i", src]
    if length is not None:
        fade = min(0.25, length / 4)
        cmd += ["-t", str(length), "-af", f"afade=t=out:st={length - fade:.3f}:d={fade:.3f}"]
    cmd += ["-ac", "1" if mono else "2", "-ar", str(rate), "-c:a", "libvorbis", "-q:a", str(quality),
            "-map_metadata", "-1", "-fflags", "+bitexact", "-flags:a", "+bitexact", dst]
    subprocess.run(cmd, check=True)
