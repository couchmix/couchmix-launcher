"""Sound: the HDMI sink as PipeWire's default output, with the console's
volume and mute on it.

Everything goes through an Audio object, so the rules can be tested
without PipeWire: Wpctl is the real one (pw-dump to list sinks, WirePlumber's
wpctl to change them), and tests pass a fake with the same methods.

Prefer the HDMI profile for the active DRM connector, then WirePlumber's
current HDMI default and session priority. Leave other audio devices alone
when the TV has no HDMI sink.

Volume is whole percent in steps of 5, as wpctl shows it (its cubic scale,
like a desktop's volume slider). The settings are the truth: whenever the
sink comes back (PipeWire restarted, the TV turned on), they're put back on
it, and a volume something else set is put back too.

Each step of the volume plays a short tick (tick.wav: 40 ms of a 1.4 kHz
tone at about -10 dBFS, so it sits under a game's sound) on the HDMI sink
with pw-play, so it's heard at the new level. At most one every
TICK_EVERY_S, and none while the last is still playing: holding left or
right repeats a step every 80 ms, and the ticks mustn't stack.
"""

import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass

STEP = 5
TICK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tick.wav")
TICK_EVERY_S = 0.12
# A pw-play still going this long after it started is stuck (the tick is 40
# ms: PipeWire not answering, or its sink gone), and would hold back every
# tick after it: it's killed.
TICK_STUCK_S = 1.0


class AudioError(Exception):
    pass


@dataclass(frozen=True)
class Sink:
    id: int
    name: str  # node.name
    description: str = ""
    card: str = None  # ALSA card name
    priority: int = 0  # WirePlumber session priority

    @property
    def hdmi(self):
        name = self.name.lower()
        if (name.startswith(("bluez_output.", "alsa_output.usb-")) or ".analog-" in name
                or name.endswith(("__speaker__sink", "__headphones__sink"))):
            return False
        node = f"{name} {self.description.lower()}"
        return "hdmi" in node or "displayport" in node or "hdmi" in (self.card or "").lower()

    @property
    def port(self):
        """Zero-based output number for a legacy ALSA profile or a UCM HDMI device."""
        match = re.search(r"\.hdmi-(?:stereo|surround(?:71)?)(?:-extra(\d+))?$", self.name)
        if match:
            return int(match[1] or 0)
        ucm = re.search(r"__HDMI([1-9][0-9]*)__sink$", self.name, re.IGNORECASE)
        return int(ucm[1]) - 1 if ucm else None


def hdmi_port(connector):
    """HDMI-A-1 is port 0: DRM numbers connectors from 1."""
    m = re.fullmatch(r"HDMI-[A-Z]-(\d+)", connector or "")
    return int(m[1]) - 1 if m else None


def pick_sink(sinks, connector=None, default=None):
    """The sink to use, or None when there's no HDMI sink."""
    hdmi = [s for s in sinks if s.hdmi]
    if not hdmi:
        return None
    port = hdmi_port(connector)
    return min(hdmi, key=lambda s: (port is not None and s.port != port, s.name != default, -s.priority, s.id))


def clamp(volume):
    return max(0, min(100, int(round(volume / STEP)) * STEP))


class Wpctl:
    """PipeWire, through pw-dump and wpctl. Each call raises AudioError if
    PipeWire or WirePlumber isn't there or doesn't answer."""

    def __init__(self, run=subprocess.run, timeout=5.0):
        self.run, self.timeout = run, timeout

    def call(self, args):
        try:
            r = self.run(args, capture_output=True, text=True, timeout=self.timeout)
        except FileNotFoundError:
            raise AudioError(f"{args[0]} isn't installed") from None
        except (subprocess.TimeoutExpired, OSError) as e:
            raise AudioError(f"{args[0]}: {e}") from None
        if r.returncode != 0:
            raise AudioError((r.stderr or "").strip()[:300] or f"{args[0]} exited with {r.returncode}")
        return r.stdout

    def state(self):
        """(every audio sink, the default sink's node name or None)."""
        try:
            objs = json.loads(self.call(["pw-dump"]))
        except ValueError as e:
            raise AudioError(f"pw-dump: {e}") from None
        sinks, default = [], None
        for o in objs if isinstance(objs, list) else []:
            info = o.get("info") or {}
            props = info.get("props") or o.get("props") or {}
            if o.get("type") == "PipeWire:Interface:Node" and props.get("media.class") == "Audio/Sink":
                name = str(props.get("node.name") or "")
                sinks.append(Sink(int(o["id"]), name,
                                  str(props.get("node.description") or props.get("node.nick") or name),
                                  props.get("alsa.card_name") or props.get("api.alsa.card.name"),
                                  int(props.get("priority.session") or 0)))
            elif o.get("type") == "PipeWire:Interface:Metadata" and props.get("metadata.name") == "default":
                for e in o.get("metadata") or []:
                    if e.get("key") == "default.audio.sink":
                        v = e.get("value")
                        if isinstance(v, str):
                            try:
                                v = json.loads(v)
                            except ValueError:
                                v = {}
                        default = v.get("name") if isinstance(v, dict) else None
        return sinks, default

    def volume(self, sink_id):
        """(volume in percent, muted)."""
        out = self.call(["wpctl", "get-volume", str(sink_id)])
        m = re.search(r"Volume:\s*([0-9.]+)(\s*\[MUTED\])?", out)
        if not m:
            raise AudioError(f"wpctl get-volume said {out.strip()[:100]!r}")
        return round(float(m[1]) * 100), bool(m[2])

    def set_default(self, sink_id):
        self.call(["wpctl", "set-default", str(sink_id)])

    def set_volume(self, sink_id, volume):
        self.call(["wpctl", "set-volume", str(sink_id), f"{volume / 100:.2f}"])

    def set_mute(self, sink_id, muted):
        self.call(["wpctl", "set-mute", str(sink_id), "1" if muted else "0"])

    def play(self, sink_name, path):
        """Play a sound file on the sink, without waiting: the process, to
        see whether it's still playing. Its stream's volume is 1.0, so it's
        heard at the sink's."""
        try:
            return subprocess.Popen(["pw-play", "--target", sink_name, path], stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            raise AudioError("pw-play isn't installed") from None
        except OSError as e:
            raise AudioError(f"pw-play: {e}") from None

    def monitor(self):
        """A process that prints whenever PipeWire's objects change (and
        exits when PipeWire goes), or None. Its stdout is a pipe, so it's
        line-buffered with stdbuf, in case pw-dump leaves flushing to stdio."""
        if not shutil.which("pw-dump"):
            return None
        cmd = ["pw-dump", "--monitor"]
        if shutil.which("stdbuf"):
            cmd = ["stdbuf", "-oL", *cmd]
        try:
            return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    stdin=subprocess.DEVNULL)
        except OSError:
            return None


