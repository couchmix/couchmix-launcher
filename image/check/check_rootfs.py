#!/usr/bin/env python3
"""Checks a built image's filesystems, mounted read-only (image/check-rootfs.sh
mounts them in Docker and runs this there). Standard library only.

  check_rootfs.py --root R --boot B --repo REPO [--records DIR]
                  [--devpi-packages F] [--devpi-files F] [--git-files F]

Each check prints PASS, FAIL or WARN with what it saw; any FAIL exits 1.
The dev Pi's lists (from check-rootfs.sh, over ssh, read-only) add a
comparison: packages there and not in the image, and the other way round,
and Couchmix's files on each. --git-files (git's list of the files at the
image's revision, from check-rootfs.sh) checks Couchmix's code in the image
is exactly that.
"""

import argparse
import glob
import os
import re
import stat
import struct
import subprocess
import sys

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
              "63-couchmix-switch-hidraw.rules", "64-couchmix-aic8800-usb.rules", "71-couchmix-pads.rules")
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
# Out of the base image on purpose (image/customize.sh), with what only it
# brought (the build's removed-from-base.txt).
REMOVED_FROM_BASE = ("rpi-connect-lite",)
# Couchmix's own files outside the user's code, on the dev Pi and in the
# image: (path, where it's expected) with "both", "image" or "devpi".
COUCHMIX_FILES = [
    ("/etc/udev/rules.d/60-couchmix-uinput.rules", "both"),
    ("/etc/udev/rules.d/71-couchmix-pads.rules", "both"),
    ("/etc/modules-load.d/couchmix-uinput.conf", "both"),
    ("/etc/tmpfiles.d/couchmix-pads.conf", "both"),
    ("/usr/local/libexec/couchmix-pad-node", "both"),
    ("/etc/udev/rules.d/61-couchmix-pad-touchpad.rules", "both"),
    ("/etc/udev/rules.d/62-couchmix-pad-leds.rules", "both"),
    ("/etc/udev/rules.d/63-couchmix-switch-hidraw.rules", "both"),
    ("/etc/udev/rules.d/64-couchmix-aic8800-usb.rules", "both"),
    ("/etc/wireplumber/wireplumber.conf.d/50-couchmix-no-capture.conf", "both"),
    ("/etc/pipewire/pipewire-pulse.conf.d/50-couchmix-no-record.conf", "both"),
    ("/etc/udev/rules.d/60-couchmix-uhid.rules", "devpi"),
    ("/etc/NetworkManager/conf.d/50-couchmix-wifi-powersave.conf", "both"),
    ("/etc/systemd/system.conf.d/couchmix-watchdog.conf", "both"),
    ("/etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf", "both"),
    ("/etc/systemd/system/getty@tty1.service.d/autologin.conf", "both"),
    ("/etc/systemd/system/systemd-user-sessions.service", "both"),
    ("/etc/cloud/cloud-init.disabled", "both"),
    ("/usr/local/libexec/couchmix-lsto", "both"),
    ("/usr/local/libexec/couchmix-devmode", "both"),
    ("/etc/systemd/system/couchmix-devmode@.service", "both"),
    ("/etc/systemd/system/couchmix-devmode-boot.service", "both"),
    ("/etc/polkit-1/rules.d/50-couchmix-devmode.rules", "both"),
    ("/etc/couchmix/devmode.conf", "both"),
    ("/etc/couchmix/devmode-setup-sh", "devpi"),
    ("/usr/local/libexec/couchmix-wifi-country", "both"),
    ("/etc/systemd/system/couchmix-wifi-country@.service", "both"),
    ("/etc/polkit-1/rules.d/50-couchmix-wifi-country.rules", "both"),
    ("/etc/polkit-1/rules.d/50-couchmix-timedate.rules", "both"),
    ("/usr/local/libexec/couchmix-firstboot", "image"),
    ("/etc/systemd/system/couchmix-firstboot.service", "image"),
    ("/usr/local/libexec/couchmix-no-firstrun", "image"),
    ("/etc/systemd/system/couchmix-no-firstrun.service", "image"),
    ("/etc/couchmix-release", "image"),
    (f"/var/lib/systemd/linger/{USER}", "devpi"),
    (f"{HOME}/couchmix/first-setup", "image"),
    (f"{HOME}/couchmix/time-zone-auto", "image"),
    (f"{HOME}/couchmix/lib/couchmix-shim.so", "both"),
    (f"{HOME}/couchmix/venv", "devpi"),
    (f"{HOME}/.config/couchmix/reboot-dry-run", "devpi"),
    (f"{HOME}/.config/labwc/rc.xml", "both"),
    (f"{HOME}/.config/labwc/autostart", "both"),
    (f"{HOME}/.config/labwc/environment", "both"),
    (f"{HOME}/.bash_profile", "both"),
    (f"{HOME}/couchmix-console/REVISION", "both"),
    (f"{HOME}/couchmix-launcher/REVISION", "both"),
    (f"{HOME}/couchmix-system/REVISION", "both"),
    (f"{HOME}/.ssh/authorized_keys", "devpi"),
] + [(f"{HOME}/.config/systemd/user/{u}", "both") for u in USER_UNITS]

