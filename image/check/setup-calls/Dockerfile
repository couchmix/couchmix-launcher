# setup.sh under stubs (image/check/setup-calls.sh): Debian trixie with what
# setup.sh's steps read to choose what to do (systemd's units, as on the
# Pi), and nothing they'd run for real.
FROM --platform=linux/arm64 debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends systemd procps \
    && rm -rf /var/lib/apt/lists/*
