"""Classify console hardware from sysfs and optional evidence from the runner.

Only the runner subprocess loads graphics drivers. PCI IDs match its Vulkan
devices to the card driving the TV, even when Vulkan enumerates a dGPU first.
"""

import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys

from . import info


VENDORS = {"0x1002": "AMD", "0x8086": "Intel", "0x10de": "NVIDIA", "0x1af4": "VirtIO"}
SUPPORTED = {"0x1002": {"amdgpu"}, "0x8086": {"i915", "xe"}}
SEVERITY = {"unsupported": 0, "degraded": 1, "info": 2}


def runner_probe(console_dir, run=subprocess.run):
    try:
        if not console_dir or not (Path(console_dir) / "runner/hardware.py").is_file():
            return None
        directory = Path(console_dir).resolve(strict=True)
        result = run([sys.executable, "-P", "-m", "runner.hardware"],
                     env={**os.environ, "PYTHONPATH": str(directory)},
                     capture_output=True, text=True, errors="replace", timeout=8)
        if result.returncode or not result.stdout:
            return None
        return _validated(json.loads(result.stdout))
    except (OSError, ValueError, TypeError, RuntimeError, subprocess.SubprocessError):
        return None


def read(path):
    try:
        return path.read_text(errors="replace").strip()
    except OSError:
        return ""


def driver_name(device):
    try:
        return (device / "driver").readlink().name
    except OSError:
        return None


def _paths(directory, pattern):
    try:
        return sorted(directory.glob(pattern))
    except OSError:
        return []


def _device_path(link):
    try:
        return link.resolve(strict=True)
    except (OSError, RuntimeError):  # disappeared, inaccessible, or a symlink loop
        return None


def _graphics(sys_root, dev_root):
    drm = sys_root / "class/drm"
    devices = {}
    for pci in _paths(sys_root / "bus/pci/devices", "*"):
        if not read(pci / "class").startswith("0x03"):
            continue
        device = _device_path(pci)
        if device:
            devices[device] = {"pci": pci.name, "vendor": read(pci / "vendor"),
                               "device": read(pci / "device"), "driver": driver_name(pci),
                               "cards": [], "render_nodes": [], "connected": []}
    # A platform framebuffer can drive the display even if an unbound PCI GPU
    # is present. Virtio DRM nodes can belong to a child of the PCI function.
    for node in _paths(drm, "*"):
        if not re.fullmatch(r"(?:card|renderD)\d+", node.name):
            continue
        device = _device_path(node / "device")
        if device is None:
            continue
        gpu = next((devices[p] for p in (device, *device.parents) if p in devices), None)
        if gpu is None:
            gpu = devices.setdefault(device, {"pci": None, "vendor": None, "device": None,
                                              "driver": driver_name(device), "cards": [],
                                              "render_nodes": [], "connected": []})
        if node.name.startswith("renderD"):
            if os.path.exists(dev_root / "dri" / node.name):
                gpu["render_nodes"].append(node.name)
        else:
            gpu["cards"].append(node.name)
            gpu["connected"].extend(p.parent.name for p in _paths(drm, node.name + "-*/status")
                                    if read(p) == "connected")
    return list(devices.values())


def _version(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,4}(?:\.[0-9]{1,4}){1,2}", value):
        return tuple(map(int, value.split(".")))
    return ()


def _validated(profile):
    """Old profiles omit inventory. A malformed result must not take down the daemon."""
    if not isinstance(profile, dict) or not isinstance(profile.get("graphics"), dict):
        return None
    if not all(_version(v) for v in profile["graphics"].values()):
        return None
    for field in ("details", "vendors"):
        mapping = profile.get(field, {})
        if not isinstance(mapping, dict) or not all(isinstance(v, str) for v in mapping.values()):
            return None
    for field in ("software_only", "software_gpu"):
        if field in profile and not isinstance(profile[field], bool):
            return None
    inventory = profile.get("vulkan_devices", [])
    if not isinstance(inventory, list) or not all(isinstance(d, dict) for d in inventory):
        return None
    return profile


