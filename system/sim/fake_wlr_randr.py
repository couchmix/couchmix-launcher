"""A pretend wlr-randr for a sim with no TV and no wlr-randr: one output,
a recorded TV's (system/tests/wlr-randr/, the 4K30 Samsung unless
COUCHMIX_FAKE_TV names another), whose current mode --mode changes, and
its scale --scale. The
state is a JSON file in $COUCHMIX_FAKE_DIR (default
$XDG_RUNTIME_DIR/couchmix-fakes). It prints what wlr-randr 0.4.1 prints,
with or without --json, and refuses a mode the TV doesn't list as it does.
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TVS = os.path.join(os.path.dirname(HERE), "tests", "wlr-randr")


def state_path():
    d = os.environ.get("COUCHMIX_FAKE_DIR") or os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"),
                                                            "couchmix-fakes")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "wlr-randr.json")


def load():
    path = state_path()
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    with open(os.path.join(TVS, (os.environ.get("COUCHMIX_FAKE_TV") or "samsung-4k30") + ".json")) as f:
        heads = json.load(f)
    save(heads)
    return heads


def save(heads):
    with open(state_path(), "w") as f:
        json.dump(heads, f)


def hz(refresh):
    return "%f" % refresh  # already a float32's value, as recorded


def text(heads):
    out = []
    for h in heads:
        out.append(f'{h["name"]} "{h["description"]}"')
        out += [f"  {k}: {h[k.lower()] if h[k.lower()] is not None else '(null)'}" for k in ("Make", "Model", "Serial")]
        if h["physical_size"]["width"] and h["physical_size"]["height"]:
            out.append("  Physical size: %dx%d mm" % (h["physical_size"]["width"], h["physical_size"]["height"]))
        out.append(f"  Enabled: {'yes' if h['enabled'] else 'no'}")
        out.append("  Modes:")
        for m in h["modes"]:
            flags = [f for f in ("preferred", "current") if m[f]]
            out.append(f"    {m['width']}x{m['height']} px, {hz(m['refresh'])} Hz"
                       + (f" ({', '.join(flags)})" if flags else ""))
        if h["enabled"]:
            out += ["  Position: 0,0", "  Transform: normal", "  Scale: %f" % h.get("scale", 1.0),
                    "  Adaptive Sync: disabled"]
    return "\n".join(out) + "\n"


def as_json(heads):
    return json.dumps(heads, indent=2) + "\n"


def main(argv):
    heads = load()
    if not argv or argv == ["--json"]:
        sys.stdout.write(as_json(heads) if argv else text(heads))
        return 0
    opts = dict(zip(argv[::2], argv[1::2]))
    if len(argv) % 2 or "--output" not in opts or not set(opts) - {"--output"} or set(opts) - {
            "--output", "--mode", "--scale"}:
        print("fake wlr-randr: only --json, or --output NAME [--mode WxH@RHz] [--scale S]", file=sys.stderr)
        return 1
    head = next((h for h in heads if h["name"] == opts["--output"]), None)
    if head is None:
        print(f"unknown output {opts['--output']}", file=sys.stderr)
        return 1
    found = None
    if "--mode" in opts:
        size, _, rate = opts["--mode"].partition("@")
        w, h = (int(v) for v in size.split("x"))
        mhz = round(float(rate.removesuffix("Hz")) * 1000) if rate else 0
        found = next((m for m in head["modes"] if (m["width"], m["height"]) == (w, h)
                      and (not mhz or round(m["refresh"] * 1000) == mhz)), None)
        if found is None:
            print(f"unknown mode: {opts['--mode']}", file=sys.stderr)
            return 1
    if found is not None:
        for m in head["modes"]:
            m["current"] = m is found
    if "--scale" in opts:
        head["scale"] = float(opts["--scale"])
    save(heads)
    return 0
