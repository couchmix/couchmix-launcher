#!/bin/bash
# The first boot without hardware: the image's root
# filesystem booted in a container with systemd as PID 1, twice. Checks what
# couchmix-firstboot does on the first boot (linger, its log), that it
# disables itself and doesn't run on the second, that developer mode comes
# on by default (SSH for keys only, with none yet, and sudo) and stays on,
# and that Raspberry Pi OS makes the per-device state the image leaves out.
# Then the time zone: its never-chosen marker, and the polkit rule that lets
# the console's user set it through timedated (and nothing else of
# timedated's), as couchmix-system does. Then developer mode, on the image
# as it is (check/devmode_boot.py): off, then on
# from a key on the boot partition, a computer paired over the container
# network (couchmix-dev find and pair, allowed as the TV would), the
# bench's extras, setup.sh run on it as deploy.sh does, and off. Then Raspberry Pi
# Imager's OS customisation (Imager 1's firstrun.sh through systemd.run=),
# booted in a container of its own: ignored. Then the reboot fallback, in
# another: a launcher that keeps failing logs a reboot under the dev Pi's
# dry-run file, and without it (the image's way) reboots the console. The
# image file isn't written: the containers' changes go with them.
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
BOARD=$(docker run --rm --platform linux/arm64 "$TAG" sh -c 'sed -n "s/^BOARD=//p" /etc/couchmix-release' | head -n 1)
BOARD_FAMILY=$(docker run --rm --platform linux/arm64 "$TAG" sh -c 'sed -n "s/^BOARD_FAMILY=//p" /etc/couchmix-release' | head -n 1)
: "${BOARD:?the image's /etc/couchmix-release names no BOARD}"
: "${BOARD_FAMILY:?the image's /etc/couchmix-release names no BOARD_FAMILY}"
BOOT_DIR=/boot/firmware
[ "$BOARD_FAMILY" = armbian-rk3588 ] && BOOT_DIR=/boot
echo "== first boot ($BOARD, $BOARD_FAMILY)"
# The container is privileged and shares the Docker VM's kernel: what
# would change the VM rather than the container (swap on a loop device,
# sysctls, kernel modules, AppArmor profiles, the clock, its consoles) is
# masked for the run, in /run, which isn't the image's.
host_units="rpi-setup-loop@.service rpi-resize-swap-file.service systemd-zram-setup@.service dev-zram0.swap
  rpi-zram-writeback.service rpi-zram-writeback.timer systemd-sysctl.service systemd-modules-load.service
  systemd-timesyncd.service apparmor.service console-setup.service keyboard-setup.service setvtrgb.service
  getty@tty1.service serial-getty@.service systemd-udev-trigger.service systemd-growfs-root.service
  rpi-eeprom-update.service armbian-zram-config.service armbian-hardware-optimize.service
  armbian-hardware-monitor.service armbian-resize-filesystem.service armbian-led-state.service
  fake-hwclock.service fake-hwclock-load.service fake-hwclock-save.service
  NetworkManager.service NetworkManager-wait-online.service"
# timedated, setting a zone, also tells the kernel its offset (settimeofday):
# here the Docker VM's. Without CAP_SYS_TIME that fails, and it goes on.
prelude=": > /etc/fstab; mkdir -p /run/systemd/system/systemd-timedated.service.d;
  printf '[Service]\\nCapabilityBoundingSet=\\n' > /run/systemd/system/systemd-timedated.service.d/50-no-clock.conf;
  for u in $(echo $host_units); do ln -s /dev/null /run/systemd/system/\$u; done"
docker run -d --name "$C" --hostname couchmix --network "$NET" --privileged --cgroupns=private --platform linux/arm64 \
  --tmpfs /run --tmpfs /run/lock --stop-signal SIGRTMIN+3 \
  "$TAG" /bin/sh -c "$prelude; exec /sbin/init" > /dev/null
boot
after=$(links in_c)
changed=$(diff <(echo "$before") <(echo "$after") | grep '^[<>]' || true)
unexpected=$(echo "$changed" | grep -v -e '^< .*/multi-user.target.wants/couchmix-firstboot.service ' \
  -e '^< .*/sysinit.target.wants/rpi-resize.service ' \
  -e '^< .*/basic.target.wants/armbian-resize-filesystem.service ' \
  -e '^> .*/multi-user.target.wants/ssh.service ' -e '^> /etc/systemd/system/sshd.service ' | grep . || true)
if [ -z "$unexpected" ]; then
  echo "PASS the first boot enabled only SSH (developer mode, by default), and disabled only first-boot units: $(echo "$changed" | tr '\n' ' ')"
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
check "SSH on and enabled (developer mode, by default), its socket not" 'systemctl is-active -q ssh.service &&
   test "$(systemctl is-enabled ssh.service)" = enabled && test "$(systemctl is-enabled ssh.socket)" = disabled'
