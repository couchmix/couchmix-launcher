# Headless stand-in for the Pi: Debian trixie arm64 (what current Raspberry Pi
# OS is built on), the runner's jail (bubblewrap, python3-seccomp) and shim,
# the couchmix-1 runtime, labwc on the headless wlroots backend, and
# software GL. Good for checking that the pieces fit together, and for
# building native carts. Says nothing about Pi performance.
#
#   docker build -t couchmix-sim -f sim/Dockerfile .     (from console/)
#
# Tag it couchmix-sim:m021 too (docker tag couchmix-sim couchmix-sim:m021):
# the cart, bench cart, ports and Godot builders and Godot.Dockerfile default
# to that tag, while tests/run-library-tests.sh and dev/couchmix-dev take the
# image from COUCHMIX_SIM_IMAGE (default couchmix-sim).

FROM debian:trixie

RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl git make cmake gcc g++ libc6-dev pkg-config zip \
      libsdl2-dev libsdl3-dev libegl-dev libgles-dev libwayland-dev \
      labwc wlrctl grim wtype wayland-utils \
      libgl1-mesa-dri libegl-mesa0 libgles2 \
      python3 python3-evdev python3-seccomp fonts-dejavu-core \
      bubblewrap procps psmisc \
    && rm -rf /var/lib/apt/lists/*

# The couchmix-1 runtime: the libraries a cart's program may take for
# granted (PKGS_RUNTIME), taken from the console's own list so the two
# can't drift. Without them a port that uses one (GLU, OpenAL, SDL2_net,
# SDL3_image) ends as missing_library here, though the Pi plays it. The
# transparent network's host-side dependencies come from the same list.
COPY pi/steps/packages.sh /tmp/couchmix-packages.sh
RUN bash -c '. /tmp/couchmix-packages.sh && apt-get update \
      && apt-get install -y --no-install-recommends "${PKGS_RUNTIME[@]}" "${PKGS_NETWORK[@]}" "${PKGS_RUNTIMES[@]}" \
         libwpewebkit-2.0-dev libwpebackend-fdo-1.0-dev' \
    && rm -rf /var/lib/apt/lists/* /tmp/couchmix-packages.sh

# The shim and built-in runtime adapters, where the runner looks for them
# when they aren't beside runner/ (the repo is mounted read-only for some suites).
COPY runner/shim.c runner/shim_pulse.c runner/shim_pulse.h runner/Makefile /build/shim/
RUN make -C /build/shim couchmix-shim.so \
    && install -D -m 644 /build/shim/couchmix-shim.so /usr/local/lib/couchmix/couchmix-shim.so
COPY runner/runtimes/ /build/runtimes/
RUN make -C /build/runtimes REQUIRE_FULL=1 install

# Build pinned TIC-80 v1.4.1 against system SDL2 (matching console/pi/steps/runner.sh)
RUN bash -euo pipefail -c '\
      tbuild=/tmp/tic80-build; \
      mkdir -p "$tbuild"; \
      git -C "$tbuild" init -q; \
      git -C "$tbuild" fetch --depth 1 https://github.com/nesbox/TIC-80.git b3dbd597eecfe6742f64001c2fe5ba6c1afe55d9; \
      git -C "$tbuild" checkout -q --detach FETCH_HEAD; \
      for sub in $(git -C "$tbuild" config --file .gitmodules --get-regexp path | awk "{print \$2}"); do \
        case "$sub" in vendor/sdl2|vendor/mruby|vendor/sokol|vendor/sdl-gpu|vendor/naett|vendor/dlfcn) continue ;; esac; \
        git -C "$tbuild" submodule update --init --depth 1 -- "$sub"; \
      done; \
      tlink=""; case "$(uname -m)" in aarch64|arm64) tlink="-Wl,-z,max-page-size=16384" ;; esac; \
      cmake -S "$tbuild" -B "$tbuild/build" \
        -DCMAKE_BUILD_TYPE=Release -DCMAKE_C_FLAGS_RELEASE="-O2 -g0 -fno-lto -DNDEBUG" \
        -DCMAKE_CXX_FLAGS_RELEASE="-O2 -g0 -fno-lto -DNDEBUG" -DCMAKE_EXE_LINKER_FLAGS="$tlink" \
        -DBUILD_SOKOL=OFF -DBUILD_SDL=ON -DBUILD_SDLGPU=OFF -DPREFER_SYSTEM_SDL2=ON \
        -DBUILD_SURF=OFF -DBUILD_PRO=OFF -DBUILD_LIBRETRO=OFF -DBUILD_PLAYER=OFF \
        -DBUILD_TOOLS=OFF -DBUILD_WITH_ALL=ON -DBUILD_WITH_RUBY=OFF; \
      cmake --build "$tbuild/build" --target tic80 -j"$(nproc)"; \
      install -m 755 "$tbuild/build/bin/tic80" /usr/lib/couchmix/runtimes/bin/tic80; \
      rm -rf "$tbuild"'

RUN useradd -m couch
USER couch
WORKDIR /home/couch
