#!/bin/bash
set -euo pipefail
umask 022
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
repo=$1 out=$2 cache=$3 name=$4 rev=$5
. "$repo/image/boards/x86_64.conf"
exec 9>"$cache/build.lock"
flock 9
work=$(mktemp -d "$cache/build.XXXXXX")
# Only this invocation's staging directories are cleaned. Cached bases can be
# reused to refresh launcher code without installing Debian packages again.
cleanup() {
  if mountpoint -q "$work/root/proc"; then umount "$work/root/proc"; fi
  if mountpoint -q "$work/root/dev"; then umount -l "$work/root/dev"; fi
  rm -rf --one-file-system "$work"
}
trap cleanup EXIT
basekey=$(cat "$repo/image/base.sh" "$repo/console/pi/couchmix.list" "$repo/console/pi/steps/packages.sh" "$repo/launcher/packages.txt" | sha256sum | cut -c1-16)
base="$cache/base-$basekey"
if [[ ! -d $base ]]; then
  "$repo/image/base.sh" "$work/base"
  mv "$work/base" "$base"
fi
root="$work/root"
cp -a --reflink=auto "$base" "$root"
"$repo/console/pi/godot.sh" "$cache" "$root/usr/local/bin/godot4"
cc -O2 -o "$root/opt/couchmix-lsto" "$repo/console/bt/couchmix_lsto.c"
# Keep home clean and ensure the installed isolated input service runs only its
# root-owned copy. Never archive unrelated files from a developer's checkout.
dest="$root/home/couchmix"
mkdir -p "$dest/couchmix-console" "$dest/couchmix-system" "$dest/couchmix-launcher"
for d in bt input library pi runner starter-game supervisor; do
  rsync -a --exclude='__pycache__' --exclude='tests' --exclude='test_*.py' "$repo/console/$d" "$dest/couchmix-console/"
done
rsync -a --exclude='__pycache__' --exclude='tests' --exclude='sim' --exclude='pi' "$repo/system/" "$dest/couchmix-system/"
rsync -a --exclude='__pycache__' --exclude='tests' --exclude='sim' "$repo/launcher/" "$dest/couchmix-launcher/"
for d in "$dest"/couchmix-*; do echo "$rev" > "$d/REVISION"; done
install -Dm755 "$repo/image/customize.sh" "$root/opt/customize.sh"
cp -a "$repo/image/firstboot" "$root/opt/"
mount --rbind /dev "$root/dev"
mount --make-rslave "$root/dev"
mount -t proc proc "$root/proc"
chroot "$root" /opt/customize.sh "$name" "$rev"
chroot "$root" /bin/bash -s < "$repo/image/check-hardware.sh"
chroot "$root" /usr/bin/python3 - / < "$repo/image/check-hardware-policy.py"
umount "$root/proc"
umount -l "$root/dev"
rm -rf "$root/opt/customize.sh" "$root/opt/firstboot" "$root/opt/couchmix-lsto"
# Audit the assembled tree before creating either the disk or its factory backup.
python3 "$repo/image/check-network-modules.py" "$root"
for rule in 60-couchmix-uinput.rules 61-couchmix-pad-touchpad.rules 62-couchmix-pad-leds.rules \
    63-couchmix-switch-hidraw.rules 71-couchmix-pads.rules 72-couchmix-hide-real-pads.rules; do
  [[ -f "$root/etc/udev/rules.d/$rule" ]] || { echo "Missing udev rule in the image: $rule" >&2; exit 1; }
done
unexpected=$(find "$root" \( -iname steamclient.so -o -iname steamwebhelper -o -iname steam.sh \
    -o -iname 'steam-runtime*.tar.*' -o -iname 'bootstrap*.tar.xz' -o -iname ubuntu12_32 \
    -o -iname steam.png -o -iname SteamLogo.svg -o -iname loginusers.vdf -o -iname localconfig.vdf \
    -o -iname packageinfo.vdf -o -iname 'appinfo*.vdf' -o -iname 'appmanifest_*.acf' \) -print -quit)
[[ -z $unexpected ]] || { echo "Unexpected Steam client or account file in the image: $unexpected" >&2; exit 1; }
esp="$work/esp"
for d in BOOT debian; do
  install -d "$esp/EFI/$d"
  install -m644 "$root/usr/lib/shim/shimx64.efi.signed" "$esp/EFI/$d/$(if [[ $d == BOOT ]]; then echo BOOTX64.EFI; else echo shimx64.efi; fi)"
  install -m644 "$root/usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed" "$esp/EFI/$d/grubx64.efi"
  install -m644 "$root/usr/lib/shim/mmx64.efi.signed" "$esp/EFI/$d/mmx64.efi"
done
echo 'couchmix-boot 1' > "$esp/couchmix-boot.txt"
rootid=$(cat /proc/sys/kernel/random/uuid)
espid=$(cat /proc/sys/kernel/random/uuid)
PYTHONPATH="$repo/system" python3 -B - "$root" "$esp" "$rootid" "$espid" <<'PY'
from pathlib import Path
import sys
from couchmix_system.installer import write_boot_config
write_boot_config(Path(sys.argv[1]), Path(sys.argv[2]), *sys.argv[3:])
PY
# The factory snapshot supplies a clean config and home even after Try from USB.
tar -C "$root" --xattrs --acls --numeric-owner -cpf "$root/usr/share/couchmix/factory.tar" etc home/couchmix var/lib/couchmix-devmode
root_bytes=$(du -sb "$root" | cut -f1)
root_mib=$(( (root_bytes + 1048575) / 1048576 * 12 / 10 + 512 ))
echo $(( (root_mib + 515) * 1048576 )) > "$root/usr/share/couchmix/install-bytes"
truncate -s 512M "$work/efi.fs"
mkfs.vfat -F32 -n COUCHMIX "$work/efi.fs"
mcopy -i "$work/efi.fs" -s "$esp/EFI" "$esp/couchmix-boot.txt" ::/
truncate -s "${root_mib}M" "$work/root.fs"
mkfs.ext4 -q -F -m0 -L couchmix -U "$rootid" -d "$root" "$work/root.fs"
img="$work/disk.img"
truncate -s "$((root_mib+515))M" "$img"
printf 'label: gpt\nstart=2048,size=1048576,type=U,uuid=%s\nstart=1050624,size=%s,type=L\n' "$espid" "$((root_mib*2048))" | sfdisk "$img"
dd if="$work/efi.fs" of="$img" bs=1M seek=1 conv=notrunc,sparse status=none
dd if="$work/root.fs" of="$img" bs=1M seek=513 conv=notrunc,sparse status=none
xz -T4 -2 -c "$img" > "$work/$name.img.xz"
mv "$work/$name.img.xz" "$out/"
(cd "$out" && sha256sum "$name.img.xz" > "$name.img.xz.sha256")
printf 'board=x86_64\nrevision=%s\nroot_uuid=%s\nesp_partuuid=%s\nimage_bytes=%s\n' "$rev" "$rootid" "$espid" "$(stat -c %s "$img")" > "$out/$name.info"
printf 'rootfs_bytes=%s\ncompressed_bytes=%s\n' "$root_bytes" "$(stat -c %s "$out/$name.img.xz")" >> "$out/$name.info"
echo "$out/$name.img.xz"