if [ "$BOARD_FAMILY" = rpi ]; then
  check "userconfig and systemd-networkd stay disabled" \
    'test "$(systemctl is-enabled userconfig.service systemd-networkd.service | sort -u)" = disabled'
else
  check "armbian-firstrun masked and systemd-networkd disabled" \
    'test "$(systemctl is-enabled armbian-firstrun.service)" = masked &&
     test "$(systemctl is-enabled systemd-networkd.service)" = disabled'
fi
check "sshd listens on port 22" 'ss -Hltn "sport = :22" | grep -q .'
check "no key to get in with yet" '! test -s /home/couchmix/.ssh/authorized_keys'
check "SSH host keys made on the first boot" 'ls /etc/ssh/ssh_host_*_key.pub'
if [ "$BOARD_FAMILY" = rpi ]; then
  check "the rename wizard didn't run" 'test "$(systemctl show -P ExecMainStartTimestampMonotonic userconfig.service)" = 0'
fi
check "the first-time setup's marker is still there" 'test -f /home/couchmix/couchmix/first-setup'
check "the time zone's never-chosen marker, the user's" \
  'test "$(stat -c %U /home/couchmix/couchmix/time-zone-auto)" = couchmix'
if [ "$BOARD_FAMILY" = rpi ]; then
  check "the time zone Raspberry Pi OS's until it's looked up" 'readlink /etc/localtime | grep "/Europe/London$"'
else
  check "the time zone the base OS's until it's looked up" 'readlink /etc/localtime | grep "/zoneinfo/"'
fi
check "sudo for couchmix (developer mode)" 'runuser -u couchmix -- sudo -n true'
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
check "developer mode on by default, without the extras" \
  'test "$(systemctl is-enabled couchmix-devmode-boot.service)" = enabled &&
   python3 /usr/local/libexec/couchmix-devmode status | python3 -c "import json, sys; d = json.load(sys.stdin);