class Sound:
    def __init__(self, audio, settings, log, clock=time.monotonic):
        self.audio, self.settings, self.log = audio, settings, log
        self.clock = clock
        self.sink = None
        self.error = None
        self.failure = None  # PipeWire's last complaint, logged once
        self.connector = None  # the display's, from the last sync
        self.ticked = None  # when the last tick started
        self.ticking = None  # its pw-play, while it plays
        self.tick_failure = None  # pw-play's last complaint, logged once

    @property
    def want(self):
        return self.settings.data["sound"]

    def sync(self, connector=None):
        """Find the sink and put the settings on it. True if what the
        launcher shows changed."""
        before = self.wire()
        self.connector = connector
        try:
            sinks, default = self.audio.state()
            sink = pick_sink(sinks, connector, default)
            if sink is None:
                self.sink, self.error = None, "No HDMI sound output."
                return self.wire() != before
            if sink.name != default:
                self.audio.set_default(sink.id)
                self.log("sink_default", sink=sink.name, was=default)
            self.put(sink)
            self.sink, self.error, self.failure = sink, None, None
        except AudioError as e:
            if self.failure != str(e):
                self.log("audio_error", error=str(e))
            self.sink, self.error, self.failure = None, "PipeWire isn't answering.", str(e)
        return self.wire() != before

    def put(self, sink):
        volume, muted = self.audio.volume(sink.id)
        if volume != self.want["volume"]:
            self.audio.set_volume(sink.id, self.want["volume"])
            self.log("volume_set", sink=sink.name, volume=self.want["volume"], was=volume)
        if muted != self.want["muted"]:
            self.audio.set_mute(sink.id, self.want["muted"])
            self.log("mute_set", sink=sink.name, muted=self.want["muted"])

    def change(self, volume=None, muted=None):
        """The player's change. A volume change also unmutes, as on a TV."""
        if volume is not None:
            self.want["volume"] = clamp(volume)
            self.want["muted"] = False
        if muted is not None:
            self.want["muted"] = bool(muted)
        self.settings.save()
        if self.sink:
            try:
                self.put(self.sink)
            except AudioError:
                self.sync(self.connector)  # it moved or went: find it again

    def tick(self):
        """The volume stepped: a tick on the HDMI sink, at the new level.
        Not when nothing would hear it (no sink, muted), nor over the last
        one or within TICK_EVERY_S of it. True if it played."""
        if not self.sink or self.want["muted"]:
            return False
        now = self.clock()
        if self.ticked is not None and now - self.ticked < TICK_EVERY_S:
            return False
        if self.ticking is not None and self.ticking.poll() is None:
            if now - self.ticked < TICK_STUCK_S:
                return False
            self.log("tick_stuck", after_s=round(now - self.ticked, 2))
            try:
                self.ticking.kill()
                self.ticking.wait(timeout=1.0)
            except (OSError, subprocess.TimeoutExpired):
                pass
            self.ticking = None
        try:
            self.ticking = self.audio.play(self.sink.name, TICK)
        except AudioError as e:
            if self.tick_failure != str(e):
                self.log("tick_error", error=str(e))
            self.tick_failure = str(e)
            return False
        self.ticked = now
        self.tick_failure = None
        return True

    def wire(self):
        return {"volume": self.want["volume"], "muted": self.want["muted"], "step": STEP,
                "output": self.sink.description if self.sink else None, "error": self.error}
