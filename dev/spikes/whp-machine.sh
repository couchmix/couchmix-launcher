#!/bin/sh
# Run inside the pinned dockurr image from a new, writable guest working directory.
set -eu
cp /usr/share/OVMF/OVMF_VARS_4M.ms.fd vars.fd
mkdir tpm
swtpm socket -t -d --tpm2 --tpmstate "dir=$PWD/tpm" --ctrl type=unixio,path=/tmp/guest-tpm.sock
exec qemu-system-x86_64 \
    -machine q35,smm=on,accel=kvm -smp 4,sockets=1,cores=4,threads=1 -m 8192 \
    -cpu host,kvm=off,hypervisor=off,migratable=no,+invtsc,+svm \
    -monitor none -drive if=pflash,format=raw,unit=0,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.ms.fd \
    -drive if=pflash,format=raw,unit=1,file=vars.fd \
    -chardev socket,id=chrtpm,path=/tmp/guest-tpm.sock -tpmdev emulator,id=tpm0,chardev=chrtpm \
    -device tpm-tis,tpmdev=tpm0 "$@"
