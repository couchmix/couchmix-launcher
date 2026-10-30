#!/bin/sh
# Run the milestone 001 checks in the sim container (supervisor, Bluetooth
# manager, couchmix-input, launcher). From console/:
#
#   docker run --rm -u root --privileged -v /dev:/dev --memory=1536m --memory-swap=1536m \
#     -v "$PWD":/console couchmix-sim sh /console/sim/run-checks.sh [bench command and args]
#
# --privileged also lets bwrap make the games' jails (user namespaces).
#
# With no arguments it runs "checks --pad uinput".
#
# "sweep [args]" runs bench/cart_sweep.py over bench/carts.json instead,
# with the games' sound going to a file through SDL's disk driver, which
# the sweep reads. It needs no network (--source url serves the list's
# files on the loopback), but the ports must be built first
# (bench/ports/build.py); --pad uinput needs /dev as above.
#
# --privileged and the /dev bind mount let the bench create a uinput gamepad;
# root because without udev the new event node is root-only.
# The container memory limit stands in for the per-game cgroup, since there
# is no systemd here to make scopes.
#
# COUCHMIX_LAUNCHER=<dir> runs the launcher (the repo's launcher/, mounted
# at <dir>). It needs PySide6: use the m5-sim image (launcher/sim/Dockerfile).
# Without it no launcher runs, and the checks that need one skip. From console/:
#
#   docker run --rm -u root --privileged -v /dev:/dev --memory=1536m --memory-swap=1536m \
#     -v "$PWD":/console -v "$PWD/../launcher":/launcher -e COUCHMIX_LAUNCHER=/launcher \
#     m5-sim sh /console/sim/run-checks.sh
#
# COUCHMIX_SYSTEM=<dir> also runs couchmix-system (the repo's system/,
# mounted at <dir>), with power as a dry run. Where the image has no
# wlr-randr (couchmix-sim) or no PipeWire (either image), the stand-ins in
# <dir>/sim/bin take their place: a recorded 4K30 TV and two HDMI sinks.
# Add -v "$PWD/../system":/system -e COUCHMIX_SYSTEM=/system.
#
# COUCHMIX_SUPERVISOR_ARGS adds to the supervisor's arguments: the
# big_loads check loads its 600 MiB asset with
# -e COUCHMIX_SUPERVISOR_ARGS="--max-entry-bytes 600M", since that's over the
# validator's one-file cap (512 MiB); without it, a 512 MiB one.
set -e
export CONSOLE=/console
. "$CONSOLE/sim/start-labwc.sh"
# The shim from this checkout (the image's may be older): the jail takes
# COUCHMIX_SHIM first.
mkdir -p /tmp/couchmix-shim && cp "$CONSOLE/runner/shim.c" "$CONSOLE/runner/shim_pulse.c" "$CONSOLE/runner/shim_pulse.h" "$CONSOLE/runner/Makefile" /tmp/couchmix-shim/ \
  && make -s -C /tmp/couchmix-shim couchmix-shim.so && export COUCHMIX_SHIM=/tmp/couchmix-shim/couchmix-shim.so
# No udev in the container; SDL finds the virtual pad through inotify.
export SDL_JOYSTICK_DISABLE_UDEV=1

RESULTS=/tmp/couchmix-results
rm -rf "$RESULTS" && mkdir -p "$RESULTS"
CARTS=/tmp/couchmix-carts
rm -rf "$CARTS" && mkdir -p "$CARTS"
cp "$CONSOLE"/carts/out/*.cmx "$CARTS"/
cp "$CONSOLE"/carts/thirdparty/*.cmx "$CARTS"/ 2>/dev/null || true

# The sweep hears the games through SDL's disk driver (no sound server here).
# In the supervisor's own environment: the jail binds the file in only when
# it sees SDL_AUDIODRIVER=disk there (a --game-env path would be one in the
# jail, which has no such file).
GAME_AUDIO=$RESULTS/game-audio.raw
SUP_AUDIO=""
if [ "${1:-}" = sweep ]; then
  SUP_AUDIO="SDL_AUDIODRIVER=disk SDL_DISKAUDIOFILE=$GAME_AUDIO"
fi
# shellcheck disable=SC2086 # SUP_AUDIO and COUCHMIX_SUPERVISOR_ARGS are words
env $SUP_AUDIO python3 "$CONSOLE/supervisor/couchmix_supervisor.py" --no-scope \
  --carts "$CARTS" --results "$RESULTS" --runner-arg=--fullscreen ${COUCHMIX_SUPERVISOR_ARGS:-} \
  > "$RESULTS/supervisor.out" 2>&1 &
python3 "$CONSOLE/bt/couchmix_bt.py" --backend fake --results "$RESULTS" \
  > "$RESULTS/bt.out" 2>&1 &
python3 "$CONSOLE/input/couchmix_input.py" --results "$RESULTS" \
  > "$RESULTS/input.out" 2>&1 &
if [ -n "${COUCHMIX_SYSTEM:-}" ]; then
  FAKES=/tmp/couchmix-fakes-bin
  rm -rf "$FAKES" /tmp/couchmix-settings.json && mkdir -p "$FAKES"
  command -v wlr-randr > /dev/null || ln -s "$COUCHMIX_SYSTEM/sim/bin/wlr-randr" "$FAKES/"
  command -v wlopm > /dev/null || ln -s "$COUCHMIX_SYSTEM/sim/bin/wlopm" "$FAKES/"
  if ! command -v wpctl > /dev/null || ! command -v pw-dump > /dev/null; then
    ln -s "$COUCHMIX_SYSTEM/sim/bin/wpctl" "$COUCHMIX_SYSTEM/sim/bin/pw-dump" "$COUCHMIX_SYSTEM/sim/bin/pw-play" "$FAKES/"
  fi
  PATH="$FAKES:$PATH" PYTHONPATH="$COUCHMIX_SYSTEM" python3 -m couchmix_system --results "$RESULTS" \
    --settings /tmp/couchmix-settings.json --power-dry-run > "$RESULTS/system.out" 2>&1 &
fi
if [ -n "${COUCHMIX_LAUNCHER:-}" ]; then
  PYTHONPATH="$COUCHMIX_LAUNCHER" python3 -m couchmix_launcher --results "$RESULTS" \
    > "$RESULTS/launcher.out" 2>&1 &
else
  echo "no COUCHMIX_LAUNCHER: no launcher runs; its checks skip"
fi

[ $# -eq 0 ] && set -- checks --pad uinput
status=0
if [ "$1" = sweep ]; then
  shift
  python3 "$CONSOLE/bench/cart_sweep.py" --sound "disk:$GAME_AUDIO" "$@" \
    --carts "$CARTS" --results "$RESULTS" || status=$?
else
  python3 "$CONSOLE/bench/couchmix_bench.py" "$@" \
    --carts "$CARTS" --results "$RESULTS" || status=$?
fi

mkdir -p "$CONSOLE/results/sim"
rm -rf "$CONSOLE/results/sim/latest"
cp -r "$RESULTS" "$CONSOLE/results/sim/latest"
exit $status
