#!/bin/bash
# Build the Couchmix Launcher SD card image from this checkout (milestone 020), in
# Docker: Raspberry Pi OS Lite at the pin below, made into a household
# console by image/customize.sh in an arm64 chroot. Needs Docker on an
# Apple silicon Mac (an x86 host would emulate arm64: slow); nothing is
# installed on the Mac, and no disk of the Mac's is written.
#
#   image/build.sh [--out DIR] [--cache DIR]
#
# --out (image/out by default) gets couchmix-launcher-<date>-<rev>.img.xz, its
# .sha256, the build's log, an .info with the time and sizes, and the
# records (the package list, what was installed for the build only, the
# files of Couchmix's it took). --cache (image/cache) keeps the base image
# between builds. Only git's files go in, as the checkout has them (changes
# not committed too, and the name then says -dirty): never an untracked or
# ignored file lying in the worktree. Flash the
# .img.xz with Raspberry Pi Imager, "Use custom", with no OS customisation;
# check it first with image/check-rootfs.sh.
set -euo pipefail

# Raspberry Pi OS Lite (64-bit), trixie, from downloads.raspberrypi.com
# only, and only with this sha256 (the .sha256 published beside it).
BASE_URL=https://downloads.raspberrypi.com/raspios_lite_arm64/images/raspios_lite_arm64-2026-10-06/2026-10-06-raspios-trixie-arm64-lite.img.xz
BASE_SHA256=483db18a48da399b5b7022ffae9a07bc6d99daab30e593aedac09b69ff422843

usage="usage: image/build.sh [--out DIR] [--cache DIR]"
cd "$(dirname "$0")/.."
REPO=$(pwd)
OUT=image/out
CACHE=image/cache
while [ $# -gt 0 ]; do
  case $1 in
    --out) [ $# -ge 2 ] || { echo "$usage" >&2; exit 2; }; OUT=$2; shift 2 ;;
    --cache) [ $# -ge 2 ] || { echo "$usage" >&2; exit 2; }; CACHE=$2; shift 2 ;;
    *) echo "$usage" >&2; exit 2 ;;
  esac
done
mkdir -p "$OUT" "$CACHE"
OUT=$(cd "$OUT" && pwd)
CACHE=$(cd "$CACHE" && pwd)

sha256() {
  if command -v sha256sum > /dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1
}

BASE_XZ=$(basename "$BASE_URL")
case $BASE_URL in
  https://downloads.raspberrypi.com/*) ;;
  *) echo "the base image comes from downloads.raspberrypi.com only" >&2; exit 1 ;;
esac
if [ ! -f "$CACHE/$BASE_XZ" ] || [ "$(sha256 "$CACHE/$BASE_XZ")" != "$BASE_SHA256" ]; then
  echo "== downloading $BASE_URL"
  curl -fL --proto '=https' --tlsv1.2 -o "$CACHE/$BASE_XZ.part" "$BASE_URL"
  if [ "$(sha256 "$CACHE/$BASE_XZ.part")" != "$BASE_SHA256" ]; then
    rm -f "$CACHE/$BASE_XZ.part"
    echo "$BASE_XZ isn't the pinned image (sha256 differs): not used" >&2
    exit 1
  fi
  mv "$CACHE/$BASE_XZ.part" "$CACHE/$BASE_XZ"
fi
echo "== base $BASE_XZ (sha256 $BASE_SHA256)"

REV=$(git describe --always --dirty --abbrev=12)
case $REV in
  *-dirty) echo "WARNING: the checkout has changes that aren't committed: the image says $REV" ;;
esac
# What goes in: git's files, as they are in the checkout. git stash create
# makes a commit of the changes not committed, if there are any, without
# touching the stash or the checkout; untracked and ignored files aren't in
# it either way.
TREE=$(git stash create)
TREE=${TREE:-HEAD}
SRC=(console launcher system image)
NAME=couchmix-launcher-$(date -u +%Y%m%d)-$REV

echo "== builder"
docker build -q --platform linux/arm64 -t couchmix-image-builder image/builder

VOL=couchmix-image-work-$$
docker volume create "$VOL" > /dev/null
trap 'docker volume rm -f "$VOL" > /dev/null 2>&1 || true' EXIT
started=$(date +%s)
git archive --format=tar "$TREE" "${SRC[@]}" | docker run -i --rm --privileged --platform linux/arm64 --name "$VOL" \
  -v "$CACHE":/cache:ro -v "$OUT":/out -v "$VOL":/work \
  -e BASE_XZ="$BASE_XZ" -e BASE_SHA256="$BASE_SHA256" -e BASE_URL="$BASE_URL" \
  -e OUT_NAME="$NAME" -e CM_REVISION="$REV" \
  couchmix-image-builder bash -c 'mkdir -p /work/repo && tar -xf - -C /work/repo && exec bash /work/repo/image/inside.sh' \
  2>&1 | tee "$OUT/$NAME.log"
took=$(($(date +%s) - started))

size=$(wc -c < "$OUT/$NAME.img.xz" | tr -d ' ')
raw=$(sed -n 's/^raw \([0-9]*\) bytes$/\1/p' "$OUT/$NAME.log" | tail -n 1)
sum=$(cut -d' ' -f1 "$OUT/$NAME.img.xz.sha256")
cat > "$OUT/$NAME.info" <<EOF
image        $NAME.img.xz
built        $(date -u +%Y-%m-%dT%H:%M:%SZ) in ${took} s, on $(uname -sm), docker $(docker version -f '{{.Server.Version}}')
revision     $REV
base         $BASE_URL
base sha256  $BASE_SHA256
size         $size bytes compressed, ${raw:-?} bytes raw
sha256       $sum
EOF
echo
cat "$OUT/$NAME.info"
