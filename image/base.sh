#!/bin/bash
# Run in a private mount namespace with root mapped and both architectures native.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
root=${1:?rootfs directory required}
. "$repo/console/pi/steps/packages.sh"
mapfile -t qt < <(grep -vE '^#|^$' "$repo/launcher/packages.txt")
all=("${PKGS_CONSOLE[@]}" "${qt[@]}")
export DEBIAN_FRONTEND=noninteractive
mmdebstrap --mode=root --variant=minbase --architectures=amd64,i386 \
    --include="$(IFS=,; echo "${all[*]}")" --aptopt='APT::Install-Recommends "false"' \
    --aptopt='APT::Sandbox::User "root"' --skip=output/mknod \
    --essential-hook='printf "steam steam/license note \nsteam steam/question select I AGREE\n" | chroot "$1" debconf-set-selections' \
    trixie "$root" \
    'deb http://deb.debian.org/debian trixie main contrib non-free non-free-firmware' \
    'deb http://deb.debian.org/debian trixie-updates main contrib non-free non-free-firmware' \
    'deb http://deb.debian.org/debian-security trixie-security main contrib non-free non-free-firmware' \
    'deb http://deb.debian.org/debian trixie-backports main contrib non-free non-free-firmware'
