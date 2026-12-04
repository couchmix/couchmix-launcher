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
nparts=$(part_count)
cpart=$(card_part)
card_dir=
card_partuuid=
if [ -n "$cpart" ]; then
  # armbian-rk3588: the root filesystem (/boot in it) is partition 1, and
  # the card's own FAT partition, COUCHMIX, is beside it (image/card-part.sh).
  read -r s n < <(part 1)
  loop root "$s" "$n" -r
  read -r s n < <(part "$cpart")
  loop card "$s" "$n" -r
  card_partuuid=$(sfdisk --part-uuid "$IMG" "$cpart")
  mkdir -p /mnt/root /mnt/card
  mnt -o ro,noload "$root" /mnt/root
  mnt -o ro "$card" /mnt/card
  boot_dir=/mnt/root/boot
  card_dir=/mnt/card
  df -h /mnt/root /mnt/card
elif [ "$nparts" -ge 2 ]; then
  read -r s n < <(part 2)
  loop root "$s" "$n" -r
  read -r s n < <(part 1)
  loop boot "$s" "$n" -r
  mkdir -p /mnt/root /mnt/boot
  mnt -o ro,noload "$root" /mnt/root
  boot_fs=$(blkid -s TYPE -o value "$boot" 2> /dev/null || true)
  if [ "$boot_fs" = ext4 ] || [ "$boot_fs" = ext3 ] || [ "$boot_fs" = ext2 ]; then
    mnt -o ro,noload "$boot" /mnt/boot
  else
    mnt -o ro "$boot" /mnt/boot
  fi
  boot_dir=/mnt/boot
  df -h /mnt/root /mnt/boot
else
  read -r s n < <(part 1)
  loop root "$s" "$n" -r
  mkdir -p /mnt/root
  mnt -o ro,noload "$root" /mnt/root
  boot_dir=/mnt/root/boot
  df -h /mnt/root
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
