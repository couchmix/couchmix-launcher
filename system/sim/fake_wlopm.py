"""A pretend wlopm for a sim without one (milestone 016). The outputs are
the fake wlr-randr's enabled ones when that's the wlr-randr on PATH (a
recorded TV's HDMI-A-1), else the headless labwc's HEADLESS-1. Each one's
power is kept in wlopm.json in $COUCHMIX_FAKE_DIR (default
$XDG_RUNTIME_DIR/couchmix-fakes), on until turned off. With no arguments
it prints "<output> on|off" lines as wlopm does; --on, --off and --toggle
take an output's name or "*", as many as given.
"""

import json
import os
import shutil
import sys

import fake_wlr_randr

HERE = os.path.dirname(os.path.abspath(__file__))
FAKE_RANDR = os.path.join(HERE, "bin", "wlr-randr")


def state_path():
    return os.path.join(os.path.dirname(fake_wlr_randr.state_path()), "wlopm.json")


def outputs():
    found = shutil.which("wlr-randr")
    if found and os.path.realpath(found) == os.path.realpath(FAKE_RANDR):
        return [h["name"] for h in fake_wlr_randr.load() if h["enabled"]]
    return ["HEADLESS-1"]


def main(argv):
    names = outputs()
    try:
        with open(state_path()) as f:
            saved = json.load(f)
    except (OSError, ValueError):
        saved = {}
    power = {n: saved.get(n, "on") for n in names}
    if not argv:
        sys.stdout.write("".join(f"{n} {power[n]}\n" for n in names))
        return 0
    if len(argv) % 2:
        print("fake wlopm: only --on, --off or --toggle, each with an output or *", file=sys.stderr)
        return 1
    for op, name in zip(argv[::2], argv[1::2]):
        if op not in ("--on", "--off", "--toggle"):
            print(f"fake wlopm: unknown operation {op}", file=sys.stderr)
            return 1
        which = names if name == "*" else [name]
        for n in which:
            if n not in power:
                print(f"ERROR: output {n} not found", file=sys.stderr)
                return 1
            power[n] = op[2:] if op != "--toggle" else "off" if power[n] == "on" else "on"
    with open(state_path(), "w") as f:
        json.dump({**saved, **power}, f)
    return 0
