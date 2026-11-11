# The image builder's tools (image/build.sh builds and runs it, privileged,
# for its loop devices). arm64, as the Pi and ROCK 5C are: an Apple silicon
# Mac runs the image's own programs in a chroot natively.
FROM --platform=linux/arm64 debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
      xz-utils fdisk gdisk cloud-guest-utils e2fsprogs dosfstools util-linux mount zerofree \
      python3 \
    && rm -rf /var/lib/apt/lists/*
