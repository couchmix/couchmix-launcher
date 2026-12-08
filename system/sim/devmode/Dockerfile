# A household console as far as developer mode goes:
# Debian trixie with systemd as PID 1, polkit, D-Bus, avahi, and an SSH
# server that's installed but off, with no host keys (an image makes them
# at first boot), and a console user, couchmix, who can't sudo. run.py
# beside it drives it, from the repo root:
#
#   python3 system/sim/devmode/run.py
FROM debian:trixie-slim
# apt as root, not its _apt sandbox user: under rootless Podman nested in a
# container setgroups is refused and the image build's downloads fail.
RUN echo 'APT::Sandbox::User "root";' > /etc/apt/apt.conf.d/00couchmix-sim-sandbox
RUN apt-get update && apt-get install -y --no-install-recommends \
      systemd systemd-sysv dbus libpam-systemd polkitd udev \
      openssh-server openssh-client sudo avahi-daemon \
      python3 python3-dbus-fast ca-certificates procps iproute2 \
    && systemctl mask getty@tty1.service console-getty.service systemd-firstboot.service \
         systemd-networkd-wait-online.service \
    && systemctl disable ssh.service \
    && rm -f /etc/ssh/ssh_host_* \
    && useradd -m -s /bin/bash -G input couchmix \
    && mkdir -p /boot/firmware \
    && rm -rf /var/lib/apt/lists/*
# A nested rootless container can have fewer than 65,535 mapped groups.
# Keep sshd privilege separation in a dedicated, representable system group.
RUN groupadd --system sshd-sandbox && usermod -g sshd-sandbox sshd
STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
