#!/bin/sh
# Install developer mode's root side: the helper, its
# units, the polkit rule that lets the console's user start it, and the
# console's user's name for it. Run as root:
#
#   install.sh USER [--setup-sh]
#
# USER is the console's user. --setup-sh marks the console as set up from
# a computer by console/pi/setup.sh (the dev Pi): developer mode is on there
# for good, the helper leaves SSH and sudo as they are, and off is
# refused. The mark goes in before anything else, so there's never a
# moment the helper could turn a dev console off. Safe to run again.
#
# Nothing here starts SSH or touches sudo: that's the helper's, SSH when
# developer mode is turned on, sudo only with system access (the card's
# couchmix-system-dev, at boot).
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
usage="usage: install.sh USER [--setup-sh]"
USER_=
MARK=0
while [ $# -gt 0 ]; do
  case $1 in
    --setup-sh) MARK=1; shift ;;
    -*) echo "$usage" >&2; exit 2 ;;
    *) [ -z "$USER_" ] || { echo "$usage" >&2; exit 2; }; USER_=$1; shift ;;
  esac
done
[ -n "$USER_" ] || { echo "$usage" >&2; exit 2; }
if ! printf '%s' "$USER_" | grep -Eq '^[a-z_][a-z0-9_-]{0,31}$'; then
  echo "install.sh: $USER_ isn't a user name" >&2
  exit 2
fi
if ! grep -q "^$USER_:" "/etc/passwd"; then
  echo "install.sh: no user $USER_ in /etc/passwd" >&2
  exit 1
fi
[ "$(id -u)" = 0 ] || { echo "install.sh: run it as root" >&2; exit 1; }

install -d -m 755 "/etc/couchmix" "/var/lib/couchmix-devmode"
if [ $MARK = 1 ]; then
  cat > "/etc/couchmix/devmode-setup-sh" <<EOF
# Made by console/pi/setup.sh: this console was set up from a computer, and
# is for development. Developer mode is on here for good: its helper leaves
# SSH and sudo as setup.sh and the Imager made them, and won't turn it off.
# To turn it off anyway, take this file away by hand first.
EOF
  chmod 644 "/etc/couchmix/devmode-setup-sh"
  echo "marked: developer mode stays on (/etc/couchmix/devmode-setup-sh)"
fi
printf '# The console'"'"'s user, for developer mode'"'"'s root helper.\nuser=%s\n' "$USER_" \
  > "/etc/couchmix/devmode.conf.new"
chmod 644 "/etc/couchmix/devmode.conf.new"
mv -f "/etc/couchmix/devmode.conf.new" "/etc/couchmix/devmode.conf"

install -D -o root -g root -m 755 "$HERE/../couchmix_system/devhelper.py" "/usr/local/libexec/couchmix-devmode"
for u in couchmix-devmode@.service couchmix-devmode-boot.service; do
  install -D -o root -g root -m 644 "$HERE/$u" "/etc/systemd/system/$u"
done

rules="/etc/polkit-1/rules.d/50-couchmix-devmode.rules"
install -d -m 755 "/etc/polkit-1/rules.d"
sed "s/@USER@/$USER_/g" "$HERE/50-couchmix-devmode.rules.in" > "$rules.new"
if grep -q '^polkitd:' "/etc/group"; then
  chown root:polkitd "$rules.new"
  chmod 640 "$rules.new"
else
  chmod 644 "$rules.new"
fi
mv -f "$rules.new" "$rules"

if [ -d /run/systemd/system ]; then
  systemctl daemon-reload
fi
systemctl enable couchmix-devmode-boot.service 2>&1 | grep -v '^Created symlink' || true
echo "developer mode installed for $USER_: /usr/local/libexec/couchmix-devmode, $rules"
