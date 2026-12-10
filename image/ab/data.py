#!/usr/bin/python3 -I
"""Seed persistent state before its bind mounts, and retain slot-local settings."""
import argparse
import json
import os
import re
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import uuid

# Sources in the booted rootfs are the factory defaults. /etc/couchmix/update-keys
# and the root executables always belong to the OS slot.
BIND = {
    "home/couchmix": "/home/couchmix",
    "system/nm/system-connections": "/etc/NetworkManager/system-connections",
    "system/nm/netplan": "/etc/netplan",
    "system/nm/state": "/var/lib/NetworkManager",
    "system/bluetooth": "/var/lib/bluetooth",
    "system/couchmix-devmode": "/var/lib/couchmix-devmode",
    "system/couchmix-etc/devmode.conf": "/etc/couchmix/devmode.conf",
    "system/rfkill": "/var/lib/systemd/rfkill",
    "system/linger": "/var/lib/systemd/linger",
    "system/timesync": "/var/lib/systemd/timesync",
    "system/journal": "/var/log/journal",
}

DATA = Path("/data")
SYSTEM = DATA / "system"


def atomic(path, data, mode):
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            os.fchmod(out.fileno(), mode)
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(name).unlink(missing_ok=True)


def seed(src, dest):
    # Publish a whole copy. Interruption can never turn a partial home or
    # missing first-setup marker into the permanent factory default.
    if dest.exists():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".seed-") as tmp:
        copy = Path(tmp, "seed")
        subprocess.run(["cp", "-a", "--", src, copy], check=True)
        os.rename(copy, dest)


def profile(root):
    account = next(row for row in (root / "etc/shadow").read_text().splitlines()
                   if row.startswith("couchmix:"))
    return {"localtime": os.readlink(root / "etc/localtime"),
            "hostname": (root / "etc/hostname").read_text().strip(),
            "password": account.split(":")[1]}


def save_profile(root=Path("/"), system=SYSTEM):
    current = json.dumps(profile(root), sort_keys=True).encode()
    file = system / "profile.json"
    if not file.exists() or file.read_bytes() != current:
        atomic(file, current, 0o600)


def restore_profile():
    saved = SYSTEM / "profile.json"
    if not saved.exists():
        save_profile()
        return
    values = json.loads(saved.read_bytes())
    current = profile(Path("/"))
    if current["localtime"] != values["localtime"]:
        zone = (Path("/etc") / values["localtime"]).resolve(strict=True)
        if not zone.is_relative_to("/usr/share/zoneinfo") or not zone.is_file():
            raise ValueError("invalid saved time zone")
        with tempfile.TemporaryDirectory(dir="/etc") as tmp:
            link = Path(tmp, "localtime")
            link.symlink_to(values["localtime"])
            os.replace(link, "/etc/localtime")
    if current["hostname"] != values["hostname"]:
        atomic(Path("/etc/hostname"), (values["hostname"] + "\n").encode(), 0o644)
        socket.sethostname(values["hostname"].encode())
    if current["password"] != values["password"]:
        subprocess.run(["chpasswd", "-e"], input=f"couchmix:{values['password']}\n", text=True, check=True)


def host_keys(ssh, etc_ssh):
    ssh.mkdir(mode=0o700, exist_ok=True)
    ssh.chmod(0o700)
    for kind in ("ed25519", "ecdsa", "rsa"):
        key = ssh / f"ssh_host_{kind}_key"
        if not key.exists():
            with tempfile.TemporaryDirectory(dir=ssh) as tmp:
                private = Path(tmp, key.name)
                subprocess.run(["ssh-keygen", "-q", "-N", "", "-t", kind, "-f", private], check=True)
                os.replace(private, key)
        key.chmod(0o600)
        link = etc_ssh / key.name
        if not link.is_symlink() or link.readlink() != key:
            link.unlink(missing_ok=True)
            link.symlink_to(key)
        # Pairing runs without root. Derive a public copy in each OS slot,
        # also healing a missing or stale .pub without changing the SSH pin.
        public = subprocess.check_output(["ssh-keygen", "-y", "-f", str(key)])
        for dest in (ssh / (key.name + ".pub"), etc_ssh / (key.name + ".pub")):
            if dest.is_symlink() or not dest.exists() or dest.read_bytes() != public:
                atomic(dest, public, 0o644)
            else:
                dest.chmod(0o644)


def data_mounted():
    # mountpoint reads the kernel's mount table, including the live USB's
    # same-filesystem bind mount. A plain directory must never be seeded.
    return subprocess.run(["mountpoint", "-q", "--", str(DATA)]).returncode == 0


def initialize():
    if not data_mounted():
        raise ValueError("/data is not mounted")
    SYSTEM.mkdir(exist_ok=True)
    for rel, local in BIND.items():
        seed(Path(local), DATA / rel)
    seed_file = SYSTEM / "console-id"
    if not seed_file.exists():
        atomic(seed_file, (uuid.uuid4().hex + "\n").encode(), 0o644)
    host_keys(SYSTEM / "ssh", Path("/etc/ssh"))
    for directory in (SYSTEM / "updater", DATA / "updater"):
        directory.mkdir(mode=0o755, exist_ok=True)
    staging = DATA / "updater/staging"
    staging.mkdir(mode=0o700, exist_ok=True)
    shutil.chown(staging, "couchmix", "couchmix")
    restore_profile()


def restore_country(system=SYSTEM, run=subprocess.run):
    # Host repair deliberately leaves DATA alone. The first boot can therefore
    # restore the live kernel policy and the rewritten slot's boot arguments.
    country = (system / "wifi-country").read_text().strip()
    if not re.fullmatch("[A-Z]{2}", country):
        raise ValueError("invalid saved Wi-Fi country")
    run(["/usr/local/libexec/couchmix-wifi-country", country], check=True)


def configure():
    for rel, local in BIND.items():
        if local.endswith(".conf"):
            if not Path(local).is_file():
                raise ValueError(f"missing image file {local}")
        else:
            Path(local).mkdir(exist_ok=True, parents=True)
        with open("/etc/fstab", "a") as out:
            out.write(f"/data/{rel} {local} none bind,x-systemd.requires=couchmix-data.service 0 0\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("configure", "init", "save", "restore-country"))
    action = parser.parse_args().action
    if action == "configure":
        configure()
    elif action == "init":
        initialize()
    elif action == "restore-country":
        restore_country()
    elif data_mounted():
        save_profile()
