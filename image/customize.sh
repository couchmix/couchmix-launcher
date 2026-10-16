#!/bin/bash
# Makes Raspberry Pi OS Lite into a Couchmix console for a household: runs
# in the image's arm64 chroot, as root (image/inside.sh), with the checkout
# at $CM_REPO. The console's own steps are setup.sh's (spike/pi/steps, in
# image mode); what's here is only the image's: its user, Couchmix's code,
# SSH off and no sudo, the first-boot unit, the first-time setup's marker,
# the time zone's never-chosen marker, rpi-connect-lite out, and leaving
# nothing behind (caches, seed files, per-device state).
set -euo pipefail
: "${CM_REPO:?}" "${CM_REVISION:?}" "${CM_IMAGE_NAME:?}"
if ! ischroot; then
  echo "customize.sh runs in the image's chroot (image/build.sh), never on a console" >&2
  exit 1
fi
export DEBIAN_FRONTEND=noninteractive
CM_USER=couchmix
RECORD=/var/lib/couchmix-image   # image/inside.sh moves it to the output

say() { printf '\n== %s\n' "$*"; }

say "the console's user: $CM_USER"
# Raspberry Pi OS ships a placeholder user (pi, uid 1000, no login) for its
# first-boot wizard to rename. userconf renames it, as a userconf.txt on the
# boot partition would, and turns the wizard off (cancel-rename). It has no
# password, so there's no password login anywhere; the console logs in on
# tty1 by itself. The default target first, so cancel-rename takes the
# console's branch.
systemctl set-default multi-user.target
/usr/lib/userconf-pi/userconf "$CM_USER" ""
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
echo couchmix > /etc/hostname
sed -i 's/\braspberrypi\b/couchmix/g' /etc/hosts
id "$CM_USER"

say "Couchmix's code, as spike/pi/deploy.sh lays it out"
# The user's own, beside its state in ~/couchmix, so it can be replaced
# without root (docs/MILESTONE_020.md, the image's layout). The excludes
# are deploy.sh's (image/tests checks they stay the same).
rsync -a --exclude results/ --exclude 'carts/.zig-cache/' --exclude 'carts/zig-out/' \
  --exclude 'carts/thirdparty/' --exclude '__pycache__/' \
  "$CM_REPO/spike/" "$CM_HOME/couchmix-spike/"
rsync -a --exclude results/ --exclude '__pycache__/' "$CM_REPO/launcher/" "$CM_HOME/couchmix-launcher/"
rsync -a --exclude '__pycache__/' "$CM_REPO/system/" "$CM_HOME/couchmix-system/"
for d in couchmix-spike couchmix-launcher couchmix-system; do
  echo "$CM_REVISION" > "$CM_HOME/$d/REVISION"
done

