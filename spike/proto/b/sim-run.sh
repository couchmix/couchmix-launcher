#!/bin/sh
# Run slice B in the Docker sim under headless labwc at 1920x1080. From spike/:
#
#   docker build -t m4b-sim proto/b
#   docker run --rm -v "$PWD":/spike m4b-sim sh /spike/proto/b/sim-run.sh screens
#   docker run --rm -v "$PWD":/spike m4b-sim sh /spike/proto/b/sim-run.sh real
#
# screens: the fake library supervisor and a fake couchmix-input socket.
# real: the real supervisor, couchmix-input (no pads: no /dev here) and the
# runner, then the bench's home_resume checks with Home through the socket.
# Results and screenshots land in results/sim/proto-b-<mode>/.
set -e
MODE=${1:-screens}
export SPIKE=/spike
. "$SPIKE/sim/start-labwc.sh"
wlr-randr --output HEADLESS-1 --custom-mode 1920x1080
export SDL_JOYSTICK_DISABLE_UDEV=1

RESULTS=/tmp/couchmix-results
OUT=$SPIKE/results/sim/proto-b-$MODE
rm -rf "$RESULTS" "$OUT" && mkdir -p "$RESULTS" "$OUT"
CARTS=/tmp/couchmix-carts
rm -rf "$CARTS" && mkdir -p "$CARTS"
cp "$SPIKE"/carts/out/*.wasc "$CARTS"/

if [ "$MODE" = screens ]; then
  python3 "$SPIKE/tests/fake_library_supervisor.py" --carts "$CARTS" --play-seconds 120 \
    > "$RESULTS/supervisor.out" 2>&1 &
else
  python3 "$SPIKE/supervisor/couchmix_supervisor.py" --no-scope \
    --carts "$CARTS" --results "$RESULTS" --runner-arg=--fullscreen \
    --library /tmp/cm/library --downloads /tmp/cm/downloads --saves /tmp/cm/saves \
    > "$RESULTS/supervisor.out" 2>&1 &
  python3 "$SPIKE/input/couchmix_input.py" --results "$RESULTS" > "$RESULTS/input.out" 2>&1 &
fi
sleep 0.5
python3 "$SPIKE/proto/b/couchmix_launcher_b.py" --results "$RESULTS" > "$RESULTS/launcher.out" 2>&1 &

status=0
python3 "$SPIKE/proto/b/sim_drive.py" "$MODE" --results "$RESULTS" --out "$OUT" || status=$?
if [ "$MODE" = real ] && [ $status -eq 0 ]; then
  python3 "$SPIKE/bench/couchmix_bench.py" checks --only home_resume_coop,home_resume_sigstop \
    --pad none --cycles 10 --carts "$CARTS" --results "$RESULTS" || status=$?
fi
cp -r "$RESULTS"/. "$OUT"/
exit $status
