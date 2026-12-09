# What every step in console/pi/steps shares. Sourced, not run, by
# console/pi/setup.sh (on a console, as its user, with sudo) and by
# image/customize.sh (in the SD card image's chroot, as root).
#
# CM_MODE  device  setup.sh on a running console (the default).
#          image   building the image. Nothing runs in the chroot (no
#                  systemd, udev, logind, NetworkManager, user manager or
#                  Bluetooth), so a step leaves what only the device can do
#                  to the image's first-boot unit (image/firstboot) or to
#                  setup.sh, and live() tells them apart.
# CM_USER  the console's user: $USER on a console, given in image mode.
#
# Each step file defines step_* functions; setup.sh and customize.sh call
# them in order. The steps change nothing about SSH or sudo: on a console
# set up by setup.sh both stay as they are.

CM_MODE=${CM_MODE:-device}
case $CM_MODE in
  device)
    CM_USER=$USER
    CM_HOME=$HOME
    ;;
  image)
    : "${CM_USER:?CM_USER names the console user in image mode}"
    if [ "$(id -u)" != 0 ] || ! ischroot; then
      echo "image mode runs as root in the image's chroot (image/build.sh), not on a console" >&2
      exit 1
    fi
    CM_HOME=$(getent passwd "$CM_USER" | cut -d: -f6)
    [ -n "$CM_HOME" ] || { echo "no user $CM_USER in the image" >&2; exit 1; }
    # Everything runs as root here already: sudo is the command itself.
    sudo() { "$@"; }
    export SUDO_USER=$CM_USER
    ;;
  *)
    echo "CM_MODE is device or image, not $CM_MODE" >&2
    exit 2
    ;;
esac
CM_GROUP=$(id -gn "$CM_USER")
CONSOLE="$CM_HOME/couchmix-console"
CM="$CM_HOME/couchmix"
CMDLINE=${CMDLINE:-/boot/firmware/cmdline.txt}
ARMBIAN_ENV=${ARMBIAN_ENV:-/boot/armbianEnv.txt}
need_reboot=0

say() { printf '\n== %s\n' "$*"; }
# The image identifies the board in /etc/couchmix-release. For a console
# installed from stock OS media, use the board names in its device tree.
board() {
  if [ -n "${CM_BOARD:-}" ]; then
    printf '%s\n' "$CM_BOARD"
  elif [ -f /etc/couchmix-release ]; then
    sed -n 's/^BOARD=//p' /etc/couchmix-release | head -n 1
  else
    local compatible dt=${CM_DT_COMPATIBLE:-/proc/device-tree/compatible}
    if [ -r "$dt" ]; then
      while IFS= read -r -d '' compatible || [ -n "$compatible" ]; do
        case $compatible in
          raspberrypi,5-model-b|raspberrypi,500|raspberrypi,500-plus|raspberrypi,5-compute-module*)
            echo pi5; return ;;
          radxa,rock-5c) echo rock5c; return ;;
          xunlong,orangepi-5b) echo opi5b; return ;;
          rockchip,rk3588s-orangepi-5)
            if [ -r "${dt%/*}/model" ] && [ "$(tr -d '\0' < "${dt%/*}/model")" = "Orange Pi 5B" ]; then
              echo opi5b; return
            fi ;;
        esac
      done < "$dt"
    fi
    echo "Cannot identify a supported board (Raspberry Pi 5 family, Radxa ROCK 5C or Orange Pi 5B)." >&2
    return 1
  fi
}

board_family() {
  local target
  target=$(board) || return 1
  case $target in
    pi5) echo rpi ;;
    rock5c|opi5b) echo armbian-rk3588 ;;
    *) echo "Unsupported Couchmix board: $target" >&2; return 1 ;;
  esac
}
require_arm_console() {
  board_family > /dev/null || return 1
  local arch
  arch=$(dpkg --print-architecture) || return 1
  if [ "$arch" != arm64 ]; then
    echo "Couchmix needs a 64-bit ARM operating system (found $arch)." >&2
    return 1
  fi
}
# True on a running console; false while building the image.
live() { [ "$CM_MODE" = device ]; }
# True on a running console made from the image (image/customize.sh writes
# /etc/couchmix-release; the dev Pi, set up from Raspberry Pi OS by
# setup.sh, has none). setup.sh runs there only in developer mode, and
# leaves developer mode's own to it, so turning it off still takes them
# away: the mark that keeps it on, the reboot fallback's dry run.
image_console() { live && [ -f /etc/couchmix-release ]; }
# apt and dpkg wait for each other's locks rather than failing at once.
APT_LOCK=(-o DPkg::Lock::Timeout=600)
