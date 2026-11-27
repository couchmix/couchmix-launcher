# The runner (milestone 021): console/runner, Python, which the supervisor
# runs games with, and its one compiled piece, the shim preloaded into
# every game, built here into $CM/lib (where runner/jail.py looks).

runner_adapters_stamp() {
  local src=$1
  {
    cat "$src/Makefile" "$src/adapters.list" "$src/couchmix_godot.c"
  } | sha256sum | cut -d' ' -f1
}

runner_install_adapters() (
  local src=$1 dst=$2 stamp_file=$3 stamp adapter complete=true
  stamp=$(runner_adapters_stamp "$src")
  while IFS= read -r adapter; do
    if [ ! -x "$dst/$adapter" ] || [ ! -f "$dst/$adapter" ]; then
      complete=false
      break
    fi
  done < "$src/adapters.list"
  if [ "$complete" = true ] && [ "$(cat "$stamp_file" 2>/dev/null)" = "$stamp" ]; then
    echo "runtimes up to date"
  else
    local build
    build=$(mktemp -d)
    trap 'rm -rf "$build"' EXIT
    cp "$src/Makefile" "$src/adapters.list" "$src/couchmix_godot.c" "$build/"
    make -s -C "$build" couchmix-godot
    local run=()
    if live; then run=(sudo); fi
    "${run[@]}" install -D -m 755 "$build/couchmix-godot" "$dst/couchmix-godot.new"
    "${run[@]}" mv -f "$dst/couchmix-godot.new" "$dst/couchmix-godot"
    echo "$stamp" > "$stamp_file"
    echo "runtimes installed: $dst"
  fi
  # An upgrade can leave the previous console streaming adapters installed.
  local run=()
  if live; then
    run=(sudo)
  fi
  for adapter in couchmix-chiaki couchmix-cloud couchmix-libretro couchmix-tic80 couchmix-love couchmix-web couchmix-ruffle couchmix-portmaster couchmix-moonlight; do
    if [ -e "$dst/$adapter" ] || [ -L "$dst/$adapter" ]; then
      "${run[@]}" rm -f -- "$dst/$adapter"
    fi
  done
)

step_runner() {
  say "runner: the shim"
  mkdir -p "$CM/lib" "$CM/carts" "$CM/results"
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
  say "runner: built-in runtimes"
  runner_install_adapters "$CONSOLE/runner/runtimes" /usr/lib/couchmix/runtimes "$CM/lib/couchmix-runtimes.stamp"
  if [ -d "$CONSOLE/toybox" ]; then
    local run=()
    if live; then run=(sudo); fi
    "${run[@]}" install -d -m 755 /usr/share/couchmix/toybox
    "${run[@]}" rsync -a --delete "$CONSOLE/toybox/" /usr/share/couchmix/toybox/
  fi
  # The studio jails `t3 serve` and its agents itself (bwrap, plus a
  # memory-capped `systemd-run --user --scope`: console/studio/t3_bridge.py).
  # Earlier setups copied a couchmix-studio unit and slice that nothing ran.
  if [ -e /etc/systemd/system/couchmix-studio.service ] || [ -e /etc/systemd/system/couchmix-studio.slice ]; then
    local run=()
    if live; then run=(sudo); fi
    "${run[@]}" rm -f /etc/systemd/system/couchmix-studio.service /etc/systemd/system/couchmix-studio.slice
  fi
  local godot_src="$CONSOLE/carts/godot"
  local dst=/usr/lib/couchmix/runtimes/bin/godot4-template
  local pin
  pin=$(sha256sum "$godot_src/pin.json" | cut -d' ' -f1)
  if [ -x "$dst" ] && [ "$(cat "$CM/lib/godot4-template.stamp" 2>/dev/null)" = "$pin" ]; then
    return
  fi
  (
    set -e
    cache=$(mktemp -d -p /var/tmp couchmix-godot.XXXXXX)
    trap 'rm -rf "$cache"' EXIT
    template_dir=$(COUCHMIX_GODOT_CACHE="$cache" python3 "$godot_src/fetch.py" --templates-only)
    local run=()
    if live; then run=(sudo); fi
    "${run[@]}" install -D -m 755 "$template_dir/linux_release.arm64" "$dst.new"
    "${run[@]}" mv -f "$dst.new" "$dst"
  )
  echo "$pin" > "$CM/lib/godot4-template.stamp"
}

# The studio's pinned tools (console/studio/tools_pin.json): T3 Code and the
# Claude Code / Codex CLIs it runs, under /usr/lib/couchmix/studio and linked
# into /usr/local/bin, where the supervisor's PATH finds them. Read-only to the
# console user: the studio's jail binds them as they are, and they don't
# update themselves.
step_studio_tools() {
  say "studio: T3 Code and the agent CLIs"
  local src="$CONSOLE/studio" pin
  pin=$(sha256sum "$src/tools_pin.json" "$src/fetch_tools.py" | sha256sum | cut -d' ' -f1)
  if [ "$(cat "$CM/lib/studio-tools.stamp" 2>/dev/null)" = "$pin" ] && [ -x /usr/local/bin/t3 ]; then
    echo "up to date"
    return
  fi
  local run=()
  if live; then run=(sudo); fi
  "${run[@]}" python3 "$src/fetch_tools.py" --root /usr/lib/couchmix/studio --bin-dir /usr/local/bin
  mkdir -p "$CM/lib"
  echo "$pin" > "$CM/lib/studio-tools.stamp"
}
