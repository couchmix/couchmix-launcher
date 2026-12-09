#!/usr/bin/python3 -I
"""Build and operate the Raspberry Pi 5 EEPROM A/B tryboot selector."""

import argparse
import json
import os
import signal
import struct
import subprocess
import sys
import tempfile
from pathlib import Path


CARD = Path("/boot/couchmix-card")
FIRMWARE = Path("/boot/firmware")
BOOTLOADER = Path("/proc/device-tree/chosen/bootloader")
CMDLINE = Path("/proc/cmdline")
BLOCK = Path("/sys/class/block")
BOOT_PARTITIONS = {"A": 2, "B": 3}
KERNEL_WATCHDOG = "[all]\nkernel_watchdog_timeout=60\n"


def selector(slot):
    default = BOOT_PARTITIONS[slot]
    trial = BOOT_PARTITIONS["B" if slot == "A" else "A"]
    return f"[all]\ntryboot_a_b=1\nboot_partition={default}\n[tryboot]\nboot_partition={trial}\n"


def configure_boot(boot, slot):
    """Point a copy of the stock single-root Pi boot files at its own root."""
    cmdline = boot / "cmdline.txt"
    lines = cmdline.read_text().strip().splitlines()
    if len(lines) != 1:
        raise ValueError(f"expected one kernel command line in {cmdline}")
    words = lines[0].split()
    if sum(word.startswith("root=") for word in words) != 1:
        raise ValueError(f"expected one root= argument in {cmdline}")
    remove = {"resize", "init=/usr/lib/raspi-config/init_resize.sh",
              "init=/usr/lib/raspberrypi-sys-mods/firstboot"}
    args = [f"root=PARTLABEL=ROOT_{slot}" if word.startswith("root=") else word
            for word in words if word not in remove and not word.startswith(("panic=", "oops=", "systemd.crash_action=", "systemd.crash_reboot="))]
    args.extend(["panic=10", "oops=panic", "systemd.crash_action=reboot"])
    config = boot / "config.txt"
    contents = config.read_text()
    if not contents.endswith(KERNEL_WATCHDOG):
        config.write_text(contents.rstrip() + "\n\n" + KERNEL_WATCHDOG)
    cmdline.write_text(" ".join(args) + "\n")
    (boot / "couchmix-boot.txt").unlink(missing_ok=True)


def durable_selector(card, slot):
    """Flush the replacement file and its FAT directory before reporting success."""
    fd, tmp_name = tempfile.mkstemp(dir=card, prefix="autoboot-")
    replacement = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as tmp:
            tmp.write(selector(slot).encode("ascii"))
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(replacement, card / "autoboot.txt")
        directory = os.open(card, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        replacement.unlink(missing_ok=True)


def read_default(card):
    contents = (card / "autoboot.txt").read_text()
    for slot in BOOT_PARTITIONS:
        if contents == selector(slot):
            return slot
    raise ValueError("unrecognized or damaged autoboot.txt")


def mounted_partition(mountpoint, label, number):
    """Use the actual filesystem device, including when several cards share labels."""
    dev = mountpoint.stat().st_dev
    block = (Path("/sys/dev/block") / f"{os.major(dev)}:{os.minor(dev)}").resolve(strict=True)
    fields = (block / "uevent").read_text().splitlines()
    if f"PARTNAME={label}" not in fields or (block / "partition").read_text().strip() != str(number):
        raise ValueError(f"{mountpoint} is not GPT partition {number} ({label})")
    return block.parent


def boot_status():
    partition, = struct.unpack(">I", (BOOTLOADER / "partition").read_bytes())
    tryboot, = struct.unpack(">I", (BOOTLOADER / "tryboot").read_bytes())
    running = next((slot for slot, number in BOOT_PARTITIONS.items() if number == partition), None)
    if running is None or tryboot not in (0, 1):
        raise ValueError(f"unexpected EEPROM boot state (partition {partition}, tryboot {tryboot})")
    disk = mounted_partition(CARD, "COUCHMIX", 1)
    boot_disk = mounted_partition(FIRMWARE, f"BOOT_{running}", partition)
    root_disk = mounted_partition(Path("/"), f"ROOT_{running}", partition + 2)
    if not disk == boot_disk == root_disk:
        raise ValueError("the shared selector, boot files, and running root must be on one disk")
    # Factory and signed OTA cmdlines are portable between cards. The
    # EEPROM reports a partition number, so a second card with identical
    # GPT labels makes that number insufficient to identify the boot medium.
    label = f"ROOT_{running}"
    roots = [arg for arg in CMDLINE.read_text().split() if arg.startswith("root=")]
    if roots != ["root=PARTLABEL=" + label]:
        raise ValueError("kernel root argument disagrees with the firmware boot slot")
    candidates = [part for part in BLOCK.iterdir() if (part / "partition").is_file()
                  and f"PARTNAME={label}" in (part / "uevent").read_text().splitlines()]
    if len(candidates) != 1 or candidates[0].resolve().parent != disk:
        raise ValueError(f"cannot identify the Pi boot medium uniquely; remove other media carrying {label}")
    default = read_default(CARD)
    trial = running != default
    if trial and not tryboot:
        raise ValueError("the firmware booted a non-default partition without tryboot")
    return {"running": running, "default": default, "trial": trial, "firmware_tryboot": bool(tryboot)}


def run(action):
    state = boot_status()
    if action == "status":
        print(json.dumps(state))
    elif action == "trial":
        if state["trial"]:
            raise ValueError("already running an unconfirmed trial")
        # Partition zero makes the EEPROM consult autoboot.txt on the shared FAT.
        try:
            subprocess.run(["/usr/bin/systemctl", "--no-block", "--reboot-argument=0 tryboot", "reboot"], check=True)
        except subprocess.CalledProcessError as error:
            # PID 1 can terminate the caller after accepting the reboot job.
            if error.returncode != -signal.SIGTERM:
                raise
    elif action == "confirm":
        if not state["trial"]:
            raise ValueError("only a running, unconfirmed trial can be confirmed")
        durable_selector(CARD, state["running"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    init = commands.add_parser("init-card", help="initialize the shared FAT directory while assembling an image")
    init.add_argument("card", type=Path)
    boot = commands.add_parser("configure-boot", help="prepare one slot's extracted boot directory")
    boot.add_argument("boot", type=Path)
    boot.add_argument("slot", choices=BOOT_PARTITIONS)
    commands.add_parser("status", help="read the bootloader, mounted filesystems, and shared selector")
    commands.add_parser("trial", help="reboot into the other slot once")
    commands.add_parser("confirm", help="make this running trial slot the default")
    args = parser.parse_args()
    try:
        if args.action == "init-card":
            with (args.card / "autoboot.txt").open("x") as out:
                out.write(selector("A"))
        elif args.action == "configure-boot":
            configure_boot(args.boot, args.slot)
        else:
            run(args.action)
    except (OSError, ValueError, struct.error, subprocess.CalledProcessError) as e:
        parser.exit(1, f"{parser.prog}: {e}\n")


if __name__ == "__main__":
    main()
