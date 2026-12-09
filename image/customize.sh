#!/bin/bash
# Makes the base OS (Raspberry Pi OS Lite in the rpi family, Armbian Debian
# trixie in armbian-rk3588) into a Couchmix Launcher console for a
# household: runs in the
# image's arm64 chroot, as root (image/inside.sh), with the checkout at
# $CM_REPO. The console's own steps are setup.sh's (console/pi/steps, in
# image mode); what's here is only the image's: its user, Couchmix's code,
# SSH off and no sudo, the first-boot unit, the boot partition's marker
# (couchmix-boot.txt), the first-time setup's marker, the time zone's
# never-chosen marker, base bloat out, and leaving
# nothing behind (caches, seed files, per-device state).
set -euo pipefail
: "${CM_REPO:?}" "${CM_REVISION:?}" "${CM_IMAGE_NAME:?}" "${BOARD:?}" "${BOARD_FAMILY:?}"
if ! ischroot; then
  echo "customize.sh runs in the image's chroot (image/build.sh), never on a console" >&2
  exit 1
fi
if [ "$(dpkg --print-architecture)" != arm64 ]; then
  echo "Expected an arm64 base image for $BOARD" >&2
  exit 1
fi
export DEBIAN_FRONTEND=noninteractive
BOOT_MNT=${BOOT_MNT:-/boot/firmware}
# Where the card's files go: the boot partition, or on a board whose boot
# partition a computer can't read (armbian-rk3588) the image's own FAT
# partition, COUCHMIX, which inside.sh made (image/card-part.sh) and mounts
# here; CARD_PARTUUID is its partition GUID, for fstab.
CARD_MNT=${CARD_MNT:-$BOOT_MNT}
CARD_PARTUUID=${CARD_PARTUUID:-}
export CM_BOARD=$BOARD
CM_USER=couchmix
RECORD=/var/lib/couchmix-image   # image/inside.sh moves it to the output

say() { printf '\n== %s\n' "$*"; }

if [ "${COUCHMIX_AB_UPDATES:-0}" = 1 ]; then
  apt-get update -qq
  apt-get install -y -qq --no-install-recommends zstd
fi

say "the console's user: $CM_USER ($BOARD, $BOARD_FAMILY)"
systemctl set-default multi-user.target
if [ "$BOARD_FAMILY" = rpi ]; then
  # Raspberry Pi OS ships a placeholder user (pi, uid 1000, no login) for its
  # first-boot wizard to rename. userconf renames it, as a userconf.txt on the
  # boot partition would, and turns the wizard off (cancel-rename). It has no
  # password, so there's no password login anywhere; the console logs in on
  # tty1 by itself. The default target first, so cancel-rename takes the
  # console's branch.
  /usr/lib/userconf-pi/userconf "$CM_USER" ""
else
  # Armbian prompts interactively on tty1/serial while /root/.not_logged_in_yet
  # is present (armbian-firstrun / armbian-firstlogin), autologging in root via
  # getty@.service.d and serial-getty@.service.d override.conf and shipping a
  # default root password; armbian-ramlog puts /var/log in RAM, taking memory
  # away from games on 2 GB boards. Clear the overrides, lock root (as
  # Raspberry Pi OS does), and turn both services off.
  rm -f /root/.not_logged_in_yet \
    /etc/systemd/system/getty@.service.d/override.conf \
    /etc/systemd/system/serial-getty@.service.d/override.conf
  rmdir /etc/systemd/system/getty@.service.d /etc/systemd/system/serial-getty@.service.d 2> /dev/null || true
  usermod -p '!' root
  if [ -f /etc/default/armbian-ramlog ]; then
    sed -i 's/^ENABLED=.*/ENABLED=false/' /etc/default/armbian-ramlog
  fi
  systemctl disable armbian-firstrun.service armbian-firstrun-config.service \
    armbian-ramlog.service 2> /dev/null || true
  systemctl mask armbian-firstrun.service armbian-ramlog.service
  old_user=$(awk -F: '$3 == 1000 { print $1 }' /etc/passwd)
  if [ -n "$old_user" ] && [ "$old_user" != "$CM_USER" ]; then
    userdel -r "$old_user"
  fi
  if ! id -u "$CM_USER" > /dev/null 2>&1; then
    useradd -m -u 1000 -s /bin/bash "$CM_USER"
  fi
  usermod -p '!' -s /bin/bash "$CM_USER"
  rm -f /etc/sudoers.d/90-armbian-user
