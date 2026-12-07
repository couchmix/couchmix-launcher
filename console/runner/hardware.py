"""Hardware and memory available to the console session."""
import json
import os
from pathlib import Path
import platform


def _memory_field(field, meminfo):
    try:
        for line in Path(meminfo).read_text().splitlines():
            if line.startswith(field + ":"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def memtotal_bytes(meminfo="/proc/meminfo"):
    return _memory_field("MemTotal", meminfo)


def memavailable_bytes(meminfo="/proc/meminfo"):
    return _memory_field("MemAvailable", meminfo)


def auto_memory_max(total):
    return max(512 << 20, (total or 4 << 30) - (1024 << 20))


def software_gpu_allowed(environ=None):
    env = os.environ if environ is None else environ
    return (env.get("COUCHMIX_ALLOW_SOFTWARE_GPU") == "1" or env.get("LIBGL_ALWAYS_SOFTWARE") == "1"
            or env.get("WLR_BACKENDS") == "headless" or env.get("WLR_RENDERER") == "pixman")


def version_key(value):
    return tuple((len(part.lstrip("0")), part.lstrip("0")) for part in value.split("."))


def probe(allow_software=False, memory_max_mb=None):
    from runner import graphics_probe
    total = memtotal_bytes()
    observed = list(graphics_probe.enumerate_graphics(allow_software))
    devices = graphics_probe.detect(allow_software, observed)
    graphics = {api: item.version for api, item in devices.items()}
    vk = devices.get("vulkan")
    return {"arch": platform.machine(), "graphics": graphics, "memory_total_mb": total >> 20 if total else None,
            "memory_max_mb": memory_max_mb if memory_max_mb is not None else auto_memory_max(total) >> 20,
            "preferred_graphics": "vulkan" if vk and not vk.software else "gles",
            "software_gpu": any(dev.software for dev in devices.values()),
            "software_only": bool(observed) and all(dev.software for dev in observed),
            "vendors": {api: dev.vendor_id for api, dev in devices.items() if dev.vendor_id},
            "vulkan_devices": [{"name": d.name, "vendor": d.vendor_id, "device": d.device_id,
                                "version": d.version, "software": d.software}
                               for d in observed if d.api == "vulkan"],
            "details": {api: value.name for api, value in devices.items()}}


if __name__ == "__main__":
    print(json.dumps(probe(software_gpu_allowed())))
