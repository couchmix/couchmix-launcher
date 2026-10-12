#!/bin/bash
# Set up a Raspberry Pi 5 for the milestone 001 spike. Run on the Pi as the
# console user (it uses sudo), from ~/couchmix-spike after deploy.sh copied it.
# Safe to re-run. Prints whether a reboot is needed at the end.
#
# The steps are in pi/steps/, which the SD card image runs too
# (image/customize.sh, in its chroot): this is the order a console takes
# them in, with the development console's own (pi/steps/dev.sh) among them.
set -euo pipefail

LIBNODE_VERSION=v26.3.0-jsg9
# Its release file's sha256 (GitHub's digest for libnode-linux-aarch64.tar.gz):
# the runner every image ships is built with it.
LIBNODE_SHA256=2cb2c1201efa838b01474000cdd554f48bb06cb029248d1306715c7029560c57
# The runner: the couchmix branch of the wasmcart-native fork (upstream's
# main, afce86b, with our fixes and Couchmix's hooks replayed on it, and
# milestone 019's big-asset fixes and opt-in GPU profiling), pinned. It runs
# v4 carts only. See docs/GPU_PROFILING_PROPOSAL.md before deploying this pin.
WASMCART_NATIVE_REPO=https://github.com/criccomini/wasmcart-native.git
WASMCART_NATIVE_REV=139619c1615e72e09fa649a8c7ca20798bfd140b

STEPS=$(cd "$(dirname "$0")" && pwd)/steps
CM_MODE=device
. "$STEPS/lib.sh"
for f in packages boot runner session devices network time helpers dev; do
  . "$STEPS/$f.sh"
done
cd "$HOME"

step_packages
step_memory_cgroup
step_console_mode
step_boot_time
step_runner
step_carts
step_labwc_session
step_user_units
step_input_group
step_pad_touchpads
step_pad_leds
step_switch_hidraw
step_wifi_polkit
step_timezone_polkit
step_wifi_country_helper
step_devmode
step_wifi_powersave
step_lsto
step_bench_extras
step_watchdog
step_launcher
step_restart_services

say "done"
if [ "$need_reboot" = 1 ]; then
  echo "REBOOT NEEDED: sudo reboot"
else
  echo "no reboot needed; if labwc isn't running yet: sudo systemctl restart getty@tty1"
fi
