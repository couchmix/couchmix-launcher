# Headless stand-in for the Pi: Debian trixie arm64 (what current Raspberry Pi
# OS is built on), the couchmix-1 runtime's libraries, the runner's jail
# (bubblewrap, python3-seccomp) and shim, labwc on the headless wlroots
# backend, and software GL. Good for checking that the pieces fit together,
# for building native carts against the console's libraries, and for running
# them. Says nothing about Pi performance.
#
#   docker build -t couchmix-sim -f sim/Dockerfile .     (from console/)
#
# Tag it couchmix-sim:m021 too (docker tag couchmix-sim couchmix-sim:m021):
# the Godot probe builder defaults to that tag, while
# tests/run-library-tests.sh and dev/couchmix-dev take the image from
# COUCHMIX_SIM_IMAGE (default couchmix-sim).

FROM debian:trixie

RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl make gcc libc6-dev pkg-config \
      libsdl2-dev libegl-dev \
      labwc wlrctl grim wtype wayland-utils \
      libgl1-mesa-dri libegl-mesa0 libgles2 \
      python3 python3-evdev python3-seccomp fonts-dejavu-core \
      bubblewrap procps psmisc \
    && rm -rf /var/lib/apt/lists/*

COPY pi/steps/packages.sh /tmp/couchmix-packages.sh
RUN bash -c '. /tmp/couchmix-packages.sh && apt-get update \
      && apt-get install -y --no-install-recommends "${PKGS_RUNTIME[@]}"' \
    && rm -rf /var/lib/apt/lists/* /tmp/couchmix-packages.sh

# The shim, where the runner looks for it when it isn't beside runner/ (the
# repo is mounted read-only for some suites).
COPY runner/shim.c runner/shim_pulse.c runner/shim_pulse.h runner/Makefile /build/shim/
RUN make -C /build/shim couchmix-shim.so \
    && install -D -m 644 /build/shim/couchmix-shim.so /usr/local/lib/couchmix/couchmix-shim.so
RUN useradd -m couch
USER couch
WORKDIR /home/couch
