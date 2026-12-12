#!/usr/bin/env python3
"""Inspect a finished A/B spike card and its source as read-only image files."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "devkit"))
from cli_common import Fail
from kit import fat


def require(condition, message):
    if not condition:
        raise ValueError(message)


def command(*args):
    env = {**os.environ, "LC_ALL": "C", "PATH": os.environ["PATH"] + ":/usr/sbin:/sbin"}
    result = subprocess.run(args, capture_output=True, env=env)
    # debugfs can exit successfully even if opening an image or reading a file failed.
    errors = [line for line in result.stderr.decode(errors="replace").splitlines()
              if not (args[0] in ("debugfs", "e2fsck") and line.startswith(args[0] + " "))]
    if result.returncode or errors:
        raise ValueError(f"{args[0]}: {' '.join(errors) or result.stdout.decode(errors='replace')}")
    return result.stdout


def ext(image, part, operation):
    return command("debugfs", "-R", operation, f"{image}?offset={part['start'] * 512}")


def check_filesystem(image, part, kind):
    if kind == "ext4":
        command("e2fsck", "-fn", f"{image}?offset={part['start'] * 512}")
        return
    # fsck.fat cannot bound an offset into a whole-disk file. Isolate this
    # partition in a scratch file and inspect it read-only, including both FATs.
    with tempfile.TemporaryDirectory() as tmp:
        volume = Path(tmp, "volume.fat")
        command("dd", f"if={image}", f"of={volume}", "bs=1M", "iflag=skip_bytes,count_bytes",
                f"skip={part['start'] * 512}", f"count={part['size'] * 512}", "status=none")
        command("fsck.fat", "-n", volume)


def crash_options(args):
    for option in ("panic=10", "oops=panic", "systemd.crash_action=reboot"):
        prefix = option.partition("=")[0] + "="
        require([arg for arg in args if arg.startswith(prefix)] == [option],
                f"expected exactly one {option} boot argument")
    require(not any(arg.startswith("systemd.crash_reboot=") for arg in args),
            "obsolete crash_reboot setting in boot arguments")


def spike_root(image, root, board):
    for executable in ("couchmix-spike-slot", "couchmix-firstboot"):
        result = ext(image, root, f"stat /usr/local/libexec/{executable}").decode()
        require(re.search(r"Type: regular\s+Mode:\s+0755\b", result)
                and re.search(r"User:\s+0\s+Group:\s+0\b", result),
                f"{root['name']}: {executable} missing or incorrect owner/mode")
    for mount in ("/data", "/boot/couchmix-card"):
        require(b"Type: directory" in ext(image, root, f"stat {mount}"),
                f"{root['name']}: missing {mount} mount point")
    resize = "rpi-resize" if board == "pi5" else "armbian-resize-filesystem"
    info = ext(image, root, f"stat /etc/systemd/system/{resize}.service")
    require(b"Type: symlink" in info and b'Fast link dest: "/dev/null"' in info,
            f"{root['name']}: vendor root resize unit is unmasked")


def fat_file(image, part, name):
    return command("mtype", "-i", f"{image}@@{part['start'] * 512}", f"::/{name}")


def pairs(data, separator):
    fields = {}
    for line in data.decode().splitlines():
        if separator in line and not line.startswith("#"):
            key, value = line.split(separator, 1)
            fields[key.strip()] = value.strip()
    return fields


def check_fstab(contents, board, slot):
    entries = [line.partition("#")[0].split() for line in contents.decode().splitlines()]
    expected = {"/": (f"ROOT_{slot}", "ext4"), "/boot/couchmix-card": ("COUCHMIX", "vfat"),
                "/data": ("DATA", "ext4")}
    if board == "pi5":
        expected["/boot/firmware"] = (f"BOOT_{slot}", "vfat")
    for mount, (label, kind) in expected.items():
        rows = [row for row in entries if len(row) >= 4 and row[1] == mount]
        require(len(rows) == 1 and rows[0][0] == f"PARTLABEL={label}" and rows[0][2] == kind,
                f"ROOT_{slot}: expected one {label} {kind} mount at {mount}")
        if mount == "/data":
            require("nofail" not in rows[0][3].split(","), "/data must be a required mount")


def uboot_script(raw):
    # Check the legacy U-Boot header and payload CRCs before inspecting the text.
    require(len(raw) >= 72, "short U-Boot script")
    magic, header_crc, _, size, _, _, data_crc = struct.unpack_from(">7I", raw)
    payload = raw[64:]
    require(magic == 0x27051956 and raw[30:32] == b"\x06\x00" and size == len(payload)
            and zlib.crc32(raw[:4] + bytes(4) + raw[8:64]) == header_crc
            and zlib.crc32(payload) == data_crc, "corrupt or unexpected U-Boot script image")
    script_size, terminator = struct.unpack_from(">II", payload)
    require(terminator == 0 and script_size == len(payload) - 8, "bad U-Boot script length")
    return payload[8:].decode()


def rock_firmware(image):
    with image.open("rb") as disk:
        disk.seek(64 * 512)
        region = disk.read((32768 - 64) * 512)
    require(len(region) == (32768 - 64) * 512, f"truncated U-Boot region in {image}")
    return hashlib.sha256(region).hexdigest()


def check(board, source, image):
    for path, ab in ((source, False), (image, True)):
        require(path.is_file(), f"expected a regular raw image at {path}")
        with path.open("rb") as disk:
            card = fat.locate(disk)
        require((card.board, card.ab_layout) == (board, ab), f"{path}: wrong board or layout")

    command("sfdisk", "--verify", image)
    table = json.loads(command("sfdisk", "--json", image))["partitiontable"]
    parts = {part["name"]: part for part in table["partitions"]}
    roots = [parts["ROOT_A"], parts["ROOT_B"]]
    slot_bytes = roots[0]["size"] * 512
    require(roots[0]["size"] == roots[1]["size"] and slot_bytes in (4 * 1024**3, 5 * 1024**3),
            "unexpected fixed root slot sizes")
    require(len({p["uuid"] for p in parts.values()}) == len(parts), "duplicate GPT partition UUID")
    for name, part in parts.items():
        check_filesystem(image, part, "fat" if name.startswith("BOOT_") or name == "COUCHMIX" else "ext4")
    if board == "rock5c":
        selectors = [p["name"] for p in parts.values() if "LegacyBIOSBootable" in p.get("attrs", "")]
        require(selectors == ["COUCHMIX"], "vendor U-Boot must scan only the shared selector partition")
    data = parts["DATA"]
    end = data["start"] + data["size"]
    require(all(p["start"] < data["start"] for p in parts.values() if p is not data)
            and 0 <= table["lastlba"] + 1 - end < 2048, "DATA must occupy the trailing space")

    src_parts = json.loads(command("sfdisk", "--json", source))["partitiontable"]["partitions"]
    src_root = src_parts[1] if board == "pi5" else next(p for p in src_parts if p.get("name") == "rootfs")
    release = pairs(ext(source, src_root, "cat /etc/couchmix-release"), "=")
    require(release.get("BOARD") == board and release.get("REVISION"), "source release metadata mismatch")
    filesystems = set()
    for part in [*roots, data]:
        stats = pairs(ext(image, part, "stats"), ":")
        require(stats["Filesystem volume name"] == part["name"] and "extent" in stats["Filesystem features"].split()
                and int(stats["Block size"]) * int(stats["Block count"]) == part["size"] * 512,
                f"{part['name']}: expected a full-sized, labelled ext4 filesystem")
        filesystems.add(stats["Filesystem UUID"])
    require(len(filesystems) == 3, "root and DATA filesystem UUIDs must be distinct")

    card = parts["COUCHMIX"]
    if board == "pi5":
        selector = fat_file(image, card, "autoboot.txt").decode().splitlines()
        require(selector == ["[all]", "tryboot_a_b=1", "boot_partition=2", "[tryboot]", "boot_partition=3"],
                "Pi EEPROM selector must default to A and try B")
    else:
        require(card["start"] == 32768 and rock_firmware(source) == rock_firmware(image),
                "reserved raw U-Boot sectors differ from source")
        script = uboot_script(fat_file(image, card, "boot.scr"))
        targets = re.findall(r"^\s*setenv cmx_target ([0-9a-f-]+)$", script, re.M)
        require(targets == [p["uuid"].lower() for p in roots], "boot.scr targets the wrong GPT root GUIDs")
        for name, value in (("default.env", b"CMXA"), ("backup.env", b"CMXA"), ("try.env", b"CMX-")):
            require(fat_file(image, card, name) == value, f"incorrect initial {name}")

    for slot, root in zip(("A", "B"), roots):
        metadata = pairs(ext(image, root, "cat /etc/couchmix-release"), "=")
        require(metadata == {**release, "LAYOUT": "ab-spike", "SLOT": slot},
                f"ROOT_{slot}: release metadata differs from source or expected slot")
        spike_root(image, root, board)
        check_fstab(ext(image, root, "cat /etc/fstab"), board, slot)
        if board == "pi5":
            boot = parts[f"BOOT_{slot}"]
            args = fat_file(image, boot, "cmdline.txt").decode().split()
            crash_options(args)
            require([arg for arg in args if arg.startswith("root=")] == [f"root=PARTLABEL=ROOT_{slot}"]
                    and "resize" not in args and "panic=10" in args, f"BOOT_{slot}: invalid cmdline.txt")
            names = command("mdir", "-b", "-i", f"{image}@@{boot['start'] * 512}", "::/").lower().splitlines()
            require(b"::/config.txt" in names and b"::/kernel_2712.img" in names and
                    b"::/couchmix-boot.txt" not in names, f"BOOT_{slot}: unexpected FAT contents")
            require("kernel_watchdog_timeout=60" in fat_file(image, boot, "config.txt").decode().splitlines(),
                    f"BOOT_{slot}: missing kernel watchdog handoff")
        else:
            env = pairs(ext(image, root, "cat /boot/armbianEnv.txt"), "=")
            crash_options(env.get("extraargs", "").split())
            require(env.get("rootdev") == f"PARTLABEL=ROOT_{slot}", f"ROOT_{slot}: incorrect Armbian rootdev")
            require("couchmix-spike-watchdog" in env.get("user_overlays", "").split() and
                    ext(image, root, "cat /boot/overlay-user/couchmix-spike-watchdog.dtbo").startswith(b"\xd0\x0d\xfe\xed"),
                    f"ROOT_{slot}: missing compiled watchdog overlay")
            vendor = uboot_script(ext(image, root, "cat /boot/boot.scr"))
            require("${extraboardargs}" in vendor and "root=${rootdev}" in vendor,
                    f"ROOT_{slot}: vendor script does not propagate slot arguments")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board", choices=("pi5", "rock5c"))
    parser.add_argument("source", type=Path, help="original .img (decompressed)")
    parser.add_argument("image", type=Path, help="A/B spike .img")
    args = parser.parse_args()
    try:
        check(args.board, args.source.resolve(), args.image.resolve())
    except (Fail, ValueError, OSError, KeyError, StopIteration) as exc:
        parser.exit(1, f"{args.board}: verification failed: {exc}\n")
    print(f"{args.board}: verified A/B disk layout, both root filesystems, DATA, selector and provisioning marker")
