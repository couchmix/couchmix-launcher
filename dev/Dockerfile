# Build each target on a native Linux builder. The published image runs under msb.
ARG DEBIAN=docker.io/library/debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
FROM ${DEBIAN} AS guest-build
COPY dev/console/qemu /build/qemu
COPY console/runner/shim.c console/runner/shim_pulse.c console/runner/shim_pulse.h /build/shim/
RUN set -eu; arch=$(dpkg --print-architecture); compiler=gcc; extra=''; \
    if [ "$arch" = amd64 ]; then compiler=aarch64-linux-gnu-gcc; \
        extra='gcc-aarch64-linux-gnu libc6-dev-arm64-cross dpkg-dev build-essential ninja-build meson pkg-config python3-venv libglib2.0-dev libffi-dev zlib1g-dev xz-utils'; \
    elif [ "$arch" != arm64 ]; then exit 1; fi; \
    apt-get update; apt-get install -y --no-install-recommends gcc libc6-dev curl ca-certificates $extra; \
    mkdir -p /out/lib/couchmix /out/share/novnc; \
    "$compiler" -O2 -fPIC -fvisibility=hidden -shared /build/shim/shim.c /build/shim/shim_pulse.c \
        -ldl -lpthread -o /out/lib/couchmix/couchmix-shim.so; \
    if [ "$arch" = amd64 ]; then mkdir -p /out/libexec/couchmix-qemu; \
        /build/qemu/build-game-emulator /out/libexec/couchmix-qemu/aarch64-binfmt-P; fi; \
    curl -fsSL --retry 3 https://codeload.github.com/novnc/noVNC/tar.gz/refs/tags/v1.6.0 -o /tmp/novnc.tgz; \
    echo '5066103959ef4e9b10f37e5a148627360dd8414e4cf8a7db92bdbd022e728aaa  /tmp/novnc.tgz' | sha256sum -c -; \
    tar xzf /tmp/novnc.tgz -C /out/share/novnc --strip-components=1 noVNC-1.6.0/core noVNC-1.6.0/vendor noVNC-1.6.0/LICENSE.txt

FROM ${DEBIAN} AS guest-cli
COPY dev /src/dev
COPY launcher/couchmix_launcher/qr.py /src/launcher/couchmix_launcher/
COPY console/library /src/console/library
COPY console/runner /src/console/runner
RUN apt-get update && apt-get install -y --no-install-recommends python3 && python3 /src/dev/build-zipapp.py -o /couchmix.pyz

FROM ${DEBIAN}
COPY console/pi/steps/packages.sh launcher/packages.txt /build/
RUN bash -ec '. /build/packages.sh; arch=$(dpkg --print-architecture); \
    if [[ $arch == amd64 ]]; then dpkg --add-architecture arm64; fi; apt-get update; \
    mapfile -t qt < <(grep -E "^[a-z0-9]" /build/packages.txt); \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        "${PKGS_RUNTIME[@]/%/:arm64}" "${qt[@]}" libsdl2-2.0-0:$arch libgl1-mesa-dri:$arch \
        labwc wlr-randr wlrctl grim wtype wayvnc python3-aiohttp python3-seccomp python3-dbus-fast \
        openssh-server dbus-daemon pipewire pipewire-bin pipewire-pulse wireplumber udev bubblewrap binutils ca-certificates curl procps; \
    rm -rf /var/lib/apt/lists/* /build /etc/ssh/ssh_host_*; \
    useradd -m -G input couch; mkdir -p /home/couch/couchmix; chown couch:couch /home/couch/couchmix'
COPY --from=guest-build /out/ /usr/local/
COPY --from=guest-cli /couchmix.pyz /usr/local/bin/couchmix.pyz
COPY console/pi/udev/couchmix-pad-node /usr/local/libexec/couchmix-pad-node
COPY console/pi/udev/71-couchmix-pads.rules dev/console/60-couchmix-uinput.rules /etc/udev/rules.d/
COPY dev/console/guest-init /usr/local/bin/couchmix-init
WORKDIR /home/couch
COPY console/supervisor couchmix-console/supervisor
COPY console/library couchmix-console/library
COPY console/input couchmix-console/input
COPY console/runner couchmix-console/runner
COPY launcher/couchmix_launcher couchmix-launcher/couchmix_launcher
COPY launcher/qml couchmix-launcher/qml
COPY launcher/assets couchmix-launcher/assets
COPY launcher/fonts couchmix-launcher/fonts
COPY system/couchmix_system couchmix-system/couchmix_system
COPY system/sim/bin/wlopm couchmix-system/sim/bin/
COPY system/sim/fake_wlopm.py system/sim/fake_wlr_randr.py couchmix-system/sim/
COPY console/pi/labwc/environment dev/console/rc.xml .config/labwc/
COPY dev/console/start dev/console/start-audio dev/console/couchmix-home dev/console/viewer*.py couchmix-dev/
COPY dev/console/viewer couchmix-dev/viewer
ARG COUCHMIX_REVISION
LABEL org.opencontainers.image.revision=$COUCHMIX_REVISION
RUN set -eu; for dir in couchmix-console couchmix-system couchmix-launcher; do echo "${COUCHMIX_REVISION:-unknown}" > "$dir/REVISION"; done; \
    cd couchmix-console/runner; cat shim.c shim_pulse.c shim_pulse.h Makefile | sha256sum | cut -d' ' -f1 > /home/couch/couchmix-runner.stamp
EXPOSE 5901
ENTRYPOINT ["/usr/local/bin/couchmix-init"]
