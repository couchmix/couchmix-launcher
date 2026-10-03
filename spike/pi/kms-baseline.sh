#!/bin/bash
# Frame rate with no compositor: the runner drives KMS directly (GL carts
# through SDL's KMSDRM GL context, wasmcart-native#4). Stops the console
# session (and labwc) first and brings it back after.
set -uo pipefail

CM="$HOME/couchmix"
OUT="$CM/results/kms-baseline"
SPIKE="$HOME/couchmix-spike"
mkdir -p "$OUT"

sudo systemctl stop getty@tty1
sleep 3
pgrep -x labwc && { echo "labwc still running"; sudo systemctl start getty@tty1; exit 1; }

for cart in blocks4-wat probe hello_gl kenney_platformer; do
  for mode in vsync uncapped; do
    extra=()
    [ "$mode" = uncapped ] && extra=(--uncapped)
    frames="$OUT/$cart-$mode.frames"
    # Root, so the runner can become DRM master without a seat session. The
    # heartbeat fd is opened inside sudo because sudo closes fds above 2.
    sudo env SDL_VIDEODRIVER=kmsdrm SDL_AUDIODRIVER=dummy COUCHMIX_HEARTBEAT_FD=3 \
      sh -c 'exec 3>"$1"; shift; exec timeout 22 "$@"' sh "$frames" \
      "$CM/bin/wasmcart-run" "$CM/carts/$cart.wasc" --fullscreen "${extra[@]}" \
      > "$OUT/$cart-$mode.log" 2>&1
    echo "$cart $mode: $(grep -c '^F' "$frames") frames"
  done
done

sudo systemctl start getty@tty1
python3 "$SPIKE/bench/couchmix_bench.py" perf-file "$OUT"/*.frames | tee "$OUT/summary.txt"
