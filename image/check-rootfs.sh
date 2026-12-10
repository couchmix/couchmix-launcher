#!/bin/bash
# Verify the mounted image and compare its packaged code with its Git revision.
set -euo pipefail
usage="usage: image/check-rootfs.sh IMAGE.img.xz"
[ "$#" -eq 1 ] && [[ $1 != -* ]] || { echo "$usage" >&2; exit 2; }
IMAGE=$1
case $IMAGE in
  *.img.xz) ;;
  *) echo "$usage" >&2; exit 2 ;;
esac
DIR=$(cd "$(dirname "$IMAGE")" && pwd)
NAME=$(basename "$IMAGE" .img.xz)
cd "$(dirname "$0")/.."
REPO=$(pwd)

rm -f "$DIR/$NAME.git-files.txt"
# git's files at the image's revision (couchmix-launcher-<board>-<date>-<rev>), for the code
# in it: when that revision is a commit here and the image wasn't -dirty.
rev=
for profile in "$REPO"/image/boards/*/device.json; do
  board=$(basename "$(dirname "$profile")")
  prefix="couchmix-launcher-$board-"
  if [[ $NAME == "$prefix"* ]]; then
    rest=${NAME#"$prefix"}
    if [[ $rest =~ ^[0-9]{8}-(.+)$ ]]; then
      rev=${BASH_REMATCH[1]}
    fi
    break
  fi
done
if [ -n "$rev" ] && [[ $rev != *-dirty ]] && git cat-file -e "$rev^{commit}" 2> /dev/null; then
  git ls-tree -r --name-only "$rev" console launcher system > "$DIR/$NAME.git-files.txt"
else
  echo "== $NAME isn't a commit here (or was -dirty): its code isn't compared with git's"
fi
. image/check/platform.sh
docker build -q --platform "$IMAGE_PLATFORM" -t "$BUILDER" image/builder > /dev/null
VOL=couchmix-image-check-$$
docker volume create "$VOL" > /dev/null
trap 'docker volume rm -f "$VOL" > /dev/null 2>&1 || true' EXIT
docker run --rm --privileged --platform "$IMAGE_PLATFORM" --name "$VOL" \
  -v "$REPO":/repo:ro -v "$DIR":/img:ro -v "$VOL":/work \
  "$BUILDER" bash /repo/image/check/inside-check.sh "$NAME" 2>&1 | tee "$DIR/$NAME.check.txt"
