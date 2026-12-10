#!/bin/bash
# The image NAME's root filesystem as a compressed tar on stdout, from the builder
# container (image/test-firstboot.sh imports it into Docker). The image is
# decompressed into /work and mounted read-only.
set -euo pipefail
NAME=${1:?usage: rootfs-tar.sh NAME [slot-b]}
IMG=/work/$NAME.img
. /repo/image/loop.sh
export_root() {
  tar --numeric-owner --xattrs --use-compress-program='zstd -1 -T2 -q' -C /mnt/root -cf - .
}
if [ "${2:-}" = slot-b ]; then
  IMG=/img/$NAME.slots/rootfs-b.img
  trap detach_all EXIT
  loop root 0 "$(( $(stat -c %s "$IMG") / 512 ))" -r
  mkdir -p /mnt/root
  mnt -o ro,noload "$root" /mnt/root
  export_root
  exit
fi
trap 'detach_all; rm -f "$IMG"' EXIT
# Factory images reserve a blank standby slot; keep those zeros sparse on the runner.
xz -dc -T0 "/img/$NAME.img.xz" | dd of="$IMG" bs=4M iflag=fullblock conv=sparse status=none
if [ -n "$(named_part COUCHMIX_USB)" ]; then
  test "$(named_part COUCHMIX_USB):$(named_part COUCHMIX_LIVE):$(part_count)" = 1:2:2
  mount_live_image
  export_root
  exit
fi
root_part=$(named_part ROOT_A)
read -r s n < <(part "${root_part:?missing factory ROOT_A}")
loop root "$s" "$n" -r
mkdir -p /mnt/root
mnt -o ro,noload "$root" /mnt/root
export_root
