#!/usr/bin/env python3
"""Build the parameterized RAM repartition Android boot image for AYN Odin 2 Portal.

The resulting boot image is meant to be booted transiently via `fastboot boot`
with kernel cmdline parameters injected by `couchmix flash`:
  couchmix.android_gib=24   (0 to remove Android userdata, or 8..96)
  couchmix.root_a_uuid=...  (deterministic GPT PARTUUID for ROOT_A)
  couchmix.root_b_uuid=...  (deterministic GPT PARTUUID for ROOT_B)

On boot, /init safely deletes only userdata/COUCHMIX/ROOT_A/ROOT_B/DATA on UFS
LUN 0 (/dev/sda), expands the GPT table to 128 entries, recreates the Couchmix
A/B layout (preserving Android partitions p1..p16), writes `bootonce-bootloader`
to `misc`, and reboots straight back into OpenABL Fastboot.
"""
import argparse
import gzip
import hashlib
import io
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

PAGE_SIZE = 4096
BASE_ADDR = 0x00000000
KERNEL_OFFSET = 0x00008000
RAMDISK_OFFSET = 0x01000000
SECOND_OFFSET = 0x00F00000
TAGS_OFFSET = 0x00000100
DEFAULT_CMDLINE = "clk_ignore_unused pd_ignore_unused console=tty0 rdinit=/init"

