#!/usr/bin/env python3
"""Developer mode end to end (milestone 020), in Docker: a household
console (this directory's Dockerfile: systemd, polkit, avahi, SSH off, a
console user who can't sudo) with developer mode installed as an image
would have it (devmode/install.sh), couchmix-system running as that user,
and a second container standing in for the Mac on the same network.

  python3 system/sim/devmode/run.py [--keep]          (from the repo root)

It checks, in order:
  - household: SSH off and disabled, no host keys, no sudo for couchmix;
  - polkit lets couchmix start the helper's on and off units and nothing
    else: not @extras or @boot, not restart, not ssh.service;
  - on, through couchmix-system's socket: sshd up for keys only and only
    couchmix (sshd -T), sudo without a password, the rule checked;
  - a host on the network claiming the console's mDNS name (spoof_mdns.py,
    answering avahi's probes): mdns.py takes avahi's next name, and the
    console stays findable;
  - a code, and couchmix-dev enroll from the other container, finding the
    console over mDNS (avahi, through mdns.py): a wrong code refused; the
    right one with a generated key puts its fingerprint on the TV, the one
    couchmix-dev printed, and nothing is added until Add key (the
    launcher's {"cmd": "devmode_enroll", "accept": true}); Don't add adds
    nothing; ssh in with the key, sudo works, and a password isn't even
    offered; a key in authorized_keys2 isn't taken (sshd reads
    authorized_keys only);
  - the bench's extras installed (iperf3, evtest, the uhid rule, hid-tools
    in ~/couchmix/venv, the user in systemd-journal), from the network;
  - off: no SSH (refused), no keys (authorized_keys2 too), no sudo, no
    extras, /dev/uinput root's alone;
  - recovery: a key on the boot partition, and a restart, turns it on with
    that key, and the file is renamed;
  - a console set up by setup.sh (install.sh --setup-sh): off is refused by
    couchmix-system, and by the helper's own unit when started directly,
    and SSH, sudo and the keys stay.

The key is made for the run in a scratch directory (never committed).
Needs Docker and the network (apt and PyPI, for the extras).
"""

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
sys.path.insert(0, os.path.join(REPO, "system"))
from couchmix_system import devhelper  # noqa: E402
IMAGE = "couchmix-devmode-e2e"
NET = "cm-devmode-e2e"
CONSOLE = "cm-devmode-console"
SOCK = "/run/couchmix-e2e/system.sock"
SSH_OPTS = "-o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=5"
# ssh takes a private key that's its user's alone: a copy, in the container.
KEY = "install -m 600 /keys/id_ed25519 /tmp/k && "

results = []


def sh(*args, check=True, timeout=900, input=None):
    r = subprocess.run(list(args), capture_output=True, text=True, timeout=timeout, input=input)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(args[:4])}... failed ({r.returncode}): {(r.stderr or r.stdout)[-800:]}")
    return r


def dx(cmd, check=True, timeout=900):
    """A shell command in the console, as root."""
    return sh("docker", "exec", CONSOLE, "bash", "-c", cmd, check=check, timeout=timeout)


def as_user(cmd, check=True):
    return dx(f"runuser -u couchmix -- {cmd}", check=check)


def ask(msg):
    """One command to couchmix-system, as the console's user: its reply."""
    r = as_user(f"env PYTHONPATH=/repo/system python3 -m couchmix_system --listen {SOCK} "
                f"--send {shlex.quote(json.dumps(msg))}")
    return json.loads(r.stdout)


def dev_state():
    return ask({"cmd": "devmode"})["devmode"]


def wait_dev(pred, timeout=120, what="the state"):
    deadline = time.monotonic() + timeout
    d = None
    while time.monotonic() < deadline:
        d = dev_state()
        if pred(d):
            return d
        time.sleep(1)
    raise RuntimeError(f"waited {timeout} s for {what}; last: {json.dumps(d)[:600]}")


