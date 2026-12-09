#!/bin/bash
# The image build inside its container: image/build.sh runs it, privileged
# for the loop devices, with git's files of the checkout at /work/repo (from
# git archive: nothing untracked or ignored), the base image in /cache, the
# output in /out and a scratch volume at /work.
#
# Decompresses the base image, grows its root filesystem for the build,
# runs image/customize.sh in an arm64 chroot of it, then shrinks the root
# filesystem back to what it holds (grown to the card on first boot),
# zeroes its free blocks and compresses it. Supports both MBR (the rpi
# family) and GPT with raw Rockchip U-Boot sectors (armbian-rk3588). A
# board profile with CARD_MIB (armbian-rk3588, whose /boot is ext4) gets
# the card's own FAT partition first (image/card-part.sh), mounted at its
# CARD_MNT in the chroot; elsewhere the boot partition is the card's
# (CARD_MNT is BOOT_MNT).
set -euo pipefail
: "${BASE_XZ:?}" "${BASE_SHA256:?}" "${OUT_NAME:?}" "${CM_REVISION:?}"
BOARD=${BOARD:-pi5}
GROW_MIB=${GROW_MIB:-6144}   # room for the build and its packages
SLACK_MIB=${SLACK_MIB:-256}  # free space left in the image's root filesystem
IMG=/work/$OUT_NAME.img
MNT=/mnt/image
RECORD=/var/lib/couchmix-image   # in the image: what customize.sh leaves for /out
REPO=/work/repo
# Save CLI/env overrides before sourcing the board profile.
cli_url=${BASE_URL:-}
cli_sha=$BASE_SHA256
# shellcheck source=image/boards/pi5.conf
. "$REPO/image/boards/$BOARD.conf"
: "${BOARD_FAMILY:?image/boards/$BOARD.conf names no BOARD_FAMILY}"
BASE_URL=${cli_url:-$BASE_URL}
BASE_SHA256=$cli_sha
CARD_MNT=${CARD_MNT:-$BOOT_MNT}
. "$REPO/image/loop.sh"
trap detach_all EXIT

step() { printf '\n### %s (%d s)\n' "$*" "$SECONDS"; }
fsck_ext4() {  # e2fsck's 1 is "errors corrected"
  local rc=0
  e2fsck "$@" || rc=$?
  [ "$rc" -le 1 ] || { echo "e2fsck $* exited $rc" >&2; exit 1; }
}

step "base image $BASE_XZ ($BOARD)"
echo "$BASE_SHA256  /cache/$BASE_XZ" | sha256sum -c --quiet
xz -dc -T0 "/cache/$BASE_XZ" > "$IMG"
tbl=$(part_label)
nparts=$(part_count)
read -r first_start _ < <(part 1)
if [ "$first_start" -lt "${MIN_FIRST_SECTOR:-2048}" ]; then
  echo "partition 1 starts at sector $first_start (< ${MIN_FIRST_SECTOR:-2048}): refusing to touch bootloader space" >&2
  exit 1
fi
uboot_sum=
if [ "$BOARD_FAMILY" = armbian-rk3588 ]; then
  uboot_sum=$(dd if="$IMG" bs=512 skip=64 count=$((first_start - 64)) status=none | sha256sum | cut -d' ' -f1)
fi
if [ "$nparts" -ge 2 ]; then
  BOOT_PART=1
  ROOT_PART=2
  read -r boot_start boot_size < <(part "$BOOT_PART")
  read -r root_start root_size < <(part "$ROOT_PART")
  echo "table: $tbl, boot (p$BOOT_PART -> $BOOT_MNT): sectors $boot_start+$boot_size, root (p$ROOT_PART): $root_start+$root_size"
elif [ "$nparts" -eq 1 ]; then
  BOOT_PART=
  ROOT_PART=1
  read -r root_start root_size < <(part "$ROOT_PART")
  echo "table: $tbl, single partition root (p$ROOT_PART, $BOOT_MNT inside rootfs): sectors $root_start+$root_size"
else
  echo "no partitions in $IMG" >&2
  exit 1
fi
CARD_PART=
CARD_PARTUUID=
if [ -n "${CARD_MIB:-}" ]; then
  step "the card's own partition: COUCHMIX, $CARD_MIB MiB of FAT before the root filesystem, for $CARD_MNT"
  bash "$REPO/image/card-part.sh" "$IMG" "$CARD_MIB"
  CARD_PART=$(card_part)
  [ -n "$CARD_PART" ] || { echo "image/card-part.sh left no COUCHMIX partition" >&2; exit 1; }
  read -r card_start card_size < <(part "$CARD_PART")
  read -r root_start root_size < <(part "$ROOT_PART")
  CARD_PARTUUID=$(sfdisk --part-uuid "$IMG" "$CARD_PART")
  echo "card (p$CARD_PART -> $CARD_MNT, PARTUUID $CARD_PARTUUID): sectors $card_start+$card_size, root (p$ROOT_PART): $root_start+$root_size"
