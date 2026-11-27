# The sim image plus the launcher's runtime: Qt Quick from PySide6, all from
# trixie's apt (Qt 6.8.2, the same packages the Pi installs from
# packages.txt). From the repo root:
#
#   docker build -t m5-sim -f launcher/sim/Dockerfile launcher
#
# couchmix-dev builds it with --build-arg BASE=$COUCHMIX_SIM_IMAGE, so the
# console sim it just built is the one this one starts from.

ARG BASE=couchmix-sim
FROM ${BASE}

USER root
COPY packages.txt /tmp/launcher-packages.txt
RUN apt-get update && apt-get install -y --no-install-recommends \
      $(grep -v '^#' /tmp/launcher-packages.txt) wlr-randr \
    && rm -rf /var/lib/apt/lists/*
USER couch
