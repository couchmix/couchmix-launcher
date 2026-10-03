#!/bin/bash
# On the Pi: install slice C's runtime, Electron. It comes from the Mac as a
# tarball (build.sh fetches it with npm in Docker); nothing is downloaded
# from GitHub here. Run as the console user, after pi/deploy.sh:
#
#   scp spike/proto/c/out/electron-v44.5.1-linux-arm64.tar.gz couchmix@couchmix.local:
#   ssh couchmix@couchmix.local bash couchmix-spike/proto/c/install-pi.sh \
#     electron-v44.5.1-linux-arm64.tar.gz
#
# Installs Electron's libraries from Trixie, unpacks Electron to
# ~/couchmix/proto-c/<name>/ with ~/couchmix/proto-c/electron pointing at
# it, makes its sandbox helper setuid root, and installs the user unit
# couchmix-launcher-c.service without enabling it. Safe to re-run.
set -euo pipefail
TAR=$(realpath "${1:?usage: install-pi.sh electron-vX.Y.Z-linux-arm64.tar.gz}")
SPIKE="$HOME/couchmix-spike"
DEST="$HOME/couchmix/proto-c"
name=$(basename "$TAR" .tar.gz)

say() { printf '\n== %s\n' "$*"; }

say "Electron's libraries"
sudo apt-get update -qq
sudo apt-get install -y -qq --no-install-recommends \
  libgtk-3-0t64 libnss3 libasound2t64 libgbm1 libxkbcommon0 libxss1 libxtst6 \
  libatspi2.0-0t64 libsecret-1-0 libnotify4 libuuid1 fonts-dejavu-core

say "Electron ($name)"
mkdir -p "$DEST"
if [ ! -x "$DEST/$name/electron" ]; then
  rm -rf "$DEST/$name.part" && mkdir -p "$DEST/$name.part"
  tar xzf "$TAR" -C "$DEST/$name.part"
  mv "$DEST/$name.part" "$DEST/$name"
fi
ln -sfn "$name" "$DEST/electron"
cat "$DEST/electron/version"; echo
# Chromium's sandbox uses user namespaces when the kernel allows them, and
# this setuid helper when it doesn't.
sudo chown root:root "$DEST/$name/chrome-sandbox"
sudo chmod 4755 "$DEST/$name/chrome-sandbox"
missing=$(ldd "$DEST/electron/electron" | grep 'not found' || true)
if [ -n "$missing" ]; then
  echo "missing libraries:"
  echo "$missing"
  exit 1
fi

say "user unit"
mkdir -p "$HOME/.config/systemd/user"
cp "$SPIKE/proto/c/couchmix-launcher-c.service" "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
cat <<'MSG'
Installed. To run slice C instead of the stand-in (until the next boot):
  systemctl --user start couchmix-launcher-c      # stops couchmix-launcher
and back:
  systemctl --user start couchmix-launcher
To boot into it, see the unit's comments (mask the stand-in, enable this).
MSG
