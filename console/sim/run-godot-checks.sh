#!/bin/sh
# Native Wayland/audio/lifecycle checks in a new disposable container.
# No shared /dev, existing containers, system services, or Pi are touched.
#
# Build console/sim/Godot.Dockerfile and export carts/godot/build.py first.
#   console/sim/run-godot-checks.sh [/path/to/probe.cmx] [unittest selectors...]
# COUCHMIX_GODOT_SIM_IMAGE selects the prepared image; COUCHMIX_GODOT_RESULTS
# selects the parent for a fresh result directory (default: temporary files).
# The cart's packed manifest selects Compatibility, Mobile or Forward+.
# Vulkan uses Mesa's software adapter here; hardware V3D is checked on Pi.
set -eu

if [ "${1:-}" = --inside ]; then
    shift
    export CONSOLE=/repo/console PYTHONDONTWRITEBYTECODE=1
    . "$CONSOLE/sim/start-labwc.sh"
    build=$(mktemp -d /tmp/godot-shim.XXXXXX)
    cp -R "$CONSOLE/runner" "$build/runner"
    # The checkout can contain an older or host-architecture .so. Always
    # rebuild after copying, regardless of the copied timestamps.
    make -s -B -C "$build/runner" couchmix-shim.so
    export COUCHMIX_SHIM="$build/runner/couchmix-shim.so"
    export PULSE_SERVER="unix:$XDG_RUNTIME_DIR/pulse/native"
    mkdir -p "$XDG_RUNTIME_DIR/pulse"
    pulseaudio --daemonize=no --exit-idle-time=-1 --disable-shm=yes -n \
        -L "module-native-protocol-unix socket=$XDG_RUNTIME_DIR/pulse/native auth-anonymous=1" \
        -L "module-null-sink sink_name=couchmix_godot rate=48000 channels=2" \
        > /results/pulseaudio.log 2>&1 &
    pulse_pid=$!
    trap 'kill "$pulse_pid" 2>/dev/null || true' EXIT HUP INT TERM
    ready=0
    for attempt in $(seq 1 100); do
        if timeout 2 pactl info > /dev/null 2>&1; then ready=1; break; fi
        sleep 0.1
    done
    if [ "$ready" != 1 ]; then
        cat /results/pulseaudio.log
        exit 1
    fi
    timeout 5 pactl set-default-sink couchmix_godot
    timeout 5 pactl set-default-source couchmix_godot.monitor
    [ $# -gt 0 ] || set -- test_godot_runtime
    cd "$CONSOLE/tests"
    status=0
    python3 -m unittest -v "$@" > /results/tests.log 2>&1 || status=$?
    cat /results/tests.log
    cp /tmp/labwc.log /results/labwc.log
    exit "$status"
fi

repo=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
cart=${1:-/tmp/couchmix-godot/4.7.2-stable/compatibility/release/probe.cmx}
[ $# -eq 0 ] || shift
if [ ! -f "$cart" ]; then
    echo "No Godot fixture at $cart; run python3 console/carts/godot/build.py first." >&2
    exit 1
fi
cart=$(CDPATH= cd -- "$(dirname -- "$cart")" && pwd)/$(basename -- "$cart")
results_parent=${COUCHMIX_GODOT_RESULTS:-${TMPDIR:-/tmp}}
mkdir -p "$results_parent"
results=$(mktemp -d "$results_parent/couchmix-godot-tests.XXXXXX")
results=$(CDPATH= cd -- "$results" && pwd)
# The container's unprivileged couch user writes only this newly created,
# empty folder. Never change permissions on a caller's existing directory.
chmod 777 "$results"
name="$(basename -- "$results")-$$"
image=${COUCHMIX_GODOT_SIM_IMAGE:-couchmix-godot-sim:m021}
echo "Godot results: $results"
trap 'docker rm -f "$name" > /dev/null 2>&1 || true' EXIT HUP INT TERM
docker run --rm --init --name "$name" --platform linux/arm64 --network none \
    --security-opt seccomp=unconfined --security-opt apparmor=unconfined \
    --security-opt systempaths=unconfined --memory=2g --memory-swap=2g \
    --mount "type=bind,source=$repo,target=/repo,readonly" \
    --mount "type=bind,source=$cart,target=/probe.cmx,readonly" \
    --mount "type=bind,source=$results,target=/results" \
    -e COUCHMIX_TEST_GODOT_CART=/probe.cmx -e COUCHMIX_GODOT_RESULTS=/results \
    "$image" sh /repo/console/sim/run-godot-checks.sh --inside "$@"
