#!/bin/sh
# From the Mac: pull the Pi's results into spike/results/pi/.
#   pi/collect.sh pi@couchmix.local          (from spike/)
set -eu
HOST=${1:?usage: pi/collect.sh user@host}
cd "$(dirname "$0")/.."
mkdir -p results/pi
rsync -az --exclude '*.wav' "$HOST:couchmix/results/" results/pi/
echo "results in $(pwd)/results/pi"
