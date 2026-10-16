# Headless stand-in for the Pi: Debian trixie arm64 (what current Raspberry Pi
# OS is built on), the runner's jail (bubblewrap, python3-seccomp) and shim,
# labwc on the headless wlroots backend, and software GL. Good for checking
# that the pieces fit together, and for building native carts. Says nothing
# about Pi performance.
#
#   docker build -t couchmix-sim -f sim/Dockerfile .     (from spike/)
#
# Milestone 021's branch tags it couchmix-sim:m021; the scripts take the
# image from COUCHMIX_SIM_IMAGE (default couchmix-sim).

FROM debian:trixie

RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl git make gcc libc6-dev pkg-config zip \
      libsdl2-dev libsdl3-dev libegl-dev libgles-dev libwayland-dev \
      labwc wlrctl grim wtype wayland-utils \
      libgl1-mesa-dri libegl-mesa0 libgles2 \
      python3 python3-pygame python3-evdev python3-seccomp fonts-dejavu-core \
      bubblewrap procps psmisc \
    && rm -rf /var/lib/apt/lists/*

# The shim, where the runner looks for it when it isn't beside runner/
# (the repo is mounted read-only for some suites).
COPY runner/shim.c runner/Makefile /build/shim/
RUN make -C /build/shim couchmix-shim.so \
    && install -D -m 644 /build/shim/couchmix-shim.so /usr/local/lib/couchmix/couchmix-shim.so

RUN useradd -m couch
USER couch
WORKDIR /home/couch
