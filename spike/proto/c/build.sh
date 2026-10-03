#!/bin/sh
# On the Mac: fetch Electron for linux-arm64 with npm inside a node container,
# pack it as a tarball for the Pi, and build the sim image with it.
#
#   spike/proto/c/build.sh [OUT_DIR]       (default: spike/proto/c/out, git-ignored)
#
# Writes OUT_DIR/electron-v$ELECTRON-linux-arm64.tar.gz (the unpacked dist/,
# ~110 MB) and builds the m4c-sim image (couchmix-sim plus Electron's
# runtime libraries and that dist in /opt/electron). Nothing is installed on
# the Mac. The Pi never downloads Electron: copy the tarball over and run
# install-pi.sh with its path.
set -eu
ELECTRON=${ELECTRON:-44.5.1}
HERE=$(cd "$(dirname "$0")" && pwd)
OUT=${1:-$HERE/out}
mkdir -p "$OUT"
OUT=$(cd "$OUT" && pwd)
TAR=electron-v$ELECTRON-linux-arm64.tar.gz

if [ ! -s "$OUT/$TAR" ]; then
  # npm's electron package (no postinstall since 44) downloads the release
  # zip through its install-electron bin, for the container's platform:
  # linux arm64.
  docker run --rm --name m4c-npm --platform linux/arm64 -v "$OUT":/out node:22-slim sh -c "
    set -e
    mkdir -p /w && cd /w && npm init -y >/dev/null
    npm install --no-audit --no-fund electron@$ELECTRON >/dev/null
    npx --no install-electron
    cat node_modules/electron/dist/version; echo
    tar czf /out/$TAR.part -C node_modules/electron/dist .
    mv /out/$TAR.part /out/$TAR
  "
fi
ls -l "$OUT/$TAR"

# The sim image: build context is OUT, so the tarball is the only big file sent.
cp "$HERE/Dockerfile.sim" "$OUT/Dockerfile.sim"
docker build -q -t m4c-sim --build-arg TAR="$TAR" -f "$OUT/Dockerfile.sim" "$OUT"
