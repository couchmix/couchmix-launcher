#!/bin/sh
# Halo x64 M0 preflight: boot Debian with the Windows QEMU/UEFI/TPM configuration,
# then run a second guest through the first guest's /dev/kvm.
set -eu
umask 077
cache=${COUCHMIX_WHP_CACHE:-"$HOME/.cache/couchmix-whp-preflight"}
mkdir -p "$cache"
work=$(mktemp -d "$cache/boot.XXXXXX")
image=docker.io/dockurr/windows@sha256:59f8bed19cfd49cf1701debe34f9df6311e61a4e2ae68aa9f41206e2184e31cc
release=20261130-2678
base="$cache/base.qcow2"
digest=f5bb8e84eb2b99de53f38b2cfaad68364bdcebace3007235c367678f03b628d18b09fc20ee214c25c85a6f3e6eb4cdb68fce9978337e8939ca1f35d76ecf8407
if [ ! -f "$base" ]; then
    url="https://cloud.debian.org/images/cloud/trixie/$release/debian-13-genericcloud-amd64-$release.qcow2"
    curl -fLsS "$url" -o "$work/download"
    echo "$digest  $work/download" | sha512sum -c
    mv "$work/download" "$base"
fi
echo "$digest  $base" | sha512sum -c
echo "Serial log: $work/boot.log"
cat > "$work/user-data" <<'PY'
#!/usr/bin/python3
import ctypes
import fcntl
import mmap
import os
import struct
import subprocess
import sys
import traceback

with open("/dev/ttyS0", "w", buffering=1) as serial:
    try:
        print("Guest:", *os.uname()[2:5], file=serial)
        fields = {line.partition(":")[0].strip(): line.partition(":")[2].split()
                  for line in open("/proc/cpuinfo") if ":" in line}
        svm = "svm" in fields["flags"]
        npt = "npt" in fields.get("svm flags", []) or "npt" in fields["flags"]
        print(f"SVM={svm} NPT={npt}", file=serial)
        assert svm and npt
        subprocess.run(["modprobe", "kvm_amd"], check=True)
        kvm = os.open("/dev/kvm", os.O_RDWR)
        assert fcntl.ioctl(kvm, 0xae00) == 12  # KVM_GET_API_VERSION
        vm = fcntl.ioctl(kvm, 0xae01)          # KVM_CREATE_VM
        ram = mmap.mmap(-1, 4096)
        # First instructions at the x86 reset vector: MOV AL,42; OUT 0xe9,AL; HLT.
        ram[4080:4085] = bytes.fromhex("b0 2a e6 e9 f4")
        address = ctypes.addressof(ctypes.c_char.from_buffer(ram))
        region = struct.pack("=IIQQQ", 0, 0, 0xfffff000, len(ram), address)
        fcntl.ioctl(vm, 0x4020ae46, region)     # KVM_SET_USER_MEMORY_REGION
        cpu = fcntl.ioctl(vm, 0xae41, 0)        # KVM_CREATE_VCPU
        state = mmap.mmap(cpu, fcntl.ioctl(kvm, 0xae04))
        fcntl.ioctl(cpu, 0xae80)                # KVM_RUN
        reason, = struct.unpack_from("=I", state, 8)
        assert reason == 2, f"expected KVM_EXIT_IO, got {reason}"
        direction, size, port, count, offset = struct.unpack_from("=BBHIQ", state, 32)
        assert (direction, size, port, count, state[offset]) == (1, 1, 0xe9, 1, 42)
        print("WHP-PREFLIGHT-L2-PASS KVM_EXIT_IO port=0xe9 byte=42", file=serial)
    except Exception:
        traceback.print_exc(file=serial)
        print("WHP-PREFLIGHT-L2-FAIL", file=serial)
subprocess.run(["systemctl", "poweroff", "--no-block"], check=True)
PY
echo 'instance-id: halo-whp-preflight' > "$work/meta-data"

# Halo's rootless mapping cannot represent gid 65534 during image extraction.
# Use a private VFS store and keep the normal Podman store and its settings intact.
podman --root "$cache/storage" --runroot "$cache/run" --storage-driver vfs \
    --storage-opt vfs.ignore_chown_errors=true run --rm --network none --device /dev/kvm \
    -v "$base:/mnt/base.qcow2:ro" -v "$work:/probe:rw" --entrypoint /bin/bash "$image" -c '
set -eu
cd /probe
genisoimage -quiet -volid cidata -joliet -rock -output seed.iso user-data meta-data
qemu-img create -q -f qcow2 -F qcow2 -b /mnt/base.qcow2 disk.qcow2
cp /usr/share/OVMF/OVMF_VARS_4M.ms.fd vars.fd
mkdir tpm
swtpm socket -t -d --tpm2 --tpmstate dir=/probe/tpm --ctrl type=unixio,path=/tmp/guest-tpm.sock
timeout 180 qemu-system-x86_64 \
    -machine q35,smm=on,accel=kvm -smp 2 -m 4096 \
    -cpu host,kvm=on,l3-cache=on,+hypervisor,migratable=no,+invtsc,arch_capabilities=off,hv_passthrough,-hv-evmcs,+svm \
    -display none -monitor none -serial stdio -no-reboot -nic user,model=virtio-net-pci,restrict=on \
    -drive if=pflash,format=raw,unit=0,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.ms.fd \
    -drive if=pflash,format=raw,unit=1,file=vars.fd \
    -chardev socket,id=chrtpm,path=/tmp/guest-tpm.sock -tpmdev emulator,id=tpm0,chardev=chrtpm \
    -device tpm-tis,tpmdev=tpm0 -device virtio-scsi-pci,id=storage \
    -drive if=none,id=osdisk,file=disk.qcow2,format=qcow2 -device scsi-hd,drive=osdisk,bootindex=1 \
    -drive if=none,id=seed,file=seed.iso,format=raw,readonly=on -device scsi-cd,drive=seed \
    > boot.log 2>&1
'
grep -a -E 'secureboot:|^Guest:|^SVM=|^WHP-PREFLIGHT' "$work/boot.log"
grep -aq '^WHP-PREFLIGHT-L2-PASS ' "$work/boot.log"
