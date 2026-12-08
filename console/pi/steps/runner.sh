step_runner() {
  say "runner native helpers"
  mkdir -p "$CM/lib" "$CM/dev" "$CM/github" "$CM/results" "$CM/saves" "$CM/data"
  # Built again only when its source changed: the stamp is the source's
  # sha256 (couchmix-system's About shows it as the runner's revision).
  local stamp build
  stamp=$(cat "$CONSOLE/runner/shim.c" "$CONSOLE/runner/shim_pulse.c" "$CONSOLE/runner/shim_pulse.h" "$CONSOLE/runner/wlproxy.c" "$CONSOLE/runner/Makefile" | sha256sum | cut -d' ' -f1)
  if [ -f "$CM/lib/couchmix-shim.so" ] && [ -x "$CM/lib/couchmix-wlproxy" ] && [ "$(cat "$CM/lib/couchmix-shim.stamp" 2>/dev/null)" = "$stamp" ]; then
    echo "up to date"
  else
    build=$(mktemp -d)
    cp "$CONSOLE/runner/shim.c" "$CONSOLE/runner/shim_pulse.c" "$CONSOLE/runner/shim_pulse.h" "$CONSOLE/runner/wlproxy.c" "$CONSOLE/runner/Makefile" "$build/"
    make -s -C "$build" all
    # Beside it, then renamed over it: a running game keeps the old one.
    install -m 644 "$build/couchmix-shim.so" "$CM/lib/couchmix-shim.so.new"
    mv -f "$CM/lib/couchmix-shim.so.new" "$CM/lib/couchmix-shim.so"
    install -m 755 "$build/couchmix-wlproxy" "$CM/lib/couchmix-wlproxy.new"
    mv -f "$CM/lib/couchmix-wlproxy.new" "$CM/lib/couchmix-wlproxy"
    rm -rf "$build"
    echo "$stamp" > "$CM/lib/couchmix-shim.stamp"
    echo "runner built: $CM/lib"
  fi
}
