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
(( $(stat -c %s usb.raw) < 16 * 1024**3 )) || { echo 'Image too large for a 16 GiB USB stick' >&2; exit 1; }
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
  guest 'set -e; hostname | grep -x couchmix-h7; mokutil --sb-state | grep "SecureBoot enabled"; systemctl is-active couchmix-input; test -S /run/couchmix-input/couchmix-input.sock; test -e ~/couchmix/first-setup; test -f /etc/udev/rules.d/63-couchmix-switch-hidraw.rules'
  guest 'set -e
    grep -E "^/dev/zram0[[:space:]]" /proc/swaps
    grep -Eq "console=ttyS0,115200n8 console=tty0( |$)" /proc/cmdline
    test "$(systemctl is-enabled couchmix-firstboot.service)" = disabled
    test "$(loginctl show-user couchmix -p Linger --value)" = yes
    test "$(systemctl show -p NRestarts --value couchmix-input.service)" = 0'
}
rpc() {
  guest 'cd ~/couchmix-system && read -r request && python3 -m couchmix_system --send "$request"' <<<"$1"
}
boot usb
# virtio-vga deliberately exercises the unsupported graphics path. The live
# installer must still be able to install and boot this disposable machine.
rpc '{"cmd":"info"}' | python3 -c '
import json, sys
hardware = json.load(sys.stdin)["hardware"]
assert hardware["uefi"] and hardware["status"] == "unsupported", hardware
assert any(w["code"] in ("software_gpu", "no_hardware_gpu") and w["action"]
           for w in hardware["warnings"]), hardware'
usb_identity=$(guest 'cat /etc/machine-id')
usb_key=$(guest 'cat /etc/ssh/ssh_host_ed25519_key.pub')
unit_records() {
  guest 'set -eo pipefail
    cd /var/lib/systemd
    test -n "$(find deb-systemd-helper-enabled -type f -print -quit)"
    find deb-systemd-*helper-* -type f -exec sha256sum {} + | LC_ALL=C sort | sha256sum'
}
usb_units=$(unit_records)
guest 'touch ~/couchmix/try-only && sudo touch /var/lib/systemd/couchmix-try-only'
if [[ ${COUCHMIX_TEST_NO_NVRAM:-0} == 1 ]]; then
  guest 'sudo mount -o remount,ro /sys/firmware/efi/efivars'
fi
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
if [[ ${COUCHMIX_TEST_NO_NVRAM:-0} == 1 ]]; then
  python3 -c 'import json,sys; assert "UEFI boot menu" in json.load(sys.stdin)["installer"]["message"]' <<<"$reply"
fi
guest 'sudo poweroff' || true
wait "$guest_pid"
guest_pid=
mv known_hosts usb_known_hosts
boot nvme
guest 'set -e; findmnt -nro SOURCE / | grep -x /dev/nvme0n1p2; test -f /var/lib/couchmix/installed-to-disk; test ! -e ~/couchmix/try-only'
if [[ ${COUCHMIX_TEST_NO_NVRAM:-0} == 1 ]]; then
  guest '! sudo efibootmgr | grep -F Couchmix'
  echo "NVMe booted through the signed fallback after firmware refused the boot entry"
else
  guest 'sudo efibootmgr | grep -F Couchmix'
fi
[[ $(guest 'cat /etc/machine-id') != "$usb_identity" ]]
[[ $(guest 'cat /etc/ssh/ssh_host_ed25519_key.pub') != "$usb_key" ]]
[[ $(unit_records) == "$usb_units" ]]
guest 'test ! -e /var/lib/systemd/couchmix-try-only && test "$(command -v gamescope)" = /usr/local/bin/gamescope && test -x /usr/local/bin/gamescope'
guest 'set -e
  cd ~/couchmix-console/pi/steps
  . ./lib.sh && . ./runner.sh && . ./devices.sh
  sudo rm /usr/local/bin/gamescope
  step_runner
  step_runner
  test "$(readlink /usr/local/bin/gamescope)" = /usr/games/gamescope
  step_input_group
  test "$(systemctl show couchmix-input -p NeedDaemonReload --value)" = no'
