#!/bin/sh
# Install the trusted platform modules for the updater and Wi-Fi root helper.
set -eu
src=$(CDPATH='' cd -- "$(dirname -- "$0")/../couchmix_system" && pwd)
if [ "$#" -gt 1 ]; then echo "usage: install-platform.sh [BOARD]" >&2; exit 2; fi
if [ "$#" -eq 1 ]; then
    case "$1" in ''|*[!a-z0-9_]*) echo "invalid board: $1" >&2; exit 2;; esac
    [ -f "$src/profiles/$1.json" ] || { echo "unknown board: $1" >&2; exit 2; }
fi

lib=/usr/local/lib/couchmix-platform
install -d -o root -g root -m 0755 "$lib" "$lib/profiles"
install -o root -g root -m 0644 "$src/device.py" "$src/bootargs.py" "$src/bootdisk.py" "$lib/"
install -o root -g root -m 0644 "$src"/profiles/*.json "$lib/profiles/"
if [ "$#" -eq 1 ]; then
    install -d -o root -g root -m 0755 /etc/couchmix
    install -o root -g root -m 0644 "$lib/profiles/$1.json" /etc/couchmix/device.json
fi
