#!/bin/bash
# Runs inside the freshly bootstrapped disk root only.
set -euo pipefail
name=$1 rev=$2
CM_MODE=image
CM_USER=couchmix
useradd -M -u 1000 -s /bin/bash couchmix
. /home/couchmix/couchmix-console/pi/steps/lib.sh
for part in runner session boot devices network time helpers; do . "$CONSOLE/pi/steps/$part.sh"; done
echo couchmix-h7 >/etc/hostname
printf '127.0.0.1 localhost\n127.0.1.1 couchmix-h7\n::1 localhost ip6-localhost\n' > /etc/hosts
printf 'IMAGE=%s\nBOARD=x86_64\nBOARD_FAMILY=debian-amd64\nREVISION=%s\n' "$name" "$rev" > /etc/couchmix-release
step_memory_cgroup
step_boot_time
step_runner
step_labwc_session
step_user_units
step_input_group
step_pad_touchpads
step_virtual_pads
step_pad_leds
step_no_audio_capture
step_wifi_polkit
step_timezone_polkit
step_wifi_country_helper
step_devmode
step_wifi_powersave
step_lsto
step_watchdog
step_launcher
install -Dm755 "$CM_HOME/couchmix-system/couchmix_system/installer.py" /usr/local/libexec/couchmix-install-disk
install -m644 "$CM_HOME/couchmix-system/root/io.couchmix.install.policy" /usr/share/polkit-1/actions/
install -m644 "$CM_HOME/couchmix-system/root/50-couchmix-install.rules" /etc/polkit-1/rules.d/
install -m755 "$CONSOLE/pi/couchmix-hw-check" /usr/local/bin/
install -m755 /opt/firstboot/couchmix-firstboot /usr/local/libexec/
sed 's/@USER@/couchmix/g' /opt/firstboot/couchmix-firstboot.service > /etc/systemd/system/couchmix-firstboot.service
systemctl enable couchmix-firstboot.service NetworkManager.service bluetooth.service avahi-daemon.service
systemctl disable NetworkManager-wait-online.service ssh.service ssh.socket
# Empty machine-id triggers first boot. Preserve explicit service choices when
# systemd evaluates presets and recreate the dbus symlink on installed disks.
mkdir -p /etc/systemd/system-preset
printf 'ignore *\n' > /etc/systemd/system-preset/00-couchmix.preset
rm -f /etc/ssh/ssh_host_* /var/lib/systemd/random-seed /var/lib/dbus/machine-id
ln -s /etc/machine-id /var/lib/dbus/machine-id
: >/etc/machine-id
mkdir -p /boot/efi "$CM_HOME/.config/couchmix" /var/lib/couchmix
touch "$CM/first-setup" "$CM/time-zone-auto"
ln -s /usr/games/gamescope /usr/local/bin/gamescope
chown -R "$CM_USER:$CM_GROUP" "$CM_HOME"
chmod 0750 "$CM_HOME"
# The image is built in a chroot whose resolv.conf and machine name belong
# to its builder. NetworkManager supplies the real DNS servers at boot.
ln -sfn /run/NetworkManager/resolv.conf /etc/resolv.conf
