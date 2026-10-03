#!/bin/sh
# Run slice C in the sim (m4c-sim, from build.sh) and drive it. From spike/:
#
#   docker run --rm --name m4c-run --shm-size=1g -v "$PWD":/spike m4c-sim \
#     sh /spike/proto/c/sim/run.sh screens|home|pads
#
# screens: the fake library supervisor, wtype for keys, grim for PNGs.
# home:    the real supervisor and runner with probe.wasc: CPU and Wayland
#          commits while hidden behind the game, Home latency through the
#          supervisor socket, memory.
# pads:    the fake supervisor, and drive.py standing in for couchmix-input
#          on its socket to send pad presses.
# screens and home run the real couchmix-input (no /dev here, so no pads).
# Output goes to proto/c/out/sim-<mode>/: PNGs, summary.json and every log.
# LAUNCHER_ARGS (e.g. --opaque, --no-meter) go to the launcher, and OUT_TAG
# is added to the output directory's name.
set -eu
MODE=${1:-screens}
export SPIKE=/spike
OUT=$SPIKE/proto/c/out/sim-$MODE${OUT_TAG:-}
rm -rf "$OUT" && mkdir -p "$OUT"

. "$SPIKE/sim/start-labwc.sh"
wlr-randr --output HEADLESS-1 --custom-mode 1920x1080 || echo "can't set 1920x1080"
# A keyboard on the seat from the start (see launcher/screens.sh).
wtype -s 3600000 &
sleep 0.5

RES=/tmp/m4c-results
rm -rf "$RES" && mkdir -p "$RES"
SOCK=$XDG_RUNTIME_DIR/couchmix.sock
CARTS=/tmp/couchmix-carts
rm -rf "$CARTS" && mkdir -p "$CARTS" && cp "$SPIKE"/carts/out/*.wasc "$CARTS"/

if [ "$MODE" != home ]; then
  python3 "$SPIKE/tests/fake_library_supervisor.py" --socket "$SOCK" --carts "$CARTS" \
    --play-seconds 600 > "$RES/fake.out" 2>&1 &
else
  python3 "$SPIKE/supervisor/couchmix_supervisor.py" --no-scope --carts "$CARTS" \
    --results "$RES" --runner-arg=--fullscreen > "$RES/supervisor.out" 2>&1 &
fi
if [ "$MODE" != pads ]; then
  python3 "$SPIKE/input/couchmix_input.py" --results "$RES" > "$RES/input.out" 2>&1 &
fi

# In home mode, log the Wayland requests the launcher makes, to count
# commits while it's hidden.
WL=""
[ "$MODE" = home ] && WL=client
WAYLAND_DEBUG=$WL /opt/electron/electron --no-sandbox --ozone-platform=wayland \
  "$SPIKE/proto/c/app" --results "$RES" ${LAUNCHER_ARGS:-} > "$RES/electron.out" 2> "$RES/electron.wl" &

status=0
python3 "$SPIKE/proto/c/sim/drive.py" "$MODE" --results "$RES" --out "$OUT" || status=$?
cp "$RES"/*.jsonl "$RES"/*.out "$RES"/*.wl "$OUT"/ 2>/dev/null || true
grep -Ev '^\[ *[0-9]+\.[0-9]+\]' "$RES/electron.wl" > "$OUT/electron.err" || true
exit $status
