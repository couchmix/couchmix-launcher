#!/bin/sh
# Start labwc on the headless wlroots backend inside the sim container and
# Source from the checkout root: . console/sim/start-labwc.sh
# Set CONSOLE if the console directory is mounted elsewhere in the container.
XDG_RUNTIME_DIR=$(mktemp -d "${TMPDIR:-/tmp}/couchmix-labwc.XXXXXXXX") || return 1
export XDG_RUNTIME_DIR
export WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1
export LIBGL_ALWAYS_SOFTWARE=1
mkdir "$XDG_RUNTIME_DIR/config"
cp "${CONSOLE:-console}/pi/labwc/rc.xml" "$XDG_RUNTIME_DIR/config/rc.xml" || return 1
labwc -C "$XDG_RUNTIME_DIR/config" > "$XDG_RUNTIME_DIR/labwc.log" 2>&1 &
labwc_pid=$!
for _ in $(seq 1 50); do
  [ -S "$XDG_RUNTIME_DIR/wayland-0" ] && break
  sleep 0.1
done
if ! kill -0 "$labwc_pid" 2>/dev/null || [ ! -S "$XDG_RUNTIME_DIR/wayland-0" ]; then
  cat "$XDG_RUNTIME_DIR/labwc.log" >&2
  kill "$labwc_pid" 2>/dev/null || true
  return 1
fi
export WAYLAND_DISPLAY=wayland-0
export SDL_VIDEODRIVER=wayland
# No sound server in the container.
export SDL_AUDIODRIVER=dummy
echo "labwc up: WAYLAND_DISPLAY=$WAYLAND_DISPLAY"
