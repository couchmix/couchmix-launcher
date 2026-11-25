# Packages (see lib.sh). The launcher's own (PySide6, Qt Quick) are in
# launcher/packages.txt, which its install-pi.sh installs.

# The couchmix-1 runtime (docs/MILESTONE_021.md, "The runtime"): the
# libraries a cart's program may take for granted, at trixie's versions.
# Anything else it needs it ships in its lib/.
PKGS_RUNTIME=(
  libsdl2-2.0-0 libsdl2-image-2.0-0 libsdl2-mixer-2.0-0 libsdl2-ttf-2.0-0 libsdl2-net-2.0-0
  libsdl3-0 libsdl3-image0 libsdl3-ttf0
  libegl1 libgles2 libegl-mesa0 libgl1-mesa-dri libgbm1 libvulkan1 mesa-vulkan-drivers
  libgl1 libopengl0 libglu1-mesa
  # libpipewire-0.3-0t64 stays here even though games only receive pulse/native:
  # libsdl3-0 and libopenal1 link against it at load time before falling back
  # to PulseAudio.
  libopenal1 libpipewire-0.3-0t64 libdecor-0-0 libwayland-egl1 libasound2t64 libpulse0
  # What GLFW links on Linux (Defold's engine, and ports built on it): X11
  # even on Wayland, and OpenGL ES 1 beside 2. The console has the X11
  # ones through Xwayland; libgles1 nothing else brings.
  libx11-6 libxext6 libxi6 libgles1
)
# Moonlight PC streaming runtime dependencies on Debian trixie arm64
# (docs/MILESTONE_023.md): Qt6 Wayland/SVG/Quick/Network, FFmpeg/VAAPI/DRM,
# Opus, OpenSSL (libssl3t64 + openssl CLI for pairing), and avahi-browse.
# SDL2, SDL2_ttf, EGL, GLES2, Wayland-EGL, and PulseAudio are in PKGS_RUNTIME.
PKGS_MOONLIGHT=(
  openssl avahi-utils
  libqt6core6t64 libqt6gui6 libqt6network6 libqt6qml6 libqt6quick6
  libqt6quickcontrols2-6 libqt6svg6 qt6-svg-plugins libqt6waylandclient6
  qml6-module-qtquick-controls qml6-module-qtquick-layouts qml6-module-qtquick-templates
  libavcodec61 libavutil59 libswscale8 libopus0 libssl3t64
  libdrm2 libva2 libva-drm2 libva-wayland2
)
# Built-in open-source Phase 1 + Phase 2 runtime dependencies (docs/MILESTONE_022.md,
# docs/MILESTONE_023.md). Strictly permissive/GPL cores only (no non-commercial cores).
PKGS_RUNTIMES=(
  libretro-mgba libretro-gambatte libretro-nestopia
  libretro-bsnes-mercury-performance
  love
  libwpewebkit-2.0-1 libwpebackend-fdo-1.0-1
  "${PKGS_MOONLIGHT[@]}"
)
# Optional Wave 1-4 open-source engines & tools packaged in Debian trixie arm64
# main (docs/MILESTONE_023.md, docs/MILESTONE_024.md). Strictly DFSG/GPL/permissive
# packages only — never non-free / non-commercial cores (e.g. genesisplusgx).
# Checked with apt-cache show before install so builds work across mirrors.
PKGS_RUNTIMES_OPTIONAL=(
  scummvm
  dosbox
  innoextract
  unzip
  chiaki
  chromium
  cog
)
# The host-side transport, firewall and DNS worker for a game's private
# network namespace. Games use ordinary sockets and need none of these.
PKGS_NETWORK=(passt nftables libnftables1 python3-dnspython iproute2)
# What the console runs on. The image has these.
PKGS_CONSOLE=(
  curl ca-certificates rsync
  labwc xwayland wlrctl wlr-randr wlopm grim wtype wayland-utils
  python3 python3-evdev python3-dbus-fast fonts-dejavu-core
  pipewire pipewire-pulse wireplumber pipewire-bin
  bluez mesa-utils-bin
  bubblewrap python3-seccomp
  "${PKGS_NETWORK[@]}"
  "${PKGS_RUNTIME[@]}"
  "${PKGS_RUNTIMES[@]}"
)
# What the console builds: the runner's shim (console/runner/shim.c),
# console-owned built-in runtime hosts (console/runner/runtimes/),
# native ARM64 TIC-80 (v1.4.1), and Moonlight-Qt (v6.1.0). The image builds
# them, then removes what these brought in (image/customize.sh).
PKGS_BUILD=(
  make gcc g++ cmake git libc6-dev pkg-config
  libsdl2-dev libsdl2-ttf-dev libegl-dev libgles-dev libwayland-dev
  libwpewebkit-2.0-dev libwpebackend-fdo-1.0-dev
  qmake6 qt6-base-dev qt6-declarative-dev qt6-svg-dev qt6-wayland-dev
  libavcodec-dev libavutil-dev libswscale-dev
  libssl-dev libopus-dev libdrm-dev libva-dev
  libxkbcommon-dev wayland-protocols
)
# Extra build-only tools for Radxa ROCK 5C's self-contained RKMPP/RGA/FFmpeg
# hardware decode stack (stripped from the final image via BUILD_ONLY_LIST).
PKGS_BUILD_ROCK5C=(meson ninja-build)
# The bench's: not in the image, where developer mode adds them.
PKGS_BENCH=(evtest iperf3 python3-venv)
# Board-specific packages for Radxa ROCK 5C (GPT partitioning tools for
# first-boot rootfs expansion, and base system services omitted from
# Armbian's minimal image; Mali-G610 CSF firmware comes from armbian-firmware
# on Armbian or firmware-misc-nonfree on plain Debian trixie).
PKGS_ROCK5C=(
  gdisk cloud-guest-utils
  network-manager avahi-daemon libnss-mdns iw sudo polkitd
)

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
  local board_pkgs=()
  local board_build_pkgs=()
  if [ "$(board)" = rock5c ]; then
    board_pkgs=("${PKGS_ROCK5C[@]}")
    board_build_pkgs=("${PKGS_BUILD_ROCK5C[@]}")
    if [ ! -f /lib/firmware/arm/mali/arch10.8/mali_csffw.bin ] \
        && [ ! -f /usr/lib/firmware/arm/mali/arch10.8/mali_csffw.bin ]; then
      board_pkgs=(firmware-misc-nonfree "${board_pkgs[@]}")
    fi
    if grep -rqs 'trixie-backports' /etc/apt/sources.list /etc/apt/sources.list.d/ 2> /dev/null; then
      local pref=/etc/apt/preferences.d/50-couchmix-mesa-backports.pref
      local tmp
      tmp=$(mktemp)
      cat > "$tmp" <<'PREF'
