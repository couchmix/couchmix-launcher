# Pads and Bluetooth: udev rules, the input group and couchmix-lsto (see
# lib.sh). udev reads the rules again by itself at boot; on a running
# console they're reloaded here.

udev_reload() {
  if live; then
    sudo udevadm control --reload
  fi
}

# Reject GPU-less boards (e.g. ROCK 5C Lite / RK3582, which boots the same
# rk3588s-rock-5c.dtb with Mali disabled via OTP fuses) and surface missing
# GPU drivers/firmware on real hardware. Skipped in containers.
check_hardware_gpu() {
  local dt=${CM_DT_ROOT:-/proc/device-tree}
  local dri=${CM_DRI_DIR:-/dev/dri}
  if [ -z "${CM_DT_ROOT:-}" ]; then
    if [ -f /.dockerenv ] || [ -f /run/.containerenv ] \
        || systemd-detect-virt --container --quiet 2> /dev/null \
        || [ ! -r "$dt/compatible" ]; then
      return 0
    fi
  fi
  # Armbian's RK3588 vendor DTB carries both legacy gpu@fb000000 (mali-bifrost)
  # and gpu-panthor@fb000000; overlays=panthor-gpu disables gpu@fb000000 and
  # enables gpu-panthor@fb000000. Fail only when GPU nodes exist in DT and
  # none of them are enabled.
  local gpu status any_gpu=0 any_enabled=0 bad_node= bad_status=
  for gpu in "$dt"/gpu@* "$dt"/gpu-panthor@* "$dt"/soc/gpu@* "$dt"/soc/gpu-panthor@*; do
    [ -d "$gpu" ] || continue
    any_gpu=1
    if [ -r "$gpu/status" ]; then
      status=$(tr -d '\0\r\n ' < "$gpu/status" 2> /dev/null || true)
      case $status in
        disabled|fail|fail-*)
          bad_node=$(basename "$gpu")
          bad_status=$status
          ;;
        *)
          any_enabled=1
          ;;
      esac
    else
      any_enabled=1
    fi
  done
  if [ "$any_gpu" = 1 ] && [ "$any_enabled" = 0 ]; then
    if [ "$need_reboot" = 1 ] && [ "$(board_family)" = armbian-rk3588 ]; then
      echo "WARNING: GPU node $bad_node is '$bad_status' before reboot; reboot required for overlays=panthor-gpu"
      return 0
    fi
    echo "ERROR: hardware GPU ($bad_node) is '$bad_status' in device tree: GPU-less boards (ROCK 5C Lite / RK3582) are unsupported, or overlays=panthor-gpu is missing" >&2
    return 1
  fi
  if compgen -G "$dri/renderD*" > /dev/null; then
    echo "hardware GPU render node: $(ls "$dri"/renderD* | tr '\n' ' ')"
    return 0
  fi
  if [ "$need_reboot" = 1 ]; then
    echo "WARNING: no $dri/renderD* yet; reboot required so the GPU driver and firmware load"
    return 0
  fi
  echo "ERROR: no hardware GPU render node ($dri/renderD*): Couchmix requires hardware GPU acceleration (check armbian-firmware or firmware-misc-nonfree / overlays=panthor-gpu; ROCK 5C Lite RK3582 has no GPU)" >&2
  return 1
}

step_device_groups() {
  # The supervisor, couchmix-input, the runner and the launcher read the
  # pads' event nodes, and the launcher the power button's: root:input
  # 0660, and uaccess covers only joysticks. video, render, audio and netdev
  # come pre-populated on Raspberry Pi OS's pi user, so non-Pi bases need
  # them added explicitly when present.
  local g
  for g in input video render audio netdev; do
    if getent group "$g" > /dev/null && ! id -nG "$CM_USER" | grep -qw "$g"; then
      sudo usermod -aG "$g" "$CM_USER"
      need_reboot=1
    fi
  done
}

step_input_group() {
  say "device groups, wireless USB power and GPU check"
  step_device_groups
  # ROCK 5C's onboard AIC8800D80 Wi-Fi/Bluetooth sits on an internal USB 2.0
  # bus: keep USB autosuspend off so Bluetooth pads and Wi-Fi never stall.
  cat <<'RULES' | sudo tee /etc/udev/rules.d/64-couchmix-aic8800-usb.rules > /dev/null
ACTION=="add|bind", SUBSYSTEM=="usb", ATTR{idVendor}=="a69c", TEST=="power/control", ATTR{power/control}="on"
ACTION=="add|bind", SUBSYSTEM=="usb", ATTR{idVendor}=="368b", TEST=="power/control", ATTR{power/control}="on"
RULES
  udev_reload
  if live; then
    check_hardware_gpu
  fi
}

