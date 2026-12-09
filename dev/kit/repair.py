"""Repair system slots from a verified OTA release while retaining the mounted card's DATA."""
import importlib.resources
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

from cli_common import Fail, say
from . import fat, flash_host, flash_image
from .artifacts import _release_stream

# The installed zipapp includes the same verifier and delta codec as the console.
_source_console = Path(__file__).resolve().parents[2] / "console"
if (_source_console / "updater/artifacts.py").is_file():
    sys.path.insert(0, str(_source_console))
from updater import artifacts, slots

CHUNK = 1024 * 1024
MAX_SLOT = 5 * 1024**3


def stable_tag(board, repo):
    tags = set()
    for page in range(1, flash_image.MAX_RELEASE_PAGES + 1):
        url = f"https://api.github.com/repos/{repo}/releases?per_page=100&page={page}"
        with _release_stream(url) as response:
            releases = json.loads(response.read())
        if not isinstance(releases, list):
            raise Fail("Invalid GitHub release listing")
        for release in releases:
            tag = release.get("tag_name", "")
            if (release.get("draft") or release.get("prerelease") or not artifacts.PUBLIC_TAG.fullmatch(tag)
                    or "-" in tag):
                continue
            names = {asset.get("name") for asset in release.get("assets", [])}
            manifest = artifacts.manifest_name(board, tag)
            if {manifest, manifest + ".sig", f"couchmix-ota-{board}-{tag}.tar.zst"} <= names:
                tags.add(tag)
        if len(releases) < 100:
            break
    if not tags:
        raise Fail(f"No stable signed A/B repair release for {board} is available")
    return max(tags, key=artifacts.semver_key)


def _copy_limited(source, output, limit):
    total = 0
    for chunk in iter(lambda: source.read(CHUNK), b""):
        total += len(chunk)
        if total > limit:
            raise Fail("OTA content exceeds its expected size")
        output.write(chunk)
    return total


def repair_assets(board, version, work):
    repo = flash_image.repository()
    tag = stable_tag(board, repo) if version is None else "v" + version.removeprefix("v")
    if not artifacts.PUBLIC_TAG.fullmatch(tag):
        raise Fail("Repair version must be a stable, beta, or rc release version")
    base = f"https://github.com/{repo}/releases/download/{tag}/"
    name = artifacts.manifest_name(board, tag)
    with _release_stream(base + name) as stream:
        raw = stream.read(artifacts.MAX_MANIFEST + 1)
    with _release_stream(base + name + ".sig") as stream:
        signature = stream.read(4097)
    resource = importlib.resources.files("kit").joinpath("update-signers")
    if not resource.is_file():
        resource = Path(__file__).resolve().parents[2] / "image/update-keys/update-signers"
    with importlib.resources.as_file(resource) as signers:
        manifest = artifacts.verify_manifest(raw, signature, signers)
    if manifest["tag"] != tag or manifest["board"] != board:
        raise Fail("Signed repair manifest does not match the requested board and release")
    bundle = work / manifest["asset"]
    say(f"Downloading the signed {board} repair release {tag} …")
    with _release_stream(base + manifest["asset"]) as stream, bundle.open("xb") as dest:
        _copy_limited(stream, dest, manifest["size"])
    artifacts.verify_bundle(bundle, manifest)
    return tag, unpack_slots(bundle, board, work)


def _extract_tar(archive, names, work):
    seen = set()
    for entry in archive:
        if entry.name not in names or entry.name in seen or not entry.isreg() or not 0 < entry.size <= MAX_SLOT + 64 * CHUNK:
            raise Fail("Unexpected or oversized file in the signed OTA bundle")
        seen.add(entry.name)
        with archive.extractfile(entry) as source, (work / entry.name).open("xb") as dest:
            if _copy_limited(source, dest, entry.size) != entry.size:
                raise Fail("Truncated OTA archive member")
    if seen != set(names):
        raise Fail("The signed OTA bundle is missing a slot image or delta")


