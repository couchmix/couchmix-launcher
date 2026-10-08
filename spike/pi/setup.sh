#!/bin/bash
# Set up a Raspberry Pi 5 for the milestone 001 spike. Run on the Pi as the
# console user (it uses sudo), from ~/couchmix-spike after deploy.sh copied it.
# Safe to re-run. Prints whether a reboot is needed at the end.
set -euo pipefail

SPIKE="$HOME/couchmix-spike"
CM="$HOME/couchmix"
LIBNODE_VERSION=v26.3.0-jsg9
# The runner: the couchmix branch of the wasmcart-native fork (upstream's
# main, afce86b, with our fixes and Couchmix's hooks replayed on it, and
# milestone 019's big-asset fixes), pinned. It runs v4 carts only.
WASMCART_NATIVE_REPO=https://github.com/criccomini/wasmcart-native.git
WASMCART_NATIVE_REV=da27a38a7f3fc544b2b4d29d6f67e907379ca3ab
need_reboot=0

say() { printf '\n== %s\n' "$*"; }

say "packages"
sudo apt-get update -qq
sudo apt-get install -y -qq --no-install-recommends \
  git curl ca-certificates cmake g++ make pkg-config rsync \
  libsdl2-dev libegl-dev libgles-dev libasound2-dev libpulse-dev libsamplerate0-dev \
  libx11-dev libxext-dev libxcursor-dev libxi-dev libxfixes-dev libxrandr-dev libxss-dev \
  libwayland-dev libxkbcommon-dev libdecor-0-dev libdrm-dev libgbm-dev \
  labwc xwayland wlrctl wlr-randr wlopm grim wtype wayland-utils \
  python3 python3-pygame python3-evdev python3-dbus-fast fonts-dejavu-core \
  pipewire pipewire-pulse wireplumber pipewire-bin \
  bluez evtest mesa-utils-bin \
  python3-venv iperf3

say "memory cgroup"
if grep -qw memory /sys/fs/cgroup/cgroup.controllers; then
  echo "memory controller enabled"
else
  CMDLINE=/boot/firmware/cmdline.txt
  if ! grep -q cgroup_enable=memory "$CMDLINE"; then
    sudo sed -i '1 s/$/ cgroup_enable=memory/' "$CMDLINE"
    echo "added cgroup_enable=memory to $CMDLINE"
  fi
  need_reboot=1
fi

say "console mode"
# 1080p60 for the boot console and the bare-KMS baseline. Under labwc,
# couchmix-system picks the mode for whatever TV is connected. The kernel
# adds this mode even to a TV that doesn't list it; couchmix-system reads
# the EDID and leaves such a made-up mode out (system/couchmix_system/edid.py).
CMDLINE=/boot/firmware/cmdline.txt
if ! grep -q 'video=HDMI-A-1:' "$CMDLINE"; then
  sudo sed -i '1 s/$/ video=HDMI-A-1:1920x1080@60/' "$CMDLINE"
  echo "added video=HDMI-A-1:1920x1080@60 to $CMDLINE"
  need_reboot=1
fi

say "boot time"
# Milestone 011: the launcher on screen within 12 s of the kernel starting.
# spike/bench/boot_time.py profile shows where a boot's time goes. Undo:
#   sudo rm /etc/cloud/cloud-init.disabled \
#     /etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf \
#     /etc/systemd/system/systemd-user-sessions.service
# and take quiet out of cmdline.txt.
#
# cloud-init did the Imager's first-boot setup (user, ssh, Wi-Fi) and has
# nothing left to do, but ran on every boot: about 1 s in the chain to
# sysinit.target, and its config stages pulled in network-online.target and
# with it NetworkManager-wait-online (6 s). This file is its off switch.
if [ -d /etc/cloud ] && [ ! -e /etc/cloud/cloud-init.disabled ]; then
  sudo touch /etc/cloud/cloud-init.disabled
  echo "cloud-init off from the next boot"
  need_reboot=1
