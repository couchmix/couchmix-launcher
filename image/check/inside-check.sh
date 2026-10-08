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
read -r s n < <(part 2)
loop root "$s" "$n" -r
read -r s n < <(part 1)
loop boot "$s" "$n" -r
mkdir -p /mnt/root /mnt/boot
mnt -o ro,noload "$root" /mnt/root
mnt -o ro "$boot" /mnt/boot
df -h /mnt/root /mnt/boot
# For running the image's ldd and python3 in a chroot; nothing in it is
# written (the mounts go over its directories).
mnt -t proc proc /mnt/root/proc
mnt --bind /dev /mnt/root/dev

args=(--root /mnt/root --boot /mnt/boot --repo /repo)
[ -d "/img/$NAME.records" ] && args+=(--records "/img/$NAME.records")
[ -s "/img/$NAME.devpi-packages.txt" ] && args+=(--devpi-packages "/img/$NAME.devpi-packages.txt")
[ -f "/img/$NAME.devpi-files.txt" ] && [ -s "/img/$NAME.devpi-packages.txt" ] \
  && args+=(--devpi-files "/img/$NAME.devpi-files.txt")
[ -s "/img/$NAME.git-files.txt" ] && args+=(--git-files "/img/$NAME.git-files.txt")
echo
python3 /repo/image/check/check_rootfs.py "${args[@]}"
