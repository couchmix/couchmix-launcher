#!/usr/bin/env python3
"""Checks a built image's filesystems, mounted read-only (image/check-rootfs.sh
mounts them in Docker and runs this there). Standard library only.

  check_rootfs.py --root R --boot B [--card C] --repo REPO [--records DIR] [--git-files FILE]

C is the ROCK 5C image's own FAT partition (image/card-part.sh), where the
card's files and couchmix-boot.txt go; elsewhere that's the boot partition.

Each check reports its result. A failed check exits with status 1.
"""

import argparse
import csv
import glob
import json
import os
import re
import stat
import struct
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

USER = "couchmix"
UID = 1000
HOME = f"/home/{USER}"
# couchmix-lsto's security.capability: VFS_CAP_REVISION_2, effective,
# permitted cap_net_raw (console/pi/steps/devices.sh).
LSTO_CAP = struct.pack("<5I", 0x02000001, 1 << 13, 0, 0, 0)
SEEDS = ("user-data", "meta-data", "network-config", "firstrun.sh", "userconf", "userconf.txt",
         "ssh", "ssh.txt", "wpa_supplicant.conf", "custom.toml",
         "armbian_first_run.txt", "armbian_first_run.txt.template")
USER_UNITS = ("couchmix.target", "couchmix-supervisor.service", "couchmix-input.service",
              "couchmix-bt.service", "couchmix-launcher.service", "couchmix-system.service",
              "couchmix-reboot@.service")
UDEV_RULES = ("60-couchmix-uinput.rules", "61-couchmix-pad-touchpad.rules", "62-couchmix-pad-leds.rules",
              "63-couchmix-switch-hidraw.rules", "64-couchmix-aic8800-usb.rules", "71-couchmix-pads.rules",
              "72-couchmix-hidraw.rules")
# The narrow root helpers (system/devmode, system/root): (installed, source
# in the repo, mode). Root's own copies, outside the user's code.
HELPERS = [
    ("/usr/local/libexec/couchmix-devmode", "system/couchmix_system/devhelper.py", 0o755),
    ("/etc/systemd/system/couchmix-devmode@.service", "system/devmode/couchmix-devmode@.service", 0o644),
    ("/etc/systemd/system/couchmix-devmode-boot.service", "system/devmode/couchmix-devmode-boot.service", 0o644),
    ("/usr/local/libexec/couchmix-wifi-country", "system/root/couchmix-wifi-country", 0o755),
    ("/etc/systemd/system/couchmix-wifi-country@.service", "system/root/couchmix-wifi-country@.service", 0o644),
]
POLKIT_RULES = {
    "50-couchmix-network.rules": None,
    "50-couchmix-devmode.rules": "system/devmode/50-couchmix-devmode.rules.in",
    "50-couchmix-wifi-country.rules": "system/root/50-couchmix-wifi-country.rules.in",
    "50-couchmix-timedate.rules": None,
}
# What developer mode's helper takes from the card's boot partition at boot
# (system/couchmix_system/devhelper.py), each a trigger for its boot unit.
CARD_FILES = ("couchmix-dev.pub", "couchmix-system-dev", "couchmix-dev.secret", "couchmix-wifi.json")
# Where it looks for them: the Pi's boot partition and the ROCK 5C image's
# own FAT partition (image/card-part.sh).
CARD_DIRS = ("/boot/firmware", "/boot/couchmix-card")
# Out of the base image on purpose (image/customize.sh), with what only it
# brought (the build's removed-from-base.txt).
REMOVED_FROM_BASE = ("rpi-connect-lite",)
results = []


def check(name, ok, detail=""):
    status = "PASS" if ok else "FAIL"
    results.append(status)
    print(f"{status:4} {name}" + (f": {detail}" if detail else ""), flush=True)


class Image:
    def __init__(self, root, boot, card=None, card_partuuid=None):
        self.root = root
        self.boot = boot
        # The partition the card's files go on: the boot partition, or the
        # image's own FAT one (armbian-rk3588).
        self.card = card or boot
        self.card_partuuid = card_partuuid.lower() if card_partuuid else None
        self.ab = "LAYOUT=ab" in self.read("/etc/couchmix-release", "").splitlines()

    def code(self, name):
        return f"/opt/couchmix/{name}" if self.ab else f"{HOME}/couchmix-{name}"

    def native(self, name):
        return f"/opt/couchmix/lib/{name}" if self.ab else f"{HOME}/couchmix/lib/{name}"


    def p(self, path):
        return os.path.join(self.root, path.lstrip("/"))

    def exists(self, path):
        return os.path.lexists(self.p(path))

    def read(self, path, default=None):
        try:
            with open(self.p(path), errors="replace") as f:
                return f.read()
        except OSError:
            if default is None:
                raise
            return default

    def link(self, path):
        try:
            return os.readlink(self.p(path))
        except OSError:
            return None

    def wanted(self, unit):
        """Every *.wants and *.requires symlink to unit in /etc/systemd/system."""
        return [os.path.relpath(f, self.p("/etc/systemd/system"))
                for f in glob.glob(self.p("/etc/systemd/system/*.wants/" + unit))
                + glob.glob(self.p("/etc/systemd/system/*.requires/" + unit))]

    def run(self, *argv):
        """A command inside the image (chroot, read-only)."""
        return subprocess.run(["chroot", self.root, *argv], capture_output=True, text=True)


def shell_array(text, name, seen=()):
    if name in seen:
        raise SystemExit(f"recursive array {name} in console/pi/steps/packages.sh")
    # A comment may hold a ")": it doesn't end the array.
    m = re.search(rf"^{name}=\(((?:#[^\n]*|[^)#])*)\)", text, re.M)
    if not m:
        raise SystemExit(f"no {name} in console/pi/steps/packages.sh")
    words = []
    for line in m.group(1).splitlines():
        for word in line.split("#", 1)[0].split():
            ref = re.fullmatch(r'"\$\{(\w+)\[@\]\}"', word)
            if ref:
                words += shell_array(text, ref.group(1), seen + (name,))
            else:
                words.append(word)
    return words


def dpkg_status(img):
    """{package: version} of what's installed in the image."""
    out, pkg, ver, ok = {}, None, None, False
    for line in img.read("/var/lib/dpkg/status").splitlines() + [""]:
        if not line:
            if pkg and ok:
                out[pkg] = ver
            pkg, ver, ok = None, None, False
        elif line.startswith("Package: "):
            pkg = line.split(": ", 1)[1]
        elif line.startswith("Version: "):
            ver = line.split(": ", 1)[1]
        elif line.startswith("Status: "):
            ok = line.endswith(" installed")
    return out