INIT_SCRIPT = r"""#!/bin/busybox sh
set -eu
/bin/busybox --install -s /bin
export PATH=/bin:/sbin:/usr/bin:/usr/sbin

mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev || true

fail() {
    echo "COUCHMIX-BOOTSTRAP ERROR: $*" >&2
    sync
    # Always try to bounce back to Fastboot even on failure so USB stays reachable.
    if [ -n "${MISC_DEV:-}" ] && [ -b "$MISC_DEV" ]; then
        printf 'bootonce-bootloader\0\0\0\0\0\0\0\0\0\0\0\0\0' | dd of="$MISC_DEV" bs=32 count=1 conv=notrunc 2>/dev/null || true
        sync
    fi
    sleep 2
    reboot -f
}

ANDROID_GIB=24
ROOT_A_UUID="0f5c4100-4f44-494e-3250-524f4f544100"
ROOT_B_UUID="0f5c4100-4f44-494e-3250-524f4f544200"

for tok in $(cat /proc/cmdline); do
    case "$tok" in
        couchmix.android_gib=*) ANDROID_GIB="${tok#*=}" ;;
        couchmix.root_a_uuid=*) ROOT_A_UUID="${tok#*=}" ;;
        couchmix.root_b_uuid=*) ROOT_B_UUID="${tok#*=}" ;;
    esac
done

case "$ANDROID_GIB" in
    ''|*[!0-9]*) fail "invalid couchmix.android_gib=$ANDROID_GIB" ;;
esac
if [ "$ANDROID_GIB" -ne 0 ] && { [ "$ANDROID_GIB" -lt 8 ] || [ "$ANDROID_GIB" -gt 96 ]; }; then
    fail "couchmix.android_gib=$ANDROID_GIB out of range (0 or 8..96)"
fi

i=0
while [ ! -b /dev/sda ] && [ "$i" -lt 150 ]; do
    sleep 0.1
    i=$((i + 1))
done
[ -b /dev/sda ] || fail "/dev/sda did not appear"

find_part_by_name() {
    target="$1"
    for p in /sys/block/sda/sda*; do
        [ -f "$p/uevent" ] || continue
        pname=$(sed -n 's/^PARTNAME=//p' "$p/uevent")
        if [ "$pname" = "$target" ]; then
            cat "$p/partition"
            return 0
        fi
    done
    return 1
}

MISC_NUM=$(find_part_by_name misc || true)
[ -n "$MISC_NUM" ] || fail "misc partition not found on /dev/sda"
MISC_DEV="/dev/sda${MISC_NUM}"

# Verify UFS LUN 0 geometry and Odin 2 Portal stock p1..p16 layout fingerprint
# before modifying any GPT entries (protects non-Portal devices sharing OpenABL).
LOGICAL_BS=$(cat /sys/block/sda/queue/logical_block_size 2>/dev/null || echo 0)
[ "$LOGICAL_BS" = "4096" ] || fail "expected 4096-byte UFS logical sectors on /dev/sda (got $LOGICAL_BS)"
SDA_SECTORS=$(cat /sys/block/sda/size 2>/dev/null || echo 0)
[ "$SDA_SECTORS" -ge 134217728 ] || fail "/dev/sda smaller than 64 GiB ($SDA_SECTORS sectors)"
for spec in 1:nvdata1 5:persist 12:misc 13:metadata 14:super 15:vbmeta_system_a 16:vbmeta_system_b; do
    exp_num="${spec%%:*}"
    exp_name="${spec#*:}"
    got_num=$(find_part_by_name "$exp_name" || true)
    [ "$got_num" = "$exp_num" ] || fail "partition layout mismatch: expected $exp_name at /dev/sda$exp_num (found '${got_num:-none}')"
done

echo "COUCHMIX-BOOTSTRAP: repartitioning /dev/sda (android_gib=${ANDROID_GIB})"

# Expand GPT entry table to 128 slots and relocate backup header to end of LUN 0.
sgdisk -S 128 /dev/sda || fail "sgdisk -S 128 failed"
sgdisk -e /dev/sda || fail "sgdisk -e failed"

# Delete ONLY Couchmix partitions and userdata; p1..p16 are never touched.
for name in DATA ROOT_B ROOT_A COUCHMIX userdata; do
    num=$(find_part_by_name "$name" || true)
    if [ -n "$num" ]; then
        if [ "$num" -le 16 ]; then
            fail "refusing to delete protected partition $num ($name)"
        fi
        sgdisk -d "$num" /dev/sda || fail "sgdisk -d $num ($name) failed"
    fi
done

NEXT=17
if [ "$ANDROID_GIB" -gt 0 ]; then
    sgdisk -n "${NEXT}:0:+${ANDROID_GIB}G" -t "${NEXT}:8300" -c "${NEXT}:userdata" /dev/sda \
        || fail "failed to create userdata"
    USERDATA_NUM="$NEXT"
    NEXT=$((NEXT + 1))
else
    USERDATA_NUM=""
fi

ESP_NUM="$NEXT"; NEXT=$((NEXT + 1))
ROOT_A_NUM="$NEXT"; NEXT=$((NEXT + 1))
ROOT_B_NUM="$NEXT"; NEXT=$((NEXT + 1))
DATA_NUM="$NEXT"

sgdisk \
    -n "${ESP_NUM}:0:+128M"  -t "${ESP_NUM}:EF00"    -c "${ESP_NUM}:COUCHMIX" \
    -n "${ROOT_A_NUM}:0:+4G" -t "${ROOT_A_NUM}:8300" -c "${ROOT_A_NUM}:ROOT_A" -u "${ROOT_A_NUM}:${ROOT_A_UUID}" \
    -n "${ROOT_B_NUM}:0:+4G" -t "${ROOT_B_NUM}:8300" -c "${ROOT_B_NUM}:ROOT_B" -u "${ROOT_B_NUM}:${ROOT_B_UUID}" \
    -n "${DATA_NUM}:0:0"     -t "${DATA_NUM}:8300"   -c "${DATA_NUM}:DATA" \
    /dev/sda || fail "failed to create Couchmix A/B partitions"

sgdisk -v /dev/sda || fail "GPT verification failed"
partprobe /dev/sda 2>/dev/null || blockdev --rereadpt /dev/sda 2>/dev/null || true
sleep 1

# Clear superblock on recreated userdata so Android performs a clean factory reset.
if [ -n "$USERDATA_NUM" ] && [ -b "/dev/sda${USERDATA_NUM}" ]; then
    dd if=/dev/zero of="/dev/sda${USERDATA_NUM}" bs=1M count=1 conv=fsync 2>/dev/null || true
fi

# Always write BCB bootonce-bootloader so OpenABL re-enters Fastboot automatically.
printf 'bootonce-bootloader\0\0\0\0\0\0\0\0\0\0\0\0\0' | dd of="$MISC_DEV" bs=32 count=1 conv=notrunc 2>/dev/null \
    || fail "failed to write bootonce-bootloader to $MISC_DEV"
sync
echo "COUCHMIX-BOOTSTRAP: done, rebooting into Fastboot"
reboot -f
"""


