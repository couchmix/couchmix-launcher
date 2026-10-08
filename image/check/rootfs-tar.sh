#!/bin/bash
# The image NAME's root filesystem as a tar on stdout, from the builder
# container (image/test-firstboot.sh imports it into Docker). The image is
# decompressed into /work and mounted read-only. With "boot": the boot
# partition's cmdline.txt and config.txt instead (a container has no boot
# partition: test-firstboot.sh's stand-ins for setup.sh).
set -euo pipefail
NAME=${1:?usage: rootfs-tar.sh NAME [boot]}
IMG=/work/$NAME.img
. /repo/image/loop.sh
trap 'detach_all; rm -f "$IMG"' EXIT
xz -dc -T0 "/img/$NAME.img.xz" > "$IMG"
if [ "${2:-}" = boot ]; then
  read -r s n < <(part 1)
  loop boot "$s" "$n" -r
  mkdir -p /mnt/boot
  mnt -o ro "$boot" /mnt/boot
  tar -C /mnt/boot -cf - cmdline.txt config.txt
  exit
fi
read -r s n < <(part 2)
loop root "$s" "$n" -r
mkdir -p /mnt/root
mnt -o ro,noload "$root" /mnt/root
tar --numeric-owner --xattrs -C /mnt/root -cf - .
