#!/bin/sh
# From the Mac: copy the spike and the launcher (the repo's launcher/) to the
# Pi and run setup there.
#   pi/deploy.sh pi@couchmix.local          (from spike/)
set -eu
HOST=${1:?usage: pi/deploy.sh user@host}
cd "$(dirname "$0")/.."
rsync -az --delete \
  --exclude results/ --exclude 'carts/.zig-cache/' --exclude 'carts/zig-out/' \
  --exclude 'carts/thirdparty/' --exclude '__pycache__/' \
  ./ "$HOST:couchmix-spike/"
rsync -az --delete --exclude results/ --exclude '__pycache__/' ../launcher/ "$HOST:couchmix-launcher/"
ssh -t "$HOST" bash couchmix-spike/pi/setup.sh
