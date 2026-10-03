#!/bin/sh
# On the Pi: measure launcher candidates detached from the SSH session (a
# Wi-Fi drop would kill a foreground run). Output goes to ~/couchmix/m4m/.
#
#   sh ~/couchmix-spike/bench/m004/run-pi.sh "a a2 b c" [m4measure.py options]
#   sh ~/couchmix-spike/bench/m004/run-pi.sh restore
#
# Candidates run one after another in a single transient unit, m4m-run;
# "restore" brings the stand-in launcher back and checks every couchmix
# service is up. Follow along with: tail -f ~/couchmix/m4m/run.log
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
OUT="$HOME/couchmix/m4m"
mkdir -p "$OUT"

if [ "${1:-}" = restore ]; then
  systemctl --user stop couchmix-launcher-a.service couchmix-launcher-a2.service \
    couchmix-launcher-b.service couchmix-launcher-c.service
  systemctl --user start couchmix.target couchmix-launcher.service
  sleep 3
  for u in couchmix-supervisor couchmix-input couchmix-launcher couchmix-bt; do
    printf '%s %s\n' "$u" "$(systemctl --user is-active $u.service)"
  done
  exit 0
fi

CANDS=${1:?usage: run-pi.sh \"a a2 b c\" [options] | restore}
shift
systemd-run --user --unit=m4m-run --collect \
  -p StandardOutput="append:$OUT/run.log" -p StandardError="append:$OUT/run.log" \
  -E XDG_RUNTIME_DIR="/run/user/$(id -u)" -E WAYLAND_DISPLAY=wayland-0 \
  sh -c "for c in $CANDS; do python3 -u '$HERE/m4measure.py' \$c $*; done; sh '$HERE/run-pi.sh' restore"
echo "started m4m-run for: $CANDS (log: $OUT/run.log)"
