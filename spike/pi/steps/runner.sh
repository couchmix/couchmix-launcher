# The runner (milestone 021): spike/runner, Python, which the supervisor
# runs games with, and its one compiled piece, the shim preloaded into
# every game, built here into $CM/lib (where runner/jail.py looks).

step_runner() {
  say "runner: the shim"
  mkdir -p "$CM/lib" "$CM/carts" "$CM/results"
  local build
  build=$(mktemp -d)
  cp "$SPIKE/runner/shim.c" "$SPIKE/runner/Makefile" "$build/"
  make -s -C "$build" couchmix-shim.so
  # Beside it, then renamed over it: a running game keeps the old one.
  install -m 644 "$build/couchmix-shim.so" "$CM/lib/couchmix-shim.so.new"
  mv -f "$CM/lib/couchmix-shim.so.new" "$CM/lib/couchmix-shim.so"
  rm -rf "$build"
  # What the wasmcart runner left on a console set up before (its binary,
  # its source and libnode's cache).
  rm -rf "$CM/bin/wasmcart-run" "$CM/bin/wasmcart-run.stamp" "$CM/bin/wasmcart-run.new" \
    "$CM/src/wasmcart-native" "$CM/cache"
  rmdir "$CM/bin" "$CM/src" 2>/dev/null || true
  echo "shim built: $CM/lib/couchmix-shim.so"
}