def _vulkan(gpus, profile):
    """Use PCI identities across all ICDs. Old single-GPU profiles also work."""
    devices = profile.get("vulkan_devices")
    if not isinstance(devices, list):
        graphics = profile.get("graphics") or {}
        version = graphics.get("vulkan")
        vendor = (profile.get("vendors") or {}).get("vulkan")
        pci = [g for g in gpus if g["pci"] and (vendor is None or g["vendor"] == vendor)]
        if len(pci) == 1 and version and not profile.get("software_gpu"):
            devices = [{"vendor": pci[0]["vendor"], "device": pci[0]["device"],
                        "version": version, "name": (profile.get("details") or {}).get("vulkan")}]
        else:
            devices = []
    for gpu in gpus:
        candidates = [d for d in devices if isinstance(d, dict) and not d.get("software")
                      and gpu["vendor"] and d.get("vendor") == gpu["vendor"]
                      and d.get("device") == gpu["device"] and _version(d.get("version"))]
        if candidates:
            best = max(candidates, key=lambda d: _version(d["version"]))
            name = best.get("name")
            gpu.update(vulkan=best["version"], name=name[:256] if isinstance(name, str) else None)


def _memory(proc_root):
    match = re.search(r"^MemTotal:\s+(\d+) kB$", read(proc_root / "meminfo"), re.MULTILINE)
    return int(match[1]) // 1024 if match else None


def _secure_boot(efi):
    try:
        var = efi / "efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c"
        data = var.read_bytes()
    except OSError:
        return None
    # efivarfs prepends four attribute bytes to the one-byte EFI variable.
    return bool(data[4]) if len(data) == 5 and data[4] in (0, 1) else None


def supported_driver(gpu):
    return gpu.get("driver") in SUPPORTED.get(gpu.get("vendor"), ())


