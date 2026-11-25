# The runner (milestone 021): console/runner, Python, which the supervisor
# runs games with, and its one compiled piece, the shim preloaded into
# every game, built here into $CM/lib (where runner/jail.py looks).

# Cap build parallelism by RAM (~1.5 GiB/job, minimum 1) so 2-4 GiB boards
# (ROCK 5C / Pi 5) never OOM-thrash while compiling C++ / multimedia code.
runner_build_jobs() {
  local mem_mb jobs cpus
  mem_mb=$(awk '/MemTotal:/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 2048)
  jobs=$(( mem_mb / 1536 ))
  [ "$jobs" -lt 1 ] && jobs=1
  cpus=$(nproc 2>/dev/null || echo 1)
  [ "$jobs" -gt "$cpus" ] && jobs=$cpus
  printf '%s\n' "$jobs"
}

# Linker alignment flags for 16 KiB page kernels (Pi 5) and ROCK 5C.
runner_page_align_ldflags() {
  case "$(uname -m)" in
    aarch64|arm64) printf '%s\n' "-Wl,-z,max-page-size=16384" ;;
  esac
}

# Record GPLv3/LGPL/Apache source-offer metadata for a built-from-source
# runtime component under /usr/share/doc/couchmix/source-offers/.
runner_record_source_offer() {
  local component=$1 license=$2 repo=$3 ref=$4 commit=$5 install_path=$6
  local dir=/usr/share/doc/couchmix/source-offers
  local tmp
  tmp=$(mktemp)
  cat > "$tmp" <<EOF
COMPONENT=$component
LICENSE=$license
REPO=$repo
REF=$ref
COMMIT=$commit
INSTALL_PATH=$install_path
SOURCE_OFFER=Corresponding source code is available from $repo at commit $commit (ref $ref), or upon written request in accordance with $license.
EOF
  if live; then
    sudo install -D -o root -g root -m 644 "$tmp" "$dir/$component.txt"
  else
    install -D -o root -g root -m 644 "$tmp" "$dir/$component.txt"
  fi
  rm -f "$tmp"
}

