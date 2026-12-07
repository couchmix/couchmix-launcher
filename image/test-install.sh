#!/bin/bash
# Exercise the real USB installer on a disposable NVMe and enrolled OVMF.
# All guest disks, the test key, and NVRAM live in a private temporary directory.
set -euo pipefail
img=$(realpath "${1:?usage: image/test-install.sh IMAGE.img.xz}")
[[ -f $img && $img == *.img.xz ]]
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
cd "$work"
guest_pid=
cleanup() {
  if [[ -n $guest_pid ]]; then kill "$guest_pid" 2>/dev/null || true; wait "$guest_pid" || true; fi
  cd /
  rm -rf "$work"
}
trap cleanup EXIT
xz -dc "$img" > usb.raw
truncate -s 16G usb.raw
qemu-img create -q -f qcow2 nvme.qcow2 20G
ssh-keygen -q -t ed25519 -f key -N ''
: > system-dev
mcopy -i usb.raw@@1048576 key.pub ::/couchmix-dev.pub
mcopy -i usb.raw@@1048576 system-dev ::/couchmix-system-dev
ovmf=${OVMF_DIR:-/usr/share/OVMF}
cp "$ovmf/OVMF_VARS_4M.ms.fd" nvram.fd
port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
guest() {
  ssh -o BatchMode=yes -o IdentitiesOnly=yes -o UserKnownHostsFile="$work/known_hosts" \
      -o StrictHostKeyChecking=accept-new -o ConnectTimeout=3 -i key -p "$port" couchmix@127.0.0.1 "$@"
}
boot() {
  local kind=$1
  local usb=()
  if [[ $kind == usb ]]; then
    usb=(-drive file=usb.raw,format=raw,if=none,id=usb -device usb-storage,drive=usb,removable=on,bootindex=1)
  fi
  qemu-system-x86_64 -enable-kvm -machine q35,smm=on -cpu host -smp 4 -m 5120 \
    -global driver=cfi.pflash01,property=secure,value=on \
    -drive "if=pflash,format=raw,readonly=on,file=$ovmf/OVMF_CODE_4M.ms.fd" -drive if=pflash,format=raw,file=nvram.fd \
    -device qemu-xhci "${usb[@]}" -drive file=nvme.qcow2,format=qcow2,id=ssd,if=none \
    -device nvme,drive=ssd,serial=COUCHMIXTEST,bootindex=2 -device virtio-vga -device usb-kbd \
    -nic "user,model=virtio-net-pci,hostfwd=tcp:127.0.0.1:$port-:22" -display none \
    -serial "file:$kind.log" -monitor none -no-reboot </dev/null &
  guest_pid=$!
  for try in {1..120}; do
    if guest true 2>/dev/null; then break; fi
    kill -0 "$guest_pid" || { tail "$kind.log"; exit 1; }
    sleep 1
  done
  guest 'set -e; hostname | grep -x couchmix-h7; mokutil --sb-state | grep "SecureBoot enabled"; systemctl is-active couchmix-input; test -S /run/couchmix-input/couchmix-input.sock; test -e ~/couchmix/first-setup'
}
rpc() {
  guest 'cd ~/couchmix-system && read -r request && python3 -m couchmix_system --send "$request"' <<<"$1"
}
boot usb
usb_identity=$(guest 'cat /etc/machine-id')
usb_key=$(guest 'cat /etc/ssh/ssh_host_ed25519_key.pub')
guest 'touch ~/couchmix/try-only'
request=$(rpc '{"cmd":"install_status"}' | python3 -c '
import json, sys
i = json.load(sys.stdin)["installer"]
assert i["available"] and [d["path"] for d in i["disks"]] == ["/dev/nvme0n1"], i
disk = i["disks"][0]
print(json.dumps(dict(cmd="install_start", target=disk["path"], id=disk["id"], confirm=True)))')
rpc "$request" | python3 -c 'import json,sys; assert json.load(sys.stdin)["ok"]'
phase=
for check in {1..300}; do
  reply=$(rpc '{"cmd":"install_status"}')
  phase=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["installer"]["phase"])' <<<"$reply")
  case $phase in done) break;; error) echo "$reply" >&2; exit 1;; esac
  sleep 2
done
[[ $phase == done ]] || { echo "Installer did not finish" >&2; exit 1; }
guest 'sudo poweroff' || true
wait "$guest_pid"
guest_pid=
mv known_hosts usb_known_hosts
boot nvme
guest 'set -e; findmnt -nro SOURCE / | grep -x /dev/nvme0n1p2; test -f /var/lib/couchmix/installed-to-disk; test ! -e ~/couchmix/try-only; systemctl --user is-active couchmix-system couchmix-bt couchmix-supervisor couchmix-launcher; sudo efibootmgr | grep -F Couchmix'
[[ $(guest 'cat /etc/machine-id') != "$usb_identity" ]]
[[ $(guest 'cat /etc/ssh/ssh_host_ed25519_key.pub') != "$usb_key" ]]
rpc '{"cmd":"install_status"}' | python3 -c 'import json,sys; assert not json.load(sys.stdin)["installer"]["available"]'
guest 'sudo /usr/bin/python3 -' < "$here/check-input.py"
echo "Secure Boot USB installation and independent NVMe boot passed"
