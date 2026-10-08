# Packages (see lib.sh). The launcher's own (PySide6, Qt Quick) are in
# launcher/packages.txt, which its install-pi.sh installs.

# What the console runs on. The image has these.
PKGS_CONSOLE=(
  curl ca-certificates rsync
  labwc xwayland wlrctl wlr-randr wlopm grim wtype wayland-utils
  python3 python3-pygame python3-evdev python3-dbus-fast fonts-dejavu-core
  pipewire pipewire-pulse wireplumber pipewire-bin
  bluez mesa-utils-bin
)
# What the runner is built with. The image builds it, then removes what
# these brought in (image/customize.sh) and keeps the runner's libraries.
PKGS_BUILD=(
  git cmake g++ make pkg-config
  libsdl2-dev libegl-dev libgles-dev libasound2-dev libpulse-dev libsamplerate0-dev
  libx11-dev libxext-dev libxcursor-dev libxi-dev libxfixes-dev libxrandr-dev libxss-dev
  libwayland-dev libxkbcommon-dev libdecor-0-dev libdrm-dev libgbm-dev
)
# The bench's: not in the image, where developer mode adds them.
PKGS_BENCH=(evtest iperf3 python3-venv)

# Where image mode lists what PKGS_BUILD brought in, for customize.sh.
BUILD_ONLY_LIST=/var/lib/couchmix-image/build-only.txt

installed_packages() {
  dpkg-query -W -f '${db:Status-Abbrev} ${Package}\n' | awk '$1 == "ii" { print $2 }' | sort
}

# Developer mode's extras install from apt in the background as it's
# turned on (couchmix-devmode@extras.service, a oneshot: "activating" while
# it runs), and apt takes one at a time: setup.sh run just after enrolling
# (deploy.sh) waits for them rather than failing on apt's lock.
wait_for_devmode_extras() {
  local i state
  for i in $(seq 1 180); do
    state=$(systemctl is-active couchmix-devmode@extras.service 2>/dev/null || true)
    case $state in
      activating|active|reloading) ;;
      *) return 0 ;;
    esac
    [ "$i" = 1 ] && echo "waiting for developer mode's extras to finish installing (couchmix-devmode@extras)"
    sleep 5
  done
  echo "WARNING: developer mode's extras are still installing after 15 minutes: going on"
}

step_packages() {
  say "packages"
  if live; then
    wait_for_devmode_extras
  fi
  sudo apt-get "${APT_LOCK[@]}" update -qq
  if live; then
    local bench=("${PKGS_BENCH[@]}")
    if image_console; then
      bench=()  # developer mode's extras, which off takes away
    fi
    sudo apt-get "${APT_LOCK[@]}" install -y -qq --no-install-recommends "${PKGS_CONSOLE[@]}" "${PKGS_BUILD[@]}" \
      "${bench[@]}"
    return
  fi
  apt-get install -y -qq --no-install-recommends "${PKGS_CONSOLE[@]}"
  # Anything apt would already take away is the base image's business:
  # kept as it is, so removing the build's packages takes nothing else.
  local orphans
  orphans=$(apt-get -s autoremove | awk '$1 == "Remv" { print $2 }')
  if [ -n "$orphans" ]; then
    # shellcheck disable=SC2086
    apt-mark manual $orphans > /dev/null
  fi
  local before
  before=$(installed_packages)
  apt-get install -y -qq --no-install-recommends "${PKGS_BUILD[@]}"
  mkdir -p "$(dirname "$BUILD_ONLY_LIST")"
  comm -13 <(printf '%s\n' "$before") <(installed_packages) > "$BUILD_ONLY_LIST"
  echo "$(wc -l < "$BUILD_ONLY_LIST") packages for the build only"
}