def unpack_slots(bundle, board, work):
    groups = ["rootfs"] + (["boot"] if board == "pi5" else [])
    names = [name for group in groups for name in (group + ".img", group + "-b.delta")]
    if "zst" in tarfile.TarFile.OPEN_METH:
        with tarfile.open(bundle, "r:zst") as archive:
            _extract_tar(archive, names, work)
    elif shutil.which("zstd"):
        with subprocess.Popen(["zstd", "-qdc", "--", str(bundle)], stdout=subprocess.PIPE) as proc:
            with proc.stdout as source:
                with tarfile.open(fileobj=source, mode="r|") as archive:
                    _extract_tar(archive, names, work)
                while source.read(CHUNK):
                    pass
            if proc.wait():
                raise Fail("Could not decompress the signed zstd bundle")
    else:
        # Windows and macOS supply bsdtar/libarchive. Extract only to stdout
        # and create our own fixed paths, independent of archive path semantics.
        tar = shutil.which("bsdtar") or shutil.which("tar")
        if not tar:
            raise Fail("Repair requires zstd, a zstd-capable tar, or Python with zstd support")
        listing = subprocess.run([tar, "-tf", bundle], capture_output=True)
        if listing.returncode or sorted(listing.stdout.decode().splitlines()) != sorted(names):
            raise Fail("Could not read the OTA bundle with system tar. Install zstd and retry")
        for name in names:
            with subprocess.Popen([tar, "-xOf", bundle, name], stdout=subprocess.PIPE) as proc:
                with proc.stdout as source, (work / name).open("xb") as output:
                    _copy_limited(source, output, MAX_SLOT + 64 * CHUNK)
                if proc.wait():
                    raise Fail(f"Could not extract {name} from the signed OTA bundle")
    images = {}
    for group in groups:
        label = "ROOT" if group == "rootfs" else "BOOT"
        base = work / (group + ".img")
        size = base.stat().st_size
        if not 0 < size <= MAX_SLOT or size % 512:
            raise Fail(f"Invalid {label} slot size")
        delta = work / (group + "-b.delta")
        other = work / (group + "-b.img")
        slots.apply_delta(base, delta, other)
        delta.unlink()
        images[label + "_A"] = base
        images[label + "_B"] = other
    return images


def labels(board):
    if board not in artifacts.BOARDS:
        raise Fail("Unknown repair board")
    return ["ROOT_B", "ROOT_A"] + (["BOOT_B", "BOOT_A"] if board == "pi5" else [])


def read_exact(stream, count):
    result = bytearray()
    while len(result) < count:
        data = stream.read(min(count - len(result), CHUNK))
        if not data:
            raise Fail("Unexpected end of repair data")
        result.extend(data)
    return bytes(result)


def sector_changes(offset, old, new):
    changes = []
    for start in range(0, len(old), CHUNK):
        if old[start:start + CHUNK] != new[start:start + CHUNK]:
            for pos in range(start, min(start + CHUNK, len(old)), fat.SECTOR):
                block = new[pos:pos + fat.SECTOR]
                if old[pos:pos + fat.SECTOR] != block:
                    changes.append((offset + pos, bytes(block)))
    return changes


def repair_plan(drive, capacity, board, sizes, version):
    if not artifacts.PUBLIC_TAG.fullmatch("v" + version):
        raise Fail("Invalid repair version")
    parts = fat.repair_layout(drive, capacity, board)
    if set(sizes) != set(labels(board)) or any(parts[name].size != size for name, size in sizes.items()):
        raise Fail("Signed slot image sizes do not match this card's A/B layout; a full flash would be required")
    card = parts["COUCHMIX"]
    drive.seek(card.offset)
    old = read_exact(drive, card.size)
    copy = io.BytesIO(old)
    fat.mark_repaired(copy, card, version)
    marked = copy.getvalue()
    marker_changes = sector_changes(card.offset, old, marked)
    fat.reset_boot_selector(copy, card)
    selector_changes = sector_changes(card.offset, marked, copy.getbuffer())
    return parts, (marker_changes, selector_changes)


def flush(drive):
    drive.flush()
    if hasattr(drive, "fileno"):
        os.fsync(drive.fileno())


