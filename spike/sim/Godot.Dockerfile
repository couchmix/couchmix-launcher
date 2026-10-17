# Dedicated native Godot integration image. The engine remains the stock
# export in the fixture; these packages provide an isolated sound server
# and its recorder, which the ordinary sim deliberately omits.
#
# docker build --platform linux/arm64 --build-arg BASE=couchmix-sim:m021 \
#   -f spike/sim/Godot.Dockerfile -t couchmix-godot-sim:m021 spike
ARG BASE=couchmix-sim:m021
FROM ${BASE}
USER root
RUN apt-get update && apt-get install -y --no-install-recommends \
      pulseaudio pulseaudio-utils \
    && rm -rf /var/lib/apt/lists/*
USER couch
