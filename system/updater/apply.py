"""Verify, write and specialize an OTA slot within a private mount namespace."""
import contextlib
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import tarfile
import tempfile

from artifacts import semver_key, verify_manifest
from slots import patch_stream

STAGE = Path("/data/updater/staging")
KEYS = Path("/etc/couchmix/update-keys/update-signers")
CONTROL = Path("/data/system/updater")
MIB = 1024 * 1024


def release_fields(path):
    return dict(line.split("=", 1) for line in path.read_text().splitlines()
                if "=" in line and not line.startswith("#"))


def open_staged(directory, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError(f"staged {name} must be a regular file")
    return os.fdopen(fd, "rb")


@contextlib.contextmanager
def verified_bundle(installed):
    # The two parent directories are created by the image and root-owned. Pin
    # the staging directory as well as each regular input, and reject symlinks.
    directory = os.open(STAGE, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        with open_staged(directory, "manifest.json") as raw, open_staged(directory, "manifest.json.sig") as sig:
            manifest = verify_manifest(raw.read(32769), sig.read(32769), KEYS)
        current = semver_key(installed["VERSION"])
        minimum = semver_key(manifest.get("min_from_version"))
        if (installed["BOARD"] != manifest["board"] or current is None
                or semver_key(manifest["version"]) <= current or minimum and current < minimum):
            raise ValueError("release is incompatible with the board or installed version")
        with open_staged(directory, "bundle.tar.zst") as source, tempfile.TemporaryFile(dir=CONTROL) as private:
            if os.fstat(source.fileno()).st_size != manifest["size"]:
                raise ValueError("wrong staged bundle size")
            digest = hashlib.sha256()
            remaining = manifest["size"]
            while remaining:
                data = source.read(min(MIB, remaining))
                if not data:
                    raise ValueError("truncated staged bundle")
                digest.update(data)
                private.write(data)
                remaining -= len(data)
            if source.read(1) or digest.hexdigest() != manifest["sha256"]:
                raise ValueError("staged bundle checksum mismatch")
            # Only this process can modify these exact verified bytes. Even an
            # open writable fd in the user's process cannot change this inode.
            private.seek(0)
            yield manifest, private
    finally:
        os.close(directory)


def inactive_devices(board, slot):
    root_id = Path("/").stat().st_dev
    disk = (Path("/sys/dev/block") / f"{os.major(root_id)}:{os.minor(root_id)}").resolve(strict=True).parent
    labels = ["ROOT_" + slot] + (["BOOT_" + slot] if board == "pi5" else [])
    devices = []
    for label in labels:
        path = Path("/dev/disk/by-partlabel") / label
        device = path.stat()
        if not stat.S_ISBLK(device.st_mode):
            raise ValueError(f"{label} must be a block device")
        num = f"{os.major(device.st_rdev)}:{os.minor(device.st_rdev)}"
        sysfs = (Path("/sys/dev/block") / num).resolve(strict=True)
        if (sysfs.parent != disk or device.st_rdev == root_id or
                f"PARTNAME={label}" not in (sysfs / "uevent").read_text().splitlines()):
            raise ValueError(f"{label} does not identify an inactive partition on this console")
        # The by-partlabel symlink can be retargeted when a second card is
        # inserted. Pin the verified kernel device number for every later open.
        devices.append((Path("/dev/block") / num, int((sysfs / "size").read_text()) * 512))
    return devices


def write_archive(archive, targets, slot, progress):
    # Do not extract paths from the tar onto a filesystem. Each verified
    # regular member has one permissible destination and a bounded size.
    expected = []
    for name, (target, size) in zip(("rootfs", "boot"), targets):
        expected.extend([(name + ".img", target, size, False), (name + "-b.delta", target, size, True)])
    total = sum(size for _, size in targets)
    copied = 0
    image_size = 0
    for name, output, capacity, delta in expected:
        member = archive.next()
        if not member or not member.isreg() or member.name != name:
            raise ValueError(f"expected regular slot member {name}")
        if not delta:
            image_size = member.size
            if not (0 < image_size <= capacity) or image_size % 512:
                raise ValueError(f"{name} does not fit the fixed slot capacity")
        if delta and member.size > 2 * image_size:
            raise ValueError(f"oversize {name}")
        with archive.extractfile(member) as data:
            if delta:
                if slot == "B":
                    patch_stream(output, data, image_size)
            else:
                output.seek(0)
                while chunk := data.read(MIB):
                    if output.write(chunk) != len(chunk):
                        raise OSError(f"short slot write while installing {name}")
                    copied += len(chunk)
                    progress(copied / total)
    if archive.next() is not None:
        raise ValueError("unexpected trailing slot member")


def write_devices(bundle, devices, slot, progress):
    with contextlib.ExitStack() as handles:
        targets = []
        for path, size in devices:
            # Linux rejects an exclusive open on a mounted/in-use partition.
            target = handles.enter_context(os.fdopen(os.open(path, os.O_RDWR | os.O_EXCL), "r+b"))
            targets.append((target, size))
        with subprocess.Popen(["zstd", "-dq", "--stdout"], stdin=bundle, stdout=subprocess.PIPE) as decoder:
            try:
                with tarfile.open(mode="r|", fileobj=decoder.stdout) as archive:
                    write_archive(archive, targets, slot, progress)
                # Consume tar padding; zstd's checksum is reported at EOF.
                while decoder.stdout.read(MIB):
                    pass
                if decoder.wait():
                    raise ValueError("invalid compressed slot bundle")
            finally:
                decoder.stdout.close()
                if decoder.poll() is None:
                    decoder.kill()
        for target, _ in targets:
            target.flush()
            os.fsync(target.fileno())


@contextlib.contextmanager
def mount(path, folder, kind):
    subprocess.run(["mount", "-t", kind, "-o", "nodev,nosuid,noexec", path, folder], check=True)
    try:
        yield Path(folder)
    finally:
        subprocess.run(["umount", folder], check=True)


def validate_slot(root, boot, board, slot, manifest, country):
    release = release_fields(root / "etc/couchmix-release")
    expected = {"BOARD": board, "SLOT": slot, "LAYOUT": "ab",
                "VERSION": manifest["version"], "REVISION": manifest["revision"]}
    if any(release.get(k) != v for k, v in expected.items()):
        raise ValueError("written slot identity differs from the signed release")
    mounts = [line.split() for line in (root / "etc/fstab").read_text().splitlines()
              if line.strip() and not line.lstrip().startswith("#")]
    for point, label in ([("/", "ROOT_" + slot), ("/data", "DATA"), ("/boot/couchmix-card", "COUCHMIX")]
                         + ([("/boot/firmware", "BOOT_" + slot)] if board == "pi5" else [])):
        if [fields[0] for fields in mounts if len(fields) >= 2 and fields[1] == point] != ["PARTLABEL=" + label]:
            raise ValueError(f"written slot has the wrong {point} mount")
    config = boot / ("cmdline.txt" if board == "pi5" else "armbianEnv.txt")
    text = config.read_text()
    key = "root" if board == "pi5" else "rootdev"
    if re.findall(rf"(?:^|\s){key}=([^\s]+)", text) != ["PARTLABEL=ROOT_" + slot]:
        raise ValueError("written slot boots the wrong root")
    if country:
        if not re.fullmatch("[A-Z]{2}", country):
            raise ValueError("invalid persisted Wi-Fi country")
        setting = f"cfg80211.ieee80211_regdom={country}"
        if board == "pi5":
            text = " ".join([word for word in text.split() if not word.startswith("cfg80211.ieee80211_regdom=")] + [setting]) + "\n"
        else:
            lines = text.splitlines()
            args = [line for line in lines if line.startswith("extraargs=")]
            if len(args) > 1:
                raise ValueError("ambiguous Armbian boot arguments")
            words = args[0].removeprefix("extraargs=").split() if args else []
            new = "extraargs=" + " ".join([word for word in words if not word.startswith("cfg80211.ieee80211_regdom=")] + [setting])
            lines = [new if line.startswith("extraargs=") else line for line in lines]
            text = "\n".join(lines if args else lines + [new]) + "\n"
        config.write_text(text)


def check_written(devices, board, slot, manifest):
    country_path = Path("/data/system/wifi-country")
    country = country_path.read_text().strip() if country_path.exists() else None
    with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as mounts:
        root = mounts.enter_context(mount(devices[0][0], tmp, "ext4"))
        if board == "pi5":
            bootdir = mounts.enter_context(tempfile.TemporaryDirectory())
            boot = mounts.enter_context(mount(devices[1][0], bootdir, "vfat"))
        else:
            boot = root / "boot"
        validate_slot(root, boot, board, slot, manifest, country)
