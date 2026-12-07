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
for f in /usr/local/libexec/couchmix-install-disk /usr/local/bin/godot4 /usr/games/steam /usr/games/gamescope /usr/bin/passt /etc/modules-load.d/couchmix-network.conf /boot/grub/grub.cfg /usr/share/couchmix/games/star-haul/.itch.toml; do
  debugfs -R "stat $f" "$work/root" 2>/dev/null | grep 'Type: regular' >/dev/null || { echo "Missing $f" >&2; exit 1; }
done
debugfs -R 'cat /usr/games/steam' "$work/root" 2>/dev/null > "$work/steam"
grep -Fxq '#!/bin/sh' "$work/steam"
grep -Eq '^url="https://repo\.steampowered\.com/' "$work/steam"
for path in /home/couchmix/{.steam,.local/share/Steam,couchmix/steam-consent-v1} /root/.steam \
            /usr/lib/steam /usr/share/pixmaps/steam.png /usr/share/icons/hicolor/256x256/apps/steam.png; do
  if debugfs -R "stat $path" "$work/root" 2>/dev/null | grep 'Inode:' >/dev/null; then
    echo "Unexpected Steam client content or consent in the rootfs: $path" >&2
    exit 1
  fi
done