def mac(cmd, keys, check=True, timeout=120):
    """A shell command on "the Mac": another container on the network."""
    return sh("docker", "run", "--rm", "--network", NET, "-v", f"{REPO}:/repo:ro", "-v", f"{keys}:/keys:ro",
              IMAGE, "bash", "-c", cmd, check=check, timeout=timeout)


def mac_bg(cmd, keys):
    """As mac(), left running: couchmix-dev enroll waits for the TV."""
    return subprocess.Popen(["docker", "run", "--rm", "--network", NET, "-v", f"{REPO}:/repo:ro", "-v",
                             f"{keys}:/keys:ro", IMAGE, "bash", "-c", cmd], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)


def enroll_on_tv(code, keys, key="id_ed25519", accept=True, extra=""):
    """couchmix-dev enroll with the right code: the TV shows a key, which
    is checked against the one sent, and Add key (accept) or Don't add is
    chosen, as the launcher would. (the TV's pending key, the command's
    CompletedProcess)."""
    p = mac_bg(f"python3 /repo/dev/couchmix-dev enroll {code} --key /keys/{key}.pub {extra}", keys)
    pending = None
    try:
        pending = wait_dev(lambda d: (d["enroll"] or {}).get("pending"), 60, "a key on the TV")["enroll"]["pending"]
        r = ask({"cmd": "devmode_enroll", "accept": accept})
        check("the TV's answer taken", r.get("ok"), json.dumps(r))
    finally:
        out, err = p.communicate(timeout=120)
    return pending, subprocess.CompletedProcess(p.args, p.returncode, out, err)


def fingerprint(keys, key="id_ed25519"):
    with open(os.path.join(keys, key + ".pub")) as f:
        return devhelper.parse_key(f.read()).fingerprint()


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(f"{'ok  ' if ok else 'FAIL'} {name}" + (f": {detail}" if detail and not ok else ""), flush=True)
    return ok


def start_system():
    dx("systemctl stop couchmix-system-e2e 2>/dev/null; systemctl reset-failed couchmix-system-e2e 2>/dev/null; "
       "install -d -o couchmix -g couchmix /home/couchmix/couchmix /home/couchmix/couchmix/results; true")
    dx("systemd-run --unit=couchmix-system-e2e --uid=couchmix --gid=couchmix -p RuntimeDirectory=couchmix-e2e "
       "-p RuntimeDirectoryMode=0700 --setenv=PYTHONPATH=/repo/system --setenv=HOME=/home/couchmix "
       f"/usr/bin/python3 -m couchmix_system --listen {SOCK} --socket /run/couchmix-e2e/sup.sock "
       "--results /home/couchmix/couchmix/results --settings /home/couchmix/couchmix/settings.json --power-dry-run")
    for _ in range(100):
        if as_user(f"test -S {SOCK}", check=False).returncode == 0:
            return
        time.sleep(0.2)
    raise RuntimeError("couchmix-system didn't start: " + dx("journalctl -u couchmix-system-e2e -n 30 --no-pager",
                                                            check=False).stdout)


def booted():
    for _ in range(120):
        r = dx("systemctl is-system-running", check=False)
        if r.stdout.strip() in ("running", "degraded"):
            return r.stdout.strip()
        time.sleep(0.5)
    raise RuntimeError("systemd didn't come up")


def can_sudo():
    return as_user("sudo -n true", check=False).returncode == 0


