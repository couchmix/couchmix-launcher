#!/bin/sh
# Install developer mode's root side: the helper, its
# units, the polkit rule that lets the console's user start it, and the
# console's user's name for it. Run as root:
#
#   install.sh USER
#
# Installing the helper leaves SSH and sudo unchanged. Developer mode
# manages them after first boot.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
[ "$#" = 1 ] || { echo "usage: install.sh USER" >&2; exit 2; }
USER_=$1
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
