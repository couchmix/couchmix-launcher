#!/usr/bin/env python3
"""Developer mode end to end, in Docker: a household
console (this directory's Dockerfile: systemd, polkit, avahi, SSH off, a
console user who can't sudo) with developer mode installed as an image
would have it (devmode/install.sh), couchmix-system running as that user,
and a second container standing in for the Mac on the same network.

  python3 system/sim/devmode/run.py [--keep]          (from the repo root)

It checks, in order:
  - household: SSH off and disabled, no host keys, no sudo for couchmix;
  - polkit lets couchmix start the helper's on and off units and nothing
    else: not @boot, not restart, not ssh.service;
  - on by default: a restart with no state turns it on (how "default",
    SSH, no sudo, no extras); off from couchmix-system, and a restart
    leaves it off;
  - on, through couchmix-system's socket: sshd up for keys only and only
    couchmix (sshd -T), and still no sudo: system access never comes from
    the TV;
  - the always-on record: couchmix-dev find, from the other container,
    sees _couchmix._tcp with the console's id and state=dev, ready to pair;
  - a host on the network claiming the record's name and the console's id
    (spoof_mdns.py, answering avahi's probes): mdns.py takes avahi's next
    name, find says one id from two machines (verify), and pair won't pick;
  - pairing from the other container: pair puts a prompt and a code on the
    TV; a wrong --code is refused by couchmix-dev and pins nothing; Don't
    allow on the TV (the launcher's {"cmd": "devmode_pair", "accept":
    false}) adds nothing and takes the pin away; the right code and Allow
    add that key, and only it; ssh in with the pinned host key (as the
    user, no sudo), and a password isn't even offered; a key in
    authorized_keys2 isn't taken (sshd reads authorized_keys only);
  - revoking a key ends its active SSH session and prevents reconnects
    while another key still works;
  - no extras (they're system access's);
  - off: no SSH (refused), no keys (authorized_keys2 too), no sudo, no
    extras, the pairing port closed and the record saying state=off;
  - recovery and system access: a key and an empty couchmix-system-dev on
    the boot partition, and a restart, turn it on with that key, sudo
    without a password (the rule checked) and the extras (the reboot
    fallback's dry run, the user in systemd-journal), and both files are
    renamed; couchmix-system says system access is on, from the card;
  - pairing from the card: a couchmix-dev.secret on the boot partition,
    and a restart, moves it to the user's ~/.config/couchmix (0600) and
    off the card; from the other container (card_pair.py, the protocol
    written out on its own): another card's secret gets no_card, a wrong
    ack is refused and the secret stays, and the right one pairs, both
    ways proved, the secret spent and the TV given its toast to say;
  - a legacy console with its setup.sh marker: off is refused by
    couchmix-system, and by the helper's own unit when started directly,
    and SSH, sudo and the keys stay.

The key is made for the run in a scratch directory (never committed).
Needs Docker.
COUCHMIX_SIM_CONSOLE_ARGS adds to the console container's docker run:
rootless Podman nested in another container can't mount a sysfs of its
own, and "-v /sys:/sys" gets it going there.
"""

import argparse
import json
import os
import secrets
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
SUP = "/run/couchmix-supervisor-e2e/sup.sock"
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


CD = "python3 /repo/dev/couchmix-dev"


def mac_argv(cmd, keys):
    """A shell command on "the computer": another container on the network,
    with couchmix-dev's state (consoles.json, known_hosts, pairing.json)
    kept between runs in keys/state."""
    return ["docker", "run", "--rm", "--network", NET, "-v", f"{REPO}:/repo:ro", "-v", f"{keys}:/keys:ro",
            "-v", f"{os.path.join(keys, 'state')}:/state", "-e", "XDG_CONFIG_HOME=/state", IMAGE, "bash", "-c", cmd]


def mac(cmd, keys, check=True, timeout=120):
    return sh(*mac_argv(cmd, keys), check=check, timeout=timeout)