fi
# getty@tty1 is Type=idle: agetty, and so the autologin, waits until the
# boot's queued jobs are done or 5 s pass. With network-online.target in
# the boot that was always the full 5 s. The autologin has nothing to keep
# tidy on the console. The drop-in also lets getty retry labwc for longer:
# it can now start before the display's DRM device is there (see the file).
dropin=/etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf
if ! cmp -s "$SPIKE/pi/boot/getty-tty1.conf" "$dropin"; then
  sudo install -D -m 644 "$SPIKE/pi/boot/getty-tty1.conf" "$dropin"
  echo "getty@tty1: Type=simple, and labwc retried for 40 s"
  need_reboot=1
fi
# Every login session, the autologin's too, and the user manager wait for
# systemd-user-sessions.service, and it waits for network.target, which
# comes once NetworkManager has started: 3 s here, most of it its netplan
# sync (four rounds of netplan generate and daemon-reload). Nothing in the
# console's session needs the network to start, and ssh doesn't wait on
# this unit. A drop-in can't remove an ordering, so this is the packaged
# unit with network.target taken out of After=, made again on every run.
# It hides the packaged one, so a systemd upgrade that changes the unit
# isn't followed until setup.sh runs again; one setup.sh doesn't expect
# goes back to the packaged unit. (Were this unit to fail, /run/nologin
# would stay and refuse every login but root's, ssh's too.)
vendor=/usr/lib/systemd/system/systemd-user-sessions.service
ours=/etc/systemd/system/systemd-user-sessions.service
made="# Made by couchmix-spike/pi/setup.sh"
tmp=$(mktemp)
if [ -f "$vendor" ]; then
  { echo "$made from $vendor: the same, without After=network.target."
    sed -E '/^After=/ s/ ?\bnetwork\.target\b//' "$vendor"; } > "$tmp"
fi
# Only the After= line may differ, and it must still start the same way.
if [ -s "$tmp" ] && diff <(grep -v '^After=' "$vendor") <(grep -v -e '^After=' -e "^$made" "$tmp") > /dev/null \
    && grep -q '^ExecStart=/' "$tmp" && [ -x "$(sed -n 's/^ExecStart=\([^ ]*\).*/\1/p' "$tmp" | head -n 1)" ] \
    && ! grep '^After=' "$tmp" | grep -qw 'network\.target'; then
  if ! cmp -s "$tmp" "$ours"; then
    sudo install -m 644 "$tmp" "$ours"
    echo "systemd-user-sessions: no longer after network.target"
    need_reboot=1
  fi
elif head -n 1 "$ours" 2>/dev/null | grep -q "^$made"; then
  sudo rm -f "$ours"
  echo "WARNING: $vendor isn't what setup.sh expects: the packaged unit is back"
  need_reboot=1
else
  echo "WARNING: $vendor isn't what setup.sh expects: left alone"
fi
rm -f "$tmp"
# No kernel or systemd boot messages on the TV: they scrolled past on the
# console (and its serial port) until labwc took over.
if ! grep -qw quiet "$CMDLINE"; then
  sudo sed -i '1 s/$/ quiet/' "$CMDLINE"
  echo "added quiet to $CMDLINE"
  need_reboot=1
fi
sudo systemctl daemon-reload

say "runner (wasmcart-native, couchmix branch)"
mkdir -p "$CM/bin" "$CM/carts" "$CM/results" "$CM/src"
stamp="$WASMCART_NATIVE_REV"
if [ "$(cat "$CM/bin/wasmcart-run.stamp" 2>/dev/null)" != "$stamp" ]; then
  rm -rf "$CM/src/wasmcart-native"
  git clone -q "$WASMCART_NATIVE_REPO" "$CM/src/wasmcart-native"
  cd "$CM/src/wasmcart-native"
  git checkout -q "$WASMCART_NATIVE_REV"
  # libnode is 266 MB and only changes with LIBNODE_VERSION: fetch it once
  # per version, not on every runner rev (over the Pi's Wi-Fi it took 15+ min).
  libnode="$CM/cache/libnode-$LIBNODE_VERSION"
  if [ ! -f "$libnode/.complete" ]; then
    rm -rf "$libnode" && mkdir -p "$libnode"
    curl -sSL "https://github.com/wasmcart/build-libnode/releases/download/$LIBNODE_VERSION/libnode-linux-aarch64.tar.gz" \
      | tar xz -C "$libnode"
    touch "$libnode/.complete"
  fi
  mkdir -p build && cd build
  cmake .. -DCMAKE_BUILD_TYPE=Release -DLIBNODE_DIR="$libnode" > /dev/null
  make -j"$(nproc)" 2>&1 | tail -3
  # Beside it, then renamed over it: a game running the old one keeps it
  # busy, and cp onto it fails ("Text file busy"), which stopped a deploy
  # on 2026-10-07. The game goes on with the old one until it's restarted.
  cp wasmcart-run "$CM/bin/wasmcart-run.new"
  mv -f "$CM/bin/wasmcart-run.new" "$CM/bin/wasmcart-run"
  echo "$stamp" > "$CM/bin/wasmcart-run.stamp"
  cd "$HOME"
