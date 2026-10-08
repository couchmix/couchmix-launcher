#!/bin/bash
# The first boot without hardware (milestone 020): the image's root
# filesystem booted in a container with systemd as PID 1, twice. Checks what
# couchmix-firstboot does on the first boot (linger, its log), that it
# disables itself and doesn't run on the second, that SSH stays off, and
# that Raspberry Pi OS makes the per-device state the image leaves out.
# The image file isn't written: the container's changes go with it.
#
#   image/test-firstboot.sh IMAGE.img.xz
#
# The container has no Pi: no display, Bluetooth, Wi-Fi or tty1, so the
# console's session and the services that need them fail (systemd-firstboot
# too, for want of a console), and the boot's fstab (the card's partitions)
# is emptied in the container.
set -euo pipefail
IMAGE=${1:?usage: image/test-firstboot.sh IMAGE.img.xz}
DIR=$(cd "$(dirname "$IMAGE")" && pwd)
NAME=$(basename "$IMAGE" .img.xz)
cd "$(dirname "$0")/.."
REPO=$(pwd)
TAG=couchmix-image-firstboot:$$
C=couchmix-image-firstboot-$$
VOL=couchmix-image-firstboot-$$
fails=0

docker build -q --platform linux/arm64 -t couchmix-image-builder image/builder > /dev/null
docker volume create "$VOL" > /dev/null
trap 'docker rm -f "$C" > /dev/null 2>&1; docker rmi -f "$TAG" > /dev/null 2>&1; docker volume rm -f "$VOL" > /dev/null 2>&1; true' EXIT

echo "== the root filesystem into Docker as $TAG"
docker run --rm --privileged --platform linux/arm64 -v "$REPO":/repo:ro -v "$DIR":/img:ro -v "$VOL":/work \
  couchmix-image-builder bash /repo/image/check/rootfs-tar.sh "$NAME" \
  | docker import --platform linux/arm64 - "$TAG" > /dev/null

in_c() { docker exec "$C" "$@"; }
check() {  # check NAME COMMAND...: passes if the command does
  local out
  if out=$(in_c sh -c "$2" 2>&1); then
    echo "PASS $1${out:+: $(echo "$out" | tr '\n' ' ')}"
  else
    echo "FAIL $1${out:+: $(echo "$out" | tr '\n' ' ')}"
    fails=$((fails + 1))
  fi
}
boot() {
  local state i
  for i in $(seq 1 120); do
    in_c test -S /run/systemd/private 2> /dev/null && break
    sleep 0.5
  done
  # The container has no zram device: swap.target waits out its 90 s.
  state=$(in_c timeout 300 systemctl is-system-running --wait 2>&1 || true)
  echo "booted: $state"
  in_c systemctl --failed --no-legend --plain | sed 's/^/  failed: /' || true
}
# Every unit enablement (symlink) under /etc/systemd.
links() { "$@" find /etc/systemd -type l -printf '%p -> %l\n' | sort; }

before=$(links docker run --rm --platform linux/arm64 "$TAG")
echo "== first boot"
# The container is privileged and shares the Docker VM's kernel: what
# would change the VM rather than the container (swap on a loop device,
# sysctls, kernel modules, AppArmor profiles, the clock, its consoles) is
# masked for the run, in /run, which isn't the image's.
host_units="rpi-setup-loop@.service rpi-resize-swap-file.service systemd-zram-setup@.service dev-zram0.swap
  rpi-zram-writeback.service rpi-zram-writeback.timer systemd-sysctl.service systemd-modules-load.service
  systemd-timesyncd.service apparmor.service console-setup.service keyboard-setup.service setvtrgb.service
  getty@tty1.service serial-getty@.service systemd-udev-trigger.service systemd-growfs-root.service
  rpi-eeprom-update.service"
docker run -d --name "$C" --privileged --cgroupns=private --platform linux/arm64 \
  --tmpfs /run --tmpfs /run/lock --stop-signal SIGRTMIN+3 \
  "$TAG" /bin/sh -c ": > /etc/fstab; mkdir -p /run/systemd/system;
    for u in $(echo $host_units); do ln -s /dev/null /run/systemd/system/\$u; done; exec /sbin/init" > /dev/null
boot
after=$(links in_c)
changed=$(diff <(echo "$before") <(echo "$after") | grep '^[<>]' || true)
unexpected=$(echo "$changed" | grep -v -e '^< .*/multi-user.target.wants/couchmix-firstboot.service ' \
  -e '^< .*/sysinit.target.wants/rpi-resize.service ' | grep . || true)
if [ -z "$unexpected" ]; then
  echo "PASS the first boot enabled nothing, and disabled only couchmix-firstboot and rpi-resize: $(echo "$changed" | tr '\n' ' ')"
else
  echo "FAIL the first boot changed what's enabled: $(echo "$unexpected" | tr '\n' ' ')"
  fails=$((fails + 1))
fi
check "a machine ID made on the first boot" 'grep -E "^[0-9a-f]{32}$" /etc/machine-id'
check "couchmix-firstboot ran and succeeded" \
  'test "$(systemctl show -P Result couchmix-firstboot.service)" = success &&
   journalctl -b -u couchmix-firstboot.service -o cat --no-pager | grep "^Finished couchmix-firstboot"'
check "its log" 'cat /var/log/couchmix-firstboot.log'
check "linger on for couchmix" 'test -e /var/lib/systemd/linger/couchmix && ls /var/lib/systemd/linger'
check "the user manager is up (linger)" 'systemctl is-active user@1000.service'
check "couchmix-firstboot disabled itself" 'test "$(systemctl is-enabled couchmix-firstboot.service)" = disabled'
check "SSH off and disabled" '! systemctl is-active -q ssh.service && ! systemctl is-active -q ssh.socket &&
   test "$(systemctl is-enabled ssh.service ssh.socket | sort -u)" = disabled'
check "userconfig and systemd-networkd stay disabled" \
  'test "$(systemctl is-enabled userconfig.service systemd-networkd.service | sort -u)" = disabled'
check "nothing listens on port 22" '! ss -Hltn "sport = :22" | grep -q .'
check "SSH host keys made on the first boot" 'ls /etc/ssh/ssh_host_*_key.pub'
check "the rename wizard didn't run" 'test "$(systemctl show -P ExecMainStartTimestampMonotonic userconfig.service)" = 0'
check "the first-time setup's marker is still there" 'test -f /home/couchmix/couchmix/first-setup'
check "no sudo for couchmix" '! runuser -u couchmix -- sudo -n true 2>/dev/null'

echo "== second boot"
docker restart -t 20 "$C" > /dev/null
boot
check "couchmix-firstboot didn't run again" \
  'test -z "$(journalctl -b -u couchmix-firstboot.service -o cat --no-pager | grep -v "^-- No entries --")" &&
   test "$(grep -c "first boot of" /var/log/couchmix-firstboot.log)" = 1'
check "the user manager is up at boot (linger)" 'systemctl is-active user@1000.service'
check "SSH still off" '! systemctl is-active -q ssh.service && ! systemctl is-active -q ssh.socket'

echo
if [ "$fails" -gt 0 ]; then
  echo "$fails failed"
  exit 1
fi
echo "all passed"