def check_user(img):
    passwd = {l.split(":")[0]: l.split(":") for l in img.read("/etc/passwd").splitlines() if l}
    shadow = {l.split(":")[0]: l.split(":") for l in img.read("/etc/shadow").splitlines() if l}
    groups = [l.split(":") for l in img.read("/etc/group").splitlines() if l]
    u = passwd.get(USER)
    check("the console's user", u is not None and u[2] == str(UID) and u[5] == HOME and u[6] == "/bin/bash",
          ":".join(u) if u else "missing")
    check("no placeholder user pi", "pi" not in passwd)
    pw = shadow.get(USER, ["", ""])[1]
    check("no password (locked)", pw.startswith("!") or pw.startswith("*"), f"shadow field {pw[:2]!r}...")
    rpw = shadow.get("root", ["", ""])[1]
    check("root has no password (locked)", rpw.startswith("!") or rpw.startswith("*"), f"shadow field {rpw[:2]!r}...")
    member = sorted(g[0] for g in groups if USER in g[3].split(","))
    check("not in group sudo", "sudo" not in member, ", ".join(member))
    check("not in group adm", "adm" not in member)
    for g in ("input", "video", "render", "audio", "netdev"):
        check(f"in group {g}", g in member)
    sudoers = [("/etc/sudoers", img.read("/etc/sudoers"))]
    for f in sorted(glob.glob(img.p("/etc/sudoers.d/*"))):
        with open(f) as fh:
            sudoers.append(("/etc/sudoers.d/" + os.path.basename(f), fh.read()))
    rules = []
    for path, text in sudoers:
        for line in text.splitlines():
            s = line.strip()
            if not s or s.startswith("#") or s.startswith("Defaults") or s.startswith("@include") \
                    or s.startswith("#include"):
                continue
            rules.append(f"{path}: {s}")
    who = re.compile(rf"(^|[\s,:]){USER}\b|%{USER}\b|^ALL\s")
    mine = [r for r in rules if who.search(r.split(": ", 1)[1])]
    check("no sudoers rule for the user", not mine, "; ".join(mine) or f"rules: {'; '.join(rules)}")
    check("no authorized SSH keys", not img.exists(f"{HOME}/.ssh/authorized_keys"))
    check("hostname couchmix", img.read("/etc/hostname").strip() == "couchmix", img.read("/etc/hostname").strip())


def load_boards(repo):
    """Parse image/boards/*.conf -> {board: {key: value}}."""
    boards = {}
    boards_dir = Path(repo, "image/boards")
    for path in (*sorted(boards_dir.glob("*.conf")), *sorted(boards_dir.glob("*/board.conf"))):
        name = os.path.splitext(os.path.basename(path))[0]
        meta = {}
        with open(path) as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                meta[k.strip()] = v.strip()
        boards[meta.get("BOARD", name)] = meta
    return boards


def image_board(img):
    release = img.read("/etc/couchmix-release", "")
    m = re.search(r"^BOARD=(\S+)$", release, re.M)
    if not m:
        raise SystemExit("FAIL /etc/couchmix-release names no BOARD")
    return m.group(1)


def image_family(img):
    release = img.read("/etc/couchmix-release", "")
    m = re.search(r"^BOARD_FAMILY=(\S+)$", release, re.M)
    if not m:
        raise SystemExit("FAIL /etc/couchmix-release names no BOARD_FAMILY")
    return m.group(1)


def check_units(img, family):
    check("default target multi-user", (img.link("/etc/systemd/system/default.target") or "").endswith(
        "multi-user.target"), img.link("/etc/systemd/system/default.target") or "none")
    check("getty@tty1 enabled", bool(img.wanted("getty@tty1.service")), ", ".join(img.wanted("getty@tty1.service")))
    auto = img.read("/etc/systemd/system/getty@tty1.service.d/autologin.conf", "")
    check("autologin as the user on tty1", f"--autologin {USER} " in auto, auto.strip().replace("\n", " | "))
    bad_dropins = []
    tty1_exec = None
    merged_dropins = {}
    for d in ("/usr/lib/systemd/system/getty@.service.d", "/usr/lib/systemd/system/getty@tty1.service.d",
              "/etc/systemd/system/getty@.service.d", "/etc/systemd/system/getty@tty1.service.d"):
        for f in sorted(glob.glob(img.p(d + "/*.conf"))):
            merged_dropins[os.path.basename(f)] = d + "/" + os.path.basename(f)
    for name in sorted(merged_dropins):
        rel = merged_dropins[name]
        txt = img.read(rel, "")
        if "--autologin root" in txt:
            bad_dropins.append(rel)
        for line in txt.splitlines():
            if line.startswith("ExecStart=") and line != "ExecStart=":
                tty1_exec = f"{rel}: {line}"
    for f in sorted(glob.glob(img.p("/etc/systemd/system/serial-getty@.service.d/*.conf"))):
        rel = "/etc/systemd/system/serial-getty@.service.d/" + os.path.basename(f)
        if "--autologin root" in img.read(rel, ""):
            bad_dropins.append(rel)
    check("no root autologin drop-ins", not bad_dropins, ", ".join(bad_dropins))
    check("effective tty1 ExecStart autologins as the user",
          tty1_exec is not None and f"--autologin {USER} " in tty1_exec, tty1_exec or "none")
    fb = img.wanted("couchmix-firstboot.service")
    check("couchmix-firstboot enabled", fb == ["multi-user.target.wants/couchmix-firstboot.service"], ", ".join(fb))
    unit = img.read("/etc/systemd/system/couchmix-firstboot.service", "")
    check("couchmix-firstboot runs for the user", f"/usr/local/libexec/couchmix-firstboot {USER}\n" in unit)
    fbs = img.p("/usr/local/libexec/couchmix-firstboot")
    check("couchmix-firstboot root's", os.path.exists(fbs) and os.stat(fbs).st_uid == 0
          and stat.S_IMODE(os.stat(fbs).st_mode) == 0o755)
    for u in ("ssh.service", "sshd.service", "ssh.socket"):
        check(f"{u} not enabled", not img.wanted(u), ", ".join(img.wanted(u)))
    if family == "rpi":
        check("sshswitch masked", img.link("/etc/systemd/system/sshswitch.service") == "/dev/null",
              img.link("/etc/systemd/system/sshswitch.service") or "not masked")
        check("userconfig (the rename wizard) not enabled", not img.wanted("userconfig.service"))
        check("no sshd rename banner", not img.exists("/etc/ssh/sshd_config.d/rename_user.conf"))
    elif family == "armbian-rk3588" and img.exists("/etc/armbian-release"):
        for u in ("armbian-firstrun.service", "armbian-ramlog.service"):
            check(f"{u} masked", img.link(f"/etc/systemd/system/{u}") == "/dev/null",
                  img.link(f"/etc/systemd/system/{u}") or "not masked")
        check("no /root/.not_logged_in_yet", not img.exists("/root/.not_logged_in_yet"))
    check("cloud-init off", img.exists("/etc/cloud/cloud-init.disabled")
          or (not img.exists("/etc/cloud") and not img.wanted("cloud-init.service")))
    preset = img.read("/etc/systemd/system-preset/00-couchmix.preset", "")
    check("the first boot enables nothing by preset", "disable *" in preset.splitlines(),
          "no 00-couchmix.preset" if not preset else "")
    for u in ("NetworkManager.service", "bluetooth.service", "avahi-daemon.service"):
        check(f"{u} enabled", bool(img.wanted(u)))
    check_devmode_boot(img)
    for u in ("couchmix-devmode@.service", "couchmix-wifi-country@.service"):
        check(f"{u} not enabled (started through polkit only)", not img.wanted(u.replace("@", "@*")))


def check_devmode_boot(img):
    """The image ships developer mode off and clean (check_session):
    couchmix-devmode-boot turns it on at the console's first boot, when
    there's no state yet, after the SSH host keys are made."""
    dm = img.wanted("couchmix-devmode-boot.service")
    check("couchmix-devmode-boot enabled (developer mode on at the first boot, or a key on the boot partition)",
          dm == ["multi-user.target.wants/couchmix-devmode-boot.service"], ", ".join(dm))
    unit = img.read("/etc/systemd/system/couchmix-devmode-boot.service", "")
    conds = sorted(ln for ln in unit.splitlines() if ln.startswith("ConditionPathExists="))
    want = sorted([f"ConditionPathExists=|{d}/{f}" for f in CARD_FILES for d in CARD_DIRS]
                  + ["ConditionPathExists=|!/var/lib/couchmix-devmode/state.json"])
    check("couchmix-devmode-boot runs with no developer mode state (on by default) or a file on the card",
          conds == want, " | ".join(conds))
    after = next((ln.split("=", 1)[1].split() for ln in unit.splitlines() if ln.startswith("After=")), [])
    check("couchmix-devmode-boot after the SSH host keys are made",
          {"regenerate_ssh_host_keys.service", "couchmix-firstboot.service"} <= set(after), " ".join(after))
    before = [w for ln in unit.splitlines() if ln.startswith("Before=") for w in ln.split("=", 1)[1].split()]
    check("couchmix-devmode-boot before NetworkManager (the card's Wi-Fi network) and ssh",
          {"NetworkManager.service", "ssh.service"} <= set(before), " ".join(before))


