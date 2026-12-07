# Real PipeWire, pipewire-pulse, and WirePlumber from trixie on amd64, to
# check couchmix-system's sound against the real pw-dump, wpctl, and
# pulse/native hardening rather than a fake. From the repo root:
#
#   docker build -t couchmix-pipewire-test system/sim/pipewire
#   docker run --rm -v "$PWD/system":/system:ro -v "$PWD":/repo:ro couchmix-pipewire-test sh /system/sim/pipewire/check.sh
FROM debian:trixie
RUN apt-get -o APT::Sandbox::User=root update && apt-get -o APT::Sandbox::User=root install -y --no-install-recommends \
      pipewire pipewire-bin pipewire-pulse wireplumber pulseaudio-utils dbus python3 coreutils procps \
    && rm -rf /var/lib/apt/lists/*
