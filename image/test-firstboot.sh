#!/bin/bash
# The first boot without hardware (milestone 020): the image's root
# filesystem booted in a container with systemd as PID 1, twice. Checks what
# couchmix-firstboot does on the first boot (linger, its log), that it
# disables itself and doesn't run on the second, that SSH stays off, and
# that Raspberry Pi OS makes the per-device state the image leaves out.
# Then developer mode, on the image as it is (check/devmode_boot.py): on
# from a key on the boot partition, a key enrolled with the code over the
# container network (added with Add key, as the TV would), the bench's
# extras, setup.sh run on it as deploy.sh does, and off. Then Raspberry Pi
# Imager's OS customisation (Imager 1's firstrun.sh through systemd.run=),
# booted in a container of its own: ignored. The image file isn't
# written: the containers' changes go with them.
#
#   image/test-firstboot.sh IMAGE.img.xz
#
# The container has no Pi: no display, Bluetooth, Wi-Fi or tty1, so the
# console's session and the services that need them fail (systemd-firstboot
# too, for want of a console), and the boot's fstab (the card's partitions)
# is emptied in the container. NetworkManager is masked: the container's
# network is Docker's, which it would try to take over.
set -euo pipefail
IMAGE=${1:?usage: image/test-firstboot.sh IMAGE.img.xz}
DIR=$(cd "$(dirname "$IMAGE")" && pwd)
NAME=$(basename "$IMAGE" .img.xz)
cd "$(dirname "$0")/.."
REPO=$(pwd)
TAG=couchmix-image-firstboot:$$
C=couchmix-image-firstboot-$$
VOL=couchmix-image-firstboot-$$
KEYS=couchmix-image-keys-$$
NET=couchmix-image-net-$$
fails=0

docker build -q --platform linux/arm64 -t couchmix-image-builder image/builder > /dev/null
docker volume create "$VOL" > /dev/null
docker volume create "$KEYS" > /dev/null
docker network create "$NET" > /dev/null
trap 'docker rm -f "$C" > /dev/null 2>&1; docker rmi -f "$TAG" > /dev/null 2>&1;
  docker volume rm -f "$VOL" "$KEYS" > /dev/null 2>&1; docker network rm "$NET" > /dev/null 2>&1; true' EXIT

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
  rpi-eeprom-update.service NetworkManager.service NetworkManager-wait-online.service"
docker run -d --name "$C" --hostname couchmix --network "$NET" --privileged --cgroupns=private --platform linux/arm64 \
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
check "the user units there, couchmix.target wanting the five" \
  'u() { runuser -u couchmix -- env XDG_RUNTIME_DIR=/run/user/1000 systemctl --user "$@"; }
   for s in couchmix-supervisor couchmix-input couchmix-launcher couchmix-bt couchmix-system; do
     test "$(u show -P LoadState $s.service)" = loaded || exit 1
     u show -P Wants couchmix.target | tr " " "\n" | grep -qx $s.service || exit 1
   done; u list-unit-files --no-legend "couchmix*"'
check "labwc on the autologin tty starts couchmix.target" \
  'grep -q "systemctl --user start couchmix.target" /home/couchmix/.config/labwc/autostart &&
   grep -q couchmix-labwc /home/couchmix/.bash_profile &&
   cat /etc/systemd/system/getty@tty1.service.d/autologin.conf | grep -o "autologin couchmix"'
check "developer mode off, installed" \
  'test "$(systemctl is-enabled couchmix-devmode-boot.service)" = enabled &&
   python3 /usr/local/libexec/couchmix-devmode status | python3 -c "import json, sys; d = json.load(sys.stdin);
