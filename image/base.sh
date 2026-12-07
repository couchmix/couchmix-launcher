#!/bin/bash
# Run in a private mount namespace with root mapped and both architectures native.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
root=${1:?rootfs directory required}
. "$repo/console/pi/steps/packages.sh"
mapfile -t qt < <(grep -vE '^#|^$' "$repo/launcher/packages.txt")
all=("${PKGS_CONSOLE[@]}" "${qt[@]}")
mapfile -t sources < "$repo/console/pi/couchmix.list"
export DEBIAN_FRONTEND=noninteractive
mmdebstrap --mode=root --variant=minbase --architectures=amd64,i386 \
    --include="$(IFS=,; echo "${all[*]}")" --aptopt='APT::Install-Recommends "false"' \
    --aptopt='APT::Sandbox::User "root"' --skip=output/mknod \
    --dpkgopt='path-exclude=/usr/share/icons/hicolor/*/apps/steam.png' \
    --dpkgopt='path-exclude=/usr/share/pixmaps/steam.png' \
    trixie "$root" "${sources[@]}"
