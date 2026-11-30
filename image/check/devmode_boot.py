#!/usr/bin/env python3
"""Developer mode on the image itself: image/test-firstboot.sh
runs this once the image's root filesystem has booted twice in its
container, with nothing of the repo's code in the console but what the
image has. Standard library only; it drives Docker.

  devmode_boot.py --container C --network NET --image TAG --keys VOLUME --repo REPO [--boot-dir DIR]

Checked, in order:
  - on by default from the image's first boot; then off, through the
    helper's own unit;
  - recovery: a public key in couchmix-dev.pub on the boot partition and a
    boot turn developer mode on with that key (the file renamed .used):
    SSH for keys only, the key in, sudo without a password, from "the
    computer" (another container on the network) too;
  - pairing: couchmix-system (the image's, its user unit, as the console's
    user) advertises _couchmix._tcp through the image's avahi, couchmix-dev
    find on "the computer" sees it, and couchmix-dev pair puts a prompt
    and a code on the TV: a wrong code refused by couchmix-dev, the right
    one pins the console's host key, and the key goes in only with Allow
    (as the launcher asks for it); ssh in with it, against the pin;
  - the bench's extras installed from the network, the user in
    systemd-journal and reading the journal;
  - setup.sh run on it over ssh, as deploy.sh does (with the image's own
    cmdline.txt and config.txt standing in for the boot partition): it
    works and doesn't mark the console, so
    developer mode can still be turned off;
  - off, from couchmix-system: no SSH, no keys, no sudo rule, no extras,
    and still none after another boot.

The keys are made in the VOLUME, in Docker, for the run.
"""

import argparse
import base64
import hashlib
import json
import shlex
import subprocess
import sys
import time

USER = "couchmix"
HOME = f"/home/{USER}"
UID = 1000
RUN = f"/run/user/{UID}"
SSH_OPTS = "-o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=5"

fails = []


def sh(*args, check=True, timeout=900, input=None):
    r = subprocess.run(list(args), capture_output=True, text=True, timeout=timeout, input=input)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(args[:5])}... exited {r.returncode}: {(r.stderr or r.stdout)[-800:]}")
    return r


class Console:
    def __init__(self, a):
        self.c, self.net, self.tag, self.keys, self.repo = a.container, a.network, a.image, a.keys, a.repo
        self.boot_dir = a.boot_dir.rstrip("/")

    def x(self, cmd, check=False, timeout=900):
        """A shell command in the console, as root."""
        return sh("docker", "exec", self.c, "sh", "-c", cmd, check=check, timeout=timeout)

    def user(self, cmd, check=False):
        """As the console's user, with its user manager's runtime directory."""
        return self.x(f"runuser -u {USER} -- env XDG_RUNTIME_DIR={RUN} sh -c {shlex.quote(cmd)}", check=check)

    def out(self, cmd):
        return self.x(cmd).stdout.strip()

    def mac(self, cmd, check=False, timeout=180):
        """A shell command on "the computer": another container on the network,
        from the same image, with the repo's couchmix-dev and the keys."""
        return sh("docker", "run", "--rm", "--network", self.net, "--platform", "linux/arm64",
                  "-v", f"{self.repo}:/repo:ro", "-v", f"{self.keys}:/keys", self.tag,
                  "/bin/bash", "-c", cmd, check=check, timeout=timeout)

    def ask(self, msg):
        """One command to couchmix-system over its socket: the reply."""
        r = self.user(f"PYTHONPATH={HOME}/couchmix-system python3 -m couchmix_system "
                      f"--send {shlex.quote(json.dumps(msg))}", check=True)
        return json.loads(r.stdout)

    def devmode(self):
        return self.ask({"cmd": "devmode"})["devmode"]

    def wait_dev(self, pred, timeout, what):
        deadline, d = time.monotonic() + timeout, None
        while time.monotonic() < deadline:
            d = self.devmode()
            if pred(d):
                return d
            time.sleep(1)
        raise RuntimeError(f"waited {timeout} s for {what}; last: {json.dumps(d)[:600]}")

    def can_sudo(self):
        return self.user("sudo -n true").returncode == 0

    def ip(self):
        return self.out("hostname -I").split()[0]

    def booted(self):
        for _ in range(240):
            if self.x("test -S /run/systemd/private").returncode == 0:
                break
            time.sleep(0.5)
        return self.out("timeout 300 systemctl is-system-running --wait")

    def restart(self):
        sh("docker", "restart", "-t", "20", self.c)
        state = self.booted()
        for _ in range(120):
            if self.x(f"test -S {RUN}/bus").returncode == 0:
                break
            time.sleep(0.5)
        return state


