#!/bin/bash
# Run each slot in a new systemd container and carry only the DATA volume
# across A -> B -> A. Called by image/test-firstboot.sh for gated builds.
set -euo pipefail
adir=$1 name=$2 tag_a=$3
repo=$(cd "$(dirname "$0")/../.." && pwd)
data=couchmix-ab-state-$$
tag_b=couchmix-ab-b:$$
con=couchmix-ab-runtime-$$
tmp=$(mktemp -d)
clean() {
  if [ "$?" -ne 0 ]; then
    docker exec "$con" systemctl --failed --no-legend --plain >&2 || true
    docker exec "$con" journalctl --no-pager -b -n 100 -u couchmix-data -u couchmix-firstboot -u couchmix-devmode-boot >&2 || true
  fi
  docker rm -f "$con" >/dev/null 2>&1 || true
  docker volume rm "$data" >/dev/null 2>&1 || true
  docker image rm -f "$tag_b" >/dev/null 2>&1 || true
  rm -rf "$tmp"
}
trap clean EXIT
docker volume create "$data" >/dev/null
docker run --rm --log-driver=none --privileged --platform "$IMAGE_PLATFORM" -v "$adir":/img:ro -v "$repo":/repo:ro \
  "$BUILDER" bash /repo/image/check/rootfs-tar.sh "$name" slot-b |
    docker import --platform "$IMAGE_PLATFORM" - "$tag_b" >/dev/null

# Mask device management that would operate on the Docker VM or requires
# hardware. PID 1 still starts the real DATA, SSH and developer mode units.
boot() {
  docker run -d --name "$con" --hostname couchmix --privileged --network none \
    --cgroupns=private --platform "$IMAGE_PLATFORM" --stop-signal SIGRTMIN+3 \
    -v "$data":/data -v "$repo/image/ab/check-library.py":/check-library.py:ro --tmpfs /run --tmpfs /run/lock --tmpfs /boot/couchmix-card \
    "$1" bash -ec '
      # Expose the regular file from the slot so profile restoration can
      # replace it atomically, just as it does on the card.
      if mountpoint -q /etc/hostname; then umount /etc/hostname; fi
      sed -i "/x-systemd.requires=couchmix-data.service/!d" /etc/fstab
      mkdir -p /run/systemd/system
      for u in NetworkManager.service NetworkManager-wait-online.service bluetooth.service couchmix-wifi-restore.service \
        systemd-zram-setup@.service dev-zram0.swap systemd-sysctl.service systemd-timesyncd.service \
        systemd-modules-load.service systemd-udev-trigger.service armbian-zram-config.service \
        armbian-hardware-optimize.service armbian-hardware-monitor.service rpi-setup-loop@.service \
        rpi-resize-swap-file.service rpi-zram-writeback.service getty@tty1.service \
        sshswitch.service apparmor.service couchmix-update-confirm.service couchmix-update-deadline.service; do
        ln -sf /dev/null /run/systemd/system/"$u"
      done
      exec /sbin/init' >/dev/null
  for _ in $(seq 1 120); do
    docker exec "$con" test -S /run/systemd/private 2>/dev/null && break
    sleep 0.5
  done
  docker exec "$con" timeout 120 systemctl start couchmix-firstboot.service couchmix-devmode-boot.service
  docker exec "$con" grep -Fxq "SLOT=$2" /etc/couchmix-release
  docker exec "$con" mountpoint -q /home/couchmix
}

stop() {
  docker stop -t 30 "$con" >/dev/null
  docker rm "$con" >/dev/null
}

inventory() {
  docker exec "$con" bash -euo pipefail -c 'sha256sum /data/system/console-id /etc/ssh/ssh_host_ed25519_key.pub \
    /home/couchmix/.ssh/authorized_keys /home/couchmix/couchmix/settings.json \
    /home/couchmix/couchmix/saves/ota-test \
    /var/lib/bluetooth/test-controller/info /etc/NetworkManager/system-connections/* \
    /var/lib/couchmix-devmode/state.json | sort;
    runuser -u couchmix -- python3 /check-library.py verify;
    readlink /etc/localtime; test -f /etc/sudoers.d/couchmix-dev;
    grep -Fxq ota-console /etc/hostname; test "$(hostname)" = ota-console;
    id -nG couchmix | tr " " "\n" | sort;
    id -nG couchmix | tr " " "\n" | grep -Fxq systemd-journal;
    runuser -u couchmix -- ssh-keygen -l -f /etc/ssh/ssh_host_ed25519_key.pub;
    for private in /etc/ssh/ssh_host_*_key; do
      if runuser -u couchmix -- test -r "$private"; then exit 1; fi
    done'
}