step_pad_touchpads() {
  say "pad touchpads are not a mouse"
  # hid-playstation gives each DualShock 4 and DualSense touchpad its own input
  # device, and libinput (labwc) would turn it into a pointer over the game,
  # with clicks going to whatever window is under it.
  echo 'SUBSYSTEM=="input", KERNEL=="event*", ATTRS{name}=="*Controller Touchpad", ENV{LIBINPUT_IGNORE_DEVICE}="1"' \
    | sudo tee /etc/udev/rules.d/61-couchmix-pad-touchpad.rules > /dev/null
  udev_reload
}

step_virtual_pads() {
  say "a game's pads: couchmix-input's clones, in /dev/couchmix-pads"
  # couchmix-input clones each pad a game plays with through uinput, on
  # every console, so /dev/uinput is the input group's (a game never sees
  # it: its jail's /dev has no uinput). Each clone's node is made again in
  # /dev/couchmix-pads (couchmix-pad-node), which is a game's /dev/input.
  echo 'KERNEL=="uinput", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"' \
    | sudo tee /etc/udev/rules.d/60-couchmix-uinput.rules > /dev/null
  echo uinput | sudo tee /etc/modules-load.d/couchmix-uinput.conf > /dev/null
  # setgid input: a node made in it is the input group's at once (couchmix-pad-node).
  echo 'd /dev/couchmix-pads 2755 root input -' | sudo tee /etc/tmpfiles.d/couchmix-pads.conf > /dev/null
  sudo install -D -m 755 "$CONSOLE/pi/udev/couchmix-pad-node" /usr/local/libexec/couchmix-pad-node
  sudo install -m 644 "$CONSOLE/pi/udev/71-couchmix-pads.rules" /etc/udev/rules.d/71-couchmix-pads.rules
  udev_reload
  if live; then
    sudo modprobe uinput 2>/dev/null || true
    sudo systemd-tmpfiles --create /etc/tmpfiles.d/couchmix-pads.conf 2>/dev/null || sudo mkdir -p /dev/couchmix-pads
    sudo udevadm trigger /dev/uinput 2>/dev/null || true
  fi
}

step_pad_leds() {
  say "pad LEDs show the player number"
  # couchmix-input writes each pad's player LEDs (and a DualShock 4's lightbar)
  # from its slot. The kernel creates the LED files root-only.
  cat <<'RULES' | sudo tee /etc/udev/rules.d/62-couchmix-pad-leds.rules > /dev/null
SUBSYSTEM=="leds", KERNEL=="*:player-*", RUN+="/bin/chgrp -- input '/sys%p/brightness'", RUN+="/bin/chmod -- g+w '/sys%p/brightness'"
SUBSYSTEM=="leds", KERNEL=="input*:red|input*:green|input*:blue", RUN+="/bin/chgrp -- input '/sys%p/brightness'", RUN+="/bin/chmod -- g+w '/sys%p/brightness'"
RULES
  udev_reload
}

step_switch_hidraw() {
  say "Switch pads' rumble through hidraw"
  # hid-nintendo holds each rumble packet back until three input reports have
  # come 8-17 ms apart. The 8BitDo's come four at a time every 40 ms, so every
  # packet waits ~5 s. couchmix-input writes these pads' rumble
  # report to their hidraw node itself (a game's rumble reaches it through the
  # pad's uinput clone), and hidraw nodes are root-only. With the same access
  # SDL would drive such a pad with its own HIDAPI driver, which is one more
  # reason couchmix-input and the runner's jail set SDL_JOYSTICK_HIDAPI=0.
  for rule in 63-couchmix-switch-hidraw.rules 72-couchmix-hidraw.rules; do
    sudo install -m 644 "$CONSOLE/pi/udev/$rule" "/etc/udev/rules.d/$rule"
  done
  udev_reload
  if live; then
    sudo udevadm trigger --action=change --subsystem-match=hidraw 2>/dev/null || true
  fi
}

