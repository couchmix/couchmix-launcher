step_memory_cgroup() {
  sudo install -d /etc/default/grub.d
  echo 'GRUB_CMDLINE_LINUX_DEFAULT="quiet cgroup_enable=memory"' | sudo tee /etc/default/grub.d/couchmix.cfg >/dev/null
  if live; then sudo update-grub; fi
}
step_boot_time() {
  sudo install -Dm644 "$CONSOLE/pi/boot/getty-tty1.conf" /etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf
}
step_watchdog() {
  sudo mkdir -p /etc/systemd/system.conf.d
  printf '[Manager]\nRuntimeWatchdogSec=15s\n' | sudo tee /etc/systemd/system.conf.d/couchmix-watchdog.conf >/dev/null
}
