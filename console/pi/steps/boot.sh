# The kernel command line, DT overlays, the boot's ordering and the watchdog
# (see lib.sh). Supports Raspberry Pi OS's single-line /boot/firmware/cmdline.txt,
# Armbian's /boot/armbianEnv.txt (unquoted key=value lines with space-separated
# extraargs=, overlays=, and user_overlays=), and /boot/extlinux/extlinux.conf (append lines).

# Ensure kernel argument $1 is present (matched by exact word when $2 is
# omitted, or by prefix $2 such as "video=HDMI-A-1:"). Sets need_reboot=1 when
# a boot file changes.
boot_ensure_karg() {
  local token=$1 prefix=${2:-} tmp
  local cmdline=${CMDLINE:-/boot/firmware/cmdline.txt}
  local armbian=${ARMBIAN_ENV:-/boot/armbianEnv.txt}
  local extlinux=${EXTLINUX_CONF:-/boot/extlinux/extlinux.conf}
  if [ -f "$cmdline" ]; then
    local line
    line=$(head -n 1 "$cmdline")
    if [ -n "$prefix" ]; then
      printf '%s\n' "$line" | tr ' ' '\n' | grep -q "^$prefix" && return 0
    else
      printf '%s\n' "$line" | tr ' ' '\n' | grep -qxF "$token" && return 0
    fi
    tmp=$(mktemp)
    awk -v tok="$token" '
      NR == 1 { sub(/[[:space:]]+$/, ""); print $0 (length($0) ? " " : "") tok; next }
      { print }
    ' "$cmdline" > "$tmp"
    sudo install -m 644 "$tmp" "$cmdline"
    rm -f "$tmp"
    echo "added $token to $cmdline"
    need_reboot=1
  elif [ -f "$armbian" ]; then
    local extra
    extra=$(awk -F= '$1 == "extraargs" { print substr($0, 11) }' "$armbian")
    if [ -n "$prefix" ]; then
      printf '%s\n' "$extra" | tr ' ' '\n' | grep -q "^$prefix" && return 0
    else
      printf '%s\n' "$extra" | tr ' ' '\n' | grep -qxF "$token" && return 0
    fi
    tmp=$(mktemp)
    awk -v tok="$token" '
      /^extraargs=/ {
        val = substr($0, 11)
        sub(/^[[:space:]]+/, "", val)
        sub(/[[:space:]]+$/, "", val)
        print "extraargs=" (length(val) ? val " " tok : tok)
        found = 1
        next
      }
      { print }
      END { if (!found) print "extraargs=" tok }
    ' "$armbian" > "$tmp"
    sudo install -m 644 "$tmp" "$armbian"
    rm -f "$tmp"
    echo "added $token to extraargs in $armbian"
    need_reboot=1
  elif [ -f "$extlinux" ]; then
    local missing
    missing=$(awk -v tok="$token" -v pfx="$prefix" '
      /^[[:space:]]*(append|APPEND)[[:space:]]/ {
        seen = 1
        n = split($0, w, /[[:space:]]+/)
        ok = 0
        for (i = 2; i <= n; i++) {
          if ((pfx != "" && index(w[i], pfx) == 1) || (pfx == "" && w[i] == tok)) ok = 1
        }
        if (!ok) bad = 1
      }
      END { if (!seen || bad) print "yes" }
    ' "$extlinux")
    [ -z "$missing" ] && return 0
    tmp=$(mktemp)
    awk -v tok="$token" -v pfx="$prefix" '
      /^[[:space:]]*(append|APPEND)[[:space:]]/ {
        n = split($0, w, /[[:space:]]+/)
        ok = 0
        for (i = 2; i <= n; i++) {
          if ((pfx != "" && index(w[i], pfx) == 1) || (pfx == "" && w[i] == tok)) ok = 1
        }
        if (!ok) { sub(/[[:space:]]+$/, ""); print $0 " " tok; next }
      }
      { print }
    ' "$extlinux" > "$tmp"
    if ! cmp -s "$tmp" "$extlinux"; then
      sudo install -m 644 "$tmp" "$extlinux"
      echo "added $token to $extlinux"
      need_reboot=1
    fi
    rm -f "$tmp"
  fi
}

# Ensure key=$2 in /boot/armbianEnv.txt when $ARMBIAN_ENV is present.
armbian_set_kv() {
  local key=$1 val=$2 tmp
  local armbian=${ARMBIAN_ENV:-/boot/armbianEnv.txt}
  [ -f "$armbian" ] || return 0
  tmp=$(mktemp)
  awk -v k="$key" -v v="$val" '
    index($0, k "=") == 1 { print k "=" v; found = 1; next }
    { print }
    END { if (!found) print k "=" v }
  ' "$armbian" > "$tmp"
  if ! cmp -s "$tmp" "$armbian"; then
    sudo install -m 644 "$tmp" "$armbian"
    echo "set $key=$val in $armbian"
    need_reboot=1
  fi
  rm -f "$tmp"
}

# Ensure DT overlay $1 is enabled in /boot/armbianEnv.txt without clobbering
# existing overlays, and ensure overlay_prefix matches rockchip-rk3588 when
# needed for panthor-gpu.
armbian_ensure_overlay() {
  local ov=$1 tmp
  local armbian=${ARMBIAN_ENV:-/boot/armbianEnv.txt}
  [ -f "$armbian" ] || return 0
  local cur_prefix boot_dir
  cur_prefix=$(awk -F= '$1 == "overlay_prefix" { print substr($0, 16) }' "$armbian" | head -n 1)
  boot_dir=$(dirname "$armbian")
  if [ -z "$cur_prefix" ]; then
    armbian_set_kv overlay_prefix rockchip-rk3588
  elif [ "$ov" = "panthor-gpu" ] && [ "$cur_prefix" != "rockchip-rk3588" ] \
      && [ -f "$boot_dir/dtb/rockchip/overlay/rockchip-rk3588-panthor-gpu.dtbo" ] \
      && [ ! -f "$boot_dir/dtb/rockchip/overlay/${cur_prefix}-panthor-gpu.dtbo" ]; then
    armbian_set_kv overlay_prefix rockchip-rk3588
  fi
  local cur_ov
  cur_ov=$(awk -F= '$1 == "overlays" { print substr($0, 10) }' "$armbian")
  if printf '%s\n' "$cur_ov" | tr ' ' '\n' | grep -qxF "$ov"; then
    return 0
  fi
  tmp=$(mktemp)
  awk -v ov="$ov" '
    /^overlays=/ {
      val = substr($0, 10)
      sub(/^[[:space:]]+/, "", val)
      sub(/[[:space:]]+$/, "", val)
      print "overlays=" (length(val) ? val " " ov : ov)
      found = 1
      next
    }
    { print }
    END { if (!found) print "overlays=" ov }
  ' "$armbian" > "$tmp"
  sudo install -m 644 "$tmp" "$armbian"
  rm -f "$tmp"
  echo "added overlay $ov to $armbian"
  need_reboot=1
}

# Install and enable user DT overlay $1 from $2 (a .dtbo file) in
# /boot/overlay-user/ and user_overlays= in /boot/armbianEnv.txt without
# clobbering existing user overlays.
armbian_ensure_user_overlay() {
  local ov=$1 src=$2 tmp
  local armbian=${ARMBIAN_ENV:-/boot/armbianEnv.txt}
  [ -f "$armbian" ] || return 0
  local dst
  dst="$(dirname "$armbian")/overlay-user/${ov}.dtbo"
  if ! cmp -s "$src" "$dst"; then
    sudo install -D -m 644 "$src" "$dst"
    echo "installed user overlay $dst"
    need_reboot=1
  fi
  local cur_ov
  cur_ov=$(awk -F= '$1 == "user_overlays" { print substr($0, 15) }' "$armbian")
  if printf '%s\n' "$cur_ov" | tr ' ' '\n' | grep -qxF "$ov"; then
    return 0
  fi
  tmp=$(mktemp)
  awk -v ov="$ov" '
    /^user_overlays=/ {
      val = substr($0, 15)
      sub(/^[[:space:]]+/, "", val)
      sub(/[[:space:]]+$/, "", val)
      print "user_overlays=" (length(val) ? val " " ov : ov)
      found = 1
      next
    }
    { print }
    END { if (!found) print "user_overlays=" ov }
  ' "$armbian" > "$tmp"
  sudo install -m 644 "$tmp" "$armbian"
  rm -f "$tmp"
  echo "added user overlay $ov to $armbian"
  need_reboot=1
}

step_memory_cgroup() {
  say "memory cgroup"
  # The image's chroot sees the build machine's cgroups, not the console's.
  if live && grep -qw memory /sys/fs/cgroup/cgroup.controllers; then
    echo "memory controller enabled"
  else
    boot_ensure_karg cgroup_enable=memory
    need_reboot=1
  fi
}

step_console_mode() {
  say "console mode"
  # 1080p60 for the boot console and the bare-KMS baseline. Under labwc,
  # couchmix-system picks the mode for whatever TV is connected. The kernel
  # adds this mode even to a TV that doesn't list it; couchmix-system reads
  # the EDID and leaves such a made-up mode out (system/couchmix_system/edid.py).
  boot_ensure_karg video=HDMI-A-1:1920x1080@60 video=HDMI-A-1:
  if [ "$(board_family)" = armbian-rk3588 ] || [ -f "${ARMBIAN_ENV:-/boot/armbianEnv.txt}" ]; then
    armbian_ensure_overlay panthor-gpu
    # Keep the board off the TV's shared HDMI-CEC bus (Pin 13) so it doesn't
    # break HDMI ARC soundbars or CEC standby from other HDMI devices (found
    # on the ROCK 5C; the overlay's hdmi0 and its CEC pin are the RK3588's,
    # so it goes on every board of the family).
    armbian_ensure_user_overlay couchmix-no-hdmi-cec "$CONSOLE/pi/boot/couchmix-no-hdmi-cec.dtbo"
  fi
}

step_boot_time() {
  say "boot time"
  # Milestone 011: the launcher on screen within 12 s of the kernel starting.
  # Undo:
  #   sudo rm /etc/cloud/cloud-init.disabled \
  #     /etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf \
  #     /etc/systemd/system/systemd-user-sessions.service
  # and take quiet out of cmdline.txt / armbianEnv.txt.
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
  if ! cmp -s "$CONSOLE/pi/boot/getty-tty1.conf" "$dropin"; then
    sudo install -D -m 644 "$CONSOLE/pi/boot/getty-tty1.conf" "$dropin"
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
  local made="# Made by couchmix-console/pi/setup.sh"
  local tmp
  tmp=$(mktemp)
  if [ -f "$vendor" ]; then
    { echo "$made from $vendor: the same, without After=network.target."
      awk '
        /^After=/ {
          line = substr($0, 7)
          n = split(line, words, /[[:space:]]+/)
          out = ""
          for (i = 1; i <= n; i++) {
            if (words[i] != "" && words[i] != "network.target")
              out = (out == "" ? words[i] : out " " words[i])
          }
          print "After=" out
          next
        }
        { print }
      ' "$vendor"; } > "$tmp"
  fi
  # Only the After= line may differ, and it must still start the same way.
  if [ -s "$tmp" ] && diff <(grep -v '^After=' "$vendor") <(grep -v -e '^After=' -e "^$made" "$tmp") > /dev/null \
      && grep -q '^ExecStart=/' "$tmp" && [ -x "$(sed -n 's/^ExecStart=\([^ ]*\).*/\1/p' "$tmp" | head -n 1)" ] \
      && ! grep '^After=' "$tmp" | tr '= ' '\n\n' | grep -qxF 'network.target'; then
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
  boot_ensure_karg quiet
  if [ -f "${ARMBIAN_ENV:-/boot/armbianEnv.txt}" ]; then
    armbian_set_kv verbosity 1
    armbian_set_kv console serial
    if grep -qx 'bootlogo=true' "${ARMBIAN_ENV:-/boot/armbianEnv.txt}"; then
      armbian_set_kv bootlogo false
    fi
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
