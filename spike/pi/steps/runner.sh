# The runner, wasmcart-native at the pin in setup.sh (see lib.sh). Needs
# WASMCART_NATIVE_REPO, WASMCART_NATIVE_REV, LIBNODE_VERSION and
# LIBNODE_SHA256.

# The one file of the runner's source the console reads: couchmix-input
# loads SDL's controller mappings from it (MAPPING_FILES).
RUNNER_MAPPINGS=deps/gamecontrollerdb.txt

step_runner() {
  say "runner (wasmcart-native, couchmix branch)"
  mkdir -p "$CM/bin" "$CM/carts" "$CM/results" "$CM/src"
  local stamp="$WASMCART_NATIVE_REV"
  if [ "$(cat "$CM/bin/wasmcart-run.stamp" 2>/dev/null)" != "$stamp" ]; then
    rm -rf "$CM/src/wasmcart-native"
    git clone -q "$WASMCART_NATIVE_REPO" "$CM/src/wasmcart-native"
    cd "$CM/src/wasmcart-native"
    git checkout -q "$WASMCART_NATIVE_REV"
    # libnode is 266 MB and only changes with LIBNODE_VERSION: fetch it once
    # per version, not on every runner rev (over the Pi's Wi-Fi it took 15+ min).
    # It goes into the runner every image ships, and a release's files can
    # be replaced under the same tag: only the one with LIBNODE_SHA256 is
    # unpacked.
    local libnode="$CM/cache/libnode-$LIBNODE_VERSION"
    if [ ! -f "$libnode/.complete" ]; then
      rm -rf "$libnode" && mkdir -p "$libnode"
      local tgz="$CM/cache/libnode-$LIBNODE_VERSION.tar.gz"
      curl -fsSL --proto '=https' -o "$tgz" \
        "https://github.com/wasmcart/build-libnode/releases/download/$LIBNODE_VERSION/libnode-linux-aarch64.tar.gz"
      if [ "$(sha256sum "$tgz" | cut -d' ' -f1)" != "$LIBNODE_SHA256" ]; then
        rm -f "$tgz"
        echo "libnode $LIBNODE_VERSION isn't the pinned file (sha256 differs from $LIBNODE_SHA256): not used" >&2
        return 1
      fi
      tar xzf "$tgz" -C "$libnode"
      rm -f "$tgz"
      echo "$LIBNODE_SHA256" > "$libnode/.complete"
    fi
    mkdir -p build && cd build
    cmake .. -DCMAKE_BUILD_TYPE=Release -DLIBNODE_DIR="$libnode" > /dev/null
    make -j"$(nproc)" 2>&1 | tail -3
    # Beside it, then renamed over it: a game running the old one keeps it
    # busy, and cp onto it fails ("Text file busy"), which stopped a deploy
    # on 2026-10-07. The game goes on with the old one until it's restarted.
    cp wasmcart-run "$CM/bin/wasmcart-run.new"
    mv -f "$CM/bin/wasmcart-run.new" "$CM/bin/wasmcart-run"
    echo "$stamp" > "$CM/bin/wasmcart-run.stamp"
    cd "$CM_HOME"
    if ! live; then
      # The image keeps the runner and its controller mappings, not the
      # source, its build or libnode (setup.sh fetches them again if the
      # pin moves on a console in developer mode).
      local src="$CM/src/wasmcart-native"
      local keep
      keep=$(mktemp)
      cp "$src/$RUNNER_MAPPINGS" "$keep"
      rm -rf "$src" "$CM/cache"
      install -D -m 644 "$keep" "$src/$RUNNER_MAPPINGS"
      rm -f "$keep"
    fi
  else
    echo "up to date"
  fi
}
