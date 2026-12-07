step_memory_cgroup() {
  sudo install -d /etc/default/grub.d
  echo 'GRUB_CMDLINE_LINUX_DEFAULT="quiet cgroup_enable=memory console=ttyS0,115200n8 console=tty0"' | sudo tee /etc/default/grub.d/couchmix.cfg >/dev/null
  printf '%s\n' '[zram0]' 'zram-size = min(ram / 2, 4096)' 'swap-priority = 100' \
    | sudo tee /etc/systemd/zram-generator.conf >/dev/null
  if live; then
    sudo update-grub
    sudo systemctl daemon-reload
    sudo systemctl start dev-zram0.swap
  fi
}
step_boot_time() {
  sudo install -Dm644 "$CONSOLE/pi/boot/getty-tty1.conf" /etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf
}
step_watchdog() {
  sudo mkdir -p /etc/systemd/system.conf.d
  printf '[Manager]\nRuntimeWatchdogSec=15s\n' | sudo tee /etc/systemd/system.conf.d/couchmix-watchdog.conf >/dev/null
}
