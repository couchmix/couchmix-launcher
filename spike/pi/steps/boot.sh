# The kernel command line, the boot's ordering and the watchdog (see lib.sh).

step_memory_cgroup() {
  say "memory cgroup"
  # The image's chroot sees the build machine's cgroups, not the Pi's.
  if live && grep -qw memory /sys/fs/cgroup/cgroup.controllers; then
    echo "memory controller enabled"
  else
    if ! grep -q cgroup_enable=memory "$CMDLINE"; then
      sudo sed -i '1 s/$/ cgroup_enable=memory/' "$CMDLINE"
      echo "added cgroup_enable=memory to $CMDLINE"
    fi
    need_reboot=1
  fi
}

step_console_mode() {
  say "console mode"
  # 1080p60 for the boot console and the bare-KMS baseline. Under labwc,
  # couchmix-system picks the mode for whatever TV is connected. The kernel
  # adds this mode even to a TV that doesn't list it; couchmix-system reads
  # the EDID and leaves such a made-up mode out (system/couchmix_system/edid.py).
  if ! grep -q 'video=HDMI-A-1:' "$CMDLINE"; then
    sudo sed -i '1 s/$/ video=HDMI-A-1:1920x1080@60/' "$CMDLINE"
    echo "added video=HDMI-A-1:1920x1080@60 to $CMDLINE"
    need_reboot=1
  fi
}

step_boot_time() {
  say "boot time"
  # Milestone 011: the launcher on screen within 12 s of the kernel starting.
  # spike/bench/boot_time.py profile shows where a boot's time goes. Undo:
  #   sudo rm /etc/cloud/cloud-init.disabled \
  #     /etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf \
  #     /etc/systemd/system/systemd-user-sessions.service
  # and take quiet out of cmdline.txt.
  #
  # cloud-init did the Imager's first-boot setup (user, ssh, Wi-Fi) and has
  # nothing left to do, but ran on every boot: about 1 s in the chain to
  # sysinit.target, and its config stages pulled in network-online.target and
  # with it NetworkManager-wait-online (6 s). This file is its off switch.
  if [ -d /etc/cloud ] && [ ! -e /etc/cloud/cloud-init.disabled ]; then
    sudo touch /etc/cloud/cloud-init.disabled
    echo "cloud-init off from the next boot"
    need_reboot=1
  fi
  # getty@tty1 is Type=idle: agetty, and so the autologin, waits until the
  # boot's queued jobs are done or 5 s pass. With network-online.target in
  # the boot that was always the full 5 s. The autologin has nothing to keep
  # tidy on the console. The drop-in also lets getty retry labwc for longer:
  # it can now start before the display's DRM device is there (see the file).
  local dropin=/etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf
  if ! cmp -s "$SPIKE/pi/boot/getty-tty1.conf" "$dropin"; then
    sudo install -D -m 644 "$SPIKE/pi/boot/getty-tty1.conf" "$dropin"
    echo "getty@tty1: Type=simple, and labwc retried for 40 s"
    need_reboot=1
  fi
  # Every login session, the autologin's too, and the user manager wait for
  # systemd-user-sessions.service, and it waits for network.target, which
  # comes once NetworkManager has started: 3 s here, most of it its netplan
  # sync (four rounds of netplan generate and daemon-reload). Nothing in the
  # console's session needs the network to start, and ssh doesn't wait on
  # this unit. A drop-in can't remove an ordering, so this is the packaged
  # unit with network.target taken out of After=, made again on every run.
  # It hides the packaged one, so a systemd upgrade that changes the unit
  # isn't followed until setup.sh runs again; one setup.sh doesn't expect
  # goes back to the packaged unit. (Were this unit to fail, /run/nologin
  # would stay and refuse every login but root's, ssh's too.)
  local vendor=/usr/lib/systemd/system/systemd-user-sessions.service
  local ours=/etc/systemd/system/systemd-user-sessions.service
  local made="# Made by couchmix-spike/pi/setup.sh"
  local tmp
  tmp=$(mktemp)
  if [ -f "$vendor" ]; then
    { echo "$made from $vendor: the same, without After=network.target."
      sed -E '/^After=/ s/ ?\bnetwork\.target\b//' "$vendor"; } > "$tmp"
  fi
  # Only the After= line may differ, and it must still start the same way.
  if [ -s "$tmp" ] && diff <(grep -v '^After=' "$vendor") <(grep -v -e '^After=' -e "^$made" "$tmp") > /dev/null \
      && grep -q '^ExecStart=/' "$tmp" && [ -x "$(sed -n 's/^ExecStart=\([^ ]*\).*/\1/p' "$tmp" | head -n 1)" ] \
      && ! grep '^After=' "$tmp" | grep -qw 'network\.target'; then
    if ! cmp -s "$tmp" "$ours"; then
      sudo install -m 644 "$tmp" "$ours"
      echo "systemd-user-sessions: no longer after network.target"
      need_reboot=1
    fi
  elif head -n 1 "$ours" 2>/dev/null | grep -q "^$made"; then
    sudo rm -f "$ours"
    echo "WARNING: $vendor isn't what setup.sh expects: the packaged unit is back"
    need_reboot=1
  else
    echo "WARNING: $vendor isn't what setup.sh expects: left alone"
  fi
  rm -f "$tmp"
  # No kernel or systemd boot messages on the TV: they scrolled past on the
  # console (and its serial port) until labwc took over.
  if ! grep -qw quiet "$CMDLINE"; then
    sudo sed -i '1 s/$/ quiet/' "$CMDLINE"
    echo "added quiet to $CMDLINE"
    need_reboot=1
  fi
  if live; then
    sudo systemctl daemon-reload
  fi
}

step_watchdog() {
  say "hardware watchdog (reboots if the whole system locks up, e.g. a GPU hang)"
  sudo mkdir -p /etc/systemd/system.conf.d
  printf '[Manager]\nRuntimeWatchdogSec=15s\n' | sudo tee /etc/systemd/system.conf.d/couchmix-watchdog.conf > /dev/null
}
