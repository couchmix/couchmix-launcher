#!/bin/bash
# Makes the base OS (Raspberry Pi OS Lite on pi5, Armbian Debian trixie on
# rock5c) into a Couchmix Launcher console for a household: runs in the
# image's arm64 chroot, as root (image/inside.sh), with the checkout at
# $CM_REPO. The console's own steps are setup.sh's (console/pi/steps, in
# image mode); what's here is only the image's: its user, Couchmix's code,
# SSH off and no sudo, the first-boot unit, the first-time setup's marker,
# the time zone's never-chosen marker, base bloat out, and leaving
# nothing behind (caches, seed files, per-device state).
set -euo pipefail
: "${CM_REPO:?}" "${CM_REVISION:?}" "${CM_IMAGE_NAME:?}"
if ! ischroot; then
  echo "customize.sh runs in the image's chroot (image/build.sh), never on a console" >&2
  exit 1
fi
export DEBIAN_FRONTEND=noninteractive
BOARD=${BOARD:-pi5}
BOOT_MNT=${BOOT_MNT:-/boot/firmware}
export CM_BOARD=$BOARD
CM_USER=couchmix
RECORD=/var/lib/couchmix-image   # image/inside.sh moves it to the output

say() { printf '\n== %s\n' "$*"; }

say "the console's user: $CM_USER ($BOARD)"
systemctl set-default multi-user.target
if [ "$BOARD" = pi5 ]; then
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
  # away from games on 2 GB ROCK 5C boards. Clear the overrides, lock root (as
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
    armbian-ramlog.service rsetup-config-firstboot.service 2> /dev/null || true
  systemctl mask armbian-firstrun.service armbian-ramlog.service
  old_user=$(awk -F: '$3 == 1000 { print $1 }' /etc/passwd)
  if [ -n "$old_user" ] && [ "$old_user" != "$CM_USER" ]; then
    userdel -r "$old_user"
  fi
  if ! id -u "$CM_USER" > /dev/null 2>&1; then
    useradd -m -u 1000 -s /bin/bash "$CM_USER"
  fi
  usermod -p '!' -s /bin/bash "$CM_USER"
  rm -f /etc/sudoers.d/radxa /etc/sudoers.d/90-armbian-user
fi
# No sudo: the steps below run as root here, and on the console root work
# goes through polkit, a capability or a narrow root helper. Developer mode
# (step_devmode) gives sudo back while it's on. Not adm either: the system's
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
# without root (docs/MILESTONE_020.md, the image's layout). The excludes
# are deploy.sh's (image/tests checks they stay the same).
rsync -a --exclude results/ --exclude 'carts/thirdparty/' --exclude '__pycache__/' \
  --exclude 'runner/couchmix-shim.so' --exclude 'runner/tests/walls/' --exclude 'runner/tests/*-stub.so' \
  --exclude 'runner/tests/shim*_test' --exclude 'runner/tests/local/' \
  --exclude 'runner/tests/toplevel/' \
  "$CM_REPO/console/" "$CM_HOME/couchmix-console/"
rsync -a --exclude results/ --exclude '__pycache__/' "$CM_REPO/launcher/" "$CM_HOME/couchmix-launcher/"
rsync -a --exclude '__pycache__/' "$CM_REPO/system/" "$CM_HOME/couchmix-system/"
for d in couchmix-console couchmix-launcher couchmix-system; do
  echo "$CM_REVISION" > "$CM_HOME/$d/REVISION"
done

say "up to date"
if [ -f /boot/armbianEnv.txt ]; then
  cp -a /boot/armbianEnv.txt /tmp/armbianEnv.txt.before-upgrade
