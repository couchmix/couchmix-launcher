#!/bin/bash
# image/check-rootfs.sh's half in the builder container: the image NAME in
# /img, decompressed into /work, its partitions mounted read-only, and
# check_rootfs.py run over them.
set -euo pipefail
NAME=${1:?usage: inside-check.sh NAME}
IMG=/work/$NAME.img
. /repo/image/loop.sh
trap 'detach_all; rm -f "$IMG"' EXIT

(cd /img && sha256sum -c "$NAME.img.xz.sha256")
xz -dc -T0 "/img/$NAME.img.xz" > "$IMG"
sfdisk -d "$IMG"
if [ "$(part_label)" = gpt ]; then
  sgdisk -v "$IMG"
fi
cpart=$(card_part)
card_dir=
card_partuuid=
if [ -n "$(named_part COUCHMIX_USB)" ]; then
  test "$(named_part COUCHMIX_USB):$(named_part COUCHMIX_LIVE):$(part_count)" = 1:2:2
  mount_live_image
  for label in ROOT_A ROOT_B COUCHMIX DATA; do test -z "$(named_part "$label")"; done
  test -x /mnt/live/usr/local/libexec/couchmix-install-disk
  cmp /mnt/live/etc/couchmix/device.json /mnt/root/etc/couchmix/device.json
  grep -Eq '^PARTLABEL=COUCHMIX_USB[[:space:]]+/boot/couchmix-card[[:space:]]+vfat' /mnt/live/etc/fstab
  # Debian initramfs matches the kernel's root=PARTUUID case-sensitively.
  uuid=$(sfdisk --part-uuid "$IMG" 2)
  cfg=/mnt/card/EFI/BOOT/grub.cfg
  grep -Fq " root=PARTUUID=${uuid,,} " "$cfg"
  grep -Fxq "search --no-floppy --fs-uuid --set=root $(blkid -s UUID -o value "$live_root")" "$cfg"
  cmp "$cfg" /mnt/card/EFI/debian/grub.cfg
  cmp /mnt/card/EFI/BOOT/BOOTX64.EFI /mnt/root/usr/lib/shim/shimx64.efi.signed
  cmp /mnt/card/EFI/debian/shimx64.efi /mnt/card/EFI/BOOT/BOOTX64.EFI
  for path in /mnt/card/EFI/{BOOT,debian}; do
    cmp "$path/grubx64.efi" /mnt/root/usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed
    cmp "$path/mmx64.efi" /mnt/root/usr/lib/shim/mmx64.efi.signed
  done
  card_dir=/mnt/card
  boot_dir=/mnt/root/boot
elif [ -n "$cpart" ]; then
  # armbian-rk3588: the root filesystem (/boot in it) is partition 1, and
  # the card's own FAT partition, COUCHMIX, is beside it (image/card-part.sh).
  root_part=$(named_part ROOT_A)
  read -r s n < <(part "${root_part:-1}")
  loop root "$s" "$n" -r
  read -r s n < <(part "$cpart")
  loop card "$s" "$n" -r
  card_partuuid=$(sfdisk --part-uuid "$IMG" "$cpart")
  mkdir -p /mnt/root /mnt/card
  mnt -o ro,noload "$root" /mnt/root
  mnt -o ro "$card" /mnt/card
  boot_dir=/mnt/root/boot
  boot_part=$(named_part BOOT_A)
  if [ -n "$boot_part" ]; then
    read -r s n < <(part "$boot_part")
    loop boot "$s" "$n" -r
    mkdir -p /mnt/boot
    mnt -t vfat -o ro "$boot" /mnt/boot
    boot_dir=/mnt/boot
  fi
  card_dir=/mnt/card
  df -h /mnt/root /mnt/card
else
  read -r s n < <(part 2)
  loop root "$s" "$n" -r
  read -r s n < <(part 1)
  loop boot "$s" "$n" -r
  mkdir -p /mnt/root /mnt/boot
  mnt -o ro,noload "$root" /mnt/root
  mnt -t vfat -o ro "$boot" /mnt/boot
  boot_dir=/mnt/boot
  df -h /mnt/root /mnt/boot
fi
# For running the image's ldd and python3 in a chroot; nothing in it is
# written (the mounts go over its directories).
mnt -t proc proc /mnt/root/proc
mnt --bind /dev /mnt/root/dev

args=(--root /mnt/root --boot "$boot_dir" --repo /repo)
[ -z "$card_dir" ] || args+=(--card "$card_dir")
[ -z "$card_partuuid" ] || args+=(--card-partuuid "$card_partuuid")
[ -d "/img/$NAME.records" ] && args+=(--records "/img/$NAME.records")
[ -s "/img/$NAME.git-files.txt" ] && args+=(--git-files "/img/$NAME.git-files.txt")
echo
python3 /repo/image/check/check_rootfs.py "${args[@]}"
