#!/bin/sh
# Inside the couchmix-sim-systemd container (as root): lay out the console tree the
# way pi/setup.sh does, start headless labwc and the user units as "couch",
# then run the checks. Usage, with COUCHMIX_LAUNCHER=<dir> (docker exec -e)
# the repo's launcher/, mounted there, in the m5-sim-systemd image
# (launcher/sim/Dockerfile): couchmix-launcher.service is its unit
# (launcher/systemd), and the checks need it.
#
#   docker exec -e COUCHMIX_LAUNCHER=/launcher cm-sd /console/sim/systemd-run-checks.sh [bench args]
#
# couchmix-bt runs its fake backend, as in the plain sim: there's no BlueZ
# here, so the real one fails until systemd gives up on it, the pairing
# checks find nothing to drive, and in a soak it would be a unit failing
# over and over.
#
# "soak [args]" runs bench/soak.py instead, started the way console/README.md
# starts it on the Pi (systemd-run --user --unit=soak), its output piped
# back here. For it, the couch user gets /dev/uinput for the soak's pad
# (put back after: /dev is the Docker VM's), and the carts are cached in
# /console/results/soak-cache.
set -eu
MODE=checks
[ "${1:-}" = soak ] && MODE=soak
U=couch
H=/home/$U
UID_=$(id -u $U)

install -d -o $U -g $U $H/couchmix $H/couchmix/results $H/.config/systemd/user $H/.config/couchmix $H/.config/labwc
ln -sfn /console $H/couchmix-console
ln -sfn /console/carts/out $H/couchmix/carts
cp /console/pi/systemd/* $H/.config/systemd/user/
if [ -z "${COUCHMIX_LAUNCHER:-}" ]; then
  echo "set COUCHMIX_LAUNCHER to the launcher's directory (the repo's launcher/, mounted): the checks need it" >&2
  exit 2
fi
ln -sfn "$COUCHMIX_LAUNCHER" $H/couchmix-launcher
cp "$COUCHMIX_LAUNCHER/systemd/couchmix-launcher.service" $H/.config/systemd/user/
# With COUCHMIX_SYSTEM=<dir> (the repo's system/, mounted there),
# couchmix-system runs from its own unit, with power as a dry run, and the
# stand-ins in <dir>/sim/bin for a wlr-randr or PipeWire the image lacks.
if [ -n "${COUCHMIX_SYSTEM:-}" ]; then
  ln -sfn "$COUCHMIX_SYSTEM" $H/couchmix-system
  cp "$COUCHMIX_SYSTEM/systemd/couchmix-system.service" $H/.config/systemd/user/
  FAKES=$H/.local/couchmix-fakes
  mkdir -p $FAKES $H/.config/systemd/user/couchmix-system.service.d
  command -v wlr-randr > /dev/null || ln -sfn "$COUCHMIX_SYSTEM/sim/bin/wlr-randr" $FAKES/
  if ! command -v wpctl > /dev/null || ! command -v pw-dump > /dev/null; then
    ln -sfn "$COUCHMIX_SYSTEM/sim/bin/wpctl" "$COUCHMIX_SYSTEM/sim/bin/pw-dump" "$COUCHMIX_SYSTEM/sim/bin/pw-play" $FAKES/
  fi
  printf '[Service]\nEnvironment=PATH=%s:/usr/local/bin:/usr/bin:/bin\nExecStart=\nExecStart=/usr/bin/python3 -m couchmix_system --results %%h/couchmix/results --power-dry-run\n' \
    "$FAKES" > $H/.config/systemd/user/couchmix-system.service.d/sim.conf
  chown -R $U:$U $H/.local
fi
mkdir -p $H/.config/systemd/user/couchmix-bt.service.d
printf '[Service]\nExecStart=\nExecStart=/usr/bin/python3 %%h/couchmix-console/bt/couchmix_bt.py --backend fake --results %%h/couchmix/results\n' \
  > $H/.config/systemd/user/couchmix-bt.service.d/sim.conf
cp /console/pi/labwc/rc.xml $H/.config/labwc/
touch $H/.config/couchmix/reboot-dry-run
rm -rf $H/couchmix/results/*
chown -R $U:$U $H/.config $H/couchmix/results

# Headless labwc as a user service stands in for the tty1 autologin session.
cat > $H/.config/systemd/user/sim-labwc.service <<'EOF'
[Service]
Environment=WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1 LIBGL_ALWAYS_SOFTWARE=1
ExecStart=/usr/bin/labwc
EOF
chown $U:$U $H/.config/systemd/user/sim-labwc.service

for _ in $(seq 1 50); do [ -S /run/user/$UID_/bus ] && break; sleep 0.2; done
as_user() { runuser -u $U -- env XDG_RUNTIME_DIR=/run/user/$UID_ DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$UID_/bus "$@"; }

as_user systemctl --user daemon-reload
as_user systemctl --user start sim-labwc.service
for _ in $(seq 1 50); do [ -S /run/user/$UID_/wayland-0 ] && break; sleep 0.1; done
as_user systemctl --user set-environment WAYLAND_DISPLAY=wayland-0 DISPLAY=:0 \
  SDL_AUDIODRIVER=dummy SDL_JOYSTICK_DISABLE_UDEV=1 LIBGL_ALWAYS_SOFTWARE=1
# Restart, not start: on a second run in the same container the services
# would otherwise go on writing to the logs just deleted above.
as_user systemctl --user restart couchmix.target
sleep 2
as_user systemctl --user --no-pager status couchmix-supervisor.service couchmix-launcher.service | grep -E 'Active|Main PID' || true
echo "user manager controllers: $(cat /sys/fs/cgroup/user.slice/user-$UID_.slice/user@$UID_.service/cgroup.controllers 2>/dev/null)"

# Stand-in for udev, which can't see device events in the container: give
# new input nodes to the input group so the couch user's processes can read
# them, and make couchmix-input's clones' nodes in /dev/couchmix-pads (a
# game's /dev/input) as pi/udev/71-couchmix-pads.rules does, each
# event<slot> for its phys, couchmix/pad<slot>. couchmix-input makes them
# itself only as root (the plain sim); without them every launch waits out
# the supervisor's --pads-wait and the game has no pads. A node whose device
# has gone, or isn't that slot's clone any more, is removed.
# /dev and /sys are the Docker VM's, every container's: another sim's
# clone of the same slot is there too. A node that's a live clone of its
# slot is kept, so the first clone keeps it and two sims don't take it
# from each other ten times a second. (Two sims with pads at once see
# each other's pads and clones anyway: run one at a time.)
# Only nodes that need it are touched: a chgrp or chmod fires inotify's
# IN_ATTRIB on /dev/input even when nothing changes, and couchmix-input
# wakes on it, ten times a second here (the bench's screen_sleep measured
# the launcher at 2.6% of a core while dimmed, 1.7% at five times).
# Without set -e: a failed command must not end the loop for good.
pad_nodes() {
  for d in /sys/class/input/event*; do
    phys=$(cat "$d/device/phys" 2>/dev/null)
    case $phys in
      couchmix/pad[0-9])
        dev=$(cat "$d/dev")
        want=$(printf '%x:%x' "${dev%:*}" "${dev#*:}")
        have=$(stat -c '%t:%T' "/dev/couchmix-pads/event${phys#couchmix/pad}" 2>/dev/null)
        [ "$have" = "$want" ] && continue
        [ -n "$have" ] && [ "$(cat /sys/dev/char/$((0x${have%:*})):$((0x${have#*:}))/device/phys 2>/dev/null)" = "$phys" ] &&
          continue
        sh /console/pi/udev/couchmix-pad-node add "${d##*/}" "${dev%:*}" "${dev#*:}" "$phys"
        ;;
    esac
  done
  for f in /dev/couchmix-pads/event*; do
    [ -c "$f" ] || continue
    major=$((0x$(stat -c %t "$f"))) minor=$((0x$(stat -c %T "$f")))
    [ "$(cat /sys/dev/char/$major:$minor/device/phys 2>/dev/null)" = "couchmix/pad${f##*/event}" ] ||
      sh /console/pi/udev/couchmix-pad-node remove "${f##*/}" "$major" "$minor"
  done
}
( set +e; while sleep 0.1; do
    find /dev/input -maxdepth 1 -name 'event*' \( ! -group input -o ! -perm -g=rw \) \
      -exec chgrp input {} + -exec chmod g+rw {} + 2>/dev/null
    pad_nodes 2>/dev/null
  done ) &