fi

step "root filesystem grown by $GROW_MIB MiB for the build"
truncate -s +"${GROW_MIB}M" "$IMG"
if [ "$tbl" = gpt ]; then
  sgdisk -e "$IMG"
fi
echo "$root_start,+" | sfdisk -q --no-reread --no-tell-kernel -N "$ROOT_PART" "$IMG"
read -r root_start root_size < <(part "$ROOT_PART")
loop root "$root_start" "$root_size"
fsck_ext4 -fy "$root"
resize2fs "$root"
if [ -n "$BOOT_PART" ]; then
  loop boot "$boot_start" "$boot_size"
fi

step "chroot"
mkdir -p "$MNT"
mnt "$root" "$MNT"
if [ -n "$BOOT_PART" ]; then
  mkdir -p "$MNT$BOOT_MNT"
  mnt "$boot" "$MNT$BOOT_MNT"
fi
if [ -n "$CARD_PART" ]; then
  loop card "$card_start" "$card_size"
  mkdir -p "$MNT$CARD_MNT"
  mnt "$card" "$MNT$CARD_MNT"
fi
mnt --bind /dev "$MNT/dev"
mnt --bind /dev/pts "$MNT/dev/pts"
mnt -t proc proc "$MNT/proc"
mnt -t sysfs sysfs "$MNT/sys"
mnt -t tmpfs tmpfs "$MNT/run"
rm -rf "$MNT/tmp/"* "$MNT/tmp/".[!.]* "$MNT/tmp/"..?* 2> /dev/null || true
mnt -t tmpfs tmpfs "$MNT/tmp"
mkdir -p "$MNT/tmp/couchmix-repo"
mnt --bind "$REPO" "$MNT/tmp/couchmix-repo"
mount -o remount,bind,ro "$MNT/tmp/couchmix-repo"
# The build's own name service and no services started by packages; both
# undone below.
cp -a "$MNT/etc/resolv.conf" /work/resolv.conf.image
cp --remove-destination /etc/resolv.conf "$MNT/etc/resolv.conf"
printf '#!/bin/sh\n# image/inside.sh: no services start in the image'"'"'s chroot.\nexit 101\n' > "$MNT/usr/sbin/policy-rc.d"
chmod 755 "$MNT/usr/sbin/policy-rc.d"

step "customize.sh"
ab_args=()
if [ "${COUCHMIX_AB_UPDATES:-0}" = 1 ]; then
  ab_args+=("COUCHMIX_AB_UPDATES=1" "COUCHMIX_AB_REVISION=${COUCHMIX_AB_REVISION:?}")
  if [ -n "${COUCHMIX_AB_SIGNERS:-}" ]; then
    cp "$COUCHMIX_AB_SIGNERS" "$MNT/tmp/ab-signers"
    ab_args+=("COUCHMIX_AB_SIGNERS=/tmp/ab-signers")
  fi
fi
chroot "$MNT" /usr/bin/env -i \
  PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/root TERM=dumb LANG=C.UTF-8 \
  "${ab_args[@]}" BOARD="$BOARD" BOARD_FAMILY="$BOARD_FAMILY" BOOT_MNT="$BOOT_MNT" CARD_MNT="$CARD_MNT" CARD_PARTUUID="$CARD_PARTUUID" \
  CM_REPO=/tmp/couchmix-repo CM_REVISION="$CM_REVISION" CM_IMAGE_NAME="$OUT_NAME" \
  BASE_URL="${BASE_URL:-}" BASE_SHA256="$BASE_SHA256" \
  /bin/bash /tmp/couchmix-repo/image/customize.sh

step "out of the chroot"
rm -f "$MNT/usr/sbin/policy-rc.d"
if [ -L /work/resolv.conf.image ] && [ ! -e "$MNT/etc/systemd/system/sysinit.target.wants/systemd-resolved.service" ]; then
  rm -f "$MNT/etc/resolv.conf"
  printf 'nameserver 8.8.8.8\n' > "$MNT/etc/resolv.conf"
else
  cp --remove-destination /work/resolv.conf.image "$MNT/etc/resolv.conf"
