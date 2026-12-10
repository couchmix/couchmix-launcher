#!/bin/bash
# The Armbian header postinst builds its tools for the builder's architecture.
# All compilation happens in this disposable builder outside the target rootfs.
set -euo pipefail
bsp=${1:?verified BSP directory}
headers=$(realpath "$bsp/linux-headers-vendor-rk35xx")
export DEBIAN_FRONTEND=noninteractive
apt-get -qq update
apt-get install -y --no-install-recommends "$headers" build-essential kmod patch binutils
kheaders=(/usr/src/linux-headers-*-vendor-rk35xx)
[[ ${#kheaders[@]} = 1 ]]
abi=$(cat "${kheaders[0]}/include/config/kernel.release")
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
tar -xf "$bsp/aic8800-source" -C "$work" --strip-components=1
cd "$work"
# Radxa's pre_debuild normalizes these upstream CRLF files before applying quilt.
drivers=$work/src/USB/driver_fw/drivers
sed -i 's/\r$//' "$drivers"/aic8800/aic_load_fw/{aicbluetooth,aic_bluetooth_main}.c
while read -r name rest; do
    [[ -z $name || $name = \#* ]] && continue
    patch --batch --forward --fuzz=0 -p1 < "debian/patches/$name"
done < debian/patches/series
for dir in aic8800 aic_btusb; do
    make -C "${kheaders[0]}" -j"$(nproc)" M="$drivers/$dir" modules
done
mkdir "$bsp/modules"
for module in aic_load_fw aic8800_fdrv aic_btusb; do
    mapfile -t built < <(find "$drivers" -name "$module.ko")
    [[ ${#built[@]} = 1 ]]
    dest=$bsp/modules/${module}_usb.ko
    install -m 644 "${built[0]}" "$dest"
    strip --strip-debug "$dest"
    [[ $(modinfo -F vermagic "$dest") = "$abi "* ]]
done
install -m 644 debian/copyright "$bsp/modules/copyright"
