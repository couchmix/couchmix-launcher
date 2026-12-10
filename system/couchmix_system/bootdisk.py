"""Identify GPT partitions belonging to the mounted operating system."""
import os
from pathlib import Path
import stat


def verify_pi_root(root, bootloader=Path("/proc/device-tree/chosen/bootloader"),
                   cmdline=Path("/proc/cmdline"), blocks=Path("/sys/class/block")):
    # The EEPROM identifies the boot partition by number, not by disk.
    boot = int.from_bytes((bootloader / "partition").read_bytes(), "big")
    if boot not in (2, 3) or int((root / "partition").read_text()) != boot + 2:
        raise ValueError("the EEPROM boot partition disagrees with the running Pi root")
    label = "ROOT_A" if boot == 2 else "ROOT_B"
    roots = [arg for arg in cmdline.read_text().split() if arg.startswith("root=")]
    if roots != ["root=PARTLABEL=" + label]:
        raise ValueError("kernel root argument disagrees with the firmware boot slot")
    candidates = [part.resolve() for part in blocks.iterdir() if (part / "partition").is_file()
                  and f"PARTNAME={label}" in (part / "uevent").read_text().splitlines()]
    if candidates != [root.resolve()]:
        raise ValueError(f"cannot identify the Pi boot medium uniquely; remove other media carrying {label}")


def mounted_partition(path):
    dev = Path(path).stat().st_dev
    part = (Path("/sys/dev/block") / f"{os.major(dev)}:{os.minor(dev)}").resolve(strict=True)
    if not (part / "partition").is_file():
        raise ValueError(f"{path} must be a disk partition")
    return part


def partitions(root):
    by_label = {}
    for part in root.parent.iterdir():
        if (part / "partition").is_file():
            fields = dict(line.split("=", 1) for line in (part / "uevent").read_text().splitlines())
            label = fields.get("PARTNAME")
            if label:
                by_label.setdefault(label, []).append(part)
    return by_label


def partition(parts, label):
    matches = parts.get(label, [])
    if len(matches) != 1:
        raise ValueError(f"expected one {label} partition on the running disk, found {len(matches)}")
    return matches[0]


def device_node(part):
    # The kernel's own name is available in devtmpfs before udev creates
    # /dev/disk symlinks. systemd also provides a .device unit for this name.
    node = Path("/dev") / part.name
    info = node.stat()
    number = f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}"
    if not stat.S_ISBLK(info.st_mode) or (part / "dev").read_text().strip() != number:
        raise ValueError(f"{node} does not identify {part.name}")
    return node


def resolved_fstab(source, root):
    """Keep the slot portable on disk, and feed systemd sources on this boot disk."""
    parts = partitions(root)
    lines = []
    for line in source.splitlines():
        fields = line.split()
        if fields and fields[0].startswith("PARTLABEL="):
            label = fields[0].removeprefix("PARTLABEL=")
            part = partition(parts, label)
            if len(fields) != 6 or (fields[1] == "/") != (part == root):
                raise ValueError(f"fstab {label} disagrees with the mounted root")
            fields[0] = str(device_node(part))
            # noauto on the portable entries prevents a manual mount -a from
            # following a global by-partlabel alias while processing this disk.
            fields[3] = ",".join(o for o in fields[3].split(",") if o != "noauto") or "defaults"
            line = "\t".join(fields)
        lines.append(line)
    return "\n".join(lines) + "\n"
