#!/usr/bin/python3 -I
"""Probe the console user session for an A/B baseline or uninterrupted post-boot soak."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

SERVICES = ("couchmix-system", "couchmix-supervisor", "couchmix-bt", "couchmix-input", "couchmix-launcher")


def request(runtime, name, cmd):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(3)
        sock.connect(str(runtime / name))
        sock.sendall(json.dumps({"cmd": cmd}).encode() + b"\n")
        with sock.makefile("rb") as stream:
            for _ in range(32):
                line = stream.readline(2**20)
                if not line.endswith(b"\n"):
                    break
                msg = json.loads(line)
                if msg.get("reply_to") == cmd and msg.get("ok"):
                    return msg
    raise ValueError(f"{name}: no successful {cmd} reply")


def hardware(runtime):
    bt = request(runtime, "couchmix-bt.sock", "status")
    system = request(runtime, "couchmix-system.sock", "status")
    display_audio = bool(system["sound"]["output"])
    return {"bt_adapter": bool(bt.get("bluez") and (bt.get("adapter") or {}).get("address")),
            "wifi_iface": bool(system["network"]["wifi"]),
            "drm_connected": bool(system["display"]["outputs"]),
            "display_audio_sink": display_audio, "hdmi_audio_sink": display_audio}


def user_units():
    result = subprocess.run(
        ["systemctl", "--user", "show", "-p", "Id,ActiveState,SubState,NRestarts,MainPID",
         *(service + ".service" for service in SERVICES)],
        capture_output=True, text=True, check=True, timeout=5)
    units = {}
    for block in result.stdout.strip().split("\n\n"):
        props = dict(line.split("=", 1) for line in block.splitlines())
        if props.get("ActiveState") != "active" or props.get("SubState") != "running":
            raise ValueError(f"{props.get('Id')}: not running")
        if props.get("NRestarts") != "0":
            raise ValueError(f"{props.get('Id')}: restarted during trial boot")
        units[props["Id"]] = int(props["MainPID"])
    if set(units) != {service + ".service" for service in SERVICES} or any(pid <= 0 for pid in units.values()):
        raise ValueError("incomplete console service status")
    return units


def check(runtime, version, revision, before):
    units = user_units()
    request(runtime, "couchmix.sock", "status")
    info = request(runtime, "couchmix-system.sock", "info")
    if info["versions"].get("system") != revision:
        raise ValueError("couchmix-system is serving a different revision")
    now = hardware(runtime)
    missing = [name for name, present in before.items() if present and not now.get(name)]
    if missing:
        raise ValueError("lost " + ", ".join(missing))
    if not before["drm_connected"] and not now["drm_connected"]:
        return units
    with (runtime / "couchmix-launcher.ready").open("rb") as f:
        marker = json.loads(f.read(2048))
    if (marker.get("pid") != units["couchmix-launcher.service"] or marker.get("version") != version
            or marker.get("revision") != revision or not isinstance(marker.get("frames_swapped"), int)
            or marker["frames_swapped"] < 1):
        raise ValueError("launcher has not presented a frame of the trial release")
    return units


def soak(runtime, version, revision, before, *, clock=time.monotonic, sleep=time.sleep):
    limit = clock() + 75
    while True:
        try:
            pids = check(runtime, version, revision, before)
            break
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            if clock() >= limit:
                raise
            sleep(1)
    end = clock() + 15
    while clock() < end:
        sleep(1)
        if check(runtime, version, revision, before) != pids:
            raise ValueError("a console service changed PID during the health soak")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("baseline")
    trial = commands.add_parser("soak")
    trial.add_argument("version")
    trial.add_argument("revision")
    trial.add_argument("baseline")
    args = parser.parse_args()
    runtime = Path(f"/run/user/{os.getuid()}")
    try:
        if args.action == "baseline":
            supervisor = request(runtime, "couchmix.sock", "status")
            if supervisor.get("game") or supervisor.get("cart"):
                raise ValueError("finish saving and close the running game before updating")
            print(json.dumps(hardware(runtime)))
        else:
            soak(runtime, args.version, args.revision, json.loads(args.baseline))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
