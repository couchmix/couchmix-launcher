# Both SDK variants build natively. The amd64 variant also includes a Linux
# arm64 cross compiler and libraries. Select its CMake toolchain with
# -DCMAKE_TOOLCHAIN_FILE=/usr/local/share/couchmix/aarch64-linux-gnu.cmake.
ARG DEBIAN=docker.io/library/debian:trixie-slim
# The CLI, built from this checkout, so the image's couchmix check and pack
# validate exactly as this revision's console does.
FROM ${DEBIAN} AS cli
ARG COUCHMIX_VERSION=development
RUN apt-get -o APT::Sandbox::User=root update \
 && apt-get -o APT::Sandbox::User=root install -y --no-install-recommends python3 \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY dev/ dev/
COPY console/runner/__init__.py console/runner/manifest.py console/runner/architecture.py console/runner/
COPY console/updater/__init__.py console/updater/artifacts.py console/updater/slots.py console/updater/
COPY image/update-keys/update-signers image/update-keys/
RUN python3 dev/build-zipapp.py --version "$COUCHMIX_VERSION" -o /couchmix

FROM ${DEBIAN} AS tools
LABEL org.opencontainers.image.title="Couchmix SDK" \
      org.opencontainers.image.description="Build, check and release native Linux arm64 and amd64 games for Couchmix (v1 runtime, Debian trixie)" \
      org.opencontainers.image.source="https://github.com/couchmix/couchmix-launcher" \
      org.opencontainers.image.licenses="MIT"
ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8

# The -dev packages of the couchmix-1 runtime: what console/pi/steps/
# packages.sh installs on the console as PKGS_RUNTIME, at the same versions.
# Then one set of names on both variants (on arm64 they're the native
# tools), a CMake toolchain file, and git's safe.directory: container jobs
# run as root over a workspace that the runner's user owns.
RUN set -eu; \
    apt="apt-get -o APT::Sandbox::User=root"; \
    dev="libsdl2-dev libsdl2-image-dev libsdl2-mixer-dev libsdl2-ttf-dev libsdl2-net-dev \
         libsdl3-dev libsdl3-image-dev libsdl3-ttf-dev \
         libegl-dev libgles-dev libgl-dev libopengl-dev libglu1-mesa-dev libgbm-dev libvulkan-dev \
         libopenal-dev libpipewire-0.3-dev libpulse-dev libasound2-dev \
         libwayland-dev libdecor-0-dev libxkbcommon-dev libx11-dev libxext-dev libxi-dev"; \
    tools="ca-certificates curl file gh git make cmake ninja-build pkgconf python3 xz-utils unzip zip \
           gcc g++ libc6-dev libwayland-bin wayland-protocols"; \
    arch="$(dpkg --print-architecture)"; \
    pkgs="$tools $dev"; \
    case "$arch" in \
      amd64) dpkg --add-architecture arm64; \
             pkgs="$pkgs gcc-aarch64-linux-gnu g++-aarch64-linux-gnu"; \
             for p in $dev; do pkgs="$pkgs $p:arm64"; done ;; \
      arm64) ;; \
      *) echo "Unsupported SDK host architecture: $arch" >&2; exit 1 ;; \
    esac; \
    $apt update; \
    $apt install -y --no-install-recommends $pkgs; \
    rm -rf /var/lib/apt/lists/*; \
    git config --system --add safe.directory '*'

RUN if [ "$(dpkg --print-architecture)" = arm64 ]; then \
        ln -s "$(command -v pkg-config)" /usr/local/bin/aarch64-linux-gnu-pkg-config; \
    else \
        printf '%s\n' '#!/bin/sh' \
            'export PKG_CONFIG_LIBDIR="${PKG_CONFIG_LIBDIR:-/usr/local/lib/aarch64-linux-gnu/pkgconfig:/usr/lib/aarch64-linux-gnu/pkgconfig:/usr/share/pkgconfig}"' \
            'exec pkg-config "$@"' > /usr/local/bin/aarch64-linux-gnu-pkg-config; \
        chmod 755 /usr/local/bin/aarch64-linux-gnu-pkg-config; \
    fi

COPY dev/sdk/aarch64-linux-gnu.cmake /usr/local/share/couchmix/aarch64-linux-gnu.cmake
ENV CC_aarch64_unknown_linux_gnu=aarch64-linux-gnu-gcc \
    CXX_aarch64_unknown_linux_gnu=aarch64-linux-gnu-g++ \
    PKG_CONFIG_aarch64_unknown_linux_gnu=aarch64-linux-gnu-pkg-config \
    CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_LINKER=aarch64-linux-gnu-gcc \
    CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_RUSTFLAGS="-C link-arg=-Wl,-z,max-page-size=16384" \
    COUCHMIX_SDK=v1

FROM tools AS sdk-arm64
ENV COUCHMIX_ARCH=arm64 \
    LDFLAGS="-Wl,-z,max-page-size=16384" \
    CMAKE_TOOLCHAIN_FILE=/usr/local/share/couchmix/aarch64-linux-gnu.cmake

FROM tools AS sdk-amd64
ENV COUCHMIX_ARCH=amd64

FROM sdk-${TARGETARCH}
COPY --from=cli /couchmix /usr/local/bin/couchmix
