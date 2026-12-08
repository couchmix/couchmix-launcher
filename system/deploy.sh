#!/bin/sh
# From the Mac: copy couchmix-system to the Pi and restart it there, without
# the rest of console/pi/deploy.sh (which copies it too).
#   system/deploy.sh [--who WHO] [--no-wait] couchmix@couchmix.local
# It restarts couchmix-system, so it waits while someone else holds the
# Pi's claim (console/pi/claim.sh); --who, or $COUCHMIX_WHO, is your name on
# it, and --no-wait gives up instead (exit 75).
set -eu
usage="usage: system/deploy.sh [--who WHO] [--no-wait] user@host"
WHO=${COUCHMIX_WHO:-}
NOWAIT=
HOST=
while [ $# -gt 0 ]; do
  case $1 in
    --who) [ $# -ge 2 ] || { echo "$usage" >&2; exit 2; }; WHO=$2; shift 2 ;;
    --no-wait) NOWAIT=--no-wait; shift ;;
    -*) echo "$usage" >&2; exit 2 ;;
    *) [ -z "$HOST" ] || { echo "$usage" >&2; exit 2; }; HOST=$1; shift ;;
  esac
done
case $HOST in
  ""|-*|.*|@*|*@|*@-*|*@.*|*@*@*|*..*|*[!][A-Za-z0-9._@:%-]*)
    echo "$usage" >&2; exit 2 ;;
  *:*)
    case $HOST in
      \[*\]|?*@\[*\]) ;;
      *) echo "$usage" >&2; exit 2 ;;
    esac ;;
esac
cd "$(dirname "$0")"
../console/pi/claim.sh "$HOST" wait ${WHO:+"$WHO"} ${NOWAIT:+"$NOWAIT"}
rsync -az --delete --exclude '__pycache__/' --exclude tests/ --exclude sim/ --exclude /pi/ -- ./ "$HOST:couchmix-system/"
# The copy on the Pi has no .git: Settings > About reads this.
git describe --always --dirty --abbrev=12 | ssh -- "$HOST" 'cat > couchmix-system/REVISION'
ssh -- "$HOST" 'cp couchmix-system/systemd/couchmix-system.service ~/.config/systemd/user/ &&
  systemctl --user daemon-reload && systemctl --user restart couchmix-system.service'
