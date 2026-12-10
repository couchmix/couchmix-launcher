#!/usr/bin/env python3
"""Build a disposable two-slot hardware test card from a trusted Couchmix image.

All filesystem tools operate on regular files owned by the invoking user. The
result is published at a new path only after both slots and the GPT are checked.
"""
import argparse
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
MIB = 1024 * 1024
SECTOR = 512
BASIC_DATA = "EBD0A0A2-B9E5-4433-87C0-68B6B72699C7"


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def read_table(image):
    result = run("sfdisk", "--json", image, stdout=subprocess.PIPE)
    return json.loads(result.stdout)["partitiontable"]


def source_parts(table, board, nbytes):
    parts = table["partitions"]
    if len(parts) != 2 or table.get("sectorsize") != SECTOR:
        raise ValueError("expected a two-partition, 512-byte-sector Couchmix release image")
    if board == "pi5" and table["label"] == "dos":
        boot, root = parts
    elif board == "rock5c" and table["label"] == "gpt" and parts[1].get("name") == "COUCHMIX":
        root, boot = parts
    else:
        raise ValueError(f"partition table does not match a single-root {board} image")
    if (boot["start"] < (32768 if board == "rock5c" else 2048) or
            boot["size"] <= 0 or boot["start"] + boot["size"] > root["start"] or
            root["size"] <= 0 or (root["start"] + root["size"]) * SECTOR > nbytes):
        raise ValueError("source partitions overlap reserved space or exceed the file")
    return boot, root


def region(src, dst, offset, size, dest_offset=0):
    # sparse is safe here: each destination range is initially empty and
    # written exactly once. Use byte offsets (GPT addresses 512-byte sectors).
    run("dd", f"if={src}", f"of={dst}", "bs=1M", "iflag=skip_bytes,count_bytes",
        f"skip={offset}", f"count={size}", "oflag=seek_bytes", f"seek={dest_offset}",
        "conv=notrunc,sparse", "status=none")


def sized_file(path, size):
    with path.open("xb") as stream:
        stream.truncate(size)


def slot_mib(used_bytes, production):
    if production:
        # Installed cards have fixed geometry; a new requirement is a new layout.
        return 4096
    return 5120 if used_bytes * 10 > 28 * 1024 * MIB else 4096


def gpt(image, board, root_mib):
    layout = [("COUCHMIX", 32 if board == "pi5" else 64, BASIC_DATA)]
    if board == "pi5":
        layout += [(name, 256, BASIC_DATA) for name in ("BOOT_A", "BOOT_B")]
    layout += [("ROOT_A", root_mib, "linux"), ("ROOT_B", root_mib, "linux"), ("DATA", 128, "linux")]
    start = 2048 if board == "pi5" else 32768
    lines = ["label: gpt", "unit: sectors", ""]
    for name, mib, kind in layout:
        size = mib * MIB // SECTOR
        attrs = ', attrs="LegacyBIOSBootable"' if board == "rock5c" and name == "COUCHMIX" else ""
        lines.append(f'start={start}, size={size}, type={kind}, name="{name}"{attrs}')
        start += size
    sized_file(image, (start + 2048) * SECTOR)
    run("sfdisk", "--quiet", image, input="\n".join(lines) + "\n", text=True)
    return {p["name"]: p for p in read_table(image)["partitions"]}


