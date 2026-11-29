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
EXTLINUX_CONF=${EXTLINUX_CONF:-/boot/extlinux/extlinux.conf}
need_reboot=0

say() { printf '\n== %s\n' "$*"; }
# Target board, one of image/boards/*.conf's names ("pi5", "rock5c",
# "orangepi5plus"): explicit CM_BOARD (image chroot), then BOARD= in
# /etc/couchmix-release, then the device tree. Only its family changes what
# setup.sh does (board_family).
board() {
  if [ -n "${CM_BOARD:-}" ]; then
    printf '%s\n' "$CM_BOARD"
    return
  fi
  if [ -f /etc/couchmix-release ]; then
    local b
    b=$(sed -n 's/^BOARD=//p' /etc/couchmix-release | head -n 1)
    if [ -n "$b" ]; then
      printf '%s\n' "$b"
      return
    fi
  fi
  local dt_compat=${CM_DT_COMPATIBLE:-/proc/device-tree/compatible}
  if [ -r "$dt_compat" ]; then
    local compat
    compat=$(tr '\0' '\n' < "$dt_compat" 2> /dev/null || true)
    # Radxa's names are the same in Armbian's vendor kernel and mainline.
    # Orange Pi's aren't: "rockchip,rk3588s-orangepi-5" in the vendor kernel,
    # "xunlong,orangepi-5" in mainline, so those match on the board's part.
    case $compat in
      *radxa,rock-5a*) printf 'rock5a\n'; return ;;
      *radxa,rock-5b-plus*) printf 'rock5bplus\n'; return ;;
      *radxa,rock-5b*) printf 'rock5b\n'; return ;;
      *radxa,rock-5c*) printf 'rock5c\n'; return ;;
      *orangepi-5-plus*) printf 'orangepi5plus\n'; return ;;
      *orangepi-5-pro*) printf 'orangepi5pro\n'; return ;;
      *orangepi-5-max*) printf 'orangepi5max\n'; return ;;
      *orangepi-5-ultra*) printf 'orangepi5ultra\n'; return ;;
      *orangepi-5b*) printf 'orangepi5b\n'; return ;;
      *orangepi-5*)
        # The vendor kernel gives the 5B the 5's compatible: its model says.
        if grep -aq 'Orange Pi 5B' "$(dirname "$dt_compat")/model" 2> /dev/null; then
          printf 'orangepi5b\n'
        else
          printf 'orangepi5\n'
        fi
        return ;;
      # Any other RK3588 board (and the GPU-less RK3582, which
      # check_hardware_gpu turns away) is set up as the family's first.
      *rockchip,rk3588*|*rockchip,rk3582*) printf 'rock5c\n'; return ;;
      # 4-model-b, 400 and 4-compute-module; anything else is set up as a Pi 5.
      *raspberrypi,4*) printf 'pi4\n'; return ;;
    esac
  fi
  printf 'pi5\n'
}

# Board family, which base OS and boot setup the board has: "rpi"
# (Raspberry Pi OS) or "armbian-rk3588" (Armbian's vendor kernel on an
# RK3588). Explicit CM_BOARD_FAMILY, then BOARD_FAMILY= in
# /etc/couchmix-release (unless CM_BOARD names another board), else the
# family of board().
board_family() {
  if [ -n "${CM_BOARD_FAMILY:-}" ]; then
    printf '%s\n' "$CM_BOARD_FAMILY"
    return
  fi
  if [ -z "${CM_BOARD:-}" ] && [ -f /etc/couchmix-release ]; then
    local fam
    fam=$(sed -n 's/^BOARD_FAMILY=//p' /etc/couchmix-release | head -n 1)
    if [ -n "$fam" ]; then
      printf '%s\n' "$fam"
      return
    fi
  fi
  case $(board) in
    rock5*|orangepi5*) printf 'armbian-rk3588\n' ;;
    *) printf 'rpi\n' ;;
  esac
}
# True on a running console; false while building the image.
live() { [ "$CM_MODE" = device ]; }
# True on a running console made from the image (image/customize.sh writes
# /etc/couchmix-release; the dev Pi, set up from Raspberry Pi OS by
# setup.sh, has none). setup.sh runs there only in developer mode, and
# leaves developer mode's own to it, so turning it off still takes them
# away: the mark that keeps it on, the bench's packages and rules, the
# reboot fallback's dry run.
image_console() { live && [ -f /etc/couchmix-release ]; }
# apt and dpkg wait for each other's locks rather than failing at once.
APT_LOCK=(-o DPkg::Lock::Timeout=600)
