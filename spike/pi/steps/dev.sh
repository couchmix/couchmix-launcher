# What only a development console gets from setup.sh: the test carts, the
# bench's extras, and restarting the services on new code (see lib.sh). Not
# in the image; developer mode adds the bench's extras there
# (system/couchmix_system/devhelper.py, EXTRA_PACKAGES and RULES).

step_carts() {
  say "carts"
  # The bench's and the sweep's dev carts. Carts from before milestone 021
  # (.wasc) can't run any more.
  rm -f "$CM"/carts/*.wasc
  cp "$SPIKE"/carts/out/*.cmx "$CM/carts/"
  ls -l "$CM/carts"
}

step_bench_extras() {
  say "uinput, uhid and hid-tools for the bench's virtual and fake Bluetooth pads"
  # The bench's virtual gamepad is a uinput device, and fake_pads.py makes
  # DualShock 4 and DualSense pads out of uhid, which the real
  # hid-playstation driver binds to. Both nodes are root-only by default,
  # and nothing but the bench and the tests needs them: a console from the
  # image gets these rules only in developer mode (its extras), as any
  # process in the input group could make a keyboard with uinput.
  # (evtest and iperf3 are in PKGS_BENCH.) On a console from the image
  # they're developer mode's extras already, and left to it, so turning it
  # off takes them away.
  if image_console; then
    echo "a console from the image: developer mode's extras have these ($(/usr/local/libexec/couchmix-devmode status \
      2>/dev/null | sed -n 's/.*"state": "\([a-z]*\)".*/\1/p' | head -n 1 || true))"
    return
  fi
  echo 'KERNEL=="uinput", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"' \
    | sudo tee /etc/udev/rules.d/60-couchmix-uinput.rules > /dev/null
  echo 'KERNEL=="uhid", GROUP="input", MODE="0660"' \
    | sudo tee /etc/udev/rules.d/60-couchmix-uhid.rules > /dev/null
  udev_reload
  if live; then
    sudo udevadm trigger /dev/uinput 2>/dev/null || true
    sudo udevadm trigger /dev/uhid 2>/dev/null || true
  fi
  # hid-tools is only on PyPI. The venv sees the system packages (evdev).
  if [ ! -x "$CM/venv/bin/python" ]; then
    python3 -m venv --system-site-packages "$CM/venv"
  fi
  "$CM/venv/bin/pip" install -q hid-tools==0.12 pyudev
}

step_restart_services() {
  say "services on the new code"
  # The launcher's install restarts it. The others run the code they started
  # with until they're restarted, so a deploy changed nothing in them until
  # the next boot: on 2026-10-07 the supervisor still had the day before's
  # 256 MiB cart cap after a deploy that raised it. A game that's running is
  # ended. try-restart leaves a stopped service stopped.
  systemctl --user try-restart couchmix-system.service couchmix-bt.service couchmix-input.service \
    couchmix-supervisor.service
  local u
  for u in couchmix-system couchmix-bt couchmix-input couchmix-supervisor; do
    echo "$u: $(systemctl --user is-active "$u.service")"
  done
}