def _pad(data, align=PAGE_SIZE):
    rem = len(data) % align
    return data if rem == 0 else data + b"\x00" * (align - rem)


def _pack_android_bootimg(kernel_dtb, ramdisk_gz, cmdline=DEFAULT_CMDLINE):
    cmdline_bytes = cmdline.encode("ascii")
    if len(cmdline_bytes) >= 512:
        raise ValueError("cmdline exceeds 511 bytes")
    sha = hashlib.sha1()
    for blob in (kernel_dtb, ramdisk_gz, b""):
        sha.update(blob)
        sha.update(struct.pack("<I", len(blob)))
    digest = sha.digest().ljust(32, b"\x00")
    header = struct.pack(
        "<8s10I16s512s32s1024s",
        b"ANDROID!",
        len(kernel_dtb), BASE_ADDR + KERNEL_OFFSET,
        len(ramdisk_gz), BASE_ADDR + RAMDISK_OFFSET,
        0, BASE_ADDR + SECOND_OFFSET,
        BASE_ADDR + TAGS_OFFSET,
        PAGE_SIZE,
        0,  # header_version = 0 (appended DTB)
        0,  # os_version
        b"couchmix-boot".ljust(16, b"\x00"),
        cmdline_bytes.ljust(512, b"\x00"),
        digest,
        b"\x00" * 1024,
    )
    return _pad(header) + _pad(kernel_dtb) + _pad(ramdisk_gz)


def _readelf():
    return shutil.which("aarch64-linux-gnu-readelf") or shutil.which("readelf") or "readelf"


def _copy_elf_with_libs(binary, rootfs, sysroot):
    dest = rootfs / "sbin" / Path(binary).name
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(binary, dest)
    dest.chmod(0o755)
    readelf = _readelf()
    out = subprocess.check_output([readelf, "-d", str(binary)], text=True)
    needed = []
    for line in out.splitlines():
        if "(NEEDED)" in line and "[" in line:
            needed.append(line.split("[", 1)[1].split("]", 1)[0])
    seen = set()
    queue = list(needed)
    lib_dirs = [sysroot / "lib/aarch64-linux-gnu", sysroot / "usr/lib/aarch64-linux-gnu", sysroot / "lib", sysroot / "usr/lib"]
    while queue:
        lib = queue.pop(0)
        if lib in seen:
            continue
        seen.add(lib)
        found = next((d / lib for d in lib_dirs if (d / lib).exists()), None)
        if not found:
            raise FileNotFoundError(f"could not locate shared library {lib} under {sysroot}")
        real = found.resolve()
        target = rootfs / "lib/aarch64-linux-gnu" / lib
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(real, target)
        sub = subprocess.check_output([readelf, "-d", str(real)], text=True)
        for line in sub.splitlines():
            if "(NEEDED)" in line and "[" in line:
                dep = line.split("[", 1)[1].split("]", 1)[0]
                if dep not in seen:
                    queue.append(dep)
    ld = next((p for p in (sysroot / "lib/ld-linux-aarch64.so.1",
                           sysroot / "lib/aarch64-linux-gnu/ld-linux-aarch64.so.1",
                           sysroot / "usr/lib/ld-linux-aarch64.so.1",
                           sysroot / "usr/lib/aarch64-linux-gnu/ld-linux-aarch64.so.1") if p.exists()), None)
    if needed and not ld:
        raise FileNotFoundError(f"could not locate ld-linux-aarch64.so.1 under {sysroot}")
    if ld:
        ld_dst = rootfs / "lib/ld-linux-aarch64.so.1"
        ld_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ld.resolve(), ld_dst)
        ld_dst.chmod(0o755)


