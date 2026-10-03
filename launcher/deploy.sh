#!/bin/sh
# From the Mac: copy the launcher to the Pi and install it there. The spike
# (spike/pi/deploy.sh) must be on the Pi already: it has the services the
# launcher talks to.
#   launcher/deploy.sh pi@couchmix.local [install-pi.sh args]
set -eu
HOST=${1:?usage: launcher/deploy.sh user@host [install-pi.sh args]}
shift
cd "$(dirname "$0")"
rsync -az --delete --exclude results/ --exclude '__pycache__/' ./ "$HOST:couchmix-launcher/"
# The copy on the Pi has no .git: Settings > About reads this.
git describe --always --dirty --abbrev=12 | ssh "$HOST" 'cat > couchmix-launcher/REVISION'
ssh -t "$HOST" bash couchmix-launcher/install-pi.sh "$@"
