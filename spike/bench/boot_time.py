#!/usr/bin/env python3
"""Where a boot's time goes, from the restart press to the launcher's first
frame (milestone 011, item 4).

  boot_time.py profile [--results DIR]

Run on the Pi once the console is up after a boot, before anything restarts
its services (a unit's timestamps are its latest start's). Writes
<results>/boot-<time>/profile.{json,md} and the raw systemd-analyze output
next to them, and prints the table.

Every mark is seconds of CLOCK_MONOTONIC, which starts with the kernel's
timekeeping (the kernel's own floor: the firmware and bootloader run before
it). The marks come from systemd's own unit timestamps, logind's session,
labwc's process, the Wayland socket, the user manager's journal and the
launcher's launcher.jsonl (launcher_start, first_frame).

Before the kernel: when the restart was pressed with
system/pi/check_restart.py press (its press file names the boot it was
pressed in), the time from the press to the kernel's start is the wall
clock's (the Pi keeps it across a restart). With a persistent journal, the
previous boot's last entry splits that into the shutdown and what follows
it: the reset, the firmware, and loading the kernel and initramfs.

The journal: Raspberry Pi OS keeps it in memory, one file for everyone,
which root, adm and systemd-journal may read. The dev Pi's user is in adm;
a console from the image in developer mode has systemd-journal (its
extras), from the next login, and sudo. Unreadable, it's read with sudo -n,
and if that can't either, the profile says so rather than leaving the
user units' marks out without a word.
"""

