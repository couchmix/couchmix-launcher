#!/bin/bash
# card-part.sh IMG MIB: the card's own FAT partition, COUCHMIX, for a board
# whose base image has none a computer can read. Armbian's ROCK 5C image is
# one ext4 partition with /boot a directory in it: macOS and Windows don't
# read ext4, and on Linux /boot is root's. image/inside.sh runs this on the
# image file before anything is mounted, for a board profile with CARD_MIB.
#
# The root partition moves MIB further into the image, data and all
# (sfdisk --move-data), keeping its number, partition GUID, type, name and
# attributes: still partition 1, so U-Boot still finds boot.scr on it, and
# still the last, so the first boot still grows it to the card's end
# (image/firstboot). The gap it leaves, past U-Boot's raw sectors, becomes
# partition 2: Microsoft basic data, so a computer mounts it, FAT16, named
# and labelled COUCHMIX. The console mounts it at the board's CARD_MNT
# (image/customize.sh), where developer mode's helper looks for the card's
# files (system/couchmix_system/devhelper.py).
#
# Only the image file: sfdisk, sgdisk and mkfs.fat, no loop devices.
set -euo pipefail
IMG=${1:?usage: card-part.sh IMG MIB}
MIB=${2:?usage: card-part.sh IMG MIB}
. "$(dirname "$0")/loop.sh"   # part, part_count, part_label

if [ "$(part_label)" != gpt ] || [ "$(part_count)" -ne 1 ]; then
  echo "card-part.sh: $IMG isn't a GPT image of one partition (the root filesystem, /boot in it): $(part_label), $(part_count) partitions" >&2
  exit 1
fi
read -r start size < <(part 1)
gap=$((MIB * 2048))
truncate -s +"${MIB}M" "$IMG"
sgdisk -e "$IMG" > /dev/null
move_tmp=$(mktemp -d)
trap 'rm -rf "$move_tmp"' EXIT
echo "+$gap," | sfdisk -q --no-reread --no-tell-kernel --move-data="$move_tmp/move" -N 1 "$IMG"
# Zero the vacated sectors before formatting: sfdisk --move-data leaves the
# old rootfs blocks behind, and mkfs.fat only overwrites its headers.
dd if=/dev/zero of="$IMG" bs=512 seek="$start" count="$gap" conv=notrunc status=none
sgdisk -n "2:$start:$((start + gap - 1))" -t 2:0700 -c 2:COUCHMIX "$IMG" > /dev/null
# mkfs.fat takes the image's size for the filesystem's and says so; the
# block count (KiB) is the partition's.
out=$(mkfs.fat -F 16 -n COUCHMIX --offset "$start" "$IMG" $((gap / 2)) 2>&1) \
  || { printf '%s\n' "$out" >&2; exit 1; }
printf '%s\n' "$out" | grep -v '^Warning: block count mismatch' || true
sgdisk -v "$IMG"
echo "card-part.sh: COUCHMIX (p2) at sectors $start+$gap, the root filesystem (p1) moved to $((start + gap))+$size"
