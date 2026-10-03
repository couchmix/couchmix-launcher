#!/bin/sh
# On the Pi: per-thread wakeups at library rest (no pad) for each candidate,
# then the stand-in back. Run detached, e.g. with systemd-run --user.
for c in a a2 b c; do
  systemctl --user stop couchmix-launcher.service couchmix-launcher-a.service couchmix-launcher-a2.service couchmix-launcher-b.service couchmix-launcher-c.service
  systemctl --user start couchmix-launcher-$c.service
  sleep 20
  python3 "$(dirname "$0")/m4threads.py" couchmix-launcher-$c.service 10
  echo
done
python3 "$(dirname "$0")/m4threads.py" couchmix-input.service 10
sh "$(dirname "$0")/run-pi.sh" restore
