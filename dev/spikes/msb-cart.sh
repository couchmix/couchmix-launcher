#!/usr/bin/env bash
# Linux amd64/arm64 Milestone 0 spike. Run from a checkout with msb 0.8.4 on PATH.
# The guest downloads Debian packages. The optional browser gamepad check
# forwards a guest viewer on one ephemeral host loopback port.
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
name="cmx-cart-spike-$(cat /proc/sys/kernel/random/uuid)"
case $(uname -m) in
  x86_64) digest=1c2fd3096624441883bc13fd646c376664b3ee8a990fde0f6246e567349512e9; cpus=4; memory=4G ;;
  aarch64) digest=65d15c0ac2dd6639a130a05ffaf36b9d60697ef8d07125d79aecaaa9871bc97b; cpus=1; memory=640M ;;
  *) echo "This spike requires Linux amd64 or arm64." >&2; exit 2 ;;
esac
viewer=${COUCHMIX_SPIKE_VIEWER_PADS:-0}
ports=()
fixture=$(mktemp -d)
trap 'rm -rf -- "$fixture"' EXIT
if [[ $viewer == 1 ]]; then
  port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
  ports=(-p "127.0.0.1:$port:15901")
  if [[ $(uname -m) == x86_64 ]]; then
    emulator=${COUCHMIX_SPIKE_QEMU:-$fixture/qemu-aarch64}
    if [[ -z ${COUCHMIX_SPIKE_QEMU:-} ]]; then
      "$repo/dev/console/qemu/build-game-emulator" "$emulator"
    fi
  fi
fi
msb --local create "debian@sha256:$digest" --name "$name" -c "$cpus" -m "$memory" -v "$repo:/repo:ro" "${ports[@]}" \
  --init /bin/sh --init-arg -c --init-arg \
  'while [ ! -x /usr/local/bin/couchmix-init ]; do sleep 0.1; done; exec /usr/local/bin/couchmix-init'
trap 'msb --local remove --force "$name"; rm -rf -- "$fixture"' EXIT

if [[ $viewer == 1 && $(uname -m) == x86_64 ]]; then
  msb --local exec --stream "$name" -- sh -ec 'mkdir -p /usr/local/libexec/couchmix-qemu
    cat > /usr/local/libexec/couchmix-qemu/aarch64-binfmt-P
    chmod 755 /usr/local/libexec/couchmix-qemu/aarch64-binfmt-P' < "$emulator"
fi

msb --local exec --stream -e VIEWER_PADS="$viewer" "$name" -- bash -se <<'SETUP'
uname -a
arch=$(dpkg --print-architecture)
case "$arch" in
  amd64)
    dpkg --add-architecture arm64
    tools=(qemu-user-static qemu-user-binfmt gcc-aarch64-linux-gnu libc6-dev-arm64-cross)
    compiler=aarch64-linux-gnu-gcc
    readelf=aarch64-linux-gnu-readelf ;;
  arm64)
    tools=(gcc libc6-dev)
    compiler=gcc
    readelf=readelf ;;
  *) exit 2 ;;
esac
if [[ $VIEWER_PADS == 1 ]]; then tools+=(udev novnc python3-aiohttp); fi
apt-get update -qq
source /repo/console/pi/steps/packages.sh
mapfile -t qt < <(grep -E '^[a-z0-9]' /repo/launcher/packages.txt)
DEBIAN_FRONTEND=noninteractive apt-get install -qq -y --no-install-recommends \
  "${PKGS_RUNTIME[@]/%/:arm64}" "${qt[@]}" "libsdl2-2.0-0:$arch" labwc wlr-randr \
  wlrctl wtype wayvnc grim tini python3-seccomp python3-dbus-fast bubblewrap dbus-daemon \
  pipewire pipewire-bin pipewire-pulse wireplumber \
  "${tools[@]}" procps
dpkg-query -W bubblewrap labwc libsdl3-0:arm64
unshare -Urmpf --mount-proc true
ls -l /dev/uinput
python3 - <<'PY'
from evdev import InputDevice, UInput, ecodes as e

with UInput({e.EV_KEY: [e.BTN_SOUTH]}, name="couchmix-m0-pad") as pad:
    dev = InputDevice(pad.device.path)
    try:
        pad.write(e.EV_KEY, e.BTN_SOUTH, 1)
        pad.syn()
        button = dev.read_one()
        assert button and (button.type, button.code, button.value) == (e.EV_KEY, e.BTN_SOUTH, 1), button
        print("uinput button", dev.path, button)
    finally:
        dev.close()
PY

