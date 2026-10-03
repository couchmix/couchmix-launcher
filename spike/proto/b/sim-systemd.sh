#!/bin/sh
# Slice B's systemd user unit in the systemd sim, without --privileged or
# /dev (no pads: couchmix-input runs with none). From spike/, with the
# m4b-sim-systemd image (see the Dockerfile here):
#
#   docker run -d -t --name m4b-sd --cap-add SYS_ADMIN --cgroupns=private \
#     --security-opt seccomp=unconfined --security-opt apparmor=unconfined \
#     --tmpfs /run --tmpfs /run/lock -e container=docker -v "$PWD":/spike \
#     --entrypoint /bin/sh m4b-sim-systemd -c 'mount -o remount,rw /sys/fs/cgroup && exec /sbin/init'
#   docker exec m4b-sd sh /spike/proto/b/sim-systemd.sh
#
# Lays the spike out as pi/setup.sh does, starts headless labwc, the
# supervisor, couchmix-input and couchmix-launcher-b.service as "couch",
# then runs sim_drive.py systemd. Output: results/sim/proto-b-systemd/.
set -eu
U=couch
H=/home/$U
UID_=$(id -u $U)
OUT=/spike/results/sim/proto-b-systemd

install -d -o $U -g $U $H/couchmix $H/couchmix/bin $H/couchmix/results $H/.config/systemd/user \
  $H/.config/couchmix $H/.config/labwc
ln -sfn /spike $H/couchmix-spike
ln -sfn /usr/local/bin/wasmcart-run $H/couchmix/bin/wasmcart-run
ln -sfn /spike/carts/out $H/couchmix/carts
cp /spike/pi/systemd/* /spike/proto/b/couchmix-launcher-b.service $H/.config/systemd/user/
rm -rf $H/.config/systemd/user/couchmix-launcher.service.d
cp /spike/pi/labwc/rc.xml $H/.config/labwc/
rm -rf $H/couchmix/results/*
cat > $H/.config/systemd/user/sim-labwc.service <<'EOF'
[Service]
Environment=WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1 LIBGL_ALWAYS_SOFTWARE=1
ExecStart=/usr/bin/labwc
EOF
chown -R $U:$U $H/.config $H/couchmix/results

for _ in $(seq 1 50); do [ -S /run/user/$UID_/bus ] && break; sleep 0.2; done
as_user() { runuser -u $U -- env XDG_RUNTIME_DIR=/run/user/$UID_ DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$UID_/bus "$@"; }

as_user systemctl --user daemon-reload
as_user systemctl --user start sim-labwc.service
for _ in $(seq 1 50); do [ -S /run/user/$UID_/wayland-0 ] && break; sleep 0.1; done
as_user env WAYLAND_DISPLAY=wayland-0 wlr-randr --output HEADLESS-1 --custom-mode 1920x1080
as_user systemctl --user set-environment WAYLAND_DISPLAY=wayland-0 DISPLAY=:0 \
  SDL_AUDIODRIVER=dummy SDL_JOYSTICK_DISABLE_UDEV=1 LIBGL_ALWAYS_SOFTWARE=1
as_user systemctl --user start couchmix-supervisor.service couchmix-input.service
as_user systemctl --user start couchmix-launcher-b.service

status=0
rm -rf "$OUT" && mkdir -p "$OUT" && chown $U:$U "$OUT"
as_user env WAYLAND_DISPLAY=wayland-0 python3 /spike/proto/b/sim_drive.py systemd \
  --socket /run/user/$UID_/couchmix.sock --results $H/couchmix/results --out "$OUT" || status=$?
cp -r $H/couchmix/results/. "$OUT"/
exit $status
