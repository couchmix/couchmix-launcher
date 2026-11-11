# Game networking and Wi-Fi from the controller (see lib.sh).

step_game_network() {
  say "game networking: TUN and namespace firewall modules"
  # The unprivileged helper creates a TAP and its firewall inside the
  # game's private user/network namespaces. Load the modules at boot so
  # a game launch never needs host root or a module-loading capability.
  # This does not change the host's firewall, routes or forwarding.
  # nft_connlimit/nf_conncount implement the flow cap; the netlink module
  # permits flushing conntrack on revocation. Timed concatenated sets are
  # part of nf_tables itself, not separate modules. modprobe succeeds for
  # built-in or already loaded modules and loads their dependencies too.
  local modules=(tun nf_tables nf_conntrack nft_ct nf_conncount nft_connlimit nf_conntrack_netlink)
  printf '%s\n' "${modules[@]}" | sudo tee /etc/modules-load.d/couchmix-network.conf > /dev/null
  if live; then
    local module
    for module in "${modules[@]}"; do
      sudo modprobe "$module"
    done
  fi
}

# These add to NetworkManager's configuration: no connection, radio or
# country is chosen here.

step_wifi_polkit() {
  say "Wi-Fi from the controller (polkit)"
  # Milestone 018: couchmix-system joins, changes and forgets Wi-Fi through
  # NetworkManager (nmcli) as the console's user, from its user service, with
  # no password. NetworkManager's own polkit policy and Debian's rule (sudo and
  # netdev groups) already allow it for the user of an active local session,
  # and the user manager counts as one today. This rule allows it outright for
  # this user, whatever logind makes of the session, and for these three
  # actions only:
  #   settings.modify.system  add, change and delete system connections
  #   network-control         bring connections up and down
  #   wifi.scan               ask for a Wi-Fi scan
  # Not turning Wi-Fi or networking off, the hostname, global DNS, sleep, or
  # anything outside NetworkManager. polkit picks the file up by itself.
  # Undo: sudo rm /etc/polkit-1/rules.d/50-couchmix-network.rules
  local rules=/etc/polkit-1/rules.d/50-couchmix-network.rules
  local tmp
  tmp=$(mktemp)
  cat > "$tmp" <<RULES
// Made by couchmix-console/pi/setup.sh (milestone 018): $CM_USER, the console's
// user, may join, change and forget Wi-Fi networks through NetworkManager
// without a password, so couchmix-system can do it from the controller.
polkit.addRule(function(action, subject) {
    if (subject.user == "$CM_USER" &&
        (action.id == "org.freedesktop.NetworkManager.settings.modify.system" ||
         action.id == "org.freedesktop.NetworkManager.network-control" ||
         action.id == "org.freedesktop.NetworkManager.wifi.scan")) {
        return polkit.Result.YES;
    }
});
RULES
  if ! sudo cmp -s "$tmp" "$rules"; then
    sudo install -o root -g polkitd -m 640 "$tmp" "$rules"
    echo "installed $rules"
  fi
  rm -f "$tmp"
}

step_wifi_powersave() {
  say "Wi-Fi power saving off"
  # On 2026-10-07 the console dropped off the home network for over an hour
  # with its screen off: Wi-Fi stayed associated and NetworkManager saw
  # nothing, the Pi still reached out, but nothing on the network could reach
  # it (no ping, ssh or mDNS) until it joined again. The CYW43455's power
  # saving with a mesh router is the likely cause, and a console on mains
  # power gains nothing from it. NetworkManager applies this to every Wi-Fi
  # connection as it comes up; iw turns it off on the one up now.
  # Undo: sudo rm /etc/NetworkManager/conf.d/50-couchmix-wifi-powersave.conf
  local conf=/etc/NetworkManager/conf.d/50-couchmix-wifi-powersave.conf
  local tmp
  tmp=$(mktemp)
  cat > "$tmp" <<CONF
# Made by couchmix-console/pi/setup.sh: no Wi-Fi power saving (2 = disable).
[connection]
wifi.powersave = 2
CONF
  if ! sudo cmp -s "$tmp" "$conf"; then
    sudo install -o root -g root -m 644 "$tmp" "$conf"
    if live; then
      sudo nmcli general reload conf
    fi
    echo "installed $conf"
  fi
  rm -f "$tmp"
  if live; then
    local net iface
    for net in "${CM_SYS_NET:-/sys/class/net}"/*; do
      if [ -d "$net/wireless" ] || [ -d "$net/phy80211" ]; then
        iface=${net##*/}
        sudo iw dev "$iface" set power_save off || true
      fi
    done
  fi
}