fixer=$!

[ $# -eq 0 ] && set -- checks --pad uinput
status=0
OUT=latest
if [ $MODE = soak ]; then
  shift
  OUT=soak-latest
  uinput_was=
  if [ -e /dev/uinput ]; then
    uinput_was=$(stat -c '%g %a' /dev/uinput)
    chgrp input /dev/uinput && chmod g+rw /dev/uinput
  fi
  as_user systemctl --user reset-failed soak.service 2>/dev/null || true
  as_user systemd-run --user --unit=soak --collect --quiet --pipe -p TimeoutStopSec=300 \
    python3 /console/bench/soak.py run --results $H/couchmix/results \
    --cache /console/results/soak-cache "$@" || status=$?
  if [ -n "$uinput_was" ]; then
    chgrp "${uinput_was% *}" /dev/uinput
    chmod "${uinput_was#* }" /dev/uinput
  fi
else
  as_user env WAYLAND_DISPLAY=wayland-0 python3 /console/bench/couchmix_bench.py "$@" \
    --carts $H/couchmix/carts --results $H/couchmix/results || status=$?
fi

kill $fixer 2>/dev/null || true
# The bench's pads have gone, and their clones with them: no node is left
# in the Docker VM's /dev for the next container.
sleep 0.5
pad_nodes 2>/dev/null || true
mkdir -p /console/results/sim-systemd
rm -rf /console/results/sim-systemd/$OUT
cp -r $H/couchmix/results /console/results/sim-systemd/$OUT
exit $status
