# edid-decode and its corpus of real displays' EDIDs (v4l-utils'
# utils/edid-decode/data: TVs from Samsung, LG, Sony, Sharp, VIZIO and
# others, and PC monitors), to check couchmix-system's EDID reading
# (couchmix_system/edid.py) against a thorough parser. From the repo root:
#
#   docker build -t couchmix-edid-test system/sim/edid
#   docker run --rm -v "$PWD/system":/system:ro couchmix-edid-test python3 /system/sim/edid/check.py
FROM debian:trixie
RUN apt-get update && apt-get install -y --no-install-recommends edid-decode git ca-certificates python3 \
    && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 https://git.linuxtv.org/v4l-utils.git /v4l-utils
