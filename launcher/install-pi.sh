#!/bin/bash
# Install the launcher on the Pi: its runtime from apt and its systemd user
# unit, which replaces the stand-in's couchmix-launcher.service. Run on the
# Pi as the console user, after deploy.sh has copied launcher/ to
# ~/couchmix-launcher:
#
#   bash ~/couchmix-launcher/install-pi.sh [DEBS_DIR] [--units-only] [--standin]
#
# DEBS_DIR: .debs fetched elsewhere (spike/proto/b/prepare-debs.sh makes the
# same set), put in apt's cache first so apt downloads only what's missing.
# --units-only skips the packages. --standin puts the pygame stand-in's
# unit back (spike/pi/systemd), for comparing the two.
#
# spike/pi/setup.sh also installs the stand-in's unit: run this again after
# re-running it.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
UNITS="$HOME/.config/systemd/user"
DEBS=""
PACKAGES=1
STANDIN=0
for arg in "$@"; do
  case "$arg" in
    --units-only) PACKAGES=0 ;;
    --standin) STANDIN=1 ;;
    -*) echo "unknown option $arg" >&2; exit 2 ;;
    *) DEBS=$arg ;;
  esac
done

say() { printf '\n== %s\n' "$*"; }

if [ $PACKAGES = 1 ] && [ $STANDIN = 0 ]; then
  say "packages"
  mapfile -t PKGS < <(grep -v '^#' "$HERE/packages.txt" | grep .)
  if [ -n "$DEBS" ]; then
    echo "seeding apt's cache with $(find "$DEBS" -maxdepth 1 -name '*.deb' | wc -l) .debs from $DEBS"
    sudo cp "$DEBS"/*.deb /var/cache/apt/archives/
  fi
  sudo apt-get update -qq
  sudo apt-get install -y -qq --no-install-recommends "${PKGS[@]}"
  python3 -c 'from PySide6 import QtCore, QtQuick, QtNetwork; print("PySide6 on Qt", QtCore.qVersion())'
fi

say "systemd user unit"
mkdir -p "$UNITS"
# Milestone 004's slice B ran as a drop-in on this unit; it would override
# ExecStart.
rm -f "$UNITS/couchmix-launcher.service.d/slice-b.conf"
rmdir "$UNITS/couchmix-launcher.service.d" 2>/dev/null || true
if [ $STANDIN = 1 ]; then
  cp "$HOME/couchmix-spike/pi/systemd/couchmix-launcher.service" "$UNITS/"
  echo "couchmix-launcher.service runs the pygame stand-in"
else
  cp "$HERE/systemd/couchmix-launcher.service" "$UNITS/"
  echo "couchmix-launcher.service runs $HERE"
fi
systemctl --user daemon-reload
if systemctl --user is-active -q couchmix-launcher.service; then
  systemctl --user restart couchmix-launcher.service
fi

say "done"
