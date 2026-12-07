# Building the H7 image

Run `image/build.sh` from a Debian amd64 development machine. The builder uses mmdebstrap with amd64 and i386 Debian packages, then creates a GPT with a 512 MiB FAT32 ESP and ext4 root. It needs mmdebstrap, uidmap, util-linux, dosfstools, mtools, e2fsprogs, fdisk, rsync, curl, gcc, libc6-dev, unzip, xz-utils, Python 3 and the Debian archive keyring. The native unprivileged path needs a subordinate UID/GID range. Use `CONTAINER_ENGINE=podman image/build.sh` for the rootless container builder. Package and Godot downloads need network access.

Output, checksum and image information go to `image/out/`. Use `--out DIR` and `--cache DIR` to move those locations. A completed package rootfs is cached. Remove that cache when refreshing Debian package versions. Verify the sha256 file with `sha256sum -c` in the output directory. Run `image/check-rootfs.sh /path/to/image.img.xz` to inspect both EFI loader paths and the filesystem without mounting either partition.

Flash the image to an identified USB stick, for example with GNOME Disks’ Restore Disk Image. Boot the H7 using its firmware’s USB boot entry or Windows Settings → System → Recovery → Advanced startup → Use a device. On the TV, select the destination and confirm the wipe, or try the console on USB. Installation restores the factory configuration and preserves explicit USB preparation files. Remove the USB before restarting the installed disk.

Run `image/test-install.sh /path/to/image.img.xz` on a KVM host with qemu-system-x86, qemu-utils and OVMF to boot the signed USB copy, install it, remove the USB and check the new NVMe machine identity, services and controller permissions.

The signed Debian shim, GRUB and kernel support Secure Boot with the Microsoft third-party UEFI CA enabled in firmware. Use `ssh couchmix@couchmix-h7.local couchmix-hw-check` after pairing a development computer to inspect graphics, inputs, Bluetooth, Wi-Fi, audio and Steam on the physical H7.
