#!/bin/sh
# Run the milestone 001 checks in the sim container (supervisor, Bluetooth
# manager, couchmix-input, launcher). From spike/:
#
#   docker run --rm -u root --privileged -v /dev:/dev --memory=1536m --memory-swap=1536m \
#     -v "$PWD":/spike couchmix-sim sh /spike/sim/run-checks.sh [bench command and args]
#
# With no arguments it runs "checks --pad uinput".
# --privileged and the /dev bind mount let the bench create a uinput gamepad;
# root because without udev the new event node is root-only.
# The container memory limit stands in for the per-game cgroup, since there
# is no systemd here to make scopes.
#
# COUCHMIX_LAUNCHER=<dir> runs the Qt launcher (the repo's launcher/,
# mounted at <dir>) instead of the pygame stand-in. It needs PySide6: use the
# m5-sim image (launcher/sim/Dockerfile). From spike/:
#
#   docker run --rm -u root --privileged -v /dev:/dev --memory=1536m --memory-swap=1536m \
#     -v "$PWD":/spike -v "$PWD/../launcher":/launcher -e COUCHMIX_LAUNCHER=/launcher \
#     m5-sim sh /spike/sim/run-checks.sh
#
# COUCHMIX_SYSTEM=<dir> also runs couchmix-system (the repo's system/,
# mounted at <dir>), with power as a dry run. Where the image has no
# wlr-randr (couchmix-sim) or no PipeWire (either image), the stand-ins in
# <dir>/sim/bin take their place: a recorded 4K30 TV and two HDMI sinks.
# Add -v "$PWD/../system":/system -e COUCHMIX_SYSTEM=/system.
set -e
export SPIKE=/spike
. "$SPIKE/sim/start-labwc.sh"
# No udev in the container; SDL finds the virtual pad through inotify.
export SDL_JOYSTICK_DISABLE_UDEV=1

RESULTS=/tmp/couchmix-results
rm -rf "$RESULTS" && mkdir -p "$RESULTS"
CARTS=/tmp/couchmix-carts
rm -rf "$CARTS" && mkdir -p "$CARTS"
cp "$SPIKE"/carts/out/*.wasc "$CARTS"/
cp "$SPIKE"/carts/thirdparty/*.wasc "$CARTS"/ 2>/dev/null || true

python3 "$SPIKE/supervisor/couchmix_supervisor.py" --no-scope \
  --carts "$CARTS" --results "$RESULTS" --runner-arg=--fullscreen \
  > "$RESULTS/supervisor.out" 2>&1 &
python3 "$SPIKE/bt/couchmix_bt.py" --backend fake --results "$RESULTS" \
  > "$RESULTS/bt.out" 2>&1 &
python3 "$SPIKE/input/couchmix_input.py" --results "$RESULTS" \
  > "$RESULTS/input.out" 2>&1 &
if [ -n "${COUCHMIX_SYSTEM:-}" ]; then
  FAKES=/tmp/couchmix-fakes-bin
  rm -rf "$FAKES" /tmp/couchmix-settings.json && mkdir -p "$FAKES"
  command -v wlr-randr > /dev/null || ln -s "$COUCHMIX_SYSTEM/sim/bin/wlr-randr" "$FAKES/"
  if ! command -v wpctl > /dev/null || ! command -v pw-dump > /dev/null; then
    ln -s "$COUCHMIX_SYSTEM/sim/bin/wpctl" "$COUCHMIX_SYSTEM/sim/bin/pw-dump" "$FAKES/"
  fi
  PATH="$FAKES:$PATH" PYTHONPATH="$COUCHMIX_SYSTEM" python3 -m couchmix_system --results "$RESULTS" \
    --settings /tmp/couchmix-settings.json --power-dry-run > "$RESULTS/system.out" 2>&1 &
fi
if [ -n "${COUCHMIX_LAUNCHER:-}" ]; then
  PYTHONPATH="$COUCHMIX_LAUNCHER" python3 -m couchmix_launcher --results "$RESULTS" \
    > "$RESULTS/launcher.out" 2>&1 &
else
  python3 "$SPIKE/launcher/couchmix_launcher.py" --results "$RESULTS" \
    > "$RESULTS/launcher.out" 2>&1 &
fi

[ $# -eq 0 ] && set -- checks --pad uinput
status=0
python3 "$SPIKE/bench/couchmix_bench.py" "$@" \
  --carts "$CARTS" --results "$RESULTS" || status=$?

mkdir -p "$SPIKE/results/sim"
rm -rf "$SPIKE/results/sim/latest"
cp -r "$RESULTS" "$SPIKE/results/sim/latest"
exit $status
