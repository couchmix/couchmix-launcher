# Headless stand-in for the Pi: Debian trixie arm64 (what current Raspberry Pi
# OS is built on), the patched runner, labwc on the headless wlroots backend,
# and software GL. Good for checking that the pieces fit together. Says nothing
# about Pi performance.
#
#   docker build -t couchmix-sim -f sim/Dockerfile .     (from spike/)

FROM debian:trixie

ARG LIBNODE_VERSION=v26.3.0-jsg9
# The runner: the couchmix branch of the wasmcart-native fork (upstream's
# main, afce86b, with our fixes and Couchmix's hooks replayed on it, and
# milestone 019's big-asset fixes and opt-in GPU profiling), pinned. It runs
# v4 carts only. See docs/GPU_PROFILING_PROPOSAL.md before deploying this pin.
ARG WASMCART_NATIVE_REPO=https://github.com/criccomini/wasmcart-native.git
ARG WASMCART_NATIVE_REV=139619c1615e72e09fa649a8c7ca20798bfd140b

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
