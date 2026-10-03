#!/bin/sh
# Slice A in the sim: every screen, then Home through the supervisor socket.
# From spike/ (no /dev, no uinput: the keyboard stands in for a pad):
#
#   docker run --rm -u root -v "$PWD":/spike couchmix-sim sh /spike/proto/a/sim-screens.sh [sw|gpu]
#
# Runs the real supervisor (dev carts), couchmix-input (no pads here) and
# the launcher at 1920x1080 under headless labwc, drives it with wtype and
# saves PNGs with grim to results/proto-a/<renderer>/. Then the fake library
# supervisor, for a library with games in it. Then sim_check.py home: Home
# and Resume latency over 20 rounds, presents and Wayland commits while the
# game is in front (both must be 0), and the launcher's memory. Last, a
# kill -9 and restart, and its CPU animating, still and hidden. The JSON
# lands beside the PNGs. Look at the PNGs. Sim numbers say nothing about
# the Pi: llvmpipe and pixman do all the GPU's work here.
set -eu
R=${1:-sw}
export SPIKE=${SPIKE:-/spike}
A=$SPIKE/proto/a
OUT=${OUT:-$SPIKE/results/proto-a/$R}
mkdir -p "$OUT"
rm -f "$OUT"/*.png

if [ "$(id -u)" = 0 ] && ! command -v wlr-randr >/dev/null; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq >/dev/null && apt-get install -y -qq wlr-randr wl-clipboard >/dev/null || true
fi

. "$SPIKE/sim/start-labwc.sh"
wlr-randr --output HEADLESS-1 --custom-mode 1920x1080
# A keyboard on the seat before the launcher starts (see launcher/screens.sh).
wtype -s 3600000 &
sleep 0.5

RES=/tmp/proto-a-results
rm -rf "$RES" && mkdir -p "$RES"
CARTS=/tmp/proto-a-carts
rm -rf "$CARTS" && mkdir -p "$CARTS" && cp "$SPIKE"/carts/out/*.wasc "$CARTS"/
SOCK=$XDG_RUNTIME_DIR/couchmix.sock

python3 "$SPIKE/supervisor/couchmix_supervisor.py" --no-scope --carts "$CARTS" --results "$RES" \
  --runner-arg=--fullscreen > "$RES/supervisor.out" 2>&1 &
SUP=$!
python3 "$SPIKE/input/couchmix_input.py" --results "$RES" > "$RES/input.out" 2>&1 &
WAYLAND_DEBUG=client python3 -X faulthandler "$A/launcher_a.py" --renderer "$R" --results "$RES" \
  > "$RES/launcher.out" 2> "$RES/wayland.log" &
LAUNCHER=$!
sleep 3
wlrctl toplevel focus app_id:couchmix-launcher || true

key() {  # key NAME [COUNT]
  n=${2:-1}
  while [ "$n" -gt 0 ]; do
    wtype -k "$1"
    sleep 0.2
    n=$((n - 1))
  done
}
shot() {
  sleep "${2:-0.6}"
  grim "$OUT/$1.png"
  echo "shot $1"
}
sup() { python3 "$A/sim_check.py" send "$@" --socket "$SOCK"; }

# The library: six dev carts, then samples.
shot 01-library
key Right 2; key Down; shot 02-library-moved
key F2; shot 03-toast 0.35
key Up 2; shot 04-add-focused 0.3

# The URL keyboard.
key Return; shot 05-add
key Down 2; key Right 3; key Return; key Tab
wtype "example.com/Games/space-demo.wasc"
shot 06-add-typed
key Down 3; shot 07-add-keys 0.3
key Escape

# A game page, then play probe (dev cart 5: probe.wasc).
key Down; key Right 2; key Return; shot 08-page 0.8
key Return; sleep 3
shot 09-game-running
# Home through the socket, as couchmix-input sends it.
sup home; shot 10-home-fade 0.06; shot 11-home 0.5
key Down; shot 12-home-quit-focused 0.4
key Up; key Return; shot 13-resumed 1.0
sup home; sleep 0.6; key Down; key Return; shot 14-after-quit 2.5

# Library games, from the fake library supervisor.
kill $SUP
sleep 0.5
python3 "$SPIKE/tests/fake_library_supervisor.py" --socket "$SOCK" --carts "$CARTS" \
  > "$RES/fake.out" 2>&1 &
FAKE=$!
sleep 2
key Escape; shot 15-library-games 1.0
key Right; key Return; shot 16-page-library-game 0.8
key Escape
kill $FAKE
sleep 0.5

# Home latency and idle-while-hidden, against the real supervisor again.
python3 "$SPIKE/supervisor/couchmix_supervisor.py" --no-scope --carts "$CARTS" --results "$RES" \
  --runner-arg=--fullscreen > "$RES/supervisor2.out" 2>&1 &
sleep 2
python3 "$A/sim_check.py" home --socket "$SOCK" --results "$RES" --cycles 20 \
  --wayland-log "$RES/wayland.log" | tee "$OUT/home-check.json"
sleep 1
echo "memory after the run:"
python3 "$A/sim_check.py" memory --results "$RES" | tee "$OUT/memory.json"

# CPU without WAYLAND_DEBUG's logging: restart the launcher (kill -9, as a
# crash would) and sample it animating, still and hidden behind a game.
kill -9 $LAUNCHER
python3 "$A/launcher_a.py" --renderer "$R" --results "$RES" > "$RES/launcher2.out" 2>&1 &
LAUNCHER=$!
sleep 3
wlrctl toplevel focus app_id:couchmix-launcher || true
python3 "$A/sim_check.py" cpu --results "$RES" --label "library, animating" | tee "$OUT/cpu.jsonl"
key Return
sleep 1
python3 "$A/sim_check.py" cpu --results "$RES" --label "game page, still" | tee -a "$OUT/cpu.jsonl"
sup launch '{"cart": "probe.wasc"}'
sleep 2
python3 "$A/sim_check.py" cpu --results "$RES" --label "hidden behind a game" | tee -a "$OUT/cpu.jsonl"
sup quit
sleep 2
python3 "$A/sim_check.py" memory --results "$RES" | tee -a "$OUT/memory.json"

kill $LAUNCHER 2>/dev/null || true
grep -v '"pad_button"' "$RES/launcher.jsonl" > "$OUT/launcher.jsonl"
cp "$RES"/*.out "$OUT"/
echo "screens in $OUT"
