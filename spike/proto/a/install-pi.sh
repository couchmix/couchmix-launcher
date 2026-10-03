#!/bin/sh
# Install slice A (milestone 004) on the Pi. Run there as the console user,
# once the spike is in ~/couchmix-spike (pi/deploy.sh, or rsync spike/):
#
#   sh ~/couchmix-spike/proto/a/install-pi.sh [SLICE_DIR]
#
# SLICE_DIR is where launcher_a.py is (default: this script's directory); it
# needs ../../launcher beside it for osk.py and library_ui.py, as in the repo.
#
# Slice A's runtime is all from Trixie's apt and already on the Pi for the
# stand-in: python3-pygame 2.6.1 (SDL 2.32, SDL_image with WebP) and
# fonts-dejavu-core. The covers are committed WebP files. Nothing is fetched
# from GitHub; apt only runs if one of the two packages is missing. Then the
# two user units go into ~/.config/systemd/user:
#
#   systemctl --user start couchmix-launcher-a.service    # A: software surfaces, dirty rects
#   systemctl --user start couchmix-launcher-a2.service   # A2: _sdl2.video textures
#
# Either one stops the stand-in launcher (Conflicts=), and each stops the
# other. systemctl --user start couchmix-launcher.service brings the
# stand-in back. Both need couchmix-input running for pads; it's in
# couchmix.target since milestone 004's first task.
set -eu
DIR=$(cd "${1:-$(dirname "$0")}" && pwd)
[ -f "$DIR/launcher_a.py" ] || { echo "no launcher_a.py in $DIR" >&2; exit 1; }

need=""
python3 -c 'import pygame' >/dev/null 2>&1 || need="$need python3-pygame"
[ -f /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf ] || need="$need fonts-dejavu-core"
if [ -n "$need" ]; then
  echo "installing:$need"
  sudo apt-get install -y -qq --no-install-recommends $need
fi

# What the slice relies on, checked here rather than found out at the first frame.
PYGAME_HIDE_SUPPORT_PROMPT=1 python3 - "$DIR" <<'EOF'
import os, sys
d = sys.argv[1]
sys.modules["numpy"] = None
import pygame
from pygame._sdl2 import video  # A2
print(f"pygame {pygame.version.ver}, SDL {'.'.join(map(str, pygame.get_sdl_version()))}, "
      f"Python {sys.version.split()[0]}")
covers = os.path.join(d, "covers")
names = sorted(f for f in os.listdir(covers) if f.endswith(".webp"))
assert len(names) == 12, f"expected 12 covers in {covers}, found {len(names)}"
for n in names:
    assert pygame.image.load(os.path.join(covers, n)).get_size() == (512, 512), n
print(f"{len(names)} covers load (WebP)")
lib = os.path.normpath(os.path.join(d, "..", "..", "launcher"))
for f in ("osk.py", "library_ui.py"):
    assert os.path.exists(os.path.join(lib, f)), f"missing {lib}/{f}"
EOF

mkdir -p "$HOME/.config/systemd/user"
for u in couchmix-launcher-a couchmix-launcher-a2; do
  sed "s#%h/couchmix-spike/proto/a#$DIR#" "$DIR/$u.service" > "$HOME/.config/systemd/user/$u.service"
done
systemctl --user daemon-reload
echo "installed couchmix-launcher-a.service and couchmix-launcher-a2.service (from $DIR)"
