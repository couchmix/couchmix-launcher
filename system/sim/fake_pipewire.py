"""A pretend PipeWire for a sim without one: pw-dump, wpctl and pw-play over
a JSON file in $COUCHMIX_FAKE_DIR (default $XDG_RUNTIME_DIR/couchmix-fakes),
with the sinks a Pi 5 has: one per HDMI port, the second the default, as
WirePlumber can leave it. Enough of each for couchmix-system: pw-dump
(and --monitor, which prints again whenever the file changes), wpctl
get-volume, set-volume, set-mute and set-default, and pw-play --target
(the volume's tick: what it played, where, and the sink's volume then go
to pw-play.jsonl).
"""

import json
import os
import sys
import time

SINKS = [
    {"id": 57, "name": "alsa_output.platform-107c701400.hdmi.hdmi-stereo",
     "description": "Built-in Audio Digital Stereo (HDMI)", "card": "vc4-hdmi-0"},
    {"id": 58, "name": "alsa_output.platform-107c706400.hdmi.hdmi-stereo",
     "description": "Built-in Audio Digital Stereo (HDMI 2)", "card": "vc4-hdmi-1"},
]


def state_path():
    d = os.environ.get("COUCHMIX_FAKE_DIR") or os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"),
                                                            "couchmix-fakes")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "pipewire.json")


def load():
    try:
        with open(state_path()) as f:
            return json.load(f)
    except (OSError, ValueError):
        st = {"default": SINKS[1]["name"], "volume": {str(s["id"]): 0.4 for s in SINKS},
              "muted": {str(s["id"]): False for s in SINKS}}
        save(st)
        return st


def save(st):
    tmp = state_path() + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f)
    os.replace(tmp, state_path())


def dump(st):
    objs = [{"id": 0, "type": "PipeWire:Interface:Core", "info": {"props": {"core.name": "pipewire-0"}}}]
    for s in SINKS:
        objs.append({"id": s["id"], "type": "PipeWire:Interface:Node",
                     "info": {"props": {"media.class": "Audio/Sink", "node.name": s["name"],
                                        "node.description": s["description"], "alsa.card_name": s["card"],
                                        "device.api": "alsa"}}})
    objs.append({"id": 40, "type": "PipeWire:Interface:Metadata", "props": {"metadata.name": "default"},
                 "metadata": [{"subject": 0, "key": "default.audio.sink", "type": "Spa:String:JSON",
                               "value": {"name": st["default"]}}]})
    return json.dumps(objs, indent=2) + "\n"


def pw_dump(argv):
    if "--monitor" in argv or "-m" in argv:
        seen = None
        while True:
            try:
                mtime = os.stat(state_path()).st_mtime_ns
            except OSError:
                mtime = None
            if mtime != seen:
                seen = mtime
                sys.stdout.write(dump(load()))
                sys.stdout.flush()
            time.sleep(0.5)
    sys.stdout.write(dump(load()))
    return 0


def wpctl(argv):
    st = load()
    ids = {str(s["id"]) for s in SINKS}
    if len(argv) >= 2 and argv[1] not in ids:
        print(f"Object '{argv[1]}' not found", file=sys.stderr)
        return 1
    if argv[:1] == ["get-volume"] and len(argv) == 2:
        print(f"Volume: {st['volume'][argv[1]]:.2f}" + (" [MUTED]" if st["muted"][argv[1]] else ""))
        return 0
    if argv[:1] == ["set-volume"] and len(argv) == 3:
        v = argv[2]
        st["volume"][argv[1]] = float(v[:-1]) / 100 if v.endswith("%") else float(v)
    elif argv[:1] == ["set-mute"] and len(argv) == 3:
        st["muted"][argv[1]] = (not st["muted"][argv[1]]) if argv[2] == "toggle" else argv[2] == "1"
    elif argv[:1] == ["set-default"] and len(argv) == 2:
        st["default"] = next(s["name"] for s in SINKS if str(s["id"]) == argv[1])
    else:
        print("fake wpctl: get-volume, set-volume, set-mute or set-default ID", file=sys.stderr)
        return 1
    save(st)
    return 0


def pw_play(argv):
    """pw-play --target SINK FILE: records what it was asked to play, in
    pw-play.jsonl beside the state, with the sink's volume then, and
    takes as long as a short sound does."""
    if len(argv) != 3 or argv[0] != "--target":
        print("fake pw-play: --target SINK FILE", file=sys.stderr)
        return 1
    st = load()
    sink = next((s for s in SINKS if s["name"] == argv[1]), None)
    if sink is None or not os.path.exists(argv[2]):
        print(f"fake pw-play: no sink {argv[1]!r} or no file {argv[2]!r}", file=sys.stderr)
        return 1
    with open(os.path.join(os.path.dirname(state_path()), "pw-play.jsonl"), "a") as f:
        f.write(json.dumps({"t": time.monotonic(), "sink": argv[1], "file": os.path.basename(argv[2]),
                            "volume": st["volume"][str(sink["id"])]}) + "\n")
    time.sleep(0.04)
    return 0
