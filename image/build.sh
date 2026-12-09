#!/bin/bash
# Build the Couchmix Launcher SD card image from this checkout, in
# Docker: Raspberry Pi OS Lite (the rpi boards) or Armbian Debian trixie (the
# armbian-rk3588 ones) at the pin in image/boards/<board>.conf, made into a
# household console by
# image/customize.sh in an arm64 chroot. Needs Docker on an Apple silicon Mac
# (an x86 host would emulate arm64: slow); nothing is installed on the Mac, and
# no disk of the Mac's is written.
#
#   image/build.sh [--board BOARD] [--out DIR] [--cache DIR]
#                  [--base-url URL --base-sha256 SHA256]
#
# BOARD is one of image/boards/*.conf (pi5 by default).
# --out (image/out by default) gets couchmix-launcher-<board>-<date>-<rev>.img.xz,
# its .sha256, the build's log, an .info with the time and sizes, and the
# records (the package list, what was installed for the build only, the
# files of Couchmix's it took). --cache (image/cache) keeps the base image
# between builds. Only git's files go in, as the checkout has them (changes
# not committed too, and the name then says -dirty): never an untracked or
# ignored file lying in the worktree. Flash the
# .img.xz with Raspberry Pi Imager, "Use custom", with no OS customisation;
# check it first with image/check-rootfs.sh.
set -euo pipefail

