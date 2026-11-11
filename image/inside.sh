#!/bin/bash
# The image build inside its container: image/build.sh runs it, privileged
# for the loop devices, with git's files of the checkout at /work/repo (from
# git archive: nothing untracked or ignored), the base image in /cache, the
# output in /out and a scratch volume at /work.
#
# Decompresses the base image, grows its root filesystem for the build,
# runs image/customize.sh in an arm64 chroot of it, then shrinks the root
# filesystem back to what it holds (Raspberry Pi OS grows it to the card on
# first boot), zeroes its free blocks and compresses it.
set -euo pipefail
: "${BASE_XZ:?}" "${BASE_SHA256:?}" "${OUT_NAME:?}" "${CM_REVISION:?}"
GROW_MIB=${GROW_MIB:-6144}   # room for the build: packages, the runner's source, libnode
SLACK_MIB=${SLACK_MIB:-256}  # free space left in the image's root filesystem
IMG=/work/$OUT_NAME.img
MNT=/mnt/image
RECORD=/var/lib/couchmix-image   # in the image: what customize.sh leaves for /out
REPO=/work/repo
. "$REPO/image/loop.sh"
trap detach_all EXIT

step() { printf '\n### %s (%d s)\n' "$*" "$SECONDS"; }
fsck_ext4() {  # e2fsck's 1 is "errors corrected"
  local rc=0
  e2fsck "$@" || rc=$?
  [ "$rc" -le 1 ] || { echo "e2fsck $* exited $rc" >&2; exit 1; }
}

step "base image $BASE_XZ"
echo "$BASE_SHA256  /cache/$BASE_XZ" | sha256sum -c --quiet
xz -dc -T0 "/cache/$BASE_XZ" > "$IMG"
read -r boot_start boot_size < <(part 1)
read -r root_start root_size < <(part 2)
echo "boot: sectors $boot_start+$boot_size, root: $root_start+$root_size"

step "root filesystem grown by $GROW_MIB MiB for the build"
truncate -s +"${GROW_MIB}M" "$IMG"
echo "$root_start,+" | sfdisk -q --no-reread --no-tell-kernel -N 2 "$IMG"
read -r root_start root_size < <(part 2)
loop root "$root_start" "$root_size"
fsck_ext4 -fy "$root"
resize2fs "$root"
loop boot "$boot_start" "$boot_size"

step "chroot"
mkdir -p "$MNT"
mnt "$root" "$MNT"
mnt "$boot" "$MNT/boot/firmware"
mnt --bind /dev "$MNT/dev"
mnt --bind /dev/pts "$MNT/dev/pts"
mnt -t proc proc "$MNT/proc"
mnt -t sysfs sysfs "$MNT/sys"
mnt -t tmpfs tmpfs "$MNT/run"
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
chroot "$MNT" /usr/bin/env -i \
  PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/root TERM=dumb LANG=C.UTF-8 \
  CM_REPO=/tmp/couchmix-repo CM_REVISION="$CM_REVISION" CM_IMAGE_NAME="$OUT_NAME" \
  BASE_URL="${BASE_URL:-}" BASE_SHA256="$BASE_SHA256" \
  /bin/bash /tmp/couchmix-repo/image/customize.sh

step "out of the chroot"
rm -f "$MNT/usr/sbin/policy-rc.d"
cp --remove-destination /work/resolv.conf.image "$MNT/etc/resolv.conf"
mkdir -p "/out/$OUT_NAME.records"
cp -a "$MNT$RECORD/." "/out/$OUT_NAME.records/"
(cd "$REPO" && find console launcher system -type f | sort) > "/out/$OUT_NAME.records/couchmix-files.txt"
rm -rf "${MNT:?}$RECORD"
df -h "$MNT" "$MNT/boot/firmware"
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
echo "$root_start,$sectors" | sfdisk -q --no-reread --no-tell-kernel -N 2 "$IMG"
truncate -s $(((root_start + sectors) * 512)) "$IMG"
sfdisk -d "$IMG"
read -r root_start root_size < <(part 2)
loop root "$root_start" "$root_size"
zerofree "$root"
fsck_ext4 -fn "$root"
loop boot "$boot_start" "$boot_size"
fsck.vfat -n "$boot" || echo "WARNING: fsck.vfat -n on the boot partition exited $?"
detach_all

step "compressed"
ls -l "$IMG"
xz -T0 -6 -c "$IMG" > "/out/$OUT_NAME.img.xz.part"
mv "/out/$OUT_NAME.img.xz.part" "/out/$OUT_NAME.img.xz"
(cd /out && sha256sum "$OUT_NAME.img.xz" > "$OUT_NAME.img.xz.sha256")
echo "raw $(stat -c %s "$IMG") bytes"
rm -f "$IMG" /work/resolv.conf.image
step "done"
