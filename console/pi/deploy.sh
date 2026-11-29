#!/bin/sh
# From the Mac: copy the console services, the launcher and couchmix-system
# (the repo's console/, launcher/ and system/) to the Pi and run setup there.
#   pi/deploy.sh [--who WHO] [--no-wait] pi@couchmix.local    (from console/)
# It waits while someone else holds the Pi's claim (pi/claim.sh); --who, or
# $COUCHMIX_WHO, is your name on it, and --no-wait gives up instead (exit 75).
set -eu
usage="usage: pi/deploy.sh [--who WHO] [--no-wait] user@host"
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
[ -n "$HOST" ] || { echo "$usage" >&2; exit 2; }
cd "$(dirname "$0")/.."
pi/claim.sh "$HOST" wait ${WHO:+"$WHO"} ${NOWAIT:+"$NOWAIT"}
rsync -az --delete \
  --exclude results/ --exclude '__pycache__/' \
  --exclude 'runner/couchmix-shim.so' --exclude 'runner/tests/*-stub.so' \
  --exclude 'runner/tests/shim*_test' --exclude 'runner/tests/local/' \
  --exclude 'runner/tests/walls/' --exclude 'runner/tests/toplevel/' --exclude 'runner/tests/density/' \
  -- ./ "$HOST:couchmix-console/"
rsync -az --delete --exclude results/ --exclude '__pycache__/' -- ../launcher/ "$HOST:couchmix-launcher/"
rsync -az --delete --exclude '__pycache__/' -- ../system/ "$HOST:couchmix-system/"
# The copies on the Pi have no .git: Settings > About reads these.
rev=$(git describe --always --dirty --abbrev=12)
rev_q="'"$(printf %s "$rev" | sed "s/'/'\\\\''/g")"'"
ssh -- "$HOST" "for d in couchmix-console couchmix-launcher couchmix-system; do printf '%s\n' $rev_q > \"\$d/REVISION\"; done"
ssh -t -- "$HOST" bash couchmix-console/pi/setup.sh
