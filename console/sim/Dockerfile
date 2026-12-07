FROM debian:trixie
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates labwc wlrctl grim python3 python3-evdev python3-seccomp \
      love cog libsdl2-2.0-0 libgl1-mesa-dri libegl-mesa0 fonts-dejavu-core \
      bubblewrap passt libnftables1 iproute2 procps psmisc && rm -rf /var/lib/apt/lists/*
ENV COUCHMIX_NO_GAMESCOPE=1
RUN useradd -m couch
USER couch
WORKDIR /home/couch
