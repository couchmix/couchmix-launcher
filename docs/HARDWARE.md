# Couchmix hardware

The x86_64 image targets a 64-bit UEFI PC attached to a TV. The wo-we H7 (Ryzen 3 3200G, Vega 8) and MINISFORUM UM780L Slim (Ryzen 7 7840HS, Radeon 780M) share the Debian amd64 image and play native Linux AMD64 game releases.

## First boot

Write the live installer to a USB drive with `couchmix flash --board x86_64`. Boot the drive using the PC’s UEFI menu. Secure Boot requires the Microsoft third-party UEFI CA to be enabled. Debian supplies the signed shim, GRUB and kernel.

**Try from USB** opens the console so you can check the TV, audio, network and controller. **Install Couchmix to this PC** erases the selected internal NVMe or SATA drive. The installed system keeps games, settings and saves on a dedicated DATA partition shared by both OS slots.

For offline recovery, boot the installer again and select **Repair Couchmix** for the existing installation. Repair restores the system to slot A and preserves DATA. Remove the USB at the restart prompt.

## Graphics and sound

| Hardware | Driver and expected use |
| --- | --- |
| AMD Vega and RDNA integrated graphics | amdgpu with Mesa radeonsi and RADV. The H7 and UM780L Slim target 1080p at 60 Hz. |
| Intel Gen11, Gen12 and Xe | i915 or xe with Mesa iris and ANV. Supported APIs and frame rates vary by GPU and game. |
| Older Intel integrated graphics | Check the renderer and run a representative native game from USB before installing. |
| Hybrid systems with NVIDIA | Use an output wired to the AMD or Intel GPU. The hardware check flags NVIDIA graphics. |

Use **Settings → About** to read the device model and active renderer. A paired computer can retrieve boot diagnostics with `ssh couchmix@couchmix.local couchmix-hw-check --json`. The report includes connected outputs, kernel drivers, missing firmware messages, PipeWire sinks and the controller service. For a silent TV, select its HDMI or DisplayPort input and check the sink list with `wpctl status` on the console.

On AMD PCs, the game supervisor reads the kernel’s per-client GPU memory counters once a second. It adds private resident VRAM and GTT to the game’s cgroup memory use when enforcing the game’s memory limit. The OOM event records how much GPU memory contributed.

## Hardware verification

On each physical PC, record the firmware version, Secure Boot status, connector, active renderer and screen mode. Run a native game, check sound on HDMI and DisplayPort, pair a Bluetooth pad while using Wi-Fi, and test the power button. Verify a failed slot trial, a successful update, manual rollback and live USB repair with a known save on DATA. Virtual-machine coverage exercises the installation and boot sequence. Display scanout, wireless coexistence and watchdog recovery require the physical device.

## ARM migration and physical qualification

Claim the shared Pi before collecting a baseline. Save the image checksum, EEPROM version, screen mode, game revision, controller and power supply. Use the same TV, game, settings and workload for both images. Record the output of `couchmix-hw-check --json`, the soak's frame and drop counts and its frame-time report. Run `system/pi/check_display.py` against the active display. [Claim protocol](../CLAUDE.md) · [Soak runner](../console/bench/soak.py)

The previous Pi OS and ROCK image builders are available together at commit `24b37cc6`. To build a comparison image, use a separate checkout so the old scripts and their pinned vendor image definitions stay together.

```sh
git worktree add --detach ../couchmix-legacy 24b37cc6
(cd ../couchmix-legacy && COUCHMIX_AB_UPDATES=1 image/build.sh --board pi5)
```

On spare media, flash the new factory image with `--system`. Check V3D on the Pi and Panthor on the ROCK. Repeat the soak and scanout measurements, check HDMI audio during gameplay and pair controllers while Wi-Fi is busy. Test a failed trial, a healthy trial, confirmation, rollback and repair while retaining a known save. Capture serial or firmware boot evidence for Pi EEPROM tryboot and the RK U-Boot selector. Exercise all three deploy scripts, reboot, and disable the override to verify return to the factory application. [Physical slot and recovery procedure](../image/spike/README.md#bootloader-fault-tests)

On Pi 5, capture `/proc/cmdline` and `/run/initramfs/fsck.log` for each booted slot. Confirm the kernel command line includes `ro` and the log identifies the active ext4 root. Run `bluetoothctl list` and use the onboard controller's HCI name in `udevadm info --attribute-walk /sys/class/bluetooth/hci0` and `journalctl -b -u bthelper@hci0`. Capture the `hci_uart_bcm` parent driver, completed helper and successful controller pairing.

Boot the Pi 5 with only one disk carrying the active `ROOT_A` or `ROOT_B` partition label. The EEPROM reports a partition number and the kernel finds the root by label. With duplicate labels, the initramfs can select and check either root. After the initramfs hands off, Couchmix refuses to check or mount companion partitions, grow DATA, or change the boot selector while the boot medium is ambiguous. Remove the second disk and reboot.

RK3588 and installed x86 consoles select the root by GPT partition UUID. Byte-for-byte copies of a disk share those UUIDs, so disconnect the clone before booting to ensure the kernel selects the intended root.

Before switching the shared development consoles, complete the Pi graphics comparison and reflash the Pi and ROCK 5C with system access. Qualify the Orange Pi 5B's integrated eMMC and radio on the physical board when available.
