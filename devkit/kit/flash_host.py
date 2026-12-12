"""Identify external media and stream one image to a checked whole disk.

Only the subprocess which opens the raw disk needs elevated permissions.
Disk objects include an attachment identity so an OS reusing a device name
after the user confirms it doesn't silently select a different drive.
"""
import array
import contextlib
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import time

from cli_common import Fail, clean_text, say

BOOT_IDS = {("0a5c", "2712"): "pi5", ("2207", "350b"): "rk3588", ("18d1", "d00d"): "fastboot"}
GADGET = ("0a5c", "0104")
BLOCK = 1024 * 1024


def sudo_argv(argv):
    """Ensure sudo credentials are fresh. Child stdin is reserved for data."""
    sudo = shutil.which("sudo")
    if not sudo:
        raise Fail("Raw USB/disk access requires sudo on this host. Install sudo or grant USB access "
                   "with a udev rule for a board in recovery mode.")
    if sys.stdin.isatty():
        cached = subprocess.run([sudo, "-n", "true"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if cached.returncode and subprocess.run([sudo, "-v"]).returncode:
            raise Fail("sudo could not authorize the flash. Check the account's sudo access and retry.")
    return [sudo, "-n", "--", *argv]


class DiscoveryPending(Fail):
    """A recognized recovery device hasn't acquired its full OS identity yet."""


@dataclass(frozen=True)
class Recovery:
    board: str
    location: str
    writable: bool
    needs_driver: bool = False


@dataclass(frozen=True)
class Disk:
    path: str
    size: int
    model: str
    identity: str
    location: str = ""
    gadget: bool = False
    mounts: tuple = field(default=(), compare=False, repr=False)
    sector: int = 512


def command(*args):
    try:
        result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=90)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Fail(f"Couldn't run {args[0]}: {exc}") from None
    if result.returncode:
        raise Fail(f"{args[0]} failed: {clean_text(result.stderr.decode(errors='replace'), 320)}")
    return result.stdout


def _linux_usb_id(node):
    try:
        return tuple((node / name).read_text().strip().lower() for name in ("idVendor", "idProduct"))
    except FileNotFoundError:
        return None


def _linux_recovery():
    found = []
    try:
        nodes = list(Path("/sys/bus/usb/devices").iterdir())
    except FileNotFoundError:
        return found
    for node in nodes:
        board = BOOT_IDS.get(_linux_usb_id(node))
        if board:
            try:
                bus, dev = (int((node / key).read_text()) for key in ("busnum", "devnum"))
            except (FileNotFoundError, ValueError):
                raise DiscoveryPending(f"Waiting for Linux to enumerate the {board} USB device") from None
            path = f"/dev/bus/usb/{bus:03}/{dev:03}"
            found.append(Recovery(board, node.name, os.access(path, os.R_OK | os.W_OK)))
    return found


def _linux_disks():
    rows = json.loads(command("lsblk", "--json", "--bytes", "--tree", "--output",
                              "NAME,KNAME,PATH,TYPE,RM,RO,SIZE,MODEL,TRAN,SERIAL,MOUNTPOINTS,MAJ:MIN,LOG-SEC"))["blockdevices"]
    disks = []
    for row in rows:
        try:
            disk = _linux_disk(row)
        except FileNotFoundError:
            continue  # Device left between lsblk and sysfs inspection.
        if disk:
            disks.append(disk)
    return disks


def _linux_disk(row):
    if (row["type"] != "disk" or row["ro"] not in (False, "0") or not row["size"]
            or row["tran"] not in ("usb", "mmc", None)):
        return None
    mounts = []
    parts = [row, *row.get("children", [])]
    for part in parts:
        if part is not row and (part["type"] != "part" or part.get("children")):
            return None  # Device mapper, RAID or another stacked consumer.
        if not isinstance(part.get("mountpoints"), list):
            return None
        for mount in filter(None, part["mountpoints"]):
            if not mount.startswith(("/media/", "/run/media/", "/mnt/")):
                return None  # /, /boot, /home, swap, bind mounts, or other live system use.
            mounts.append(mount)
    if not row.get("maj:min") or not row.get("log-sec") or not row.get("path"):
        return None
    node = (Path("/sys/dev/block") / row["maj:min"]).resolve(strict=True)
    if row["tran"] != "usb":
        # mmcblk names are shared by soldered eMMC and removable SD, and
        # native SD controllers can report RM=0. Use the kernel's card type.
        try:
            if (node / "device/type").read_text().strip() != "SD":
                return None
        except FileNotFoundError:
            return None
    try:
        seq = (node / "diskseq").read_text().strip()
    except FileNotFoundError:
        # On older kernels there is no attachment generation. Sysfs inode
        # identity also changes on remove/add for these physical devices.
        seq = ""
    location = ""
    gadget = False
    for parent in node.parents:
        usb_id = _linux_usb_id(parent)
        if usb_id:
            location, gadget = parent.name, usb_id == GADGET
            break
    identity = f"{row['maj:min']}|{seq}|{node.stat().st_ino}|{row['serial'] or ''}"
    return Disk(row["path"], int(row["size"]), clean_text(row["model"] or row["name"], 100),
                identity, location, gadget, tuple(mounts), int(row["log-sec"]))


def _mac_plist(*args, empty=None):
    raw = command(*args)
    if empty is not None and not raw.strip():
        return empty
    return plistlib.loads(raw)


def _mac_usb_tree():
    # IOService children connect a USB host device to its SCSI LUN's IOMedia
    # and BSD Name. The USB plane alone has no BSD disk children.
    roots = _mac_plist("ioreg", "-a", "-r", "-c", "IOUSBHostDevice", "-p", "IOService", "-w", "0", empty=[])
    recovery, media = {}, {}

    def visit(node, port="", vidpid=None):
        if "idVendor" in node and "idProduct" in node:
            port = str(node["locationID"]) if node.get("locationID") is not None else ""
            vidpid = (f"{node['idVendor']:04x}", f"{node['idProduct']:04x}")
            if vidpid in BOOT_IDS:
                if not port:
                    raise DiscoveryPending("Waiting for macOS to identify the recovery device's USB port")
                recovery[port] = Recovery(BOOT_IDS[vidpid], port, True)
        if node.get("Whole") and node.get("BSD Name"):
            media[node["BSD Name"]] = (port, vidpid, node.get("IORegistryEntryID"))
        for child in node.get("IORegistryEntryChildren", ()):
            visit(child, port, vidpid)
    for root in roots:
        visit(root)
    return list(recovery.values()), media


def _mac_system_disks():
    root = _mac_plist("diskutil", "info", "-plist", "/")
    parent = root.get("ParentWholeDisk") or root.get("DeviceIdentifier")
    if not parent:
        raise Fail("diskutil couldn't identify the startup disk")
    if not root.get("APFSContainerReference") and root.get("FilesystemType") != "apfs":
        return {parent}
    container = root.get("APFSContainerReference") or parent
    containers = _mac_plist("diskutil", "apfs", "list", "-plist")["Containers"]
    for group in containers:
        if group.get("ContainerReference") == container:
            parents = set()
            for store in group["PhysicalStores"]:
                info = _mac_plist("diskutil", "info", "-plist", store["DeviceIdentifier"])
                parents.add(info["ParentWholeDisk"])
            if parents:
                return parents
    raise Fail("diskutil couldn't identify the physical stores backing macOS")


def _mac_disks():
    system = _mac_system_disks()
    media = _mac_usb_tree()[1]
    disks = []
    inventory = _mac_plist("diskutil", "list", "-plist", "physical")
    for name in inventory["WholeDisks"]:
        if name in system or not re.fullmatch(r"disk\d+", name):
            continue
        try:
            info = _mac_plist("diskutil", "info", "-plist", name)
        except Fail:
            if not os.path.exists("/dev/" + name):
                continue  # Disk removed while diskutil was listing it.
            raise
        if (not info.get("WholeDisk", info.get("Whole")) or info.get("Writable") is not True
                or not info.get("TotalSize") or not info.get("DeviceBlockSize")):
            continue
        if info.get("Internal") is not False and not (info.get("BusProtocol") in ("Secure Digital", "USB")
                                                      and info.get("RemovableMedia") is True):
            continue
        port, vidpid, entry = media.get(name, ("", None, None))
        # devfs regenerates the raw device node when media are replaced.
        try:
            node = os.stat("/dev/r" + name)
        except FileNotFoundError:
            continue
        identity = f"{node.st_ino}|{getattr(node, 'st_birthtime', '')}|{entry}|{info.get('DeviceTreePath', '')}"
        disks.append(Disk("/dev/" + name, info["TotalSize"], clean_text(info.get("MediaName") or name, 100),
                          identity, port, vidpid == GADGET, sector=int(info["DeviceBlockSize"])))
    return disks


def recovery_devices():
    # A partly enumerated companion board makes *the entire snapshot*
    # unusable: a native tool could otherwise select the wrong endpoint.
    for attempt in range(4):
        try:
            return _recovery_snapshot()
        except DiscoveryPending:
            if attempt == 3:
                raise
            time.sleep(0.3)


def _recovery_snapshot():
    if sys.platform.startswith("linux"):
        return _linux_recovery()
    if sys.platform == "darwin":
        return _mac_usb_tree()[0]
    if sys.platform == "win32":
        from kit.flash_host_windows import recovery
        return recovery()
    raise Fail(f"USB discovery is unavailable on {sys.platform}")


def usb_boards():
    return [d.board for d in recovery_devices()]


def list_disks():
    if sys.platform.startswith("linux"):
        return _linux_disks()
    if sys.platform == "darwin":
        return _mac_disks()
    if sys.platform == "win32":
        from kit.flash_host_windows import disks
        return disks()
    raise Fail(f"Disk flashing is unavailable on {sys.platform}")


def get_disk(path):
    name = os.fspath(path)
    if sys.platform == "darwin":
        name = re.sub(r"^/dev/rdisk(\d+)$", r"/dev/disk\1", name)
    for disk in list_disks():
        if os.path.normcase(disk.path) == os.path.normcase(name):
            if disk.sector != 512:
                raise Fail("Couchmix board images require a disk with 512-byte logical sectors")
            return disk
    raise Fail(f"{clean_text(name)} isn't an available writable, external whole disk. "
               "System disks and disks in active system use are excluded.")


def wait_pi_disk(before, timeout=90, location=None):
    existing = {d.path for d in before}
    deadline = time.monotonic() + timeout
    candidate = None
    since = 0
    while time.monotonic() < deadline:
        try:
            snapshot = list_disks()
        except DiscoveryPending:
            snapshot = []  # Restart stability timing when a USB tree is incomplete.
        disks = [d for d in snapshot if d.path not in existing and d.gadget
                 and (location is None or d.location == location)]
        if len(disks) > 1:
            raise Fail("The Pi exported several disks. Select one with --board pi5 --device PATH: "
                       + ", ".join(d.path for d in disks))
        current = disks[0] if disks else None
        if current and current == candidate and time.monotonic() - since >= 2:
            return current
        if current != candidate:
            since = time.monotonic()
            candidate = current
        time.sleep(0.5)
    raise Fail("No new Raspberry Pi mass-storage disk appeared. Check the Pi's storage, power, "
               "and USB data cable.")


def _same_disk(expected):
    current = get_disk(expected.path)
    if current != expected:
        raise Fail(f"{expected.path} changed after selection. Select the drive again.")
    return current


@contextlib.contextmanager
def best_effort_eject():
    """The image is durable at this point. Keep its provisioning receipt."""
    try:
        yield
    except (OSError, Fail) as exc:
        say(f"Image written and flushed. Eject the drive in your operating system before unplugging it. "
            f"Automatic eject: {clean_text(exc, 200)}", stream=sys.stderr)


@contextlib.contextmanager
def _unix_target(disk):
    # Re-enumerate immediately before unmount and again after opening. On
    # Linux the exclusive block-device open also rejects mounts/holders that
    # appeared after our last snapshot.
    current = _same_disk(disk)
    mac = sys.platform == "darwin"
    if mac:
        command("diskutil", "unmountDisk", disk.path)
        raw = disk.path.replace("/dev/disk", "/dev/rdisk", 1)
    else:
        for mount in sorted(set(current.mounts), key=len, reverse=True):
            command("umount", "--", mount)
        raw = disk.path
    flags = os.O_RDWR | os.O_NOFOLLOW | (0 if mac else os.O_EXCL)
    fd = os.open(raw, flags)
    with os.fdopen(fd, "r+b", buffering=0) as drive:
        handle = os.fstat(fd)
        if not (stat.S_ISCHR(handle.st_mode) if mac else stat.S_ISBLK(handle.st_mode)):
            raise Fail("The selected path is no longer a raw disk")
        if handle.st_rdev != os.stat(raw, follow_symlinks=False).st_rdev:
            raise Fail("The selected device changed while opening it")
        if not mac:
            import fcntl
            sequence = disk.identity.split("|")[1]
            if sequence:
                actual = array.array("Q", [0])
                fcntl.ioctl(fd, 0x80081280, actual)  # BLKGETDISKSEQ
                if str(actual[0]) != sequence:
                    raise Fail("The selected media changed while opening it")
        _same_disk(disk)
        yield drive
        os.fsync(fd)
        if not mac:
            # Retain the exclusive disk handle through detach: udev may
            # otherwise remount the freshly written partitions first.
            node = Path("/sys/class/block") / Path(disk.path).name / "device/delete"
            if node.exists() or not Path(disk.path).name.startswith("mmcblk"):
                with best_effort_eject():
                    # Revalidate *after* opening the attribute. A USB disconnect
                    # then can't redirect this write to the next drive at sdb.
                    with os.fdopen(os.open(node, os.O_WRONLY | os.O_NOFOLLOW), "w") as detach:
                        _same_disk(disk)
                        detach.write("1\n")
    if mac:
        with best_effort_eject():
            _same_disk(disk)
            command("diskutil", "eject", disk.path)


def _write_all(destination, data):
    view = memoryview(data)
    while view:
        count = destination.write(view)
        if not count:
            raise OSError("short disk write")
        view = view[count:]


def _transfer(source, destination, total):
    written = 0
    while written < total:
        data = source.read(min(BLOCK, total - written))
        if not data:
            raise Fail("Image stream ended early; the disk was only partly flashed")
        _write_all(destination, data)
        written += len(data)
    if source.read(1):
        raise Fail("Image exceeded its verified length")


def _worker(path, identity, total, source):
    disk = get_disk(path)
    if disk.identity != identity or not 0 < total <= disk.size or total % 512:
        raise Fail("The target changed, is too small, or the image isn't a whole number of sectors")
    if sys.platform == "win32":
        from kit.flash_host_windows import target
    else:
        target = _unix_target
    with target(disk) as drive:
        _transfer(source, drive, total)


def _repair_worker(path, identity, spec, source):
    from . import repair
    _, board, version, *numbers = spec.split(":")
    labels = repair.labels(board)
    if len(numbers) != len(labels):
        raise Fail("Missing repair image lengths")
    sizes = dict(zip(labels, map(int, numbers)))
    disk = get_disk(path)
    if (disk.identity != identity or disk.sector != 512 or sum(sizes.values()) > disk.size or
            any(size <= 0 or size % 512 or size > repair.MAX_SLOT for size in sizes.values())):
        raise Fail("The selected disk changed or does not fit the repair images")
    if sys.platform == "win32":
        from .flash_host_windows import target
    else:
        target = _unix_target
    with target(disk) as drive:
        repair.repair_stream(drive, disk.size, board, sizes, version, source)


def helper_main():
    # This entry point is intentionally independent of CLI setup, network
    # access, caches and key management. Input image bytes arrive on a pipe.
    path, identity, count, *pipe = sys.argv[1:]
    repair = count.startswith("repair:")
    worker, length = (_repair_worker, count) if repair else (_worker, int(count))
    if pipe:
        from kit.flash_host_windows import worker_pipe
        with worker_pipe(*map(int, pipe)) as source:
            worker(path, identity, length, source)
    else:
        try:
            worker(path, identity, length, sys.stdin.buffer)
        except (OSError, Fail) as error:
            raise SystemExit(f"Disk writer: {clean_text(error, 400)}") from None


def _helper_argv(disk, total):
    # -I shields the elevated helper from PYTHONPATH and the caller's cwd.
    # __file__ can live inside the self-contained zipapp or under devkit/kit.
    library = str(Path(__file__).absolute().parent.parent)
    bootstrap = ("import sys; sys.path.insert(0,sys.argv.pop(1)); "
                 "from kit.flash_host import helper_main; helper_main()")
    return [sys.executable, "-I", "-B", "-c", bootstrap, library, disk.path, disk.identity, str(total)]


def _send_chunks(chunks, sink, total):
    sent = shown = 0
    for data in chunks:
        if sent + len(data) > total:
            raise Fail("Image exceeded its verified length")
        _write_all(sink, data)
        sent += len(data)
        if sent - shown >= 64 * BLOCK:
            say(f"Writing {sent // BLOCK} / {total // BLOCK} MiB", stream=sys.stderr)
            shown = sent
    if sent != total:
        raise Fail("Image stream ended before its verified length")


def write_disk(disk, chunks, total):
    _same_disk(disk)
    if not 0 < total <= disk.size or total % 512:
        raise Fail("The image doesn't fit the selected disk or isn't sector aligned")
    _stream_worker(_helper_argv(disk, total), chunks, total)


def repair_disk(disk, board, version, images):
    from .repair import labels
    _same_disk(disk)
    paths = [images[name] for name in labels(board)]
    sizes = [path.stat().st_size for path in paths]
    if sum(sizes) > disk.size or disk.sector != 512:
        raise Fail("The repair images do not fit the selected disk")
    def chunks():
        for path in paths:
            with path.open("rb") as source:
                yield from iter(lambda: source.read(BLOCK), b"")
    spec = ":".join(("repair", board, version, *map(str, sizes)))
    _stream_worker(_helper_argv(disk, spec), chunks(), sum(sizes))


def _stream_worker(argv, chunks, total):
    if sys.platform == "win32":
        from kit.flash_host_windows import elevated_pipe
        with elevated_pipe(argv) as sink:
            _send_chunks(chunks, sink, total)
        return
    if os.geteuid() != 0:
        # Elevate precisely this writer. sudo reads a password from the
        # terminal; stdin remains exclusively the binary image stream.
        argv = sudo_argv(argv)
    with subprocess.Popen(argv, stdin=subprocess.PIPE) as proc:
        try:
            with proc.stdin as sink:
                _send_chunks(chunks, sink, total)
        except BrokenPipeError:
            pass  # The worker prints the cause to the terminal.
        if proc.wait() != 0:
            raise Fail("The raw disk helper failed; see its diagnostic above")
