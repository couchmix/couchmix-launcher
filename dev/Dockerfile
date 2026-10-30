# The dev console (milestone 008): the whole console as the Pi runs it
# (labwc, the supervisor, couchmix-input, couchmix-system, the Qt launcher
# and the runner's jail) in one container, headless, with wayvnc so macOS
# Screen Sharing shows it and the keyboard plays it. See console/start.
# Games run in bwrap's jail, which needs user namespaces and a /proc it
# may mount again: couchmix-dev up runs the container with seccomp,
# systempaths and apparmor unconfined, and /dev/net/tun for transparent
# networking inside each game's namespace (JAIL_OPTS there).
#
# couchmix-dev up builds and runs it (README.md); by hand, it's built on
# the launcher's sim image, which is built on the console's. From the repo
# root:
#
#   docker build -t couchmix-sim -f console/sim/Dockerfile console
#   docker build -t couchmix-dev-base -f launcher/sim/Dockerfile launcher
#   docker build -t couchmix-dev -f dev/Dockerfile \
#     --build-arg COUCHMIX_REVISION="$(git describe --always --dirty --abbrev=12)" .
#
# The context is the repo root; Dockerfile.dockerignore keeps it to the
# console's own files. Run it (the state volume keeps carts, the library,
# saves and logs across runs):
#
#   docker run -d --rm --name couchmix-dev -p 127.0.0.1:5901:5900 \
#     --security-opt seccomp=unconfined --security-opt systempaths=unconfined \
#     --security-opt apparmor=unconfined --device /dev/net/tun \
#     -v couchmix-dev-state:/home/couch/couchmix couchmix-dev
#   open vnc://:any@localhost:5901
#   docker stop couchmix-dev          # quits the game first, so it saves
#
# VNC has no password: -p publishes it on the Mac's loopback only, so only
# the Mac reaches it. Screen Sharing insists on asking for one, and any
# will do; the one in the URL above saves the prompt (console/vnc-proxy
# says why). Arrows, Enter and Escape drive the launcher; a game gets the
# keyboard as it would on a desktop (no pads here), and F1 or Escape is
# Home (console/rc.xml).
#
# A cart into the console: couchmix-dev push x.cmx, which also tells the
# launcher to list it (a docker cp shows when the launcher next lists the
# carts: when it connects and after each game). Other output sizes:
# -e COUCHMIX_DEV_MODE=1280x720.

ARG BASE=couchmix-dev-base
FROM ${BASE}

USER root
# tini as PID 1: it reaps whatever a restarted service leaves behind and
# hands docker stop's SIGTERM to console/start.
# Base images are reused across dev builds. Install the network worker's
# dependencies here too so an existing base gains transparent networking.
COPY console/pi/steps/packages.sh /tmp/couchmix-packages.sh
RUN bash -c '. /tmp/couchmix-packages.sh && apt-get update \
      && apt-get install -y --no-install-recommends wayvnc tini "${PKGS_NETWORK[@]}"' \
    && rm -rf /var/lib/apt/lists/* /tmp/couchmix-packages.sh
USER couch
WORKDIR /home/couch

# The Pi's layout (console/pi/deploy.sh): the code beside ~/couchmix, so
# every service's defaults point where they should.
COPY --chown=couch:couch console/supervisor couchmix-console/supervisor
COPY --chown=couch:couch console/library couchmix-console/library
COPY --chown=couch:couch console/input couchmix-console/input
COPY --chown=couch:couch console/runner couchmix-console/runner
COPY --chown=couch:couch console/bench couchmix-console/bench
# The bench imports the Pi's claim (pi/claim.py) to wait for it.
COPY --chown=couch:couch console/pi/claim.py couchmix-console/pi/claim.py
COPY --chown=couch:couch console/carts/out couchmix-console/carts/out
COPY --chown=couch:couch launcher/couchmix_launcher couchmix-launcher/couchmix_launcher
COPY --chown=couch:couch launcher/qml couchmix-launcher/qml
COPY --chown=couch:couch launcher/fonts couchmix-launcher/fonts
COPY --chown=couch:couch launcher/assets couchmix-launcher/assets
COPY --chown=couch:couch system/couchmix_system couchmix-system/couchmix_system
# The stand-ins for PipeWire and wlopm (it keeps HEADLESS-1's power in a
# file: turning the headless output off would leave VNC nothing to show).
# Not wlr-randr's: the real one reads labwc's output.
COPY --chown=couch:couch system/sim/bin/wpctl system/sim/bin/pw-dump system/sim/bin/pw-play \
  system/sim/bin/wlopm couchmix-system/sim/bin/
COPY --chown=couch:couch system/sim/fake_pipewire.py system/sim/fake_wlopm.py \
  system/sim/fake_wlr_randr.py couchmix-system/sim/
COPY --chown=couch:couch console/pi/labwc/environment .config/labwc/environment
COPY --chown=couch:couch dev/console/rc.xml .config/labwc/rc.xml
COPY --chown=couch:couch dev/console couchmix-dev

# The volume's mount point, made here so a new volume starts out couch's.
# The runner's revision for About: its shim's source hash, as setup.sh
# stamps it (the base image built the shim from the same source).
# The shim built from this checkout, beside runner/ where the jail looks
# first: the base image's (/usr/local/lib/couchmix) may be older.
RUN make -s -C couchmix-console/runner couchmix-shim.so \
    && mkdir -p couchmix/carts couchmix/results \
    && cat couchmix-console/runner/shim.c couchmix-console/runner/shim_pulse.c couchmix-console/runner/shim_pulse.h couchmix-console/runner/Makefile | sha256sum | cut -d' ' -f1 \
       > couchmix-runner.stamp

# Settings > About reads these, as on the Pi (deploy.sh writes them).
ARG COUCHMIX_REVISION=unknown
RUN for d in couchmix-console couchmix-launcher couchmix-system; do echo "$COUCHMIX_REVISION" > $d/REVISION; done

VOLUME /home/couch/couchmix
EXPOSE 5900
ENTRYPOINT ["/usr/bin/tini", "--", "/home/couch/couchmix-dev/start"]
