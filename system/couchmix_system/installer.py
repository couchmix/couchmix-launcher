#!/usr/bin/python3 -I
"""USB install discovery and the root-owned disk installer. Invoked through pkexec."""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid

HELPER = "/usr/local/libexec/couchmix-install-disk"
MARKER = Path("/var/lib/couchmix/installed-to-disk")
PRESEEDS = ("couchmix-wifi.json", "couchmix-dev.pub", "couchmix-dev.secret", "couchmix-system-dev")


def eligible_disks(devices):
    """Require an unambiguously USB-backed root. A mounted target is never safe."""
    def mounts(disk):
        yield from (m for m in disk.get("mountpoints", []) if m)
        for child in disk.get("children", []):
            yield from mounts(child)

    def usb(disk):
        return disk.get("tran") == "usb" or disk.get("rm") in (True, 1, "1")

    roots = [disk for disk in devices if "/" in mounts(disk)]
    if len(roots) != 1 or not usb(roots[0]):
        return []
    out = []
    for disk in devices:
        if (disk is roots[0] or disk.get("type") != "disk" or usb(disk)
                or disk.get("ro") in (True, 1, "1") or any(mounts(disk))
                or disk.get("tran") not in ("nvme", "sata", "ata")):
            continue
        # diskseq changes across unplug/replug even when /dev names and model match.
        identity = f"{disk.get('maj:min')}:{disk.get('diskseq')}:{disk.get('wwn') or disk.get('serial') or ''}"
        out.append({"path": disk["path"], "model": (disk.get("model") or "Internal disk").strip(),
                    "size": int(disk["size"]), "id": identity})
    return out


def disks():
    if MARKER.exists() or not Path("/etc/couchmix-release").is_file():
        return []
    columns = "PATH,TYPE,TRAN,RM,RO,SIZE,MODEL,MOUNTPOINTS,MAJ:MIN,WWN,SERIAL"
    tree = subprocess.check_output(["lsblk", "-bJT", "-o", columns], text=True, timeout=5)
    devices = json.loads(tree)["blockdevices"]
    for disk in devices:
        attr = Path("/sys/dev/block") / disk["maj:min"] / "diskseq"
        if attr.is_file():
            disk["diskseq"] = attr.read_text().strip()
    return eligible_disks(devices)


def write_boot_config(root, esp, root_uuid, esp_uuid):
    """Used by both the loop-free builder and the live installer."""
    # Catch invalid IDs here, before interpolating into fstab or GRUB syntax.
    root_uuid, esp_uuid = str(uuid.UUID(root_uuid)), str(uuid.UUID(esp_uuid))
    (root / "etc/fstab").write_text(
        f"UUID={root_uuid} / ext4 defaults,noatime 0 1\n"
        f"PARTUUID={esp_uuid} /boot/efi vfat defaults,umask=0077 0 2\n")
    boot = root / "boot"
    for dirname in ("BOOT", "debian"):
        d = esp / "EFI" / dirname
        d.mkdir(parents=True, exist_ok=True)
        (d / "grub.cfg").write_text(f"search --no-floppy --fs-uuid --set=root {root_uuid}\n"
                                    "set prefix=($root)/boot/grub\nconfigfile $prefix/grub.cfg\n")
    kernel = max(boot.glob("vmlinuz-*"), key=lambda path: path.stat().st_mtime)
    initrd = kernel.name.replace("vmlinuz-", "initrd.img-", 1)
    if not (boot / initrd).is_file():
        raise RuntimeError(f"Missing initramfs for {kernel.name}")
    (boot / "grub").mkdir(exist_ok=True)
    (boot / "grub/grub.cfg").write_text(
        "set default=0\nset timeout=1\nmenuentry 'Couchmix' {\n"
        f" search --no-floppy --fs-uuid --set=root {root_uuid}\n"
        f" linux /boot/{kernel.name} root=UUID={root_uuid} ro quiet cgroup_enable=memory console=ttyS0,115200n8 console=tty0\n"
        f" initrd /boot/{initrd}\n}}\n")


def selected(path, identity):
    result = next((d for d in disks() if d["path"] == path and d["id"] == identity), None)
    if result is None:
        raise ValueError("The selected disk changed, is in use, or this is not a live USB boot.")
    return result


