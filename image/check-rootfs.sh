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
python3 "$(dirname "$0")/check-hardware-policy.py" "$work/root"
require_path() {
  debugfs -R "stat $1" "$work/root" 2>/dev/null | grep -F "Type: $2" >/dev/null || { echo "Missing $2 $1" >&2; exit 1; }
}
for f in /usr/local/libexec/couchmix-install-disk /usr/local/bin/godot4 /usr/games/steam /usr/games/gamescope /usr/bin/passt /etc/modules-load.d/couchmix-network.conf /boot/grub/grub.cfg /usr/share/couchmix/games/star-haul/.itch.toml /usr/share/alsa/ucm2/ucm.conf \
         /etc/udev/rules.d/60-couchmix-uinput.rules /etc/udev/rules.d/61-couchmix-pad-touchpad.rules /etc/udev/rules.d/62-couchmix-pad-leds.rules \
         /etc/udev/rules.d/63-couchmix-switch-hidraw.rules /etc/udev/rules.d/71-couchmix-pads.rules /etc/udev/rules.d/72-couchmix-hide-real-pads.rules; do
  require_path "$f" regular
done
for dir in /usr/lib/firmware/{amdgpu,i915,xe,intel/sof,mediatek,rtl_nic,ath10k,brcm} /usr/share/alsa/topology; do
  require_path "$dir" directory
done
# Trixie's ICD JSON is shared between architectures. The loader resolves the
# library filename against the calling program's multiarch search path.
for driver in radeon intel intel_hasvk; do
  manifest=/usr/share/vulkan/icd.d/${driver}_icd.json
  debugfs -R "cat $manifest" "$work/root" 2>/dev/null | python3 -c '
import json, sys
if json.load(sys.stdin)["ICD"]["library_path"] != "libvulkan_" + sys.argv[1] + ".so":
    sys.exit("Unexpected library path in " + sys.argv[2])' "$driver" "$manifest"
  for arch in x86_64 i386; do
    require_path "/usr/lib/${arch}-linux-gnu/libvulkan_${driver}.so" regular
  done
done
debugfs -R 'cat /etc/udev/rules.d/63-couchmix-switch-hidraw.rules' "$work/root" 2>/dev/null > "$work/switch-hidraw.rules"
debugfs -R 'cat /etc/udev/rules.d/72-couchmix-hide-real-pads.rules' "$work/root" 2>/dev/null > "$work/hide-real-pads.rules"
test "$(grep -cvE '^[[:space:]]*(#|$)' "$work/switch-hidraw.rules")" = 1
grep -Fxq 'ACTION!="remove", SUBSYSTEM=="hidraw", SUBSYSTEMS=="hid", KERNELS=="0005:057E:*|0003:057E:*", ENV{COUCHMIX_SWITCH_HIDRAW}="1", OWNER:="root", GROUP:="input", MODE:="0660"' "$work/switch-hidraw.rules"
grep -Fxq 'SUBSYSTEM=="hidraw", ENV{COUCHMIX_SWITCH_HIDRAW}=="1", ENV{ID_SEAT}="seat-couchmix-input", TAG-="uaccess", GOTO="couchmix_pad_end"' "$work/hide-real-pads.rules"
grep -Fxq 'SUBSYSTEM=="hidraw", ENV{ID_SEAT}="seat-couchmix-input", TAG-="uaccess", OWNER:="root", GROUP:="root", MODE:="0600"' "$work/hide-real-pads.rules"
! grep -Eq 'SUBSYSTEM=="hidraw".*GROUP:?="input"' "$work/hide-real-pads.rules"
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