results = []


def report(status, name, detail=""):
    results.append(status)
    print(f"{status:4} {name}" + (f": {detail}" if detail else ""), flush=True)


def check(name, ok, detail="", warn=False):
    report("PASS" if ok else ("WARN" if warn else "FAIL"), name, detail)
    return ok


class Image:
    def __init__(self, root, boot):
        self.root = root
        self.boot = boot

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
    m = re.search(rf"^{name}=\((.*?)\)", text, re.S | re.M)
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


def image_board(img):
    release = img.read("/etc/couchmix-release", "")
    m = re.search(r"^BOARD=(\S+)$", release, re.M)
    return m.group(1) if m else "pi5"


def check_units(img, board):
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
    if board == "pi5":
        nf = img.wanted("couchmix-no-firstrun.service")
        check("couchmix-no-firstrun enabled (Imager's OS customisation ignored)",
              nf == ["sysinit.target.wants/couchmix-no-firstrun.service"], ", ".join(nf))
        unit = img.read("/etc/systemd/system/couchmix-no-firstrun.service", "")
        check("couchmix-no-firstrun: only with systemd.run, before it runs",
              "ConditionKernelCommandLine=systemd.run\n" in unit
              and "Before=sysinit.target kernel-command-line.service" in unit)
    for u in ("ssh.service", "sshd.service", "ssh.socket"):
        check(f"{u} not enabled", not img.wanted(u), ", ".join(img.wanted(u)))
    if board == "pi5":
        check("sshswitch masked", img.link("/etc/systemd/system/sshswitch.service") == "/dev/null",
              img.link("/etc/systemd/system/sshswitch.service") or "not masked")
        check("userconfig (the rename wizard) not enabled", not img.wanted("userconfig.service"))
        check("no sshd rename banner", not img.exists("/etc/ssh/sshd_config.d/rename_user.conf"))
    else:
        for u in ("armbian-firstrun.service", "armbian-ramlog.service"):
            check(f"{u} masked", img.link(f"/etc/systemd/system/{u}") == "/dev/null",
                  img.link(f"/etc/systemd/system/{u}") or "not masked")
        check("no /root/.not_logged_in_yet", not img.exists("/root/.not_logged_in_yet"))
    check("cloud-init off", img.exists("/etc/cloud/cloud-init.disabled")
          or (not img.exists("/etc/cloud") and not img.wanted("cloud-init.service")))
    preset = img.read("/etc/systemd/system-preset/00-couchmix.preset", "")
    check("the first boot enables nothing by preset", "\ndisable *\n" in preset,
          "no 00-couchmix.preset" if not preset else "")
    for u in ("NetworkManager.service", "bluetooth.service", "avahi-daemon.service"):
        check(f"{u} enabled", bool(img.wanted(u)))
    dm = img.wanted("couchmix-devmode-boot.service")
    check("couchmix-devmode-boot enabled (a key on the boot partition)",
          dm == ["multi-user.target.wants/couchmix-devmode-boot.service"], ", ".join(dm))
    for u in ("couchmix-devmode@.service", "couchmix-wifi-country@.service"):
        check(f"{u} not enabled (started through polkit only)", not img.wanted(u.replace("@", "@*")))


