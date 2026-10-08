# Headless stand-in for the Pi: Debian trixie arm64 (what current Raspberry Pi
# OS is built on), the patched runner, labwc on the headless wlroots backend,
# and software GL. Good for checking that the pieces fit together. Says nothing
# about Pi performance.
#
#   docker build -t couchmix-sim -f sim/Dockerfile .     (from spike/)

FROM debian:trixie

ARG LIBNODE_VERSION=v26.3.0-jsg9
# The runner: the couchmix-m019 branch of the wasmcart-native fork, pinned:
# its couchmix branch (upstream's main, afce86b, with our fixes and
# Couchmix's hooks replayed on it) plus milestone 019's big-asset fixes.
# It runs v4 carts only.
ARG WASMCART_NATIVE_REPO=https://github.com/criccomini/wasmcart-native.git
ARG WASMCART_NATIVE_REV=da27a38a7f3fc544b2b4d29d6f67e907379ca3ab

RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl git cmake g++ make pkg-config \
      libsdl2-dev libegl-dev libgles-dev \
      libasound2-dev libpulse-dev libsamplerate0-dev \
      libx11-dev libxext-dev libxcursor-dev libxi-dev libxfixes-dev libxrandr-dev libxss-dev \
      libwayland-dev libxkbcommon-dev libdecor-0-dev libdrm-dev libgbm-dev \
      labwc wlrctl grim wtype wayland-utils \
      libgl1-mesa-dri libegl-mesa0 libgles2 \
      python3 python3-pygame python3-evdev fonts-dejavu-core \
      procps psmisc \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
RUN git clone ${WASMCART_NATIVE_REPO} wasmcart-native \
    && cd wasmcart-native \
    && git checkout ${WASMCART_NATIVE_REV} \
    && mkdir -p deps/libnode \
    && curl -sL https://github.com/wasmcart/build-libnode/releases/download/${LIBNODE_VERSION}/libnode-linux-aarch64.tar.gz \
       | tar xz -C deps/libnode \
    && mkdir build && cd build && cmake .. -DCMAKE_BUILD_TYPE=Release && make -j"$(nproc)" \
    && cp wasmcart-run /usr/local/bin/ \
    && cd /build && rm -rf wasmcart-native/deps/libnode wasmcart-native/build

# Xwayland, to compare GL carts on X11 with native Wayland.
RUN apt-get update && apt-get install -y --no-install-recommends xwayland mesa-utils-bin \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m couch
USER couch
WORKDIR /home/couch