useradd -m couch
if [[ $VIEWER_PADS == 1 ]]; then
  usermod -aG input couch
  install -D -m 755 /repo/console/pi/udev/couchmix-pad-node /usr/local/libexec/couchmix-pad-node
  install -m 644 /repo/console/pi/udev/71-couchmix-pads.rules /etc/udev/rules.d/
  echo 'KERNEL=="uinput", GROUP="input", MODE="0660"' > /etc/udev/rules.d/60-couchmix-uinput.rules
  cat > /usr/local/bin/couchmix-init-input <<'INPUT'
#!/bin/sh
set -eu
install -d -g input -m 2755 /dev/couchmix-pads
/usr/lib/systemd/systemd-udevd --daemon --resolve-names=early
udevadm trigger --action=add --subsystem-match=misc --sysname-match=uinput
udevadm settle --timeout=5
INPUT
  chmod 755 /usr/local/bin/couchmix-init-input
  if [[ $arch == amd64 ]]; then
    sed -i 's@/usr/libexec/qemu-binfmt/aarch64-binfmt-P@/usr/local/libexec/couchmix-qemu/aarch64-binfmt-P@' \
        /usr/lib/binfmt.d/qemu-aarch64.conf
    if [[ -f /proc/sys/fs/binfmt_misc/qemu-aarch64 ]]; then
      echo -1 > /proc/sys/fs/binfmt_misc/qemu-aarch64
    fi
    "$compiler" -O2 -Wall -Werror /repo/dev/spikes/check-evdev.c -o /usr/local/bin/check-evdev
  fi
fi
cd /home/couch
ln -s /repo/console couchmix-console
ln -s /repo/system couchmix-system
ln -s /repo/launcher couchmix-launcher
ln -s /repo/dev/console couchmix-dev
install -d -o couch -g couch .config .config/labwc couchmix couchmix/carts couchmix/results
cp /repo/dev/console/rc.xml /repo/console/pi/labwc/environment .config/labwc/
cp /repo/console/carts/out/{hello_sdl3,probe}.cmx{,.json} couchmix/carts/
sha256sum couchmix/carts/hello_sdl3.cmx
cd /repo/console/runner
install -d /usr/local/lib/couchmix
"$compiler" -O2 -fPIC -fvisibility=hidden -shared shim.c shim_pulse.c \
  -ldl -lpthread -o /usr/local/lib/couchmix/couchmix-shim.so
"$readelf" -h /usr/local/lib/couchmix/couchmix-shim.so | grep Machine
cat shim.c shim_pulse.c shim_pulse.h Makefile | sha256sum | cut -d' ' -f1 > /home/couch/couchmix-runner.stamp
cat > /usr/local/bin/couchmix-init.tmp <<'INIT'
#!/usr/bin/python3
import ctypes
import os
import pwd
import signal
import subprocess
import time

RB_POWER_OFF = 0x4321fedc
MS_RDONLY = 1
MS_REMOUNT = 32
libc = ctypes.CDLL(None, use_errno=True)
stopping = False

def on_term(signum, frame):
    global stopping
    stopping = True

signal.signal(signal.SIGTERM, on_term)

if os.path.exists("/usr/local/bin/couchmix-init-input"):
    subprocess.run(["/usr/local/bin/couchmix-init-input"], check=True)

if os.uname().machine == "x86_64":
    if not os.path.ismount("/proc/sys/fs/binfmt_misc"):
        subprocess.run(["mount", "-t", "binfmt_misc", "binfmt_misc", "/proc/sys/fs/binfmt_misc"], check=True)
    if not os.path.exists("/proc/sys/fs/binfmt_misc/qemu-aarch64"):
        with open("/usr/lib/binfmt.d/qemu-aarch64.conf", "rb") as src, \
             open("/proc/sys/fs/binfmt_misc/register", "wb") as dst:
            dst.write(src.read())

pw = pwd.getpwnam("couch")
env = {
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    "HOME": pw.pw_dir,
    "USER": pw.pw_name,
    "LOGNAME": pw.pw_name,
    "COUCHMIX_TEST_FSYNC_GATE": "/tmp/xdg/probe-sync-held",
}
child = subprocess.Popen(
    ["/home/couch/couchmix-dev/start"],
    cwd=pw.pw_dir,
    env=env,
    user=pw.pw_uid,
    group=pw.pw_gid,
    extra_groups=os.getgrouplist(pw.pw_name, pw.pw_gid),
    start_new_session=True,
)
child_exited = False

def reap():
    global child_exited
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
            if pid <= 0:
                break
            if pid == child.pid:
                child_exited = True
        except ChildProcessError:
            break

