"""Simulate wlopm for the headless labwc output."""

import json
import os
import sys


def state_path():
    directory = os.environ.get("COUCHMIX_FAKE_DIR") or os.path.join(
        os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "couchmix-fakes")
    os.makedirs(directory, exist_ok=True)
    return os.path.join(directory, "wlopm.json")


def main(argv):
    names = ["HEADLESS-1"]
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