else
  echo "up to date"
fi

say "carts"
cp "$SPIKE"/carts/out/*.wasc "$CM/carts/"
# Third-party carts for the perf runs, fetched rather than committed, and
# fetched again when what's there isn't the pinned file (the ABI v3 builds
# from before milestone 009 are refused now).
fetch() {  # fetch NAME URL SHA256
  if [ "$(sha256sum "$CM/carts/$1" 2>/dev/null | cut -d' ' -f1)" != "$3" ]; then
    curl -sSL -o "$CM/carts/$1.part" "$2" && mv "$CM/carts/$1.part" "$CM/carts/$1"
  fi
}
fetch blocks4-wat.wasc \
  https://github.com/wasmcart/blocks4-wat/raw/b04ce19349ccdbbb7e0741fd1fc6e27a78d97850/blocks4-wat.wasc \
  096459e474b21c9e1a4935c5864ebb753b0623dd72d2edde257b7479008398fd
fetch apitest.wasc \
  https://github.com/wasmcart/wasmcart-defold-examples/releases/download/v0.5.0/apitest.wasc \
  764dc54822ec9d49612834f452b07814d8879c70b0795b80d1abcf7eb173e2fb
# The Godot platformer was the slow GL cart until ABI v4. It's v3, so the
# runner refuses it; apitest took its place.
rm -f "$CM/carts/kenney_platformer.wasc"
ls -l "$CM/carts"

say "labwc session"
mkdir -p "$HOME/.config/labwc"
cp "$SPIKE"/pi/labwc/{rc.xml,autostart,environment} "$HOME/.config/labwc/"
# A running labwc reads rc.xml again on SIGHUP (its window rules among it).
# labwc --reconfigure does the same, but needs LABWC_PID, which an ssh
# session doesn't have.
if pkill -HUP -x -u "$(id -u)" labwc; then
  echo "labwc reloaded its config"
fi
# Console autologin on tty1, which then execs labwc.
sudo raspi-config nonint do_boot_behaviour B2
if ! grep -q couchmix-labwc "$HOME/.bash_profile" 2>/dev/null; then
  cat >> "$HOME/.bash_profile" <<'EOF'

# couchmix-labwc: start the console session on the autologin tty.
if [ -z "${WAYLAND_DISPLAY:-}" ] && [ "$(tty)" = /dev/tty1 ]; then
  exec labwc > "$HOME/couchmix/results/labwc.log" 2>&1
fi
EOF
fi

say "systemd user units"
mkdir -p "$HOME/.config/systemd/user" "$HOME/.config/couchmix"
cp "$SPIKE"/pi/systemd/* "$HOME/.config/systemd/user/"
# Replaced by the couchmix-reboot@ template in milestone 007.
rm -f "$HOME/.config/systemd/user/couchmix-reboot.service"
# couchmix-system (the repo's system/, which pi/deploy.sh copies to
# ~/couchmix-system): the display mode, HDMI sound, restart and shutdown.
SYSTEM="$HOME/couchmix-system"
if [ -f "$SYSTEM/systemd/couchmix-system.service" ]; then
  cp "$SYSTEM/systemd/couchmix-system.service" "$HOME/.config/systemd/user/"
else
  echo "WARNING: no $SYSTEM: nothing will set the display mode or the volume"
fi
# The reboot fallback only logs until this file is removed.
touch "$HOME/.config/couchmix/reboot-dry-run"
# Keep the user manager up when the console session stops (the KMS baseline
# does that), so runs started with systemd-run --user survive it.
sudo loginctl enable-linger "$USER"
systemctl --user daemon-reload
uid=$(id -u)
ctl=/sys/fs/cgroup/user.slice/user-$uid.slice/user@$uid.service/cgroup.controllers
if [ -e "$ctl" ]; then
  echo "user manager controllers: $(cat "$ctl")"
  grep -qw memory "$ctl" || echo "WARNING: memory controller not delegated to the user manager"
fi

say "uinput for the bench's virtual gamepad"
echo 'KERNEL=="uinput", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"' \
  | sudo tee /etc/udev/rules.d/60-couchmix-uinput.rules > /dev/null
sudo udevadm control --reload
sudo udevadm trigger /dev/uinput 2>/dev/null || true
if ! id -nG | grep -qw input; then
  sudo usermod -aG input "$USER"
  need_reboot=1
fi

say "pad touchpads are not a mouse"
# hid-playstation gives each DualShock 4 and DualSense touchpad its own input
# device, and libinput (labwc) would turn it into a pointer over the game,
# with clicks going to whatever window is under it.
echo 'SUBSYSTEM=="input", KERNEL=="event*", ATTRS{name}=="*Controller Touchpad", ENV{LIBINPUT_IGNORE_DEVICE}="1"' \
  | sudo tee /etc/udev/rules.d/61-couchmix-pad-touchpad.rules > /dev/null
sudo udevadm control --reload

say "pad LEDs show the player number"
# The launcher writes each pad's player LEDs (and a DualShock 4's lightbar)
# from its slot. The kernel creates the LED files root-only.
cat <<'RULES' | sudo tee /etc/udev/rules.d/62-couchmix-pad-leds.rules > /dev/null
SUBSYSTEM=="leds", KERNEL=="*:player-*", RUN+="/bin/chgrp input /sys%p/brightness", RUN+="/bin/chmod g+w /sys%p/brightness"
SUBSYSTEM=="leds", KERNEL=="input*:red|input*:green|input*:blue", RUN+="/bin/chgrp input /sys%p/brightness", RUN+="/bin/chmod g+w /sys%p/brightness"
RULES
sudo udevadm control --reload

say "Switch pads' rumble through hidraw"
# hid-nintendo holds each rumble packet back until three input reports have
# come 8-17 ms apart. The 8BitDo's come four at a time every 40 ms, so every
# packet waits ~5 s (MILESTONE_013). The runner writes these pads' rumble
# report to their hidraw node itself, and hidraw nodes are root-only. With the
# same access SDL would drive such a pad with its own HIDAPI driver, which is
# one more reason the supervisor and couchmix-input set SDL_JOYSTICK_HIDAPI=0.
echo 'SUBSYSTEM=="hidraw", KERNELS=="0005:057E:*|0003:057E:*", GROUP="input", MODE="0660"' \
  | sudo tee /etc/udev/rules.d/63-couchmix-switch-hidraw.rules > /dev/null
sudo udevadm control --reload
sudo udevadm trigger --action=change --subsystem-match=hidraw 2>/dev/null || true

say "Wi-Fi from the controller (polkit)"
# Milestone 018: couchmix-system joins, changes and forgets Wi-Fi through
# NetworkManager (nmcli) as the console's user, from its user service, with
# no password. NetworkManager's own polkit policy and Debian's rule (sudo and
# netdev groups) already allow it for the user of an active local session,
# and the user manager counts as one today. This rule allows it outright for
# this user, whatever logind makes of the session, and for these three
# actions only:
#   settings.modify.system  add, change and delete system connections
#   network-control         bring connections up and down
#   wifi.scan               ask for a Wi-Fi scan
# Not turning Wi-Fi or networking off, the hostname, global DNS, sleep, or
# anything outside NetworkManager. polkit picks the file up by itself.
# Undo: sudo rm /etc/polkit-1/rules.d/50-couchmix-network.rules
rules=/etc/polkit-1/rules.d/50-couchmix-network.rules
tmp=$(mktemp)
cat > "$tmp" <<RULES
// Made by couchmix-spike/pi/setup.sh (milestone 018): $USER, the console's
// user, may join, change and forget Wi-Fi networks through NetworkManager
// without a password, so couchmix-system can do it from the controller.
polkit.addRule(function(action, subject) {
    if (subject.user == "$USER" &&
        (action.id == "org.freedesktop.NetworkManager.settings.modify.system" ||
         action.id == "org.freedesktop.NetworkManager.network-control" ||
         action.id == "org.freedesktop.NetworkManager.wifi.scan")) {
        return polkit.Result.YES;
    }
});
RULES
if ! sudo cmp -s "$tmp" "$rules"; then
  sudo install -o root -g polkitd -m 640 "$tmp" "$rules"
  echo "installed $rules"
fi
rm -f "$tmp"

say "developer mode (on for good here)"
# Milestone 020: every console runs one image, with SSH off and no sudo for
# its user, and developer mode turns both on and off (couchmix-system's
# devmode.py, through the root helper couchmix_system/devhelper.py, which a
# polkit rule lets this user start). A console set up by this script is a
# dev console: install.sh marks it before anything else, so developer mode
# reads as on, the helper leaves this SSH and sudo as they are, and off is
# refused, from the controller or anywhere. Installing it changes nothing
# of SSH or sudo. Undo the mark only on purpose, by hand:
#   sudo rm /etc/couchmix/devmode-setup-sh
if [ -f "$HOME/couchmix-system/devmode/install.sh" ]; then
  sudo sh "$HOME/couchmix-system/devmode/install.sh" "$USER" --setup-sh
else
  echo "WARNING: no ~/couchmix-system/devmode: developer mode isn't installed"
fi

say "Wi-Fi power saving off"
# On 2026-10-07 the console dropped off the home network for over an hour
# with its screen off: Wi-Fi stayed associated and NetworkManager saw
# nothing, the Pi still reached out, but nothing on the network could reach
# it (no ping, ssh or mDNS) until it joined again. The CYW43455's power
# saving with a mesh router is the likely cause, and a console on mains
# power gains nothing from it. NetworkManager applies this to every Wi-Fi
# connection as it comes up; iw turns it off on the one up now.
# Undo: sudo rm /etc/NetworkManager/conf.d/50-couchmix-wifi-powersave.conf
conf=/etc/NetworkManager/conf.d/50-couchmix-wifi-powersave.conf
tmp=$(mktemp)
cat > "$tmp" <<CONF
# Made by couchmix-spike/pi/setup.sh: no Wi-Fi power saving (2 = disable).
[connection]
wifi.powersave = 2
CONF
if ! sudo cmp -s "$tmp" "$conf"; then
  sudo install -o root -g root -m 644 "$tmp" "$conf"
  sudo nmcli general reload conf
  echo "installed $conf"
fi
rm -f "$tmp"
if [ -e /sys/class/net/wlan0 ]; then
  sudo /usr/sbin/iw dev wlan0 set power_save off
fi

say "a pad's link supervision timeout (couchmix-lsto)"
# couchmix-bt sets each gamepad's link supervision timeout to 5 s once it
# connects (milestone 015): Linux leaves the spec's 20 s, and a pad that
# went silent (pairing mode, off, out of range) stayed connected that long.
# HCI Write Link Supervision Timeout from a raw socket needs CAP_NET_RAW,
# and a user unit can't grant one (AmbientCapabilities= fails with
# 218/CAPABILITIES), so this helper carries it as a file capability: root's
# and this user's group's only, and it does only that. setcap is in
# libcap2-bin, which isn't installed, so python writes the capability's
# xattr (VFS_CAP_REVISION_2, effective, permitted cap_net_raw = 13). Undo:
#   sudo rm /usr/local/libexec/couchmix-lsto
lsto=/usr/local/libexec/couchmix-lsto
# Up to date means the same build, root:<group> 0750, and exactly that
# capability: anything else is installed again. If it doesn't build,
# couchmix-bt carries on without it (pads keep the 20 s).
lsto_ok() {
  [ "$(stat -c '%U:%G %a' "$lsto" 2>/dev/null)" = "root:$(id -gn) 750" ] &&
    sudo python3 -c 'import os, struct, sys; sys.exit(os.getxattr(sys.argv[1], "security.capability") != struct.pack("<5I", 0x02000001, 1 << 13, 0, 0, 0))' "$lsto" 2>/dev/null
}
tmp=$(mktemp)
if gcc -O2 -Wall -Wextra -o "$tmp" "$SPIKE/bt/couchmix_lsto.c"; then
  if ! cmp -s "$tmp" "$lsto" || ! lsto_ok; then
    # install replaces the file, and its chown would clear a capability
    # anyway: the capability goes on last.
    sudo install -D -o root -g "$(id -gn)" -m 750 "$tmp" "$lsto"
    sudo python3 -c 'import os, struct, sys; os.setxattr(sys.argv[1], "security.capability", struct.pack("<5I", 0x02000001, 1 << 13, 0, 0, 0))' "$lsto"
    echo "installed $lsto with cap_net_raw"
  else
    echo "up to date"
  fi
  # Whether it may write, as this user, with no pad needed.
  "$lsto" --check || echo "WARNING: couchmix-lsto can't set a pad's link supervision timeout"
else
  echo "WARNING: couchmix-lsto didn't build: pads keep the 20 s link supervision timeout"
fi
rm -f "$tmp"

say "uhid and hid-tools for the bench's fake Bluetooth pads"
# fake_pads.py makes DualShock 4 and DualSense pads out of uhid, which the
# real hid-playstation driver binds to. /dev/uhid is root-only by default.
echo 'KERNEL=="uhid", GROUP="input", MODE="0660"' \
  | sudo tee /etc/udev/rules.d/60-couchmix-uhid.rules > /dev/null
sudo udevadm control --reload
sudo udevadm trigger /dev/uhid 2>/dev/null || true
# hid-tools is only on PyPI. The venv sees the system packages (evdev).
if [ ! -x "$CM/venv/bin/python" ]; then
  python3 -m venv --system-site-packages "$CM/venv"
fi
"$CM/venv/bin/pip" install -q hid-tools==0.12 pyudev

say "hardware watchdog (reboots if the whole system locks up, e.g. a GPU hang)"
sudo mkdir -p /etc/systemd/system.conf.d
printf '[Manager]\nRuntimeWatchdogSec=15s\n' | sudo tee /etc/systemd/system.conf.d/couchmix-watchdog.conf > /dev/null

say "launcher (Qt Quick)"
# The launcher is the repo's launcher/, which deploy.sh copies to
# ~/couchmix-launcher. Its install-pi.sh installs PySide6 and puts its unit
# in place of pi/systemd/couchmix-launcher.service, the pygame stand-in's,
# which stays the fallback:
#   bash ~/couchmix-launcher/install-pi.sh --standin
if [ -f "$HOME/couchmix-launcher/install-pi.sh" ]; then
  bash "$HOME/couchmix-launcher/install-pi.sh"
else
  echo "no ~/couchmix-launcher: the stand-in launcher stays"
fi

say "services on the new code"
# The launcher's install restarts it. The others run the code they started
# with until they're restarted, so a deploy changed nothing in them until
# the next boot: on 2026-10-07 the supervisor still had the day before's
# 256 MiB cart cap after a deploy that raised it. A game that's running is
# ended. try-restart leaves a stopped service stopped.
systemctl --user try-restart couchmix-system.service couchmix-bt.service couchmix-input.service \
  couchmix-supervisor.service
for u in couchmix-system couchmix-bt couchmix-input couchmix-supervisor; do
  echo "$u: $(systemctl --user is-active "$u.service")"
done

say "done"
if [ "$need_reboot" = 1 ]; then
  echo "REBOOT NEEDED: sudo reboot"
else
  echo "no reboot needed; if labwc isn't running yet: sudo systemctl restart getty@tty1"
fi
