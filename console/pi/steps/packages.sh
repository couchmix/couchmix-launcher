# Declarative package set shared by the rootfs builder and console setup.
PKGS_CONSOLE=(
  systemd-sysv systemd-timesyncd systemd-zram-generator dbus-user-session libpam-systemd
  linux-image-amd64 initramfs-tools grub-efi-amd64 grub-efi-amd64-signed shim-signed grub-common
  grub-efi-amd64-bin efibootmgr cloud-guest-utils gdisk fdisk dosfstools mtools
  firmware-amd-graphics firmware-misc-nonfree firmware-realtek firmware-mediatek firmware-iwlwifi
  amd64-microcode
  ca-certificates sudo polkitd pkexec rsync openssh-server iproute2
  bluez network-manager wpasupplicant iw rfkill wireless-regdb avahi-daemon avahi-utils libnss-mdns
  labwc xwayland wlrctl wlr-randr wlopm grim libinput-tools
  pipewire pipewire-pulse wireplumber pipewire-bin libspa-0.2-bluetooth
  python3 python3-evdev python3-dbus-fast python3-seccomp fonts-dejavu-core
  vulkan-tools mesa-vulkan-drivers mesa-vulkan-drivers:i386 libgl1-mesa-dri
  libgl1-mesa-dri:i386 libglx-mesa0:i386 libgl1:i386 libvulkan1:i386
  libpulse0:i386 libasound2-plugins:i386 steam-installer gamescope
  libsdl2-2.0-0 libsdl3-0 love wpewebkit-driver cog bubblewrap xauth x11-utils
  alsa-utils e2fsprogs libcap2-bin curl unzip
)

step_packages() {
  if ! cmp -s "$CONSOLE/pi/couchmix.list" /etc/apt/sources.list; then
    sudo install -Dm644 "$CONSOLE/pi/couchmix.list" /etc/apt/sources.list.d/couchmix.list
  fi
  sudo dpkg --add-architecture i386
  printf 'steam steam/license note \nsteam steam/question select I AGREE\n' | sudo debconf-set-selections
  sudo apt-get update
  sudo apt-get install --no-install-recommends -y "${PKGS_CONSOLE[@]}"
  local tmp
  tmp=$(mktemp -d)
  "$CONSOLE/pi/godot.sh" "$HOME/.cache/couchmix" "$tmp/godot4"
  sudo install -m755 "$tmp/godot4" /usr/local/bin/godot4
  rm -rf "$tmp"
}