def classify(probe=None, *, sys_root="/sys", proc_root="/proc", dev_root="/dev"):
    sys_root, proc_root, dev_root = map(Path, (sys_root, proc_root, dev_root))
    probe = _validated(probe)
    profile = probe or {}
    gpus = _graphics(sys_root, dev_root)
    _vulkan(gpus, profile)
    attached = [g for g in gpus if g["connected"]]
    candidates = attached or gpus
    # If any connected TV is on an unsupported GPU, explain that port first.
    gpu = next((g for g in candidates if attached and not supported_driver(g)), None)
    gpu = gpu or next((g for g in candidates if supported_driver(g)), None)
    gpu = gpu or next(iter(candidates), {})
    driver = gpu.get("driver")
    vulkan = gpu.get("vulkan")
    software = bool(profile.get("software_only") or
                    (profile.get("software_gpu") and "software_only" not in profile))
    warnings = []

    def warn(code, severity, summary, action):
        warnings.append(dict(code=code, severity=severity, summary=summary, action=action))

    pci_vendors = {g["vendor"] for g in gpus if g["pci"]}
    active = attached or ([gpu] if gpu else [])
    if pci_vendors == {"0x10de"} or any(g["vendor"] == "0x10de" for g in attached):
        warn("nvidia_unsupported", "unsupported", "NVIDIA graphics are unsupported.",
             "Connect the TV to the AMD or Intel integrated graphics port, or use a PC with supported graphics.")
    elif any(g["vendor"] == "0x10de" for g in gpus):
        if attached and all(supported_driver(g) for g in attached):
            warn("hybrid_nvidia_ignored", "info", "The TV is connected to supported integrated graphics.",
                 "Keep the TV on this port. The NVIDIA GPU is unsupported.")
        elif not attached or any(not g["pci"] for g in attached):
            # A firmware framebuffer gives us no evidence about its physical
            # wiring. If it is the active output, prioritize the usable port.
            severity = "unsupported" if attached and not supported_driver(gpu) else "degraded"
            warn("hybrid_output_unknown", severity, "The TV's graphics port could not be identified.",
                 "Connect the TV to the integrated AMD or Intel port, enable the iGPU in firmware and rerun couchmix-hw-check.")
    if any(g["driver"] == "radeon" for g in active):
        warn("legacy_amd_radeon", "unsupported", "This AMD GPU uses the legacy radeon driver.",
             "Use an AMD GPU supported by amdgpu or a supported Intel GPU.")
    if software:
        warn("software_gpu", "unsupported", "Only software graphics rendering is available.",
             "Check for nomodeset and missing GPU firmware with couchmix-hw-check. Use physical hardware for games.")
    elif not supported_driver(gpu) and not any(w["severity"] == "unsupported" for w in warnings):
        warn("no_hardware_gpu", "unsupported", "No supported graphics driver is active for this display.",
             "Check BIOS graphics settings and remove nomodeset. Check couchmix-hw-check for missing firmware.")
    elif supported_driver(gpu) and (not gpu["render_nodes"] or (probe is not None and not profile["graphics"])):
        warn("no_hardware_gpu", "unsupported", "No hardware renderer is available for this graphics device.",
             "Check for nomodeset, missing GPU firmware or a disabled GPU in BIOS. Use physical hardware for games.")
    elif supported_driver(gpu) and not vulkan:
        if probe is None:
            warn("graphics_probe_unavailable", "degraded", "Graphics API versions could not be verified.",
                 "Run couchmix-hw-check in the console session and check the installed runner and graphics drivers.")
        elif "vulkan_devices" not in profile and profile["graphics"].get("vulkan"):
            warn("vulkan_unattributed", "degraded", "The runner detected Vulkan but could not identify this GPU's version.",
                 "Use the current Couchmix runner and rerun couchmix-hw-check with the TV connected.")
        else:
            warn("vulkan_unavailable", "degraded", "No hardware Vulkan device was found for this graphics port.",
                 "Check the Mesa Vulkan drivers and GPU firmware. Local OpenGL games may still work.")
    elif supported_driver(gpu) and vulkan and _version(vulkan) < (1, 3):
        warn("vulkan_too_old", "degraded", f"This GPU provides Vulkan {vulkan}.",
             "Play local OpenGL games or use a Vulkan 1.3 GPU for modern Steam Proton games.")

    memory = _memory(proc_root)
    if memory is not None and memory < 8192:
        warn("low_memory", "unsupported" if memory < 4096 else "degraded",
             f"The console has {memory} MiB of usable RAM after firmware and graphics reservations.",
             "Use at least 4 GiB of usable RAM for Couchmix, or 8 GiB or more for Steam Proton games.")
    efi = sys_root / "firmware/efi"
    uefi = os.path.isdir(efi)
    if not uefi or read(efi / "fw_platform_size") == "32":
        warn("not_uefi", "unsupported", "The console requires 64-bit UEFI firmware.",
             "Boot the USB in 64-bit UEFI mode with Legacy/CSM disabled.")
    arch = platform.machine()
    if arch not in ("x86_64", "AMD64"):
        warn("unsupported_arch", "unsupported", "This image requires an x86-64 PC.",
             "Use a 64-bit AMD or Intel PC with 64-bit UEFI.")
    warnings.sort(key=lambda w: SEVERITY[w["severity"]])
    name = gpu.get("name") or VENDORS.get(gpu.get("vendor"), "Unknown GPU")
    stack = " / ".join(filter(None, [driver, f"Vulkan {vulkan}" if vulkan else None]))
    cpu = {}
    for line in read(proc_root / "cpuinfo").split("\n\n", 1)[0].splitlines():
        key, _, value = line.partition(":")
        cpu[key.strip()] = value.strip()
    return {"status": warnings[0]["severity"] if warnings and warnings[0]["severity"] != "info" else "supported",
            "gpu": f"{name} ({stack})" if stack else name, "driver": driver, "vulkan": vulkan,
            "gpus": gpus, "software_gpu": software, "memory_total_mb": memory, "uefi": uefi,
            "secure_boot": _secure_boot(efi), "arch": arch, "model": info.model_name(sys_root / "class/dmi/id"),
            "cpu": {"vendor": cpu.get("vendor_id"), "model": cpu.get("model name"), "microcode": cpu.get("microcode")},
            "warnings": warnings}
