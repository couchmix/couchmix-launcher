# Built for the target architecture so the chroot and its native helpers use
# Debian's target libraries even when the host uses binfmt emulation.
FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
      mmdebstrap ca-certificates debian-archive-keyring zstd rsync tar \
      make gcc libc6-dev libpipewire-0.3-dev initramfs-tools-core cpio \
      xz-utils fdisk gdisk e2fsprogs dosfstools util-linux mount zerofree mtools u-boot-tools device-tree-compiler \
      python3 \
    && rm -rf /var/lib/apt/lists/*
