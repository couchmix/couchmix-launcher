# The console's session: labwc on the autologin tty, the user units and the
# launcher (see lib.sh).

step_labwc_session() {
  say "labwc session"
  mkdir -p "$CM_HOME/.config/labwc"
  cp "$CONSOLE"/pi/labwc/{rc.xml,autostart,environment} "$CM_HOME/.config/labwc/"
  # A running labwc reads rc.xml again on SIGHUP (its window rules among it).
  # labwc --reconfigure does the same, but needs LABWC_PID, which an ssh
  # session doesn't have.
  if live && pkill -HUP -x -u "$(id -u)" labwc; then
    echo "labwc reloaded its config"
  fi
  # Console autologin on tty1, which then execs labwc (replaces Pi-only
  # raspi-config do_boot_behaviour B2 so Pi 5 and ROCK 5C share the exact setup).
  # Armbian ships /etc/systemd/system/getty@.service.d/override.conf with
  # --autologin root for its first-login wizard, which sorts after autologin.conf
  # and would override tty1 autologin to root.
  local armbian_override=/etc/systemd/system/getty@.service.d/override.conf
  if [ -f "$armbian_override" ] && grep -q -- '--autologin root' "$armbian_override" 2>/dev/null; then
    sudo rm -f "$armbian_override"
    sudo rmdir /etc/systemd/system/getty@.service.d 2>/dev/null || true
    if live; then
      sudo systemctl daemon-reload
    fi
  fi
  local autologin=/etc/systemd/system/getty@tty1.service.d/autologin.conf
  local tmp
  tmp=$(mktemp)
  cat > "$tmp" <<EOF
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin $CM_USER --noclear %I \$TERM
EOF
  if ! sudo cmp -s "$tmp" "$autologin"; then
    sudo install -D -m 644 "$tmp" "$autologin"
    if live; then
      sudo systemctl daemon-reload
    fi
  fi
  rm -f "$tmp"
  sudo systemctl set-default multi-user.target
  sudo systemctl enable getty@tty1.service
  if ! grep -q couchmix-labwc "$CM_HOME/.bash_profile" 2>/dev/null; then
    cat >> "$CM_HOME/.bash_profile" <<'EOF'

# couchmix-labwc: start the console session on the autologin tty.
if [ -z "${WAYLAND_DISPLAY:-}" ] && [ "$(tty)" = /dev/tty1 ]; then
  exec labwc > "$HOME/couchmix/results/labwc.log" 2>&1
fi
EOF
  fi
}

step_user_units() {
  say "systemd user units"
  local units="$CM_HOME/.config/systemd/user"
  mkdir -p "$units" "$CM_HOME/.config/couchmix"
  cp "$CONSOLE"/pi/systemd/* "$units/"
  # Replaced by the couchmix-reboot@ template in milestone 007.
  rm -f "$units/couchmix-reboot.service"
  # couchmix-system (the repo's system/, which pi/deploy.sh copies to
  # ~/couchmix-system): the display mode, HDMI sound, restart and shutdown.
  local system="$CM_HOME/couchmix-system"
  if [ -f "$system/systemd/couchmix-system.service" ]; then
    cp "$system/systemd/couchmix-system.service" "$units/"
  elif live; then
    echo "WARNING: no $system: nothing will set the display mode or the volume"
  else
    echo "no $system in the image" >&2
    return 1
  fi
  # On a development console the reboot fallback only logs until this file
  # is removed. A household console's reboots: couchmix-reboot@ stays up
  # within 5 minutes of boot, so a service broken at boot can't loop. On a
  # console from the image it's developer mode's (its extras make it, and
  # off takes it away).
  if live && ! image_console; then
    touch "$CM_HOME/.config/couchmix/reboot-dry-run"
  fi
  if ! live; then
    # Linger, and the rest of what needs the device: the image's first-boot
    # unit (image/firstboot).
    return
  fi
  # Keep the user manager up when the console session stops (the KMS baseline
  # does that), so runs started with systemd-run --user survive it.
  sudo loginctl enable-linger "$CM_USER"
  systemctl --user daemon-reload
  local uid ctl
  uid=$(id -u)
  ctl=/sys/fs/cgroup/user.slice/user-$uid.slice/user@$uid.service/cgroup.controllers
  if [ -e "$ctl" ]; then
    echo "user manager controllers: $(cat "$ctl")"
    grep -qw memory "$ctl" || echo "WARNING: memory controller not delegated to the user manager"
  fi
}

step_launcher() {
  say "launcher (Qt Quick)"
  # The launcher is the repo's launcher/, which deploy.sh copies to
  # ~/couchmix-launcher. Its install-pi.sh installs PySide6 and its unit.
  local install="$CM_HOME/couchmix-launcher/install-pi.sh"
  if ! live; then
    HOME="$CM_HOME" bash "$install" --image
  elif [ -f "$install" ]; then
    bash "$install"
  else
    echo "WARNING: no ~/couchmix-launcher: nothing will start the launcher"
  fi
}
