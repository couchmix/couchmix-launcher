#!/bin/sh
# Install developer mode's root side: the helper, its
# units, the polkit rule that lets the console's user start it, and the
# console's user's name for it. Run as root:
#
#   install.sh USER [--setup-sh] [--root DIR]
#
# USER is the console's user. --setup-sh marks the console as set up from
# a computer by console/pi/setup.sh (the dev Pi): developer mode is on there
# for good, the helper leaves SSH and sudo as they are, and off is
# refused. The mark goes in before anything else, so there's never a
# moment the helper could turn a dev console off. --root installs into a
# root filesystem that isn't the running one (an image being built):
# units are enabled there, and nothing is reloaded. Safe to run again.
#
# Nothing here starts SSH or touches sudo: that's the helper's, SSH when
# developer mode is turned on, sudo only with system access (the card's
# couchmix-system-dev, at boot).
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
usage="usage: install.sh USER [--setup-sh] [--root DIR]"
USER_=
MARK=0
ROOT=
while [ $# -gt 0 ]; do
  case $1 in
    --setup-sh) MARK=1; shift ;;
    --root) [ $# -ge 2 ] || { echo "$usage" >&2; exit 2; }; ROOT=${2%/}; shift 2 ;;
    -*) echo "$usage" >&2; exit 2 ;;
    *) [ -z "$USER_" ] || { echo "$usage" >&2; exit 2; }; USER_=$1; shift ;;
  esac
done
[ -n "$USER_" ] || { echo "$usage" >&2; exit 2; }
if ! printf '%s' "$USER_" | grep -Eq '^[a-z_][a-z0-9_-]{0,31}$'; then
  echo "install.sh: $USER_ isn't a user name" >&2
  exit 2
fi
if ! grep -q "^$USER_:" "$ROOT/etc/passwd"; then
  echo "install.sh: no user $USER_ in $ROOT/etc/passwd" >&2
  exit 1
fi
[ "$(id -u)" = 0 ] || { echo "install.sh: run it as root" >&2; exit 1; }

install -d -m 755 "$ROOT/etc/couchmix" "$ROOT/var/lib/couchmix-devmode"
if [ $MARK = 1 ]; then
  cat > "$ROOT/etc/couchmix/devmode-setup-sh" <<EOF
# Made by console/pi/setup.sh: this console was set up from a computer, and
# is for development. Developer mode is on here for good: its helper leaves
# SSH and sudo as setup.sh and the Imager made them, and won't turn it off.
# To turn it off anyway, take this file away by hand first.
EOF
  chmod 644 "$ROOT/etc/couchmix/devmode-setup-sh"
  echo "marked: developer mode stays on ($ROOT/etc/couchmix/devmode-setup-sh)"
fi
printf '# The console'"'"'s user, for developer mode'"'"'s root helper.\nuser=%s\n' "$USER_" \
  > "$ROOT/etc/couchmix/devmode.conf.new"
chmod 644 "$ROOT/etc/couchmix/devmode.conf.new"
mv -f "$ROOT/etc/couchmix/devmode.conf.new" "$ROOT/etc/couchmix/devmode.conf"

install -D -o root -g root -m 755 "$HERE/../couchmix_system/devhelper.py" "$ROOT/usr/local/libexec/couchmix-devmode"
for u in couchmix-devmode@.service couchmix-devmode-boot.service; do
  install -D -o root -g root -m 644 "$HERE/$u" "$ROOT/etc/systemd/system/$u"
done

rules="$ROOT/etc/polkit-1/rules.d/50-couchmix-devmode.rules"
install -d -m 755 "$ROOT/etc/polkit-1/rules.d"
sed "s/@USER@/$USER_/g" "$HERE/50-couchmix-devmode.rules.in" > "$rules.new"
if grep -q '^polkitd:' "$ROOT/etc/group"; then
  chown root:polkitd "$rules.new"
  chmod 640 "$rules.new"
else
  chmod 644 "$rules.new"
fi
mv -f "$rules.new" "$rules"

if [ -n "$ROOT" ]; then
  systemctl --root="$ROOT" enable couchmix-devmode-boot.service
else
  if [ -f /var/lib/couchmix-devmode/state.json ]; then
    /usr/local/libexec/couchmix-devmode migrate
  fi
  if [ -d /run/systemd/system ]; then
    systemctl daemon-reload
  fi
  systemctl enable couchmix-devmode-boot.service 2>&1 | grep -v '^Created symlink' || true
fi
echo "developer mode installed for $USER_: /usr/local/libexec/couchmix-devmode, $rules"