def repair_stream(drive, capacity, board, sizes, version, source):
    parts, stages = repair_plan(drive, capacity, board, sizes, version)
    for name in labels(board):
        drive.seek(parts[name].offset)
        left = parts[name].size
        while left:
            block = read_exact(source, min(left, CHUNK))
            flash_host._write_all(drive, block)
            left -= len(block)
    if source.read(1):
        raise Fail("Unexpected trailing repair data")
    flush(drive)
    for changes in stages:
        for offset, value in changes:
            drive.seek(offset)
            flash_host._write_all(drive, value)
        flush(drive)


def repair_rock(tools, recovery, work, capacity, version, images):
    from . import flash

    class Reader:
        def seek(self, offset):
            self.pos = offset

        def read(self, length):
            start, skip = divmod(self.pos, 512)
            sectors = (skip + length + 511) // 512
            if not hasattr(self, "cached") or not (self.cached <= self.pos and
                    self.pos + length <= self.cached + len(self.data)):
                sectors = min(capacity // 512 - start, max(2048, sectors))
                current = flash.rock_device(tools.executable, recovery, work)
                flash.native(tools.executable, ["cs", "1"], current, work)
                out = work / "repair-read.img"
                flash.native(tools.executable, ["rl", str(start), str(sectors), out], current, work)
                self.data = out.read_bytes()
                self.cached = start * 512
                if len(self.data) != sectors * 512:
                    raise Fail("Short read from ROCK 5C storage")
            index = self.pos - self.cached
            self.pos += length
            return self.data[index:index + length]

    reader = Reader()
    sizes = {name: p.stat().st_size for name, p in images.items()}
    with flash.private_file(work, "repair-read.img"):
        parts, stages = repair_plan(reader, capacity, "rock5c", sizes, version)
    for name in labels("rock5c"):
        flash.rock_write(tools, recovery, work, parts[name].start_lba, images[name])
    with flash.private_file(work, "selector-sector.img") as path:
        for changes in stages:
            for offset, value in changes:
                path.write_bytes(value)
                flash.rock_write(tools, recovery, work, offset // 512, path)


def run(args):
    from . import flash, flash_tools
    if args.image or args.prerelease or args.no_prepare or args.system or args.wifi is not None or args.wifi_hidden or args.wifi_psk_stdin:
        raise Fail("Repair takes --version, --board, --device and --yes, and preserves existing provisioning")
    if not args.yes and not sys.stdin.isatty():
        raise Fail("Use --yes to confirm a repair in a script")
    recovery, disk = flash.choose_target(args)
    board = args.board or (recovery.board if recovery else None)
    if board is None:
        raise Fail("Select the board for this card with --board pi5 or --board rock5c")
    with tempfile.TemporaryDirectory(prefix="couchmix-repair-") as tmp:
        work = Path(tmp)
        if os.name == "nt":
            flash.private_windows_stage(work)
        try:
            tag, images = repair_assets(board, args.version, work)
        except (ValueError, OSError, tarfile.TarError, subprocess.SubprocessError) as exc:
            raise Fail(f"Could not prepare a verified repair bundle: {exc}") from exc
        rock = recovery and board == "rock5c"
        if recovery:
            tools = flash_tools.resolve(board)
            flash_tools.ensure_windows_driver(recovery)
            if rock:
                capacity = flash.rock_storage(tools, recovery, work)
                target_name = f"ROCK 5C eMMC over USB {recovery.location}"
            else:
                before = flash_host.list_disks()
                flash.native(tools.executable, ["-d", tools.payload], flash.still_connected(recovery), work, capture=False)
                disk = flash_host.wait_pi_disk(before, location=recovery.location)
        if disk:
            if disk.sector != 512:
                raise Fail("Couchmix repair requires 512-byte logical sectors")
            target_name = flash.disk_label(disk)
        say(f"Repair both {board} system slots on {target_name} to {tag}. Games, saves and settings on DATA will be preserved.")
        if not args.yes and (not sys.stdin.isatty() or input("Repair this device? [y/N] ").strip().lower() not in ("y", "yes")):
            raise Fail("Cancelled before writing")
        if rock:
            repair_rock(tools, recovery, work, capacity, tag[1:], images)
        else:
            flash_host.repair_disk(disk, board, tag[1:], images)
    say("Repair complete. Disconnect the USB cable or safely remove the card and power on the console.")
    return 0
