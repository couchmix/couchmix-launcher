#!/bin/bash
# The image NAME's root filesystem as a tar on stdout, from the builder
# container (image/test-firstboot.sh imports it into Docker). The image is
# decompressed into /work and mounted read-only. With "boot": the boot
# config files (cmdline.txt/config.txt in the rpi family, armbianEnv.txt
# in armbian-rk3588) instead, as test-firstboot.sh's stand-ins for setup.sh.
set -euo pipefail
NAME=${1:?usage: rootfs-tar.sh NAME [boot]}
IMG=/work/$NAME.img
. /repo/image/loop.sh
trap 'detach_all; rm -f "$IMG"' EXIT
xz -dc -T0 "/img/$NAME.img.xz" > "$IMG"
nparts=$(part_count)
# With the card's own FAT partition (armbian-rk3588, image/card-part.sh) the
# root filesystem, /boot in it, is partition 1 of two.
if [ -n "$(card_part)" ]; then nparts=1; fi
if [ "${2:-}" = boot ]; then
  read -r s n < <(part 1)
  loop boot "$s" "$n" -r
  mkdir -p /mnt/boot
  boot_fs=$(blkid -s TYPE -o value "$boot" 2> /dev/null || true)
  if [ "$boot_fs" = ext4 ] || [ "$boot_fs" = ext3 ] || [ "$boot_fs" = ext2 ]; then
    mnt -o ro,noload "$boot" /mnt/boot
  else
    mnt -o ro "$boot" /mnt/boot
  fi
  boot_dir=/mnt/boot
  [ "$nparts" -eq 1 ] && boot_dir=/mnt/boot/boot
  files=()
  for f in cmdline.txt config.txt armbianEnv.txt; do
    [ -e "$boot_dir/$f" ] && files+=("$f")
  done
  tar -C "$boot_dir" -cf - "${files[@]}"
  exit
fi
root_part=2
[ "$nparts" -eq 1 ] && root_part=1
read -r s n < <(part "$root_part")
loop root "$s" "$n" -r
mkdir -p /mnt/root
mnt -o ro,noload "$root" /mnt/root
tar --numeric-owner --xattrs -C /mnt/root -cf - .