def check_boot_marker(img):
    """couchmix-boot.txt on the boot partition (the card's, img.card): what
    the dev kit's prepare-card finds a Couchmix card by. Its first line,
    exactly; no card file of developer mode's left there by the build."""
    try:
        with open(os.path.join(img.card, "couchmix-boot.txt"), encoding="utf-8") as f:
            first = f.readline()
    except OSError as e:
        first = f"({e.strerror})"
    check("couchmix-boot.txt on the boot partition, its first line the marker", first == "couchmix-boot 1\n",
          repr(first))
    left = [f for f in CARD_FILES if os.path.lexists(os.path.join(img.card, f))]
    check("no card files of developer mode's on the boot partition", not left, ", ".join(left))


def check_card_mount(img):
    """armbian-rk3588: the image's own FAT partition (image/card-part.sh),
    which a computer can read where it can't Armbian's ext4 /boot, mounted
    at /boot/couchmix-card by its partition GUID, root's alone, without
    holding up a boot that hasn't it, and before developer mode's boot
    unit reads it."""
    lines = [ln.split() for ln in img.read("/etc/fstab", "").splitlines()
             if ln.strip() and not ln.lstrip().startswith("#")]
    mine = [f for f in lines if len(f) >= 4 and f[1] == "/boot/couchmix-card"]
    opts = mine[0][3].split(",") if len(mine) == 1 else []
    want_opts = {
        "nofail", "umask=0077",
        "x-systemd.before=couchmix-firstboot.service",
        "x-systemd.before=couchmix-devmode-boot.service",
    }
    partuuid_ok = (len(mine) == 1 and re.fullmatch(r"PARTUUID=[0-9a-f-]{36}", mine[0][0]) is not None
                   and (img.card_partuuid is None or mine[0][0].lower() == f"partuuid={img.card_partuuid}"))
    if img.ab:
        partuuid_ok = len(mine) == 1 and mine[0][0] == "PARTLABEL=COUCHMIX"
        want_opts = {"umask=0077"}
        check("persistent DATA mount", any(f[:3] == ["PARTLABEL=DATA", "/data", "ext4"] for f in lines))
    check("fstab: the card's partition at /boot/couchmix-card",
          partuuid_ok and mine[0][2] == "vfat" and want_opts <= set(opts),
          " | ".join(" ".join(f) for f in mine) or "none")
    check("/boot/couchmix-card there to mount it on", os.path.isdir(img.p("/boot/couchmix-card")))


def check_devmode_off(img):
    """Shipped off and clean: the console turns developer mode on at its
    first boot (couchmix-devmode-boot, for want of a state), never the
    image. A state here would keep it off on every console made from it."""
    check("developer mode off: no setup.sh mark", not img.exists("/etc/couchmix/devmode-setup-sh"))
    check("developer mode off: no state (on at the first boot)", not img.exists("/var/lib/couchmix-devmode/state.json"))
    check("developer mode off: no sudo rule, no sshd drop-in", not img.exists("/etc/sudoers.d/couchmix-dev")
          and not img.exists("/etc/ssh/sshd_config.d/00-couchmix-dev.conf"))


def check_session(img, repo, family):
    units = "/opt/couchmix/units" if img.ab else f"{HOME}/.config/systemd/user"
    for u in USER_UNITS:
        check(f"user unit {u}", img.exists(f"{units}/{u}"))
        if img.ab:
            check(f"system-installed user unit {u}", img.link(f"/usr/lib/systemd/user/{u}") == f"{units}/{u}")
    with open(os.path.join(repo, "launcher/systemd/couchmix-launcher.service")) as f:
        check("the Qt launcher's unit", img.read(f"{units}/couchmix-launcher.service", "") == f.read().replace("%h/couchmix-launcher", img.code("launcher") if img.ab else "%h/couchmix-launcher"))
    for f in ("rc.xml", "autostart", "environment"):
        with open(os.path.join(repo, "console/pi/labwc", f)) as fh:
            check(f"labwc {f}", img.read(f"/etc/xdg/labwc/{f}" if img.ab else f"{HOME}/.config/labwc/{f}", "") == fh.read())
    check("labwc on the autologin tty", "couchmix-labwc" in img.read("/etc/profile.d/couchmix-session.sh" if img.ab else f"{HOME}/.bash_profile", ""))
    with open(os.path.join(repo, "console/pi/boot/getty-tty1.conf")) as f:
        check("getty@tty1 drop-in", img.read("/etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf", "")
              == f.read())
    ours = img.read("/etc/systemd/system/systemd-user-sessions.service", "")
    check("systemd-user-sessions without network.target", ours.startswith("# Made by couchmix-console/pi/setup.sh")
          and "network.target" not in ours.split("\n", 1)[-1])
    # The reboot fallback: real here, a dry run only on
    # the dev Pi (setup.sh's file) and with developer mode's system access
    # (its extras').
    check("no reboot-dry-run file: a crash-looping launcher reboots the console",
          not img.exists(f"{HOME}/.config/couchmix/reboot-dry-run"))
    with open(os.path.join(repo, "console/pi/systemd/couchmix-reboot@.service")) as f:
        reboot = f.read()
    check("couchmix-reboot@ as in the repo: systemctl reboot unless the dry-run file is there",
          img.read(f"{units}/couchmix-reboot@.service", "") == reboot and "systemctl reboot" in reboot
          and "reboot-dry-run" in reboot)
    for u in ("couchmix-launcher.service", "couchmix-supervisor.service"):
        text = img.read(f"{units}/{u}", "")
        check(f"{u}: the reboot when restarting stops working", "OnFailure=couchmix-reboot@%n.service" in text
              and "RestartMode=direct" in text and "StartLimitBurst=" in text)
    marker = img.p(f"{HOME}/couchmix/first-setup")
    check("first-time setup marker", os.path.exists(marker) and os.stat(marker).st_uid == UID)
    # The time zone: the base OS's until it's
    # looked up, once the console is online, while this marker is there.
    marker = img.p(f"{HOME}/couchmix/time-zone-auto")
    check("the time zone's never-chosen marker, the user's", os.path.isfile(marker)
          and os.stat(marker).st_uid == UID)
    zone = img.link("/etc/localtime") or ""
    if family == "rpi":
        check("the time zone Raspberry Pi OS's own (none baked in)", zone.endswith("/zoneinfo/Europe/London"), zone)
    else:
        check("the time zone the base OS's own (none baked in)", "/zoneinfo/" in zone, zone)


