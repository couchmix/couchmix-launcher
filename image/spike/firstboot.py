#!/usr/bin/python3 -I
"""First boot of a disposable A/B spike image; only DATA grows to fill the card."""
import json
import os
from pathlib import Path
import subprocess
import sys


def mounted_partition(path):
    dev = path.stat().st_dev
    part = (Path("/sys/dev/block") / f"{os.major(dev)}:{os.minor(dev)}").resolve(strict=True)
    return part.parent, int((part / "partition").read_text())


def grow_table(disk, labels):
    """Limit the sfdisk writes to the existing, last DATA partition and GPT headers."""
    result = subprocess.check_output(["sfdisk", "--json", disk])
    table = json.loads(result)["partitiontable"]
    parts = table["partitions"]
    if (table["label"] != "gpt" or [p["name"] for p in parts] != labels
            or parts != sorted(parts, key=lambda p: p["start"])):
        raise ValueError("unexpected A/B partition layout; refusing to grow DATA")
    args = ["sfdisk", "--no-reread", "--no-tell-kernel", "--quiet"]
    subprocess.run([*args, "--relocate", "gpt-bak-std", disk], check=True)
    subprocess.run([*args, "-N", str(len(parts)), disk], input=b", +\n", check=True)


def main(user):
    release_lines = Path("/etc/couchmix-release").read_text().splitlines()
    if "LAYOUT=live_usb" in release_lines and "BOARD=x86_64" in release_lines:
        # A live stick has no separate DATA partition to expand.
        finish(user)
        return
    if not {"LAYOUT=ab-spike", "LAYOUT=ab"}.intersection(release_lines):
        sys.exit("couchmix-firstboot requires an A/B spike image")
    labels = ["COUCHMIX"]
    if "BOARD=pi5" in release_lines:
        labels += ["BOOT_A", "BOOT_B"]
    elif not {"BOARD=rock5c", "BOARD=x86_64"}.intersection(release_lines):
        sys.exit("unrecognized A/B board")
    labels += ["ROOT_A", "ROOT_B", "DATA"]
    if subprocess.run(["systemd-detect-virt", "--container", "--quiet"]).returncode == 0:
        # The image first-boot harness imports a rootfs tar without disks.
        finish(user)
        return
    disk, root_number = mounted_partition(Path("/"))
    data_disk, data_number = mounted_partition(Path("/data"))
    card_disk, card_number = mounted_partition(Path("/boot/couchmix-card"))
    if (disk != data_disk or disk != card_disk or card_number != 1 or
            data_number != len(labels) or root_number not in (len(labels) - 2, len(labels) - 1)):
        sys.exit("root, DATA and COUCHMIX must be the expected partitions of the same disk")

    # The PC installer partitions the destination disk at its real capacity.
    # Re-reading that live partition table can tear down DATA's bind mounts.
    if "BOARD=x86_64" not in release_lines and not Path("/data/.couchmix-grown").exists():
        device = Path("/dev") / disk.name
        grow_table(device, labels)
        subprocess.run(["partx", "--update", "--nr", str(data_number), device], check=True)
        major = os.major(Path("/data").stat().st_dev)
        minor = os.minor(Path("/data").stat().st_dev)
        subprocess.run(["resize2fs", f"/dev/block/{major}:{minor}"], check=True)
        Path("/data/.couchmix-grown").touch()
    finish(user)


def finish(user):
    subprocess.run(["ssh-keygen", "-A"], check=True)
    subprocess.run(["loginctl", "enable-linger", user], check=True)
    subprocess.run(["systemctl", "disable", "couchmix-firstboot.service"], check=True)
    Path("/var/log/couchmix-firstboot.log").write_text("Persistent DATA ready; first boot complete.\n")


if __name__ == "__main__":
    main(sys.argv[1])
