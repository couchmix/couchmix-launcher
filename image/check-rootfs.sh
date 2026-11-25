#!/bin/bash
# Check a built image (milestone 020): its filesystems mounted read-only in
# Docker against what image/customize.sh and console/pi/steps make (units,
# the first-time setup's marker, no seed files, no Wi-Fi connections, no
# SSH, no sudo for the user, the runner's shim and the built-in runtimes
# built and linked, no wasmcart runner, no caches, no per-device state),
# and against the dev Pi: its package list and which of Couchmix's files
# it has, read over ssh. Nothing on the Pi changes, and the image file
# isn't written.
#
#   image/check-rootfs.sh [--devpi USER@HOST | --no-devpi] IMAGE.img.xz
#
# The dev Pi is couchmix@couchmix.local by default. Beside the image go
# NAME.check.txt (the report) and the dev Pi's lists. Exits 1 if a check
# fails.
set -euo pipefail
usage="usage: image/check-rootfs.sh [--devpi USER@HOST | --no-devpi] IMAGE.img.xz"
DEVPI=couchmix@couchmix.local
DEVPI_EXPLICIT=0
IMAGE=
while [ $# -gt 0 ]; do
  case $1 in
    --devpi)
      [ $# -ge 2 ] || { echo "$usage" >&2; exit 2; }
      case $2 in ''|-*) echo "$usage" >&2; exit 2 ;; esac
      DEVPI=$2; DEVPI_EXPLICIT=1; shift 2 ;;
    --no-devpi) DEVPI=; DEVPI_EXPLICIT=1; shift ;;
    -*) echo "$usage" >&2; exit 2 ;;
    *) [ -z "$IMAGE" ] || { echo "$usage" >&2; exit 2; }; IMAGE=$1; shift ;;
  esac
done
case $IMAGE in
  *.img.xz) ;;
  *) echo "$usage" >&2; exit 2 ;;
esac
DIR=$(cd "$(dirname "$IMAGE")" && pwd)
NAME=$(basename "$IMAGE" .img.xz)
if [ "$DEVPI_EXPLICIT" = 0 ] && [[ $NAME == couchmix-launcher-rock5c-* ]]; then
  DEVPI=
fi
cd "$(dirname "$0")/.."
REPO=$(pwd)

rm -f "$DIR/$NAME.devpi-packages.txt" "$DIR/$NAME.devpi-files.txt" "$DIR/$NAME.git-files.txt"
# git's files at the image's revision (couchmix-launcher-<board>-<date>-<rev>), for the code
# in it: when that revision is a commit here and the image wasn't -dirty.
rev=${NAME##*-}
if [[ $rev =~ ^[0-9a-f]{12}$ ]] && git cat-file -e "$rev^{commit}" 2> /dev/null; then
  git ls-tree -r --name-only "$rev" console launcher system > "$DIR/$NAME.git-files.txt"
else
  echo "== $NAME isn't a commit here (or was -dirty): its code isn't compared with git's"
fi
if [ -n "$DEVPI" ]; then
  echo "== the dev Pi ($DEVPI): its packages, and which of Couchmix's files it has (read-only)"
  ssh -o BatchMode=yes -o ConnectTimeout=15 -- "$DEVPI" \
    "dpkg-query -W -f='\${db:Status-Abbrev} \${Package}\n'" \
    | awk '$1 == "ii" { print $2 }' > "$DIR/$NAME.devpi-packages.txt"
  paths=$(python3 image/check/check_rootfs.py --paths | sed "s/'/'\\\\''/g; s/.*/'&'/" | tr '\n' ' ')
  ssh -o BatchMode=yes -o ConnectTimeout=15 -- "$DEVPI" \
    "for p in $paths; do [ -e \"\$p\" ] && echo \"\$p\"; done; true" > "$DIR/$NAME.devpi-files.txt"
  echo "$(wc -l < "$DIR/$NAME.devpi-packages.txt" | tr -d ' ') packages, $(wc -l < "$DIR/$NAME.devpi-files.txt" | tr -d ' ') of the files"
fi

docker build -q --platform linux/arm64 -t couchmix-image-builder image/builder > /dev/null
VOL=couchmix-image-check-$$
docker volume create "$VOL" > /dev/null
trap 'docker volume rm -f "$VOL" > /dev/null 2>&1 || true' EXIT
docker run --rm --privileged --platform linux/arm64 --name "$VOL" \
  -v "$REPO":/repo:ro -v "$DIR":/img:ro -v "$VOL":/work \
  couchmix-image-builder bash /repo/image/check/inside-check.sh "$NAME" 2>&1 | tee "$DIR/$NAME.check.txt"
