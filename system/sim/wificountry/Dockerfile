# The Wi-Fi country's root helper in a container: Debian
# trixie with systemd as PID 1, polkit, and trixie's own tzdata and
# wireless-regdb (the countries the helper takes). There's no Wi-Fi here,
# so iw, rfkill and nmcli are stand-ins that log what they're asked
# (fake-iw, fake-rfkill, fake-nmcli), put in place by check.py. From the
# repo root:
#
#   docker build -t couchmix-wifi-country-test system/sim/wificountry
#   docker run -d --name couchmix-wifi-country-test --privileged --cgroupns=private \
#     -v "$PWD/system":/system:ro couchmix-wifi-country-test
#   docker exec couchmix-wifi-country-test python3 /system/sim/wificountry/check.py
#   docker rm -f couchmix-wifi-country-test
#
# check.py installs the helper with system/root/install.sh and runs it by
# hand and as couchmix-system does, through systemctl and polkit as the
# console's user (couch), sandbox and all.

FROM debian:trixie

RUN apt-get update && apt-get install -y --no-install-recommends \
      systemd systemd-sysv dbus polkitd python3 tzdata wireless-regdb \
    && rm -rf /var/lib/apt/lists/* \
    && systemctl mask getty@tty1.service console-getty.service systemd-firstboot.service \
         systemd-networkd.service systemd-resolved.service \
    && useradd -m -u 1000 -s /bin/bash couch \
    && useradd -m -u 1001 -s /bin/bash other
STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