def check_code(img):
    revs = {}
    for d in ("couchmix-console", "couchmix-launcher", "couchmix-system"):
        revs[d] = img.read(f"{img.code(d.removeprefix('couchmix-'))}/REVISION", "").strip()
    check("code revisions", len(set(revs.values())) == 1 and "" not in revs.values(),
          ", ".join(f"{k} {v}" for k, v in revs.items()))
    release = img.read("/etc/couchmix-release", "")
    check("/etc/couchmix-release", f"REVISION={revs['couchmix-console']}\n" in release,
          release.replace("\n", " | ").strip())
    not_users, caches = [], []
    for top in (HOME,):
        for dirpath, dirnames, filenames in os.walk(img.p(top)):
            for n in dirnames + filenames:
                full = os.path.join(dirpath, n)
                if os.lstat(full).st_uid != UID:
                    not_users.append(os.path.relpath(full, img.root))
                if n in ("__pycache__", ".cache"):
                    caches.append(os.path.relpath(full, img.root))
    check("everything in the home is the user's", not not_users, ", ".join(not_users[:10]))
    check("no caches in the home", not caches, ", ".join(caches[:10]))
    for source in ("dev", "github"):
        directory = img.p(f"{HOME}/couchmix/{source}")
        check(f"empty {source} game directory", os.path.isdir(directory) and not os.listdir(directory))
    check("development diagnostics excluded", not img.exists(f"{img.code('console')}/carts"))
    r = img.run("python3", "-B", "-c",
                "import sqlite3, ssl, tarfile, zipfile, zlib; "
                "assert ssl.create_default_context().get_ca_certs(); "
                "sqlite3.connect(':memory:').execute('SELECT 1')")
    check("GitHub release HTTPS, SQLite cache and unpacking libraries", r.returncode == 0, r.stderr.strip())
    check("Git absent from the console image", not img.exists("/usr/bin/git"))
    r = img.run("python3", "-B", f"{img.code('console')}/supervisor/couchmix_supervisor.py", "--help")
    check("the installed supervisor imports and accepts --home",
          r.returncode == 0 and "--home" in r.stdout, r.stderr.strip())
    for helper in ("couchmix-shim.so", "couchmix-wlproxy", "couchmix-audio-fader", "libVkLayer_couchmix_vram.so"):
        path = img.native(helper)
        check(f"{helper} installed", os.path.isfile(img.p(path)) and os.stat(img.p(path)).st_uid == (0 if img.ab else UID))
        r = img.run("ldd", path)
        check(f"{helper} has its libraries", r.returncode == 0 and "not found" not in r.stdout, r.stderr.strip())
    layer_path = img.native("VkLayer_couchmix_vram.json")
    check("Vulkan implicit layer manifest installed", img.exists(layer_path))
    multiarch = {"amd64": "x86_64-linux-gnu", "arm64": "aarch64-linux-gnu"}[
        json.loads(img.read("/etc/couchmix/device.json"))["arch"]]
    for lib in ("libSDL2-2.0.so.0", "libSDL3.so.0", "libEGL.so.1", "libGLESv2.so.2", "libvulkan.so.1",
                "libopenal.so.1", "libSDL2_mixer-2.0.so.0", "libSDL2_image-2.0.so.0", "libSDL2_ttf-2.0.so.0"):
        check(f"the couchmix-1 runtime's {lib}", bool(glob.glob(img.p(f"/usr/lib/{multiarch}/{lib}"))))
    r = img.run("sh", "-c", "command -v bwrap && python3 -c 'import seccomp'")
    check("the jail's bwrap and python3-seccomp", r.returncode == 0, r.stderr.strip()[-200:])
    check("addr2line, for local games' crash backtraces", os.path.exists(img.p("/usr/bin/addr2line")))
    lsto = img.p("/usr/local/libexec/couchmix-lsto")
    try:
        st = os.stat(lsto)
        cap = os.getxattr(lsto, "security.capability")
        check("couchmix-lsto root:<user's group> 0750", st.st_uid == 0 and st.st_gid == UID
              and stat.S_IMODE(st.st_mode) == 0o750, f"{st.st_uid}:{st.st_gid} {oct(stat.S_IMODE(st.st_mode))}")
        check("couchmix-lsto has cap_net_raw, and only it", cap == LSTO_CAP, cap.hex())
    except OSError as e:
        check("couchmix-lsto", False, str(e))
    r = img.run("python3", "-c", "from PySide6 import QtCore, QtQuick, QtNetwork; import evdev, dbus_fast; "
                "print('PySide6 on Qt', QtCore.qVersion())")
    check("the launcher's and services' Python modules import", r.returncode == 0,
          (r.stdout.strip().splitlines() or [""])[-1] + r.stderr.strip()[-300:])
    r = img.run("python3", "-c", f"import sys; sys.path.insert(0, '{img.code('system')}'); "
                "import couchmix_system.service, couchmix_system.devmode, couchmix_system.wificountry, "
                "couchmix_system.mdns")
    check("couchmix-system imports, developer mode's and the Wi-Fi country's parts too", r.returncode == 0,
          r.stderr.strip()[-300:])