fi
if [ "$BOARD" = rock5c ]; then
  # Keep the SHA-256-pinned Armbian vendor kernel, DTB overlays, U-Boot,
  # prebuilt DKMS Wi-Fi/BT modules and Armbian's rolling configng package
  # frozen across Debian userland upgrades (upgrading linux-image +
  # linux-headers together in a chroot removes the prebuilt DKMS .ko modules
  # before linux-headers finishes rebuilding scripts, and configng's trunk
  # armbian-config .deb rolls out from under CDN-cached Packages indexes).
  hold_pkgs=()
  for p in linux-image-vendor-rk35xx linux-dtb-vendor-rk35xx linux-headers-vendor-rk35xx \
      linux-u-boot-rock-5c-vendor armbian-bsp-cli-rock-5c-vendor armbian-firmware \
      armbian-config aic8800-firmware aic8800-usb-dkms v4l2loopback-dkms; do
    if dpkg-query -W -f '${db:Status-Abbrev}' "$p" 2> /dev/null | grep -q '^ii'; then
      hold_pkgs+=("$p")
    fi
  done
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
if [ "$BOARD" = pi5 ]; then
  say "rpi-connect-lite out, with what only it brought"
  # Raspberry Pi Connect's remote shell comes with Raspberry Pi OS Lite, not
  # signed in and not enabled. A household's console has no use for a way in
  # from Raspberry Pi's servers (decided 2026-10-08): it goes, and what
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
# (pi/steps/dev.sh: test carts, the bench's extras, restarting services).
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
step_game_network
step_labwc_session
step_user_units
step_input_group
step_pad_touchpads
step_virtual_pads
step_pad_leds
step_switch_hidraw
step_no_audio_capture
step_wifi_polkit
step_timezone_polkit
step_wifi_country_helper
step_devmode
step_wifi_powersave
step_lsto
step_watchdog
step_launcher

if [ "$BOARD" = rock5c ]; then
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
REVISION=$CM_REVISION
RUNTIME=couchmix-1
BASE=${BASE_URL:-}
BASE_SHA256=${BASE_SHA256:-}
EOF
cat /etc/couchmix-release

say "the first-time setup on the first boot"
# Milestone 018: couchmix-system runs it while this marker is there, and
# the launcher has it removed at the end.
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

if [ "$BOARD" = pi5 ]; then
  say "Raspberry Pi Imager's OS customisation ignored"
  # The card is flashed with no OS customisation (image/README.md). Imager 2
  # writes none for a custom image, but Imager 1 can (its remembered settings
  # are one click): a firstrun.sh on the boot partition, run as root at boot
  # through systemd.run= on cmdline.txt, renames the user (and with it drops
  # the autologin), turns SSH on, sets passwords and Wi-Fi. This unit, early
  # in that boot, takes it off cmdline.txt, deletes it unrun (it may hold a
  # password hash and a Wi-Fi password, on a partition everyone can read) and
  # boots again into the console as it was made.
  install -m 755 "$CM_REPO/image/firstboot/couchmix-no-firstrun" /usr/local/libexec/couchmix-no-firstrun
  install -m 644 "$CM_REPO/image/firstboot/couchmix-no-firstrun.service" /etc/systemd/system/couchmix-no-firstrun.service
  systemctl enable couchmix-no-firstrun.service
fi

say "SSH off"
# Off in the console image until developer mode turns it on. On Raspberry Pi
# OS, sshswitch would turn it on for a file named ssh on the boot partition.
systemctl disable ssh.service ssh.socket 2> /dev/null || true
if [ "$BOARD" = pi5 ]; then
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
# announce (MILESTONE_020, the Wi-Fi country).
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
# What autoremove keeps because something installed suggests it (git, which
# libdpkg-perl suggests) goes too, if taking it takes nothing else.
build_pkgs=("${PKGS_BUILD[@]}")
if [ "$BOARD" = rock5c ]; then
  build_pkgs+=("${PKGS_BUILD_ROCK5C[@]}")
fi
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
if [ "$BOARD" = rock5c ]; then
  # Drop build-only headers/pkgconfig/static libs from the private RKMPP/RGA
  # prefix while keeping all runtime .so libraries in /usr/lib/couchmix/runtimes/lib.
  rm -rf /usr/lib/couchmix/runtimes/include /usr/lib/couchmix/runtimes/lib/pkgconfig \
    /usr/lib/couchmix/runtimes/share
  find /usr/lib/couchmix/runtimes/lib -maxdepth 1 -name '*.a' -delete 2> /dev/null || true
fi
if ldd "$CM/lib/couchmix-shim.so" | grep 'not found'; then
  echo "the shim is missing libraries" >&2
  exit 1
fi
for rt_bin in /usr/lib/couchmix/runtimes/couchmix-libretro \
              /usr/lib/couchmix/runtimes/couchmix-tic80 \
              /usr/lib/couchmix/runtimes/couchmix-love \
              /usr/lib/couchmix/runtimes/couchmix-web \
              /usr/lib/couchmix/runtimes/couchmix-moonlight \
              /usr/lib/couchmix/runtimes/bin/tic80 \
              /usr/lib/couchmix/runtimes/bin/moonlight-qt; do
  if [ ! -x "$rt_bin" ]; then
    echo "missing built-in runtime binary: $rt_bin" >&2
    exit 1
  fi
  if ldd "$rt_bin" | grep 'not found'; then
    echo "built-in runtime is missing libraries: $rt_bin" >&2
    exit 1
  fi
