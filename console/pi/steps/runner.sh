step_runner() {
  mkdir -p "$CM"/{dev,meta,saves,steam-covers,results}
  sudo ln -sfnT /usr/games/gamescope /usr/local/bin/gamescope
  sudo install -d /usr/share/couchmix/games/star-haul
  sudo cp -R "$CONSOLE/starter-game/." /usr/share/couchmix/games/star-haul/
}
