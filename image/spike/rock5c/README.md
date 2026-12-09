# ROCK 5C boot selector evidence

The vendor base in `image/boards/rock5c.conf` was verified against its pinned SHA-256. Sector 16384 contains a FIT with an uncompressed, 1,173,728-byte U-Boot payload. Its SHA-256 is `597c8ce2abf8b050865f040700262e4514ca78150940b7c0c05a2b865d024cbe`. The payload identifies itself as `2017.09_armbian-2017.09-S39cd-P3514-Hb7f1-Vdd82-Bd800-R448a`.

Its embedded command table and help include `fatwrite`, `fatload`, `part list`, `part uuid`, and `mmc write`. The default environment scans bootable partitions for `boot.scr` and checks both `/` and `/boot/`. The spike sets the legacy BIOS bootable attribute on p1, loads its selector, and resolves each root's GPT unique partition ID on that same boot device. The stock Armbian script in the selected root reads its own `/boot/armbianEnv.txt` and loads its own kernel, DTB, overlays, and initramfs.

The shared FAT stores fixed four-byte records. Before loading a trial root, U-Boot replaces the pending record with the clear value and reads it back. A truncated, oversized or unrecognized pending record boots the committed slot. On confirmation, Linux durably writes the previous default to a backup file, then replaces the default. U-Boot reads the backup if the default is unreadable. Power-cut behavior of these FAT operations on the board and its actual storage remains a hardware test.

The pinned kernel has `CONFIG_DW_WATCHDOG=y` and the pinned `rk3588s-rock-5c.dtb` disables `/watchdog@feaf0000`. The spike's overlay changes the node's status to `okay`. This was verified by applying the compiled overlay to the vendor DTB with `fdtoverlay`. On hardware, record `wdctl /dev/watchdog0`, prove WDT0 resets the board when servicing stops, and separately exercise an early-kernel hard hang before Linux opens the device. The inspected U-Boot has no demonstrated command to arm WDT0 before kernel handoff. See the [hardware watchdog test](../README.md#verify-the-hardware-watchdog). A reset triggered by a Linux watchdog only establishes coverage from the time that watchdog was armed.

## Reproduce the selector test

On Debian with `qemu-system-x86`, `u-boot-qemu`, `u-boot-tools`, `fdisk`, `dosfstools`, `mtools`, `e2fsprogs` and `coreutils`, run the following from the repository root.

```sh
image/spike/rock5c/test-selector.sh
```

The test boots the compiled spike selector with Debian's x86 U-Boot on a file-backed GPT disk. Its two synthetic ext4 root scripts report which slot U-Boot loaded and then return, simulating a boot failure. Ten boots exercise the default slot, trials and fallback in both directions, a read-only disk, a malformed trial record and recovery from a torn default. The physical acceptance procedure for Armbian's vendor U-Boot is in the [spike runbook](../README.md).