# Atomically install a staged directory tree into $dst_dir without overwriting
# mapped shared-library inodes in place: creates directories, installs regular
# files via <dst>.new + mv -f, and updates symlinks via ln -sfn.
runner_install_tree_atomic() {
  local src_dir=${1%/} dst_dir=${2%/}
  local run=()
  if live; then
    run=(sudo)
  fi
  ${run[@]+"${run[@]}"} install -d -m 755 "$dst_dir"
  local path rel target mode
  while IFS= read -r -d '' path; do
    rel=${path#"$src_dir"/}
    ${run[@]+"${run[@]}"} install -d -m 755 "$dst_dir/$rel"
  done < <(find "$src_dir" -mindepth 1 -type d -print0)
  while IFS= read -r -d '' path; do
    rel=${path#"$src_dir"/}
    mode=644
    if [ -x "$path" ]; then
      mode=755
    fi
    ${run[@]+"${run[@]}"} install -m "$mode" "$path" "$dst_dir/$rel.new"
    ${run[@]+"${run[@]}"} mv -f "$dst_dir/$rel.new" "$dst_dir/$rel"
  done < <(find "$src_dir" -mindepth 1 -type f -print0)
  while IFS= read -r -d '' path; do
    rel=${path#"$src_dir"/}
    target=$(readlink "$path")
    ${run[@]+"${run[@]}"} ln -sfn "$target" "$dst_dir/$rel"
  done < <(find "$src_dir" -mindepth 1 -type l -print0)
}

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
  # Built-in runtime adapters (milestones 022-023): built and installed into
  # /usr/lib/couchmix/runtimes (read-only inside the jail, never writable by games).
  if [ -d "$CONSOLE/runner/runtimes" ]; then
    say "runner: built-in runtimes"
    local rstamp rbuild rpkgs
    rpkgs=$(pkg-config --modversion sdl2 glesv2 wpe-webkit-2.0 wpebackend-fdo-1.0 2>/dev/null || true)
    rstamp=$( (cat "$CONSOLE/runner/runtimes/Makefile" "$CONSOLE/runner/runtimes/"*.c "$CONSOLE/runner/runtimes/"*.h "$CONSOLE/runner/runtimes/portmaster/"* 2>/dev/null; printf '%s\n' "$rpkgs") | sha256sum | cut -d' ' -f1)
    if [ -d /usr/lib/couchmix/runtimes ] && [ "$(cat "$CM/lib/couchmix-runtimes.stamp" 2>/dev/null)" = "$rstamp" ]; then
      echo "runtimes up to date"
    else
      rbuild=$(mktemp -d)
      cp "$CONSOLE/runner/runtimes/Makefile" "$CONSOLE/runner/runtimes/"*.c "$CONSOLE/runner/runtimes/"*.h "$rbuild/"
      make -s -C "$rbuild" REQUIRE_FULL=1 all
      if live; then
        sudo install -d -m 755 /usr/lib/couchmix/runtimes /usr/lib/couchmix/runtimes/cores /usr/lib/couchmix/runtimes/bin /usr/lib/couchmix/runtimes/portmaster
        for bin in couchmix-libretro couchmix-tic80 couchmix-love couchmix-web couchmix-moonlight couchmix-godot couchmix-ruffle couchmix-portmaster couchmix-chiaki couchmix-cloud; do
          if [ -f "$rbuild/$bin" ]; then
            sudo install -m 755 "$rbuild/$bin" "/usr/lib/couchmix/runtimes/$bin.new"
            sudo mv -f "/usr/lib/couchmix/runtimes/$bin.new" "/usr/lib/couchmix/runtimes/$bin"
          fi
        done
        if [ -d "$CONSOLE/runner/runtimes/portmaster" ]; then
          for txt in control.txt mod_couchmix.txt; do
            if [ -f "$CONSOLE/runner/runtimes/portmaster/$txt" ]; then
              sudo install -m 644 "$CONSOLE/runner/runtimes/portmaster/$txt" "/usr/lib/couchmix/runtimes/portmaster/$txt.new"
              sudo mv -f "/usr/lib/couchmix/runtimes/portmaster/$txt.new" "/usr/lib/couchmix/runtimes/portmaster/$txt"
            fi
          done
          for helper in pm_platform_helper gptokeyb; do
            if [ -f "$CONSOLE/runner/runtimes/portmaster/$helper" ]; then
              sudo install -m 755 "$CONSOLE/runner/runtimes/portmaster/$helper" "/usr/lib/couchmix/runtimes/portmaster/$helper.new"
              sudo mv -f "/usr/lib/couchmix/runtimes/portmaster/$helper.new" "/usr/lib/couchmix/runtimes/portmaster/$helper"
            fi
          done
        fi
      else
        install -d -m 755 /usr/lib/couchmix/runtimes /usr/lib/couchmix/runtimes/cores /usr/lib/couchmix/runtimes/bin /usr/lib/couchmix/runtimes/portmaster
        for bin in couchmix-libretro couchmix-tic80 couchmix-love couchmix-web couchmix-moonlight couchmix-godot couchmix-ruffle couchmix-portmaster couchmix-chiaki couchmix-cloud; do
          if [ -f "$rbuild/$bin" ]; then
            install -m 755 "$rbuild/$bin" "/usr/lib/couchmix/runtimes/$bin"
          fi
        done
        if [ -d "$CONSOLE/runner/runtimes/portmaster" ]; then
          for txt in control.txt mod_couchmix.txt; do
            if [ -f "$CONSOLE/runner/runtimes/portmaster/$txt" ]; then
              install -m 644 "$CONSOLE/runner/runtimes/portmaster/$txt" "/usr/lib/couchmix/runtimes/portmaster/$txt"
            fi
          done
          for helper in pm_platform_helper gptokeyb; do
            if [ -f "$CONSOLE/runner/runtimes/portmaster/$helper" ]; then
              install -m 755 "$CONSOLE/runner/runtimes/portmaster/$helper" "/usr/lib/couchmix/runtimes/portmaster/$helper"
            fi
          done
        fi
      fi
      rm -rf "$rbuild"
      echo "$rstamp" > "$CM/lib/couchmix-runtimes.stamp"
      echo "runtimes installed: /usr/lib/couchmix/runtimes"
    fi
  fi
  # Optional pinned ARM64 download hooks for Godot 4 export template and Ruffle
  # desktop binary (docs/MILESTONE_024.md). Set both *_URL and *_SHA256 to
  # provision checksum-verified ARM64 binaries into /usr/lib/couchmix/runtimes/bin/.
  runner_install_pinned_bin() {
    local name=$1 url=$2 sha=$3
    local dst="/usr/lib/couchmix/runtimes/bin/$name"
    local stamp_file="$CM/lib/couchmix-$name.stamp"
    local env_key="${name^^}"
    env_key="${env_key//-/_}"
    if [ -z "$url" ] || [ -z "$sha" ]; then
      echo "$name: optional pinned ARM64 hook not configured (set COUCHMIX_${env_key}_URL and COUCHMIX_${env_key}_SHA256 to provision)"
      return 0
    fi
    if [ -x "$dst" ] && [ "$(cat "$stamp_file" 2>/dev/null)" = "$sha" ]; then
      echo "$name up to date"
      return 0
    fi
    (
      set -e
      dl=$(mktemp -d -p /var/tmp "couchmix-$name.XXXXXX")
      trap 'rm -rf "$dl"' EXIT
      curl -fsSL "$url" -o "$dl/bin"
      got=$(sha256sum "$dl/bin" | cut -d' ' -f1)
      if [ "$got" != "$sha" ]; then
        echo "$name sha256 mismatch ($got != $sha)" >&2
        exit 1
      fi
      if live; then
        sudo install -d -m 755 /usr/lib/couchmix/runtimes/bin
        sudo install -m 755 "$dl/bin" "$dst.new"
        sudo mv -f "$dst.new" "$dst"
      else
        install -d -m 755 /usr/lib/couchmix/runtimes/bin
        install -m 755 "$dl/bin" "$dst"
      fi
    )
    echo "$sha" > "$stamp_file"
    echo "$name installed: $dst"
  }
  runner_install_pinned_bin "godot4-template" "${COUCHMIX_GODOT4_TEMPLATE_URL:-}" "${COUCHMIX_GODOT4_TEMPLATE_SHA256:-}"
  runner_install_pinned_bin "ruffle" "${COUCHMIX_RUFFLE_URL:-}" "${COUCHMIX_RUFFLE_SHA256:-}"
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
      tlink=$(runner_page_align_ldflags)
      jobs=$(runner_build_jobs)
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
  # Phase 2 Radxa ROCK 5C hardware decode stack (docs/MILESTONE_023.md):
  # self-contained mpp (librockchip_mpp), librga, and minimal decoder-only
  # ffmpeg-rockchip installed exclusively into /usr/lib/couchmix/runtimes/lib/
  # so system Debian FFmpeg and Mesa packages remain completely untouched.
  local target_board
  target_board=$(board)
  local rt_prefix="/usr/lib/couchmix/runtimes"
  local rt_libdir="$rt_prefix/lib"
  local rk_stack_stamp="none"
  if [ "$target_board" = rock5c ]; then
    # 1) Rockchip MPP (librockchip_mpp, Apache-2.0)
    say "runner: rock5c mpp"
    local mpp_repo="${COUCHMIX_MPP_REPO:-https://github.com/nyanmisaka/mpp.git}"
    local mpp_ref="${COUCHMIX_MPP_REF:-jellyfin-mpp}"
    local mpp_commit="${COUCHMIX_MPP_COMMIT:-848b885f95587994a53216e435f650041a894e31}"
    local mpp_stamp="${mpp_ref}:${mpp_commit}:rkmpp-16k-v2"
    if ls "$rt_libdir"/librockchip_mpp.so* >/dev/null 2>&1 \
        && [ "$(cat "$CM/lib/couchmix-mpp.stamp" 2>/dev/null)" = "$mpp_stamp" ]; then
      echo "mpp up to date ($mpp_ref)"
    else
      (
        set -e
        mbuild=$(mktemp -d -p /var/tmp couchmix-mpp.XXXXXX)
        trap 'rm -rf "$mbuild"' EXIT
        mkdir -p "$mbuild/tmp" "$mbuild/stage"
        git -C "$mbuild" init -q
        git -C "$mbuild" fetch --depth 1 "$mpp_repo" "$mpp_commit"
        git -C "$mbuild" checkout -q --detach FETCH_HEAD
        resolved=$(git -C "$mbuild" rev-parse HEAD)
        if [ "$resolved" != "$mpp_commit" ]; then
          echo "mpp commit verification failed ($resolved != $mpp_commit)" >&2
          exit 1
        fi
        tlink=$(runner_page_align_ldflags)
        jobs=$(runner_build_jobs)
        TMPDIR="$mbuild/tmp" cmake -S "$mbuild" -B "$mbuild/build" \
          -DCMAKE_BUILD_TYPE=Release \
          -DCMAKE_INSTALL_PREFIX="$rt_prefix" \
          -DCMAKE_INSTALL_LIBDIR=lib \
          -DCMAKE_C_FLAGS_RELEASE="-O2 -g0 -fno-lto -DNDEBUG" \
          -DCMAKE_CXX_FLAGS_RELEASE="-O2 -g0 -fno-lto -DNDEBUG" \
          -DCMAKE_SHARED_LINKER_FLAGS="$tlink" \
          -DBUILD_SHARED_LIBS=ON \
          -DBUILD_TEST=OFF
        TMPDIR="$mbuild/tmp" cmake --build "$mbuild/build" -j"$jobs"
        DESTDIR="$mbuild/stage" cmake --install "$mbuild/build"
        runner_install_tree_atomic "$mbuild/stage$rt_prefix" "$rt_prefix"
        runner_record_source_offer "mpp" "Apache-2.0" "$mpp_repo" "$mpp_ref" "$resolved" "$rt_libdir"
      )
      echo "$mpp_stamp" > "$CM/lib/couchmix-mpp.stamp"
      echo "mpp installed: $rt_libdir/librockchip_mpp.so ($mpp_ref)"
    fi

    # 2) Rockchip RGA (librga, Apache-2.0)
    say "runner: rock5c librga"
    local rga_repo="${COUCHMIX_RGA_REPO:-https://github.com/nyanmisaka/rk-mirrors.git}"
    local rga_ref="${COUCHMIX_RGA_REF:-jellyfin-rga}"
    local rga_commit="${COUCHMIX_RGA_COMMIT:-1d330cc28551943bed3380261a5a9c6fbd58ff53}"
    local rga_stamp="${rga_ref}:${rga_commit}:librga-16k-v1"
    if ls "$rt_libdir"/librga.so* >/dev/null 2>&1 \
        && [ "$(cat "$CM/lib/couchmix-librga.stamp" 2>/dev/null)" = "$rga_stamp" ]; then
      echo "librga up to date ($rga_ref)"
    else
      (
        set -e
        gbuild=$(mktemp -d -p /var/tmp couchmix-librga.XXXXXX)
        trap 'rm -rf "$gbuild"' EXIT
        mkdir -p "$gbuild/src" "$gbuild/tmp" "$gbuild/stage"
        git -C "$gbuild/src" init -q
        git -C "$gbuild/src" fetch --depth 1 "$rga_repo" "$rga_commit"
        git -C "$gbuild/src" checkout -q --detach FETCH_HEAD
        resolved=$(git -C "$gbuild/src" rev-parse HEAD)
        if [ "$resolved" != "$rga_commit" ]; then
          echo "librga commit verification failed ($resolved != $rga_commit)" >&2
          exit 1
        fi
        tlink=$(runner_page_align_ldflags)
        jobs=$(runner_build_jobs)
        meson_link_args=()
        if [ -n "$tlink" ]; then
          meson_link_args=("-Dc_link_args=$tlink" "-Dcpp_link_args=$tlink")
        fi
        TMPDIR="$gbuild/tmp" meson setup "$gbuild/src" "$gbuild/build" \
          --prefix="$rt_prefix" \
          --libdir=lib \
          --buildtype=release \
          --default-library=shared \
          -Dcpp_args=-fpermissive \
          -Dlibdrm=false \
          -Dlibrga_demo=false \
          ${meson_link_args[@]+"${meson_link_args[@]}"}
        TMPDIR="$gbuild/tmp" ninja -C "$gbuild/build" -j"$jobs"
        DESTDIR="$gbuild/stage" ninja -C "$gbuild/build" install
        runner_install_tree_atomic "$gbuild/stage$rt_prefix" "$rt_prefix"
        runner_record_source_offer "librga" "Apache-2.0" "$rga_repo" "$rga_ref" "$resolved" "$rt_libdir"
      )
      echo "$rga_stamp" > "$CM/lib/couchmix-librga.stamp"
      echo "librga installed: $rt_libdir/librga.so ($rga_ref)"
    fi

    # 3) Minimal decoder-only ffmpeg-rockchip 7.1 (LGPL-3.0-or-later)
    say "runner: rock5c ffmpeg-rockchip"
    local ff_repo="${COUCHMIX_FFMPEG_ROCKCHIP_REPO:-https://github.com/nyanmisaka/ffmpeg-rockchip.git}"
    local ff_ref="${COUCHMIX_FFMPEG_ROCKCHIP_REF:-7.1}"
    local ff_commit="${COUCHMIX_FFMPEG_ROCKCHIP_COMMIT:-0dc90ed512267173074e96ba0a129c3219fd355f}"
    local ff_stamp="${ff_ref}:${ff_commit}:${mpp_stamp}:${rga_stamp}:rkmpp-dec-v2"
    rk_stack_stamp="$ff_stamp"
    if ls "$rt_libdir"/libavcodec.so* >/dev/null 2>&1 \
        && ls "$rt_libdir"/libavutil.so* >/dev/null 2>&1 \
        && ls "$rt_libdir"/libswscale.so* >/dev/null 2>&1 \
        && [ "$(cat "$CM/lib/couchmix-ffmpeg-rockchip.stamp" 2>/dev/null)" = "$ff_stamp" ]; then
      echo "ffmpeg-rockchip up to date ($ff_ref)"
    else
      (
        set -e
        fbuild=$(mktemp -d -p /var/tmp couchmix-ffmpeg-rockchip.XXXXXX)
        trap 'rm -rf "$fbuild"' EXIT
        mkdir -p "$fbuild/tmp" "$fbuild/stage"
        git -C "$fbuild" init -q
        git -C "$fbuild" fetch --depth 1 "$ff_repo" "$ff_commit"
        git -C "$fbuild" checkout -q --detach FETCH_HEAD
        resolved=$(git -C "$fbuild" rev-parse HEAD)
        if [ "$resolved" != "$ff_commit" ]; then
          echo "ffmpeg-rockchip commit verification failed ($resolved != $ff_commit)" >&2
          exit 1
        fi
        tlink=$(runner_page_align_ldflags)
        jobs=$(runner_build_jobs)
        rga_flag="--enable-rkrga"
        if ! "$fbuild/configure" --help 2>/dev/null | grep -q -- '--enable-rkrga'; then
          rga_flag="--enable-rga"
        fi
        export PKG_CONFIG_PATH="$rt_libdir/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
        cd "$fbuild"
        TMPDIR="$fbuild/tmp" ./configure \
          --prefix="$rt_prefix" \
          --libdir="$rt_libdir" \
          --enable-shared \
          --disable-static \
          --enable-version3 \
          --enable-rkmpp \
          "$rga_flag" \
          --enable-libdrm \
          --enable-swscale \
          --disable-programs \
          --disable-doc \
          --disable-encoders \
          --disable-muxers \
          --disable-demuxers \
          --disable-avdevice \
          --disable-avformat \
          --disable-avfilter \
          --disable-decoders \
          --enable-decoder=h264_rkmpp,hevc_rkmpp,av1_rkmpp,h264,hevc,opus,aac,pcm_s16le \
          --extra-cflags="-O2 -g0 -I$rt_prefix/include" \
          --extra-ldflags="-L$rt_libdir -Wl,-rpath,$rt_libdir $tlink"
        TMPDIR="$fbuild/tmp" make -j"$jobs"
        DESTDIR="$fbuild/stage" make install
        runner_install_tree_atomic "$fbuild/stage$rt_prefix" "$rt_prefix"
        runner_record_source_offer "ffmpeg-rockchip" "LGPL-3.0-or-later" "$ff_repo" "$ff_ref" "$resolved" "$rt_libdir"
      )
      echo "$ff_stamp" > "$CM/lib/couchmix-ffmpeg-rockchip.stamp"
      echo "ffmpeg-rockchip installed: $rt_libdir ($ff_ref)"
    fi
  fi

  # Moonlight-Qt (GPL-3.0-or-later, milestone 023): built from pinned upstream
  # release tag v6.1.0 with Qt6 Wayland, SDL2, 16 KiB PT_LOAD alignment on
  # aarch64, and RAM-capped parallelism. On ROCK 5C, links against the private
  # RKMPP/RGA FFmpeg stack in /usr/lib/couchmix/runtimes/lib via RPATH.
  say "runner: moonlight-qt"
  local ml_repo="${COUCHMIX_MOONLIGHT_REPO:-https://github.com/moonlight-stream/moonlight-qt.git}"
  local ml_tag="${COUCHMIX_MOONLIGHT_TAG:-v6.1.0}"
  local ml_commit="${COUCHMIX_MOONLIGHT_COMMIT:-f786e94c7b2f943e24e65d7d74deb539b827fc84}"
  local ml_stamp="${ml_tag}:${ml_commit}:qt6-wayland-16k-${target_board}:${rk_stack_stamp}:v2"
  if [ -x /usr/lib/couchmix/runtimes/bin/moonlight-qt ] \
      && [ "$(cat "$CM/lib/couchmix-moonlight-qt.stamp" 2>/dev/null)" = "$ml_stamp" ]; then
    echo "moonlight-qt up to date ($ml_tag)"
  else
    (
      set -e
      mlbuild=$(mktemp -d -p /var/tmp couchmix-moonlight-qt.XXXXXX)
      trap 'rm -rf "$mlbuild"' EXIT
      mkdir -p "$mlbuild/tmp" "$mlbuild/build"
      git -C "$mlbuild" init -q
      git -C "$mlbuild" fetch --depth 1 "$ml_repo" "$ml_commit"
      git -C "$mlbuild" checkout -q --detach FETCH_HEAD
      resolved=$(git -C "$mlbuild" rev-parse HEAD)
      if [ "$resolved" != "$ml_commit" ]; then
        echo "moonlight-qt commit verification failed ($resolved != $ml_commit)" >&2
        exit 1
      fi
      # Initialize only Linux build submodules; skip the ~300 MB Windows/macOS
      # `libs` prebuilts and `soundio/libsoundio`.
      git -C "$mlbuild" submodule update --init --recursive --depth 1 -- moonlight-common-c/moonlight-common-c
      git -C "$mlbuild" submodule update --init --depth 1 -- qmdnsengine/qmdnsengine h264bitstream/h264bitstream app/SDL_GameControllerDB
      mlink=$(runner_page_align_ldflags)
      if [ "$target_board" = rock5c ]; then
        export PKG_CONFIG_PATH="$rt_libdir/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
        mlink="${mlink:+$mlink }-Wl,-rpath,$rt_libdir -L$rt_libdir"
      fi
      jobs=$(runner_build_jobs)
      cd "$mlbuild/build"
      TMPDIR="$mlbuild/tmp" qmake6 "$mlbuild/moonlight-qt.pro" \
        CONFIG+=release \
        "QMAKE_CFLAGS_RELEASE=-O2 -g0 -fno-lto" \
        "QMAKE_CXXFLAGS_RELEASE=-O2 -g0 -fno-lto" \
        "QMAKE_LFLAGS+=$mlink"
      TMPDIR="$mlbuild/tmp" make -j"$jobs"
      mlbin="$mlbuild/build/app/moonlight"
      [ -x "$mlbin" ] || mlbin="$mlbuild/build/app/moonlight-qt"
      if [ ! -x "$mlbin" ]; then
        echo "moonlight-qt binary missing after build" >&2
        exit 1
      fi
      if live; then
        sudo install -d -m 755 /usr/lib/couchmix/runtimes/bin
        sudo install -m 755 "$mlbin" /usr/lib/couchmix/runtimes/bin/moonlight-qt.new
        sudo mv -f /usr/lib/couchmix/runtimes/bin/moonlight-qt.new /usr/lib/couchmix/runtimes/bin/moonlight-qt
      else
        install -d -m 755 /usr/lib/couchmix/runtimes/bin
        install -m 755 "$mlbin" /usr/lib/couchmix/runtimes/bin/moonlight-qt
      fi
      runner_record_source_offer "moonlight-qt" "GPL-3.0-or-later" "$ml_repo" "$ml_tag" "$resolved" "/usr/lib/couchmix/runtimes/bin/moonlight-qt"
    )
    echo "$ml_stamp" > "$CM/lib/couchmix-moonlight-qt.stamp"
    echo "moonlight-qt installed: /usr/lib/couchmix/runtimes/bin/moonlight-qt ($ml_tag)"
  fi
  # What the wasmcart runner left on a console set up before (its binary,
  # its source and libnode's cache).
  rm -rf "$CM/bin/wasmcart-run" "$CM/bin/wasmcart-run.stamp" "$CM/bin/wasmcart-run.new" \
    "$CM/src/wasmcart-native" "$CM/cache"
  rmdir "$CM/bin" "$CM/src" 2>/dev/null || true
}