say "the runner's pin, from setup.sh"
eval "$(grep -E '^(LIBNODE_VERSION|LIBNODE_SHA256|WASMCART_NATIVE_REPO|WASMCART_NATIVE_REV)=' "$CM_HOME/couchmix-spike/pi/setup.sh")"
[[ ${WASMCART_NATIVE_REV:-} =~ ^[0-9a-f]{40}$ ]] || { echo "no runner pin in setup.sh" >&2; exit 1; }
[[ ${WASMCART_NATIVE_REPO:-} == https://* && -n ${LIBNODE_VERSION:-} ]] || { echo "no runner repo or libnode in setup.sh" >&2; exit 1; }
[[ ${LIBNODE_SHA256:-} =~ ^[0-9a-f]{64}$ ]] || { echo "no libnode sha256 in setup.sh" >&2; exit 1; }
echo "$WASMCART_NATIVE_REPO at $WASMCART_NATIVE_REV, libnode $LIBNODE_VERSION ($LIBNODE_SHA256)"

say "up to date"
apt-get update -qq
apt-get full-upgrade -y -qq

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
mkdir -p "$RECORD"
printf '%s\n' rpi-connect-lite $only > "$RECORD/removed-from-base.txt"
echo "removed: rpi-connect-lite $(echo $only)"

# setup.sh's steps, in its order, without the development console's own
# (pi/steps/dev.sh: test carts, the bench's extras, restarting services).
STEPS="$CM_HOME/couchmix-spike/pi/steps"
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
step_labwc_session
step_user_units
step_input_group
step_pad_touchpads
step_virtual_pads
step_pad_leds
step_switch_hidraw
step_wifi_polkit
step_timezone_polkit
step_wifi_country_helper
step_devmode
step_wifi_powersave
step_lsto
step_watchdog
step_launcher

say "what the image is"
cat > /etc/couchmix-release <<EOF
# The Couchmix image this console was made from (image/build.sh).
IMAGE=$CM_IMAGE_NAME
REVISION=$CM_REVISION
RUNNER=$WASMCART_NATIVE_REV
LIBNODE=$LIBNODE_VERSION
LIBNODE_SHA256=$LIBNODE_SHA256
BASE=${BASE_URL:-}
BASE_SHA256=${BASE_SHA256:-}
EOF
cat /etc/couchmix-release

say "the first-time setup on the first boot"
# Milestone 018: couchmix-system runs it while this marker is there, and
# the launcher has it removed at the end.
echo "a new console ($CM_IMAGE_NAME)" > "$CM/first-setup"

say "the time zone, never chosen"
# Raspberry Pi OS's (Europe/London) until the console is first online:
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

say "SSH off"
# Off in Raspberry Pi OS until Imager or a file named ssh on the boot
# partition turns it on (sshswitch). Only developer mode turns it on here.
systemctl disable ssh.service ssh.socket
systemctl mask sshswitch.service

say "the first boot enables nothing by preset"
# On its first boot (machine-id "uninitialized") systemd enables every unit
# its presets allow, and Debian's allow anything they don't name. Booting
# the image in a container (image/test-firstboot.sh) turned on ssh.service
# and ssh.socket, userconfig.service (the rename wizard, on tty8) and
# systemd-networkd beside NetworkManager that way. What's enabled when the
# image is built is what the console runs.
mkdir -p /etc/systemd/system-preset
cat > /etc/systemd/system-preset/00-couchmix.preset <<'EOF'
# The Couchmix image (image/customize.sh): the units enabled when it was
# built are the console's; no others are enabled by preset, on the first
# boot or after.
disable *
EOF

say "Wi-Fi radio on, in the world regulatory domain"
# Raspberry Pi OS keeps NetworkManager's Wi-Fi off until raspi-config sets
# a country. With no country in cmdline.txt the radio starts in the world
# domain, and the console takes the country nearby access points announce
# (MILESTONE_020, the Wi-Fi country).
sed -i 's/^WirelessEnabled=false$/WirelessEnabled=true/' /var/lib/NetworkManager/NetworkManager.state
cat /var/lib/NetworkManager/NetworkManager.state

say "the build's packages out, the runner's libraries kept"
runner_libs=$(ldd "$CM/bin/wasmcart-run" | awk '$2 == "=>" && $3 ~ /^\// { print $3 }')
keep=()
for lib in $runner_libs; do
  pkg=
  for p in "$lib" "$(realpath "$lib")" "/usr$lib"; do
    pkg=$(dpkg -S "$p" 2> /dev/null | head -n 1 | cut -d: -f1) && [ -n "$pkg" ] && break
  done
  [ -n "$pkg" ] || { echo "no package has $lib, which the runner needs" >&2; exit 1; }
  keep+=("$pkg")
done
mapfile -t keep < <(printf '%s\n' "${keep[@]}" | sort -u)
echo "the runner's: ${keep[*]}"
mapfile -t build_only < "$BUILD_ONLY_LIST"
if [ ${#build_only[@]} -gt 0 ]; then
  apt-mark auto "${build_only[@]}" > /dev/null
fi
apt-mark manual "${keep[@]}" > /dev/null
apt-get autoremove -y -qq --purge
# What autoremove keeps because something installed suggests it (git, which
# libdpkg-perl suggests) goes too, if taking it takes nothing else.
leftover=()
for p in "${PKGS_BUILD[@]}"; do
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
if ldd "$CM/bin/wasmcart-run" | grep 'not found'; then
  echo "the runner is missing libraries" >&2
  exit 1
fi

say "records"
mkdir -p "$RECORD"
mv "$BUILD_ONLY_LIST" "$RECORD/build-only-packages.txt"
dpkg-query -W -f '${db:Status-Abbrev}\t${Package}\t${Version}\t${Architecture}\n' \
  | awk -F'\t' '$1 ~ /^ii/ { print $2 "\t" $3 "\t" $4 }' > "$RECORD/packages.tsv"
echo "$(wc -l < "$RECORD/packages.tsv") packages"

say "clean"
apt-get clean
rm -rf /var/lib/apt/lists/* /var/cache/apt/*.bin
rm -f /var/cache/debconf/*-old /var/lib/dpkg/*-old
rm -rf /root/.cache /root/.bash_history "$CM_HOME/.cache" "$CM_HOME/.bash_history"
find "$CM_HOME" -name __pycache__ -prune -exec rm -rf {} +
# The build's logs, as pi-gen leaves them: empty.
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
    wpa_supplicant.conf custom.toml; do
  rm -f "/boot/firmware/$f"
done
chown -R "$CM_USER:$CM_USER" "$CM_HOME"
ls -la "$CM_HOME" "$CM"
say "done"
