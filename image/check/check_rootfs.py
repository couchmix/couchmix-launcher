#!/usr/bin/env python3
"""Checks a built image's filesystems, mounted read-only (image/check-rootfs.sh
mounts them in Docker and runs this there). Standard library only.

  check_rootfs.py --root R --boot B --repo REPO [--records DIR]
                  [--devpi-packages F] [--devpi-files F]

Each check prints PASS, FAIL or WARN with what it saw; any FAIL exits 1.
The dev Pi's lists (from check-rootfs.sh, over ssh, read-only) add a
comparison: packages there and not in the image, and the other way round,
and Couchmix's files on each.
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
# permitted cap_net_raw (spike/pi/steps/devices.sh).
LSTO_CAP = struct.pack("<5I", 0x02000001, 1 << 13, 0, 0, 0)
SEEDS = ("user-data", "meta-data", "network-config", "firstrun.sh", "userconf", "userconf.txt",
         "ssh", "ssh.txt", "wpa_supplicant.conf", "custom.toml")
USER_UNITS = ("couchmix.target", "couchmix-supervisor.service", "couchmix-input.service",
              "couchmix-bt.service", "couchmix-launcher.service", "couchmix-system.service",
              "couchmix-reboot@.service")
UDEV_RULES = ("60-couchmix-uinput.rules", "61-couchmix-pad-touchpad.rules",
              "62-couchmix-pad-leds.rules", "63-couchmix-switch-hidraw.rules")
# Couchmix's own files outside the user's code, on the dev Pi and in the
# image: (path, where it's expected) with "both", "image" or "devpi".
COUCHMIX_FILES = [
    ("/etc/udev/rules.d/60-couchmix-uinput.rules", "both"),
    ("/etc/udev/rules.d/61-couchmix-pad-touchpad.rules", "both"),
    ("/etc/udev/rules.d/62-couchmix-pad-leds.rules", "both"),
    ("/etc/udev/rules.d/63-couchmix-switch-hidraw.rules", "both"),
    ("/etc/udev/rules.d/60-couchmix-uhid.rules", "devpi"),
    ("/etc/NetworkManager/conf.d/50-couchmix-wifi-powersave.conf", "both"),
    ("/etc/systemd/system.conf.d/couchmix-watchdog.conf", "both"),
    ("/etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf", "both"),
    ("/etc/systemd/system/getty@tty1.service.d/autologin.conf", "both"),
    ("/etc/systemd/system/systemd-user-sessions.service", "both"),
    ("/etc/cloud/cloud-init.disabled", "both"),
    ("/usr/local/libexec/couchmix-lsto", "both"),
    ("/usr/local/libexec/couchmix-firstboot", "image"),
    ("/etc/systemd/system/couchmix-firstboot.service", "image"),
    ("/etc/couchmix-release", "image"),
    (f"/var/lib/systemd/linger/{USER}", "devpi"),
    (f"{HOME}/couchmix/first-setup", "image"),
    (f"{HOME}/couchmix/bin/wasmcart-run", "both"),
    (f"{HOME}/couchmix/bin/wasmcart-run.stamp", "both"),
    (f"{HOME}/couchmix/src/wasmcart-native/deps/gamecontrollerdb.txt", "both"),
    (f"{HOME}/couchmix/venv", "devpi"),
    (f"{HOME}/couchmix/cache", "devpi"),
    (f"{HOME}/.config/couchmix/reboot-dry-run", "both"),
    (f"{HOME}/.config/labwc/rc.xml", "both"),
    (f"{HOME}/.config/labwc/autostart", "both"),
    (f"{HOME}/.config/labwc/environment", "both"),
    (f"{HOME}/.bash_profile", "both"),
    (f"{HOME}/couchmix-spike/REVISION", "both"),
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


def shell_array(text, name):
    m = re.search(rf"^{name}=\((.*?)\)", text, re.S | re.M)
    if not m:
        raise SystemExit(f"no {name} in spike/pi/steps/packages.sh")
    words = []
    for line in m.group(1).splitlines():
        words += line.split("#", 1)[0].split()
    return words


def shell_var(text, name):
    m = re.search(rf"^{name}=(\S+)$", text, re.M)
    return m.group(1) if m else None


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
    member = sorted(g[0] for g in groups if USER in g[3].split(","))
    check("not in group sudo", "sudo" not in member, ", ".join(member))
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


def check_units(img):
    check("default target multi-user", (img.link("/etc/systemd/system/default.target") or "").endswith(
        "multi-user.target"), img.link("/etc/systemd/system/default.target") or "none")
    check("getty@tty1 enabled", bool(img.wanted("getty@tty1.service")), ", ".join(img.wanted("getty@tty1.service")))
    auto = img.read("/etc/systemd/system/getty@tty1.service.d/autologin.conf", "")
    check("autologin as the user on tty1", f"--autologin {USER} " in auto, auto.strip().replace("\n", " | "))
    fb = img.wanted("couchmix-firstboot.service")
    check("couchmix-firstboot enabled", fb == ["multi-user.target.wants/couchmix-firstboot.service"], ", ".join(fb))
    unit = img.read("/etc/systemd/system/couchmix-firstboot.service", "")
    check("couchmix-firstboot runs for the user", f"/usr/local/libexec/couchmix-firstboot {USER}\n" in unit)
    fbs = img.p("/usr/local/libexec/couchmix-firstboot")
    check("couchmix-firstboot root's", os.path.exists(fbs) and os.stat(fbs).st_uid == 0
          and stat.S_IMODE(os.stat(fbs).st_mode) == 0o755)
    for u in ("ssh.service", "sshd.service", "ssh.socket"):
        check(f"{u} not enabled", not img.wanted(u), ", ".join(img.wanted(u)))
    check("sshswitch masked", img.link("/etc/systemd/system/sshswitch.service") == "/dev/null",
          img.link("/etc/systemd/system/sshswitch.service") or "not masked")
    check("userconfig (the rename wizard) not enabled", not img.wanted("userconfig.service"))
    check("no sshd rename banner", not img.exists("/etc/ssh/sshd_config.d/rename_user.conf"))
    check("cloud-init off", img.exists("/etc/cloud/cloud-init.disabled"))
    preset = img.read("/etc/systemd/system-preset/00-couchmix.preset", "")
    check("the first boot enables nothing by preset", "\ndisable *\n" in preset,
          "no 00-couchmix.preset" if not preset else "")
    for u in ("NetworkManager.service", "bluetooth.service", "avahi-daemon.service"):
        check(f"{u} enabled", bool(img.wanted(u)))


def check_session(img, repo):
    units = f"{HOME}/.config/systemd/user"
    for u in USER_UNITS:
        check(f"user unit {u}", img.exists(f"{units}/{u}"))
    with open(os.path.join(repo, "launcher/systemd/couchmix-launcher.service")) as f:
        check("the Qt launcher's unit", img.read(f"{units}/couchmix-launcher.service", "") == f.read())
    for f in ("rc.xml", "autostart", "environment"):
        with open(os.path.join(repo, "spike/pi/labwc", f)) as fh:
            check(f"labwc {f}", img.read(f"{HOME}/.config/labwc/{f}", "") == fh.read())
    check("labwc on the autologin tty", "couchmix-labwc" in img.read(f"{HOME}/.bash_profile", ""))
    with open(os.path.join(repo, "spike/pi/boot/getty-tty1.conf")) as f:
        check("getty@tty1 drop-in", img.read("/etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf", "")
              == f.read())
    ours = img.read("/etc/systemd/system/systemd-user-sessions.service", "")
    check("systemd-user-sessions without network.target", ours.startswith("# Made by couchmix-spike/pi/setup.sh")
          and "network.target" not in ours.split("\n", 1)[-1])
    check("reboot fallback in dry run, as setup.sh leaves it", img.exists(f"{HOME}/.config/couchmix/reboot-dry-run"))
    marker = img.p(f"{HOME}/couchmix/first-setup")
    check("first-time setup marker", os.path.exists(marker) and os.stat(marker).st_uid == UID)


def check_code(img, repo):
    revs = {}
    for d in ("couchmix-spike", "couchmix-launcher", "couchmix-system"):
        revs[d] = img.read(f"{HOME}/{d}/REVISION", "").strip()
    check("code revisions", len(set(revs.values())) == 1 and "" not in revs.values(),
          ", ".join(f"{k} {v}" for k, v in revs.items()))
    release = img.read("/etc/couchmix-release", "")
    check("/etc/couchmix-release", f"REVISION={revs['couchmix-spike']}\n" in release,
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
    setup = open(os.path.join(repo, "spike/pi/setup.sh")).read()
    pin = shell_var(setup, "WASMCART_NATIVE_REV")
    run = img.p(f"{HOME}/couchmix/bin/wasmcart-run")
    check("runner installed", os.path.isfile(run) and os.access(run, os.X_OK) and os.stat(run).st_uid == UID)
    stamp = img.read(f"{HOME}/couchmix/bin/wasmcart-run.stamp", "").strip()
    check("runner stamp at the pin", stamp == pin, f"stamp {stamp}, pin {pin}")
    src = img.p(f"{HOME}/couchmix/src/wasmcart-native")
    left = sorted(os.path.relpath(os.path.join(d, f), src) for d, _, fs in os.walk(src) for f in fs)
    check("runner source gone but its controller mappings", left == ["deps/gamecontrollerdb.txt"], ", ".join(left[:5]))
    check("no libnode cache", not img.exists(f"{HOME}/couchmix/cache"))
    r = img.run("ldd", f"{HOME}/couchmix/bin/wasmcart-run")
    missing = [l.strip() for l in r.stdout.splitlines() if "not found" in l]
    check("runner's libraries all there", r.returncode == 0 and not missing, "; ".join(missing) or r.stderr.strip())
    lsto = img.p("/usr/local/libexec/couchmix-lsto")
    try:
        st = os.stat(lsto)
        cap = os.getxattr(lsto, "security.capability")
        check("couchmix-lsto root:<user's group> 0750", st.st_uid == 0 and st.st_gid == UID
              and stat.S_IMODE(st.st_mode) == 0o750, f"{st.st_uid}:{st.st_gid} {oct(stat.S_IMODE(st.st_mode))}")
        check("couchmix-lsto has cap_net_raw, and only it", cap == LSTO_CAP, cap.hex())
    except OSError as e:
        check("couchmix-lsto", False, str(e))
    r = img.run("python3", "-c", "from PySide6 import QtCore, QtQuick, QtNetwork; import pygame, evdev, dbus_fast; "
                "print('PySide6 on Qt', QtCore.qVersion())")
    check("the launcher's and services' Python modules import", r.returncode == 0,
          (r.stdout.strip().splitlines() or [""])[-1] + r.stderr.strip()[-300:])
    check("SDL2 for couchmix-input", bool(glob.glob(img.p("/usr/lib/aarch64-linux-gnu/libSDL2-2.0.so.0"))))


def check_system(img, repo):
    for r in UDEV_RULES:
        check(f"udev {r}", img.exists(f"/etc/udev/rules.d/{r}"))
    check("no uhid rule (developer mode's)", not img.exists("/etc/udev/rules.d/60-couchmix-uhid.rules"))
    rule = "/etc/polkit-1/rules.d/50-couchmix-network.rules"
    try:
        st = os.stat(img.p(rule))
        gid = {l.split(":")[0]: int(l.split(":")[2]) for l in img.read("/etc/group").splitlines() if l}
        check("polkit rule root:polkitd 0640, for the user", st.st_uid == 0 and st.st_gid == gid.get("polkitd")
              and stat.S_IMODE(st.st_mode) == 0o640 and f'subject.user == "{USER}"' in img.read(rule))
    except OSError as e:
        check("polkit rule", False, str(e))
    check("Wi-Fi power saving off", "wifi.powersave = 2" in img.read(
        "/etc/NetworkManager/conf.d/50-couchmix-wifi-powersave.conf", ""))
    check("watchdog", "RuntimeWatchdogSec=15s" in img.read("/etc/systemd/system.conf.d/couchmix-watchdog.conf", ""))
    conns = os.listdir(img.p("/etc/NetworkManager/system-connections"))
    check("no NetworkManager connections", not conns, ", ".join(conns))
    wpa = [f for f in glob.glob(img.p("/etc/wpa_supplicant/*.conf")) if "network={" in open(f).read()]
    check("no wpa_supplicant networks", not wpa, ", ".join(wpa))
    state = img.read("/var/lib/NetworkManager/NetworkManager.state", "")
    check("Wi-Fi radio on (world regulatory domain)", "WirelessEnabled=true" in state, state.strip().replace("\n", " | "))
    cmdline = open(os.path.join(img.boot, "cmdline.txt")).read().split()
    for want in ("cgroup_enable=memory", "video=HDMI-A-1:1920x1080@60", "quiet", "resize", "console=tty1"):
        check(f"cmdline.txt {want}", want in cmdline)
    check("cmdline.txt: no Wi-Fi country, no systemd.run", not any(
        w.startswith("cfg80211.ieee80211_regdom=") or w.startswith("systemd.run") for w in cmdline), " ".join(cmdline))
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
    check("resolv.conf as the base image had it", resolv == "nameserver 8.8.8.8\n", repr(resolv))
    logs = [os.path.relpath(os.path.join(d, f), img.root) for d, _, fs in os.walk(img.p("/var/log")) for f in fs
            if os.lstat(os.path.join(d, f)).st_size > 0 and not os.path.islink(os.path.join(d, f))]
    check("the build's logs empty", not logs, ", ".join(logs[:5]))
    tmp = os.listdir(img.p("/tmp")) + os.listdir(img.p("/var/tmp"))
    check("/tmp and /var/tmp empty", not tmp, ", ".join(tmp))


def check_packages(img, repo, records, devpi_packages):
    steps = open(os.path.join(repo, "spike/pi/steps/packages.sh")).read()
    console = shell_array(steps, "PKGS_CONSOLE")
    build = shell_array(steps, "PKGS_BUILD")
    bench = shell_array(steps, "PKGS_BENCH")
    with open(os.path.join(repo, "launcher/packages.txt")) as f:
        launcher = [l.strip() for l in f if l.strip() and not l.startswith("#")]
    have = dpkg_status(img)
    missing = [p for p in console + launcher if p not in have]
    check("the console's packages", not missing, ", ".join(missing) or f"{len(console) + len(launcher)} there")
    build_only = []
    if records and os.path.exists(os.path.join(records, "build-only-packages.txt")):
        build_only = open(os.path.join(records, "build-only-packages.txt")).read().split()
    kept = sorted(p for p in set(build_only) if p in have)
    check("the build's packages gone, but libraries the image uses", build_only and all(
        not p.endswith("-dev") and p not in build for p in kept),
        f"{len(build_only) - len(kept)} removed, kept {', '.join(kept)}" if build_only else "no record")
    for p in build:
        if p.endswith("-dev") or p in ("cmake", "git"):
            check(f"no {p}", p not in have)
    for p in ("evtest", "iperf3"):
        check(f"no {p} (developer mode's)", p not in have)
    check("openssh-server installed (developer mode starts it)", "openssh-server" in have)
    if not devpi_packages:
        return
    pi = set(open(devpi_packages).read().split())
    if not pi:
        check("the dev Pi's packages", False, "the list is empty", warn=True)
        return
    mine = set(have)
    only_pi = sorted(pi - mine)
    only_img = sorted(mine - pi)
    explained = set(build_only) | set(build) | set(bench)
    other = [p for p in only_pi if p not in explained and not p.startswith("linux-") and "-dev" not in p]
    print(f"\n-- packages: {len(mine)} in the image, {len(pi)} on the dev Pi")
    print(f"   on the dev Pi only ({len(only_pi)}): {' '.join(only_pi)}")
    print(f"   in the image only ({len(only_img)}): {' '.join(only_img)}")
    check("on the dev Pi only: the build's, the bench's, kernels or -dev", not other,
          f"{len(only_pi) - len(other)} explained; not: {' '.join(other)}", warn=True)
    needed = [p for p in console + launcher if p in pi and p not in mine]
    check("every console package the dev Pi has is in the image", not needed, " ".join(needed))


def check_devpi_files(img, devpi_files):
    if not devpi_files:
        return
    pi = set(open(devpi_files).read().split())
    print("\n-- Couchmix's files: dev Pi | image | expected")
    bad = []
    for path, where in COUCHMIX_FILES:
        on_pi, in_img = path in pi, img.exists(path)
        want_pi, want_img = where in ("both", "devpi"), where in ("both", "image")
        flag = "" if (on_pi, in_img) == (want_pi, want_img) else "  <- not as expected"
        if flag and not (path.endswith("authorized_keys") or "linger" in path):
            bad.append(path)
        print(f"   {'yes' if on_pi else 'no ':3} | {'yes' if in_img else 'no ':3} | {where:5} {path}{flag}")
    check("Couchmix's files as on the dev Pi, but the image's own and the bench's", not bad, " ".join(bad))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--paths", action="store_true", help="print the Couchmix files to look for on the dev Pi")
    ap.add_argument("--root")
    ap.add_argument("--boot")
    ap.add_argument("--repo")
    ap.add_argument("--records")
    ap.add_argument("--devpi-packages")
    ap.add_argument("--devpi-files")
    a = ap.parse_args()
    if a.paths:
        print("\n".join(p for p, _ in COUCHMIX_FILES))
        return 0
    if not (a.root and a.boot and a.repo):
        ap.error("--root, --boot and --repo")
    img = Image(a.root, a.boot)
    print("-- user"); check_user(img)
    print("-- units"); check_units(img)
    print("-- session"); check_session(img, a.repo)
    print("-- code"); check_code(img, a.repo)
    print("-- system"); check_system(img, a.repo)
    print("-- packages"); check_packages(img, a.repo, a.records, a.devpi_packages)
    check_devpi_files(img, a.devpi_files)
    fails, warns = results.count("FAIL"), results.count("WARN")
    print(f"\n{len(results)} checks: {results.count('PASS')} passed, {fails} failed, {warns} warnings")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
