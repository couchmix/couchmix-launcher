"""Exercise the console user's installer RPC on the isolated acceptance VM."""
import json
import os
import socket
import subprocess
import sys
import time

DISK = "/dev/nvme0n1"
HELPER = "/usr/local/libexec/couchmix-install-disk"


def rpc(message):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(15)
        conn.connect(f"/run/user/{os.getuid()}/couchmix-system.sock")
        conn.sendall(json.dumps(message).encode() + b"\n")
        with conn.makefile("rb") as stream:
            for _ in range(64):
                line = stream.readline(1024 * 1024)
                if not line.endswith(b"\n"):
                    break
                reply = json.loads(line)
                if reply.get("reply_to") == message["cmd"]:
                    return reply
    raise RuntimeError("no installer RPC reply")


def install(mode):
    if mode not in ("fresh", "repair", "installed") or os.geteuid() == 0:
        raise ValueError("requires the non-root console user on the disposable acceptance VM")
    serial = subprocess.check_output(["lsblk", "-ndo", "SERIAL", DISK], text=True).strip()
    assert serial == "CMXTEST"
    for _ in range(30):
        try:
            status = rpc({"cmd": "install_status"})["installer"]
            break
        except (ConnectionRefusedError, FileNotFoundError):
            time.sleep(1)
    else:
        raise RuntimeError("console service never accepted an installer request")

    if mode == "installed":
        assert not status["available"] and not status["disks"], status
        assert not rpc({"cmd": "install_start", "target": DISK, "id": "", "confirm": True})["ok"]
        # Also check polkit itself. --list is side-effect-free even if a policy
        # regression erroneously runs the helper on the installed console.
        denied = subprocess.run(["pkexec", "--disable-internal-agent", HELPER, "--list"],
                                capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"})
        assert denied.returncode == 127 and "Not authorized" in denied.stderr, denied
        print("Installed console refused installer RPC and polkit authorization.", flush=True)
        return

    assert subprocess.check_output(["findmnt", "-nro", "SOURCE", "/"], text=True).strip() == "/dev/sda2"
    assert status["available"] and len(status["disks"]) == 1, status
    disk, = status["disks"]
    assert disk["path"] == DISK and (mode != "repair" or disk["repair"]), disk
    result = rpc({"cmd": "install_start", "target": DISK, "id": disk["id"], "confirm": True,
                  "repair": mode == "repair"})
    assert result["ok"], result
    phase = None
    for _ in range(300):
        status = rpc({"cmd": "install_status"})["installer"]
        if status["message"] != phase:
            print(status["message"], flush=True)
            phase = status["message"]
        if status["phase"] == "done":
            return
        if status["phase"] == "error":
            raise RuntimeError(status["message"])
        time.sleep(2)
    raise RuntimeError("installer timed out")


if __name__ == "__main__":
    install(sys.argv[1])