def check_session(img, repo, board):
    units = f"{HOME}/.config/systemd/user"
    for u in USER_UNITS:
        check(f"user unit {u}", img.exists(f"{units}/{u}"))
    with open(os.path.join(repo, "launcher/systemd/couchmix-launcher.service")) as f:
        check("the Qt launcher's unit", img.read(f"{units}/couchmix-launcher.service", "") == f.read())
    for f in ("rc.xml", "autostart", "environment"):
        with open(os.path.join(repo, "console/pi/labwc", f)) as fh:
            check(f"labwc {f}", img.read(f"{HOME}/.config/labwc/{f}", "") == fh.read())
    check("labwc on the autologin tty", "couchmix-labwc" in img.read(f"{HOME}/.bash_profile", ""))
    with open(os.path.join(repo, "console/pi/boot/getty-tty1.conf")) as f:
        check("getty@tty1 drop-in", img.read("/etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf", "")
              == f.read())
    ours = img.read("/etc/systemd/system/systemd-user-sessions.service", "")
    check("systemd-user-sessions without network.target", ours.startswith("# Made by couchmix-console/pi/setup.sh")
          and "network.target" not in ours.split("\n", 1)[-1])
    # The reboot fallback (decided 2026-10-08): real here, a dry run only on
    # the dev Pi (setup.sh's file) and in developer mode (its extras').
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
    # The time zone (decided 2026-10-08): the base OS's until it's
    # looked up, once the console is online, while this marker is there.
    marker = img.p(f"{HOME}/couchmix/time-zone-auto")
    check("the time zone's never-chosen marker, the user's", os.path.isfile(marker)
          and os.stat(marker).st_uid == UID)
    zone = img.link("/etc/localtime") or ""
    if board == "pi5":
        check("the time zone Raspberry Pi OS's own (none baked in)", zone.endswith("/zoneinfo/Europe/London"), zone)
    else:
        check("the time zone the base OS's own (none baked in)", "/zoneinfo/" in zone, zone)


