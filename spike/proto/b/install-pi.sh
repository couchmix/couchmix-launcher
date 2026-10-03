#!/bin/bash
# Install slice B (Qt Quick from PySide6) on the Pi: its runtime from apt and
# its systemd user unit. Run on the Pi as the console user, after
# pi/deploy.sh has copied the spike to ~/couchmix-spike:
#
#   bash ~/couchmix-spike/proto/b/install-pi.sh [DEBS_DIR] [--as-launcher | --restore-launcher] [--units-only]
#
# --units-only skips the packages, to switch modes once they're in.
#
# DEBS_DIR: .debs made on the Mac by prepare-debs.sh. They go into apt's
# cache, so apt only downloads what isn't there (or doesn't match the Pi's
# index). Without it, apt fetches about 38 MB from the Debian mirror; there
# is nothing from GitHub.
#
# Two ways to run it:
# - couchmix-launcher-b.service, which conflicts with the stand-in, so
#   starting one stops the other:
#     systemctl --user start couchmix-launcher-b.service    (B in front)
#     systemctl --user start couchmix-launcher.service      (the stand-in back)
# - --as-launcher: a drop-in makes couchmix-launcher.service itself run B,
#   so couchmix.target starts it at boot and the bench's restart_launcher
#   check (which kills couchmix-launcher.service) measures it.
#   --restore-launcher removes the drop-in.
# Either way, B logs launcher_start and first_frame to
# ~/couchmix/results/launcher.jsonl.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
UNITS="$HOME/.config/systemd/user"
DROPIN="$UNITS/couchmix-launcher.service.d/slice-b.conf"
DEBS=""
MODE=""
PACKAGES=1
for arg in "$@"; do
  case "$arg" in
    --as-launcher|--restore-launcher) MODE=$arg ;;
    --units-only) PACKAGES=0 ;;
    -*) echo "unknown option $arg" >&2; exit 2 ;;
    *) DEBS=$arg ;;
  esac
done

say() { printf '\n== %s\n' "$*"; }

if [ $PACKAGES = 1 ]; then
  say "packages"
  mapfile -t PKGS < <(grep -v '^#' "$HERE/packages.txt" | grep .)
  if [ -n "$DEBS" ]; then
    n=$(find "$DEBS" -maxdepth 1 -name '*.deb' | wc -l)
    echo "seeding apt's cache with $n .debs from $DEBS"
    sudo cp "$DEBS"/*.deb /var/cache/apt/archives/
  fi
  sudo apt-get update -qq
  sudo apt-get install -y -qq --no-install-recommends "${PKGS[@]}"
fi
python3 -c 'from PySide6 import QtCore, QtQuick, QtNetwork; print("PySide6 on Qt", QtCore.qVersion())'
echo "covers: $(ls "$HERE/assets/covers" | wc -l)"

say "systemd user units"
mkdir -p "$UNITS"
cp "$HERE/couchmix-launcher-b.service" "$UNITS/"
if [ "$MODE" = --as-launcher ]; then
  mkdir -p "$(dirname "$DROPIN")"
  cat > "$DROPIN" <<'EOF'
# Written by proto/b/install-pi.sh --as-launcher: the launcher is slice B.
[Service]
ExecStart=
ExecStart=/usr/bin/python3 %h/couchmix-spike/proto/b/couchmix_launcher_b.py --results %h/couchmix/results
Environment=QT_QPA_PLATFORM=wayland
Environment=QT_WAYLAND_DISABLE_WINDOWDECORATION=1
EOF
  echo "couchmix-launcher.service now runs slice B"
elif [ "$MODE" = --restore-launcher ]; then
  rm -f "$DROPIN"
  echo "couchmix-launcher.service runs the stand-in again"
fi
systemctl --user daemon-reload
if [ -n "$MODE" ] && systemctl --user is-active -q couchmix-launcher.service; then
  systemctl --user restart couchmix-launcher.service
fi

say "done"