def mac_bg(cmd, keys):
    """As mac(), left running: couchmix-dev pair --code waits for the TV."""
    return subprocess.Popen(mac_argv(cmd, keys), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def last_json(text):
    """couchmix-dev --json's line: the last one that is JSON."""
    for line in reversed((text or "").strip().splitlines()):
        try:
            return json.loads(line)
        except ValueError:
            continue
    return {}


def find(keys):
    r = mac(f"{CD} find --json", keys, check=False, timeout=180)
    return r, last_json(r.stdout)


def pin_file(keys):
    try:
        with open(os.path.join(keys, "state", "couchmix-dev", "known_hosts")) as f:
            return f.read()
    except FileNotFoundError:
        return ""


def pair_on_tv(keys):
    """couchmix-dev pair, step one: the prompt on the TV. (the command's
    reply, the TV's pending prompt)."""
    r = mac(f"{CD} pair --json --key /keys/id_ed25519.pub", keys, check=False, timeout=180)
    out = last_json(r.stdout)
    pending = None
    if out.get("status") == "waiting_for_code":
        pending = wait_dev(lambda d: (d["pair"] or {}).get("pending"), 30, "a prompt on the TV")["pair"]["pending"]
    return out, pending, r


def code_then_tv(code, keys, accept):
    """pair --code, left running (it waits for the TV), then Allow
    (accept) or Don't allow as the launcher would: its CompletedProcess."""
    p = mac_bg(f"{CD} pair --json --code {code}", keys)
    try:
        time.sleep(3)  # it checks the code and asks for the answer
        r = ask({"cmd": "devmode_pair", "accept": accept})
        check("the TV's answer taken", r.get("ok"), json.dumps(r))
    finally:
        out, err = p.communicate(timeout=120)
    return subprocess.CompletedProcess(p.args, p.returncode, out, err)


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
    dx("systemctl is-active --quiet couchmix-supervisor-e2e || "
       "systemd-run --unit=couchmix-supervisor-e2e --uid=couchmix --gid=couchmix "
       "-p Type=notify -p RuntimeDirectory=couchmix-supervisor-e2e -p RuntimeDirectoryMode=0700 "
       "--setenv=HOME=/home/couchmix --setenv=XDG_RUNTIME_DIR=/run/couchmix-supervisor-e2e "
       f"/usr/bin/python3 /repo/console/supervisor/couchmix_supervisor.py --no-scope --focus none --socket {SUP}")
    dx("systemd-run --unit=couchmix-system-e2e --uid=couchmix --gid=couchmix -p RuntimeDirectory=couchmix-e2e "
       "-p RuntimeDirectoryMode=0700 --setenv=PYTHONPATH=/repo/system --setenv=HOME=/home/couchmix "
       f"/usr/bin/python3 -m couchmix_system --listen {SOCK} --socket {SUP} "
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
       "--cgroupns=private", "--tmpfs", "/run", "--tmpfs", "/run/lock", "-v", f"{REPO}:/repo:ro",
       *shlex.split(os.environ.get("COUCHMIX_SIM_CONSOLE_ARGS", "")), IMAGE)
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
    cid = dx("PYTHONPATH=/repo/system python3 -c 'from couchmix_system import info; print(info.console_id())'"
             ).stdout.strip()
    check("the console has an id", len(cid) == 12, cid)

    # ── polkit: these two units, start only ──
    for cmd in ("start couchmix-devmode@boot.service",
                "restart couchmix-devmode@on.service", "start ssh.service", "stop dbus.service",
                "start couchmix-devmode@status.service"):
        r = as_user(f"systemctl --no-ask-password {cmd}", check=False)
        check(f"polkit refuses: systemctl {cmd}", r.returncode != 0 and (
            "authentication" in r.stderr.lower() or "denied" in r.stderr.lower()), r.stderr.strip())
    check("still off after those", not can_sudo())

    # ── on by default: the first boot with no state ──
    sh("docker", "restart", CONSOLE)
    booted()
    for _ in range(60):
        if dx("systemctl is-active ssh.service", check=False).stdout.strip() == "active":
            break
        time.sleep(0.5)
    start_system()
    d = wait_dev(lambda d: d["on"] and not d["busy"], 60, "on by default")
    check("default: on, how=default, no extras", d["how"] == "default" and d["extras"] == "none"
          and d["locked"] is None, json.dumps(d))
    check("default: ssh running and enabled, no sudo",
          dx("systemctl is-active ssh.service").stdout.strip() == "active"
          and dx("systemctl is-enabled ssh.service").stdout.strip() == "enabled" and not can_sudo())
    check("default: no key yet", d["keys"] == 0, json.dumps(d))
    check("default: pairing listens", (d["pair"] or {}).get("listening"), json.dumps(d["pair"]))
    r = ask({"cmd": "devmode", "on": False})
    check("default: off asked", r.get("ok"), json.dumps(r))
    wait_dev(lambda d: not d["on"] and not d["busy"], 300, "off")
    sh("docker", "restart", CONSOLE)
    booted()
    time.sleep(2)
    check("default: off stays off across a boot", not can_sudo()
          and dx("systemctl is-active ssh.service", check=False).stdout.strip() != "active"
          and dx("systemctl show -P ConditionResult couchmix-devmode-boot.service").stdout.strip() == "no")
    start_system()

    # ── on ──
    r = ask({"cmd": "devmode", "on": True})
    check("on asked", r.get("ok"), json.dumps(r))
    d = wait_dev(lambda d: d["on"] and not d["busy"], 120, "on")
    check("on: no error", d["error"] is None, json.dumps(d))
    check("on: no extras (system access's)", d["extras"] == "none", d.get("extras_error") or "")
    check("on: ssh running and enabled", dx("systemctl is-active ssh.service").stdout.strip() == "active"
          and dx("systemctl is-enabled ssh.service").stdout.strip() == "enabled")
    conf = dx("sshd -T -C user=couchmix,host=x,addr=10.0.0.1").stdout.lower()
    check("on: sshd keys only", "passwordauthentication no" in conf and "kbdinteractiveauthentication no" in conf
          and "authenticationmethods publickey" in conf, conf[:300])
    check("on: sshd couchmix only", "allowusers couchmix" in conf and "permitrootlogin no" in conf)
    check("on: no sudo, no rule (system access only comes from the card)", not can_sudo()
          and dx("test -e /etc/sudoers.d/couchmix-dev", check=False).returncode != 0)

    # ── the always-on record, from "the computer" ──
    time.sleep(2)  # the record follows the state: state=dev
    r, out = find(keys)
    mine = [c for c in out.get("consoles", []) if c.get("id") == cid]
    check("find: the console, by its id, in developer mode, to pair", r.returncode == 0 and len(mine) == 1
          and mine[0]["state"] == "dev" and mine[0]["next"] == "pair" and not mine[0]["paired"], r.stdout + r.stderr)
    check("find: its address", mine and dx("hostname -I").stdout.split()[0] in mine[0]["addrs"],
          json.dumps(mine))

    # ── someone else on the network claims the record's name and the id ──
    spoof = sh("docker", "run", "-d", "--network", NET, "-v", f"{REPO}:/repo:ro", IMAGE, "bash", "-c",
               "python3 /repo/system/sim/devmode/spoof_mdns.py $(hostname -I | cut -d' ' -f1) 40 "
               f"'Couchmix {cid[:4]}' txtvers=1 id={cid} state=dev").stdout.strip()
    time.sleep(1)
    start_system()  # couchmix-system again: its record goes out anew, and meets the other's
    wait_dev(lambda d: (d["pair"] or {}).get("listening"), 30, "listening")
    time.sleep(6)  # avahi probes, hears the other, and mdns.py takes the next name
    r, out = find(keys)
    mine = [c for c in out.get("consoles", []) if c.get("id") == cid]
    check("mDNS: one id from two machines, and find says verify",
          any(c.get("conflict") and c.get("next") == "verify" for c in mine), r.stdout + r.stderr)
    r = mac(f"{CD} pair --json --key /keys/id_ed25519.pub", keys, check=False, timeout=180)
    check("pair won't pick a console in doubt", r.returncode == 1 and not (dev_state()["pair"] or {}).get("pending"),
          r.stdout + r.stderr)
    sh("docker", "logs", spoof, check=False)
    sh("docker", "rm", "-f", spoof, check=False)
    time.sleep(3)
    r, out = find(keys)
    mine = [c for c in out.get("consoles", []) if c.get("id") == cid]
    check("mDNS: after the other's gone, the console still found (under avahi's next name)",
          len(mine) == 1 and mine[0]["next"] == "pair", r.stdout + r.stderr)

    # ── pairing, from "the computer" ──
    out, pending, r = pair_on_tv(keys)
    check("pair: the prompt on the TV, with this key", pending and pending["fingerprint"] == fingerprint(keys)
          and out.get("id") == cid, json.dumps(out) + r.stderr)
    code = (pending or {}).get("code") or "000000"
    check("pair: the code isn't on the computer's screen", code not in r.stdout + r.stderr)
    wrong = f"{(int(code) + 1) % 1000000:06d}"
    r = mac(f"{CD} pair --json --code {wrong}", keys, check=False)
    check("pair: a wrong code refused here, and nothing pinned", r.returncode == 1
          and last_json(r.stdout).get("status") == "code_mismatch" and cid not in pin_file(keys), r.stdout + r.stderr)
    r = ask({"cmd": "devmode_pair", "accept": False})
    check("pair: Don't allow taken", r.get("ok"), json.dumps(r))
    time.sleep(1.1)
    out, pending, r = pair_on_tv(keys)
    r = code_then_tv(pending["code"] if pending else "000000", keys, accept=False)
    check("pair: Don't allow adds nothing, and the pin goes", r.returncode == 1 and cid not in pin_file(keys)
          and dx("test -e /home/couchmix/.ssh/authorized_keys", check=False).returncode != 0, r.stdout + r.stderr)
    time.sleep(1.1)
    out, pending, r = pair_on_tv(keys)
    r = code_then_tv(pending["code"] if pending else "000000", keys, accept=True)
    check("pair: the right code and Allow pair", r.returncode == 0 and last_json(r.stdout).get("status") == "paired",
          r.stdout + r.stderr)
    with open(os.path.join(keys, "id_ed25519.pub")) as f:
        pub = f.read().strip()
    got = dx("cat /home/couchmix/.ssh/authorized_keys", check=False).stdout
    check("pair: authorized_keys has that key, and only it", got == pub + "\n", got)
    host = dx("cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub").stdout.strip()
    check("pair: the pin is the console's host key", f"couchmix-{cid} {host}\n" in pin_file(keys), pin_file(keys))
    r, out = find(keys)
    mine = [c for c in out.get("consoles", []) if c.get("id") == cid]
    check("find: paired, the default, ready", mine and mine[0]["paired"] and mine[0]["default"]
          and mine[0]["next"] == "ready", r.stdout)
    ip = dx("hostname -I").stdout.split()[0]
    pinned = (f"-o BatchMode=yes -o HostKeyAlias=couchmix-{cid} -o UserKnownHostsFile=/state/couchmix-dev/known_hosts "
              "-o StrictHostKeyChecking=yes -o ConnectTimeout=5")
    r = mac(f"{KEY}ssh {pinned} -i /tmp/k couchmix@{ip} 'id -un; sudo -n true || echo no-sudo'", keys, check=False)
    check("ssh in with the pinned host key and the key, as the user, no sudo", r.returncode == 0
          and r.stdout.split() == ["couchmix", "no-sudo"], r.stdout + r.stderr)
    other_pin = pinned.replace(f"HostKeyAlias=couchmix-{cid}", "HostKeyAlias=couchmix-000000000000")
    r = mac(f"{KEY}ssh {other_pin} -i /tmp/k couchmix@{ip} true", keys,
            check=False)
    check("and only with the pin: no accept-new", r.returncode != 0, r.stderr)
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

    # A second, already authorized computer (as with a prepared card).
    as_user("sh -c 'cat ~/.ssh/authorized_keys2 >> ~/.ssh/authorized_keys'")
    reviewed = ask({"cmd": "devmode_keys"})
    check("review lists both computers", {row["fingerprint"] for row in reviewed["keys"]} ==
          {fingerprint(keys), fingerprint(keys, "id2")}, reviewed)
    active = mac_bg(f"{KEY}ssh {pinned} -i /tmp/k couchmix@{ip} 'touch /tmp/active-ssh && sleep 30'", keys)
    dx("timeout 15 sh -c 'until test -e /tmp/active-ssh; do sleep 0.1; done'")
    revoked = ask({"cmd": "devmode_revoke", "fingerprint": fingerprint(keys)})
    check("revoking one key leaves the other", revoked["ok"] and
          [row["fingerprint"] for row in revoked["keys"]] == [fingerprint(keys, "id2")], revoked)
    _, err = active.communicate(timeout=10)
    check("revocation ends an active SSH session", active.returncode != 0, err)
    r = mac(f"{KEY}ssh {pinned} -i /tmp/k couchmix@{ip} true", keys, check=False)
    check("the revoked key cannot reconnect", r.returncode != 0 and "permission denied" in r.stderr.lower(), r.stderr)
    r = mac(f"install -m 600 /keys/id2 /tmp/k2 && ssh {pinned} -i /tmp/k2 couchmix@{ip} true", keys, check=False)
    check("the other computer can connect", r.returncode == 0, r.stderr)

    # ── no extras: they're system access's ──
    check("no extras: no reboot fallback dry run",
          dx("test -e /home/couchmix/.config/couchmix/reboot-dry-run", check=False).returncode != 0)
    check("no extras: the user not in systemd-journal", "systemd-journal" not in dx("id -nG couchmix").stdout.split())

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
    check("off: no sudo", not can_sudo())
    check("off: no rule, no drop-in", dx("ls /etc/sudoers.d/couchmix-dev /etc/ssh/sshd_config.d/00-couchmix-dev.conf "
                                         "2>/dev/null | wc -l").stdout.strip() == "0")
    check("off: no extras", dx("test -e /home/couchmix/.config/couchmix/reboot-dry-run", check=False).returncode != 0)
    r = mac(f"python3 -c \"import socket; socket.create_connection(('{ip}', 7979), 5)\"", keys, check=False)
    check("off: the pairing port closed", r.returncode != 0 and "refused" in r.stderr.lower(), r.stderr)
    time.sleep(2)
    r, out = find(keys)
    mine = [c for c in out.get("consoles", []) if c.get("id") == cid]
    check("off: the record says so", mine and mine[0]["state"] == "off"
          and mine[0]["next"] == "turn_on_developer_mode", r.stdout + r.stderr)

    # ── recovery and system access: a key and couchmix-system-dev on the boot partition, at boot ──
    with open(os.path.join(keys, "id_ed25519.pub")) as f:
        sh("docker", "exec", "-i", CONSOLE, "sh", "-c",
           "cat > /boot/firmware/couchmix-dev.pub && : > /boot/firmware/couchmix-system-dev", input=f.read())
    sh("docker", "restart", CONSOLE)
    booted()
    for _ in range(60):
        if dx("systemctl is-active ssh.service", check=False).stdout.strip() == "active":
            break
        time.sleep(0.5)
    check("recovery: the files renamed", dx("ls /boot/firmware").stdout.split()
          == ["couchmix-dev.pub.used", "couchmix-system-dev.used"], dx("ls /boot/firmware").stdout)
    ip = dx("hostname -I").stdout.split()[0]
    r = mac(f"{KEY}ssh {SSH_OPTS} -i /tmp/k couchmix@{ip} sudo -n id -u", keys, check=False)
    check("recovery: ssh with that key, and sudo", r.returncode == 0 and r.stdout.strip() == "0", r.stdout + r.stderr)
    check("system access: the rule 0440 and visudo's",
          dx("stat -c %a /etc/sudoers.d/couchmix-dev").stdout.strip() == "440"
          and dx("visudo -c", check=False).returncode == 0)
    st = json.loads(dx("python3 /usr/local/libexec/couchmix-devmode status").stdout)
    check("system access: in the helper's state, from the card", st["system"] is True
          and st["system_how"] == "card", json.dumps(st))
    check("system access: the reboot fallback's dry run",
          dx("test -f /home/couchmix/.config/couchmix/reboot-dry-run", check=False).returncode == 0)
    check("system access: the user in systemd-journal", "systemd-journal" in dx("id -nG couchmix").stdout.split())
    r = as_user("journalctl -b -n 3 --no-pager", check=False)
    check("system access: the user reads the journal", r.returncode == 0
          and "insufficient permissions" not in r.stderr, r.stderr)
    start_system()
    d = dev_state()
    check("recovery: on, how=boot", d["on"] and d["how"] == "boot", json.dumps(d))
    check("system access: couchmix-system says so", d["system"] is True and d["system_how"] == "card",
          json.dumps(d))

    # ── pairing from the card: couchmix-dev.secret on the boot partition, at boot ──
    secret = secrets.token_hex(32)
    dx(f"printf '%s\\n' {secret} > /boot/firmware/couchmix-dev.secret")
    sh("docker", "restart", CONSOLE)
    booted()
    held = "/home/couchmix/.config/couchmix/dev-card-secret"
    for _ in range(60):
        if dx(f"test -s {held}", check=False).returncode == 0:
            break
        time.sleep(0.5)
    check("card: the secret moved off the card", dx("test -e /boot/firmware/couchmix-dev.secret",
                                                    check=False).returncode != 0, dx("ls /boot/firmware").stdout)
    check("card: kept for couchmix-system, the user's alone", dx(f"stat -c '%U %a' {held}",
                                                                 check=False).stdout.strip() == "couchmix 600")
    start_system()
    wait_dev(lambda d: (d["pair"] or {}).get("listening"), 30, "listening")
    ip = dx("hostname -I").stdout.split()[0]
    card = f"python3 /repo/system/sim/devmode/card_pair.py {ip} 7979"
    out = last_json(mac(f"{card} {secrets.token_hex(32)}", keys, check=False).stdout)
    check("card: another card's secret gets no_card", out.get("hello") == {"ok": False, "error": "no_card"},
          json.dumps(out))
    out = last_json(mac(f"{card} {secret} --wrong-ack", keys, check=False).stdout)
    check("card: a wrong ack is refused, and the secret stays", out.get("mac_ok") and out.get("ack") ==
          {"ok": False, "error": "bad_ack"} and dx(f"test -e {held}", check=False).returncode == 0, json.dumps(out))
    out = last_json(mac(f"{card} {secret}", keys, check=False).stdout)
    check("card: the console proves the secret, and takes the computer's proof", out.get("mac_ok")
          and out.get("ack") == {"ok": True} and out["hello"].get("id") == cid, json.dumps(out))
    check("card: spent", dx(f"test -e {held}", check=False).returncode != 0)
    d = dev_state()
    check("card: the TV's toast to say", (d["pair"].get("last") or {}).get("result") == "card"
          and d["pair"]["last"]["name"] == "e2e computer" and not d["pair"]["pending"], json.dumps(d["pair"]))

    # ── a console set up by setup.sh: it stays on ──
    dx("touch /etc/couchmix/devmode-setup-sh")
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
    os.mkdir(os.path.join(keys, "state"))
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
        print(dx("journalctl -u 'couchmix-devmode*' -u couchmix-system-e2e -u couchmix-supervisor-e2e "
                 "-n 60 --no-pager", check=False).stdout)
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
