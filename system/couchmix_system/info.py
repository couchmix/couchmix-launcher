"""What the About section says: versions, and how the box is doing.

Versions are read once, at start. The launcher, the console services and this service
are rsync'd copies on the Pi, not git checkouts: their deploy scripts
write each one's git revision to a REVISION file next to it. A checkout
(the sim, a laptop) is asked git instead. The runner's revision is its
native build's source hash, from the stamp console/pi/setup.sh
writes when it builds it.

Uptime, temperature and throttling are read on every ask.

The console's id (console_id) is what its mDNS record (announce.py) and
couchmix-dev know it by: a hash of /etc/machine-id, so it lasts as long as
the install does, and the machine-id itself, which systemd says not to
expose, never leaves the console.
"""

import hashlib
import os
import platform
import re
import subprocess

# vcgencmd get_throttled's bits: 0-3 now, 16-19 at some point since boot.
THROTTLE_BITS = {0: "under-voltage", 1: "frequency capped", 2: "throttled", 3: "soft temperature limit"}
DEVICE_MODEL = "/proc/device-tree/model"
MACHINE_ID = "/etc/machine-id"


def first_line(path):
    try:
        with open(path) as f:
            return f.readline().strip() or None
    except OSError:
        return None


def console_id(path=MACHINE_ID):
    """12 hex characters that name this console, or None before systemd
    has made a machine-id (none, empty, or "uninitialized" on an image
    that hasn't booted yet). Salted, so it isn't the hash anyone else
    takes of the machine-id."""
    try:
        with open(path) as f:
            mid = f.read(256).strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not mid or mid == "uninitialized":
        return None
    return hashlib.sha256(b"couchmix-console-id\n" + mid.encode()).hexdigest()[:12]


def run_text(run, args, timeout=3.0):
    try:
        r = run(args, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def revision(path, run=subprocess.run):
    """A directory's git revision, or None."""
    rev = first_line(os.path.join(path, "REVISION"))
    if rev:
        return rev
    out = run_text(run, ["git", "-C", path, "describe", "--always", "--dirty", "--abbrev=12"])
    return (out or "").strip() or None


def os_name(path="/etc/os-release"):
    try:
        with open(path) as f:
            for line in f:
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"') or None
    except OSError:
        pass
    return None


def labwc_version(run=subprocess.run):
    out = run_text(run, ["labwc", "--version"])
    m = re.search(r"labwc\s+(\S+)", out or "")
    return m[1] if m else None


def model_name(path=DEVICE_MODEL):
    """The board's device-tree model string (NUL-padded in /proc/device-tree/model),
    or None off an SBC / in a container."""
    try:
        with open(path, "rb") as f:
            raw = f.read(256)
    except OSError:
        return None
    text = raw.decode("utf-8", "replace").replace("\x00", "").strip()
    return text or None


def versions(dirs, runner_stamp, run=subprocess.run, model_path=DEVICE_MODEL):
    """dirs: {"launcher": path, "console": path, "system": path}."""
    stamp = first_line(runner_stamp)
    return {"runner": stamp[:12] if stamp else None,
            **{name: revision(path, run) for name, path in dirs.items()},
            "model": model_name(model_path),
            "os": os_name(), "kernel": platform.release() or None, "labwc": labwc_version(run)}


def decode_throttled(value):
    """{"now": [...], "since_boot": [...]} from get_throttled's bit field."""
    return {"now": [t for b, t in THROTTLE_BITS.items() if value >> b & 1],
            "since_boot": [t for b, t in THROTTLE_BITS.items() if value >> (b + 16) & 1]}


def throttled(run=subprocess.run):
    out = run_text(run, ["vcgencmd", "get_throttled"])
    m = re.search(r"throttled=(0x[0-9a-fA-F]+)", out or "")
    if not m:
        return None
    return {"raw": m[1], **decode_throttled(int(m[1], 16))}


def uptime_s(path="/proc/uptime"):
    line = first_line(path)
    try:
        return float(line.split()[0]) if line else None
    except ValueError:
        return None


def temperature_c(path="/sys/class/thermal/thermal_zone0/temp"):
    line = first_line(path)
    try:
        return round(int(line) / 1000, 1) if line else None
    except ValueError:
        return None


def facts(run=subprocess.run):
    return {"uptime_s": uptime_s(), "temperature_c": temperature_c(), "throttled": throttled(run)}