# Prefer newer Mesa (panfrost / panvk for Mali-G610) when trixie-backports is configured.
Package: libegl-mesa0 libgbm1 libgbm-dev libgl1-mesa-dri libglapi-mesa libglx-mesa0 mesa-vulkan-drivers mesa-libgallium
Pin: release n=trixie-backports
Pin-Priority: 990
PREF
      if ! sudo cmp -s "$tmp" "$pref"; then
        sudo install -D -o root -g root -m 644 "$tmp" "$pref"
      fi
      rm -f "$tmp"
    fi
  fi
  sudo apt-get "${APT_LOCK[@]}" update -qq
  local optional_runtime_pkgs=()
  local opt_pkg
  for opt_pkg in "${PKGS_RUNTIMES_OPTIONAL[@]}"; do
    if apt-cache show "$opt_pkg" > /dev/null 2>&1; then
      optional_runtime_pkgs+=("$opt_pkg")
    fi
  done
  if live; then
    local bench=("${PKGS_BENCH[@]}")
    if image_console; then
      bench=()  # developer mode's extras, which off takes away
    fi
    sudo apt-get "${APT_LOCK[@]}" install -y -qq --no-install-recommends "${PKGS_CONSOLE[@]}" \
      ${optional_runtime_pkgs[@]+"${optional_runtime_pkgs[@]}"} \
      ${board_pkgs[@]+"${board_pkgs[@]}"} "${PKGS_BUILD[@]}" \
      ${board_build_pkgs[@]+"${board_build_pkgs[@]}"} ${bench[@]+"${bench[@]}"}
    return
  fi
  apt-get install -y -qq --no-install-recommends "${PKGS_CONSOLE[@]}" \
    ${optional_runtime_pkgs[@]+"${optional_runtime_pkgs[@]}"} \
    ${board_pkgs[@]+"${board_pkgs[@]}"}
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
  apt-get install -y -qq --no-install-recommends "${PKGS_BUILD[@]}" \
    ${board_build_pkgs[@]+"${board_build_pkgs[@]}"}
  mkdir -p "$(dirname "$BUILD_ONLY_LIST")"
  comm -13 <(printf '%s\n' "$before") <(installed_packages) > "$BUILD_ONLY_LIST"
  echo "$(wc -l < "$BUILD_ONLY_LIST") packages for the build only"
}
