# The sim image plus the launcher's runtime: Qt Quick from PySide6, all from
# trixie's apt (Qt 6.8.2, the same packages the Pi installs from
# packages.txt). wl-clipboard is for the paste screenshots only. From the
# repo root:
#
#   docker build -t m5-sim -f launcher/sim/Dockerfile launcher
#   docker build -t m5-sim-systemd --build-arg BASE=couchmix-sim-systemd \
#     --build-arg RUN_AS=root -f launcher/sim/Dockerfile launcher
#
# Both bases come from console/sim/ (couchmix-sim, couchmix-sim-systemd).

ARG BASE=couchmix-sim
FROM ${BASE}
ARG RUN_AS=couch

USER root
COPY packages.txt /tmp/launcher-packages.txt
RUN apt-get update && apt-get install -y --no-install-recommends \
      $(grep -v '^#' /tmp/launcher-packages.txt) wlr-randr wl-clipboard \
    && rm -rf /var/lib/apt/lists/*
USER ${RUN_AS}
