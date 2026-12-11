#!/bin/bash
# Build the out-of-tree Visionox VTDR6130 Odin 2 Portal panel module and its
# patched DTB inside the disposable builder container outside the target rootfs.
set -euo pipefail
bsp=${1:?verified BSP directory}
board_dir=$(cd "$(dirname "$0")" && pwd)
headers=$(realpath "$bsp/linux-headers-current-sm8550")
dtbs=$(realpath "$bsp/linux-dtb-current-sm8550")

export DEBIAN_FRONTEND=noninteractive
apt-get -qq update
apt-get install -y --no-install-recommends "$headers" build-essential kmod binutils device-tree-compiler m4 alsa-utils

kheaders=(/usr/src/linux-headers-*-current-sm8550)
[[ ${#kheaders[@]} = 1 ]]
abi=$(cat "${kheaders[0]}/include/config/kernel.release")

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp -a "$board_dir/panel-vtdr6130" "$work/panel-vtdr6130"
make -C "${kheaders[0]}" -j"$(nproc)" M="$work/panel-vtdr6130" modules

mkdir -p "$bsp/modules"
dest=$bsp/modules/panel-visionox-vtdr6130-o2p.ko
install -m 0644 "$work/panel-vtdr6130/panel-visionox-vtdr6130-o2p.ko" "$dest"
strip --strip-debug "$dest"
[[ $(modinfo -F vermagic "$dest") = "$abi "* ]]
install -m 0644 "$work/panel-vtdr6130/copyright" "$bsp/modules/copyright"

mkdir -p "$work/dtbs"
dpkg-deb -x "$dtbs" "$work/dtbs"
src_dtb=$(find "$work/dtbs" -name "qcs8550-ayn-odin2portal.dtb")
test -s "$src_dtb"
python3 "$work/panel-vtdr6130/patch-dtb-vtdr6130.py" \
    "$src_dtb" "$bsp/modules/qcs8550-ayn-odin2portal-vtdr6130.dtb"
test -s "$bsp/modules/qcs8550-ayn-odin2portal-vtdr6130.dtb"

# Compile BSD-3-Clause AYN Odin 2 AudioReach ALSA topology outside the target rootfs.
mkdir -p "$work/topology"
tar -xzf "$bsp/ayn-audioreach-topology" --strip-components=1 -C "$work/topology"
m4 -I "$work/topology" "$work/topology/SM8550-AYN.m4" > "$work/topology/SM8550-AYN.conf"
alsatplg -c "$work/topology/SM8550-AYN.conf" -o "$bsp/modules/AYN-Odin2-tplg.bin"
test -s "$bsp/modules/AYN-Odin2-tplg.bin"
install -m 0644 "$work/topology/LICENSE.BSD-3-Clause" "$bsp/modules/audioreach-topology.copyright"
