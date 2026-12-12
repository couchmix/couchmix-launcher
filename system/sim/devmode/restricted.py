"""Exercise both SSH grants with real OpenSSH, pairing, PIN checks and the installed agent.

From the repo root, using the same image as run.py:
  docker build -t couchmix-devmode-e2e system/sim/devmode
  python3 system/sim/devmode/restricted.py

Only the throwaway container creates keys and starts sshd. It has loopback
only, no published ports and a read-only checkout.
"""
import hashlib
import json
from pathlib import Path
import runpy
import socket
import subprocess
import time


def service(name, *args):
    path = f"/run/user/1000/{name}.sock"
    proc = subprocess.Popen(["runuser", "-u", "couchmix", "--", "env", "XDG_RUNTIME_DIR=/run/user/1000",
                             "PYTHONPATH=/repo/system", "python3", *args])
    for _ in range(100):
        if proc.poll() is not None:
            raise RuntimeError(f"{name} exited early")
        if Path(path).is_socket():
            break
        time.sleep(.05)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(5)
    sock.connect(path)
    replies = sock.makefile("rb")

    def ask(cmd, **fields):
        sock.sendall((json.dumps(dict(cmd=cmd, **fields)) + "\n").encode())
        for line in replies:
            msg = json.loads(line)
            if msg.get("reply_to") == cmd:
                return msg
        raise RuntimeError(f"{name} disconnected")
    return ask


def exercise():
    from couchmix_system import devhelper

    kit = runpy.run_path("/repo/dev/couchmix-dev")
    home = Path("/home/couchmix")
    (home / "couchmix-console").symlink_to("/repo/console")
    subprocess.run(["install", "-d", "-o", "couchmix", "-g", "couchmix", "-m", "700",
                    "/run/user/1000", home / "couchmix"], check=True)
    for key in ("host", "full", "second", "dev"):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", f"/tmp/{key}"], check=True)
    Path("/run/sshd").mkdir(exist_ok=True)
    Path("/tmp/sshd_config").write_text(devhelper.sshd_text("couchmix") + """
HostKey /tmp/host
ListenAddress 127.0.0.1
Port 22761
UsePAM yes
AcceptEnv COUCHMIX_SOCKET
PidFile /tmp/sshd.pid
Subsystem sftp internal-sftp
""")
    subprocess.run(["/usr/sbin/sshd", "-f", "/tmp/sshd_config"], check=True)
    Path("/tmp/machine-id").write_text("0123456789abcdef" * 2)
    state = Path(devhelper.Paths("/tmp/root").state)
    state.parent.mkdir(parents=True)
    state.write_text('{"on":true}')
    sup = service("couchmix", "/repo/console/supervisor/couchmix_supervisor.py", "--no-scope", "--focus", "none")
    system = service("couchmix-system", "-m", "couchmix_system", "--power-dry-run", "--mdns-publish", "true",
                     "--machine-id", "/tmp/machine-id", "--devmode-root", "/tmp/root", "--devmode-port", "0",
                     "--devmode-host-key", "/tmp/host.pub", "--devmode-helper", devhelper.__file__)
    port = system("devmode")["devmode"]["pair"]["port"]
    assert sup("parental_setup", pin="4123")["ok"]
    for key, access in (("full", "full"), ("second", "development"), ("dev", "development")):
        if key != "full":
            time.sleep(1)  # pairing rate limit
        public = Path(f"/tmp/{key}.pub").read_text().strip()
        pair = kit["pair_exchange"]("127.0.0.1", port, public, "Laptop", access=access)
        prompt = system("devmode")["devmode"]["pair"]["pending"]
        assert prompt["code"] == pair["code"] and prompt["access"] == access
        fp = prompt["fingerprint"]
        target = fp if access == "full" else f'development:{fp}:{prompt["n"]}'
        answer = dict(accept=True, access=access, n=prompt["n"], fingerprint=fp)
        assert system("devmode_pair", **answer)["error"] == "parent_required"
        grant = sup("parental_verify", pin="4123", action="devmode_pair", target=target)
        assert system("devmode_pair", token=grant["token"], **answer)["ok"]
        assert kit["pair_wait"]("127.0.0.1", port, pair["session"], 3)["added"]
    print("PASS full and development pairing with separate PIN grants")

    Path("/tmp/known_hosts").write_text(f'[127.0.0.1]:22761 {pair["host_key"]}\n')

    def ssh(key, *options):
        return ["ssh", "-F", "/dev/null", "-i", f"/tmp/{key}", "-p", "22761", "-oBatchMode=yes",
                "-oUserKnownHostsFile=/tmp/known_hosts", "-oStrictHostKeyChecking=yes", *options,
                "couchmix@127.0.0.1"]

    denied = subprocess.run(ssh("dev", "-N", "-oExitOnForwardFailure=yes", "-R", "0:127.0.0.1:22761"),
                            timeout=5, capture_output=True)
    assert denied.returncode and b"remote port forwarding failed" in denied.stderr, denied.stderr
    tty = subprocess.run(ssh("dev", "-tt"), input=b"", timeout=5, capture_output=True)
    assert b"PTY allocation request failed" in tty.stderr, tty.stderr
    watch = subprocess.Popen(ssh("dev", "-T", "-oSetEnv=COUCHMIX_SOCKET=/tmp/absent") + ["touch /tmp/shell"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def request(op, **fields):
        watch.stdin.write(json.dumps(dict(op=op, id=1, **fields)) + "\n")
        watch.stdin.flush()
        return json.loads(watch.stdout.readline())

    assert request("hello")["access"] == "development"
    assert not Path("/tmp/shell").exists()
    assert request("logs", lines=20)["lines"] == []
    assert not request("sup", msg={"cmd": "parental_disable", "pin": "4123"})["ok"]
    print("PASS only the installed agent runs, with no PTY, forwarding, client environment or PIN commands")

    digest = hashlib.sha256(b"data").hexdigest()
    assert request("begin", slug="demo", files={"demo": [digest, 0o644]})["missing"] == ["demo"]
    watch.stdin.write('{"op":"put","id":2,"path":"demo","size":4}\nd')
    watch.stdin.flush()
    for _ in range(100):
        if any((home / "couchmix/dev").glob(".demo.stage-*/demo")):
            break
        time.sleep(.02)
    else:
        raise RuntimeError("Upload did not reach the staging directory")
    token = sup("parental_verify", pin="4123", action="keys")["token"]
    assert system("development_revoke", fingerprint=fp, token=token)["ok"]
    assert watch.wait(timeout=5) != 0
    assert not (home / "couchmix/dev/demo").exists()
    retry = subprocess.run(ssh("dev", "-T"), input=b"", capture_output=True, timeout=5)
    assert retry.returncode and b"Permission denied" in retry.stderr, retry.stderr
    assert subprocess.check_output(ssh("full") + ["id -un"], timeout=5).strip() == b"couchmix"
    other = subprocess.check_output(ssh("second", "-T"), input=b'{"op":"hello","id":1}\n', timeout=5)
    assert json.loads(other)["access"] == "development"
    print("PASS revocation interrupts a stalled upload and denies reconnects, other grants still work")


if __name__ == "__main__":
    repo = Path(__file__).resolve().parents[3]
    subprocess.run(["docker", "run", "--rm", "--network", "none", "-v", f"{repo}:/repo:ro",
                    "-e", "PYTHONPATH=/repo/system", "-w", "/repo/system/sim/devmode",
                    "couchmix-devmode-e2e", "timeout", "45", "python3", "-u", "-c",
                    "import restricted; restricted.exercise()"], check=True)