def live_user_pids(uid):
    pids = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid == 1:
            continue
        try:
            if os.stat(f"/proc/{pid}").st_uid != uid:
                continue
            stat = open(f"/proc/{pid}/stat").read()
        except OSError:
            continue
        rparen = stat.rfind(")")
        state = stat[rparen + 2 : rparen + 3] if rparen != -1 else ""
        if state != "Z":
            pids.append(pid)
    return pids

while not stopping and not child_exited:
    reap()
    time.sleep(0.05)

if not child_exited:
    try:
        os.kill(child.pid, signal.SIGTERM)
    except ProcessLookupError:
        child_exited = True

# Exercise a genuine deferred save: the supervisor's usual five-second
# wait elapses before the simulated slow disk releases its fsyncs.
gate = env["COUCHMIX_TEST_FSYNC_GATE"]
release_at = time.monotonic() + 7.5
while not child_exited:
    reap()
    if os.path.exists(gate) and time.monotonic() >= release_at:
        os.unlink(gate)
    time.sleep(0.05)

# The console entrypoint has confirmed the supervisor finished. Only now
# bound the teardown of unrelated or leftover processes.
deadline = time.monotonic() + 2.0
while time.monotonic() < deadline:
    reap()
    if not live_user_pids(pw.pw_uid):
        break
    time.sleep(0.05)

for pid in live_user_pids(pw.pw_uid):
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
reap()

libc.sync()
libc.mount(None, b"/", None, MS_REMOUNT | MS_RDONLY, None)
libc.sync()
libc.reboot(RB_POWER_OFF)
time.sleep(60)
INIT
chmod 0755 /usr/local/bin/couchmix-init.tmp
mv /usr/local/bin/couchmix-init.tmp /usr/local/bin/couchmix-init
SETUP

if [[ $viewer == 1 ]]; then
  msb --local exec -d --user couch -e XDG_RUNTIME_DIR=/tmp/xdg "$name" -- \
      python3 /repo/dev/console/viewer_server.py --listen 0.0.0.0 --port 15901 --rfb-port 5902
  python3 "$repo/dev/spikes/viewer-gamepad.py" "$name" "$port"
fi

msb --local exec --stream --user couch "$name" -- python3 - <<'PY'
import json
from pathlib import Path
from platform import machine
import socket
import time
from zipfile import ZipFile

state = Path("/home/couch/couchmix/results")
sock = Path("/tmp/xdg/couchmix.sock")
deadline = time.monotonic() + 30
while not sock.exists() and time.monotonic() < deadline:
    time.sleep(.1)
assert sock.exists(), "supervisor socket never appeared under --init"
pid1_cmdline = Path("/proc/1/cmdline").read_bytes().decode("utf-8", "replace")
print("PID 1 cmdline:", pid1_cmdline.replace("\0", " ").strip())
assert "/usr/local/bin/couchmix-init" in pid1_cmdline

with socket.socket(socket.AF_UNIX) as conn:
    conn.settimeout(30)
    conn.connect(str(sock))
    with conn.makefile("rw") as stream:
        def call(cmd, **args):
            stream.write(json.dumps({"cmd": cmd, **args}) + "\n")
            stream.flush()
            for line in stream:
                reply = json.loads(line)
                if reply.get("reply_to") == cmd:
                    assert reply.get("ok"), reply
                    return reply
            raise RuntimeError("supervisor closed the socket")

        def wait_state(expected, timeout=15):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                cur = call("status")["state"]
                if cur == expected:
                    return
                time.sleep(.1)
            raise RuntimeError(f"cart stayed {cur} waiting for {expected}")

        call("prepare_dev_cart", cart="hello_sdl3.cmx")
        call("launch", cart="hello_sdl3.cmx")
        time.sleep(12)
        status = call("status")
        assert status["state"] == "running", status
        print("drawn", status["drawn"])
        # The supervisor records the guest game's pid separately from bwrap.
        records = [json.loads(line) for line in (state / "events.jsonl").read_text().splitlines()]
        game = next(r["game_pid"] for r in reversed(records) if r["kind"] == "game_pid")
        process = Path("/proc") / str(game)
        fields = dict(line.split(":", 1) for line in (process / "status").read_text().splitlines())
        print("NSpid", fields["NSpid"], "Seccomp", fields["Seccomp"])
        assert len(fields["NSpid"].split()) >= 2 and fields["Seccomp"].strip() == "2"
        if machine() == "x86_64":
            assert "qemu" in (process / "cmdline").read_bytes().split(b"\0")[0].decode()
        else:
            executable = process / "exe"
            with ZipFile(state.parent / "carts/hello_sdl3.cmx") as cart:
                assert executable.read_bytes() == cart.read("bin/hello_sdl3")
            print("Native game executable matches cart:", executable.readlink())
        maps = (process / "maps").read_text()
        assert "/run/couchmix/couchmix-shim.so" in maps
        call("quit")
        wait_state("idle")

        # Launch probe.cmx and leave it actively running: direct `msb stop` must
        # trigger PID 1 -> start -> supervisor quit -> probe.sav -> sync -> poweroff.
        call("prepare_dev_cart", cart="probe.cmx")
        call("launch", cart="probe.cmx")
        wait_state("running")
        time.sleep(1.0)
        probe_status = call("status")
        assert probe_status["state"] == "running", probe_status
        Path("/tmp/xdg/probe-sync-held").touch()
        print("probe live before direct msb stop:", probe_status["state"], "drawn", probe_status.get("drawn"))