assert d[\"on\"] and d[\"how\"] == \"default\" and d[\"extras\"][\"state\"] == \"none\" and d[\"locked\"] is None
assert d[\"user\"] == \"couchmix\", d"'

echo "== second boot"
docker restart -t 20 "$C" > /dev/null
boot
check "couchmix-firstboot didn't run again" \
  'test "$(systemctl show -P ExecMainStartTimestampMonotonic couchmix-firstboot.service)" = 0 &&
   test "$(grep -c "first boot of" /var/log/couchmix-firstboot.log)" = 1'
check "the user manager is up at boot (linger)" 'systemctl is-active user@1000.service'
check "SSH still on" 'systemctl is-active -q ssh.service'
check "couchmix-devmode-boot didn't run again (the state's there)" \
  'test "$(systemctl show -P ConditionResult couchmix-devmode-boot.service)" = no'
check "the time zone's marker still there" 'test -f /home/couchmix/couchmix/time-zone-auto'

echo "== the time zone"
# As the console's user, outside any seat session (as couchmix-system runs,
# from the user manager, whose own session, class manager, has no seat):
# polkit's rule, not a session's say-so.
check "couchmix may set the time zone through timedated, with no seat session and no password" \
  'test -z "$(loginctl list-sessions --no-legend | grep -w couchmix | grep -vw manager)" &&
   runuser -u couchmix -- timedatectl --no-ask-password set-timezone America/New_York &&
   readlink /etc/localtime | grep "/America/New_York$"'
check "and nothing else of timedated's (polkit, for a process of couchmix's)" \
  'runuser -u couchmix -- sleep 30 > /dev/null 2>&1 & sleep 0.5; pid=$(pgrep -u couchmix -n -x sleep);
   ok=0; pkcheck --action-id org.freedesktop.timedate1.set-timezone --process "$pid" > /dev/null 2>&1 || ok=1
   for a in set-time set-ntp set-local-rtc; do
     if pkcheck --action-id org.freedesktop.timedate1.$a --process "$pid" > /dev/null 2>&1; then
       echo "$a allowed"; ok=1
     else echo "$a refused"; fi
   done; kill "$pid"; exit $ok'
tz_ask() {  # a command to the image's couchmix-system, as its user
  in_c runuser -u couchmix -- env XDG_RUNTIME_DIR=/run/user/1000 PYTHONPATH=/home/couchmix/couchmix-system \
    python3 -m couchmix_system --send "$1"
}
in_c runuser -u couchmix -- env XDG_RUNTIME_DIR=/run/user/1000 systemctl --user start couchmix-system.service \
  || true
for i in $(seq 1 60); do
  in_c test -S /run/user/1000/couchmix-system.sock && break
  sleep 0.5
done
tz=$(tz_ask '{"cmd": "time_zone"}' 2> /dev/null || true)
check_tz() {  # check_tz NAME PYTHON-EXPRESSION over the reply r
  if echo "$tz" | python3 -c "import json, sys; r = json.load(sys.stdin); sys.exit(0 if ($2) else 1)" 2> /dev/null; then
    echo "PASS $1"
  else
    echo "FAIL $1: $(echo "$tz" | head -c 400 | tr '\n' ' ')"
    fails=$((fails + 1))
  fi
}
check_tz "couchmix-system: never chosen, so looked up once online (offline here: NetworkManager masked)" \
  'r["time_zone"]["auto"] is True and r["time_zone"]["zone"] == "America/New_York" and r["time_zone"]["how"] is None'
check_tz "couchmix-system: the picker's zones, tzdata's (Los Angeles among them)" \
  'len(r["zones"]) > 300 and ["America/Los_Angeles", "Americas", "Los Angeles", "United States"] in r["zones"]'
tz=$(tz_ask '{"cmd": "time_zone", "set": "Asia/Tokyo"}' 2> /dev/null || true)
check_tz "couchmix-system takes the household's choice" 'r["ok"] is True'
for i in $(seq 1 40); do
  tz=$(tz_ask '{"cmd": "time_zone"}' 2> /dev/null || true)
  echo "$tz" | grep -q '"how": "chosen"' && break
  sleep 0.5
done
check_tz "set through timedated as the user: never looked up after" \
  'r["time_zone"]["zone"] == "Asia/Tokyo" and r["time_zone"]["how"] == "chosen" and not r["time_zone"]["auto"]'
check "the zone in use, and the marker gone" \
  'readlink /etc/localtime | grep "/Asia/Tokyo$" && test ! -e /home/couchmix/couchmix/time-zone-auto'
check "how it was set kept, the user's" \
  'test "$(stat -c %U /home/couchmix/couchmix/time-zone.json)" = couchmix && cat /home/couchmix/couchmix/time-zone.json'
in_c runuser -u couchmix -- env XDG_RUNTIME_DIR=/run/user/1000 systemctl --user restart couchmix-system.service \
  || true
tz=
for i in $(seq 1 60); do
  tz=$(tz_ask '{"cmd": "time_zone"}' 2> /dev/null || true)
  [ -n "$tz" ] && break
  sleep 0.5
done
check_tz "couchmix-system started again: still chosen, and said so (Settings' note)" \
  'r["time_zone"]["zone"] == "Asia/Tokyo" and r["time_zone"]["how"] == "chosen" and not r["time_zone"]["auto"]'

echo "== developer mode"
# The boot partition's config files, for setup.sh's run.
docker run --rm --privileged --platform linux/arm64 -v "$REPO":/repo:ro -v "$DIR":/img:ro -v "$VOL":/work \
  couchmix-image-builder bash /repo/image/check/rootfs-tar.sh "$NAME" boot \
  | docker exec -i "$C" sh -c "mkdir -p ${BOOT_DIR}.stand-in && tar -xf - -C ${BOOT_DIR}.stand-in"
python3 image/check/devmode_boot.py --container "$C" --network "$NET" --image "$TAG" --keys "$KEYS" --repo "$REPO" \
  --boot-dir "$BOOT_DIR" || fails=$((fails + 1))

if [ "$BOARD_FAMILY" = rpi ]; then
echo "== Raspberry Pi Imager's OS customisation (Imager 1's firstrun.sh)"
# A boot as Imager 1 leaves the card: its words on cmdline.txt, its
# firstrun.sh beside it (renaming the user, SSH on, as Imager's does, and
# leaving a mark if it runs). In a container systemd takes PID 1's own
# command line as the kernel's, so they go there too.
IC=couchmix-image-imager-$$
imager="systemd.run=/boot/firmware/firstrun.sh systemd.run_success_action=reboot systemd.unit=kernel-command-line.target"
docker create --name "$IC" --hostname couchmix --network "$NET" --privileged --cgroupns=private --platform linux/arm64 \
  --tmpfs /run --tmpfs /run/lock --stop-signal SIGRTMIN+3 "$TAG" /bin/sh -c "$prelude; exec /sbin/init $imager" > /dev/null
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
else
IC=couchmix-image-imager-$$
check_ic() {
  if [ "$2" = 0 ]; then echo "PASS $1${3:+: $3}"; else echo "FAIL $1${3:+: $3}"; fails=$((fails + 1)); fi
}
fi

echo "== the reboot fallback (a launcher that keeps failing)"
# The launcher's unit: five failures in a minute, then OnFailure= starts
# couchmix-reboot@, which reboots the console, or only logs it while the
# dev Pi's ~/.config/couchmix/reboot-dry-run is there (or within 5 minutes
# of boot: the Docker VM's uptime here). With no display the launcher fails
# at once, as a broken one would. On a Pi, polkit lets the user of the
# autologin's seat session reboot (allow_active); the container has no
# seat or tty1, so a rule here stands in for that session.
RC=couchmix-image-reboot-$$
trap 'docker rm -f "$C" "$IC" "$RC" > /dev/null 2>&1; docker rmi -f "$TAG" > /dev/null 2>&1;
  docker volume rm -f "$VOL" "$KEYS" > /dev/null 2>&1; docker network rm "$NET" > /dev/null 2>&1; true' EXIT
docker run -d --name "$RC" --hostname couchmix --network "$NET" --privileged --cgroupns=private --platform linux/arm64 \
  --tmpfs /run --tmpfs /run/lock --stop-signal SIGRTMIN+3 "$TAG" /bin/sh -c "$prelude; exec /sbin/init" > /dev/null
rc_x() { docker exec "$RC" "$@"; }
rc_user() { rc_x runuser -u couchmix -- env XDG_RUNTIME_DIR=/run/user/1000 "$@"; }
for i in $(seq 1 120); do rc_x test -S /run/systemd/private 2> /dev/null && break; sleep 0.5; done
echo "booted: $(rc_x timeout 300 systemctl is-system-running --wait 2>&1 || true)"
for i in $(seq 1 60); do rc_x test -S /run/user/1000/bus && break; sleep 0.5; done
docker exec -i "$RC" sh -c 'cat > /etc/polkit-1/rules.d/00-test-seat-session.rules' <<'RULE'
// The test's (image/test-firstboot.sh), in this container only: what the
// autologin's seat session gives the console's user on a Pi.
polkit.addRule(function(action, subject) {
    if (subject.user == "couchmix" && action.id == "org.freedesktop.login1.reboot") {
        return polkit.Result.YES;
    }
});
RULE
check_ic "the stand-in rule in place" "$(rc_x grep -q login1.reboot /etc/polkit-1/rules.d/00-test-seat-session.rules; echo $?)"
up=$(rc_x cut -d. -f1 /proc/uptime)
if [ "$up" -lt 310 ]; then
  echo "(the Docker VM has been up $up s: waiting until the fallback's 5 minutes are past)"
  sleep $((310 - up))
fi
log=/home/couchmix/couchmix/results/reboot.log
crash_loop() {  # start the launcher, and wait for couchmix-reboot@ to have done its part
  rc_user systemctl --user reset-failed couchmix-launcher.service > /dev/null 2>&1 || true
  rc_user systemctl --user start couchmix-launcher.service > /dev/null 2>&1 || true
  for i in $(seq 1 180); do
    [ "$(docker inspect -f '{{.State.Running}}' "$RC")" = false ] && return
    rc_x grep -q "$1" "$log" 2> /dev/null && return
    sleep 0.5
  done
}
rc_x runuser -u couchmix -- touch /home/couchmix/.config/couchmix/reboot-dry-run
crash_loop "would reboot"
check_ic "with the dev Pi's dry-run file: the reboot logged, not done" \
  "$(rc_x grep -q 'would reboot: couchmix-launcher.service failed repeatedly' "$log" &&
     [ "$(docker inspect -f '{{.State.Running}}' "$RC")" = true ]; echo $?)" \
  "$(rc_x tail -n 1 "$log" 2> /dev/null)"
rc_x rm -f /home/couchmix/.config/couchmix/reboot-dry-run
crash_loop "^NEVER"  # until it stops
for i in $(seq 1 120); do
  [ "$(docker inspect -f '{{.State.Running}}' "$RC")" = false ] && break
  sleep 0.5
done
rlog=$(docker cp "$RC:$log" - 2> /dev/null | tar -xOf - 2> /dev/null || true)
check_ic "without it, as on the image: the launcher failing again and again reboots the console (the container stopped)" \
  "$([ "$(docker inspect -f '{{.State.Running}}' "$RC")" = false ] &&
     echo "$rlog" | grep -q 'rebooting: couchmix-launcher.service failed repeatedly'; echo $?)" \
  "$(echo "$rlog" | tail -n 1)"
docker rm -f "$RC" > /dev/null

echo
if [ "$fails" -gt 0 ]; then
  echo "$fails failed"
  exit 1
fi
echo "all passed"