boot "$tag_a" A
# Evaluate the actual policy with the unattended user manager's privileges,
# before the card grants system access. No unit or block write is started.
docker exec "$con" bash -ec '
  runuser -u couchmix -- sleep 120 &
  runner=$!
  trap "kill $runner 2>/dev/null || true" EXIT
  for i in $(seq 1 40); do
    pid=$(pgrep -u couchmix -P "$runner" -x sleep) && break
    sleep 0.2
  done
  test -n "$pid"
  authorize() {
    pkcheck --action-id org.freedesktop.systemd1.manage-units --process "$pid" \
      --detail unit "$1" --detail verb "$2"
  }
  # pkcheck exits 1 for denial, 2 when extra authentication is required.
  denied() { local rc=0; authorize "$@" || rc=$?; test "$rc" = 1 || test "$rc" = 2; }
  authorize couchmix-update-install.service start
  authorize couchmix-update-rollback.service start
  denied couchmix-update-install.service stop
  denied couchmix-update-confirm.service start
  denied ssh.service start'
docker diff "$con" | sort > "$tmp/before"
docker exec "$con" bash -ec '
  mkdir -p /run/ab-test /var/lib/bluetooth/test-controller
  ssh-keygen -q -t ed25519 -N "" -f /run/ab-test/computer
  cp /run/ab-test/computer.pub /boot/couchmix-card/couchmix-dev.pub
  touch /boot/couchmix-card/couchmix-system-dev
  printf "%s\n" "{\"ssid\":\"test-network\",\"psk\":\"test-password\"}" > /boot/couchmix-card/couchmix-wifi.json
  chmod 600 /boot/couchmix-card/couchmix-wifi.json
  systemctl restart couchmix-devmode-boot.service
  test -f /etc/sudoers.d/couchmix-dev
  runuser -u couchmix -- sh -ec '\''cd ~/couchmix; rm -f first-setup;
    echo "{}" > settings.json; echo saved > saves/ota-test;
    python3 /check-library.py seed'\''
  printf "[General]\nName=Test controller\n" >/var/lib/bluetooth/test-controller/info
  ln -sfn ../usr/share/zoneinfo/Asia/Tokyo /etc/localtime
  printf "%s\n" ota-console >/etc/hostname
  hostname ota-console
  systemctl start couchmix-profile.service'
inventory > "$tmp/expected"
docker diff "$con" | sort > "$tmp/after"
# Changes to real slot files from developer mode, hostname and timezone are explicitly
# re-materialized. Every game, credential, pairing and setting written above
# should have gone through a bind mount. Flag newly written paths otherwise.
if comm -13 "$tmp/before" "$tmp/after" | cut -c3- | grep -Ev \
  '^(/etc(/(localtime|hostname|group-?|gshadow-?|sudoers\.d(/couchmix-dev)?|ssh(/sshd_config\.d(/00-couchmix-dev\.conf)?)?|systemd(/system(/(sshd\.service|multi-user\.target\.wants(/ssh\.service)?))?)?))?|/var(/log(/(auth\.log|wtmp|lastlog))?)?)$'; then
  echo "unexpected slot writes during per-console state audit" >&2
  exit 1
fi
docker exec "$con" bash -eu -c '
  /usr/local/libexec/couchmix-dev-override enable
  runuser -u couchmix -- touch /opt/couchmix/slot-a-only
  /usr/local/libexec/couchmix-dev-override disable
  test ! -e /opt/couchmix/slot-a-only'
stop
for next in B A; do
  tag=$tag_a
  if [ "$next" = B ]; then tag=$tag_b; fi
  boot "$tag" "$next"
  inventory > "$tmp/current"
  diff -u "$tmp/expected" "$tmp/current"
  docker exec "$con" test ! -e /home/couchmix/couchmix/first-setup
  if [ "$next" = B ]; then
    docker exec "$con" bash -eu -c '
      /usr/local/libexec/couchmix-dev-override enable
      mountpoint -q /opt/couchmix
      test ! -e /opt/couchmix/slot-a-only
      cmp /data/system/dev-override-base /etc/couchmix-release
      /usr/local/libexec/couchmix-dev-override disable'
  fi
  stop
done
echo "PASS A -> B -> A identity, hostname, SSH pairing, developer access, library, saves, Wi-Fi, Bluetooth and timezone"