cd "$(dirname "$0")/.."
REPO=$(pwd)
boards=()
for f in "$REPO"/image/boards/*.conf; do
  boards+=("$(basename "$f" .conf)")
done
board_list=$(IFS='|'; echo "${boards[*]}")
usage="usage: image/build.sh [--board $board_list] [--out DIR] [--cache DIR] [--base-url URL --base-sha256 SHA256]"
BOARD=pi5
OUT=image/out
CACHE=image/cache
OVERRIDE_URL=
OVERRIDE_SHA256=
while [ $# -gt 0 ]; do
  case $1 in
    --board) [ $# -ge 2 ] || { echo "$usage" >&2; exit 2; }; BOARD=$2; shift 2 ;;
    --out) [ $# -ge 2 ] || { echo "$usage" >&2; exit 2; }; OUT=$2; shift 2 ;;
    --cache) [ $# -ge 2 ] || { echo "$usage" >&2; exit 2; }; CACHE=$2; shift 2 ;;
    --base-url) [ $# -ge 2 ] || { echo "$usage" >&2; exit 2; }; OVERRIDE_URL=$2; shift 2 ;;
    --base-sha256) [ $# -ge 2 ] || { echo "$usage" >&2; exit 2; }; OVERRIDE_SHA256=$2; shift 2 ;;
    *) echo "$usage" >&2; exit 2 ;;
  esac
done
known=0
for b in "${boards[@]}"; do
  [ "$b" != "$BOARD" ] || known=1
done
if [ "$known" = 0 ]; then
  echo "unknown board '$BOARD' (expected one of: ${boards[*]})" >&2
  exit 2
fi
if [ -n "$OVERRIDE_URL" ] || [ -n "$OVERRIDE_SHA256" ]; then
  if [ -z "$OVERRIDE_URL" ] || [ -z "$OVERRIDE_SHA256" ]; then
    echo "--base-url and --base-sha256 must be given together" >&2
    exit 2
  fi
fi
# shellcheck source=image/boards/pi5.conf
. "$REPO/image/boards/$BOARD.conf"
if [ -n "$OVERRIDE_URL" ]; then
  BASE_URL=$OVERRIDE_URL
  BASE_SHA256=$OVERRIDE_SHA256
fi
if ! printf '%s' "$BASE_SHA256" | grep -Eq '^[0-9a-f]{64}$'; then
  echo "invalid sha256 '$BASE_SHA256' (expected 64 lowercase hex characters)" >&2
  exit 2
fi
AB=${COUCHMIX_AB_UPDATES:-0}
case $AB in 0|1) ;; *) echo "COUCHMIX_AB_UPDATES must be 0 or 1" >&2; exit 2 ;; esac
ab_args=()
if [ "$AB" = 1 ]; then
  if [ -z "${COUCHMIX_AB_SIGNERS:-}" ] && [ -n "$(git tag --points-at HEAD --list 'v[0-9]*')" ]; then
    python3 image/ota.py check-keys
  fi
  ab_version=${COUCHMIX_AB_VERSION:-$(python3 image/ab/version.py)}
  ab_revision=${COUCHMIX_AB_REVISION:-$(git rev-parse HEAD)}
  ab_args+=(-e "COUCHMIX_AB_VERSION=$ab_version" -e "COUCHMIX_AB_REVISION=$ab_revision")
  if [ -n "${COUCHMIX_AB_SIGNERS:-}" ]; then
    [ -f "$COUCHMIX_AB_SIGNERS" ] || { echo "missing COUCHMIX_AB_SIGNERS file" >&2; exit 2; }
    signers=$(cd "$(dirname "$COUCHMIX_AB_SIGNERS")" && pwd)/$(basename "$COUCHMIX_AB_SIGNERS")
    ab_args+=(-v "$signers:/tmp/ab-signers:ro" -e COUCHMIX_AB_SIGNERS=/tmp/ab-signers)
  fi
fi

mkdir -p "$OUT" "$CACHE"
OUT=$(cd "$OUT" && pwd)
CACHE=$(cd "$CACHE" && pwd)

sha256() {
  if command -v sha256sum > /dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1
}

BASE_XZ=$(basename "$BASE_URL")
if [ -n "$OVERRIDE_URL" ]; then
  case $BASE_URL in
    https://*) ;;
    *) echo "--base-url must use https://" >&2; exit 1 ;;
  esac
else
  case $BASE_URL in
    "$ALLOWED_URL_PREFIX"*) ;;
    *) echo "the $BOARD base image comes from $ALLOWED_URL_PREFIX only" >&2; exit 1 ;;
  esac
fi
# Check the execution platform and the privileged loop device before fetching
# a board image. Rootless engines can run unit tests without these facilities.
echo "== builder"
docker build -q --platform linux/arm64 -t couchmix-image-builder image/builder
docker run --rm --privileged --platform linux/arm64 couchmix-image-builder \
  sh -ec 'test "$(dpkg --print-architecture)" = arm64 && losetup --find >/dev/null' || {
  echo "The image build needs an ARM64-capable container engine with privileged loop devices." >&2
  exit 1
}

if [ ! -f "$CACHE/$BASE_XZ" ] || [ "$(sha256 "$CACHE/$BASE_XZ")" != "$BASE_SHA256" ]; then
  echo "== downloading $BASE_URL"
  curl -fL --retry 3 --proto '=https' --tlsv1.2 -o "$CACHE/$BASE_XZ.part" "$BASE_URL"
  if [ "$(sha256 "$CACHE/$BASE_XZ.part")" != "$BASE_SHA256" ]; then
    rm -f "$CACHE/$BASE_XZ.part"
    echo "$BASE_XZ isn't the pinned image (sha256 differs): not used" >&2
    exit 1
  fi
  mv "$CACHE/$BASE_XZ.part" "$CACHE/$BASE_XZ"
fi
echo "== board $BOARD, base $BASE_XZ (sha256 $BASE_SHA256)"


REV=$(git describe --tags --match 'v[0-9]*' --always --dirty --abbrev=12)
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
NAME=couchmix-launcher-$BOARD-$(date -u +%Y%m%d)-$REV


VOL=couchmix-image-work-$$
docker volume create "$VOL" > /dev/null
trap 'docker volume rm -f "$VOL" > /dev/null 2>&1 || true' EXIT
started=$(date +%s)
git archive --format=tar "$TREE" "${SRC[@]}" | docker run -i --rm --privileged --platform linux/arm64 --name "$VOL" \
  -v "$CACHE":/cache:ro -v "$OUT":/out -v "$VOL":/work \
  -e COUCHMIX_AB_UPDATES="$AB" "${ab_args[@]}" -e BOARD="$BOARD" -e BASE_XZ="$BASE_XZ" -e BASE_SHA256="$BASE_SHA256" -e BASE_URL="$BASE_URL" \
  -e OUT_NAME="$NAME" -e CM_REVISION="$REV" \
  couchmix-image-builder bash -c 'mkdir -p /work/repo && tar -xf - -C /work/repo && exec bash /work/repo/image/inside.sh' \
  2>&1 | tee "$OUT/$NAME.log"
took=$(($(date +%s) - started))

size=$(wc -c < "$OUT/$NAME.img.xz" | tr -d ' ')
raw=$(sed -n 's/^raw \([0-9]*\) bytes$/\1/p' "$OUT/$NAME.log" | tail -n 1)
sum=$(cut -d' ' -f1 "$OUT/$NAME.img.xz.sha256")
cat > "$OUT/$NAME.info" <<EOF
image        $NAME.img.xz
board        $BOARD
built        $(date -u +%Y-%m-%dT%H:%M:%SZ) in ${took} s, on $(uname -sm), docker $(docker version -f '{{.Server.Version}}')
revision     $REV
base         $BASE_URL
base sha256  $BASE_SHA256
size         $size bytes compressed, ${raw:-?} bytes raw
sha256       $sum
EOF
echo
cat "$OUT/$NAME.info"
