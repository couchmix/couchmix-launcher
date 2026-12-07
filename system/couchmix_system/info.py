"""What the About section says: versions, and how the box is doing.

Versions come from each installed component’s REVISION file.

The console's id (console_id) is what its mDNS record (announce.py) and
couchmix-dev know it by: a hash of /etc/machine-id, so it lasts as long as
the install does, and the machine-id itself, which systemd says not to
expose, never leaves the console.
"""

import hashlib
import os
from pathlib import Path
import platform
import re
import subprocess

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


def model_name(path="/sys/class/dmi/id"):
    fields = [first_line(os.path.join(path, name)) for name in ("sys_vendor", "product_name")]
    return " ".join(filter(None, fields)) or None


def versions(dirs, run=subprocess.run, model_path="/sys/class/dmi/id"):
    """dirs: {"launcher": path, "console": path, "system": path}."""
    revisions = {name: revision(path, run) if path is not None else None for name, path in dirs.items()}
    return {"runner": revisions.get("console"), **revisions,
            "model": model_name(model_path),
            "os": os_name(), "kernel": platform.release() or None, "labwc": labwc_version(run)}


def uptime_s(path="/proc/uptime"):
    line = first_line(path)
    try:
        return float(line.split()[0]) if line else None
    except ValueError:
        return None


def _temperature_inputs(sys_class):
    drivers = [(first_line(name), name.parent) for name in sorted(sys_class.glob("hwmon/hwmon*/name"))]
    for preferred in ("k10temp", "zenpower", "coretemp"):
        devices = [directory for driver, directory in drivers if driver == preferred]
        if preferred == "coretemp":
            for directory in devices:
                for label in directory.glob("temp*_label"):
                    if first_line(label) == "Package id 0":
                        yield label.with_name(label.name.replace("_label", "_input"))
        for directory in devices:
            yield directory / "temp1_input"
    for zone_type in sorted(sys_class.glob("thermal/thermal_zone*/type")):
        if first_line(zone_type) == "x86_pkg_temp":
            yield zone_type.with_name("temp")
    yield sys_class / "thermal/thermal_zone0/temp"


def temperature_c(path=None, *, sys_class="/sys/class"):
    inputs = (path,) if path is not None else _temperature_inputs(Path(sys_class))
    for sensor in inputs:
        line = first_line(sensor)
        if line is not None:
            try:
                return round(int(line) / 1000, 1)
            except ValueError:
                continue
    return None


def facts(run=subprocess.run):
    return {"uptime_s": uptime_s(), "temperature_c": temperature_c(), "throttled": None}


def telemetry(sysfs="/sys"):
    """Read the CPU temperature and the first available GPU sensors (power is watts)."""
    sys_class = Path(sysfs) / "class"
    busy = power = None
    for card in sorted(sys_class.glob("drm/card[0-9]*")):
        if not card.name[4:].isdigit():
            continue  # DRM connector entries such as card0-HDMI-A-1
        device = card / "device"
        if busy is None:
            try:
                value = int(first_line(device / "gpu_busy_percent"))
                if 0 <= value <= 100:
                    busy = value
            except (ValueError, TypeError):
                pass
        if power is None:
            for name in device.glob("hwmon/hwmon*/name"):
                if first_line(name) != "amdgpu":
                    continue
                for sensor in ("power1_average", "power1_input"):
                    try:
                        value = int(first_line(name.parent / sensor))
                    except (ValueError, TypeError):
                        continue
                    if value >= 0:
                        power = round(value / 1_000_000, 1)
                        break
                if power is not None:
                    break
        if busy is not None and power is not None:
            break
    return {"temperature_c": temperature_c(sys_class=sys_class), "gpu_busy_percent": busy, "power_w": power}
