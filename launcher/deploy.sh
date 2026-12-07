#!/bin/sh
# Copy launcher to a development console and restart its user service.
set -eu
usage="usage: launcher/deploy.sh user@host [install-console.sh args]"
[ "$#" -ge 1 ] || { echo "$usage" >&2; exit 2; }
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
rsync -az --delete --exclude results/ --exclude '__pycache__/' --exclude tests/ -- ./ "$HOST:couchmix-launcher/"
# The copy on the console has no .git: Settings > About reads this.
git describe --always --dirty --abbrev=12 | ssh -- "$HOST" 'cat > couchmix-launcher/REVISION'
cmd="bash couchmix-launcher/install-console.sh"
for a in "$@"; do
  cmd="$cmd '$(printf %s "$a" | sed "s/'/'\\\\''/g")'"
done
ssh -t -- "$HOST" "$cmd"
