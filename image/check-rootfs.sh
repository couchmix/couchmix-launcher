#!/bin/bash
# Inspect a compressed disk using ordinary files, without loop devices or mounts.
set -euo pipefail
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
img=$(realpath "${1:?usage: image/check-rootfs.sh IMAGE.img.xz}")
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
xz -dc "$img" > "$work/disk"
read -r espoff rootstart rootsize < <(sfdisk --json "$work/disk" | python3 -c '
import json,sys
d=json.load(sys.stdin)["partitiontable"]
esp,root=d["partitions"]
assert d["label"]=="gpt" and esp["size"]*d["sectorsize"] == 512*1024**2
print(esp["start"]*d["sectorsize"],root["start"],root["size"])')
for p in EFI/BOOT/{BOOTX64.EFI,grubx64.efi,mmx64.efi,grub.cfg} EFI/debian/{shimx64.efi,grubx64.efi,mmx64.efi,grub.cfg} couchmix-boot.txt; do
  mdir -i "$work/disk@@$espoff" "::/$p" >/dev/null
done
dd if="$work/disk" of="$work/root" bs=512K skip=$((rootstart*512)) count=$((rootsize*512)) iflag=skip_bytes,count_bytes status=none
e2fsck -fn "$work/root"
for f in /usr/local/libexec/couchmix-install-disk /usr/local/bin/godot4 /usr/games/steam /usr/games/gamescope /boot/grub/grub.cfg /usr/share/couchmix/games/star-haul/.itch.toml; do
  debugfs -R "stat $f" "$work/root" 2>/dev/null | grep 'Type: regular' >/dev/null || { echo "Missing $f" >&2; exit 1; }
done