def check_code(img, repo, board):
    revs = {}
    for d in ("couchmix-console", "couchmix-launcher", "couchmix-system"):
        revs[d] = img.read(f"{HOME}/{d}/REVISION", "").strip()
    check("code revisions", len(set(revs.values())) == 1 and "" not in revs.values(),
          ", ".join(f"{k} {v}" for k, v in revs.items()))
    release = img.read("/etc/couchmix-release", "")
    check("/etc/couchmix-release", f"REVISION={revs['couchmix-console']}\n" in release,
          release.replace("\n", " | ").strip())
    check("/etc/couchmix-release names the board", board in ("pi5", "rock5c") and f"\nBOARD={board}\n" in release,
          board)
    check("/etc/couchmix-release names the runtime", "\nRUNTIME=couchmix-1\n" in release)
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
    shim = img.p(f"{HOME}/couchmix/lib/couchmix-shim.so")
    check("the runner's shim built", os.path.isfile(shim) and os.stat(shim).st_uid == UID)
    r = img.run("ldd", f"{HOME}/couchmix/lib/couchmix-shim.so")
    missing = [l.strip() for l in r.stdout.splitlines() if "not found" in l]
    check("the shim's libraries all there", r.returncode == 0 and not missing, "; ".join(missing) or r.stderr.strip())
    for rt_bin in ("/usr/lib/couchmix/runtimes/couchmix-libretro",
                   "/usr/lib/couchmix/runtimes/couchmix-tic80",
                   "/usr/lib/couchmix/runtimes/couchmix-love",
                   "/usr/lib/couchmix/runtimes/couchmix-web",
                   "/usr/lib/couchmix/runtimes/couchmix-moonlight",
                   "/usr/lib/couchmix/runtimes/bin/tic80",
                   "/usr/lib/couchmix/runtimes/bin/moonlight-qt"):
        host_bin = img.p(rt_bin)
        ok_bin = os.path.isfile(host_bin) and os.access(host_bin, os.X_OK)
        check(f"built-in runtime {rt_bin} present", ok_bin)
        if ok_bin:
            rr = img.run("ldd", rt_bin)
            rmiss = [l.strip() for l in rr.stdout.splitlines() if "not found" in l]
            check(f"{rt_bin} libraries all there", rr.returncode == 0 and not rmiss,
                  "; ".join(rmiss) or rr.stderr.strip())
            if rt_bin.endswith("/couchmix-web"):
                check("couchmix-web links libWPEWebKit-2.0 (not stub)",
                      "libWPEWebKit-2.0" in rr.stdout, "missing libWPEWebKit-2.0")
            if rt_bin.endswith("/moonlight-qt") and board == "rock5c":
                check("moonlight-qt links private ROCK 5C ffmpeg-rockchip via RPATH",
                      "/usr/lib/couchmix/runtimes/lib/libavcodec" in rr.stdout,
                      "expected /usr/lib/couchmix/runtimes/lib/libavcodec in ldd output")
    if board == "rock5c":
        for rk_lib in ("librockchip_mpp", "librga", "libavcodec", "libavutil", "libswscale"):
            matches = sorted(glob.glob(img.p(f"/usr/lib/couchmix/runtimes/lib/{rk_lib}.so*")))
            check(f"ROCK 5C hardware decode library {rk_lib} present", bool(matches))
            if matches:
                rel_lib = "/" + os.path.relpath(matches[0], img.root)
                rr = img.run("ldd", rel_lib)
                rmiss = [l.strip() for l in rr.stdout.splitlines() if "not found" in l]
                check(f"{rel_lib} libraries all there", rr.returncode == 0 and not rmiss,
                      "; ".join(rmiss) or rr.stderr.strip())
    source_offers_tsv = img.read("/usr/share/doc/couchmix/source-offers.tsv", "")
    req_offers = [("moonlight-qt", "GPL-3.0")]
    if board == "rock5c":
        req_offers += [
            ("mpp", "Apache-2.0"),
            ("librga", "Apache-2.0"),
            ("ffmpeg-rockchip", "LGPL-3.0"),
        ]
    for comp, lic_prefix in req_offers:
        offer_path = f"/usr/share/doc/couchmix/source-offers/{comp}.txt"
        offer_txt = img.read(offer_path, "")
        check(f"source-offer metadata {comp} ({lic_prefix})",
              f"COMPONENT={comp}\n" in offer_txt
              and f"LICENSE={lic_prefix}" in offer_txt
              and "SOURCE_OFFER=" in offer_txt,
              "missing or incomplete" if not offer_txt else offer_path)
        check(f"source-offers.tsv lists {comp}",
              any(l.startswith(f"{comp}\t") for l in source_offers_tsv.splitlines()))
    check("no wasmcart runner left", not img.exists(f"{HOME}/couchmix/bin/wasmcart-run")
          and not img.exists(f"{HOME}/couchmix/src/wasmcart-native"))
    r = img.run("sh", "-c", "command -v bwrap && python3 -c 'import seccomp'")
    check("the jail's bwrap and python3-seccomp", r.returncode == 0, r.stderr.strip()[-200:])
    for lib in ("libSDL2-2.0.so.0", "libSDL3.so.0", "libEGL.so.1", "libGLESv2.so.2", "libvulkan.so.1",
                "libopenal.so.1", "libSDL2_mixer-2.0.so.0", "libSDL2_image-2.0.so.0", "libSDL2_ttf-2.0.so.0"):
        check(f"the couchmix-1 runtime's {lib}", bool(glob.glob(img.p(f"/usr/lib/aarch64-linux-gnu/{lib}"))))
    if board == "pi5":
        for path, src in (("/usr/local/libexec/couchmix-no-firstrun", "image/firstboot/couchmix-no-firstrun"),
                          ("/etc/systemd/system/couchmix-no-firstrun.service",
                           "image/firstboot/couchmix-no-firstrun.service")):
            try:
                st = os.stat(img.p(path))
                same = open(img.p(path), "rb").read() == open(os.path.join(repo, src), "rb").read()
                check(f"{path} root's, as in {src}", st.st_uid == 0 and same and (
                    stat.S_IMODE(st.st_mode) == (0o755 if "libexec" in path else 0o644)))
            except OSError as e:
                check(path, False, str(e))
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
    check("SDL2 for couchmix-input", bool(glob.glob(img.p("/usr/lib/aarch64-linux-gnu/libSDL2-2.0.so.0"))))
    r = img.run("python3", "-c", f"import sys; sys.path.insert(0, '{HOME}/couchmix-system'); "
                "import couchmix_system.service, couchmix_system.devmode, couchmix_system.wificountry, "
                "couchmix_system.mdns")
    check("couchmix-system imports, developer mode's and the Wi-Fi country's parts too", r.returncode == 0,
          r.stderr.strip()[-300:])


