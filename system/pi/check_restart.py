#!/usr/bin/env python3
"""Restart for real, over a game with a save (milestone 006, task 5).

On the Pi, with the console up and a game with a save running (the Godot
probe, whose user://probe-save.json counts its frames, or the test kit's
countcart, whose /save/counter is a number in text):

  python3 check_restart.py press     notes the save's counter, the time and
                                     the launcher's place, then asks
                                     couchmix-system to restart
  python3 check_restart.py after     once it's back: the time from the press
                                     to the launcher's first frame, the save,
                                     the services, display, volume and place

The press time is the wall clock, which the Pi keeps across the restart
(its RTC, then NTP). The launcher's first frame is CLOCK_MONOTONIC, put on
the wall clock with the offset between the two as it is when "after" runs.
Run it once the clock is synchronized (timedatectl), or the offset is off by
however much NTP still has to step it.
"""

import json
import os
import glob
import socket
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
RT = os.environ.get("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
RESULTS = os.path.join(HOME, "couchmix", "results")
PRESS = os.path.join(RESULTS, "m006-pi", "restart-press.json")
SERVICES = ["couchmix-supervisor", "couchmix-input", "couchmix-launcher", "couchmix-bt", "couchmix-system"]


def call(sock, msg, timeout=10):
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout)
    s.connect(os.path.join(RT, sock))
    s.sendall((json.dumps(msg) + "\n").encode())
    f = s.makefile("rb")
    for line in f:
        m = json.loads(line)
        if m.get("reply_to") == msg["cmd"]:
            s.close()
            return m
    raise RuntimeError(f"no reply to {msg}")


def save_path(st):
    # The game's profile is the active one (milestone 017). A game's saves
    # are a directory (milestone 021), its /save, which is its $HOME. A
    # Godot game's user:// is ~/.local/share/godot/app_userdata/<project>/,
    # where the Godot probe keeps probe-save.json; countcart keeps
    # /save/counter.
    saves = os.path.join(HOME, "couchmix", "saves", st.get("profile") or "default")
    if st.get("game"):
        d = os.path.join(saves, st["game"])
    elif st.get("cart"):
        d = os.path.join(saves, "dev-" + st["cart"].rsplit(".", 1)[0])
    else:
        return None
    probes = sorted(glob.glob(os.path.join(glob.escape(d), ".local", "share", "godot", "app_userdata", "*",
                                           "probe-save.json")))
    if probes:
        return probes[0]
    return os.path.join(d, "counter")


def counter(path):
    try:
        with open(path, "rb") as f:
            raw = f.read(65536)
    except (OSError, TypeError):
        return None
    try:
        if path.endswith(".json"):
            n = json.loads(raw).get("frames")
        else:
            n = int(raw.decode().strip())
    except (ValueError, AttributeError, UnicodeDecodeError):
        return None
    return n if isinstance(n, int) and not isinstance(n, bool) and n >= 0 else None


def text(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None


def read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def jsonl(path):
    out = []
    try:
        with open(path) as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return out


def pick(r, *keys):
    return {k: r[k] for k in keys if r.get(k) is not None}


def this_boot(records):
    """The records since CLOCK_MONOTONIC last went back (this boot)."""
    start = 0
    for i in range(1, len(records)):
        if records[i].get("t", 0) < records[i - 1].get("t", 0) - 1:
            start = i
    return records[start:]


def current_mode():
    for line in (text(["wlr-randr"]) or "").splitlines():
        if "current" in line:
            return line.strip()
    return None


def boot_id():
    with open("/proc/sys/kernel/random/boot_id") as f:
        return f.read().strip()


def press():
    st = call("couchmix.sock", {"cmd": "status"})
    path = save_path(st)
    rec = {"boot_id": boot_id(), "supervisor": st, "save": path, "save_counter_before": counter(path),
           "save_mtime_before": os.path.getmtime(path) if path and os.path.exists(path) else None,
           "launcher_state": read_json(os.path.join(HOME, "couchmix", "launcher-state.json")),
           "settings": read_json(os.path.join(HOME, "couchmix", "settings.json")),
           "mode": current_mode(), "volume": text(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"])}
    if st.get("state") not in ("running", "paused"):
        print("no game is running: the restart wouldn't have a save to write", file=sys.stderr)
    rec["press_realtime"], rec["press_monotonic"] = time.time(), time.monotonic()
    os.makedirs(os.path.dirname(PRESS), exist_ok=True)
    with open(PRESS, "w") as f:
        json.dump(rec, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    print(json.dumps(rec, indent=1), flush=True)
    print(json.dumps(call("couchmix-system.sock", {"cmd": "power", "action": "reboot"})), flush=True)


def after():
    p = read_json(PRESS)
    if not p:
        sys.exit(f"no {PRESS}: run press first")
    out = {"rebooted": boot_id() != p["boot_id"],
           "clock_synchronized": text(["timedatectl", "show", "-P", "NTPSynchronized"]) == "yes"}
    offset = time.time() - time.monotonic()
    launcher = this_boot(jsonl(os.path.join(RESULTS, "launcher.jsonl")))
    first = next((r for r in launcher if r.get("kind") == "first_frame"), None)
    start = next((r for r in launcher if r.get("kind") == "launcher_start"), None)
    if first:
        out["press_to_first_frame_s"] = round(first["t"] + offset - p["press_realtime"], 2)
        out["boot_to_first_frame_s"] = round(first["t"], 2)
        out["launcher_size"] = start and start.get("size")
    # The old boot's records after the press: what happened before logind.
    sysrecs = [r for r in jsonl(os.path.join(RESULTS, "system.jsonl"))
               if p["press_monotonic"] <= r.get("t", 0) <= p["press_monotonic"] + 60]
    out["power"] = [pick(r, "t", "kind", "why", "ok", "state") for r in sysrecs
                    if r.get("kind") in ("power", "power_go", "power_called")]
    events = [r for r in jsonl(os.path.join(RESULTS, "events.jsonl"))
              if p["press_monotonic"] <= r.get("t", 0) <= p["press_monotonic"] + 60]
    out["game"] = [pick(r, "t", "kind", "reason", "sig", "rc") for r in events
                   if r.get("kind") in ("kill", "saved", "save_failed", "terminated")]
    now = counter(p["save"])
    out["save"] = {"before": p["save_counter_before"], "after": now,
                   "kept": now is not None and p["save_counter_before"] is not None
                   and now >= p["save_counter_before"],
                   "written_after_press_s": round(os.path.getmtime(p["save"]) - p["press_realtime"], 3)
                   if p["save"] and os.path.exists(p["save"]) else None}
    out["services"] = {s: text(["systemctl", "--user", "is-active", s]) for s in SERVICES}
    out["mode"] = current_mode()
    out["volume"] = text(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"])
    out["settings_same"] = read_json(os.path.join(HOME, "couchmix", "settings.json")) == p["settings"]
    restored = next((r for r in launcher if r.get("kind") == "place_restored"), None)
    out["place"] = {"before": p["launcher_state"], "restored": restored and
                    {k: restored.get(k) for k in ("focus", "index", "background", "profile")}}
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    {"press": press, "after": after}.get(sys.argv[1] if len(sys.argv) > 1 else "", lambda: sys.exit(__doc__))()
