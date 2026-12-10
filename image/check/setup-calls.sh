#!/bin/sh
# Exercise claims, A/B and system access checks, rsync paths and user refreshes.
set -eu
cd "$(dirname "$0")/../.."
exec python3 launcher/tests/test_deploy.py "$@"