step_no_audio_capture() {
  say "no microphone capture in PipeWire or pipewire-pulse (pad and USB mics off)"
  # Games in the bwrap jail receive pulse/native for sound playback, and a USB
  # DualSense or DualShock 4 brings an ALSA capture node. WirePlumber leaves
  # Audio/Source capture nodes disabled and pipewire-pulse blocks record
  # streams, while keeping HDMI Audio/Sink outputs and native pipewire-0
  # (sound.py's pw-dump/wpctl/pw-play, check_sound's pw-record) intact.
  sudo install -D -o root -g root -m 644 \
    "$CONSOLE/pi/wireplumber/50-couchmix-no-capture.conf" \
    /etc/wireplumber/wireplumber.conf.d/50-couchmix-no-capture.conf
  sudo install -D -o root -g root -m 644 \
    "$CONSOLE/pi/pipewire/50-couchmix-no-record.conf" \
    /etc/pipewire/pipewire-pulse.conf.d/50-couchmix-no-record.conf
  sudo install -D -o root -g root -m 644 \
    "$CONSOLE/pi/pipewire/50-couchmix-game-bus.conf" \
    /etc/pipewire/pipewire.conf.d/50-couchmix-game-bus.conf
  if live; then
    systemctl --user try-restart pipewire.service wireplumber.service pipewire-pulse.service 2>/dev/null || true
  fi
}

# couchmix-lsto's file capability: VFS_CAP_REVISION_2, effective, permitted
# cap_net_raw (13). image/check-rootfs.sh checks the image for these bytes.
LSTO=/usr/local/libexec/couchmix-lsto

step_lsto() {
  say "a pad's link supervision timeout (couchmix-lsto)"
  # couchmix-bt sets each gamepad's link supervision timeout to 5 s once it
  # connects: Linux leaves the spec's 20 s, and a pad that
  # went silent (pairing mode, off, out of range) stayed connected that long.
  # HCI Write Link Supervision Timeout from a raw socket needs CAP_NET_RAW,
  # and a user unit can't grant one (AmbientCapabilities= fails with
  # 218/CAPABILITIES), so this helper carries it as a file capability: root's
  # and this user's group's only, and it does only that. setcap is in
  # libcap2-bin, which isn't installed, so python writes the capability's
  # xattr (VFS_CAP_REVISION_2, effective, permitted cap_net_raw = 13). Undo:
  #   sudo rm /usr/local/libexec/couchmix-lsto
  local lsto=$LSTO
  # Up to date means the same build, root:<group> 0750, and exactly that
  # capability: anything else is installed again. If it doesn't build,
  # couchmix-bt carries on without it (pads keep the 20 s).
  lsto_ok() {
    [ "$(stat -c '%U:%G %a' "$lsto" 2>/dev/null)" = "root:$CM_GROUP 750" ] &&
      sudo python3 -c 'import os, struct, sys; sys.exit(os.getxattr(sys.argv[1], "security.capability") != struct.pack("<5I", 0x02000001, 1 << 13, 0, 0, 0))' "$lsto" 2>/dev/null
  }
  local tmp
  tmp=$(mktemp)
  if gcc -O2 -Wall -Wextra -o "$tmp" "$CONSOLE/bt/couchmix_lsto.c"; then
    if ! cmp -s "$tmp" "$lsto" || ! lsto_ok; then
      # install replaces the file, and its chown would clear a capability
      # anyway: the capability goes on last.
      sudo install -D -o root -g "$CM_GROUP" -m 750 "$tmp" "$lsto"
      sudo python3 -c 'import os, struct, sys; os.setxattr(sys.argv[1], "security.capability", struct.pack("<5I", 0x02000001, 1 << 13, 0, 0, 0))' "$lsto"
      echo "installed $lsto with cap_net_raw"
    else
      echo "up to date"
    fi
    # Whether it may write, as this user, with no pad needed. Not in the
    # image: there's no Bluetooth adapter there.
    if live; then
      "$lsto" --check || echo "WARNING: couchmix-lsto can't set a pad's link supervision timeout"
    fi
  elif live; then
    echo "WARNING: couchmix-lsto didn't build: pads keep the 20 s link supervision timeout"
  else
    rm -f "$tmp"
    echo "couchmix-lsto didn't build" >&2
    return 1
  fi
  rm -f "$tmp"
}
