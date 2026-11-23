#!/bin/sh
# Run the launcher in the Docker sim under headless labwc at 1920x1080 and
# drive it (drive.py). From the repo root, with the m5-sim image (see the
# Dockerfile here):
#
#   docker run --rm -v "$PWD":/repo m5-sim sh /repo/launcher/sim/run.sh screens
#   docker run --rm -v "$PWD":/repo m5-sim sh /repo/launcher/sim/run.sh real
#   docker run --rm -v "$PWD":/repo m5-sim sh /repo/launcher/sim/run.sh design
#
# screens: the fake library supervisor, couchmix-bt's fake backend and a
# fake couchmix-input socket; every screen, screenshotted with grim. In
# dark with -e APPEARANCE=dark (into sim-screens-dark/).
# design: the same with the fake's design seed (the milestone 014 mockups'
# library): home, All games, a suspended game and its Options menu,
# Settings and pairing in light and dark, each beside its mockup
# (docs/design/shots).
# real: the real supervisor, couchmix-input (no pads: nothing from /dev)
# and the runner; probe.cmx started from home, Home and Resume timed,
# then the bench's home_resume checks with Home through the socket.
# Results, logs and screenshots land in launcher/results/sim-<mode>/.
# launcher/sim/compare.py lays the screens and design shots out beside the
# mockups, in docs/design/compare/.
set -e
MODE=${1:-screens}
APPEARANCE=${APPEARANCE:-light}
REPO=${REPO:-/repo}
export CONSOLE=$REPO/console
. "$CONSOLE/sim/start-labwc.sh"
wlr-randr --output HEADLESS-1 --custom-mode 1920x1080
# labwc draws its pointer into the headless output, where grim sees it:
# out to the bottom-right corner, all but its tip off the screen.
wlrctl pointer move 4000 4000 > /dev/null 2>&1 || true
export SDL_JOYSTICK_DISABLE_UDEV=1
export PYTHONDONTWRITEBYTECODE=1

RESULTS=/tmp/couchmix-results
OUT=$REPO/launcher/results/sim-$MODE
[ "$APPEARANCE" = dark ] && OUT=$OUT-dark
rm -rf "$RESULTS" "$OUT" && mkdir -p "$RESULTS" "$OUT"
CARTS=/tmp/couchmix-carts
rm -rf "$CARTS" && mkdir -p "$CARTS"
cp "$CONSOLE"/carts/out/*.cmx "$CARTS"/

python3 "$CONSOLE/bt/couchmix_bt.py" --backend fake --results "$RESULTS" > "$RESULTS/bt.out" 2>&1 &
if [ "$MODE" = screens ]; then
  python3 "$CONSOLE/tests/fake_library_supervisor.py" --carts "$CARTS" --play-seconds 120 \
    > "$RESULTS/supervisor.out" 2>&1 &
elif [ "$MODE" = design ]; then
  python3 "$CONSOLE/tests/fake_library_supervisor.py" --seed design --play-seconds 600 \
    > "$RESULTS/supervisor.out" 2>&1 &
else
  python3 "$CONSOLE/supervisor/couchmix_supervisor.py" --no-scope \
    --carts "$CARTS" --results "$RESULTS" --runner-arg=--fullscreen \
    --library /tmp/cm/library --downloads /tmp/cm/downloads --saves /tmp/cm/saves \
    > "$RESULTS/supervisor.out" 2>&1 &
  python3 "$CONSOLE/input/couchmix_input.py" --results "$RESULTS" > "$RESULTS/input.out" 2>&1 &
fi
# couchmix-system (the repo's system/), with power as a dry run and a
# stand-in PipeWire; for the screens, a recorded 4K30 TV's wlr-randr too
# (the headless output lists just one mode). A real run has labwc's own.
FAKES=/tmp/couchmix-fakes-bin
rm -rf "$FAKES" && mkdir -p "$FAKES"
ln -s "$REPO/system/sim/bin/wpctl" "$REPO/system/sim/bin/pw-dump" "$REPO/system/sim/bin/pw-play" "$FAKES/"
# wlopm, for the screen going off (milestone 016): the image has none.
ln -s "$REPO/system/sim/bin/wlopm" "$FAKES/"
# nmcli, NetworkManager pretended (milestone 018): the image has neither.
ln -s "$REPO/system/sim/bin/nmcli" "$FAKES/"
rm -f /tmp/couchmix-first-setup
if [ "$MODE" = screens ] || [ "$MODE" = design ]; then
  ln -s "$REPO/system/sim/bin/wlr-randr" "$FAKES/"
fi
# design: the TV the Settings mockup lists (four modes, 1080p60 picked),
# as the fake wlr-randr's state.
if [ "$MODE" = design ]; then
  export COUCHMIX_FAKE_DIR=/tmp/couchmix-fakes
  rm -rf "$COUCHMIX_FAKE_DIR" && mkdir -p "$COUCHMIX_FAKE_DIR"
  cp "$REPO/launcher/sim/design-tv.json" "$COUCHMIX_FAKE_DIR/wlr-randr.json"
fi
PATH="$FAKES:$PATH" PYTHONPATH="$REPO/system" python3 -m couchmix_system --results "$RESULTS" \
  --settings /tmp/couchmix-settings.json --power-dry-run --setup-marker /tmp/couchmix-first-setup \
  > "$RESULTS/system.out" 2>&1 &
# Pin a room for reproducible screenshots at any local time.
STATE=/tmp/couchmix-launcher-state.json
rm -f "$STATE"
if [ "$MODE" = screens ] || [ "$MODE" = design ]; then
  scene=midday
  if [ "$MODE" = screens ] && [ "$APPEARANCE" = dark ]; then scene=late-night; fi
  printf '{"background":"%s"}\n' "$scene" > "$STATE"
fi
# A keyboard on the seat before the launcher's window exists, for wtype.
wtype -s 3600000 &
sleep 0.5
PYTHONPATH="$REPO/launcher" python3 -m couchmix_launcher --results "$RESULTS" --state "$STATE" \
  > "$RESULTS/launcher.out" 2>&1 &

status=0
python3 "$REPO/launcher/sim/drive.py" "$MODE" --results "$RESULTS" --out "$OUT" \
  --appearance "$APPEARANCE" || status=$?
if [ "$MODE" = real ] && [ $status -eq 0 ]; then
  python3 "$CONSOLE/bench/couchmix_bench.py" checks --only home_resume_coop,home_resume_sigstop \
    --pad none --cycles 10 --carts "$CARTS" --results "$RESULTS" || status=$?
fi
cp -r "$RESULTS"/. "$OUT"/
exit $status