def check_system(img, repo, family):
    for r in UDEV_RULES:
        if r == "64-couchmix-aic8800-usb.rules" and image_board(img) not in ("pi5", "rock5c"):
            continue
        check(f"udev {r}", img.exists(f"/etc/udev/rules.d/{r}"))
    for rule in ("63-couchmix-switch-hidraw.rules", "71-couchmix-pads.rules", "72-couchmix-hidraw.rules"):
        expected = (Path(repo) / "console/pi/udev" / rule).read_text()
        check(f"installed {rule} matches the repository", img.read(f"/etc/udev/rules.d/{rule}", "") == expected)
    for audio_path, audio_src, label in (
        ("/etc/wireplumber/wireplumber.conf.d/50-couchmix-no-capture.conf",
         "console/pi/wireplumber/50-couchmix-no-capture.conf",
         "WirePlumber capture disabled (50-couchmix-no-capture.conf, root's 0644)"),
        ("/etc/pipewire/pipewire.conf.d/50-couchmix-game-bus.conf",
         "console/pi/pipewire/50-couchmix-game-bus.conf", "dedicated game playback bus"),
        ("/etc/pipewire/pipewire-pulse.conf.d/50-couchmix-no-record.conf",
         "console/pi/pipewire/50-couchmix-no-record.conf",
         "pipewire-pulse record streams and module loading blocked (50-couchmix-no-record.conf, root's 0644)"),
    ):
        try:
            st = os.stat(img.p(audio_path))
            with open(os.path.join(repo, audio_src), "rb") as f:
                audio_same = f.read() == open(img.p(audio_path), "rb").read()
            check(label, st.st_uid == 0 and st.st_gid == 0 and stat.S_IMODE(st.st_mode) == 0o644 and audio_same,
                  f"{st.st_uid}:{st.st_gid} {oct(stat.S_IMODE(st.st_mode))}{'' if audio_same else ', differs'}")
        except OSError as e:
            check(label, False, str(e))
    gid = {l.split(":")[0]: int(l.split(":")[2]) for l in img.read("/etc/group").splitlines() if l}
    rules = dict(POLKIT_RULES)
    if family == "debian-amd64":
        rules["50-couchmix-install.rules"] = "system/root/50-couchmix-install.rules.in"
    if img.ab:
        rules["50-couchmix-updates.rules"] = "system/updater/50-couchmix-updates.rules"
    for name, src in rules.items():
        rule = f"/etc/polkit-1/rules.d/{name}"
        try:
            st = os.stat(img.p(rule))
            text = img.read(rule)
            same = src is None or text == open(os.path.join(repo, src)).read().replace("@USER@", USER)
            check(f"polkit {name} root:polkitd 0640, for the user", st.st_uid == 0 and st.st_gid == gid.get("polkitd")
                  and stat.S_IMODE(st.st_mode) == 0o640 and f'subject.user == "{USER}"' in text and same)
        except OSError as e:
            check(f"polkit {name}", False, str(e))
    for path, src, mode in HELPERS:
        try:
            st = os.stat(img.p(path))
            with open(os.path.join(repo, src), "rb") as f:
                same = f.read() == open(img.p(path), "rb").read()
            check(f"{path} root's {oct(mode)}, as in {src}", st.st_uid == 0 and st.st_gid == 0
                  and stat.S_IMODE(st.st_mode) == mode and same,
                  f"{st.st_uid}:{st.st_gid} {oct(stat.S_IMODE(st.st_mode))}{'' if same else ', differs'}")
        except OSError as e:
            check(path, False, str(e))
    rule = img.read("/etc/polkit-1/rules.d/50-couchmix-timedate.rules", "")
    actions = sorted(set(re.findall(r'"(org\.freedesktop\.[\w.-]+)"', rule)))
    check("polkit 50-couchmix-timedate.rules: the time zone only",
          actions == ["org.freedesktop.timedate1.set-timezone"] and "polkit.Result.YES" in rule, ", ".join(actions))
    conf = img.read("/etc/couchmix/devmode.conf", "")
    check("developer mode's user", f"\nuser={USER}\n" in "\n" + conf, conf.strip().replace("\n", " | "))
    check_devmode_off(img)
    rfkill = {os.path.basename(f): open(f).read().strip() for f in glob.glob(img.p("/var/lib/systemd/rfkill/*"))}
    wlan = {k: v for k, v in rfkill.items() if k.endswith(":wlan")}
    check("Wi-Fi not unblocked by a saved state (the country's helper does it)", all(v != "0" for v in wlan.values()),
          ", ".join(f"{k}={v}" for k, v in wlan.items()))
    if family == "rpi":
        # pi-gen saves the Pi 5 Bluetooth adapter's initial rfkill state.
        bt = rfkill.get("platform-107d50c000.serial:bluetooth")
        check("Pi 5 Bluetooth unblocked at boot", bt == "0", repr(bt))
    else:
        bt_blocked = {k: v for k, v in rfkill.items() if k.endswith(":bluetooth") and v != "0"}
        check("Bluetooth not blocked by a saved rfkill state", not bt_blocked,
              ", ".join(f"{k}={v}" for k, v in bt_blocked.items()))
    check("Wi-Fi power saving off", "wifi.powersave = 2" in img.read(
        "/etc/NetworkManager/conf.d/50-couchmix-wifi-powersave.conf", ""))
    check("watchdog", "RuntimeWatchdogSec=15s" in img.read("/etc/systemd/system.conf.d/couchmix-watchdog.conf", ""))
    conns = os.listdir(img.p("/etc/NetworkManager/system-connections"))
    check("no NetworkManager connections", not conns, ", ".join(conns))
    # NetworkManager here keeps what it joins as netplan files (90-NM-*).
    netplan = sorted(glob.glob(img.p("/etc/netplan/*")))
    nets = [os.path.basename(f) for f in netplan if "NM-" in os.path.basename(f)
            or re.search(r"\b(wifis|access-points|password|auth)\b", open(f, errors="replace").read())]
    check("no netplan networks (NetworkManager's 90-NM-*)", not nets,
          ", ".join(nets) or f"/etc/netplan: {', '.join(os.path.basename(f) for f in netplan) or 'empty'}")
    bt = os.listdir(img.p("/var/lib/bluetooth")) if os.path.isdir(img.p("/var/lib/bluetooth")) else []
    check("no Bluetooth adapters or pairings", not bt, ", ".join(bt))
    check("no NetworkManager secret key", not img.exists("/var/lib/NetworkManager/secret_key"))
    wpa = [f for f in glob.glob(img.p("/etc/wpa_supplicant/*.conf")) if "network={" in open(f).read()]
    check("no wpa_supplicant networks", not wpa, ", ".join(wpa))
    state = img.read("/var/lib/NetworkManager/NetworkManager.state", "")
    check("Wi-Fi radio on (world regulatory domain)", "WirelessEnabled=true" in state, state.strip().replace("\n", " | "))
    if family == "rpi":
        cmdline = open(os.path.join(img.boot, "cmdline.txt")).read().split()
        for want in ("cgroup_enable=memory", "video=HDMI-A-1:1920x1080@60", "quiet", "root=PARTLABEL=ROOT_A" if img.ab else "resize", "console=tty1"):
            check(f"cmdline.txt {want}", want in cmdline)
        check("cmdline.txt: no Wi-Fi country, no systemd.run", not any(
            w.startswith("cfg80211.ieee80211_regdom=") or w.startswith("systemd.run") for w in cmdline),
            " ".join(cmdline))
    elif family == "armbian-rk3588":
        armbian_path = os.path.join(img.boot, "armbianEnv.txt")
        if os.path.exists(armbian_path):
            kv = dict(l.split("=", 1) for l in open(armbian_path).read().splitlines()
                      if "=" in l and not l.lstrip().startswith("#"))
            extra = kv.get("extraargs", "").split()
            overlays = kv.get("overlays", "").split()
            user_overlays = kv.get("user_overlays", "").split()
            for want in ("cgroup_enable=memory", "video=HDMI-A-1:1920x1080@60", "quiet"):
                check(f"armbianEnv.txt extraargs {want}", want in extra, kv.get("extraargs", ""))
            check("armbianEnv.txt: panthor-gpu overlay enabled",
                  "panthor-gpu" in overlays and kv.get("overlay_prefix") == "rockchip-rk3588",
                  f"overlay_prefix={kv.get('overlay_prefix')} overlays={kv.get('overlays')}")
            board = image_board(img)
            dtb = {"rock5c": "rk3588s-rock-5c", "opi5b": "rk3588s-orangepi-5b"}[board]
            check("board device tree selected and installed", kv.get("fdtfile") == f"rockchip/{dtb}.dtb"
                  and img.run("test", "-s", f"/boot/dtb/rockchip/{dtb}.dtb").returncode == 0)
            for overlay in ("couchmix-watchdog", "couchmix-no-hdmi-cec"):
                check(f"{overlay} overlay enabled and installed", overlay in user_overlays
                      and Path(img.boot, "overlay-user", overlay + ".dtbo").is_file())
            check("armbianEnv.txt: quiet serial console", kv.get("verbosity") == "1" and kv.get("console") == "serial",
                  f"verbosity={kv.get('verbosity')} console={kv.get('console')}")
            check("armbianEnv.txt: no Wi-Fi country",
                  not any(w.startswith("cfg80211.ieee80211_regdom=") for w in extra), kv.get("extraargs", ""))
        else:
            check("RK3588 boot configuration (armbianEnv.txt)", False, f"none in {img.boot}")
    seeds = [s for s in SEEDS if os.path.lexists(os.path.join(img.boot, s))]
    check("no Imager or cloud-init seed files on the boot partition", not seeds, ", ".join(seeds))
    if img.ab or family != "rpi":
        check_card_mount(img)
    check_boot_marker(img)
    # Per-device state, which the first boot makes.
    check("machine-id uninitialized (first boot)", img.read("/etc/machine-id", "") == "uninitialized\n",
          repr(img.read("/etc/machine-id", "")))
    check("no baked-in D-Bus machine-id", not img.exists("/var/lib/dbus/machine-id")
          or img.link("/var/lib/dbus/machine-id") == "/etc/machine-id")
    keys = glob.glob(img.p("/etc/ssh/ssh_host_*"))
    check("no SSH host keys", not keys, ", ".join(os.path.basename(k) for k in keys))
    for f in ("/var/lib/systemd/random-seed", "/var/lib/systemd/credential.secret"):
        check(f"no {f}", not img.exists(f))
    check("no linger yet (first boot's)", not glob.glob(img.p("/var/lib/systemd/linger/*")))
    # Caches and the build's leftovers.
    lists = [f for f in os.listdir(img.p("/var/lib/apt/lists")) if f not in ("lock", "partial", "auxfiles")]
    check("no apt lists", not lists, ", ".join(lists[:5]))
    debs = glob.glob(img.p("/var/cache/apt/archives/*.deb")) + glob.glob(img.p("/var/cache/apt/*.bin"))
    check("no apt caches", not debs, ", ".join(os.path.basename(d) for d in debs[:5]))
    for f in ("/root/.cache", "/var/lib/couchmix-image", "/usr/sbin/policy-rc.d"):
        check(f"no {f}", not img.exists(f))
    resolv = img.read("/etc/resolv.conf", "")
    if family == "rpi":
        check("resolv.conf as the base image had it", resolv == "nameserver 8.8.8.8\n", repr(resolv))
    else:
        check("resolv.conf not Docker's build resolver", "127.0.0.11" not in resolv, repr(resolv))
    logs = [os.path.relpath(os.path.join(d, f), img.root) for d, _, fs in os.walk(img.p("/var/log")) for f in fs
            if os.lstat(os.path.join(d, f)).st_size > 0 and not os.path.islink(os.path.join(d, f))]
    check("the build's logs empty", not logs, ", ".join(logs[:5]))
    tmp = os.listdir(img.p("/tmp")) + os.listdir(img.p("/var/tmp"))
    check("/tmp and /var/tmp empty", not tmp, ", ".join(tmp))


