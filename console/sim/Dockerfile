# Headless stand-in for the Pi: Debian trixie arm64 (what current Raspberry Pi
# OS is built on), the runner's jail (bubblewrap, python3-seccomp) and shim,
# the Godot runtime, labwc on the headless wlroots backend, and
# software GL. Good for checking that the pieces fit together, and for
# testing Godot carts. Says nothing about Pi performance.
#
#   docker build -t couchmix-sim -f sim/Dockerfile .     (from console/)
#
# Tag it couchmix-sim:m021 too (docker tag couchmix-sim couchmix-sim:m021):
# the Godot probe builder and Godot.Dockerfile default
# to that tag, while tests/run-library-tests.sh and dev/couchmix-dev take the
# image from COUCHMIX_SIM_IMAGE (default couchmix-sim).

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

# The shim and built-in runtime adapters, where the runner looks for them
# when they aren't beside runner/ (the repo is mounted read-only for some suites).
COPY runner/shim.c runner/shim_pulse.c runner/shim_pulse.h runner/Makefile /build/shim/
RUN make -C /build/shim couchmix-shim.so \
    && install -D -m 644 /build/shim/couchmix-shim.so /usr/local/lib/couchmix/couchmix-shim.so
COPY runner/runtimes/ /build/runtimes/
RUN make -C /build/runtimes install

COPY carts/godot/fetch.py carts/godot/pin.json /build/godot/
RUN case "$(uname -m)" in aarch64) arch=arm64 ;; x86_64) arch=x86_64 ;; *) exit 1 ;; esac \
    && template_dir=$(python3 /build/godot/fetch.py --templates-only --template-arch "$arch") \
    && install -D -m 755 "$template_dir/linux_release.$arch" /usr/lib/couchmix/runtimes/bin/godot4-template \
    && rm -rf /tmp/couchmix-godot

RUN useradd -m couch
USER couch
WORKDIR /home/couch
