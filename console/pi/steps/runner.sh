# The runner (milestone 021): console/runner, Python, which the supervisor
# runs games with, and its one compiled piece, the shim preloaded into
# every game, built here into $CM/lib (where runner/jail.py looks).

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
  # Built-in runtime adapters (milestone 022): built and installed into
  # /usr/lib/couchmix/runtimes (read-only inside the jail, never writable by games).
  if [ -d "$CONSOLE/runner/runtimes" ]; then
    say "runner: built-in runtimes"
    local rstamp rbuild rpkgs
    rpkgs=$(pkg-config --modversion sdl2 glesv2 wpe-webkit-2.0 wpebackend-fdo-1.0 2>/dev/null || true)
    rstamp=$( (cat "$CONSOLE/runner/runtimes/Makefile" "$CONSOLE/runner/runtimes/"*.c "$CONSOLE/runner/runtimes/"*.h 2>/dev/null; printf '%s\n' "$rpkgs") | sha256sum | cut -d' ' -f1)
    if [ -d /usr/lib/couchmix/runtimes ] && [ "$(cat "$CM/lib/couchmix-runtimes.stamp" 2>/dev/null)" = "$rstamp" ]; then
      echo "runtimes up to date"
    else
      rbuild=$(mktemp -d)
      cp "$CONSOLE/runner/runtimes/Makefile" "$CONSOLE/runner/runtimes/"*.c "$CONSOLE/runner/runtimes/"*.h "$rbuild/"
      make -s -C "$rbuild" REQUIRE_FULL=1 all
      if live; then
        sudo install -d -m 755 /usr/lib/couchmix/runtimes /usr/lib/couchmix/runtimes/cores /usr/lib/couchmix/runtimes/bin
        for bin in couchmix-libretro couchmix-tic80 couchmix-love couchmix-web couchmix-godot couchmix-ruffle couchmix-portmaster couchmix-chiaki couchmix-cloud; do
          if [ -f "$rbuild/$bin" ]; then
            sudo install -m 755 "$rbuild/$bin" "/usr/lib/couchmix/runtimes/$bin.new"
            sudo mv -f "/usr/lib/couchmix/runtimes/$bin.new" "/usr/lib/couchmix/runtimes/$bin"
          fi
        done
      else
        install -d -m 755 /usr/lib/couchmix/runtimes /usr/lib/couchmix/runtimes/cores /usr/lib/couchmix/runtimes/bin
        for bin in couchmix-libretro couchmix-tic80 couchmix-love couchmix-web couchmix-godot couchmix-ruffle couchmix-portmaster couchmix-chiaki couchmix-cloud; do
          if [ -f "$rbuild/$bin" ]; then
            install -m 755 "$rbuild/$bin" "/usr/lib/couchmix/runtimes/$bin"
          fi
        done
      fi
      rm -rf "$rbuild"
      echo "$rstamp" > "$CM/lib/couchmix-runtimes.stamp"
      echo "runtimes installed: /usr/lib/couchmix/runtimes"
    fi
  fi
  # Native TIC-80 fantasy console (MIT, milestone 022): built from a pinned
  # upstream commit against system dynamic SDL2 with 16 KiB PT_LOAD page
  # alignment so couchmix-shim.so works on both Pi 5 (16 KiB pages) and ROCK 5C.
  say "runner: tic80"
  local tic_repo="https://github.com/nesbox/TIC-80.git"
  local tic_tag="v1.4.1"
  local tic_commit="b3dbd597eecfe6742f64001c2fe5ba6c1afe55d9"
  local tic_stamp="${tic_tag}:${tic_commit}:sdl2-sys-16k-v1"
  if [ -x /usr/lib/couchmix/runtimes/bin/tic80 ] && [ "$(cat "$CM/lib/couchmix-tic80.stamp" 2>/dev/null)" = "$tic_stamp" ]; then
    echo "tic80 up to date ($tic_tag)"
  else
    # Build inside a subshell with an EXIT trap so even set -e failures clean up /var/tmp.
    (
      set -e
      tbuild=$(mktemp -d -p /var/tmp couchmix-tic80.XXXXXX)
      trap 'rm -rf "$tbuild"' EXIT
      mkdir -p "$tbuild/tmp"
      git -C "$tbuild" init -q
      git -C "$tbuild" fetch --depth 1 "$tic_repo" "$tic_commit"
      git -C "$tbuild" checkout -q --detach FETCH_HEAD
      if [ "$(git -C "$tbuild" rev-parse HEAD)" != "$tic_commit" ]; then
        echo "tic80 commit verification failed" >&2
        exit 1
      fi
      # Initialize scripting/core submodules; skip vendor/sdl2 (PREFER_SYSTEM_SDL2=ON),
      # vendor/mruby (BUILD_WITH_RUBY=OFF), and vendor/sokol (BUILD_SOKOL=OFF).
      for sub in $(git -C "$tbuild" config --file .gitmodules --get-regexp path | awk '{print $2}'); do
        case "$sub" in
          vendor/sdl2|vendor/mruby|vendor/sokol|vendor/sdl-gpu|vendor/naett|vendor/dlfcn) continue ;;
        esac
        git -C "$tbuild" submodule update --init --depth 1 -- "$sub"
      done
      tlink=""
      case "$(uname -m)" in
        aarch64|arm64) tlink="-Wl,-z,max-page-size=16384" ;;
      esac
      # Cap build parallelism by RAM (~1.5 GiB/job) and disable GCC LTO so 2-4 GiB
      # boards (ROCK 5C / Pi 5) never OOM-thrash while compiling C++ script engines.
      mem_mb=$(awk '/MemTotal:/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 2048)
      jobs=$(( mem_mb / 1536 ))
      [ "$jobs" -lt 1 ] && jobs=1
      [ "$jobs" -gt "$(nproc)" ] && jobs=$(nproc)
      TMPDIR="$tbuild/tmp" cmake -S "$tbuild" -B "$tbuild/build" \
        -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_C_FLAGS_RELEASE="-O2 -g0 -fno-lto -DNDEBUG" \
        -DCMAKE_CXX_FLAGS_RELEASE="-O2 -g0 -fno-lto -DNDEBUG" \
        -DCMAKE_EXE_LINKER_FLAGS="$tlink" \
        -DBUILD_SOKOL=OFF \
        -DBUILD_SDL=ON \
        -DBUILD_SDLGPU=OFF \
        -DPREFER_SYSTEM_SDL2=ON \
        -DBUILD_SURF=OFF \
        -DBUILD_PRO=OFF \
        -DBUILD_LIBRETRO=OFF \
        -DBUILD_PLAYER=OFF \
        -DBUILD_TOOLS=OFF \
        -DBUILD_WITH_ALL=ON \
        -DBUILD_WITH_RUBY=OFF
      TMPDIR="$tbuild/tmp" cmake --build "$tbuild/build" --target tic80 -j"$jobs"
      if live; then
        sudo install -d -m 755 /usr/lib/couchmix/runtimes/bin
        sudo install -m 755 "$tbuild/build/bin/tic80" /usr/lib/couchmix/runtimes/bin/tic80.new
        sudo mv -f /usr/lib/couchmix/runtimes/bin/tic80.new /usr/lib/couchmix/runtimes/bin/tic80
      else
        install -d -m 755 /usr/lib/couchmix/runtimes/bin
        install -m 755 "$tbuild/build/bin/tic80" /usr/lib/couchmix/runtimes/bin/tic80
      fi
    )
    echo "$tic_stamp" > "$CM/lib/couchmix-tic80.stamp"
    echo "tic80 installed: /usr/lib/couchmix/runtimes/bin/tic80 ($tic_tag)"
  fi
  # What the wasmcart runner left on a console set up before (its binary,
  # its source and libnode's cache).
  rm -rf "$CM/bin/wasmcart-run" "$CM/bin/wasmcart-run.stamp" "$CM/bin/wasmcart-run.new" \
    "$CM/src/wasmcart-native" "$CM/cache"
  rmdir "$CM/bin" "$CM/src" 2>/dev/null || true
}
