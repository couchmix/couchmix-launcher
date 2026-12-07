#!/bin/bash
# Update an x86_64 console whose owner enabled system access in developer mode.
set -euo pipefail
host=${1:?usage: deploy.sh user@console}
cd "$(dirname "$0")/../.."
revision=$(git describe --always --dirty --abbrev=12 --exclude='*')
for pair in 'console couchmix-console' 'launcher couchmix-launcher' 'system couchmix-system'; do
  read -r source target <<<"$pair"
  rsync -az --delete --exclude='/REVISION' --exclude='__pycache__' --exclude='tests' --exclude='sim' --exclude='bench' -- "$source/" "$host:$target/"
done
printf '%s\n' "$revision" | ssh -- "$host" 'tee couchmix-console/REVISION couchmix-launcher/REVISION > couchmix-system/REVISION'
ssh -t -- "$host" bash couchmix-console/pi/setup.sh
