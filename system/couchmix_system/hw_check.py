"""On-console diagnostics for the TV session, Steam and controller isolation."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess

from . import hardware, sound


def command(args, timeout=5):
    """Keep child output out of the JSON stream, including driver messages."""
    try:
        result = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    output = result.stdout if not result.returncode else result.stderr or result.stdout
    return result.returncode == 0, output.strip()


def firmware_package(blob):
    for prefix, package in (("i915/", "intel-graphics"), ("xe/", "intel-graphics"),
                            ("amdgpu/", "amd-graphics"), ("intel/sof", "sof-signed"),
                            ("intel/ibt", "iwlwifi"), ("iwlwifi-", "iwlwifi"),
                            ("mediatek/", "mediatek"), ("rtl", "realtek"), ("rtw", "realtek"),
                            ("ath", "atheros"), ("qca/", "atheros"), ("brcm/", "brcm80211")):
        if blob.startswith(prefix):
            return "firmware-" + package
    return "check the device driver's Debian firmware package"


def has_i386_icd(driver, usr_root):
    """Debian ships shared ICD manifests with architecture-specific libraries.

    The i915 kernel driver covers both ANV and HasVK hardware. The package
    installs both, so a partially installed stack can't pass on the wrong ICD.
    """
    def present(name):
        soname = f"libvulkan_{name}.so"
        if not (usr_root / "lib/i386-linux-gnu" / soname).is_file():
            return False
        for path in (usr_root / "share/vulkan/icd.d").glob(f"{name}_icd*.json"):
            try:
                icd = json.loads(path.read_bytes())["ICD"]
            except (ValueError, KeyError, OSError, TypeError):
                continue
            if (isinstance(icd, dict) and str(icd.get("library_arch", "32")) == "32"
                    and icd.get("library_path") in (soname, "/usr/lib/i386-linux-gnu/" + soname)):
                return True
        return False

    drivers = {"amdgpu": ("radeon",), "i915": ("intel", "intel_hasvk"), "xe": ("intel",)}
    return driver in drivers and all(present(name) for name in drivers[driver])


def firmware_checks(run, add):
    ok, log = run(["journalctl", "-k", "-b", "--no-pager", "-o", "cat"])
    if not ok or not log or log.startswith("-- No entries --"):
        ok, log = run(["dmesg"])
    if not ok:
        add("WARN", "Kernel firmware log unavailable", "Read the current boot's kernel journal with system access.")
    else:
        missing = sorted(set(re.findall(r"Direct firmware load for (\S+) failed", log)))
        if missing:
            for blob in missing:
                add("WARN", "Missing firmware", f"{blob} ({firmware_package(blob)})")
        else:
            add("PASS", "Kernel log has no missing firmware requests")


def network_checks(sys_root, check, add):
    interfaces = []
    wifi = False
    for iface in sorted((sys_root / "class/net").glob("*")):
        wireless = (iface / "wireless").exists() or (iface / "phy80211").exists()
        if wireless or ((iface / "device").exists() and hardware.read(iface / "type") == "1"):
            wifi |= wireless
            driver = hardware.driver_name(iface / "device") or "unknown driver"
            interfaces.append(f"{iface.name} ({'Wi-Fi' if wireless else 'Ethernet'}, {driver})")
    check("Ethernet or Wi-Fi interface", bool(interfaces), ", ".join(interfaces) or "Check the network controller firmware.")
    if interfaces and not wifi:
        add("INFO", "No Wi-Fi interface (Ethernet present)")


def audio_sink_check(sys_root, check):
    try:
        sinks, _ = sound.Wpctl().state()
        outputs = [s.description for s in sinks if s.hdmi]
        audio_classes = ("0x0401", "0x0403", "0x0480")
        intel_audio = any(hardware.read(p / "vendor") == "0x8086" and hardware.read(p / "class").startswith(audio_classes)
                          for p in (sys_root / "bus/pci/devices").glob("*"))
        hint = "Connect and turn on the HDMI or DisplayPort TV."
        if intel_audio:
            hint += " On Intel, check firmware-sof-signed and alsa-ucm-conf."
        check("TV audio sink", bool(outputs), ", ".join(outputs) or hint)
    except sound.AudioError as e:
        check("TV audio sink", False, str(e))


def pad_checks(sys_root, dev_root, etc_root, run, check, add):
    pads = 0
    for dev in sorted([*(dev_root / "input").glob("event*"), *(dev_root / "input").glob("js*")]):
        ok, props = run(["udevadm", "info", "-q", "property", str(dev)])
        if not ok:
            add("FAIL", f"Identify controller {dev}", props)
            continue
        props = props.splitlines()
        if "ID_INPUT_JOYSTICK=1" not in props:
            continue
        phys = hardware.read(sys_root / "class/input" / dev.name / "device/phys")
        if phys.startswith("couchmix/pad"):
            check(f"Read/write virtual pad {dev}", os.access(dev, os.R_OK | os.W_OK))
        elif phys.startswith("couchmix/local/pad"):
            check(f"Local game clone is private at {dev}", not os.access(dev, os.R_OK))
        elif "COUCHMIX_STEAM_VIRTUAL=1" in props:
            check(f"Steam game can open remapped controller {dev}", os.access(dev, os.W_OK))
        else:
            pads += dev.name.startswith("event")
            check(f"Physical pad {dev} is isolated", not os.access(dev, os.R_OK))
    rule = etc_root / "udev/rules.d/63-couchmix-switch-hidraw.rules"
    check("Switch hidraw udev rule is installed", rule.is_file())
    for dev in sorted(dev_root.glob("hidraw*")):
        check(f"Physical HID access to {dev} is isolated", not os.access(dev, os.R_OK))
        try:
            hid_id = (sys_root / "class/hidraw" / dev.name / "device").resolve(strict=True).name
        except (OSError, RuntimeError) as e:
            add("FAIL", f"Identify HID device for {dev}", str(e))
            continue
        switch = hid_id.startswith(("0005:057E:", "0003:057E:"))
        expected = "root:input 660" if switch else "root:root 600"
        label = f"Switch HID rumble node {dev}" if switch else f"Non-Switch HID node {dev}"
        ok, perms = run(["stat", "-c", "%U:%G %a", str(dev)])
        check(f"{label} is {expected}", ok and perms == expected, perms)
    for dev in sorted((dev_root / "couchmix-pads").glob("event*")):
        check(f"Slot {dev.name} can rumble", os.access(dev, os.W_OK))
    if pads == 0:
        add("INFO", "No physical gamepad connected", "Pair one to verify isolation.")


def collect(*, console_dir=None, sys_root=Path("/sys"), proc_root=Path("/proc"), dev_root=Path("/dev"),
            usr_root=Path("/usr"), etc_root=Path("/etc"), home=None, run=command):
    home = home or Path.home()
    profile = hardware.runner_probe(console_dir or home / "couchmix-console")
    hw = hardware.classify(profile, sys_root=sys_root, proc_root=proc_root, dev_root=dev_root)
    checks = []

    def add(level, label, detail=""):
        checks.append({"level": level, "check": label, "detail": detail})

    def check(label, yes, detail=""):
        add("PASS" if yes else "FAIL", label, detail)

    def check_command(label, *args):
        ok, out = run(list(args))
        check(label, ok, out[:2000])

    diagnostics = {w["code"]: w for w in hw["warnings"]}
    for warning in hw["warnings"]:
        add({"unsupported": "FAIL", "degraded": "WARN", "info": "INFO"}[warning["severity"]],
            warning["code"], warning["summary"] + " " + warning["action"])
    gpu_failed = any(w in diagnostics for w in ("nvidia_unsupported", "legacy_amd_radeon", "no_hardware_gpu", "software_gpu"))
    if not gpu_failed:
        check("Hardware render device", hw["driver"] in ("i915", "xe", "amdgpu"), hw["gpu"])
    if not gpu_failed and hw["vulkan"] and "vulkan_too_old" not in diagnostics:
        add("PASS", "Hardware Vulkan 1.3 or newer", hw["vulkan"])
    if hw["driver"] in ("amdgpu", "i915", "xe"):
        installed, state = run(["dpkg-query", "-W", "-f=${db:Status-Status}", "mesa-vulkan-drivers:i386"])
        ready = installed and state == "installed" and has_i386_icd(hw["driver"], usr_root)
        check("32-bit Mesa Vulkan ICD for this GPU", ready,
              hw["driver"] if ready else "Install or repair mesa-vulkan-drivers:i386 for Steam.")
    ok, out = run(["gamescope", "-w", "640", "-h", "360", "--", "vkcube", "--c", "5"], timeout=20)
    detail = "" if ok else out[-1000:]
    if not ok and gpu_failed:
        detail += " Resolve the graphics warning above before retrying gamescope."
    check("Nested gamescope presents a Vulkan window", ok, detail)

    firmware_checks(run, add)
    network_checks(sys_root, check, add)
    if any((sys_root / "class/bluetooth").glob("hci[0-9]*")):
        check_command("Bluetooth adapter", "bluetoothctl", "show")
        ok, paired = run(["bluetoothctl", "devices", "Paired"])
        add("INFO" if ok else "WARN", "Paired Bluetooth devices", paired or "None")
    else:
        add("INFO", "No Bluetooth adapter", "Use a USB pad or connect a Bluetooth adapter for wireless pads.")
    check_command("Input service", "systemctl", "is-active", "couchmix-input")
    check("Steam Input can create virtual controllers", os.access(dev_root / "uinput", os.W_OK))
    check("Compressed swap is active", bool(re.search(r"^/dev/zram0\s", hardware.read(proc_root / "swaps"), re.M)))
    check_command("PipeWire outputs", "wpctl", "status")
    audio_sink_check(sys_root, check)
    pad_checks(sys_root, dev_root, etc_root, run, check, add)

    check("Steam bootstrapper", os.access(usr_root / "games/steam", os.X_OK))
    steam_roots = [".steam/steam", ".steam/root", ".steam/debian-installation", ".local/share/Steam"]
    installed = any(os.access(home / root / "ubuntu12_32/steam", os.X_OK) for root in steam_roots)
    add("INFO", "Steam client downloaded" if installed else "Steam awaits a player-approved download")
    return {"hardware": hw, "probe": profile, "checks": checks}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="couchmix-hw-check", description=__doc__)
    parser.add_argument("--json", action="store_true", help="emit one JSON report")
    args = parser.parse_args(argv)
    report = collect()
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        hw = report["hardware"]
        print(hw["model"] or "Unknown system model", hw["arch"])
        cpu = hw["cpu"]
        print(f"CPU {cpu['model'] or 'unknown'} | Vendor {cpu['vendor'] or 'unknown'} | Microcode {cpu['microcode'] or 'unknown'}")
        states = {True: "enabled", False: "disabled", None: "unknown"}
        memory = hw["memory_total_mb"]
        ram = f"{memory} MiB" if memory is not None else "unknown"
        print(f"RAM {ram} | UEFI {states[hw['uefi']]} | Secure Boot {states[hw['secure_boot']]}")
        for g in hw["gpus"]:
            ids = f" {g['vendor']}:{g['device']}" if g["vendor"] and g["device"] else ""
            print(f"GPU {g['pci'] or 'platform'}{ids} {g['driver'] or 'unbound'}"
                  f" | Render {', '.join(g['render_nodes']) or 'none'} | Connected {', '.join(g['connected']) or 'none'}")
        profile = report["probe"] or {}
        for api, version in profile.get("graphics", {}).items():
            print(api.upper(), version, (profile.get("details") or {}).get(api, ""))
        for row in report["checks"]:
            print(f"{row['level']:<5} {row['check']}", row["detail"])
    return int(any(row["level"] == "FAIL" for row in report["checks"]))


if __name__ == "__main__":
    raise SystemExit(main())
