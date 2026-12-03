"""Run with COUCHMIX_TEST_CONSOLE_OCI pointing to a built console OCI archive."""
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import unittest
import urllib.request

CONSOLE = Path(__file__).resolve().parents[1] / "console"
ARCHIVE = os.environ.get("COUCHMIX_TEST_CONSOLE_OCI")


@unittest.skipUnless(ARCHIVE and shutil.which("msb") and os.access("/dev/kvm", os.R_OK | os.W_OK),
                     "requires a local msb, KVM and COUCHMIX_TEST_CONSOLE_OCI")
class GuestShutdown(unittest.TestCase):
    def test_direct_stop_closes_ext4_journals(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        catalog = root / "msb"
        env = dict(os.environ, MSB_HOME=str(catalog), MSB_BACKEND="local")
        fixture = root / "fixture"
        fixture.mkdir()
        # Exercise this checkout even when reusing a previous release image.
        for name in ("start", "start-audio", "guest-init"):
            shutil.copy2(CONSOLE / name, fixture / name)
        (fixture / "boot").write_text(
            "set -eu\ncp /fixture/start /fixture/start-audio /home/couch/couchmix-dev/\n"
            "export PATH=/fixture:$PATH\nexec /usr/bin/python3 /fixture/guest-init\n")
        mount = fixture / "mount"
        mount.write_text(
            '#!/bin/sh\nif test -e /dev/shm/fail-checkpoint && test "$1" = -o; then\n'
            '    echo retry >> /fixture/attempts; exit 1\nfi\n'
            'if test -e /dev/shm/fail-checkpoint && test "$2" = ext4; then exit 1; fi\n'
            'exec /usr/bin/mount "$@"\n')
        mount.chmod(0o755)
        (fixture / "writer.py").write_text(
            "import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "with open('/home/couch/couchmix/held.log', 'w') as log:\n"
            "    log.write('persisted'); log.flush(); time.sleep(600)\n")
        ref = "localhost/couchmix-test:shutdown"
        subprocess.run(["msb", "image", "load", "-i", ARCHIVE, "--tag", ref],
                       env=env, timeout=300, check=True)

        def msb(*args, check=True):
            return subprocess.run(["msb", "--local", *args], env=env, timeout=90,
                                  check=check, stdout=subprocess.PIPE, text=True).stdout

        with socket.socket() as pick:
            pick.bind(("127.0.0.1", 0))
            port = pick.getsockname()[1]
        msb("create", ref, "--name", "shutdown", "-m", "2048", "-c", "4",
            "--mount-dir", f"{fixture}:/fixture",
            "--mount-named", "state:/home/couch/couchmix:kind=disk,size=1G",
            "-p", f"127.0.0.1:{port}:5901", "--init", "/bin/sh", "--init-arg", "/fixture/boot")
        self.addCleanup(msb, "remove", "--force", "shutdown", check=False)
        def wait_ready():
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                try:
                    request = urllib.request.Request(f"http://127.0.0.1:{port}/api/stats?ready=1")
                    try:
                        keys = msb("exec", "shutdown", "--", "cat", "/home/couch/couchmix/.viewer-keys", check=False)
                        request.add_header("X-Couchmix-Host", json.loads(keys)["host"])
                    except ValueError:
                        pass  # Older fixture images predate viewer authentication.
                    with urllib.request.urlopen(request, timeout=2):
                        break
                except OSError:
                    time.sleep(.25)
            else:
                self.fail("The simulator did not become ready")

        wait_ready()

        def guest(script):
            return msb("exec", "shutdown", "--", "sh", "-ec", script)

        # The journal may remain dirty if PID 1 simply calls sync and powers
        # off with an open writer. Exercise a survivor of the TERM grace time.
        guest("""su -s /bin/sh couch -c 'nohup python3 /fixture/writer.py </dev/null >/dev/null 2>&1 &'
for i in $(seq 30); do
  grep -q persisted /home/couch/couchmix/held.log 2>/dev/null && exit 0
  sleep .1
done
exit 1""")
        msb("stop", "-t", "30", "shutdown")
        for disk in (catalog / "volumes/state/disk.raw", catalog / "sandboxes/shutdown/upper.ext4"):
            with self.subTest(disk=disk), disk.open("rb") as stream:
                stream.seek(1024)
                superblock = stream.read(1024)
                magic, state = struct.unpack_from("<HH", superblock, 56)
                features = struct.unpack_from("<I", superblock, 96)[0]
                self.assertEqual((magic, state), (0xef53, 1))
                self.assertFalse(features & 4, "ext4 journal requires recovery")
        msb("start", "shutdown")
        wait_ready()
        self.assertEqual(guest("cat /home/couch/couchmix/held.log"), "persisted")
        # Force the ext4 checkpoint mount to fail on every retry. PID 1
        # must still power off under its own deadline after a final sync.
        guest("touch /dev/shm/fail-checkpoint")
        start = time.monotonic()
        msb("stop", "-t", "30", "shutdown")
        self.assertLess(time.monotonic() - start, 25)
        self.assertEqual((fixture / "attempts").read_text().splitlines(), ["retry"] * 5)
