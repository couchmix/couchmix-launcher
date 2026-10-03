# The sim image plus Qt Quick from PySide6, all from trixie's apt (Qt 6.8.2,
# the Qt the Pi gets from the same packages). Pillow is only for
# make_assets.py. From spike/:
#
#   docker build -t m4b-sim proto/b
#   docker build -t m4b-sim-systemd --build-arg BASE=couchmix-sim-systemd \
#     --build-arg RUN_AS=root proto/b          (for sim-systemd.sh)

ARG BASE=couchmix-sim
FROM ${BASE}
ARG RUN_AS=couch

USER root
RUN apt-get update && apt-get install -y --no-install-recommends \
      python3-pyside6.qtcore python3-pyside6.qtgui python3-pyside6.qtnetwork \
      python3-pyside6.qtqml python3-pyside6.qtquick \
      qml6-module-qtqml qml6-module-qtqml-models qml6-module-qtqml-workerscript \
      qml6-module-qtquick qml6-module-qtquick-window \
      qt6-wayland \
      wlr-randr python3-pil \
    && rm -rf /var/lib/apt/lists/*
USER ${RUN_AS}
