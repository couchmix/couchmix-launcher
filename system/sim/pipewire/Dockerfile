# Real PipeWire and WirePlumber from trixie (the Pi's), to check
# couchmix-system's sound against the real pw-dump and wpctl rather than a
# fake. From the repo root:
#
#   docker build -t couchmix-pipewire-test system/sim/pipewire
#   docker run --rm -v "$PWD/system":/system:ro couchmix-pipewire-test sh /system/sim/pipewire/check.sh
FROM debian:trixie
RUN apt-get update && apt-get install -y --no-install-recommends \
      pipewire pipewire-bin wireplumber dbus python3 coreutils procps \
    && rm -rf /var/lib/apt/lists/*
