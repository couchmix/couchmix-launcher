#!/bin/bash
# setup.sh's calls, under stubs, against the ones written down (milestone
# 020): setup.sh's steps are shared with the image now, and a change made
# for the image mustn't change what the dev console gets unnoticed. Runs setup.sh
# from this checkout in a container as three consoles: the dev Pi (devpi),
# one from the image in developer mode (image), and a ROCK 5C dev console
# (rock5c), with every privileged or networked command a stub that writes
# itself down (setup-calls/stubs), and compares the calls with
# setup-calls/<console>.calls. Nothing is installed or changed anywhere
# but the container.
#
#   image/check/setup-calls.sh            compare (exit 1 on a difference)
#   image/check/setup-calls.sh --update   write the calls down again
#
# A difference is shown as a diff; if it's meant, --update and commit it.
set -euo pipefail
UPDATE=0
[ "${1:-}" = --update ] && UPDATE=1
cd "$(dirname "$0")/../.."
REPO=$(pwd)
DIR=image/check/setup-calls
docker build -q --platform linux/arm64 -t couchmix-setup-calls "$DIR" > /dev/null
fails=0
for as in devpi image rock5c; do
  got=$(docker run --rm --platform linux/arm64 -v "$REPO":/repo:ro couchmix-setup-calls \
    bash /repo/$DIR/inside.sh "$as")
  if [ $UPDATE = 1 ]; then
    printf '%s\n' "$got" > "$DIR/$as.calls"
    echo "$as: $(grep -vc '^exit' "$DIR/$as.calls") calls written down ($(tail -n 1 "$DIR/$as.calls"))"
  elif diff -u "$DIR/$as.calls" <(printf '%s\n' "$got"); then
    echo "PASS $as: setup.sh's $(printf '%s\n' "$got" | grep -vc '^exit') calls as written down"
  else
    echo "FAIL $as: setup.sh's calls differ from $DIR/$as.calls (above)"
    fails=$((fails + 1))
  fi
done
exit $((fails > 0))
