FROM --platform=linux/amd64 debian:trixie-slim
RUN apt-get -o APT::Sandbox::User=root update && apt-get -o APT::Sandbox::User=root install -y --no-install-recommends \
    mmdebstrap uidmap dosfstools mtools e2fsprogs fdisk gdisk xz-utils python3 \
    rsync curl ca-certificates unzip gcc libc6-dev util-linux debian-archive-keyring \
    && rm -rf /var/lib/apt/lists/*