log = next((state / "runs").glob("*-hello_sdl3.log")).read_text()
assert "hello_sdl3: quit frame=" in log, log[-2000:]
lines = next((state / "runs").glob("*-hello_sdl3.frames")).read_text().splitlines()
first_frame, first_us = map(int, lines[0].split())
last_frame, last_us = map(int, lines[-1].split())
print("first", lines[0], "last", lines[-1], "FPS", (last_frame-first_frame)*1_000_000/(last_us-first_us))
PY

# Direct `msb stop` while probe.cmx is live (no explicit supervisor quit, no msb signal/wait).
if [[ ${COUCHMIX_SPIKE_SHORT_TIMEOUT:-0} == 1 ]]; then
  # A client can give up waiting while the guest continues its save.
  if output=$(msb --local stop -t 1 "$name" 2>&1); then
    echo "stop -t 1 unexpectedly reported success during the held fsync" >&2
    exit 1
  fi
  echo "$output"
  grep -qi "no kill was requested" <<<"$output"
fi
msb --local stop -t 30 "$name"
msb --local start "$name"

# Confirm that probe.cmx quit cleanly, wrote probe.sav, synced it, and survived VM restart.
msb --local exec --stream --user couch "$name" -- python3 - <<'PY'
import hashlib
import json
from pathlib import Path
import socket
import struct
import time

state = Path("/home/couch/couchmix/results")
save = Path("/home/couch/couchmix/saves/default/dev-probe/probe.sav")
assert save.exists(), "probe.sav missing after direct msb stop + restart"
data = save.read_bytes()
magic, count = struct.unpack("<II", data)
assert magic == 0x5A5EDA7A and count > 0, (hex(magic), count)
digest = hashlib.sha256(data).hexdigest()
print("Recovered probe.sav after direct msb stop: count=", count, "sha256=", digest)

records = [json.loads(line) for line in (state / "events.jsonl").read_text().splitlines()]
probe_term = [r for r in records if r.get("kind") == "terminated" and r.get("cart") == "probe.cmx"]
probe_sync = [r for r in records if r.get("kind") == "save_synced" and r.get("cart") == "probe.cmx"]
probe_late = [r for r in records if r.get("kind") == "save_sync_late" and r.get("cart") == "probe.cmx"]
assert probe_term and probe_term[-1].get("reason") == "quit", probe_term
assert probe_sync, "missing save_synced event for probe.cmx"
assert probe_late and probe_late[-1]["t"] <= probe_term[-1]["t"] < probe_sync[-1]["t"], (
    probe_late, probe_term, probe_sync)
print("Probe events:", probe_late[-1], probe_term[-1], probe_sync[-1])

# Confirm the console stack auto-booted cleanly under --init after msb start.
sock = Path("/tmp/xdg/couchmix.sock")
deadline = time.monotonic() + 30
with socket.socket(socket.AF_UNIX) as conn:
    conn.settimeout(10)
    # The previous guest's socket inode can survive a reboot. Wait for the
    # fresh supervisor to accept a connection before checking its state.
    while True:
        try:
            conn.connect(str(sock))
            break
        except (ConnectionRefusedError, FileNotFoundError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(.1)
    with conn.makefile("rw") as stream:
        stream.write(json.dumps({"cmd": "status"}) + "\n")
        stream.flush()
        for line in stream:
            reply = json.loads(line)
            if reply.get("reply_to") == "status":
                assert reply.get("ok") and reply.get("state") == "idle", reply
                print("Post-restart supervisor status:", reply["state"])
                break
PY

# Second direct stop + start to confirm byte-exact save durability across another reboot.
save=/home/couch/couchmix/saves/default/dev-probe/probe.sav
before=$(msb --local exec --no-stdin "$name" -- sha256sum "$save")
msb --local stop -t 30 "$name"
msb --local start "$name"
after=$(msb --local exec --no-stdin "$name" -- sha256sum "$save")
test "$before" = "$after"
printf 'Save after second restart: %s\n' "$after"
