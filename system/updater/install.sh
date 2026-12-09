#!/bin/sh
# Install the root-owned updater from the image build checkout.
set -eu
case "${1-}" in pi5|rock5c) board=$1 ;; *) echo "usage: install.sh pi5|rock5c" >&2; exit 2 ;; esac
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
repo=$(dirname "$(dirname "$here")")
lib=/usr/local/lib/couchmix-updater
install -d -o root -g root -m 0755 "$lib"
for file in "$here/apply.py" "$here/earlyboot.py" "$here/service.py" "$repo/console/updater/artifacts.py" \
            "$repo/console/updater/slots.py" "$repo/console/updater/healthcheck.py"; do
    install -o root -g root -m 0644 "$file" "$lib/"
done
install -m 0644 "$repo/image/spike/$board/slot.py" "$lib/board_slot.py"
install -D -m 0755 "$here/couchmix-updater-root" /usr/local/libexec/couchmix-updater-root
install -D -m 0644 "${COUCHMIX_AB_SIGNERS:-$repo/image/update-keys/update-signers}" /etc/couchmix/update-keys/update-signers
install -D -o root -g polkitd -m 0640 "$here/50-couchmix-updates.rules" /etc/polkit-1/rules.d/50-couchmix-updates.rules
for unit in "$here"/*.service; do install -D -m 0644 "$unit" "/etc/systemd/system/$(basename "$unit")"; done
install -D -m 0644 "$here/couchmix-update-emergency.conf" /etc/systemd/system/emergency.service.d/50-couchmix.conf
systemctl enable couchmix-update-confirm.service couchmix-update-deadline.service