fi
mkdir -p "/out/$OUT_NAME.records"
cp -a "$MNT$RECORD/." "/out/$OUT_NAME.records/"
(cd "$REPO" && find console launcher system -type f | sort) > "/out/$OUT_NAME.records/couchmix-files.txt"
rm -rf "${MNT:?}$RECORD"
if [ -n "$BOOT_PART" ]; then
  df -h "$MNT" "$MNT$BOOT_MNT"
else
  df -h "$MNT"
fi
[ -z "$CARD_PART" ] || df -h "$MNT$CARD_MNT"
# Whatever the build started in the chroot (gpg's agents, say) goes first:
# a mount it holds wouldn't come off.
for p in /proc/[0-9]*; do
  if [ "$(readlink "$p/root" 2> /dev/null)" = "$MNT" ]; then
    echo "stopping $(cat "$p/comm") (${p#/proc/}), left running in the chroot"
    kill "${p#/proc/}" 2> /dev/null || true
    sleep 1
  fi
done
detach_all

step "root filesystem shrunk to what it holds, plus $SLACK_MIB MiB"
loop root "$root_start" "$root_size"
fsck_ext4 -fy "$root"
resize2fs -M "$root"
bs=$(dumpe2fs -h "$root" 2> /dev/null | awk -F: '/^Block size/ { gsub(/ /, "", $2); print $2 }')
blocks=$(dumpe2fs -h "$root" 2> /dev/null | awk -F: '/^Block count/ { gsub(/ /, "", $2); print $2 }')
blocks=$((blocks + SLACK_MIB * 1024 * 1024 / bs))
resize2fs "$root" "$((blocks * bs / 1024))K"
detach_all
# The partition: the filesystem, rounded up to 4 MiB.
sectors=$(( (blocks * bs / 512 + 8191) / 8192 * 8192 ))
echo "$root_start,$sectors" | sfdisk -q --no-reread --no-tell-kernel -N "$ROOT_PART" "$IMG"
if [ "$tbl" = gpt ]; then
  # Truncating chops off the old backup GPT header and leaves last-lba past
  # EOF: dump the updated GPT without last-lba, leave >= 64 trailing sectors
  # for the 33-sector backup GPT table + header, rewrite the headers at the
  # new disk end, and verify with sgdisk -v.
  gpt_dump=$(sfdisk -d "$IMG" | grep -v '^last-lba:')
  truncate -s $(((root_start + sectors + 64) * 512)) "$IMG"
  printf '%s\n' "$gpt_dump" | sfdisk -q --no-reread --no-tell-kernel "$IMG"
  sgdisk -v "$IMG"
else
  truncate -s $(((root_start + sectors) * 512)) "$IMG"
fi
if [ -n "$uboot_sum" ]; then
  after_uboot=$(dd if="$IMG" bs=512 skip=64 count=$((first_start - 64)) status=none | sha256sum | cut -d' ' -f1)
  if [ "$after_uboot" != "$uboot_sum" ]; then
    echo "U-Boot sectors (64..$((first_start - 1))) changed during build!" >&2
    exit 1
  fi
  echo "U-Boot sectors 64..$((first_start - 1)) intact (sha256 $uboot_sum)"
fi
sfdisk -d "$IMG"
read -r root_start root_size < <(part "$ROOT_PART")
loop root "$root_start" "$root_size"
zerofree "$root"
fsck_ext4 -fn "$root"
if [ -n "$BOOT_PART" ]; then
  loop boot "$boot_start" "$boot_size"
  fsck.vfat -n "$boot" || echo "WARNING: fsck.vfat -n on the boot partition exited $?"
fi
if [ -n "$CARD_PART" ]; then
  read -r card_start card_size < <(part "$CARD_PART")
  loop card "$card_start" "$card_size"
  fsck.vfat -n "$card"
fi
detach_all

if [ "${COUCHMIX_AB_UPDATES:-0}" = 1 ]; then
  step "A/B root slots, per-board OTA payloads and persistent DATA"
  python3 "$REPO/image/spike/build.py" "$BOARD" "$IMG" "$IMG.ab" \
    --production-version "${COUCHMIX_AB_VERSION:?}" --slots "/out/$OUT_NAME.slots"
  mv "$IMG.ab" "$IMG"
fi

step "compressed"
ls -l "$IMG"
xz -T0 -6 -c "$IMG" > "/out/$OUT_NAME.img.xz.part"
mv "/out/$OUT_NAME.img.xz.part" "/out/$OUT_NAME.img.xz"
(cd /out && sha256sum "$OUT_NAME.img.xz" > "$OUT_NAME.img.xz.sha256")
echo "raw $(stat -c %s "$IMG") bytes"
rm -f "$IMG" /work/resolv.conf.image
step "done"
