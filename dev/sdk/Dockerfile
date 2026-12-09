# The Couchmix SDK, published as ghcr.io/couchmix/sdk:v1: what it takes
# to build a native Linux aarch64 game for the console, against the
# console's own Debian trixie libraries, plus the couchmix CLI to check,
# pack and release it.
#
#   linux/arm64  a native toolchain (GitHub's ubuntu-24.04-arm runners, an
#                Apple Silicon Mac, a Pi 5).
#   linux/amd64  a cross toolchain: aarch64-linux-gnu-gcc/g++,
#                aarch64-linux-gnu-pkg-config and the :arm64 -dev packages.
#
# Both variants answer to the same names (aarch64-linux-gnu-gcc,
# aarch64-linux-gnu-g++, aarch64-linux-gnu-pkg-config), and CMake picks
# up a toolchain file that links for 16 KiB pages (the Pi 5's kernel).
#
# Build it from the repository root:
#   docker build -f dev/sdk/Dockerfile -t couchmix-sdk .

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
COPY console/runner/__init__.py console/runner/manifest.py console/runner/
COPY console/updater/__init__.py console/updater/artifacts.py console/updater/slots.py console/updater/
COPY image/update-keys/update-signers image/update-keys/
RUN python3 dev/build-zipapp.py --version "$COUCHMIX_VERSION" -o /couchmix

FROM ${DEBIAN}
LABEL org.opencontainers.image.title="Couchmix SDK" \
      org.opencontainers.image.description="Build, check and release native Linux aarch64 games for Couchmix (v1 runtime, Debian trixie)" \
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
    case "$arch" in \
      arm64) pkgs="$tools $dev" ;; \
      amd64) dpkg --add-architecture arm64; \
             pkgs="$tools gcc-aarch64-linux-gnu g++-aarch64-linux-gnu libc6-dev-arm64-cross pkgconf:arm64"; \
             for p in $dev; do pkgs="$pkgs $p:arm64"; done ;; \
      *) echo "The Couchmix SDK builds for linux/arm64 or linux/amd64, not $arch" >&2; exit 1 ;; \
    esac; \
    $apt update; \
    $apt install -y --no-install-recommends $pkgs; \
    rm -rf /var/lib/apt/lists/*; \
    for t in gcc g++ pkg-config; do \
      command -v "aarch64-linux-gnu-$t" >/dev/null || ln -s "$(command -v "$t")" "/usr/local/bin/aarch64-linux-gnu-$t"; \
    done; \
    mkdir -p /usr/local/share/couchmix; \
    { \
      echo '# Couchmix SDK: build for the console (Linux aarch64, 16 KiB pages).'; \
      if [ "$arch" != arm64 ]; then \
        echo 'set(CMAKE_SYSTEM_NAME Linux)'; \
        echo 'set(CMAKE_SYSTEM_PROCESSOR aarch64)'; \
        echo 'set(CMAKE_LIBRARY_ARCHITECTURE aarch64-linux-gnu)'; \
        echo 'set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)'; \
      fi; \
      echo 'set(CMAKE_C_COMPILER aarch64-linux-gnu-gcc)'; \
      echo 'set(CMAKE_CXX_COMPILER aarch64-linux-gnu-g++)'; \
      echo 'set(PKG_CONFIG_EXECUTABLE aarch64-linux-gnu-pkg-config)'; \
      echo 'set(CMAKE_EXE_LINKER_FLAGS_INIT "-Wl,-z,max-page-size=16384")'; \
      echo 'set(CMAKE_SHARED_LINKER_FLAGS_INIT "-Wl,-z,max-page-size=16384")'; \
      echo 'set(CMAKE_MODULE_LINKER_FLAGS_INIT "-Wl,-z,max-page-size=16384")'; \
    } > /usr/local/share/couchmix/aarch64-linux-gnu.cmake; \
    git config --system --add safe.directory '*'

# CMake (3.21+) reads its toolchain file from the environment; Rust's cc,
# pkg-config and linker settings for the console's target.
ENV CMAKE_TOOLCHAIN_FILE=/usr/local/share/couchmix/aarch64-linux-gnu.cmake \
    CC_aarch64_unknown_linux_gnu=aarch64-linux-gnu-gcc \
    CXX_aarch64_unknown_linux_gnu=aarch64-linux-gnu-g++ \
    PKG_CONFIG_aarch64_unknown_linux_gnu=aarch64-linux-gnu-pkg-config \
    CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_LINKER=aarch64-linux-gnu-gcc \
    CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_RUSTFLAGS="-C link-arg=-Wl,-z,max-page-size=16384" \
    COUCHMIX_SDK=v1

# zipapp made it executable; COPY keeps the mode.
COPY --from=cli /couchmix /usr/local/bin/couchmix
