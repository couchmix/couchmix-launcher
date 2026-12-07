# Declarative package set shared by the rootfs builder and console setup.
PKGS_CONSOLE=(
  systemd-sysv systemd-timesyncd systemd-zram-generator dbus-user-session libpam-systemd
  linux-image-amd64 initramfs-tools grub-efi-amd64 grub-efi-amd64-signed shim-signed grub-common
  grub-efi-amd64-bin efibootmgr cloud-guest-utils gdisk fdisk dosfstools mtools
  amd64-microcode intel-microcode firmware-amd-graphics firmware-intel-graphics firmware-intel-misc
  firmware-misc-nonfree firmware-realtek firmware-mediatek firmware-iwlwifi firmware-atheros firmware-brcm80211
  firmware-sof-signed firmware-intel-sound alsa-ucm-conf alsa-topology-conf
  ca-certificates sudo polkitd pkexec rsync openssh-server iproute2
  bluez network-manager wpasupplicant iw rfkill wireless-regdb avahi-daemon avahi-utils libnss-mdns
  labwc xwayland wlrctl wlr-randr wlopm grim libinput-tools
  pipewire pipewire-pulse wireplumber pipewire-bin libspa-0.2-bluetooth
  python3 python3-evdev python3-dbus-fast python3-seccomp fonts-dejavu-core
  vulkan-tools mesa-vulkan-drivers mesa-vulkan-drivers:i386 libgl1-mesa-dri mesa-va-drivers intel-media-va-driver
  libgl1-mesa-dri:i386 libglx-mesa0:i386 libgl1:i386 libvulkan1:i386
  libpulse0:i386 libasound2-plugins:i386 steam-installer gamescope
  libsdl2-2.0-0 libsdl3-0 love wpewebkit-driver cog bubblewrap passt libnftables1 xauth x11-utils
  alsa-utils e2fsprogs libcap2-bin curl unzip
)

configure_package_sources() {
  local etc=${1:-/etc} wanted="$CONSOLE/pi/couchmix.list"
  local main="$etc/apt/sources.list" extra="$etc/apt/sources.list.d/couchmix.list"
  # mmdebstrap separates the rows with blank lines. Only replace files that
  # match an image recipe. Stock Debian and operator-edited sources stay put.
  local legacy
  legacy=$(sed 's/ non-free-firmware$/ non-free non-free-firmware/' "$wanted")
  if [[ -f $etc/couchmix-release && -f $main ]] && diff -qBb "$main" - <<<"$legacy" >/dev/null; then
    sudo install -m644 "$wanted" "$main"
  fi
  if [[ -f $extra ]] && diff -qBb "$extra" - <<<"$legacy" >/dev/null; then
    sudo install -m644 "$wanted" "$extra"
  fi
  if [[ -f $main ]] && diff -qBb "$main" "$wanted" >/dev/null; then
    # An older setup might have written a second copy beside the image list.
    if [[ -f $etc/couchmix-release && -f $extra ]] && diff -qBb "$extra" "$wanted" >/dev/null; then
      sudo rm "$extra"
    fi
  elif [[ ! -e $extra ]]; then
    sudo install -Dm644 "$wanted" "$extra"
  fi
}

step_packages() {
  configure_package_sources
  sudo dpkg --add-architecture i386
  sudo apt-get update
  sudo apt-get install --no-install-recommends -y "${PKGS_CONSOLE[@]}"
  local tmp
  tmp=$(mktemp -d)
  "$CONSOLE/pi/godot.sh" "$HOME/.cache/couchmix" "$tmp/godot4"
  sudo install -m755 "$tmp/godot4" /usr/local/bin/godot4
  rm -rf "$tmp"
}