def install(target, identity):
    def report(progress, message):
        print(json.dumps(dict(progress=progress, message=message)), flush=True)

    def run(*cmd, **kwargs):
        return subprocess.run(cmd, check=True, stdout=sys.stderr, **kwargs)

    @contextlib.contextmanager
    def mounted(device, path):
        path.mkdir(exist_ok=True, parents=True)
        run("mount", device, path)
        try:
            yield
        finally:
            run("umount", path)

    # Never trust a path, size, or previous eligibility check from the UI.
    # The system-wide lock also serializes installs across service restarts.
    with open("/run/couchmix-install.lock", "w") as lock, tempfile.TemporaryDirectory(dir="/run") as tmp:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        factory = Path("/usr/share/couchmix/factory.tar")
        if not factory.is_file():
            raise RuntimeError("The factory configuration is missing")
        disk = selected(target, identity)
        required = int(Path("/usr/share/couchmix/install-bytes").read_text())
        if disk["size"] < required:
            raise ValueError("The selected disk is too small for this image.")
        report(3, "Partitioning " + target)
        esp_uuid, root_uuid = str(uuid.uuid4()), str(uuid.uuid4())
        table = f"label: gpt\nsize=512MiB,type=U,uuid={esp_uuid}\ntype=L\n"
        run("sfdisk", "--lock=yes", "--wipe", "always", "--wipe-partitions", "always", target,
            input=table.encode())
        run("udevadm", "settle")
        prefix = target + ("p" if target[-1].isdigit() else "")
        run("mkfs.vfat", "-F32", "-n", "COUCHMIX", prefix + "1")
        run("mkfs.ext4", "-q", "-F", "-m0", "-L", "couchmix", "-U", root_uuid, prefix + "2")
        root = Path(tmp) / "target"
        with mounted(prefix + "2", root):
            report(12, "Copying the operating system")
            excluded = ["/dev/*", "/proc/*", "/sys/*", "/run/*", "/tmp/*", "/mnt/*", "/media/*",
                        "/home/*", "/root/*", "/etc/*", "/boot/efi/*", "/var/log/*", "/var/tmp/*",
                        "/var/lib/bluetooth/*", "/var/lib/NetworkManager/*", "/var/lib/systemd/*",
                        "/var/lib/couchmix*", "/var/lib/dbus/machine-id", "/var/cache/*"]
            # deb-systemd-helper uses these records on package upgrades. The
            # rest of systemd's state (including the random seed) is per boot or machine.
            package_units = [f"--include=/var/lib/systemd/deb-systemd-{scope}helper-{state}/***"
                             for scope in ("", "user-") for state in ("enabled", "masked")]
            run("rsync", "-aHAXx", "--numeric-ids", *package_units, *("--exclude=" + x for x in excluded),
                "/", str(root) + "/")
            # Factory-owned home and configuration exclude all changes made in Try from USB.
            run("tar", "--numeric-owner", "--xattrs", "--acls", "-xpf", factory, "-C", root)
            (root / "etc/machine-id").write_text("")
            for key in (root / "etc/ssh").glob("ssh_host_*"):
                key.unlink()
            (root / "var/lib/dbus").mkdir(parents=True, exist_ok=True)
            (root / "var/lib/dbus/machine-id").symlink_to("/etc/machine-id")
            esp = root / "boot/efi"
            with mounted(prefix + "1", esp):
                report(90, "Installing signed UEFI boot files")
                live_esp = Path("/boot/efi")
                for name in ("EFI", "couchmix-boot.txt"):
                    src = live_esp / name
                    if src.is_dir():
                        shutil.copytree(src, esp / name)
                    else:
                        shutil.copyfile(src, esp / name)
                for name in PRESEEDS:
                    for src in [live_esp / name, Path("/var/lib/couchmix/preseed") / name]:
                        if src.is_file():
                            shutil.copyfile(src, esp / name)
                            break
                write_boot_config(root, esp, root_uuid, esp_uuid)
                marker = root / MARKER.relative_to("/")
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.touch()
                for name in ("BOOTX64.EFI", "grubx64.efi", "grub.cfg"):
                    if not (esp / "EFI/BOOT" / name).stat().st_size:
                        raise RuntimeError(f"Empty UEFI fallback boot file: {name}")
                try:
                    run("efibootmgr", "--create", "--disk", target, "--part", "1",
                        "--label", "Couchmix", "--loader", r"\EFI\debian\shimx64.efi")
                    boot_note = ""
                except (OSError, subprocess.CalledProcessError) as exc:
                    print(f"Firmware boot entry unavailable, using the signed fallback loader: {exc}", file=sys.stderr)
                    boot_note = " If prompted, select the internal drive in the UEFI boot menu."
                run("sync", "-f", str(root))
        report(100, "Installed! Unplug the USB drive and press A to restart." + boot_note)


class Installer:
    def __init__(self, changed):
        self.changed = changed
        self.lock = threading.Lock()
        self.status = dict(available=False, disks=[], phase="ready", message="", progress=0)
        self.refresh()

    def refresh(self):
        with self.lock:
            if self.status["phase"] in ("installing", "done"):
                return
            try:
                drives = disks()
            except (OSError, subprocess.SubprocessError, ValueError) as exc:
                self.status.update(available=False, disks=[], message=str(exc))
            else:
                self.status.update(available=bool(drives), disks=drives)

    def wire(self):
        with self.lock:
            return self.status.copy()

    def start(self, msg):
        with self.lock:
            if self.status["phase"] in ("installing", "done"):
                return {"ok": False, "error": "Installation is already in progress or complete."}
            disk = next((d for d in self.status["disks"] if d["path"] == msg.get("target")), None)
            if not disk or msg.get("confirm") is not True or msg.get("id") != disk["id"]:
                return {"ok": False, "error": "Select and confirm an available disk."}
            self.status.update(phase="installing", message="Starting installer", progress=0)
        threading.Thread(target=self._worker, args=(disk,), daemon=True).start()
        return {"ok": True, "installer": self.wire()}

    def _worker(self, disk):
        try:
            with subprocess.Popen(["pkexec", "--disable-internal-agent", HELPER, disk["path"], disk["id"]],
                                  stdout=subprocess.PIPE, text=True) as proc:
                for line in proc.stdout:
                    event = json.loads(line)
                    with self.lock:
                        self.status.update(message=event["message"], progress=event["progress"])
                    self.changed()
                if proc.wait():
                    raise RuntimeError(self.wire()["message"] or "Disk installation failed.")
            with self.lock:
                self.status.update(phase="done")
        except (OSError, ValueError, RuntimeError) as exc:
            with self.lock:
                self.status.update(phase="error", message=str(exc))
        self.changed()


if __name__ == "__main__":
    if sys.argv[1:] == ["--live"]:
        sys.exit(0 if disks() else 1)
    if len(sys.argv) != 3 or os.geteuid() != 0:
        sys.exit("Usage: couchmix-install-disk DEVICE ID (run as root)")
    try:
        install(*sys.argv[1:])
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"message": str(exc), "progress": 0}), flush=True)
        sys.exit(1)