fi
# No sudo: the steps below run as root here, and on the console root work
# goes through polkit, a capability or a narrow root helper. Developer mode's
# system access (step_devmode; only from the card) gives sudo back while it's
# on. Not adm either: the system's
# logs aren't the console's business.
for g in sudo adm; do
  if id -nG "$CM_USER" | grep -qw "$g"; then
    gpasswd -d "$CM_USER" "$g"
  fi
done
CM_HOME=$(getent passwd "$CM_USER" | cut -d: -f6)
old_host=$(tr -d ' \t\r\n' < /etc/hostname 2> /dev/null || true)
echo couchmix > /etc/hostname
sed -i 's/\braspberrypi\b/couchmix/g; s/\brock-5c\b/couchmix/g' /etc/hosts
if [ -n "$old_host" ] && [ "$old_host" != localhost ] && [ "$old_host" != couchmix ]; then
  sed -i "s/\b$old_host\b/couchmix/g" /etc/hosts
fi
grep -q '^127\.0\.1\.1\b' /etc/hosts || printf '127.0.1.1\tcouchmix\n' >> /etc/hosts
id "$CM_USER"

say "Couchmix's code, as console/pi/deploy.sh lays it out"
# The user's own, beside its state in ~/couchmix, so it can be replaced
# without root. The excludes
# are deploy.sh's (image/tests checks they stay the same).
rsync -a --exclude results/ --exclude '__pycache__/' \
  --exclude tests/ --exclude sim/ --exclude /bench/ --exclude /carts/ \
  --exclude 'test_*.py' --exclude /bt/Dockerfile.test --exclude /bt/run-tests.sh \
  --exclude 'runner/couchmix-shim.so' --exclude 'runner/couchmix-wlproxy' --exclude 'runner/couchmix-audio-fader' --exclude 'runner/libVkLayer_couchmix_vram.so' \
  "$CM_REPO/console/" "$CM_HOME/couchmix-console/"
rsync -a --exclude results/ --exclude '__pycache__/' --exclude tests/ "$CM_REPO/launcher/" "$CM_HOME/couchmix-launcher/"
rsync -a --exclude '__pycache__/' --exclude tests/ --exclude sim/ --exclude /pi/ "$CM_REPO/system/" "$CM_HOME/couchmix-system/"
for d in couchmix-console couchmix-launcher couchmix-system; do
  echo "$CM_REVISION" > "$CM_HOME/$d/REVISION"
done

say "up to date"
if [ -f /boot/armbianEnv.txt ]; then
  cp -a /boot/armbianEnv.txt /tmp/armbianEnv.txt.before-upgrade
