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
import stat
import subprocess
import sys
import time

from cli_common import Fail, clean_text, say

BOOT_IDS = {("0a5c", "2712"): "pi5", ("2207", "350b"): "rock5c"}
GADGET = ("0a5c", "0104")
BLOCK = 1024 * 1024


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
                                stderr=subprocess.PIPE, timeout=45)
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
    for node in Path("/sys/bus/usb/devices").iterdir():
        board = BOOT_IDS.get(_linux_usb_id(node))
        if board:
            try:
                bus, dev = (int((node / key).read_text()) for key in ("busnum", "devnum"))
            except FileNotFoundError:  # Device renumbered during the snapshot.
                continue
            path = f"/dev/bus/usb/{bus:03}/{dev:03}"
            found.append(Recovery(board, node.name, os.access(path, os.R_OK | os.W_OK)))
    return found


def _linux_disks():
    rows = json.loads(command("lsblk", "--json", "--bytes", "--tree", "--output",
                              "NAME,KNAME,PATH,TYPE,RM,RO,SIZE,MODEL,TRAN,SERIAL,MOUNTPOINTS,MAJ:MIN,LOG-SEC"))["blockdevices"]
    return list(filter(None, (_linux_disk(row) for row in rows)))


def _linux_disk(row):
    if (row["type"] != "disk" or row["ro"] or not row["size"]
            or (row["tran"] != "usb" and not (row["rm"] and row["tran"] in ("mmc", None)))):
        return None
    mounts = []
    parts = [row, *row.get("children", [])]
    for part in parts:
        if part is not row and (part["type"] != "part" or part.get("children")):
            return None  # Device mapper, RAID or another stacked consumer.
        for mount in filter(None, part["mountpoints"]):
            if not mount.startswith(("/media/", "/run/media/", "/mnt/")):
                return None  # /, /boot, /home, swap, bind mounts, or other live system use.
            mounts.append(mount)
    node = (Path("/sys/dev/block") / row["maj:min"]).resolve(strict=True)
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


def _mac_plist(*args):
    return plistlib.loads(command(*args))


def _mac_usb_tree():
    # IOService children connect a USB host device to its SCSI LUN's IOMedia
    # and BSD Name. The USB plane alone has no BSD disk children.
    roots = _mac_plist("ioreg", "-a", "-r", "-c", "IOUSBHostDevice", "-p", "IOService", "-w", "0")
    recovery, media = {}, {}

    def visit(node, port="", vidpid=None):
        if "idVendor" in node and "idProduct" in node and node.get("locationID") is not None:
            port = str(node["locationID"])
            vidpid = (f"{node['idVendor']:04x}", f"{node['idProduct']:04x}")
            if vidpid in BOOT_IDS:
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
        info = _mac_plist("diskutil", "info", "-plist", name)
        if (not info.get("WholeDisk", info.get("Whole")) or info.get("Writable") is not True
                or info.get("TotalSize", 0) <= 0):
            continue
        if info.get("Internal") is not False and not (info.get("BusProtocol") == "Secure Digital"
                                                      and info.get("RemovableMedia") is True):
            continue
        port, vidpid, entry = media.get(name, ("", None, None))
        # devfs regenerates the raw device node when media are replaced.
        node = os.stat("/dev/r" + name)
        identity = f"{node.st_ino}|{getattr(node, 'st_birthtime', '')}|{entry}|{info.get('DeviceTreePath', '')}"
        disks.append(Disk("/dev/" + name, info["TotalSize"], clean_text(info.get("MediaName") or name, 100),
                          identity, port, vidpid == GADGET, sector=int(info["DeviceBlockSize"])))
    return disks


def recovery_devices():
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


def wait_pi_disk(before, timeout=60, location=None):
    existing = {d.path for d in before}
    deadline = time.monotonic() + timeout
    candidate = None
    since = 0
    while time.monotonic() < deadline:
        disks = [d for d in list_disks() if d.path not in existing and d.gadget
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
    # A successful sync is sufficient on embedded SD readers without an
    # eject mechanism. USB mass storage has a SCSI device we can detach.
    _same_disk(disk)
    if mac:
        command("diskutil", "eject", disk.path)
    else:
        node = Path("/sys/class/block") / Path(disk.path).name / "device/delete"
        if node.is_file():
            node.write_text("1\n")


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


def helper_main():
    # This entry point is intentionally independent of CLI setup, network
    # access, caches and key management. Input image bytes arrive on a pipe.
    path, identity, count, *pipe = sys.argv[1:]
    if pipe:
        from kit.flash_host_windows import worker_pipe
        with worker_pipe(*map(int, pipe)) as source:
            _worker(path, identity, int(count), source)
    else:
        try:
            _worker(path, identity, int(count), sys.stdin.buffer)
        except (OSError, Fail) as error:
            raise SystemExit(f"Disk writer: {clean_text(error, 400)}") from None


def _helper_argv(disk, total):
    # -I shields the elevated helper from PYTHONPATH and the caller's cwd.
    # __file__ can live inside the self-contained zipapp or under dev/kit.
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
    argv = _helper_argv(disk, total)
    if sys.platform == "win32":
        from kit.flash_host_windows import elevated_pipe
        with elevated_pipe(argv) as sink:
            _send_chunks(chunks, sink, total)
        return
    if os.geteuid() != 0:
        # Elevate precisely this writer. sudo reads a password from the
        # terminal; stdin remains exclusively the binary image stream.
        argv = ["sudo", "--", *argv]
    with subprocess.Popen(argv, stdin=subprocess.PIPE) as proc:
        try:
            with proc.stdin as sink:
                _send_chunks(chunks, sink, total)
        except BrokenPipeError:
            pass  # The worker prints the cause to the terminal.
        if proc.wait() != 0:
            raise Fail("The raw disk helper failed; see its diagnostic above")