done
if ! ldd /usr/lib/couchmix/runtimes/couchmix-web | grep -q 'libWPEWebKit-2\.0'; then
  echo "couchmix-web was built without WPE WebKit support (stub binary)" >&2
  exit 1
fi
if [ "$BOARD" = rock5c ]; then
  for rk_lib in librockchip_mpp librga libavcodec libavutil libswscale; do
    shopt -s nullglob
    matches=(/usr/lib/couchmix/runtimes/lib/"${rk_lib}".so*)
    shopt -u nullglob
    if [ ${#matches[@]} -eq 0 ]; then
      echo "missing ROCK 5C hardware decode library: /usr/lib/couchmix/runtimes/lib/${rk_lib}.so*" >&2
      exit 1
    fi
    if ldd "${matches[0]}" | grep 'not found'; then
      echo "ROCK 5C hardware decode library is missing dependencies: ${matches[0]}" >&2
      exit 1
    fi
  done
  if ! ldd /usr/lib/couchmix/runtimes/bin/moonlight-qt | grep -q '/usr/lib/couchmix/runtimes/lib/libavcodec'; then
    echo "moonlight-qt on rock5c is not linked against /usr/lib/couchmix/runtimes/lib/libavcodec" >&2
    exit 1
  fi
  if [ -f /boot/armbianEnv.txt ]; then
    cma_count=$(awk -F= '$1 == "extraargs" { print substr($0, 11) }' /boot/armbianEnv.txt | tr ' ' '\n' | grep -c '^cma=[0-9]\+M$' || true)
    if [ "$cma_count" -ne 1 ]; then
      echo "armbianEnv.txt must contain exactly one cma=<N>M token in extraargs (found $cma_count)" >&2
      exit 1
    fi
  fi
fi

say "records"
mkdir -p "$RECORD"
mv "$BUILD_ONLY_LIST" "$RECORD/build-only-packages.txt"
dpkg-query -W -f '${db:Status-Abbrev}\t${Package}\t${Version}\t${Architecture}\n' \
  | awk -F'\t' '$1 ~ /^[hi]i/ { print $2 "\t" $3 "\t" $4 }' > "$RECORD/packages.tsv"
echo "$(wc -l < "$RECORD/packages.tsv") packages"
# GPLv3/LGPL/Apache source-offer records (docs/MILESTONE_023.md): verify every
# compiled runtime component recorded its pinned commit and license, then write
# a consolidated TSV both into /usr/share/doc/couchmix/ and $RECORD/.
SOURCE_OFFERS_DIR=/usr/share/doc/couchmix/source-offers
req_offers=(moonlight-qt)
if [ "$BOARD" = rock5c ]; then
  req_offers+=(mpp librga ffmpeg-rockchip)
fi
for comp in "${req_offers[@]}"; do
  if [ ! -f "$SOURCE_OFFERS_DIR/$comp.txt" ]; then
    echo "missing GPL/LGPL source-offer metadata: $SOURCE_OFFERS_DIR/$comp.txt" >&2
    exit 1
  fi
done
{
  printf 'component\tlicense\trepo\tref\tcommit\tinstall_path\n'
  for offer in "$SOURCE_OFFERS_DIR"/*.txt; do
    [ -f "$offer" ] || continue
    c_comp=$(sed -n 's/^COMPONENT=//p' "$offer" | head -n 1)
    c_lic=$(sed -n 's/^LICENSE=//p' "$offer" | head -n 1)
    c_repo=$(sed -n 's/^REPO=//p' "$offer" | head -n 1)
    c_ref=$(sed -n 's/^REF=//p' "$offer" | head -n 1)
    c_commit=$(sed -n 's/^COMMIT=//p' "$offer" | head -n 1)
    c_path=$(sed -n 's/^INSTALL_PATH=//p' "$offer" | head -n 1)
    printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$c_comp" "$c_lic" "$c_repo" "$c_ref" "$c_commit" "$c_path"
  done
} > /usr/share/doc/couchmix/source-offers.tsv
chmod 644 /usr/share/doc/couchmix/source-offers.tsv
cp -a /usr/share/doc/couchmix/source-offers.tsv "$RECORD/source-offers.tsv"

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
say "done"
