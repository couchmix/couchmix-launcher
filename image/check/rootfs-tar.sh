#!/bin/bash
# The image NAME's root filesystem as a tar on stdout, from the builder
# container (image/test-firstboot.sh imports it into Docker). The image is
# decompressed into /work and mounted read-only. With "boot": the boot
# config files (cmdline.txt in the rpi family, armbianEnv.txt
# in armbian-rk3588) instead, as test-firstboot.sh's stand-ins for setup.sh.
set -euo pipefail
NAME=${1:?usage: rootfs-tar.sh NAME [boot]}
IMG=/work/$NAME.img
. /repo/image/loop.sh
if [ "${2:-}" = slot-b ]; then
  IMG=/img/$NAME.slots/rootfs-b.img
  trap detach_all EXIT
  loop root 0 "$(( $(stat -c %s "$IMG") / 512 ))" -r
  mkdir -p /mnt/root
  mnt -o ro,noload "$root" /mnt/root
  tar --numeric-owner --xattrs -C /mnt/root -cf - .
  exit
fi
trap 'detach_all; rm -f "$IMG"' EXIT
xz -dc -T0 "/img/$NAME.img.xz" > "$IMG"
if [ -n "$(named_part COUCHMIX_USB)" ]; then
  test "$(named_part COUCHMIX_USB):$(named_part COUCHMIX_LIVE):$(part_count)" = 1:2:2
  mount_live_image
  if [ "${2:-}" = boot ]; then
    tar -C /mnt/root/boot -cf - couchmix-slot.cfg
  else
    tar --numeric-owner --xattrs -C /mnt/root -cf - .
  fi
  exit
fi
root_part=2
# On ROCK 5C, /boot is inside the root filesystem on partition 1.
if [ -n "$(card_part)" ]; then root_part=1; fi
ab_root=$(named_part ROOT_A)
if [ -n "$ab_root" ]; then root_part=$ab_root; fi
if [ "${2:-}" = boot ]; then
  boot_part=$(named_part BOOT_A)
  # ROCK keeps /boot in the selected root.
  boot_in_root=0
  if [ -z "$boot_part" ] && [ -n "$(card_part)" ]; then boot_part=$root_part; boot_in_root=1; fi
  read -r s n < <(part "${boot_part:-1}")
  loop boot "$s" "$n" -r
  mkdir -p /mnt/boot
  if [ "$boot_in_root" -eq 1 ]; then
    mnt -o ro,noload "$boot" /mnt/boot
    boot_dir=/mnt/boot/boot
  else
    mnt -t vfat -o ro "$boot" /mnt/boot
    boot_dir=/mnt/boot
  fi
  files=()
  for f in cmdline.txt armbianEnv.txt; do
    [ -e "$boot_dir/$f" ] && files+=("$f")
  done
  tar -C "$boot_dir" -cf - "${files[@]}"
  exit
fi
read -r s n < <(part "$root_part")
loop root "$s" "$n" -r
mkdir -p /mnt/root
mnt -o ro,noload "$root" /mnt/root
tar --numeric-owner --xattrs -C /mnt/root -cf - .
