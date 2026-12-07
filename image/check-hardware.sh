#!/bin/bash
# Run inside the finished rootfs, or on the installed guest over SSH.
set -euo pipefail

for initrd in /boot/initrd.img-*; do
  version=${initrd#/boot/initrd.img-}
  listing=$(lsinitramfs "$initrd")
  for module in vmd nvme ahci; do
    if [[ $(modinfo -k "$version" -F filename "$module") != '(builtin)' ]]; then
      grep -Eq "/$module\.ko(\.(xz|gz|zst))?$" <<<"$listing" || { echo "Missing $module in $initrd" >&2; exit 1; }
    fi
  done
  # KMS and HDMI audio drivers can load after the root filesystem mounts.
  for module in amdgpu i915 xe snd_sof_pci_intel_{apl,cnl,icl,tgl,mtl,lnl}; do
    modinfo -k "$version" "$module" >/dev/null
  done
done
