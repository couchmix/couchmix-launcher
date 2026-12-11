#!/bin/sh
# Exercise the release client, directory store and supervisor protocol locally.
set -eu
cd "$(dirname "$0")"
[ "$#" -gt 0 ] || set -- test_library_store test_github test_web_runtime test_library_supervisor
exec python3 -m unittest -v "$@"
