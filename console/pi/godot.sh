#!/bin/bash
# Fetch and verify the same editor/runtime for image builds and live setup.
set -euo pipefail
cache=${1:?download cache required}
target=${2:?destination binary required}
version=4.4.1-stable
sha512=ef4e76880a514257175544952c61191106fdef3095b909bafed9fcbeb230c3e5533920a0f3012882dd4bbde83028a67549825794e2d2c3cf76eba7918b71370e
godot="Godot_v${version}_linux.x86_64"
archive="$cache/$godot.zip"
mkdir -p "$cache"
work=$(mktemp -d "$cache/godot.XXXXXX")
trap 'rm -rf "$work"' EXIT
if [[ ! -f $archive ]] || ! echo "$sha512  $archive" | sha512sum --status -c; then
  curl --fail --location --retry 3 -o "$work/archive" "https://github.com/godotengine/godot-builds/releases/download/$version/$godot.zip"
  echo "$sha512  $work/archive" | sha512sum -c
  mv "$work/archive" "$archive"
fi
unzip -p "$archive" "$godot" > "$work/godot4"
install -Dm755 "$work/godot4" "$target"
