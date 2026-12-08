# The runner: console/runner, Python, which the supervisor
# runs games with, and its one compiled piece, the shim preloaded into
# every game, built here into $CM/lib (where runner/jail.py looks).

step_runner() {
  say "runner: the shim"
  mkdir -p "$CM/lib" "$CM/dev" "$CM/github" "$CM/results" "$CM/saves" "$CM/data"
  # Built again only when its source changed: the stamp is the source's
  # sha256 (couchmix-system's About shows it as the runner's revision).
  local stamp build
  stamp=$(cat "$CONSOLE/runner/shim.c" "$CONSOLE/runner/shim_pulse.c" "$CONSOLE/runner/shim_pulse.h" "$CONSOLE/runner/Makefile" | sha256sum | cut -d' ' -f1)
  if [ -f "$CM/lib/couchmix-shim.so" ] && [ "$(cat "$CM/lib/couchmix-shim.stamp" 2>/dev/null)" = "$stamp" ]; then
    echo "up to date"
  else
    build=$(mktemp -d)
    cp "$CONSOLE/runner/shim.c" "$CONSOLE/runner/shim_pulse.c" "$CONSOLE/runner/shim_pulse.h" "$CONSOLE/runner/Makefile" "$build/"
    make -s -C "$build" couchmix-shim.so
    # Beside it, then renamed over it: a running game keeps the old one.
    install -m 644 "$build/couchmix-shim.so" "$CM/lib/couchmix-shim.so.new"
    mv -f "$CM/lib/couchmix-shim.so.new" "$CM/lib/couchmix-shim.so"
    rm -rf "$build"
    echo "$stamp" > "$CM/lib/couchmix-shim.stamp"
    echo "shim built: $CM/lib/couchmix-shim.so"
  fi
}
