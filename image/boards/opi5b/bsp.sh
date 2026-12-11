#!/bin/bash
# Run inside the target root, after assembling the common Debian userspace.
set -euo pipefail
opi5b_dir=$CM_REPO/image/boards/opi5b
# shellcheck source=image/boards/rk3588/bsp.sh
source "$CM_REPO/image/boards/rk3588/bsp.sh"
# The 5B DTB already enables the WLAN power GPIO, Bluetooth and UART9.
install_rk3588_kernel orangepi5b rk3588s-orangepi-5b

# Install the verified unmodified Rockchip AP6275P Wi-Fi/BT firmware files.
# bcmdhd ignores config_path=config.txt (deriving config_<fw>.txt instead), so
# no separate config.txt is needed or shipped.
firmware=/usr/lib/firmware
install -d "$firmware/ap6275p" "$firmware/brcm"
install -m644 /tmp/couchmix-bsp/ap6275p-fw "$firmware/ap6275p/fw_bcm43752a2_pcie_ag.bin"
install -m644 /tmp/couchmix-bsp/ap6275p-clm "$firmware/ap6275p/clm_bcm43752a2_pcie_ag.blob"
install -m644 /tmp/couchmix-bsp/ap6275p-nvram "$firmware/ap6275p/nvram_ap6275p.txt"
install -m644 /tmp/couchmix-bsp/ap6275p-bt "$firmware/ap6275p/BCM4362A2.hcd"
ln -sf nvram_ap6275p.txt "$firmware/ap6275p/nvram_AP6275P.txt"
ln -sf ../ap6275p/BCM4362A2.hcd "$firmware/brcm/BCM4362A2.hcd"
cat > /etc/modprobe.d/couchmix-ap6275p.conf <<'MODPROBE'
options bcmdhd firmware_path=/lib/firmware/ap6275p/fw_bcm43752a2_pcie_ag.bin nvram_path=/lib/firmware/ap6275p/nvram_ap6275p.txt clm_path=/lib/firmware/ap6275p/clm_bcm43752a2_pcie_ag.blob
MODPROBE
# On a cold boot the wireless device may need power before PCI enumeration.
printf 'bcmdhd\nhci_uart\n' > /etc/modules-load.d/couchmix-ap6275p.conf

# Use Armbian's UART speed and chipset settings, unblocking Bluetooth by
# type because rfkill indices can change with driver probe order.
install -m644 "$opi5b_dir/couchmix-ap6275p-bluetooth.service" /usr/lib/systemd/system/
install -m644 "$opi5b_dir/70-couchmix-ap6275p.rules" /usr/lib/udev/rules.d/
systemctl --no-reload enable couchmix-ap6275p-bluetooth.service

# Upstream sets the OTG controller to host mode for USB2 peripherals.
install -m644 /tmp/rk3588-cli/lib/systemd/system/orangepi5-usb2-init.service /usr/lib/systemd/system/
install -d /etc/systemd/system/orangepi5-usb2-init.service.d
cat > /etc/systemd/system/orangepi5-usb2-init.service.d/board.conf <<'UNIT'
[Unit]
After=sys-kernel-debug.mount
ConditionPathExists=/sys/kernel/debug/usb/fc000000.usb/mode
UNIT
systemctl --no-reload add-wants multi-user.target orangepi5-usb2-init.service

doc=/usr/share/doc/couchmix-firmware-ap6275p
install -D -m644 "$opi5b_dir/LICENSE.rockchip" "$doc/copyright"
install -m644 "$opi5b_dir/provenance" "$doc/provenance"

cat > /etc/udev/rules.d/90-couchmix-sound-names.rules <<'RULES'
SUBSYSTEM=="sound", ENV{ID_PATH}=="platform-hdmi0-sound", ENV{SOUND_DESCRIPTION}="HDMI0 Audio"
SUBSYSTEM=="sound", ENV{ID_PATH}=="platform-dp0-sound", ENV{SOUND_DESCRIPTION}="DisplayPort Audio"
SUBSYSTEM=="sound", ENV{ID_PATH}=="platform-es8388-sound", ENV{SOUND_DESCRIPTION}="ES8388 Audio"
RULES
