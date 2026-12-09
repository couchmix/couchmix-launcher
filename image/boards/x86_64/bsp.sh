#!/bin/bash
# Runs in the target root with service starts disabled. Kernels and signed
# EFI binaries follow Debian's security updates on every fresh release build.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y --no-install-recommends \
    linux-image-amd64 initramfs-tools busybox amd64-microcode intel-microcode firmware-amd-graphics \
    firmware-intel-graphics firmware-intel-misc firmware-misc-nonfree firmware-sof-signed \
    firmware-intel-sound firmware-atheros firmware-brcm80211 firmware-iwlwifi firmware-mediatek \
    firmware-realtek alsa-ucm-conf alsa-topology-conf mesa-va-drivers intel-media-va-driver \
    shim-signed grub-efi-amd64-signed grub-common efibootmgr pkexec
install -D -m 644 "$CM_REPO/image/boards/x86_64/grub.cfg.in" /usr/local/lib/couchmix-updater/grub.cfg.in
# The pristine image is also the OTA payload. Every installed slot carries
# the marker, independently of the first-boot actions of the live installer.
install -d /var/lib/couchmix
touch /var/lib/couchmix/installed-to-disk
# Debian generated an initramfs without knowledge of the console's drives.
# Include USB, NVMe and SATA even when building in a virtual machine.
grep -q '^MODULES=most$' /etc/initramfs-tools/initramfs.conf
# Include both vendors' early microcode on an image shared by Intel and AMD.
echo 'AMD64UCODE_INITRAMFS=early' >> /etc/default/amd64-microcode
printf 'IUCODE_TOOL_INITRAMFS=early\nIUCODE_TOOL_SCANCPUS=no\n' >> /etc/default/intel-microcode
update-initramfs -u -k all
python3 /usr/local/lib/couchmix-updater/board_slot.py configure-boot /boot A