import argparse
import json
import os
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
RT = os.environ.get("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
PRESS = os.path.join(HOME, "couchmix", "results", "m006-pi", "restart-press.json")
COUCHMIX_UNITS = ["couchmix-supervisor.service", "couchmix-input.service", "couchmix-bt.service",
                  "couchmix-system.service", "couchmix-launcher.service"]
# System units on the way to the console session, in roughly boot order.
SYSTEM_UNITS = ["local-fs.target", "sysinit.target", "basic.target", "cloud-init-main.service",
                "cloud-init-network.service", "dbus.service", "systemd-logind.service",
                "NetworkManager.service", "network.target", "systemd-user-sessions.service",
                "getty@tty1.service", "user@%d.service" % os.getuid(), "ssh.service",
                "bluetooth.service", "multi-user.target", "NetworkManager-wait-online.service",
                "network-online.target"]
MSG_STARTING = "7d4958e842da4a758f6c1cdc7b36dcc5"
MSG_STARTED = "39f53479d3a045ac8e11786248231fbf"


def run(cmd, timeout=30):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def sec(us):
    """A systemd *TimestampMonotonic (µs) as seconds, or None if unset."""
    try:
        us = int(us)
    except (TypeError, ValueError):
        return None
    return round(us / 1e6, 3) if us > 0 else None


def show(unit, props, user=False):
    cmd = ["systemctl"] + (["--user"] if user else []) + ["show"] + ([unit] if unit else []) + ["-p" + p for p in props]
    out = {}
    for line in run(cmd).splitlines():
        k, _, v = line.partition("=")
        out[k] = v
    return out


def boot_id():
    with open("/proc/sys/kernel/random/boot_id") as f:
        return f.read().strip().replace("-", "")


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


def this_boot(records, uptime):
    """The records since CLOCK_MONOTONIC last went back (this boot)."""
    start = 0
    for i in range(1, len(records)):
        if records[i].get("t", 0) < records[i - 1].get("t", 0) - 1:
            start = i
    recs = records[start:]
    return recs if recs and recs[0].get("t", 1e18) <= uptime else []


JOURNAL_NOTES = []  # why the journal couldn't be read, said in the profile


def journal(args):
    """journalctl's entries for args, as dicts. Through sudo -n when the
    journal is the system's to read (not this user's groups')."""
    cmd = ["journalctl", "--no-pager", "-o", "json"] + args
    out = []

    def call(c):
        try:
            return subprocess.run(c, capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as e:
            return subprocess.CompletedProcess(c, 1, "", str(e))
    r = call(cmd)
    text = r.stdout
    if "insufficient permissions" in (r.stderr or ""):
        r = call(["sudo", "-n"] + cmd)
        if r.returncode == 0:
            text = r.stdout
            note = "read with sudo"
        else:
            text = ""
            note = "the journal is unreadable here (%s): no user units' marks" % (r.stderr or "").strip()[:160]
        if note not in JOURNAL_NOTES:
            JOURNAL_NOTES.append(note)
    for line in text.splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def user_unit_events():
    """{unit: {"starting": t, "started": t}}: each couchmix unit's first start
    this boot, from the user manager's messages."""
    ev = {}
    for e in journal(["-b", "_UID=%d" % os.getuid(), "_COMM=systemd"]):
        unit = e.get("USER_UNIT") or e.get("UNIT")
        kind = {MSG_STARTING: "starting", MSG_STARTED: "started"}.get(e.get("MESSAGE_ID"))
        if not unit or not kind:
            continue
        t = int(e["__MONOTONIC_TIMESTAMP"]) / 1e6
        ev.setdefault(unit, {}).setdefault(kind, round(t, 3))
    return ev


def seat_session():
    """The console's own session: seat0 on tty1 (the autologin)."""
    for line in run(["loginctl", "list-sessions", "--no-legend"]).splitlines():
        sid = line.split()[0]
        p = {}
        for kv in run(["loginctl", "show-session", sid, "-p", "Seat", "-p", "TTY", "-p", "TimestampMonotonic",
                       "-p", "Leader", "-p", "Service"]).splitlines():
            k, _, v = kv.partition("=")
            p[k] = v
        if p.get("Seat") == "seat0" and p.get("TTY") == "tty1":
            p["Id"] = sid
            return p
    return None


def proc_start(pid):
    """A process's start, seconds since boot."""
    try:
        with open("/proc/%d/stat" % pid) as f:
            fields = f.read().rsplit(")", 1)[1].split()
        return round(int(fields[19]) / os.sysconf("SC_CLK_TCK"), 3)
    except (OSError, ValueError, IndexError):
        return None


def pid_of(name):
    for line in run(["pgrep", "-x", "-u", str(os.getuid()), name]).split():
        return int(line)
    return None


def wayland_socket_mark(offset):
    env = dict(kv.split("=", 1) for kv in run(["systemctl", "--user", "show-environment"]).splitlines() if "=" in kv)
    name = env.get("WAYLAND_DISPLAY", "wayland-0")
    try:
        st = os.stat(os.path.join(RT, name + ".lock"))
    except OSError:
        try:
            st = os.stat(os.path.join(RT, name))
        except OSError:
            return name, None
    return name, round(st.st_mtime - offset, 3)


def previous_boot(press, offset):
    """The time before the kernel: press to the old boot's last journal entry
    (the shutdown) and from there to this kernel's start."""
    out = {}
    if not press:
        return out
    if press.get("boot_id", "").replace("-", "") == boot_id():
        out["note"] = "the press file is from this boot: no restart since"
        return out
    kernel_rt = offset
    if not 0 < kernel_rt - press["press_realtime"] < 300:
        out["note"] = "the press file is from an older boot"
        return out
    out["press_to_kernel_s"] = round(kernel_rt - press["press_realtime"], 3)
    entries = journal(["-b", "-1", "-n", "400"])
    if entries:
        prev = entries[0].get("_BOOT_ID", "")
        if prev == press.get("boot_id", "").replace("-", ""):
            last = int(entries[-1]["__REALTIME_TIMESTAMP"]) / 1e6
            out["shutdown_s"] = round(last - press["press_realtime"], 3)
            out["after_shutdown_to_kernel_s"] = round(kernel_rt - last, 3)
            out["last_entry"] = entries[-1].get("MESSAGE", "")[:120]
            # The slowest stops, from "Stopping X" to "Stopped X".
            stopping, stops = {}, []
            for e in journal(["-b", "-1", "--since", "@%d" % int(press["press_realtime"])]):
                unit = e.get("UNIT") or e.get("USER_UNIT")
                msg = e.get("MESSAGE", "")
                t = int(e["__REALTIME_TIMESTAMP"]) / 1e6
                if not unit:
                    continue
                if msg.startswith("Stopping "):
                    stopping.setdefault(unit, t)
                elif (msg.startswith("Stopped ") or msg.endswith("Deactivated successfully.")) and unit in stopping:
                    stops.append((round(t - stopping.pop(unit), 3), unit, round(t - press["press_realtime"], 3)))
            stops.sort(reverse=True)
            out["slowest_stops"] = [{"unit": u, "took_s": d, "done_after_press_s": at} for d, u, at in stops[:8]]
        else:
            out["note"] = "no journal for the boot the press was in (the journal is volatile)"
    return out


def profile(args):
    uptime = float(open("/proc/uptime").read().split()[0])
    offset = time.time() - time.monotonic()  # the kernel's start on the wall clock
    marks = []  # (t, what)

    def mark(t, what):
        if t is not None:
            marks.append((t, what))

    mgr = show("", ["UserspaceTimestampMonotonic", "InitRDTimestampMonotonic", "FinishTimestampMonotonic"])
    mark(0.0, "kernel starts (CLOCK_MONOTONIC 0)")
    mark(sec(mgr.get("InitRDTimestampMonotonic")), "initrd (systemd in it)")
    mark(sec(mgr.get("UserspaceTimestampMonotonic")), "systemd starts (userspace)")
    units = {}
    for u in SYSTEM_UNITS:
        p = show(u, ["ActiveState", "InactiveExitTimestampMonotonic", "ActiveEnterTimestampMonotonic",
                     "ExecMainStartTimestampMonotonic", "Type"])
        if p.get("ActiveState") in (None, "", "inactive") and not sec(p.get("ActiveEnterTimestampMonotonic")):
            continue
        units[u] = {"start": sec(p.get("InactiveExitTimestampMonotonic")),
                    "ready": sec(p.get("ActiveEnterTimestampMonotonic")),
                    "exec": sec(p.get("ExecMainStartTimestampMonotonic")), "type": p.get("Type")}
        if u.endswith(".target"):
            mark(units[u]["ready"], u)
        else:
            if units[u]["start"] != units[u]["ready"]:
                mark(units[u]["start"], u + " starting")
            mark(units[u]["ready"], u + " up")
            if u.startswith("getty@") and units[u]["exec"] and units[u]["exec"] - (units[u]["ready"] or 0) > 0.05:
                mark(units[u]["exec"], u + " runs agetty (Type=%s)" % units[u]["type"])
    mark(sec(mgr.get("FinishTimestampMonotonic")), "systemd: startup finished")

    sess = seat_session()
    if sess:
        mark(sec(sess.get("TimestampMonotonic")), "tty1 session %s opens (%s)" % (sess.get("Id"), sess.get("Service")))
    lpid = pid_of("labwc")
    mark(proc_start(lpid) if lpid else None, "labwc's process (the login shell, exec'd)")
    wl, wl_t = wayland_socket_mark(offset)
    mark(wl_t, "labwc's Wayland socket (%s)" % wl)

    ev = user_unit_events()
    target = ev.get("couchmix.target", {})
    starts = [ev[u]["starting"] for u in COUCHMIX_UNITS if ev.get(u, {}).get("starting")]
    mark(min(starts) if starts else None, "labwc's autostart starts couchmix.target")
    for u in COUCHMIX_UNITS:
        e = ev.get(u, {})
        if e.get("started") is not None:
            mark(e["started"], u.replace(".service", "") + (" runs" if u.endswith("launcher.service") else " up"))
    mark(target.get("started"), "couchmix.target")

    launcher = this_boot(jsonl(os.path.join(args.results, "launcher.jsonl")), uptime)
    start = next((r for r in launcher if r.get("kind") == "launcher_start"), None)
    first = next((r for r in launcher if r.get("kind") == "first_frame"), None)
    content = next((r for r in launcher if r.get("kind") == "first_content"), None)
    mark(start and round(start["t"], 3), "launcher_start (window up, QML loaded)")
    mark(first and round(first["t"], 3), "launcher's first frame")
    if content and first and content["t"] - first["t"] > 0.01:
        mark(round(content["t"], 3), "launcher's first content")
    marks.sort()

    press = None
    try:
        with open(PRESS) as f:
            press = json.load(f)
    except (OSError, ValueError):
        pass
    before = previous_boot(press, offset)

    first_t = first and first["t"]
    summary = {
        "boot_id": boot_id(), "uptime_s": round(uptime, 1),
        "kernel_start": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(offset)),
        "clock_synchronized": run(["timedatectl", "show", "-P", "NTPSynchronized"]).strip() == "yes",
        "kernel_to_userspace_s": sec(mgr.get("UserspaceTimestampMonotonic")),
        "kernel_to_session_s": sess and sec(sess.get("TimestampMonotonic")),
        "kernel_to_first_frame_s": first_t and round(first_t, 3),
        "launcher_since_start_s": first and first.get("since_start_s"),
        "launcher_startup_s": start and start.get("startup_s"),
        "before_kernel": before,
        "press_to_first_frame_s": round(before["press_to_kernel_s"] + first_t, 3)
        if first_t and "press_to_kernel_s" in before else None,
        "journal": JOURNAL_NOTES or None,
        "revision": open(os.path.join(HOME, "couchmix-spike", "REVISION")).read().strip()
        if os.path.exists(os.path.join(HOME, "couchmix-spike", "REVISION")) else None,
    }

    out_dir = os.path.join(args.results, "boot-" + time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(out_dir, exist_ok=True)
    raw = {"analyze.txt": ["systemd-analyze"], "blame.txt": ["systemd-analyze", "blame"],
           "critical-chain.txt": ["systemd-analyze", "critical-chain", "getty@tty1.service", "multi-user.target"],
           "user-critical-chain.txt": ["systemd-analyze", "--user", "critical-chain", "couchmix-launcher.service"]}
    for name, cmd in raw.items():
        with open(os.path.join(out_dir, name), "w") as f:
            f.write(run(cmd))

    lines = ["# Boot profile, %s (%s)" % (summary["kernel_start"], summary["revision"]), "",
             "| t (s) | +Δ (s) | mark |", "|---:|---:|---|"]
    prev = 0.0
    for t, what in marks:
        lines.append("| %.3f | %+.3f | %s |" % (t, t - prev, what))
        prev = t
    lines += ["", "Kernel to the launcher's first frame: %s s" % summary["kernel_to_first_frame_s"]]
    for note in JOURNAL_NOTES:
        lines.append("Journal: %s" % note)
        if "unreadable" in note:
            print("WARNING: " + note, file=sys.stderr)
    if before:
        lines.append("Before the kernel: %s" % json.dumps(before))
    if summary["press_to_first_frame_s"]:
        lines.append("Press to the launcher's first frame: %s s" % summary["press_to_first_frame_s"])
    text = "\n".join(lines) + "\n"
    with open(os.path.join(out_dir, "profile.md"), "w") as f:
        f.write(text)
    with open(os.path.join(out_dir, "profile.json"), "w") as f:
        json.dump({"summary": summary, "marks": [{"t": t, "what": w} for t, w in marks], "units": units,
                   "user_units": ev}, f, indent=1)
    print(text + "\n" + json.dumps(summary, indent=1) + "\n" + out_dir)


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    pr = sub.add_parser("profile")
    pr.add_argument("--results", default=os.path.join(HOME, "couchmix", "results"))
    args = p.parse_args()
    {"profile": profile}[args.cmd](args)


if __name__ == "__main__":
    main()
