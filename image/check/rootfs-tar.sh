#!/bin/bash
# The image NAME's root filesystem as a tar on stdout, from the builder
# container (image/test-firstboot.sh imports it into Docker). The image is
# decompressed into /work and mounted read-only.
set -euo pipefail
NAME=${1:?usage: rootfs-tar.sh NAME}
IMG=/work/$NAME.img
. /repo/image/loop.sh
trap 'detach_all; rm -f "$IMG"' EXIT
xz -dc -T0 "/img/$NAME.img.xz" > "$IMG"
read -r s n < <(part 2)
loop root "$s" "$n" -r
mkdir -p /mnt/root
mnt -o ro,noload "$root" /mnt/root
tar --numeric-owner --xattrs -C /mnt/root -cf - .