fi
if [ "$BOARD_FAMILY" = armbian-rk3588 ]; then
  # Keep the SHA-256-pinned Armbian vendor kernel, DTB overlays, U-Boot,
  # prebuilt DKMS Wi-Fi/BT modules and Armbian's rolling configng package
  # frozen across Debian userland upgrades (upgrading linux-image +
  # linux-headers together in a chroot removes the prebuilt DKMS .ko modules
  # before linux-headers finishes rebuilding scripts, and configng's trunk
  # armbian-config .deb rolls out from under CDN-cached Packages indexes).
  hold_pkgs=()
  while IFS= read -r p; do
    [ -n "$p" ] && hold_pkgs+=("$p")
  done < <(dpkg-query -W -f '${db:Status-Abbrev}\t${Package}\n' 2> /dev/null | awk -F'\t' '
    $1 ~ /^ii/ {
      p = $2
      if (p == "linux-image-vendor-rk35xx" || p == "linux-dtb-vendor-rk35xx" ||
          p == "linux-headers-vendor-rk35xx" || p == "armbian-firmware" ||
          p == "armbian-config" || p == "aic8800-firmware" ||
          p ~ /^linux-u-boot-.*-vendor$/ || p ~ /^armbian-bsp-cli-.*-vendor$/ ||
          p ~ /-dkms$/) print p
    }
  ')
  if [ ${#hold_pkgs[@]} -gt 0 ]; then
    apt-mark hold "${hold_pkgs[@]}"
  fi
  rm -f /etc/apt/sources.list.d/*configng* /etc/apt/sources.list.d/*armbian-config*
fi
apt-get update -qq
apt-get full-upgrade -y -qq
if [ -f /tmp/armbianEnv.txt.before-upgrade ]; then
  cp -a /tmp/armbianEnv.txt.before-upgrade /boot/armbianEnv.txt
  rm -f /tmp/armbianEnv.txt.before-upgrade
fi

mkdir -p "$RECORD"
if [ "$BOARD_FAMILY" = rpi ]; then
  say "rpi-connect-lite out, with what only it brought"
  # Raspberry Pi Connect's remote shell comes with Raspberry Pi OS Lite, not
  # signed in and not enabled. A household's console has no use for a way in
  # from Raspberry Pi's servers: it goes, and what
  # apt would leave behind that only it needed. Nothing else may go with it.
  takes=$(apt-get -s purge rpi-connect-lite | awk '$1 == "Purg" { print $2 }')
  if [ "$takes" != rpi-connect-lite ]; then
    echo "purging rpi-connect-lite would take: $(echo $takes)" >&2
    exit 1
  fi
  unneeded() { apt-get -s autoremove | awk '$1 == "Remv" { print $2 }' | sort; }
  before=$(unneeded)
  apt-get purge -y -qq rpi-connect-lite
  only=$(comm -13 <(echo "$before") <(unneeded) | grep . || true)
  if [ -n "$only" ]; then
    # shellcheck disable=SC2086 # package names, one word each
    apt-get purge -y -qq $only
  fi
  printf '%s\n' rpi-connect-lite $only > "$RECORD/removed-from-base.txt"
  echo "removed: rpi-connect-lite $(echo $only)"
else
  : > "$RECORD/removed-from-base.txt"
fi

# setup.sh's steps, in its order, without the development console's own
# (pi/steps/dev.sh: restarting services).
STEPS="$CM_HOME/couchmix-console/pi/steps"
CM_MODE=image
. "$STEPS/lib.sh"
for f in packages boot runner session devices network time helpers; do
  . "$STEPS/$f.sh"
done
cd "$CM_HOME"
step_packages
step_memory_cgroup
step_console_mode
step_boot_time
step_runner
step_hardware_check
step_labwc_session
step_user_units
step_input_group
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
step_lsto
step_watchdog
step_launcher

if [ "$BOARD_FAMILY" = armbian-rk3588 ]; then
  say "NetworkManager, Bluetooth and mDNS services (replacing Armbian minimal's networkd)"
  rm -f /etc/netplan/*.yaml
  systemctl disable systemd-networkd.service systemd-networkd.socket \
    systemd-networkd-wait-online.service wpa_supplicant.service \
    systemd-resolved.service armbian-resize-filesystem.service 2> /dev/null || true
  rm -f /etc/systemd/system/dbus-org.freedesktop.network1.service \
    /etc/systemd/system/dbus-org.freedesktop.resolve1.service
  systemctl enable NetworkManager.service bluetooth.service avahi-daemon.service
fi

say "what the image is"
cat > /etc/couchmix-release <<EOF
# The Couchmix Launcher image this console was made from (image/build.sh).
IMAGE=$CM_IMAGE_NAME
BOARD=$BOARD
BOARD_FAMILY=$BOARD_FAMILY
REVISION=$CM_REVISION
BASE=${BASE_URL:-}
BASE_SHA256=${BASE_SHA256:-}
EOF
cat /etc/couchmix-release

say "the boot partition's marker, in $CARD_MNT"
# Neither base OS says Couchmix anywhere on its boot partition: this does,
# so the dev kit's couchmix prepare-card can tell a Couchmix card's boot
# partition from any other mounted on a computer. Its first line is the
# marker, exactly. The files it lists are developer mode's helper's
# (system/couchmix_system/devhelper.py), each taken once at boot.
if [ -n "$CARD_PARTUUID" ]; then
  # The card's own partition, mounted before developer mode's boot unit
  # reads it. nofail and a short wait: a console whose partition is gone
  # still boots, without the card's files. Root's alone: a pairing secret
  # passes through it.
  mountpoint -q "$CARD_MNT" || { echo "the card's partition isn't mounted at $CARD_MNT" >&2; exit 1; }
  sed -i "\\|[[:space:]]$CARD_MNT[[:space:]]|d" /etc/fstab
  printf 'PARTUUID=%s %s vfat %s 0 2\n' "${CARD_PARTUUID,,}" "$CARD_MNT" \
    defaults,nofail,noatime,umask=0077,x-systemd.device-timeout=10s,x-systemd.before=couchmix-firstboot.service,x-systemd.before=couchmix-devmode-boot.service \
    >> /etc/fstab
  grep "[[:space:]]$CARD_MNT[[:space:]]" /etc/fstab
fi
cat > "$CARD_MNT/couchmix-boot.txt" <<'EOF'
couchmix-boot 1
This is a Couchmix console's boot partition. Leave this file here: the
Couchmix dev kit ("couchmix prepare-card") looks for it to find the card.

Files put beside it are read once, the next time the console starts:
  couchmix-dev.pub      a computer's public key, for SSH (developer mode)
  couchmix-dev.secret   the dev kit's pairing secret for this card
  couchmix-wifi.json    a Wi-Fi network to join
  couchmix-system-dev   an empty file: system access (sudo) too, for
                        working on Couchmix itself
EOF
head -n 1 "$CARD_MNT/couchmix-boot.txt"

say "the first-time setup on the first boot"
# couchmix-system runs it while this marker is there, and the launcher
# has it removed at the end.
echo "a new console ($CM_IMAGE_NAME)" > "$CM/first-setup"

say "the time zone, never chosen"
# The base OS's zone (Europe/London on Raspberry Pi OS, Etc/UTC on Armbian)
# until the console is first online:
# while this marker is there, couchmix-system looks the zone up then, once
# (one HTTPS request; system/couchmix_system/timezone.py), sets it and
# takes the marker away. A zone chosen in Settings takes it away too.
# setup.sh writes none: a console set up from a computer keeps its own.
echo "never chosen ($CM_IMAGE_NAME): looked up once the console is online" > "$CM/time-zone-auto"

say "the first-boot unit"
install -m 755 "$CM_REPO/image/firstboot/couchmix-firstboot" /usr/local/libexec/couchmix-firstboot
sed "s/@USER@/$CM_USER/" "$CM_REPO/image/firstboot/couchmix-firstboot.service" \
  > /etc/systemd/system/couchmix-firstboot.service
systemctl enable couchmix-firstboot.service


say "SSH off"
# Off in the console image until developer mode turns it on. On Raspberry Pi
# OS, sshswitch would turn it on for a file named ssh on the boot partition.
systemctl disable ssh.service ssh.socket 2> /dev/null || true
if [ "$BOARD_FAMILY" = rpi ]; then
  systemctl mask sshswitch.service
fi

say "the first boot enables nothing by preset"
# On its first boot (machine-id "uninitialized") systemd enables every unit
# its presets allow, and Debian's allow anything they don't name. Booting
# the image in a container (image/test-firstboot.sh) turned on ssh.service
# and ssh.socket, userconfig.service (the rename wizard, on tty8) and
# systemd-networkd beside NetworkManager that way. What's enabled when the
# image is built is what the console runs.
mkdir -p /etc/systemd/system-preset
cat > /etc/systemd/system-preset/00-couchmix.preset <<'EOF'
# The Couchmix Launcher image (image/customize.sh): the units enabled when it was
# built are the console's; no others are enabled by preset, on the first
# boot or after.
disable *
EOF

say "Wi-Fi radio on, in the world regulatory domain"
# Raspberry Pi OS keeps NetworkManager's Wi-Fi off until raspi-config sets
# a country. With no country on the kernel command line the radio starts in
# the world domain, and the console takes the country nearby access points
# announce (system/couchmix_system/wificountry.py).
mkdir -p /var/lib/NetworkManager
if [ -f /var/lib/NetworkManager/NetworkManager.state ]; then
  sed -i 's/^WirelessEnabled=false$/WirelessEnabled=true/' /var/lib/NetworkManager/NetworkManager.state
  grep -q '^WirelessEnabled=' /var/lib/NetworkManager/NetworkManager.state \
    || printf 'WirelessEnabled=true\n' >> /var/lib/NetworkManager/NetworkManager.state
else
  printf '[main]\nNetworkingEnabled=true\nWirelessEnabled=true\nWWANEnabled=true\n' \
    > /var/lib/NetworkManager/NetworkManager.state
fi
cat /var/lib/NetworkManager/NetworkManager.state

say "the build's packages out"
# What built the shim (make, gcc, libc6-dev) goes; the runtime's libraries,
# which games take for granted, are installed by name (PKGS_RUNTIME) and stay.
mapfile -t build_only < "$BUILD_ONLY_LIST"
if [ ${#build_only[@]} -gt 0 ]; then
  apt-mark auto "${build_only[@]}" > /dev/null
fi
apt-get autoremove -y -qq --purge
# What autoremove keeps because something installed suggests it goes too,
# if taking it takes nothing else.
build_pkgs=("${PKGS_BUILD[@]}")
leftover=()
for p in "${build_pkgs[@]}"; do
  if grep -qx "$p" "$BUILD_ONLY_LIST" && dpkg-query -W -f '${db:Status-Abbrev}' "$p" 2> /dev/null | grep -q '^ii'; then
    leftover+=("$p")
  fi
done
if [ ${#leftover[@]} -gt 0 ]; then
  takes=$(apt-get -s purge "${leftover[@]}" | awk '$1 == "Purg" { print $2 }' | grep -vxF -f "$BUILD_ONLY_LIST" || true)
  if [ -z "$takes" ]; then
    apt-get purge -y -qq "${leftover[@]}"
    apt-get autoremove -y -qq --purge
  else
    echo "kept ${leftover[*]}: removing them would take $takes"
  fi
fi
test -r "$CM/lib/VkLayer_couchmix_vram.json"
for helper in couchmix-shim.so couchmix-wlproxy couchmix-audio-fader libVkLayer_couchmix_vram.so; do
  deps=$(ldd "$CM/lib/$helper")
  if grep -q 'not found' <<< "$deps"; then
    echo "$helper is missing libraries" >&2
    exit 1
  fi
done

say "records"
mkdir -p "$RECORD"
mv "$BUILD_ONLY_LIST" "$RECORD/build-only-packages.txt"
dpkg-query -W -f '${db:Status-Abbrev}\t${Package}\t${Version}\t${Architecture}\n' \
  | awk -F'\t' '$1 ~ /^[hi]i/ { print $2 "\t" $3 "\t" $4 }' > "$RECORD/packages.tsv"
echo "$(wc -l < "$RECORD/packages.tsv") packages"
say "clean"
apt-get clean
rm -rf /var/lib/apt/lists/* /var/cache/apt/*.bin
rm -f /var/cache/debconf/*-old /var/lib/dpkg/*-old
rm -rf /root/.cache /root/.bash_history "$CM_HOME/.cache" "$CM_HOME/.bash_history" /var/tmp/* /var/tmp/.[!.]* /var/tmp/..?*
find "$CM_HOME" -name __pycache__ -prune -exec rm -rf {} +
# The build's logs, as pi-gen leaves them: empty.
rm -rf /var/log/journal/*
find /var/log -type f -exec truncate -s 0 {} +
# Per-device state, made on the first boot: the machine ID (and with it
# systemd's first boot), SSH host keys, the random seed.
printf 'uninitialized\n' > /etc/machine-id
rm -f /var/lib/dbus/machine-id /etc/ssh/ssh_host_* /var/lib/systemd/random-seed /var/lib/systemd/credential.secret
# No networks: Wi-Fi is the first-time setup's. No Imager or cloud-init
# seeds on the boot partition: cloud-init is off (step_boot_time), and the
# card is flashed with no OS customisation.
rm -f /etc/NetworkManager/system-connections/*
# NetworkManager here is built with netplan: a network joined through it
# is kept as /etc/netplan/90-NM-*.yaml, password and all.
rm -f /etc/netplan/90-NM-*.yaml
# Nor anything another device paired or made: Bluetooth's pairing keys,
# NetworkManager's secret key.
rm -rf /var/lib/bluetooth/* /var/lib/NetworkManager/secret_key
rm -rf /var/lib/cloud/*
for f in user-data meta-data network-config firstrun.sh userconf userconf.txt ssh ssh.txt \
    wpa_supplicant.conf custom.toml armbian_first_run.txt armbian_first_run.txt.template; do
  rm -f "$BOOT_MNT/$f" "/boot/$f" "/boot/firmware/$f"
done
chown -R "$CM_USER:$CM_USER" "$CM_HOME"
ls -la "$CM_HOME" "$CM"
if [ "${COUCHMIX_AB_UPDATES:-0}" = 1 ]; then
  "$CM_REPO/image/ab/install.sh"
  sed -i "s/^REVISION=.*/REVISION=$COUCHMIX_AB_REVISION/" /etc/couchmix-release
fi
say "done"