assert not d[\"on\"] and d[\"locked\"] is None and d[\"user\"] == \"couchmix\", d"'

echo "== second boot"
docker restart -t 20 "$C" > /dev/null
boot
check "couchmix-firstboot didn't run again" \
  'test -z "$(journalctl -b -u couchmix-firstboot.service -o cat --no-pager | grep -v "^-- No entries --")" &&
   test "$(grep -c "first boot of" /var/log/couchmix-firstboot.log)" = 1'
check "the user manager is up at boot (linger)" 'systemctl is-active user@1000.service'
check "SSH still off" '! systemctl is-active -q ssh.service && ! systemctl is-active -q ssh.socket'

echo "== developer mode"
# The boot partition's cmdline.txt and config.txt, for setup.sh's run.
docker run --rm --privileged --platform linux/arm64 -v "$REPO":/repo:ro -v "$DIR":/img:ro -v "$VOL":/work \
  couchmix-image-builder bash /repo/image/check/rootfs-tar.sh "$NAME" boot \
  | docker exec -i "$C" sh -c 'mkdir -p /boot/firmware.stand-in && tar -xf - -C /boot/firmware.stand-in'
python3 image/check/devmode_boot.py --container "$C" --network "$NET" --image "$TAG" --keys "$KEYS" --repo "$REPO" \
  || fails=$((fails + 1))

echo "== Raspberry Pi Imager's OS customisation (Imager 1's firstrun.sh)"
# A boot as Imager 1 leaves the card: its words on cmdline.txt, its
# firstrun.sh beside it (renaming the user, SSH on, as Imager's does, and
# leaving a mark if it runs). In a container systemd takes PID 1's own
# command line as the kernel's, so they go there too.
IC=couchmix-image-imager-$$
imager="systemd.run=/boot/firmware/firstrun.sh systemd.run_success_action=reboot systemd.unit=kernel-command-line.target"
docker create --name "$IC" --hostname couchmix --network "$NET" --privileged --cgroupns=private --platform linux/arm64 \
  --tmpfs /run --tmpfs /run/lock --stop-signal SIGRTMIN+3 "$TAG" /bin/sh -c ": > /etc/fstab; mkdir -p /run/systemd/system;
    for u in $(echo $host_units); do ln -s /dev/null /run/systemd/system/\$u; done; exec /sbin/init $imager" > /dev/null
trap 'docker rm -f "$C" "$IC" > /dev/null 2>&1; docker rmi -f "$TAG" > /dev/null 2>&1;
  docker volume rm -f "$VOL" "$KEYS" > /dev/null 2>&1; docker network rm "$NET" > /dev/null 2>&1; true' EXIT
stage=$(mktemp -d "${TMPDIR:-/tmp}/couchmix-imager.XXXXXX")
docker cp "$C":/boot/firmware.stand-in/cmdline.txt "$stage/cmdline.txt" > /dev/null
printf '%s %s\n' "$(head -n 1 "$stage/cmdline.txt")" "$imager" > "$stage/cmdline.txt.imager"
printf '#!/bin/bash\n# As Imager 1 writes it (its user and SSH parts).\ntouch /root/firstrun-ran\n/usr/lib/userconf-pi/userconf imageruser %s\n/usr/lib/raspberrypi-sys-mods/imager_custom enable_ssh\nrm -f /boot/firmware/firstrun.sh\nsed -i "s| systemd.run.*||g" /boot/firmware/cmdline.txt\nexit 0\n' \
  "'\$5\$x\$y'" > "$stage/firstrun.sh"
chmod 755 "$stage/firstrun.sh"
docker cp "$stage/cmdline.txt.imager" "$IC":/boot/firmware/cmdline.txt > /dev/null
docker cp "$stage/firstrun.sh" "$IC":/boot/firmware/firstrun.sh > /dev/null
rm -rf "$stage"
docker start "$IC" > /dev/null
for i in $(seq 1 240); do
  [ "$(docker inspect -f '{{.State.Running}}' "$IC")" = false ] && break
  sleep 0.5
done
ic() {  # a file from the stopped container, or nothing
  docker cp "$IC:$1" - 2> /dev/null | tar -xOf - 2> /dev/null || true
}
check_ic() {
  if [ "$2" = 0 ]; then echo "PASS $1${3:+: $3}"; else echo "FAIL $1${3:+: $3}"; fails=$((fails + 1)); fi
}
running=$(docker inspect -f '{{.State.Running}}' "$IC")
check_ic "it booted again (systemd rebooted: the container stopped)" "$([ "$running" = false ]; echo $?)"
line=$(ic /boot/firmware/cmdline.txt)
check_ic "Imager's words off cmdline.txt, the rest as it was" \
  "$([ "$line" = "$(docker exec "$C" head -n 1 /boot/firmware.stand-in/cmdline.txt)" ]; echo $?)" "$line"
check_ic "firstrun.sh deleted" "$([ -z "$(ic /boot/firmware/firstrun.sh)" ]; echo $?)"
check_ic "firstrun.sh didn't run (no mark, no rename)" \
  "$([ -z "$(docker cp "$IC":/root/firstrun-ran - 2> /dev/null)" ] && ic /etc/passwd | grep -q '^couchmix:x:1000:'; echo $?)"
log=$(ic /var/log/couchmix-firstboot.log | grep couchmix-no-firstrun | tr '\n' ' ')
check_ic "it said so" "$(echo "$log" | grep -q 'booting again'; echo $?)" "$log"
docker rm -f "$IC" > /dev/null

echo
if [ "$fails" -gt 0 ]; then
  echo "$fails failed"
  exit 1
fi
echo "all passed"
