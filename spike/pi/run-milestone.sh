#!/bin/bash
# Run every milestone 001 measurement on the Pi. Run over SSH while the
# console session (labwc + supervisor + launcher) is up on the TV:
#
#   ssh pi@couchmix.local bash couchmix-spike/pi/run-milestone.sh [--who WHO] [--no-wait]
#
# The KMS baseline runs last because it stops the console session; the
# session comes back afterwards. Results land in ~/couchmix/results/.
#
# It waits while someone else holds the Pi's claim (pi/claim.sh), before
# it starts and again before the KMS baseline; --who, or $COUCHMIX_WHO, is
# your name on it, and goes to the bench too. Run detached (systemd-run),
# it doesn't see your shell's COUCHMIX_WHO: pass --who, or it waits for
# your own claim to run out. --no-wait gives up instead (exit 75).
set -uo pipefail

SPIKE="$HOME/couchmix-spike"
CM="$HOME/couchmix"
RES="$CM/results"
usage="usage: run-milestone.sh [--who WHO] [--no-wait]"
WHO=${COUCHMIX_WHO:-}
NOWAIT=
while [ $# -gt 0 ]; do
  case $1 in
    --who) [ $# -ge 2 ] || { echo "$usage" >&2; exit 2; }; WHO=$2; shift 2 ;;
    --no-wait) NOWAIT=--no-wait; shift ;;
    *) echo "$usage" >&2; exit 2 ;;
  esac
done
[ -z "$WHO" ] || export COUCHMIX_WHO="$WHO"
claim_wait() { python3 "$SPIKE/pi/claim.py" wait ${WHO:+"$WHO"} $NOWAIT || exit $?; }
claim_wait
export XDG_RUNTIME_DIR=/run/user/$(id -u)
export WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-wayland-0}
BENCH=(python3 "$SPIKE/bench/couchmix_bench.py" --results "$RES" --carts "$CM/carts" $NOWAIT)

say() { printf '\n== %s\n' "$*"; }

say "system"
{
  cat /proc/device-tree/model; echo
  uname -a
  grep PRETTY_NAME /etc/os-release
  labwc --version
  dpkg-query -W -f '${Package} ${Version}\n' libgl1-mesa-dri libsdl2-2.0-0 xwayland pipewire 2>/dev/null
  free -m
  vcgencmd measure_temp 2>/dev/null
  vcgencmd get_throttled 2>/dev/null
  cat /sys/fs/cgroup/cgroup.controllers
  wlr-randr 2>/dev/null || true
} | tee "$RES/system.txt"

say "checks"
"${BENCH[@]}" checks --pad uinput --cycles 20

say "perf under labwc"
"${BENCH[@]}" perf --seconds 20 \
  --cart blocks4-wat.wasc --cart probe.wasc --cart hello_gl.wasc --cart apitest.wasc

say "audio"
"${BENCH[@]}" audio --pause-mode sigstop
"${BENCH[@]}" audio --pause-mode coop

say "thermals after the runs"
{ vcgencmd measure_temp; vcgencmd get_throttled; } 2>/dev/null | tee -a "$RES/system.txt"

say "KMS baseline (stops the console session for about two minutes)"
claim_wait
bash "$SPIKE/pi/kms-baseline.sh"

say "done: results in $RES"
