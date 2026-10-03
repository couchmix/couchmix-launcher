#!/bin/sh
# From the Mac: copy the spike, the launcher and couchmix-system (the repo's
# launcher/ and system/) to the Pi and run setup there.
#   pi/deploy.sh pi@couchmix.local          (from spike/)
set -eu
HOST=${1:?usage: pi/deploy.sh user@host}
cd "$(dirname "$0")/.."
rsync -az --delete \
  --exclude results/ --exclude 'carts/.zig-cache/' --exclude 'carts/zig-out/' \
  --exclude 'carts/thirdparty/' --exclude '__pycache__/' \
  ./ "$HOST:couchmix-spike/"
rsync -az --delete --exclude results/ --exclude '__pycache__/' ../launcher/ "$HOST:couchmix-launcher/"
rsync -az --delete --exclude '__pycache__/' ../system/ "$HOST:couchmix-system/"
# The copies on the Pi have no .git: Settings > About reads these.
rev=$(git describe --always --dirty --abbrev=12)
ssh "$HOST" "for d in couchmix-spike couchmix-launcher couchmix-system; do echo $rev > \$d/REVISION; done"
ssh -t "$HOST" bash couchmix-spike/pi/setup.sh
