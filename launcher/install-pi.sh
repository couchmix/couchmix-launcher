#!/bin/bash
# Install the launcher on the Pi: its runtime from apt and its systemd user
# unit, couchmix-launcher.service, in place of the pygame stand-in's. Run on
# the Pi as the console user, with launcher/ in ~/couchmix-launcher
# (spike/pi/setup.sh runs it; so does deploy.sh):
#
#   bash ~/couchmix-launcher/install-pi.sh [DEBS_DIR] [--units-only] [--standin] [--image]
#
# DEBS_DIR: .debs fetched elsewhere (spike/proto/b/prepare-debs.sh makes the
# same set), put in apt's cache first so apt downloads only what's missing.
# --units-only skips the packages. --standin switches back to the stand-in
# (~/couchmix-spike/pi/systemd/couchmix-launcher.service); this script
# without it switches to the Qt launcher again. Either way the launcher is
# restarted if the console session (couchmix.target) is up. --image is for
# building the SD card image (spike/pi/steps/session.sh): as root in its
# chroot, with HOME the console user's, so no sudo, and no user manager to
# reload or restart.

# Under sh (dash) the bash-only lines below don't parse, and dash exits 2
# before doing anything.
if [ -z "${BASH_VERSION:-}" ]; then
  exec bash "$0" "$@"
fi
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
UNITS="$HOME/.config/systemd/user"
STANDIN_UNIT="$HOME/couchmix-spike/pi/systemd/couchmix-launcher.service"
DEBS=""
PACKAGES=1
STANDIN=0
IMAGE=0
for arg in "$@"; do
  case "$arg" in
    --units-only) PACKAGES=0 ;;
    --standin) STANDIN=1 ;;
    --image) IMAGE=1 ;;
    -*) echo "unknown option $arg (usage: install-pi.sh [DEBS_DIR] [--units-only] [--standin] [--image])" >&2; exit 2 ;;
    *) DEBS=$arg ;;
  esac
done
SUDO=sudo
if [ $IMAGE = 1 ]; then
  if [ "$(id -u)" != 0 ]; then
    echo "--image runs as root, in the image's chroot (image/build.sh)" >&2
    exit 2
  fi
  SUDO=
fi

say() { printf '\n== %s\n' "$*"; }

if [ $STANDIN = 1 ] && [ ! -f "$STANDIN_UNIT" ]; then
  echo "no $STANDIN_UNIT: deploy the spike first (spike/pi/deploy.sh)" >&2
  exit 1
fi

if [ $PACKAGES = 1 ] && [ $STANDIN = 0 ]; then
  say "packages"
  mapfile -t PKGS < <(grep -v '^#' "$HERE/packages.txt" | grep .)
  if [ -n "$DEBS" ]; then
    echo "seeding apt's cache with $(find "$DEBS" -maxdepth 1 -name '*.deb' | wc -l) .debs from $DEBS"
    $SUDO cp "$DEBS"/*.deb /var/cache/apt/archives/
  fi
  # Waits for apt's lock rather than failing: developer mode's extras may
  # be installing.
  $SUDO apt-get -o DPkg::Lock::Timeout=600 update -qq
  $SUDO apt-get -o DPkg::Lock::Timeout=600 install -y -qq --no-install-recommends "${PKGS[@]}"
  python3 -c 'from PySide6 import QtCore, QtQuick, QtNetwork; print("PySide6 on Qt", QtCore.qVersion())'
fi

say "systemd user unit"
mkdir -p "$UNITS"
# Milestone 004's slice B ran as a drop-in on this unit; it would override
# ExecStart.
rm -f "$UNITS/couchmix-launcher.service.d/slice-b.conf"
rmdir "$UNITS/couchmix-launcher.service.d" 2>/dev/null || true
if [ $STANDIN = 1 ]; then
  cp "$STANDIN_UNIT" "$UNITS/couchmix-launcher.service"
else
  cp "$HERE/systemd/couchmix-launcher.service" "$UNITS/"
fi
if [ $IMAGE = 1 ]; then
  say "done (the image: the launcher starts with the console session)"
  exit 0
fi
systemctl --user daemon-reload
echo "couchmix-launcher.service: $(systemctl --user show -P Description couchmix-launcher.service)"

if systemctl --user is-active -q couchmix.target || systemctl --user is-active -q couchmix-launcher.service; then
  systemctl --user restart couchmix-launcher.service
  sleep 2
  if ! systemctl --user is-active -q couchmix-launcher.service; then
    echo "couchmix-launcher.service did not stay up:" >&2
    systemctl --user status --no-pager -n 20 couchmix-launcher.service >&2 || true
    exit 1
  fi
  echo "restarted; running (pid $(systemctl --user show -P MainPID couchmix-launcher.service))"
else
  echo "couchmix.target is not running: the launcher starts with the console session"
fi

say "done"
