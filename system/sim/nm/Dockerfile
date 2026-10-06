# couchmix-system's Wi-Fi tests against the real nmcli (milestone 018):
# Debian trixie's NetworkManager (for nmcli, 1.52, the Pi's) and
# python-dbusmock's NetworkManager template on a private system bus. No
# NetworkManager daemon runs: the mock is the one on the bus. From the repo
# root:
#
#   docker build -t m18-nm-test system/sim/nm
#   docker run --rm -v "$PWD/system":/system:ro -w /system m18-nm-test \
#     python3 -m unittest tests.test_network
#
# As root: nmcli brings a connection up only once its secret agent has
# registered, and libnm registers it only with a NetworkManager whose bus
# name root owns ("Not validated as NetworkManager service" otherwise).

FROM debian:trixie

RUN apt-get update && apt-get install -y --no-install-recommends \
      python3 python3-dbusmock dbus-daemon network-manager \
    && rm -rf /var/lib/apt/lists/*
