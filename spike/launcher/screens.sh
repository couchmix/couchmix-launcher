#!/bin/sh
# Screenshots of the launcher's milestone 003 screens in the sim, against the
# fake library supervisor (tests/fake_library_supervisor.py). From spike/:
#
#   docker run --rm -u root -v "$PWD":/spike couchmix-sim sh /spike/launcher/screens.sh [WxH]
#
# Drives the launcher with wtype (a Wayland virtual keyboard: arrows, Enter,
# Escape, typed text, Ctrl+V) and saves PNGs with grim to
# results/screens/<WxH>/ (or $OUT). No uinput pad, so nothing touches /dev.
# The headless output is 1280x720; for another size it needs wlr-randr, and
# paste needs wl-copy: both are installed on the fly when running as root.
#
# The steps count rows in the fake's demo library, so they're tied to its
# seed. Look at the PNGs: that's the check.
set -eu
SIZE=${1:-1920x1080}
export SPIKE=${SPIKE:-/spike}
OUT=${OUT:-$SPIKE/results/screens/$SIZE}
mkdir -p "$OUT"
rm -f "$OUT"/*.png

if [ "$(id -u)" = 0 ] && ! command -v wl-copy >/dev/null; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq >/dev/null && apt-get install -y -qq wlr-randr wl-clipboard >/dev/null || true
fi

. "$SPIKE/sim/start-labwc.sh"
if [ "$SIZE" != 1280x720 ]; then
  wlr-randr --output HEADLESS-1 --custom-mode "$SIZE" || echo "can't set $SIZE; staying at 1280x720"
fi

# The headless seat has no keyboard until wtype makes one. A fullscreen window
# that starts before any keyboard exists never gets keyboard focus, even when
# focused again later: SDL then sends key presses but no text. So a wtype
# that does nothing for an hour keeps a keyboard on the seat from the start.
wtype -s 3600000 &
sleep 0.5

RES=/tmp/screens-results
rm -rf "$RES" && mkdir -p "$RES"
SOCK=$XDG_RUNTIME_DIR/couchmix.sock
python3 "$SPIKE/tests/fake_library_supervisor.py" --socket "$SOCK" --carts "$SPIKE/carts/out" \
  > "$RES/fake.out" 2>&1 &
FAKE=$!
python3 "$SPIKE/bt/couchmix_bt.py" --backend fake --results "$RES" > "$RES/bt.out" 2>&1 &
python3 "$SPIKE/launcher/couchmix_launcher.py" --socket "$SOCK" --results "$RES" \
  > "$RES/launcher.out" 2>&1 &
sleep 4
wlrctl toplevel focus app_id:couchmix-launcher || true

key() {  # key NAME [COUNT]
  n=${2:-1}
  while [ "$n" -gt 0 ]; do
    wtype -k "$1"
    sleep 0.25
    n=$((n - 1))
  done
}
shot() {
  sleep "${2:-0.6}"
  grim "$OUT/$1.png"
  echo "shot $1"
}

# The demo library, recently played first: 0 Probe, 1 Hello GL, 2 Lantern
# Keep, 3 the long name, then by when added: 4 starfield-racer, 5 missing,
# 6 Neon Drift, 7 Blocks Party, 8 Save Hog; 9-14 dev carts; 15 Add a game;
# 16 Controllers.
shot 01-library
key Up; key Return; shot 02-controllers 1.0; key Escape
key Down; key Return; shot 03-game-installed 1.0
key Right 3; key Return; shot 04-confirm-clear; key Escape; key Escape
key Down 4; key Return; shot 05-game-downloading 1.5; key Escape
key Down; key Return; shot 06-game-failed; key Escape
key Down; key Return; shot 07-game-unplayable; key Escape
key Up 5; key Return; shot 08-game-gl-notes; key Escape
key Down; key Return; shot 09-game-not-installed; key Escape
key Down; key Return; shot 10-game-long-name; key Escape
key Down 12; shot 11-library-scrolled

# Add a game: a shortcut key, then typing on a real keyboard.
key Return; shot 12-add
key Down 4; key Return
wtype "example/space-demo/releases/download/v1/space-demo.wasc"
shot 13-add-typed
key Return; shot 14-game-connecting 0.5
shot 15-game-progress 1.5
shot 16-game-added-installed 8
key Escape; shot 17-library-new-game

# Paste a URL the supervisor refuses. The new game is row 4; Add a game is 16.
key Down 12; key Return
if command -v wl-copy >/dev/null; then
  wl-copy "ftp://example.com/x.wasc"
  sleep 0.3
  wtype -M ctrl v -m ctrl
else
  wtype "ftp://example.com/x.wasc"
fi
key Return; shot 18-add-refused 1.0
key Escape

# A download that fails. The refused address comes back when the keyboard
# opens again; Clear (up twice to the bottom row, right three) starts over.
key Return; shot 18b-add-draft-restored
key Up 2; key Right 3; key Return
wtype "x.example/fail-not_found/lost.wasc"
key Return; shot 19-game-add-failed 2.5
key Escape

# Play Probe: the fake runs it for 2 s, and it comes back with a save. Home
# (F1) on the way, for the Home menu.
key Up 4; key Return; key Return
sleep 0.8
key F1; shot 20-home-menu 0.8
key Escape
shot 21-after-play 4.5
key Escape; shot 22-library-after-play

# Save Hog: refused by the "runner" for its save size. After the two new
# games it's row 10.
key Down 10; key Return; key Return
shot 23-runner-refused 3.0
key Escape

# The real supervisor. Before milestone 003 it has no library, and the
# launcher falls back to the plain list of dev carts.
kill $FAKE
sleep 0.5
mkdir -p /tmp/screens-carts && cp "$SPIKE"/carts/out/*.wasc /tmp/screens-carts/
python3 "$SPIKE/supervisor/couchmix_supervisor.py" --no-scope --focus none --socket "$SOCK" \
  --carts /tmp/screens-carts --results "$RES" > "$RES/supervisor.out" 2>&1 &
shot 24-real-supervisor 3.0

cp "$RES"/launcher.jsonl "$RES"/*.out "$OUT"/
echo "screens in $OUT"
