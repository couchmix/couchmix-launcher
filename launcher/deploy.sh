#!/bin/sh
# From the Mac: copy the launcher to the Pi and install it there. The console
# services (console/pi/deploy.sh) must be on the Pi already: the launcher
# talks to them.
#   launcher/deploy.sh [--who WHO] [--no-wait] couchmix@couchmix.local [install-pi.sh args]
# It restarts the launcher, so it waits while someone else holds the Pi's
# claim (console/pi/claim.sh); --who, or $COUCHMIX_WHO, is your name on it,
# and --no-wait gives up instead (exit 75).
set -eu
usage="usage: launcher/deploy.sh [--who WHO] [--no-wait] user@host [install-pi.sh args]"
WHO=${COUCHMIX_WHO:-}
NOWAIT=
while [ $# -gt 0 ]; do
  case $1 in
    --who) [ $# -ge 2 ] || { echo "$usage" >&2; exit 2; }; WHO=$2; shift 2 ;;
    --no-wait) NOWAIT=--no-wait; shift ;;
    --) shift; break ;;
    -*) echo "$usage" >&2; exit 2 ;;
    *) break ;;
  esac
done
[ $# -ge 1 ] || { echo "$usage" >&2; exit 2; }
HOST=$1
case $HOST in
  -*) echo "$usage" >&2; exit 2 ;;
esac
shift
cd "$(dirname "$0")"
../console/pi/claim.sh "$HOST" wait ${WHO:+"$WHO"} ${NOWAIT:+"$NOWAIT"}
remote_rsync='if [ -x /usr/local/libexec/couchmix-dev-override ]; then sudo -n /usr/local/libexec/couchmix-dev-override enable || exit 1; fi; exec rsync'
rsync -az --rsync-path="$remote_rsync" --delete --exclude results/ --exclude '__pycache__/' --exclude tests/ -- ./ "$HOST:couchmix-launcher/"
# The copy on the Pi has no .git: Settings > About reads this.
git describe --always --dirty --abbrev=12 | ssh -- "$HOST" 'cat > couchmix-launcher/REVISION'
cmd="if test -x /usr/local/libexec/couchmix-dev-override; then exec /usr/local/libexec/couchmix-dev-override refresh launcher; fi; bash couchmix-launcher/install-pi.sh"
for a in "$@"; do
  cmd="$cmd '$(printf %s "$a" | sed "s/'/'\\\\''/g")'"
done
ssh -t -- "$HOST" "$cmd"
