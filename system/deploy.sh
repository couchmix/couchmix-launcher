#!/bin/sh
# From the Mac: copy couchmix-system to the Pi and restart it there, without
# the rest of spike/pi/deploy.sh (which copies it too).
#   system/deploy.sh pi@couchmix.local
set -eu
HOST=${1:?usage: system/deploy.sh user@host}
cd "$(dirname "$0")"
rsync -az --delete --exclude '__pycache__/' ./ "$HOST:couchmix-system/"
# The copy on the Pi has no .git: Settings > About reads this.
git describe --always --dirty --abbrev=12 | ssh "$HOST" 'cat > couchmix-system/REVISION'
ssh "$HOST" 'cp couchmix-system/systemd/couchmix-system.service ~/.config/systemd/user/ &&
  systemctl --user daemon-reload && systemctl --user restart couchmix-system.service'