def run(keys):
    print(f"building {IMAGE}", flush=True)
    sh("docker", "build", "-q", "-t", IMAGE, HERE)
    sh("docker", "network", "create", NET)
    sh("docker", "run", "-d", "--name", CONSOLE, "--hostname", "couchmix", "--network", NET, "--privileged",
       "--cgroupns=private", "--tmpfs", "/run", "--tmpfs", "/run/lock", "-v", f"{REPO}:/repo:ro", IMAGE)
    booted()

    # ── household ──
    check("household: SSH disabled", dx("systemctl is-enabled ssh.service", check=False).stdout.strip() == "disabled")
    check("household: SSH not running", dx("systemctl is-active ssh.service", check=False).stdout.strip() != "active")
    check("household: no host keys", dx("ls /etc/ssh/ssh_host_* 2>/dev/null | wc -l").stdout.strip() == "0")
    check("household: couchmix can't sudo", not can_sudo())

    # ── installed, as an image has it ──
    out = dx("sh /repo/system/devmode/install.sh couchmix").stdout
    check("install.sh", "developer mode installed for couchmix" in out, out)
    check("the boot unit enabled", dx("systemctl is-enabled couchmix-devmode-boot.service",
                                      check=False).stdout.strip() == "enabled")
    check("the helper root's own", dx("stat -c '%U %a' /usr/local/libexec/couchmix-devmode").stdout.strip()
          == "root 755")
    check("nothing turned on by installing", not can_sudo()
          and dx("systemctl is-active ssh.service", check=False).stdout.strip() != "active")
    start_system()
    d = dev_state()
    check("couchmix-system: available, off", d["available"] and not d["on"] and d["locked"] is None, json.dumps(d))

    # ── polkit: these two units, start only ──
    for cmd in ("start couchmix-devmode@extras.service", "start couchmix-devmode@boot.service",
                "restart couchmix-devmode@on.service", "start ssh.service", "stop dbus.service",
                "start couchmix-devmode@status.service"):
        r = as_user(f"systemctl --no-ask-password {cmd}", check=False)
        check(f"polkit refuses: systemctl {cmd}", r.returncode != 0 and (
            "authentication" in r.stderr.lower() or "denied" in r.stderr.lower()), r.stderr.strip())
    check("still off after those", not can_sudo())

    # ── on ──
    r = ask({"cmd": "devmode", "on": True})
    check("on asked", r.get("ok"), json.dumps(r))
    d = wait_dev(lambda d: d["on"] and not d["busy"], 120, "on")
    check("on: no error", d["error"] is None, json.dumps(d))
    check("on: ssh running and enabled", dx("systemctl is-active ssh.service").stdout.strip() == "active"
          and dx("systemctl is-enabled ssh.service").stdout.strip() == "enabled")
    conf = dx("sshd -T -C user=couchmix,host=x,addr=10.0.0.1").stdout.lower()
    check("on: sshd keys only", "passwordauthentication no" in conf and "kbdinteractiveauthentication no" in conf
          and "authenticationmethods publickey" in conf, conf[:300])
    check("on: sshd couchmix only", "allowusers couchmix" in conf and "permitrootlogin no" in conf)
    check("on: sudo without a password", can_sudo())
    check("on: the rule 0440 and visudo's", dx("stat -c %a /etc/sudoers.d/couchmix-dev").stdout.strip() == "440"
          and dx("visudo -c", check=False).returncode == 0)

    # ── someone else on the network claims the console's mDNS name ──
    spoof = sh("docker", "run", "-d", "--network", NET, "-v", f"{REPO}:/repo:ro", IMAGE, "bash", "-c",
               "python3 /repo/system/sim/devmode/spoof_mdns.py $(hostname -I | cut -d' ' -f1) 40").stdout.strip()
    time.sleep(1)
    r = ask({"cmd": "devmode_enroll", "start": True})
    check("a code asked for, with the name claimed", r.get("ok"), json.dumps(r))
    wait_dev(lambda d: (d["enroll"] or {}).get("code"), 10, "a code")
    time.sleep(6)  # avahi probes, hears the other, and mdns.py takes the next name
    found = mac("python3 -c \"import importlib.machinery as m, importlib.util as u, json; "
                "l = m.SourceFileLoader('cd', '/repo/dev/couchmix-dev'); s = u.spec_from_loader('cd', l); "
                "cd = u.module_from_spec(s); l.exec_module(cd); "
                "print(json.dumps(sorted(t['name'] + ' ' + t['host'] for t in cd.browse(seconds=3))))\"", keys,
                check=False)
    names = json.loads(found.stdout or "[]") if found.returncode == 0 else []
    check("mDNS: the console under avahi's next name, the other host under its own",
          "couchmix on couchmix #2 couchmix.local" in names and "couchmix on couchmix spoof.local" in names,
          found.stdout + found.stderr)
    d = dev_state()
    check("the state says advertised (mdns.py still has it out)", d["enroll"]["advertised"], json.dumps(d["enroll"]))
    r = mac(f"python3 /repo/dev/couchmix-dev enroll 000000 --key /keys/id_ed25519.pub", keys, check=False)
    check("couchmix-dev sees two and asks which", r.returncode == 1 and "more than one console" in r.stderr,
          r.stdout + r.stderr)
    sh("docker", "logs", spoof, check=False)
    sh("docker", "rm", "-f", spoof, check=False)
    ask({"cmd": "devmode_enroll", "stop": True})
    time.sleep(1)

    # ── a key with the code, from "the Mac", found over mDNS ──
    r = ask({"cmd": "devmode_enroll", "start": True})
    check("a code asked for", r.get("ok"), json.dumps(r))
    e = wait_dev(lambda d: (d["enroll"] or {}).get("code"), 10, "a code")["enroll"]
    code = e["code"]
    time.sleep(1.5)  # mdns.py has its record in
    wrong = f"{(int(code) + 1) % 1000000:06d}"
    r = mac(f"python3 /repo/dev/couchmix-dev enroll {wrong} --key /keys/id_ed25519.pub", keys, check=False)
    check("enroll: a wrong code refused", r.returncode == 1 and "2 tries left" in r.stderr, r.stdout + r.stderr)
    check("enroll: found over mDNS", "sending id_ed25519.pub (" in r.stdout and ") to couchmix.local" in r.stdout,
          r.stdout + r.stderr)
    time.sleep(1.1)
    # The right code, but Don't add on the TV: nothing added, the code spent.
    pending, r = enroll_on_tv(f"'{code[:3]} {code[3:]}'", keys, accept=False)
    check("enroll: the TV shows the key sent, as couchmix-dev printed it",
          pending and pending["fingerprint"] == fingerprint(keys) and fingerprint(keys) in r.stdout,
          json.dumps(pending) + r.stdout)
    check("enroll: Don't add adds nothing", r.returncode == 1 and "wasn't added on the TV" in r.stderr
          and dx("test -e /home/couchmix/.ssh/authorized_keys", check=False).returncode != 0, r.stdout + r.stderr)
    check("enroll: and the code's spent", (dev_state()["enroll"] or {}).get("ended") == "declined")
    r = ask({"cmd": "devmode_enroll", "start": True})
    code = wait_dev(lambda d: (d["enroll"] or {}).get("code"), 10, "a code")["enroll"]["code"]
    time.sleep(1.5)
    pending, r = enroll_on_tv(code, keys)
    check("enroll: Add key on the TV takes the key", r.returncode == 0 and "ssh couchmix@couchmix.local" in r.stdout,
          r.stdout + r.stderr)
    with open(os.path.join(keys, "id_ed25519.pub")) as f:
        pub = f.read().strip()
    got = dx("cat /home/couchmix/.ssh/authorized_keys").stdout
    check("enroll: authorized_keys has that key, and only it", got == pub + "\n", got)
    check("enroll: the code's gone", (dev_state()["enroll"] or {}).get("ended") == "enrolled")
    r = mac(f"python3 /repo/dev/couchmix-dev enroll {code} --key /keys/id_ed25519.pub --host couchmix", keys,
            check=False)
    check("enroll: the code doesn't work twice", r.returncode == 1, r.stdout + r.stderr)
    ip = dx("hostname -I").stdout.split()[0]
    r = mac(f"{KEY}ssh {SSH_OPTS} -i /tmp/k couchmix@{ip} sudo -n id -u", keys, check=False)
    check("ssh in with the key, and sudo", r.returncode == 0 and r.stdout.strip() == "0", r.stdout + r.stderr)
    r = mac(f"ssh {SSH_OPTS} -o PubkeyAuthentication=no -o PreferredAuthentications=password,keyboard-interactive "
            f"couchmix@{ip} true", keys, check=False)
    check("no password offered", r.returncode != 0 and "permission denied (publickey)" in r.stderr.lower(), r.stderr)
    r = mac(f"{KEY}ssh {SSH_OPTS} -i /tmp/k root@{ip} true", keys, check=False)
    check("not root", r.returncode != 0, r.stderr)
    # A key in authorized_keys2 (OpenSSH's default reads it too): not taken.
    with open(os.path.join(keys, "id2.pub")) as f:
        sh("docker", "exec", "-i", CONSOLE, "runuser", "-u", "couchmix", "--", "sh", "-c",
           "cat > /home/couchmix/.ssh/authorized_keys2", input=f.read())
    conf = dx("sshd -T -C user=couchmix,host=x,addr=10.0.0.1").stdout.lower()
    check("sshd reads authorized_keys only", "authorizedkeysfile .ssh/authorized_keys\n" in conf,
          [l for l in conf.splitlines() if "authorizedkeys" in l])
    r = mac(f"install -m 600 /keys/id2 /tmp/k2 && ssh {SSH_OPTS} -i /tmp/k2 couchmix@{ip} true", keys, check=False)
    check("a key in authorized_keys2 doesn't get in", r.returncode != 0, r.stderr)

    # ── the bench's extras ──
    d = wait_dev(lambda d: d["extras"] in ("installed", "failed"), 600, "the extras")
    check("extras installed", d["extras"] == "installed", d.get("extras_error") or "")
    check("extras: iperf3 and evtest", dx("dpkg -s iperf3 evtest >/dev/null", check=False).returncode == 0)
    check("extras: the uhid rule", dx("test -f /etc/udev/rules.d/60-couchmix-uhid.rules", check=False).returncode == 0)
    check("extras: hid-tools in ~/couchmix/venv",
          as_user("/home/couchmix/couchmix/venv/bin/python -c 'import hidtools'", check=False).returncode == 0)
    check("extras: the user in systemd-journal", "systemd-journal" in dx("id -nG couchmix").stdout.split())
    r = as_user("journalctl -b -n 3 --no-pager", check=False)
    check("extras: the user reads the journal", r.returncode == 0 and "insufficient permissions" not in r.stderr,
          r.stderr)

    # ── off ──
    r = ask({"cmd": "devmode", "on": False})
    check("off asked", r.get("ok"), json.dumps(r))
    d = wait_dev(lambda d: not d["on"] and not d["busy"], 300, "off")
    check("off: no error", d["error"] is None, json.dumps(d))
    check("off: ssh stopped and disabled", dx("systemctl is-active ssh.service", check=False).stdout.strip() != "active"
          and dx("systemctl is-enabled ssh.service", check=False).stdout.strip() == "disabled")
    r = mac(f"{KEY}ssh {SSH_OPTS} -i /tmp/k couchmix@{ip} true", keys, check=False)
    check("off: ssh refused", r.returncode != 0 and "refused" in r.stderr.lower(), r.stderr)
    check("off: no keys", dx("test -e /home/couchmix/.ssh/authorized_keys", check=False).returncode != 0
          and dx("test -e /home/couchmix/.ssh/authorized_keys2", check=False).returncode != 0)
    check("off: not in systemd-journal", "systemd-journal" not in dx("id -nG couchmix").stdout.split())
    node = dx("stat -c '%u %g %a' /dev/uinput 2>/dev/null", check=False).stdout.strip()
    check("off: /dev/uinput root's alone", node in ("", "0 0 600"), node)
    check("off: no sudo", not can_sudo())
    check("off: no rule, no drop-in", dx("ls /etc/sudoers.d/couchmix-dev /etc/ssh/sshd_config.d/00-couchmix-dev.conf "
                                         "2>/dev/null | wc -l").stdout.strip() == "0")
    check("off: no extras", dx("dpkg -s iperf3 >/dev/null 2>&1", check=False).returncode != 0
          and dx("dpkg -s evtest >/dev/null 2>&1", check=False).returncode != 0
          and dx("test -e /etc/udev/rules.d/60-couchmix-uhid.rules", check=False).returncode != 0
          and dx("test -e /home/couchmix/couchmix/venv", check=False).returncode != 0)
    check("off: enrolling refused", ask({"cmd": "devmode_enroll", "start": True}).get("error") == "not_on")

    # ── recovery: a key on the boot partition, at boot ──
    with open(os.path.join(keys, "id_ed25519.pub")) as f:
        sh("docker", "exec", "-i", CONSOLE, "sh", "-c", "cat > /boot/firmware/couchmix-dev.pub", input=f.read())
    sh("docker", "restart", CONSOLE)
    booted()
    for _ in range(60):
        if dx("systemctl is-active ssh.service", check=False).stdout.strip() == "active":
            break
        time.sleep(0.5)
    check("recovery: the file renamed", dx("ls /boot/firmware").stdout.split() == ["couchmix-dev.pub.used"],
          dx("ls /boot/firmware").stdout)
    ip = dx("hostname -I").stdout.split()[0]
    r = mac(f"{KEY}ssh {SSH_OPTS} -i /tmp/k couchmix@{ip} sudo -n id -u", keys, check=False)
    check("recovery: ssh with that key, and sudo", r.returncode == 0 and r.stdout.strip() == "0", r.stdout + r.stderr)
    start_system()
    d = dev_state()
    check("recovery: on, how=boot", d["on"] and d["how"] == "boot", json.dumps(d))

    # ── a console set up by setup.sh: it stays on ──
    dx("sh /repo/system/devmode/install.sh couchmix --setup-sh")
    d = dev_state()
    check("setup.sh: locked", d["on"] and d["locked"] == "setup.sh", json.dumps(d))
    r = ask({"cmd": "devmode", "on": False})
    check("setup.sh: couchmix-system refuses off", r == {"ok": False, "error": "locked", "reply_to": "devmode"},
          json.dumps(r))
    r = as_user("systemctl --no-ask-password start couchmix-devmode@off.service", check=False)
    log = dx("journalctl -u couchmix-devmode@off.service -n 5 --no-pager", check=False).stdout
    check("setup.sh: the helper's own unit refuses off", r.returncode != 0 and "refused" in log, log)
    check("setup.sh: SSH, sudo and the key stay",
          dx("systemctl is-active ssh.service", check=False).stdout.strip() == "active" and can_sudo()
          and dx("test -s /home/couchmix/.ssh/authorized_keys", check=False).returncode == 0)
    r = mac(f"{KEY}ssh {SSH_OPTS} -i /tmp/k couchmix@{ip} true", keys, check=False)
    check("setup.sh: still in over ssh", r.returncode == 0, r.stderr)


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--keep", action="store_true", help="leave the containers and network up")
    p.add_argument("--scratch", help="where the run's key is made (default: a new temporary directory)")
    args = p.parse_args()
    keys = tempfile.mkdtemp(prefix="cm-devmode-keys-", dir=args.scratch)
    sh("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "e2e@devmode", "-f", os.path.join(keys, "id_ed25519"))
    sh("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "keys2@devmode", "-f", os.path.join(keys, "id2"))
    os.chmod(keys, 0o755)
    for c in ("rm", "-f", CONSOLE), ("network", "rm", NET):
        sh("docker", *c, check=False)
    err = None
    try:
        run(keys)
    except Exception as e:  # noqa: BLE001
        err = e
        print(f"stopped: {e}", flush=True)
        print(dx("journalctl -u 'couchmix-devmode*' -u couchmix-system-e2e -n 60 --no-pager", check=False).stdout)
    finally:
        if not args.keep:
            sh("docker", "rm", "-f", CONSOLE, check=False)
            sh("docker", "network", "rm", NET, check=False)
            shutil.rmtree(keys, ignore_errors=True)
    failed = [n for n, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failed)} of {len(results)} checks passed" + (f"; failed: {failed}" if failed else ""))
    return 1 if failed or err else 0


if __name__ == "__main__":
    sys.exit(main())