def _pad4(data):
    rem = len(data) % 4
    return data if rem == 0 else data + b"\x00" * (4 - rem)


def _pack_newc_cpio(rootfs):
    """Build a deterministic SVR4 newc cpio archive without relying on host `cpio`."""
    out = bytearray()
    ino = 1

    def emit(name, mode, data=b"", nlink=1):
        nonlocal ino
        nb = name.encode("utf-8") + b"\x00"
        hdr = (
            f"070701{ino:08X}{mode:08X}{0:08X}{0:08X}{nlink:08X}{0:08X}"
            f"{len(data):08X}{0:08X}{0:08X}{0:08X}{0:08X}{len(nb):08X}{0:08X}"
        ).encode("ascii")
        out.extend(_pad4(hdr + nb))
        if data:
            out.extend(_pad4(data))
        ino += 1

    for path in sorted(rootfs.rglob("*"), key=lambda p: p.relative_to(rootfs).as_posix()):
        rel = path.relative_to(rootfs).as_posix()
        st = path.lstat()
        if path.is_symlink():
            target = os.readlink(path).encode("utf-8")
            emit(rel, 0o120777, target, nlink=1)
        elif path.is_dir():
            emit(rel, 0o040755, b"", nlink=2)
        else:
            emit(rel, 0o100000 | (st.st_mode & 0o777), path.read_bytes(), nlink=1)

    emit("TRAILER!!!", 0, b"", nlink=1)
    return bytes(out)


def build(kernel, dtb, busybox, sgdisk, sysroot, output):
    with tempfile.TemporaryDirectory(prefix="odin2portal-bootstrap-") as tmp:
        rootfs = Path(tmp) / "initrd"
        for d in ("bin", "sbin", "proc", "sys", "dev", "lib", "lib/aarch64-linux-gnu"):
            (rootfs / d).mkdir(parents=True, exist_ok=True)
        bb_dst = rootfs / "bin/busybox"
        shutil.copy2(busybox, bb_dst)
        bb_dst.chmod(0o755)
        if sysroot:
            _copy_elf_with_libs(sgdisk, rootfs, Path(sysroot))
        else:
            sg_dst = rootfs / "sbin/sgdisk"
            shutil.copy2(sgdisk, sg_dst)
            sg_dst.chmod(0o755)
        init_path = rootfs / "init"
        init_path.write_text(INIT_SCRIPT, encoding="utf-8")
        init_path.chmod(0o755)

        ramdisk_gz = gzip.compress(_pack_newc_cpio(rootfs), compresslevel=9, mtime=0)

    kernel_raw = Path(kernel).read_bytes()
    kernel_gz = kernel_raw if kernel_raw[:2] == b"\x1f\x8b" else gzip.compress(kernel_raw, compresslevel=9, mtime=0)
    kernel_dtb = kernel_gz + Path(dtb).read_bytes()
    bootimg = _pack_android_bootimg(kernel_dtb, ramdisk_gz)
    Path(output).write_bytes(bootimg)
    print(f"Wrote {output} ({len(bootimg):,} bytes, sha256={hashlib.sha256(bootimg).hexdigest()})")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kernel", required=True, help="ARM64 Image or Image.gz")
    p.add_argument("--dtb", required=True, help="qcs8550-ayn-odin2portal.dtb")
    p.add_argument("--busybox", required=True, help="static arm64 busybox binary")
    p.add_argument("--sgdisk", required=True, help="arm64 sgdisk binary")
    p.add_argument("--sysroot", help="arm64 sysroot containing shared libraries for sgdisk (omit if static)")
    p.add_argument("-o", "--output", required=True, help="output Android boot.img path")
    args = p.parse_args()
    build(args.kernel, args.dtb, args.busybox, args.sgdisk, args.sysroot, args.output)


if __name__ == "__main__":
    main()
