#!/bin/bash
# In the setup-calls container, as root: a console as setup.sh finds it,
# then setup.sh run as its user with every privileged or networked command
# a stub (stubs/_stub). Prints the calls. AS is the console:
#   devpi   the dev Pi: its user in sudo, marked by setup.sh, no image
#   image   a console from the image in developer mode: /etc/couchmix-release,
#           its user not in sudo (developer mode's rule gives it sudo)
#   rock5c  a Radxa ROCK 5C dev console: Armbian /boot/armbianEnv.txt, its
#           user in sudo only (setup.sh adds device groups + ROCK 5C packages)
set -euo pipefail
AS=${1:?devpi, image or rock5c}
U=couchmix
H=/home/$U
useradd -m -u 1000 -s /bin/bash "$U"
for g in input video render audio netdev sudo; do
  groupadd -f "$g"
done
case $AS in
  devpi)
    usermod -aG sudo,input,video,render,audio,netdev "$U"
    mkdir -p /etc/couchmix
    echo "# setup.sh" > /etc/couchmix/devmode-setup-sh
    printf 'raspberrypi,5-model-b\0brcm,bcm2712\0' > /tmp/dt-compatible
    ;;
  image)
    usermod -aG input,video,render,audio,netdev "$U"
    printf 'IMAGE=couchmix-test\nBOARD=pi5\nREVISION=test\n' > /etc/couchmix-release
    printf 'raspberrypi,5-model-b\0brcm,bcm2712\0' > /tmp/dt-compatible
    ;;
  rock5c)
    usermod -aG sudo "$U"
    mkdir -p /etc/couchmix
    echo "# setup.sh" > /etc/couchmix/devmode-setup-sh
    printf 'radxa,rock-5c\0rockchip,rk3588s\0' > /tmp/dt-compatible
    ;;
  *)
    echo "unknown console: $AS" >&2
    exit 2
    ;;
esac
# No trixie-backports in the container's apt sources regardless of base tag.
rm -rf /etc/apt/sources.list /etc/apt/sources.list.d/*
# The code, as deploy.sh lays it out (its excludes).
for d in console:couchmix-console launcher:couchmix-launcher system:couchmix-system; do
  cp -a "/repo/${d%%:*}" "$H/${d#*:}"
  echo test > "$H/${d#*:}/REVISION"
done
find "$H" -name __pycache__ -prune -exec rm -rf {} +
rm -rf "$H/couchmix-console/results" "$H/couchmix-launcher/results" "$H/couchmix-console/carts/thirdparty"
# What's there already: the shim and built-in runtimes built from this source,
# cloud-init off, and the board's boot configuration with what setup.sh adds.
mkdir -p "$H/couchmix/lib" /usr/lib/couchmix/runtimes/bin /usr/lib/couchmix/runtimes/lib
touch "$H/couchmix/lib/couchmix-shim.so"
cat "$H/couchmix-console/runner/shim.c" "$H/couchmix-console/runner/shim_pulse.c" "$H/couchmix-console/runner/shim_pulse.h" "$H/couchmix-console/runner/Makefile" | sha256sum | cut -d' ' -f1 \
  > "$H/couchmix/lib/couchmix-shim.stamp"
. "$H/couchmix-console/pi/steps/runner.sh"
src="$H/couchmix-console/runner/runtimes"
runner_adapters_stamp "$src" > "$H/couchmix/lib/couchmix-runtimes.stamp"
while IFS= read -r adapter; do
  install -m 755 /dev/null "/usr/lib/couchmix/runtimes/$adapter"
done < "$src/adapters.list"
touch /usr/lib/couchmix/runtimes/bin/tic80 /usr/lib/couchmix/runtimes/bin/moonlight-qt
chmod 755 /usr/lib/couchmix/runtimes/bin/tic80 /usr/lib/couchmix/runtimes/bin/moonlight-qt
echo "v1.4.1:b3dbd597eecfe6742f64001c2fe5ba6c1afe55d9:sdl2-sys-16k-v1" > "$H/couchmix/lib/couchmix-tic80.stamp"
if [ "$AS" = rock5c ]; then
  touch /usr/lib/couchmix/runtimes/lib/librockchip_mpp.so \
    /usr/lib/couchmix/runtimes/lib/librga.so \
    /usr/lib/couchmix/runtimes/lib/libavcodec.so \
    /usr/lib/couchmix/runtimes/lib/libavutil.so \
    /usr/lib/couchmix/runtimes/lib/libswscale.so
  mpp_stamp="jellyfin-mpp:848b885f95587994a53216e435f650041a894e31:rkmpp-16k-v2"
  rga_stamp="jellyfin-rga:1d330cc28551943bed3380261a5a9c6fbd58ff53:librga-16k-v1"
  ff_stamp="7.1:0dc90ed512267173074e96ba0a129c3219fd355f:${mpp_stamp}:${rga_stamp}:rkmpp-dec-v2"
  echo "$mpp_stamp" > "$H/couchmix/lib/couchmix-mpp.stamp"
  echo "$rga_stamp" > "$H/couchmix/lib/couchmix-librga.stamp"
  echo "$ff_stamp" > "$H/couchmix/lib/couchmix-ffmpeg-rockchip.stamp"
  echo "v6.1.0:f786e94c7b2f943e24e65d7d74deb539b827fc84:qt6-wayland-16k-rock5c:${ff_stamp}:v2" > "$H/couchmix/lib/couchmix-moonlight-qt.stamp"
else
  echo "v6.1.0:f786e94c7b2f943e24e65d7d74deb539b827fc84:qt6-wayland-16k-pi5:none:v2" > "$H/couchmix/lib/couchmix-moonlight-qt.stamp"
fi
chown -R "$U:$U" "$H"
mkdir -p /etc/cloud
touch /etc/cloud/cloud-init.disabled
if [ "$AS" = rock5c ]; then
  mkdir -p /boot
  cat > /boot/armbianEnv.txt <<'EOF'
verbosity=1
bootlogo=false
console=serial
overlay_prefix=rockchip-rk3588
overlays=panthor-gpu
rootdev=UUID=00000000-0000-0000-0000-000000000001
rootfstype=ext4
extraargs=cgroup_enable=memory video=HDMI-A-1:1920x1080@60 cma=256M quiet
EOF
else
  mkdir -p /boot/firmware
  echo "console=serial0,115200 console=tty1 root=PARTUUID=8b185d7a-02 rootfstype=ext4 fsck.repair=yes rootwait cfg80211.ieee80211_regdom=US cgroup_enable=memory video=HDMI-A-1:1920x1080@60 quiet" \
    > /boot/firmware/cmdline.txt
fi
touch /tmp/calls.log
chmod 666 /tmp/calls.log
rc=0
runuser -u "$U" -- env -i HOME="$H" USER="$U" LOGNAME="$U" \
  CM_DT_COMPATIBLE=/tmp/dt-compatible CM_SYS_NET=/nonexistent \
  PATH=/repo/image/check/setup-calls/stubs:/usr/bin:/bin \
  CALLS=/tmp/calls.log TERM=dumb bash -c "cd $H && bash couchmix-console/pi/setup.sh" > /tmp/setup.out 2>&1 || rc=$?
cat /tmp/calls.log
echo "exit $rc"
if [ "$rc" != 0 ]; then
  tail -20 /tmp/setup.out >&2
fi