def check_packages(img, repo, records, family, unified=False):
    steps = open(os.path.join(repo, "console/pi/steps/packages.sh")).read()
    console = shell_array(steps, "PKGS_CONSOLE")
    if family == "armbian-rk3588":
        console += shell_array(steps, "PKGS_ARMBIAN_RK3588")
    build = shell_array(steps, "PKGS_BUILD")
    with open(os.path.join(repo, "launcher/packages.txt")) as f:
        launcher = [l.strip() for l in f if l.strip() and not l.startswith("#")]
    have = dpkg_status(img)
    missing = [p for p in console + launcher if p not in have]
    check("the console's packages", not missing, ", ".join(missing) or f"{len(console) + len(launcher)} there")
    build_only = []
    has_build_record = bool(records and os.path.exists(os.path.join(records, "build-only-packages.txt")))
    if has_build_record:
        build_only = open(os.path.join(records, "build-only-packages.txt")).read().split()
    kept = sorted(p for p in set(build_only) if p in have)
    # Both Armbian (dkms) and Raspberry Pi OS Lite trixie (linux-headers-*)
    # ship make, gcc, and libc6-dev in the base image; customize.sh only removes
    # packages PKGS_BUILD itself added (recorded in build-only-packages.txt).
    has_base_toolchain = ("dkms" in have
                          or any(p.startswith("linux-headers-") for p in have))
    check("the build's packages gone, but libraries the image uses",
          has_build_record and (bool(build_only) or has_base_toolchain or unified)
          and all(not p.endswith("-dev") and p not in build for p in kept),
          f"{len(build_only) - len(kept)} removed, kept {', '.join(kept)}" if has_build_record else "no record")
    for p in build:
        if unified or (p.endswith("-dev") and (p in build_only or not has_base_toolchain)):
            check(f"no {p}", p not in have)
    check("openssh-server installed (developer mode starts it)", "openssh-server" in have)
    for p in ("sudo", "iw", "avahi-daemon", "polkitd", "tzdata", "wireless-regdb"):
        check(f"{p} installed", p in have)
    if family == "rpi":
        removed = list(REMOVED_FROM_BASE)
        if records and os.path.exists(os.path.join(records, "removed-from-base.txt")):
            removed = sorted(set(removed) | set(open(os.path.join(records, "removed-from-base.txt")).read().split()))
        left = [p for p in removed + ["rpi-connect"] if p in have]
        check("no Raspberry Pi Connect (rpi-connect-lite out, and what only it brought)", not left,
              ", ".join(left) or "removed: " + " ".join(removed))
        found = []
        for top in ("/usr/bin", "/usr/sbin", "/usr/lib/systemd", "/etc/systemd", "/etc/xdg", "/usr/share/doc"):
            for d, dirs, files in os.walk(img.p(top)):
                found += [os.path.relpath(os.path.join(d, n), img.root) for n in dirs + files if "rpi-connect" in n]
        check("no rpi-connect files or units left", not found, ", ".join(found[:8]))
    elif family == "armbian-rk3588":
        mali_fw = (img.exists("/lib/firmware/arm/mali/arch10.8/mali_csffw.bin")
                   or img.exists("/usr/lib/firmware/arm/mali/arch10.8/mali_csffw.bin"))
        check("Mali-G610 CSF firmware (mali_csffw.bin) installed for panthor", mali_fw)
        aic_wifi = bool(glob.glob(img.p("/lib/modules/*/updates/dkms/aic8800_fdrv_usb.ko"))
                        or glob.glob(img.p("/usr/lib/modules/*/updates/dkms/aic8800_fdrv_usb.ko")))
        aic_bt = bool(glob.glob(img.p("/lib/modules/*/updates/dkms/aic_btusb_usb.ko"))
                      or glob.glob(img.p("/usr/lib/modules/*/updates/dkms/aic_btusb_usb.ko")))
        if "BOARD=opi5b" in img.read("/etc/couchmix-release", "").splitlines():
            check("no ROCK 5C USB radio modules on Orange Pi", not aic_wifi and not aic_bt)
            for file in ("fw_bcm43752a2_pcie_ag.bin", "clm_bcm43752a2_pcie_ag.blob",
                         "nvram_ap6275p.txt", "config.txt", "BCM4362A2.hcd"):
                check(f"AP6275P {file}", img.run("test", "-s", "/usr/lib/firmware/ap6275p/" + file).returncode == 0)
            check("BlueZ firmware alias", img.link("/usr/lib/firmware/brcm/BCM4362A2.hcd")
                  == "../ap6275p/BCM4362A2.hcd")
            check("Bluetooth attaches on UART9", bool(img.wanted("couchmix-ap6275p-bluetooth.service"))
                  and "/dev/ttyS9 bcm43xx" in img.read("/usr/lib/systemd/system/couchmix-ap6275p-bluetooth.service", ""))
            check("AP6275P kernel drivers loaded", set(img.read("/etc/modules-load.d/couchmix-ap6275p.conf", "").split())
                  == {"bcmdhd", "hci_uart"})
            for module in ("bcmdhd", "hci_uart"):
                abis = list(Path(img.p("/usr/lib/modules")).iterdir())
                check(f"{module} resolves for installed kernel", len(abis) == 1
                      and img.run("modprobe", "--set-version", abis[0].name, "--show-depends", module).returncode == 0)
        else:
            check("AIC8800D80 Wi-Fi and Bluetooth kernel modules installed", aic_wifi and aic_bt,
                  f"wifi={aic_wifi} bt={aic_bt}")
            if unified:
                check("AIC8800 USB firmware and loader",
                      any(Path(img.p("/usr/lib/firmware/aic8800_fw/USB")).rglob("*.bin"))
                      and bool(glob.glob(img.p("/usr/lib/modules/*/updates/dkms/aic_load_fw_usb.ko"))))
        libmali = [p for p in have if p.startswith("libmali")]
        check("no proprietary Rockchip libmali blob (upstream Mesa panfrost/panvk used)", not libmali,
              ", ".join(libmali))


def check_game_network(img):
    script = Path(__file__).resolve().parents[1] / "check-network-modules.py"
    result = subprocess.run([sys.executable, str(script), img.root], capture_output=True, text=True)
    check("game networking kernel modules", result.returncode == 0, result.stderr.strip())


