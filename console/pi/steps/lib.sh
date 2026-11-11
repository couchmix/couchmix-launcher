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
# Target board ("pi5" or "rock5c"): explicit CM_BOARD (image chroot), then
# BOARD= in /etc/couchmix-release, then /proc/device-tree/compatible.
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
    case $compat in
      *radxa,rock-5c*|*rockchip,rk3588*|*rockchip,rk3582*) printf 'rock5c\n'; return ;;
      *raspberrypi,*) printf 'pi5\n'; return ;;
    esac
  fi
  printf 'pi5\n'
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
