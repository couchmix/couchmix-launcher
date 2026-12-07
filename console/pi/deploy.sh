#!/bin/bash
# Update an H7 whose owner enabled system access in developer mode.
set -euo pipefail
host=${1:?usage: deploy.sh user@console}
cd "$(dirname "$0")/../.."
for pair in 'console couchmix-console' 'launcher couchmix-launcher' 'system couchmix-system'; do
  read -r source target <<<"$pair"
  rsync -az --delete --exclude='__pycache__' --exclude='tests' --exclude='sim' --exclude='bench' "$source/" "$host:$target/"
done
ssh -t "$host" bash couchmix-console/pi/setup.sh