def debian_candidate(policy, package, version, mesa):
    """Verify the selected version and every archive advertising that version."""
    if not version:
        return False
    block = re.search(rf"^{re.escape(package)}:\n((?:[ \t].*\n?)+)", policy, re.M)
    if not block or f"  Candidate: {version}\n" not in block[1]:
        return False
    selected = re.search(rf"^ \*\*\* {re.escape(version)} -?\d+\n((?: {{8}}.*\n?)+)", block[1], re.M)
    if not selected:
        return False
    sources = [line.split() for line in selected[1].splitlines() if "/var/lib/dpkg/status" not in line]
    suite = r"trixie-backports" if mesa else r"trixie(?:-security|-updates)?"
    archive = r"https?://(?:deb\.debian\.org/debian(?:-security)?|snapshot\.debian\.org/archive/debian(?:-security)?/\d{8}T\d{6}Z)/?"
    return bool(sources) and all(len(row) == 5 and re.fullmatch(archive, row[1])
                                 and re.fullmatch(suite + "/main", row[2]) and row[4] == "Packages" for row in sources)


def check_vendor_inputs(img, repo, board, records, vendor, hostname, packages):
    meta = load_boards(repo)[board]
    with Path(repo, "image/boards", board, meta["BSP_LOCK"]).open() as stream:
        locked = list(csv.DictReader(stream, delimiter="\t"))
    versions = {row["package"]: row["version"] for row in locked}
    have = dpkg_status(img)
    check(f"{vendor} package versions", all(pkg in versions and have.get(pkg) == versions[pkg] for pkg in packages))
    key = f"/usr/share/keyrings/couchmix-{vendor}.gpg"
    check_root_files(img, repo, [(key, f"image/keys/{vendor}.gpg", 0o644)])
    source = img.read(f"/etc/apt/sources.list.d/{vendor}.list", "")
    check(f"{vendor} repository authenticated", f"[signed-by={key}] https://{hostname}" in source)
    prefs = img.read(f"/etc/apt/preferences.d/60-couchmix-{vendor}", "")
    expected = {f"Package: {pkg}\nPin: version {versions[pkg]}\nPin-Priority: 990"
                for pkg in packages if pkg in versions}
    expected.add(f"Package: *\nPin: origin {hostname}\nPin-Priority: -1")
    check(f"{vendor} repository default-deny and exact exceptions", set(prefs.strip().split("\n\n")) == expected)
    if records:
        record = Path(records, "bsp.tsv")
        rows = []
        if record.is_file():
            with record.open() as stream:
                rows = list(csv.DictReader(stream, delimiter="\t"))
        check("BSP input hashes and provenance", len(rows) == len(locked) and all(
            all(row.get(k) == v for k, v in lock.items())
            and row.get("mirror") == meta["BSP_MIRROR"].rstrip("/") + "/" + quote(lock["filename"])
            and row.get("obtained_from") in ("cache", lock["upstream"], row["mirror"])
            for row, lock in zip(rows, locked)))
        pref_file = Path(records, "apt-preferences.txt")
        sources = Path(records, "apt-sources.list")
        check("vendor APT configuration recorded", bool(source and prefs)
              and pref_file.is_file() and prefs in pref_file.read_text()
              and sources.is_file() and source in sources.read_text())


def check_unified(img, repo, board, records):
    have = dpkg_status(img)
    missing = [p for p in have if not Path(img.p(f"/usr/share/doc/{p}/copyright")).is_file()]
    check("installed package copyrights", not missing, ", ".join(missing[:10]))
    check("Debian Mesa baseline", re.match(r"(?:[0-9]+:)?26\.1\.", have.get("libgl1-mesa-dri", "")))
    check("Debian labwc baseline", have.get("labwc", "").split("-")[0] == "0.8.3")
    branding = img.read("/etc/os-release", "") + img.read("/etc/motd", "")
    check("console identity", img.read("/etc/hostname", "").strip() == "couchmix"
          and not re.search(r"armbian|raspberry pi os|raspbian", branding, re.I))
    check("build records present", bool(records))
    if records:
        sources = Path(records, "apt-sources.list")
        check("APT source record", sources.is_file() and "trixie" in sources.read_text())
        packages = Path(records, "packages.tsv")
        rows = [line.split("\t") for line in packages.read_text().splitlines()] if packages.exists() else []
        recorded = {row[0].split(":")[0]: row[1] for row in rows if len(row) >= 2}
        check("package version record", all(recorded.get(pkg) == ver for pkg, ver in have.items()))
        apt_policy = Path(records, "apt-policy.txt")
        policy = apt_policy.read_text() if apt_policy.is_file() else ""
        mesa = ("libegl-mesa0", "libgbm1", "libgl1-mesa-dri", "mesa-vulkan-drivers")
        for pkg in (*mesa, "labwc", "pipewire", "bluez", "network-manager", "libc6"):
            check(f"{pkg} candidate from Debian", debian_candidate(policy, pkg, have.get(pkg), pkg in mesa))
    if board in ("rock5c", "opi5b"):
        uboot = "linux-u-boot-" + {"rock5c": "rock-5c", "opi5b": "orangepi5b"}[board] + "-vendor"
        check_vendor_inputs(img, repo, board, records, "armbian", "apt.armbian.com",
                            ("linux-image-vendor-rk35xx", "linux-dtb-vendor-rk35xx", uboot))
        check("no vendor build toolchain", "dkms" not in have and not any(p.startswith("linux-headers-") for p in have))
        marker = Path(img.card, "couchmix-boot.txt")
        check("recovery media identifies the board", marker.is_file()
              and marker.read_text().splitlines()[:2] == ["couchmix-boot 1", f"board={board}"])
    if board == "x86_64":
        check_root_files(img, repo, [
            ("/usr/local/libexec/couchmix-install-disk", "system/couchmix_system/installer.py", 0o755),
            ("/usr/share/polkit-1/actions/io.couchmix.install.policy", "system/root/io.couchmix.install.policy", 0o644),
            ("/usr/local/lib/couchmix-updater/grub.cfg.in", "image/boards/x86_64/grub.cfg.in", 0o644),
        ])
        slot = img.read("/boot/couchmix-slot.cfg", "")
        check("slot A boots its signed kernel with the selected GPT identity",
              "root=PARTUUID=$couchmix_root_uuid" in slot and "couchmix.slot=A" in slot)
        rc = subprocess.run([sys.executable, str(Path(repo, "image/check-hardware-policy.py")), img.root])
        check("x86 kernel, microcode, firmware and package policy", rc.returncode == 0)


def platform_files(board):
    lib = "/usr/local/lib/couchmix-platform"
    profile = f"image/boards/{board}/device.json"
    return [
        ("/etc/couchmix/device.json", profile, 0o644),
        ("/usr/local/bin/couchmix-hw-check", "console/pi/couchmix-hw-check", 0o755),
        (lib + "/bootargs.py", "system/couchmix_system/bootargs.py", 0o644),
        (lib + "/device.py", "system/couchmix_system/device.py", 0o644),
        (f"{lib}/profiles/{board}.json", profile, 0o644),
    ]


def check_root_files(img, repo, files):
    for dest, src, mode in files:
        path = Path(img.p(dest))
        try:
            st = path.lstat()
            ok = stat.S_ISREG(st.st_mode) and st.st_uid == st.st_gid == 0 and stat.S_IMODE(st.st_mode) == mode
            if ok:
                ok = path.read_bytes() == Path(repo, src).read_bytes() if src else st.st_size > 0
            check(f"{dest} root-owned, mode {mode:o}, expected content", ok)
        except OSError as exc:
            check(dest, False, str(exc))


