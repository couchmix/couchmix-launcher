#!/bin/sh
# Copy system to a development console and restart its user service.
set -eu
usage="usage: system/deploy.sh user@host"
[ "$#" -eq 1 ] || { echo "$usage" >&2; exit 2; }
HOST=$1
shift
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
rsync -az --delete --exclude '__pycache__/' --exclude tests/ --exclude sim/ --exclude /pi/ -- ./ "$HOST:couchmix-system/"
# The deployed copy has no .git: Settings > About reads this.
git describe --always --dirty --abbrev=12 | ssh -- "$HOST" 'cat > couchmix-system/REVISION'
ssh -- "$HOST" 'cp couchmix-system/systemd/couchmix-system.service ~/.config/systemd/user/ &&
  systemctl --user daemon-reload && systemctl --user restart couchmix-system.service'
