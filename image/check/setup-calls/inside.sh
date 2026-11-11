#!/bin/bash
# In the setup-calls container, as root: a console as setup.sh finds it,
# then setup.sh run as its user with every privileged or networked command
# a stub (stubs/_stub). Prints the calls. AS is the console:
#   devpi  the dev Pi: its user in sudo, marked by setup.sh, no image
#   image  a console from the image in developer mode: /etc/couchmix-release,
#          its user not in sudo (developer mode's rule gives it sudo)
set -euo pipefail
AS=${1:?devpi or image}
U=couchmix
H=/home/$U
useradd -m -u 1000 -s /bin/bash "$U"
groupadd -f input
groupadd -f sudo
if [ "$AS" = devpi ]; then
  usermod -aG sudo,input "$U"
  mkdir -p /etc/couchmix
  echo "# setup.sh" > /etc/couchmix/devmode-setup-sh
else
  usermod -aG input "$U"
  printf 'IMAGE=couchmix-test\nREVISION=test\n' > /etc/couchmix-release
fi
# The code, as deploy.sh lays it out (its excludes).
for d in console:couchmix-console launcher:couchmix-launcher system:couchmix-system; do
  cp -a "/repo/${d%%:*}" "$H/${d#*:}"
  echo test > "$H/${d#*:}/REVISION"
done
find "$H" -name __pycache__ -prune -exec rm -rf {} +
rm -rf "$H/couchmix-console/results" "$H/couchmix-launcher/results" "$H/couchmix-console/carts/thirdparty"
# What's there already: the shim built from this source, cloud-init off, a
# command line with what setup.sh adds (the dev Pi's).
mkdir -p "$H/couchmix/lib"
touch "$H/couchmix/lib/couchmix-shim.so"
cat "$H/couchmix-console/runner/shim.c" "$H/couchmix-console/runner/shim_pulse.c" "$H/couchmix-console/runner/shim_pulse.h" "$H/couchmix-console/runner/Makefile" | sha256sum | cut -d' ' -f1 \
  > "$H/couchmix/lib/couchmix-shim.stamp"
chown -R "$U:$U" "$H"
mkdir -p /etc/cloud /boot/firmware
touch /etc/cloud/cloud-init.disabled
echo "console=serial0,115200 console=tty1 root=PARTUUID=8b185d7a-02 rootfstype=ext4 fsck.repair=yes rootwait cfg80211.ieee80211_regdom=US cgroup_enable=memory video=HDMI-A-1:1920x1080@60 quiet" \
  > /boot/firmware/cmdline.txt
touch /tmp/calls.log
chmod 666 /tmp/calls.log
rc=0
runuser -u "$U" -- env -i HOME="$H" USER="$U" LOGNAME="$U" PATH=/repo/image/check/setup-calls/stubs:/usr/bin:/bin \
  CALLS=/tmp/calls.log TERM=dumb bash -c "cd $H && bash couchmix-console/pi/setup.sh" > /tmp/setup.out 2>&1 || rc=$?
cat /tmp/calls.log
echo "exit $rc"
if [ "$rc" != 0 ]; then
  tail -20 /tmp/setup.out >&2
fi
