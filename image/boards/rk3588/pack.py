#!/usr/bin/env python3
"""Pack the vendor loaders, shared selector, factory root and empty DATA on a GPT disk."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile


SECTOR = 512
MIB = 1024 * 1024
ROOT_SIZE = 4096 * MIB
BOARDS = {"rock5c": "rock-5c", "opi5b": "orangepi5b"}
STAGES = (("idbloader.img", 64, 16384), ("u-boot.itb", 16384, 32768))
LAYOUT = (("COUCHMIX", 64 * MIB), ("ROOT_A", ROOT_SIZE), ("ROOT_B", ROOT_SIZE), ("DATA", 128 * MIB))


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def write_region(image, source, sector):
    run("dd", f"if={source}", f"of={image}", "bs=1M", "oflag=seek_bytes", f"seek={sector * SECTOR}",
        "conv=notrunc,sparse", "status=none")


def create_gpt(image):
    start = STAGES[-1][2]
    lines = ["label: gpt", "unit: sectors"]
    for label, size in LAYOUT:
        kind = ('EBD0A0A2-B9E5-4433-87C0-68B6B72699C7, attrs="LegacyBIOSBootable"'
                if label == "COUCHMIX" else "L")
        lines.append(f'start={start}, size={size // SECTOR}, name="{label}", type={kind}')
        start += size // SECTOR
    with image.open("wb") as disk:
        disk.truncate((start + 2048) * SECTOR)
    run("sfdisk", "--quiet", image, input="\n".join(lines) + "\n", text=True)
    table = json.loads(subprocess.check_output(["sfdisk", "--json", image]))["partitiontable"]
    return {p["name"]: p for p in table["partitions"]}


def pack(board, root, rootfs, image):
    if rootfs.stat().st_size != ROOT_SIZE:
        raise ValueError("factory ROOT_A must have the fixed 4 GiB slot capacity")
    directory = root / f"usr/lib/linux-u-boot-vendor-{BOARDS[board]}"
    for name, start, end in STAGES:
        if not 0 < (directory / name).stat().st_size <= (end - start) * SECTOR:
            raise ValueError(f"{name} does not fit in reserved sectors {start}..{end - 1}")

    parts = create_gpt(image)
    for name, start, _ in STAGES:
        source = directory / name
        write_region(image, source, start)
        run("cmp", f"--bytes={source.stat().st_size}", f"--ignore-initial=0:{start * SECTOR}", source, image)
    with tempfile.TemporaryDirectory(dir=image.parent) as tmp:
        work = Path(tmp)
        card = work / "selector"
        card.mkdir()
        run("python3", Path(__file__).with_name("slot.py"), "init-card", card,
            parts["ROOT_A"]["uuid"], parts["ROOT_B"]["uuid"])
        (card / "couchmix-boot.txt").write_text(f"couchmix-boot 1\nboard={board}\n")
        fat = work / "card.fat"
        with fat.open("wb") as f:
            f.truncate(parts["COUCHMIX"]["size"] * SECTOR)
        run("mkfs.fat", "-F", "16", "-n", "COUCHMIX", fat)
        run("mcopy", "-i", fat, *sorted(card.iterdir()), "::/")
        run("fsck.fat", "-n", fat)
        write_region(image, fat, parts["COUCHMIX"]["start"])
        write_region(image, rootfs, parts["ROOT_A"]["start"])
        # ROOT_B stays empty until the first verified OTA.
        data = work / "data.ext4"
        with data.open("wb") as f:
            f.truncate(parts["DATA"]["size"] * SECTOR)
        run("mkfs.ext4", "-q", "-F", "-b", "4096", "-T", "default", "-m", "1", "-L", "DATA", data)
        write_region(image, data, parts["DATA"]["start"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board", choices=BOARDS)
    parser.add_argument("root", type=Path)
    parser.add_argument("rootfs", type=Path)
    parser.add_argument("image", type=Path)
    args = parser.parse_args()
    pack(args.board, args.root, args.rootfs, args.image)
