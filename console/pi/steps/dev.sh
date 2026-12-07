# What only a development console gets from setup.sh: restarting the
# services on new code (see lib.sh). Not in the image.

step_restart_services() {
  say "services on the new code"
  # The launcher's install restarts it. The others run the code they started
  # with until they're restarted, so without this a deploy would change
  # nothing in them until the next boot. A game that's running is ended.
  # try-restart leaves a stopped service stopped.
  systemctl --user try-restart couchmix-system.service couchmix-bt.service \
    couchmix-supervisor.service
  sudo systemctl restart couchmix-input.service
  local u
  for u in couchmix-system couchmix-bt couchmix-supervisor; do
    echo "$u: $(systemctl --user is-active "$u.service")"
  done
}