rpc '{"cmd":"install_status"}' | python3 -c 'import json,sys; assert not json.load(sys.stdin)["installer"]["available"]'
guest 'sudo /usr/bin/python3 -' < "$here/check-input.py"
guest '/usr/bin/python3 -' < "$here/check-steam-setup.py"
guest 'sudo /bin/bash -s' < "$here/check-hardware.sh"
guest 'sudo /usr/bin/python3 - /' < "$here/check-hardware-policy.py"
guest '/usr/local/bin/couchmix-hw-check --json; test "$?" -eq 1' | python3 -c '
import json, sys
report = json.load(sys.stdin)
assert report["hardware"]["status"] == "unsupported"
assert any(c["level"] == "PASS" and c["check"] == "Switch hidraw udev rule is installed"
           for c in report["checks"]), report["checks"]
assert any(c["level"] == "FAIL" and c["check"] in ("software_gpu", "no_hardware_gpu")
           for c in report["checks"]), report["checks"]
print("Installed couchmix-hw-check --json reported unsupported virtual graphics (exit 1).")'
guest 'set -eu
  test -c /dev/net/tun && test -x /usr/bin/pasta
  for module in tun nf_tables nf_conntrack nft_ct nf_conncount nft_connlimit; do test -d "/sys/module/$module"; done
  /usr/bin/python3 -c "import ctypes; ctypes.CDLL(\"libnftables.so.1\")"'
guest 'set -e
  for service in couchmix-system couchmix-bt couchmix-supervisor couchmix-launcher; do
    systemctl --user is-active "$service"
    test "$(systemctl --user show -p NRestarts --value "$service.service")" = 0
  done
  udevadm verify /etc/udev/rules.d/60-couchmix-uinput.rules /etc/udev/rules.d/61-couchmix-pad-touchpad.rules /etc/udev/rules.d/62-couchmix-pad-leds.rules /etc/udev/rules.d/63-couchmix-switch-hidraw.rules /etc/udev/rules.d/71-couchmix-pads.rules /etc/udev/rules.d/72-couchmix-hide-real-pads.rules
  for bin in /usr/games/{steam,gamescope} /usr/bin/{love,cog,labwc,Xwayland,efibootmgr} /usr/local/bin/{godot4,couchmix-hw-check}; do test -x "$bin"; done
  test -f /usr/share/couchmix/games/star-haul/.itch.toml
  for driver in amdgpu mediatek rtl_nic i915 xe intel/sof ath10k brcm; do test -d "/usr/lib/firmware/$driver"; done
  test -s /usr/share/alsa/ucm2/ucm.conf
  /usr/sbin/getcap /usr/local/libexec/couchmix-lsto | grep -F cap_net_raw=ep
  test "$(dpkg --print-foreign-architectures)" = i386'
if [[ ${COUCHMIX_CHECK_GAMES:-0} == 1 ]]; then
  # virtio-vga uses software rendering. Exercise the real compositor, input
  # and sandbox while launching games directly inside this disposable session.
  guest 'systemctl --user set-environment COUCHMIX_NO_GAMESCOPE=1 && systemctl --user restart couchmix-supervisor couchmix-launcher'
  cat > ssh_config <<EOF
Host couchmix-test
  HostName 127.0.0.1
  Port $port
  User couchmix
  IdentityFile "$work/key"
  IdentitiesOnly yes
  UserKnownHostsFile "$work/known_hosts"
  StrictHostKeyChecking yes
EOF
  COUCHMIX_DEV_SSH="-F '$work/ssh_config'" "$here/check-games.py" couchmix@couchmix-test
fi
echo "Secure Boot USB installation and independent NVMe boot passed"
