#!/bin/sh
# On the Mac: download the .debs install-pi.sh needs (packages.txt and their
# dependencies, about 40 MB) in an arm64 trixie container, so the Pi doesn't
# fetch them itself. Then copy them over and point install-pi.sh at them:
#
#   proto/b/prepare-debs.sh /tmp/m4b-debs              (from spike/)
#   rsync -a /tmp/m4b-debs/ couchmix@couchmix.local:couchmix-debs/
#   ssh couchmix@couchmix.local bash couchmix-spike/proto/b/install-pi.sh ~/couchmix-debs
#
# The container starts from bare trixie, so this also fetches libraries the
# Pi already has; apt there installs only what's missing.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
if [ "${1:-}" = --inside ]; then
  apt-get update -qq
  # shellcheck disable=SC2046
  apt-get install -y -qq --download-only --no-install-recommends $(grep -v '^#' /b/packages.txt)
  cp /var/cache/apt/archives/*.deb /out/
  ls /out | wc -l
  exit 0
fi
OUT=${1:?usage: prepare-debs.sh OUT_DIR}
mkdir -p "$OUT"
OUT=$(cd "$OUT" && pwd)
docker run --rm --name m4b-debs --platform linux/arm64 \
  -v "$OUT":/out -v "$HERE":/b:ro debian:trixie sh /b/prepare-debs.sh --inside
du -sh "$OUT"
