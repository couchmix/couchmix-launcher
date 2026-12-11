#!/bin/bash
# Exercise the actual boot.cmd under Debian's U-Boot in QEMU, using files only.
set -euo pipefail
export PATH="/usr/sbin:$PATH"
here=$(cd "$(dirname "$0")" && pwd)
bios=${UBOOT_ROM:-/usr/lib/u-boot/qemu-x86/u-boot.rom}
[ -f "$bios" ] || { echo "Missing $bios (Debian u-boot-qemu)" >&2; exit 1; }
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
truncate -s 112M disk.img
sfdisk --quiet disk.img <<'GPT'
label: gpt
size=32MiB, type=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7, name=COUCHMIX, attrs=LegacyBIOSBootable
size=32MiB, type=L, name=ROOT_A
size=32MiB, type=L, name=ROOT_B
GPT
mkdir card
"$here/slot.py" init-card card "$(sfdisk --part-uuid disk.img 2)" "$(sfdisk --part-uuid disk.img 3)"
truncate -s 32M fat.img
mkfs.vfat fat.img >/dev/null
mcopy -i fat.img card/* ::
# The first aligned partition begins at 1 MiB. Inject synthetic filesystems
# into the regular file only. Each root echoes its identity and returns,
# simulating a kernel failing so the selector must reset.
dd if=fat.img of=disk.img bs=1M seek=1 conv=notrunc status=none
start=33
for slot in A B; do
    mkdir -p "root-$slot/boot"
    # The U-Boot interpreter expands extraboardargs at boot.
    # shellcheck disable=SC2016
    printf 'echo SENTINEL %s ${extraboardargs}\n' "$slot" > sentinel.cmd
    mkimage -A arm -T script -C none -d sentinel.cmd "root-$slot/boot/boot.scr" >/dev/null
    truncate -s 32M root.img
    mkfs.ext4 -q -F -d "root-$slot" root.img
    dd if=root.img of=disk.img bs=1M seek="$start" conv=notrunc status=none
    start=$((start + 32))
done

boot() {
    local slot=$1 trial=$2 access=${3:-off}
    # Advance U-Boot's clocks with guest instructions so scheduling pauses
    # on a busy CI runner don't advance the guest timers. Keep a host deadline.
    local rc
    timeout 30 qemu-system-x86_64 -icount shift=3,sleep=off -rtc clock=vm \
        -machine pc -m 512 -nographic -nic none -monitor none \
        -no-reboot -bios "$bios" -drive "file=disk.img,format=raw,if=virtio,readonly=$access" >serial.log 2>&1 || {
        rc=$?
        cat serial.log >&2
        exit "$rc"
    }
    if ! grep -Fq "SENTINEL $slot couchmix.spike_trial=$trial couchmix.spike_slot=$slot" serial.log; then
        cat serial.log >&2
        exit 1
    fi
    echo "Reached ROOT_$slot (trial=$trial)"
}
record() {
    printf '%s' "$2" >record
    mcopy -o -i disk.img@@1M record "::/$1.env"
}

boot A 0
record try CMXB
# An unreadable or unwritable one-shot record must never arm a new slot.
boot A 0 on
boot B 1
boot A 0
record try CMXB
boot B 1
# Confirm B while preserving the previous default, as Linux's slot.py does.
record backup CMXA
record default CMXB
boot B 0
record try CMXA
boot A 1
boot B 0
record try CMXAB
boot B 0
# A torn default with a valid durable backup must select the previous slot.
record default CMX
boot A 0
