# Couchmix's narrow root helpers (see lib.sh): what
# couchmix-system starts through polkit for the root work the console's
# user can't do. Each is installed by its own script in couchmix-system
# (~/couchmix-system), as root's own copy outside the user's code.

step_install_tools() {
  say "USB installer and hardware diagnostics"
  local system="$CM_HOME/couchmix-system"
  sudo install -Dm755 "$system/couchmix_system/installer.py" /usr/local/libexec/couchmix-install-disk
  sudo install -Dm644 "$system/root/io.couchmix.install.policy" /usr/share/polkit-1/actions/io.couchmix.install.policy
  sudo install -Dm644 "$system/root/50-couchmix-install.rules" /etc/polkit-1/rules.d/50-couchmix-install.rules
  sudo install -Dm755 "$CONSOLE/pi/couchmix-hw-check" /usr/local/bin/couchmix-hw-check
}

step_wifi_country_helper() {
  say "the Wi-Fi country's root helper (polkit)"
  # A console from the image has no Wi-Fi country, and couchmix-system sets
  # the one the access points nearby announce (or the household picks in
  # the setup) through couchmix-wifi-country@XX.service, a narrow root
  # helper this user may start and nothing more. It never runs on a
  # console that has a country (an Imager setting: the dev Pi's
  # cmdline.txt), so there it only waits. Undo: see system/root/install.sh.
  local install="$CM_HOME/couchmix-system/root/install.sh"
  if [ -f "$install" ]; then
    sudo sh "$install" "$CM_USER"
  elif live; then
    echo "WARNING: no ~/couchmix-system/root: a console without a Wi-Fi country can't set one"
  else
    echo "no $install in the image" >&2
    return 1
  fi
}

step_devmode() {
  say "developer mode"
  # The image ships with SSH off and no sudo for its user; developer mode
  # turns both on at a console's first boot, and on and off after that (couchmix-system's devmode.py,
  # through the root helper couchmix_system/devhelper.py, which a polkit
  # rule lets this user start). A console set up by setup.sh is a dev
  # console: install.sh marks it (--setup-sh) before anything else, so
  # developer mode reads as on, the helper leaves its SSH and sudo as they
  # are, and off is refused, from the controller or anywhere. Installing it
  # changes nothing of SSH or sudo. Undo the mark only on purpose, by hand:
  #   sudo rm /etc/couchmix/devmode-setup-sh
  # A console from the image isn't marked: setup.sh runs there in developer
  # mode (deploy.sh to it), whose off still takes its SSH, keys and sudo
  # away. (The mark is never taken away here: a console marked stays so.)
  local install="$CM_HOME/couchmix-system/devmode/install.sh"
  if [ -f "$install" ]; then
    if image_console; then
      echo "a console from the image: developer mode stays as it is, and can be turned off"
      sudo sh "$install" "$CM_USER"
    elif live; then
      sudo sh "$install" "$CM_USER" --setup-sh
    else
      sh "$install" "$CM_USER"
    fi
  elif live; then
    echo "WARNING: no ~/couchmix-system/devmode: developer mode isn't installed"
  else
    echo "no $install in the image" >&2
    return 1
  fi
}