def check_ab(img, repo, board):
    systemd = "/etc/systemd/system"
    lib = "/usr/local/lib/couchmix-updater"
    files = [
        ("/usr/local/libexec/couchmix-updater-root", "system/updater/couchmix-updater-root", 0o755),
        ("/usr/local/libexec/couchmix-data", "image/ab/data.py", 0o755),
        ("/usr/local/libexec/couchmix-dev-override", "image/ab/dev-override", 0o755),
        ("/usr/local/libexec/couchmix-firstboot", "image/spike/firstboot.py", 0o755),
        (lib + "/board_slot.py", f"image/boards/{board}/slot.py", 0o644),
        *platform_files(board),
        (systemd + "/emergency.service.d/50-couchmix.conf", "system/updater/couchmix-update-emergency.conf", 0o644),
        ("/etc/couchmix/update-keys/update-signers", None, 0o644),
    ]
    if board != "x86_64":
        files.append((systemd + "/couchmix-grow-data.service", "image/ab/couchmix-grow-data.service", 0o644))
        data = [row.split() for row in img.read("/etc/fstab", "").splitlines()
                if row.startswith("PARTLABEL=DATA ")]
        check("DATA grows before dependent mounts", len(data) == 1 and len(data[0]) == 6
              and "x-systemd.requires=couchmix-grow-data.service" in data[0][3].split(",")
              and data[0][5] == "0")
    for source, names in (("system/updater", ["apply", "earlyboot", "service"]),
                          ("console/updater", ["artifacts", "slots", "healthcheck"])):
        files.extend((f"{lib}/{name}.py", f"{source}/{name}.py", 0o644) for name in names)
    for unit in ("confirm", "deadline", "install", "rollback"):
        name = f"couchmix-update-{unit}.service"
        files.append((f"{systemd}/{name}", f"system/updater/{name}", 0o644))
        check(f"{name} enablement", bool(img.wanted(name)) == (unit in ("confirm", "deadline")))
    for name in ("couchmix-data.service", "couchmix-profile.service", "couchmix-profile.path", "couchmix-wifi-restore.service"):
        files.append((f"{systemd}/{name}", f"image/ab/{name}", 0o644))
    check_root_files(img, repo, files)
    # The files alone do not protect the installation if a service or trust
    # directory is replaceable by the console user.
    protected = {Path(img.p(str(parent))) for path, _, _ in files for parent in Path(path).parents}
    app = Path(img.p("/opt/couchmix"))
    protected.update((app, app.parent))
    protected.update(app.rglob("*"))
    insecure = []
    for path in protected:
        if not os.path.lexists(path):
            insecure.append(str(path.relative_to(img.root)))
            continue
        st = path.lstat()
        if st.st_uid != 0 or st.st_gid != 0 or (not path.is_symlink() and st.st_mode & 0o022):
            insecure.append(str(path.relative_to(img.root)))
    check("root-only update and installed code ownership", not insecure, ", ".join(sorted(insecure)[:8]))
    release = dict(line.split("=", 1) for line in img.read("/etc/couchmix-release").splitlines() if "=" in line)
    check("factory slot A metadata", release.get("SLOT") == "A"
          and re.fullmatch(r"[0-9a-f]{40}", release.get("REVISION", "")) is not None
          and re.fullmatch(r"\d+\.\d+\.\d+(?:-(?:beta|rc|dev|0\.dev)\.\d+)?", release.get("VERSION", "")) is not None)
    binds = [line.split() for line in img.read("/etc/fstab").splitlines() if line.startswith("/data/")]
    expected = {HOME, "/etc/NetworkManager/system-connections", "/etc/netplan", "/var/lib/NetworkManager",
                "/var/lib/bluetooth", "/var/lib/couchmix-devmode", "/etc/couchmix/devmode.conf",
                "/var/lib/systemd/rfkill", "/var/lib/systemd/linger", "/var/lib/systemd/timesync", "/var/log/journal"}
    check("persistent bind mounts depend on DATA initialization",
          expected == {fields[1] for fields in binds if len(fields) >= 4
                       and {"bind", "x-systemd.requires=couchmix-data.service"} <= set(fields[3].split(","))})
    check("zstd available for OTA", img.run("zstd", "--version").returncode == 0)


def packaged(path):
    """Match the source exclusions in customize.sh and the deploy scripts."""
    tree, _, relative = path.partition("/")
    *dirs, name = relative.split("/")
    if tree not in ("console", "launcher", "system") or not name:
        return False
    if "tests" in dirs or "__pycache__" in dirs:
        return False
    if tree in ("console", "system") and "sim" in dirs:
        return False
    if tree in ("console", "launcher") and "results" in dirs:
        return False
    if tree == "system" and dirs and dirs[0] == "pi":
        return False
    if tree == "console":
        if dirs and dirs[0] in ("bench", "carts"):
            return False
        if name.startswith("test_") and name.endswith(".py"):
            return False
        return path not in ("console/bt/Dockerfile.test", "console/bt/run-tests.sh", "console/runner/couchmix-shim.so",
                            "console/runner/couchmix-wlproxy", "console/runner/couchmix-audio-fader",
                            "console/runner/libVkLayer_couchmix_vram.so")
    return True


def check_git_files(img, git_files):
    """Check the payload on every build and compare with Git when available."""
    trees = {"console": "couchmix-console", "launcher": "couchmix-launcher", "system": "couchmix-system"}
    have = set()
    for src, dest in trees.items():
        top = img.p(img.code(src))
        for d, _, fs in os.walk(top):
            for f in fs:
                rel = os.path.relpath(os.path.join(d, f), top)
                if rel != "REVISION":
                    have.add(f"{src}/{rel}")
    excluded = sorted(path for path in have if not packaged(path))
    check("development files excluded from the installed code", not excluded, ", ".join(excluded[:8]))
    if not git_files:
        return
    with open(git_files) as files:
        want = {path for path in files.read().splitlines() if packaged(path)}
    extra, missing = sorted(have - want), sorted(want - have)
    check("Couchmix's code is git's files at its revision", not extra and not missing,
          f"{len(have)} files" if not extra and not missing else
          f"not git's: {' '.join(extra[:8])}; missing: {' '.join(missing[:8])}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root")
    ap.add_argument("--boot")
    ap.add_argument("--card", help="the card's own partition (armbian-rk3588), if not --boot")
    ap.add_argument("--card-partuuid", help="the card partition's GPT PARTUUID, verified against /etc/fstab")
    ap.add_argument("--repo")
    ap.add_argument("--records")
    ap.add_argument("--git-files")
    a = ap.parse_args()
    if not (a.root and a.boot and a.repo):
        ap.error("--root, --boot and --repo")
    img = Image(a.root, a.boot, a.card, a.card_partuuid)
    boards = load_boards(a.repo)
    board = image_board(img)
    family = image_family(img)
    if board not in boards or family != boards[board]["BOARD_FAMILY"]:
        raise SystemExit(f"FAIL unsupported board and family in /etc/couchmix-release: {board} ({family})")
    print(f"-- board: {board} ({family})")
    print("-- user"); check_user(img)
    print("-- units"); check_units(img, family)
    print("-- session"); check_session(img, a.repo, family)
    print("-- code"); check_code(img); check_git_files(img, a.git_files)
    print("-- system"); check_system(img, a.repo, family)
    unified = Path(a.repo, "image/boards", board, "board.conf").exists()
    print("-- packages"); check_packages(img, a.repo, a.records, family, unified)
    if img.ab:
        print("-- A/B updater")
        check_ab(img, a.repo, board)
    else:
        check_root_files(img, a.repo, platform_files(board))
    check_game_network(img)
    if unified:
        check_unified(img, a.repo, board, a.records)
    fails = results.count("FAIL")
    print(f"\n{len(results)} checks: {results.count('PASS')} passed, {fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
