#!/bin/bash
# Stage 2 runs in the target chroot. The builder stages sources and native
# helpers directly in /opt; only the user's settings and data live in /home.
set -euo pipefail
: "${CM_REPO:?}" "${BOARD:?}" "${BOARD_FAMILY:?}" "${OUT_NAME:?}" "${COUCHMIX_AB_REVISION:?}"
CM_MODE=image CM_USER=couchmix CM_BOARD=$BOARD
export CM_MODE CM_USER CM_BOARD
useradd -m -u 1000 -s /bin/bash couchmix
usermod -p '!' root
usermod -p '!' couchmix
for group in input video render audio netdev; do groupadd -f "$group"; done
echo couchmix >/etc/hostname
printf '127.0.0.1 localhost\n127.0.1.1 couchmix\n::1 localhost ip6-localhost\n' >/etc/hosts
home=/home/couchmix
mkdir -p "$home/couchmix"/{dev,github,results,saves,data} /boot/couchmix-card /data
for name in console launcher system; do ln -s "/opt/couchmix/$name" "$home/couchmix-$name"; done
ln -s /opt/couchmix/lib "$home/couchmix/lib"
steps=$CM_REPO/console/pi/steps
source "$steps/lib.sh"
for f in boot session devices network time helpers; do source "$steps/$f.sh"; done
step_session_boot
step_hardware_check
step_labwc_session
step_user_units
step_device_groups
step_pad_touchpads
step_virtual_pads
step_pad_leds
step_switch_hidraw
step_no_audio_capture
step_game_network
step_wifi_polkit
step_timezone_polkit
step_wifi_country_helper
step_devmode
step_wifi_powersave
step_watchdog
install -m 644 /opt/couchmix/launcher/systemd/couchmix-launcher.service "$home/.config/systemd/user/"
install -D -m 750 -o root -g couchmix /tmp/couchmix-lsto /usr/local/libexec/couchmix-lsto
python3 -c 'import os, struct; os.setxattr("/usr/local/libexec/couchmix-lsto", "security.capability", struct.pack("<5I", 0x02000001, 1 << 13, 0, 0, 0))'
printf 'first setup of %s\n' "$OUT_NAME" >"$home/couchmix/first-setup"
echo 'automatic until first connection' >"$home/couchmix/time-zone-auto"
chown -R couchmix:couchmix "$home"
systemctl disable ssh.service ssh.socket
systemctl enable NetworkManager.service bluetooth.service avahi-daemon.service
install -d /etc/systemd/system-preset /var/lib/NetworkManager
printf 'disable *\n' >/etc/systemd/system-preset/00-couchmix.preset
printf '[main]\nNetworkingEnabled=true\nWirelessEnabled=true\nWWANEnabled=true\n' >/var/lib/NetworkManager/NetworkManager.state
install -m 755 "$CM_REPO/image/spike/firstboot.py" /usr/local/libexec/couchmix-firstboot
sed 's/@USER@/couchmix/' "$CM_REPO/image/firstboot/couchmix-firstboot.service" >/etc/systemd/system/couchmix-firstboot.service
systemctl enable couchmix-firstboot.service
: >/etc/fstab
"$CM_REPO/image/ab/install.sh"
cat >/etc/couchmix-release <<RELEASE
IMAGE=$OUT_NAME
BOARD=$BOARD
BOARD_FAMILY=$BOARD_FAMILY
REVISION=$COUCHMIX_AB_REVISION
VERSION=${COUCHMIX_AB_VERSION:?}
RELEASE
if ! grep -q '^release@couchmix[[:space:]]' /etc/couchmix/update-keys/update-signers; then
    echo 'OTA=unprovisioned' >>/etc/couchmix-release
fi
