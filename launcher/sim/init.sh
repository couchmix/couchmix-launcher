#!/bin/sh
# Boots systemd in the m5-sim-systemd container without --privileged or
# /dev (no pads: the restart checks don't need them). From the repo root:
#
#   docker run -d -t --name m5-sd --cap-add SYS_ADMIN --cgroupns=private \
#     --security-opt seccomp=unconfined --security-opt apparmor=unconfined \
#     --tmpfs /run --tmpfs /run/lock -e container=docker \
#     -v "$PWD/console":/console -v "$PWD/launcher":/launcher \
#     --entrypoint sh m5-sim-systemd /launcher/sim/init.sh
#   docker exec -e COUCHMIX_LAUNCHER=/launcher m5-sd sh /console/sim/systemd-run-checks.sh checks --pad none
#
# Docker mounts the cgroup tree read-only without --privileged; systemd
# needs to write it.
mount -o remount,rw /sys/fs/cgroup
exec /sbin/init
