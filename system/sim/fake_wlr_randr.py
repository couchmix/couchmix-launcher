"""A pretend wlr-randr for a sim with no TV and no wlr-randr: one output,
a recorded TV's (system/tests/wlr-randr/, the 4K30 Samsung), whose current
mode --mode changes, and its scale --scale. The state is a JSON file in
$COUCHMIX_FAKE_DIR (default $XDG_RUNTIME_DIR/couchmix-fakes). It prints
what wlr-randr 0.4.1 prints with --json, and refuses a mode the TV doesn't
list as it does.
"""

import argparse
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
    with open(os.path.join(TVS, "samsung-4k30.json")) as f:
        heads = json.load(f)
    save(heads)
    return heads


def save(heads):
    with open(state_path(), "w") as f:
        json.dump(heads, f)


def as_json(heads):
    return json.dumps(heads, indent=2) + "\n"


def main(argv):
    heads = load()
    if argv == ["--json"]:
        sys.stdout.write(as_json(heads))
        return 0
    parser = argparse.ArgumentParser(prog="fake wlr-randr")
    parser.add_argument("--output", required=True)
    parser.add_argument("--mode")
    parser.add_argument("--scale", type=float)
    enabled = parser.add_mutually_exclusive_group()
    enabled.add_argument("--on", dest="enabled", action="store_const", const=True)
    enabled.add_argument("--off", dest="enabled", action="store_const", const=False)
    opts = parser.parse_args(argv)
    if opts.mode is None and opts.scale is None and opts.enabled is None:
        parser.error("expected --mode, --scale, --on or --off")
    head = next((h for h in heads if h["name"] == opts.output), None)
    if head is None:
        print(f"unknown output {opts.output}", file=sys.stderr)
        return 1
    found = None
    if opts.mode is not None:
        size, _, rate = opts.mode.partition("@")
        w, h = (int(v) for v in size.split("x"))
        mhz = round(float(rate.removesuffix("Hz")) * 1000) if rate else 0
        found = next((m for m in head["modes"] if (m["width"], m["height"]) == (w, h)
                      and (not mhz or round(m["refresh"] * 1000) == mhz)), None)
        if found is None:
            print(f"unknown mode: {opts.mode}", file=sys.stderr)
            return 1
    if found is not None:
        for m in head["modes"]:
            m["current"] = m is found
    if opts.scale is not None:
        head["scale"] = opts.scale
    if opts.enabled is not None:
        head["enabled"] = opts.enabled
    save(heads)
    return 0