def check(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f": {detail}" if detail and not ok else ""), flush=True)
    if not ok:
        fails.append(name)
    return ok


def fingerprint(pub):
    blob = base64.b64decode(pub.split()[1])
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")


def last_json(text):
    for line in reversed((text or "").strip().splitlines()):
        try:
            return json.loads(line)
        except ValueError:
            continue
    return {}


CD = "env XDG_CONFIG_HOME=/keys/state python3 /repo/dev/couchmix-dev"


def pair_on_tv(con, key):
    """couchmix-dev pair from "the computer", and the code on the TV, as
    the person would read it there. (pair's reply, the TV's prompt)."""
    r = con.mac(f"{CD} pair --json --key /keys/{key}.pub")
    out = last_json(r.stdout)
    pending = None
    if out.get("status") == "waiting_for_code":
        pending = con.wait_dev(lambda d: (d["pair"] or {}).get("pending"), 30, "a prompt on the TV")["pair"]["pending"]
    return out, pending, r


def code_then_tv(con, code, accept=True):
    """pair --code, left running while it waits for the TV; then Allow
    (accept) or Don't allow, as the launcher asks for it."""
    p = subprocess.Popen(["docker", "run", "--rm", "--network", con.net, "--platform", "linux/arm64",
                          "-v", f"{con.repo}:/repo:ro", "-v", f"{con.keys}:/keys", con.tag, "/bin/bash", "-c",
                          f"{CD} pair --json --code {code}"],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        time.sleep(5)
        con.ask({"cmd": "devmode_pair", "accept": accept})
    finally:
        out, err = p.communicate(timeout=180)
    return subprocess.CompletedProcess(p.args, p.returncode, out, err)


def ssh_works(con, key, cmd="true"):
    r = con.mac(f"install -m 600 /keys/{key} /tmp/k && ssh {SSH_OPTS} -i /tmp/k {USER}@{con.ip()} {cmd}")
    return r


def run(con):
    sh("docker", "run", "--rm", "-v", f"{con.keys}:/keys", "--platform", "linux/arm64", con.tag, "/bin/sh", "-c",
       "rm -rf /keys/boot /keys/boot.pub /keys/mac /keys/mac.pub /keys/state && "
       "ssh-keygen -q -t ed25519 -N '' -C boot@test -f /keys/boot && "
       "ssh-keygen -q -t ed25519 -N '' -C mac@test -f /keys/mac && chmod 644 /keys/*.pub")
    boot_pub = con.mac("cat /keys/boot.pub", check=True).stdout.strip()
    mac_pub = con.mac("cat /keys/mac.pub", check=True).stdout.strip()

    # What the extras would install that the image has already: not theirs to take away.
    had = set(con.out("dpkg-query -W -f '${db:Status-Abbrev} ${Package}\\n' iperf3 evtest python3-venv "
                      "2> /dev/null | awk '$1 ~ /^ii/ { print $2 }'").split())

    print("== on by default, from the first boot; then off", flush=True)
    st = json.loads(con.out("python3 /usr/local/libexec/couchmix-devmode status") or "{}")
    check("on by default: how=default, no extras", st.get("on") and st.get("how") == "default"
          and (st.get("extras") or {}).get("state") == "none", json.dumps(st))
    check("on by default: SSH running, sudo", con.can_sudo() and con.out("systemctl is-active ssh") == "active")
    r = con.x("systemctl start couchmix-devmode@off.service")
    check("off, through the helper's unit", r.returncode == 0, r.stderr)

    print("== developer mode from a key on the boot partition (a third boot)", flush=True)
    check("off before: no sudo, SSH not running", not con.can_sudo() and con.out("systemctl is-active ssh") != "active")
    sh("docker", "exec", "-i", con.c, "sh", "-c", f"mkdir -p {con.boot_dir} && cat > {con.boot_dir}/couchmix-dev.pub",
       input=boot_pub + "\n")
    print(f"booted: {con.restart()}", flush=True)
    for _ in range(60):
        if con.out("systemctl is-active ssh") == "active":
            break
        time.sleep(0.5)
    check("couchmix-devmode-boot ran and succeeded",
          con.out("systemctl show -P Result couchmix-devmode-boot.service") == "success",
          con.out("journalctl -b -u couchmix-devmode-boot -o cat --no-pager | tail -5"))
    check("the key file renamed .used",
          con.x(f"test -f {con.boot_dir}/couchmix-dev.pub.used && test ! -e {con.boot_dir}/couchmix-dev.pub").returncode == 0,
          con.out(f"ls {con.boot_dir}"))
    check("SSH running and enabled", con.out("systemctl is-active ssh") == "active"
          and con.out("systemctl is-enabled ssh") == "enabled")
    conf = con.out(f"sshd -T -C user={USER},host=x,addr=10.0.0.1").lower()
    check("sshd: keys only, the console's user only", all(w in conf for w in (
        "passwordauthentication no", "kbdinteractiveauthentication no", "authenticationmethods publickey",
        f"allowusers {USER}", "permitrootlogin no")), conf[:300])
    check("authorized_keys holds that key only", con.out(f"cat {HOME}/.ssh/authorized_keys") == boot_pub)
    check("sudo without a password", con.can_sudo())
    r = ssh_works(con, "boot", "sudo -n id -u")
    check("ssh in from the computer with the boot key, and sudo", r.returncode == 0 and r.stdout.strip() == "0",
          r.stdout + r.stderr)
    r = con.mac(f"ssh {SSH_OPTS} -o PubkeyAuthentication=no -o PreferredAuthentications=password,keyboard-interactive "
                f"{USER}@{con.ip()} true")
    check("no password offered", r.returncode != 0 and "permission denied (publickey)" in r.stderr.lower(), r.stderr)
    r = con.mac(f"install -m 600 /keys/boot /tmp/k && ssh {SSH_OPTS} -i /tmp/k root@{con.ip()} true")
    check("not root", r.returncode != 0, r.stderr)

    print("== pairing a computer, through couchmix-system", flush=True)
    con.x(f"rm -f {HOME}/couchmix/first-setup")  # the first-time setup done: it pairs only after
    r = con.user("systemctl --user start couchmix-system.service")
    check("couchmix-system's user unit started", r.returncode == 0, r.stderr)
    for _ in range(60):
        if con.user(f"test -S {RUN}/couchmix-system.sock").returncode == 0:
            break
        time.sleep(0.5)
    d = con.devmode()
    check("couchmix-system: on, from the boot key", d["available"] and d["on"] and d["how"] == "boot"
          and d["locked"] is None and d["ssh"] == "active", json.dumps(d))
    con.wait_dev(lambda d: (d["pair"] or {}).get("listening"), 15, "pairing listening")
    cid = con.out(f"PYTHONPATH={HOME}/couchmix-system python3 -c "
                  "'from couchmix_system import info; print(info.console_id())'")
    time.sleep(2)  # avahi has the record out
    r = con.mac(f"{CD} find --json")
    mine = [c for c in last_json(r.stdout).get("consoles", []) if c.get("id") == cid]
    check("find: the console over mDNS (the image's avahi), to pair", len(mine) == 1 and mine[0]["state"] == "dev"
          and mine[0]["next"] == "pair", r.stdout + r.stderr)
    out, pending, r = pair_on_tv(con, "mac")
    check("pair: the TV shows the key sent", (pending or {}).get("fingerprint") == fingerprint(mac_pub),
          json.dumps(out) + r.stderr)
    code = (pending or {}).get("code") or "000000"
    wrong = f"{(int(code) + 1) % 1000000:06d}"
    r = con.mac(f"{CD} pair --json --code {wrong}")
    check("pair: a wrong code refused", r.returncode == 1 and last_json(r.stdout).get("status") == "code_mismatch",
          r.stdout + r.stderr)
    con.ask({"cmd": "devmode_pair", "accept": False})
    time.sleep(1.1)
    out, pending, r = pair_on_tv(con, "mac")
    r = code_then_tv(con, (pending or {}).get("code") or "000000")
    check("pair: the right code and Allow", r.returncode == 0 and last_json(r.stdout).get("status") == "paired",
          r.stdout + r.stderr)
    keys = con.out(f"cat {HOME}/.ssh/authorized_keys").splitlines()
    check("authorized_keys: the boot key and the paired one", keys == [boot_pub, mac_pub], "\n".join(keys))
    host = con.out("cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub")
    r = con.mac(f"install -m 600 /keys/mac /tmp/k && ssh -o BatchMode=yes -o HostKeyAlias=couchmix-{cid} "
                "-o UserKnownHostsFile=/keys/state/couchmix-dev/known_hosts -o StrictHostKeyChecking=yes "
                f"-o ConnectTimeout=5 -i /tmp/k {USER}@{con.ip()} sudo -n id -u")
    check("ssh in with the paired key against the pinned host key, and sudo",
          r.returncode == 0 and r.stdout.strip() == "0", r.stdout + r.stderr)
    check("the pin is the console's host key", f"couchmix-{cid} {host}" in con.mac(
        "cat /keys/state/couchmix-dev/known_hosts").stdout)

    print("== the bench's extras, from the network", flush=True)
    d = con.wait_dev(lambda d: d["extras"] in ("installed", "failed"), 900, "the extras")
    check("extras installed", d["extras"] == "installed", d.get("extras_error") or "")
    check("iperf3, evtest, python3-venv", con.x("dpkg -s iperf3 evtest python3-venv > /dev/null").returncode == 0)
    check("the uhid and uinput rules", con.x("test -f /etc/udev/rules.d/60-couchmix-uhid.rules && "
                                             "test -f /etc/udev/rules.d/60-couchmix-uinput.rules").returncode == 0)
    check("hid-tools in ~/couchmix/venv", con.user(f"{HOME}/couchmix/venv/bin/python -c 'import hidtools'").returncode == 0)
    check("the reboot fallback in dry run", con.x(f"test -f {HOME}/.config/couchmix/reboot-dry-run").returncode == 0)
    check("the user in systemd-journal", "systemd-journal" in con.out(f"id -nG {USER}").split())
    r = ssh_works(con, "mac", "journalctl -b -n 1 --no-pager -q")
    check("the user reads the journal", r.returncode == 0
          and "insufficient permissions" not in r.stderr, r.stderr)

    print("== setup.sh on it, as deploy.sh runs it", flush=True)
    con.x(f"mkdir -p {con.boot_dir} && cp -a {con.boot_dir}.stand-in/. {con.boot_dir}/", check=True)
    stub_modprobe = con.x("test -d /lib/modules/$(uname -r)").returncode != 0
    if stub_modprobe:
        con.x("printf '#!/bin/sh\\nexit 0\\n' > /usr/local/sbin/modprobe && chmod 755 /usr/local/sbin/modprobe",
              check=True)
    masked_getty = con.x("test -L /run/systemd/system/getty@tty1.service").returncode == 0
    if masked_getty:
        con.x("rm -f /run/systemd/system/getty@tty1.service && systemctl daemon-reload", check=True)
    try:
        r = con.mac(f"install -m 600 /keys/mac /tmp/k && ssh {SSH_OPTS} -i /tmp/k {USER}@{con.ip()} "
                    "bash couchmix-console/pi/setup.sh", timeout=1800)
    finally:
        if stub_modprobe:
            con.x("rm -f /usr/local/sbin/modprobe")
        if masked_getty:
            con.x("ln -sf /dev/null /run/systemd/system/getty@tty1.service && systemctl daemon-reload")
    if con.boot_dir != "/boot":
        con.x(f"for f in $(ls -A {con.boot_dir}.stand-in 2>/dev/null); do rm -rf {con.boot_dir}/\"$f\"; done")
    for _ in range(60):  # setup.sh restarted couchmix-system
        if con.user(f"test -S {RUN}/couchmix-system.sock").returncode == 0 and con.user(
                f"PYTHONPATH={HOME}/couchmix-system python3 -m couchmix_system --send "
                + shlex.quote(json.dumps({"cmd": "devmode"}))).returncode == 0:
            break
        time.sleep(1)
    tail = "\n".join((r.stdout + r.stderr).strip().splitlines()[-12:])
    check("setup.sh works on a console from the image in developer mode", r.returncode == 0, tail)
    check("setup.sh: a console from the image isn't marked", con.x("test -e /etc/couchmix/devmode-setup-sh")
          .returncode != 0, tail)
    d = con.devmode()
    check("setup.sh: developer mode still on, and not locked on", d["on"] and d["locked"] is None, json.dumps(d))
    check("setup.sh: the bench's extras still developer mode's", d["extras"] == "installed", json.dumps(d))

    print("== off, from couchmix-system", flush=True)
    r = con.ask({"cmd": "devmode", "on": False})
    check("off asked", r.get("ok"), json.dumps(r))
    d = con.wait_dev(lambda d: not d["on"] and not d["busy"], 600, "off")
    check("off: no error", d["error"] is None, json.dumps(d))
    check("off: SSH stopped and disabled", con.out("systemctl is-active ssh") != "active"
          and con.out("systemctl is-enabled ssh") == "disabled")
    check("off: nothing on port 22", not con.out("ss -Hltn 'sport = :22'"))
    r = ssh_works(con, "mac")
    check("off: ssh refused", r.returncode != 0 and "refused" in r.stderr.lower(), r.stderr)
    check("off: no keys", con.x(f"test -e {HOME}/.ssh/authorized_keys").returncode != 0)
    check("off: no sudo", not con.can_sudo())
    check("off: no sudo rule, no sshd drop-in",
          con.out("ls /etc/sudoers.d/couchmix-dev /etc/ssh/sshd_config.d/00-couchmix-dev.conf 2>/dev/null") == "")
    left = [p for p in ("iperf3", "libiperf0", "evtest", "python3-venv") if p not in had and con.x(
        f"dpkg-query -W -f '${{db:Status-Abbrev}}' {p} 2> /dev/null | grep -q '^ii'").returncode == 0]
    left += [f for f in ("/etc/udev/rules.d/60-couchmix-uhid.rules",
                         f"{HOME}/couchmix/venv", f"{HOME}/.config/couchmix/reboot-dry-run")
             if con.x(f"test -e {f}").returncode == 0]
    if con.x("test -f /etc/udev/rules.d/60-couchmix-uinput.rules").returncode != 0:
        left.append("missing:60-couchmix-uinput.rules")
    if "systemd-journal" in con.out(f"id -nG {USER}").split():
        left.append("systemd-journal")
    check(f"off: no extras (the image had {', '.join(sorted(had)) or 'none of them'}: kept)", not left,
          ", ".join(left))
    check("off: pairing closed", not (con.devmode()["pair"] or {}).get("listening")
          and not con.out("ss -Hltn 'sport = :7979'"))

    print("== off after another boot", flush=True)
    print(f"booted: {con.restart()}", flush=True)
    check("still off: SSH not running, nothing on port 22", con.out("systemctl is-active ssh") != "active"
          and not con.out("ss -Hltn 'sport = :22'"))
    check("still off: no sudo", not con.can_sudo())
    check("couchmix-devmode-boot didn't run (no key file)",
          con.out("systemctl show -P ConditionResult couchmix-devmode-boot.service") == "no")


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    for a in ("container", "network", "image", "keys", "repo"):
        p.add_argument(f"--{a}", required=True)
    p.add_argument("--boot-dir", default="/boot/firmware")
    con = Console(p.parse_args())
    try:
        run(con)
    except Exception as e:  # noqa: BLE001
        check("the run", False, str(e))
        print(con.x("journalctl -u 'couchmix-devmode*' -n 40 --no-pager").stdout)
    print(f"\ndeveloper mode: {len(fails)} failed" if fails else "\ndeveloper mode: all passed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
