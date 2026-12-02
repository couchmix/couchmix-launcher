#!/bin/sh
# Boot an owner-supplied Windows x64 installer or installed disk on Halo.
set -eu
umask 077
if [ "$#" -ne 2 ]; then echo "Usage: $0 {iso|raw|qcow2|vhdx} windows-media" >&2; exit 2; fi
case "$1" in iso|raw|qcow2|vhdx) format=$1;; *) echo "Expected iso, raw, qcow2 or vhdx." >&2; exit 2;; esac
disk=$(realpath -- "$2")
test -f "$disk" && test -r "$disk" || { echo "Expected a readable Windows disk file." >&2; exit 2; }
scripts=$(cd "$(dirname "$0")" && pwd)
cache=${COUCHMIX_WHP_CACHE:-"$HOME/.cache/couchmix-whp-preflight"}
mkdir -p "$cache"
out=$(mktemp -d "$cache/windows-evidence.XXXXXX")
work=$(mktemp -d "$cache/windows-overlay.XXXXXX")
image=docker.io/dockurr/windows@sha256:59f8bed19cfd49cf1701debe34f9df6311e61a4e2ae68aa9f41206e2184e31cc
runtime() {
    podman --root "$cache/storage" --runroot "$cache/run" --storage-driver vfs \
        --storage-opt vfs.ignore_chown_errors=true "$@"
}
cleanup() {
    if [ -s "$work/session.cid" ]; then
        runtime rm --ignore --force --time 3 --cidfile "$work/session.cid" >/dev/null || return 1
    fi
    rm -rf -- "$work"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
cp "$scripts/../tests/m0-windows.ps1" "$scripts/whp-capture.ps1" "$work/"
cat /proc/sys/kernel/random/uuid > "$work/REQUEST.TXT"
cat > "$work/nginx.conf" <<'CONF'
user root root;
events {}
http {
    include /etc/nginx/mime.types;
    server { listen 8006 default_server; server_name _; return 403; }
    server {
        listen 8006;
        server_name localhost 127.0.0.1;
        root /usr/share/novnc;
        index vnc.html;
        location = /websockify {
            if ($http_origin != "http://$http_host") { return 403; }
            proxy_http_version 1.1;
            proxy_set_header Upgrade $http_upgrade;
            proxy_set_header Connection "upgrade";
            proxy_read_timeout 1h;
            proxy_pass http://unix:/tmp/whp-ws.sock:/;
        }
    }
}
CONF
echo "Open http://127.0.0.1:8006 to use the guest. Power it off to collect results."
echo "Evidence directory: $out"
runtime create --cidfile "$work/session.cid" --device /dev/kvm \
    --network slirp4netns:allow_host_loopback=false -p 127.0.0.1:8006:8006 \
    -v "$disk:/mnt/windows-base:ro" -v "$work:/probe:rw" -v "$out:/evidence:rw" \
    -v "$scripts/whp-machine.sh:/whp-machine.sh:ro" --entrypoint /bin/bash "$image" -c '
set -eu
cd /probe
media=()
if [ "$1" = iso ]; then
    qemu-img create -q -f qcow2 overlay.qcow2 80G
    media=(-drive if=none,id=install,file=/mnt/windows-base,format=raw,readonly=on
           -device ide-cd,bus=ide.3,drive=install,bootindex=2)
else
    qemu-img create -q -f qcow2 -F "$1" -b /mnt/windows-base overlay.qcow2
fi
genisoimage -quiet -volid CMXPROBE -joliet -rock -output probe.iso REQUEST.TXT m0-windows.ps1 whp-capture.ps1
truncate -s 32M receipts.img
printf "label: dos\nstart=2048, type=0e\n" | sfdisk --quiet receipts.img
partition=receipts.img@@1048576
mformat -i "$partition" -H 2048 -v CMXRESULT ::
mcopy -i "$partition" REQUEST.TXT ::REQUEST.TXT
nginx -c /probe/nginx.conf
sh /whp-machine.sh -vga std -display vnc=unix:/tmp/whp-rfb.sock,websocket=unix:/tmp/whp-ws.sock \
    -serial file:/evidence/serial.log -nic user,model=e1000e \
    -drive if=none,id=osdisk,file=overlay.qcow2,format=qcow2 -device ide-hd,bus=ide.0,drive=osdisk,bootindex=1 \
    -drive if=none,id=probe,file=probe.iso,format=raw,readonly=on -device ide-cd,bus=ide.1,drive=probe \
    -drive if=none,id=result,file=receipts.img,format=raw -device ide-hd,bus=ide.2,drive=result "${media[@]}"
if ! mcopy -i "$partition" ::RESULT.TXT /evidence/results.jsonl; then
    echo "Missing result file. Run whp-capture.ps1 in Windows before shutting down." >&2
    exit 1
fi
' sh "$format" > /dev/null
runtime start --attach "$(cat "$work/session.cid")" &
wait $!
python3 - "$out/results.jsonl" <<'PY'
import json
from pathlib import Path
import re
import sys

try:
    rows = [json.loads(line) for line in Path(sys.argv[1]).read_text(encoding="utf-8-sig").splitlines() if line]
except (ValueError, OSError) as error:
    sys.exit(f"Unreadable Windows WHP results in {sys.argv[1]}: {error}")
if (len(rows) != 2 or not all(isinstance(row, dict) for row in rows)
        or {row.get("mode") for row in rows} != {"Managed", "InitHandoff"}):
    sys.exit("Expected InitHandoff and Managed receipts from the Windows probe.")
for row in rows:
    if (row.get("architecture", "").lower() not in ("x64", "amd64")
            or not re.search(r"\b0\.8\.4\b", row.get("msb", ""))
            or not row.get("osVersion", "").startswith("Microsoft Windows") or not row.get("powershell")
            or any(row.get(k) is not True for k in ("bindAndLoopback", "receivedTerm", "saveComplete", "passed"))
            or row["mode"] == "Managed" and row.get("savedBeforeStop") is not True):
        sys.exit(f"Windows WHP probe did not pass for {row.get('mode')}. See {sys.argv[1]}")
print(f"Both Windows x64 WHP probes passed. Receipts: {sys.argv[1]}")
PY
