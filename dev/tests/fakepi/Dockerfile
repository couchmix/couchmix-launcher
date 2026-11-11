# A stand-in for a hardware console, for couchmix-dev --target console's tests
# (test_tool.FakePi): the dev console (dev/Dockerfile) with sshd, reached
# as couch with a key the test makes. The Pi's layout is the dev console's
# already (~/couchmix, ~/couchmix-console); what this adds is the way in.
#
#   docker build -t couchmix-dev-fakepi --build-arg BASE=couchmix-dev dev/tests/fakepi
#   docker run -d -p 127.0.0.1:2222:22 -e FAKEPI_KEY="$(cat key.pub)" \
#     --security-opt seccomp=unconfined --security-opt systempaths=unconfined couchmix-dev-fakepi
#
# An ssh login here has no XDG_RUNTIME_DIR (no pam_systemd), so couchmix-
# dev looks in /run/user/<uid>, as it would on the Pi: that's a link to
# the console's /tmp/xdg.

ARG BASE=couchmix-dev
FROM ${BASE}

USER root
RUN apt-get update && apt-get install -y --no-install-recommends openssh-server \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /run/sshd /run/user && ln -s /tmp/xdg /run/user/$(id -u couch)
COPY entry /usr/local/bin/fakepi-entry
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/fakepi-entry"]