def check_system(img, repo, board):
    for r in UDEV_RULES:
        check(f"udev {r}", img.exists(f"/etc/udev/rules.d/{r}"))
    check("no 60-couchmix-uhid.rules (developer mode's)", not img.exists("/etc/udev/rules.d/60-couchmix-uhid.rules"))
    pads = img.read("/etc/udev/rules.d/71-couchmix-pads.rules", "")
    check("the pads' rule as in the repo", pads == open(os.path.join(repo, "console/pi/udev/71-couchmix-pads.rules")).read())
    for audio_path, audio_src, label in (
        ("/etc/wireplumber/wireplumber.conf.d/50-couchmix-no-capture.conf",
         "console/pi/wireplumber/50-couchmix-no-capture.conf",
         "WirePlumber capture disabled (50-couchmix-no-capture.conf, root's 0644)"),
        ("/etc/pipewire/pipewire-pulse.conf.d/50-couchmix-no-record.conf",
         "console/pi/pipewire/50-couchmix-no-record.conf",
         "pipewire-pulse record streams blocked (50-couchmix-no-record.conf, root's 0644)"),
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
    for name, src in POLKIT_RULES.items():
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
    check("developer mode off: no setup.sh mark", not img.exists("/etc/couchmix/devmode-setup-sh"))
    check("developer mode off: no state", not img.exists("/var/lib/couchmix-devmode/state.json"))
    check("developer mode off: no sudo rule, no sshd drop-in", not img.exists("/etc/sudoers.d/couchmix-dev")
          and not img.exists("/etc/ssh/sshd_config.d/00-couchmix-dev.conf"))
    rfkill = {os.path.basename(f): open(f).read().strip() for f in glob.glob(img.p("/var/lib/systemd/rfkill/*"))}
    wlan = {k: v for k, v in rfkill.items() if k.endswith(":wlan")}
    check("Wi-Fi not unblocked by a saved state (the country's helper does it)", all(v != "0" for v in wlan.values()),
          ", ".join(f"{k}={v}" for k, v in wlan.items()))
    if board == "pi5":
        bt = rfkill.get("platform-107d50c000.serial:bluetooth")
        check("Bluetooth unblocked at boot on a Pi 5 (Raspberry Pi OS's saved state)", bt == "0", repr(bt))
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
    if board == "pi5":
        cmdline = open(os.path.join(img.boot, "cmdline.txt")).read().split()
        for want in ("cgroup_enable=memory", "video=HDMI-A-1:1920x1080@60", "quiet", "resize", "console=tty1"):
            check(f"cmdline.txt {want}", want in cmdline)
        check("cmdline.txt: no Wi-Fi country, no systemd.run", not any(
            w.startswith("cfg80211.ieee80211_regdom=") or w.startswith("systemd.run") for w in cmdline),
            " ".join(cmdline))
    else:
        armbian_path = os.path.join(img.boot, "armbianEnv.txt")
        extlinux_path = os.path.join(img.boot, "extlinux", "extlinux.conf")
        if os.path.exists(armbian_path):
            kv = dict(l.split("=", 1) for l in open(armbian_path).read().splitlines()
                      if "=" in l and not l.lstrip().startswith("#"))
            extra = kv.get("extraargs", "").split()
            overlays = kv.get("overlays", "").split()
            for want in ("cgroup_enable=memory", "video=HDMI-A-1:1920x1080@60", "quiet"):
                check(f"armbianEnv.txt extraargs {want}", want in extra, kv.get("extraargs", ""))
            cma_tokens = [w for w in extra if w.startswith("cma=")]
            check("armbianEnv.txt extraargs single cma=<N>M reservation",
                  len(cma_tokens) == 1 and bool(re.fullmatch(r"cma=\d+M", cma_tokens[0])),
                  ", ".join(cma_tokens) or kv.get("extraargs", ""))
            check("armbianEnv.txt: panthor-gpu overlay enabled",
                  "panthor-gpu" in overlays and kv.get("overlay_prefix") == "rockchip-rk3588",
                  f"overlay_prefix={kv.get('overlay_prefix')} overlays={kv.get('overlays')}")
            check("armbianEnv.txt: quiet serial console", kv.get("verbosity") == "1" and kv.get("console") == "serial",
                  f"verbosity={kv.get('verbosity')} console={kv.get('console')}")
            check("armbianEnv.txt: no Wi-Fi country",
                  not any(w.startswith("cfg80211.ieee80211_regdom=") for w in extra), kv.get("extraargs", ""))
        elif os.path.exists(extlinux_path):
            ext = open(extlinux_path).read()
            for want in ("cgroup_enable=memory", "video=HDMI-A-1:1920x1080@60", "quiet"):
                check(f"extlinux.conf {want}", want in ext)
            check("extlinux.conf cma=<N>M reservation", bool(re.search(r"\bcma=\d+M\b", ext)))
            check("extlinux.conf: no Wi-Fi country", "cfg80211.ieee80211_regdom=" not in ext)
        else:
            check("ROCK 5C boot configuration (armbianEnv.txt or extlinux.conf)", False, f"none in {img.boot}")
    seeds = [s for s in SEEDS if os.path.lexists(os.path.join(img.boot, s))]
    check("no Imager or cloud-init seed files on the boot partition", not seeds, ", ".join(seeds))
    # Per-device state, which the first boot makes.
    check("machine-id uninitialized (first boot)", img.read("/etc/machine-id", "") == "uninitialized\n",
          repr(img.read("/etc/machine-id", "")))
    check("no D-Bus machine-id", not img.exists("/var/lib/dbus/machine-id"))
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
    if board == "pi5":
        check("resolv.conf as the base image had it", resolv == "nameserver 8.8.8.8\n", repr(resolv))
    else:
        check("resolv.conf not Docker's build resolver", "127.0.0.11" not in resolv, repr(resolv))
    logs = [os.path.relpath(os.path.join(d, f), img.root) for d, _, fs in os.walk(img.p("/var/log")) for f in fs
            if os.lstat(os.path.join(d, f)).st_size > 0 and not os.path.islink(os.path.join(d, f))]
    check("the build's logs empty", not logs, ", ".join(logs[:5]))
    tmp = os.listdir(img.p("/tmp")) + os.listdir(img.p("/var/tmp"))
    check("/tmp and /var/tmp empty", not tmp, ", ".join(tmp))


def check_packages(img, repo, records, devpi_packages, board):
    steps = open(os.path.join(repo, "console/pi/steps/packages.sh")).read()
    console = shell_array(steps, "PKGS_CONSOLE")
    if board == "rock5c":
        console += shell_array(steps, "PKGS_ROCK5C")
    build = shell_array(steps, "PKGS_BUILD")
    if board == "rock5c":
        build += shell_array(steps, "PKGS_BUILD_ROCK5C")
    bench = shell_array(steps, "PKGS_BENCH")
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
    has_dkms = board == "rock5c" and "dkms" in have
    check("the build's packages gone, but libraries the image uses",
          (bool(build_only) or (has_build_record and has_dkms))
          and all(not p.endswith("-dev") and p not in build for p in kept),
          f"{len(build_only) - len(kept)} removed, kept {', '.join(kept)}" if has_build_record else "no record")
    for p in build:
        if (p.endswith("-dev") and not has_dkms) or p in ("cmake", "git", "qmake6", "meson", "ninja-build", "wayland-protocols"):
            check(f"no {p}", p not in have)
    for p in ("evtest", "iperf3"):
        check(f"no {p} (developer mode's)", p not in have)
    check("openssh-server installed (developer mode starts it)", "openssh-server" in have)
    for p in ("sudo", "iw", "avahi-daemon", "polkitd", "tzdata", "wireless-regdb"):
        check(f"{p} installed", p in have)
    check("qt6-svg-plugins installed (Moonlight SVG icons)", "qt6-svg-plugins" in have)
    if board == "pi5":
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
    else:
        removed = []
        mali_fw = (img.exists("/lib/firmware/arm/mali/arch10.8/mali_csffw.bin")
                   or img.exists("/usr/lib/firmware/arm/mali/arch10.8/mali_csffw.bin"))
        check("Mali-G610 CSF firmware (mali_csffw.bin) installed for panthor", mali_fw)
        aic_wifi = bool(glob.glob(img.p("/lib/modules/*/updates/dkms/aic8800_fdrv_usb.ko"))
                        or glob.glob(img.p("/usr/lib/modules/*/updates/dkms/aic8800_fdrv_usb.ko")))
        aic_bt = bool(glob.glob(img.p("/lib/modules/*/updates/dkms/aic_btusb_usb.ko"))
                      or glob.glob(img.p("/usr/lib/modules/*/updates/dkms/aic_btusb_usb.ko")))
        check("AIC8800D80 Wi-Fi and Bluetooth kernel modules installed", aic_wifi and aic_bt,
              f"wifi={aic_wifi} bt={aic_bt}")
        libmali = [p for p in have if p.startswith("libmali")]
        check("no proprietary Rockchip libmali blob (upstream Mesa panfrost/panvk used)", not libmali,
              ", ".join(libmali))
    if not devpi_packages:
        return
    pi = set(open(devpi_packages).read().split())
    if not pi:
        check("the dev Pi's packages", False, "the list is empty", warn=True)
        return
    mine = set(have)
    only_pi = sorted(pi - mine)
    only_img = sorted(mine - pi)
    explained = set(build_only) | set(build) | set(bench) | set(removed)
    other = [p for p in only_pi if p not in explained and not p.startswith("linux-") and "-dev" not in p]
    print(f"\n-- packages: {len(mine)} in the image, {len(pi)} on the dev Pi")
    print(f"   on the dev Pi only ({len(only_pi)}): {' '.join(only_pi)}")
    print(f"   in the image only ({len(only_img)}): {' '.join(only_img)}")
    check("on the dev Pi only: the build's, the bench's, rpi-connect-lite's, kernels or -dev", not other,
          f"{len(only_pi) - len(other)} explained; not: {' '.join(other)}", warn=True)
    needed = [p for p in console + launcher if p in pi and p not in mine]
    check("every console package the dev Pi has is in the image", not needed, " ".join(needed))


def check_git_files(img, git_files):
    """Couchmix's code in the image is git's files at its revision, no
    more and no fewer (each tree's REVISION aside, and __pycache__ gone)."""
    if not git_files:
        return
    want = set(open(git_files).read().split("\n")) - {""}
    trees = {"console": "couchmix-console", "launcher": "couchmix-launcher", "system": "couchmix-system"}
    have = set()
    for src, dest in trees.items():
        top = img.p(f"{HOME}/{dest}")
        for d, _, fs in os.walk(top):
            for f in fs:
                rel = os.path.relpath(os.path.join(d, f), top)
                if rel != "REVISION":
                    have.add(f"{src}/{rel}")
    want = {w for w in want if w.split("/", 1)[0] in trees}
    extra, missing = sorted(have - want), sorted(want - have)
    check("Couchmix's code is git's files at its revision", not extra and not missing,
          f"{len(have)} files" if not extra and not missing else
          f"not git's: {' '.join(extra[:8])}; missing: {' '.join(missing[:8])}")


def check_devpi_files(img, devpi_files, board):
    if not devpi_files:
        return
    pi = set(open(devpi_files).read().split())
    print("\n-- Couchmix's files: dev Pi | image | expected")
    bad, behind = [], []
    for path, where in COUCHMIX_FILES:
        if board != "pi5" and "couchmix-no-firstrun" in path:
            continue
        on_pi, in_img = path in pi, img.exists(path)
        want_pi, want_img = where in ("both", "devpi"), where in ("both", "image")
        flag = "" if (on_pi, in_img) == (want_pi, want_img) else "  <- not as expected"
        if flag and where == "both" and in_img and not on_pi:
            # The image is right; the dev Pi hasn't had the setup.sh that
            # makes it yet (deploy.sh brings it).
            behind.append(path)
            flag = "  <- not on the dev Pi yet"
        elif flag and not (path.endswith("authorized_keys") or "linger" in path):
            bad.append(path)
        print(f"   {'yes' if on_pi else 'no ':3} | {'yes' if in_img else 'no ':3} | {where:5} {path}{flag}")
    check("Couchmix's files as on the dev Pi, but the image's own and the bench's", not bad, " ".join(bad))
    if behind:
        check("the dev Pi has every file both should", False, "not deployed there yet: " + " ".join(behind),
              warn=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--paths", action="store_true", help="print the Couchmix files to look for on the dev Pi")
    ap.add_argument("--root")
    ap.add_argument("--boot")
    ap.add_argument("--repo")
    ap.add_argument("--records")
    ap.add_argument("--devpi-packages")
    ap.add_argument("--devpi-files")
    ap.add_argument("--git-files")
    a = ap.parse_args()
    if a.paths:
        print("\n".join(p for p, _ in COUCHMIX_FILES))
        return 0
    if not (a.root and a.boot and a.repo):
        ap.error("--root, --boot and --repo")
    img = Image(a.root, a.boot)
    board = image_board(img)
    print(f"-- board: {board}")
    print("-- user"); check_user(img)
    print("-- units"); check_units(img, board)
    print("-- session"); check_session(img, a.repo, board)
    print("-- code"); check_code(img, a.repo, board); check_git_files(img, a.git_files)
    print("-- system"); check_system(img, a.repo, board)
    print("-- packages"); check_packages(img, a.repo, a.records, a.devpi_packages, board)
    check_devpi_files(img, a.devpi_files, board)
    fails, warns = results.count("FAIL"), results.count("WARN")
    print(f"\n{len(results)} checks: {results.count('PASS')} passed, {fails} failed, {warns} warnings")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