def debug(root, command, cwd, *, missing_ok=False):
    # debugfs often exits 0 after a failed command. Skip only its banner and
    # treat any other diagnostic as fatal, including short writes.
    result = run("debugfs", "-w", "-R", command, root, cwd=cwd,
                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    diagnostics = result.stderr.decode().splitlines()
    errors = [line for line in diagnostics if not line.startswith("debugfs ")]
    if missing_ok and len(errors) == 1 and "File not found by ext2_lookup" in errors[0]:
        return None
    if errors:
        raise ValueError(f"debugfs {command}: {' '.join(errors)}")
    return result.stdout


def install(root, dest, source, work, mode):
    if debug(root, f"stat {dest}", work, missing_ok=True) is not None:
        debug(root, f"rm {dest}", work)
    shutil.copyfile(source, work / "payload")
    debug(root, f"write payload {dest}", work)
    debug(root, f"set_inode_field {dest} mode 0{mode:o}", work)
    # debugfs write inherits the invoking user's UID/GID on some versions.
    for field in ("uid", "gid"):
        debug(root, f"set_inode_field {dest} {field} 0", work)


def fstab(original, board, slot):
    # Preserve board-specific mount options, swap, proc and tmpfs. Require
    # exactly one root and (on the Pi) one firmware mount in the source.
    lines = []
    root_count = boot_count = 0
    for line in original.splitlines():
        fields = line.split()
        if not line.lstrip().startswith("#") and len(fields) >= 4:
            if fields[1] == "/":
                root_count += 1
                fields[0] = f"PARTLABEL=ROOT_{slot}"
                line = "\t".join(fields)
            elif fields[1] == "/boot/firmware" and board == "pi5":
                boot_count += 1
                fields[0] = f"PARTLABEL=BOOT_{slot}"
                line = "\t".join(fields)
            elif fields[1] in ("/boot/couchmix-card", "/data"):
                continue
        lines.append(line)
    if root_count != 1 or (board == "pi5" and boot_count != 1):
        raise ValueError("unexpected source fstab")
    lines.extend(["PARTLABEL=COUCHMIX /boot/couchmix-card vfat defaults,noatime,umask=0077 0 2",
                  "PARTLABEL=DATA /data ext4 defaults,noatime,x-systemd.requires=couchmix-grow-data.service 0 0"])
    return "\n".join(lines) + "\n"


def fat(work, label, size, bits, files):
    image = work / f"{label}.fat"
    sized_file(image, size)
    run("mkfs.fat", "-F", str(bits), "-n", label, image, stdout=subprocess.DEVNULL)
    run("mcopy", "-s", "-i", image, *sorted(files.iterdir()), "::/")
    run("fsck.fat", "-n", image, stdout=subprocess.DEVNULL)
    return image


def ext4_check(image):
    run("e2fsck", "-fn", image, stdout=subprocess.DEVNULL)


def ext4_bytes(image, used_only=False):
    stats = run("dumpe2fs", "-h", image, stdout=subprocess.PIPE, text=True).stdout
    header = dict(line.split(":", 1) for line in stats.splitlines() if ":" in line)
    blocks = int(header["Block count"])
    if used_only:
        blocks -= int(header["Free blocks"])
    return blocks * int(header["Block size"])


def size_root(root, slot_size):
    if root.stat().st_size > slot_size:
        # resize2fs sizes the filesystem. The backing file may still have
        # padding after the last block, as it does on a larger partition.
        if ext4_bytes(root) > slot_size:
            run("resize2fs", "-M", root, stdout=subprocess.DEVNULL)
            if ext4_bytes(root) > slot_size:
                raise ValueError("source root filesystem does not fit the slot")
    with root.open("rb+") as dest:
        dest.truncate(slot_size)


def root_slot(board, slot, work, root, slot_size, version=None):
    label = f"ROOT_{slot}"
    size_root(root, slot_size)
    run("tune2fs", "-U", "random", "-L", label, root, stdout=subprocess.DEVNULL)
    run("resize2fs", root, stdout=subprocess.DEVNULL)

    for directory in ("/data", "/boot/couchmix-card"):
        if debug(root, f"stat {directory}", work, missing_ok=True) is None:
            debug(root, f"mkdir {directory}", work)
    raw_fstab = debug(root, "cat /etc/fstab", work).decode()
    config = work / "config"
    config.write_text(fstab(raw_fstab, board, slot))
    install(root, "/etc/fstab", config, work, 0o100644)
    release = debug(root, "cat /etc/couchmix-release", work)
    layout = f"LAYOUT=ab\nVERSION={version}" if version else "LAYOUT=ab-spike"
    config.write_bytes(release.rstrip() + f"\n{layout}\nSLOT={slot}\n".encode())
    install(root, "/etc/couchmix-release", config, work, 0o100644)
    if not version:
        install(root, "/usr/local/libexec/couchmix-spike-slot", HERE / board / "slot.py", work, 0o100755)
    if debug(root, "stat /usr/local/lib/couchmix-platform", work, missing_ok=True) is None:
        debug(root, "mkdir /usr/local/lib/couchmix-platform", work)
    install(root, "/usr/local/lib/couchmix-platform/bootdisk.py",
            HERE.parents[1] / "system/couchmix_system/bootdisk.py", work, 0o100644)
    install(root, "/usr/local/libexec/couchmix-firstboot", HERE / "firstboot.py", work, 0o100755)
    install(root, "/etc/systemd/system/couchmix-grow-data.service",
            HERE.parent / "ab/couchmix-grow-data.service", work, 0o100644)
    # Keep EEPROM firmware constant while testing bootloader fallback.
    masks = ["armbian-resize-filesystem.service"]
    if board == "pi5":
        masks = ["rpi-resize.service", "rpi-eeprom-update.service"]
        if version:
            masks.append("regenerate_ssh_host_keys.service")
    for unit in masks:
        path = f"/etc/systemd/system/{unit}"
        if debug(root, f"stat {path}", work, missing_ok=True) is not None:
            debug(root, f"rm {path}", work)
        debug(root, f"symlink {path} /dev/null", work)

    if board == "rock5c":
        boot = work / "rock-boot"
        boot.mkdir(exist_ok=True)
        config = boot / "armbianEnv.txt"
        config.write_bytes(debug(root, "cat /boot/armbianEnv.txt", work))
        run(sys.executable, HERE / board / "slot.py", "configure-boot", boot, slot)
        install(root, "/boot/armbianEnv.txt", config, work, 0o100644)
        overlay_dir = "/boot/overlay-user"
        if debug(root, f"stat {overlay_dir}", work, missing_ok=True) is None:
            debug(root, f"mkdir {overlay_dir}", work)
        overlay = "couchmix-spike-watchdog.dtbo"
        install(root, f"{overlay_dir}/{overlay}", boot / "overlay-user" / overlay, work, 0o100644)
    ext4_check(root)


def build(board, source, output, work, version=None, slots=None):
    if source.suffix == ".xz":
        unpacked = work / "source.img"
        with unpacked.open("xb") as dest:
            run("xz", "-dc", "-T2", "--", source, stdout=dest)
        source = unpacked
    table = read_table(source)
    card, root = source_parts(table, board, source.stat().st_size)
    base = work / "source-root.img"
    sized_file(base, root["size"] * SECTOR)
    region(source, base, root["start"] * SECTOR, root["size"] * SECTOR)
    # Resize2fs requires a recorded (writable) check on some ext4 sources.
    # Only the scratch copy is changed; -p repairs safe issues without prompts.
    rc = subprocess.run(["e2fsck", "-fp", base], stdout=subprocess.DEVNULL).returncode
    if rc not in (0, 1):
        raise ValueError(f"source root needs offline repair (e2fsck exit {rc})")
    release = debug(base, "cat /etc/couchmix-release", work).decode().splitlines()
    if f"BOARD={board}" not in release or any(line.startswith("LAYOUT=") for line in release):
        raise ValueError(f"expected a single-root Couchmix {board} release")

    used = ext4_bytes(base, used_only=True)
    root_mib = slot_mib(used, version is not None)
    print(f"{board}: root uses {used} bytes. Each root slot is {root_mib} MiB.", flush=True)

    result = work / "ab.img"
    parts = gpt(result, board, root_mib)
    if board == "rock5c":
        region(source, result, 64 * SECTOR, (32768 - 64) * SECTOR, 64 * SECTOR)

    card_dir = work / "card"
    card_dir.mkdir()
    fat_source = f"{source}@@{card['start'] * SECTOR}"
    run("mcopy", "-i", fat_source, "::/couchmix-boot.txt", card_dir)
    if (card_dir / "couchmix-boot.txt").read_bytes().splitlines()[:1] != [b"couchmix-boot 1"]:
        raise ValueError("input is missing the Couchmix prepare-card marker")
    guids = [parts[name]["uuid"] for name in ("ROOT_A", "ROOT_B")] if board == "rock5c" else []
    run(sys.executable, HERE / board / "slot.py", "init-card", card_dir, *guids)
    if board == "pi5":
        boot_dir = work / "pi-boot"
        boot_dir.mkdir()
        run("mcopy", "-s", "-i", fat_source, "::*", boot_dir)

    def put(name, contents):
        part = parts[name]
        size = part["size"] * SECTOR
        if contents.stat().st_size != size:
            raise ValueError(f"{name} image is not {size} bytes")
        region(contents, result, 0, size, part["start"] * SECTOR)

    put("COUCHMIX", fat(work, "COUCHMIX", parts["COUCHMIX"]["size"] * SECTOR, 16, card_dir))
    if version:
        slots.mkdir()
    for slot in ("A", "B"):
        suffix = "" if slot == "A" else "-b"
        if board == "pi5":
            # Always derive each slot's config from the unmodified source.
            run("mcopy", "-o", "-i", fat_source, "::/cmdline.txt", boot_dir)
            run(sys.executable, HERE / board / "slot.py", "configure-boot", boot_dir, slot)
            firmware = fat(work, f"BOOT_{slot}", 256 * MIB, 32, boot_dir)
            if slot == "A" or not version:
                put(f"BOOT_{slot}", firmware)
            if version:
                shutil.move(firmware, slots / f"boot{suffix}.img")
        image = work / "slot.img"
        run("cp", "--reflink=auto", "--sparse=always", base, image)
        root_slot(board, slot, work, image, root_mib * MIB, version)
        if slot == "A" or not version:
            put(f"ROOT_{slot}", image)
        if version:
            shutil.move(image, slots / f"rootfs{suffix}.img")
        else:
            image.unlink()
    data = work / "data.img"
    sized_file(data, parts["DATA"]["size"] * SECTOR)
    run("mkfs.ext4", "-q", "-b", "4096", "-T", "default", "-m", "1", "-L", "DATA", data)
    put("DATA", data)
    run("sfdisk", "--verify", result)
    # link, unlike rename/replace, fails if another build has won the race.
    os.link(result, output)
    print(output, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board", choices=("pi5", "rock5c"))
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--production-version", help="emit an A/B factory image, with B initially empty")
    parser.add_argument("--slots", type=Path, help="new directory for per-slot OTA payloads")
    args = parser.parse_args()
    if bool(args.production_version) != bool(args.slots):
        parser.error("--production-version and --slots are required together")
    if args.production_version and not re.fullmatch(
            r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:-(?:beta|rc|dev)\.(?:0|[1-9][0-9]*))?",
            args.production_version):
        parser.error("invalid production version")
    if args.slots and os.path.lexists(args.slots):
        parser.error("slot payload directory must be new")
    if not args.source.is_file():
        parser.error("input must be a regular .img or .img.xz file")
    if os.path.lexists(args.output):
        parser.error("output must be a new file path")
    os.environ["PATH"] += os.pathsep + "/usr/sbin" + os.pathsep + "/sbin"
    os.environ["LC_ALL"] = "C"
    with tempfile.TemporaryDirectory(dir=args.output.absolute().parent, prefix=".ab-spike-") as tmp:
        staging = Path(tmp, "payloads") if args.slots else None
        build(args.board, args.source.resolve(), args.output.absolute(), Path(tmp),
              args.production_version, staging)
        if staging:
            shutil.move(staging, args.slots)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
