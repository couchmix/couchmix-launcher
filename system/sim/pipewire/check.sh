#!/bin/sh
# Starts PipeWire and WirePlumber with two null sinks named like the Pi 5's
# HDMI sinks (vc4-hdmi-0 and -1, the second the default), runs check.py
# against them, starts PipeWire again, and runs its second half. See the
# Dockerfile here. Null sinks have no ALSA route: they take a volume only
# once they've played something, so each plays a moment of tone first.
set -e
export XDG_RUNTIME_DIR=/tmp/xdg PYTHONDONTWRITEBYTECODE=1
mkdir -p $XDG_RUNTIME_DIR && chmod 700 $XDG_RUNTIME_DIR
dbus-daemon --session --address=unix:path=$XDG_RUNTIME_DIR/bus --fork --nopidfile > /dev/null
export DBUS_SESSION_BUS_ADDRESS=unix:path=$XDG_RUNTIME_DIR/bus
HERE=$(dirname "$0")
python3 "$HERE/check.py" tone /tmp/tone.wav

start() {
  pipewire > /tmp/pipewire.log 2>&1 &
  sleep 1
  wireplumber > /tmp/wireplumber.log 2>&1 &
  sleep 2
  for n in 0 1; do
    name=alsa_output.platform-$( [ $n = 0 ] && echo 107c701400 || echo 107c706400 ).hdmi.hdmi-stereo
    pw-cli create-node adapter "{ factory.name=support.null-audio-sink node.name=$name
      node.description=\"Built-in Audio Digital Stereo (HDMI $((n + 1)))\" media.class=Audio/Sink
      object.linger=true audio.position=[FL FR] alsa.card_name=vc4-hdmi-$n }" > /dev/null
    sleep 0.3
    pw-play --target "$name" /tmp/tone.wav
  done
  wpctl set-default "$(python3 "$HERE/check.py" id vc4-hdmi-1)"
}

start
python3 "$HERE/check.py" first  # ends by stopping PipeWire
sleep 1
start
python3 "$HERE/check.py" after_restart
