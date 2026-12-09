# Couchmix mini PCs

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

## Hardware verification

On each physical PC, record the firmware version, Secure Boot status, connector, active renderer and screen mode. Run a native game, check sound on HDMI and DisplayPort, pair a Bluetooth pad while using Wi-Fi, and test the power button. Verify a failed slot trial, a successful update, manual rollback and live USB repair with a known save on DATA. Virtual-machine coverage exercises the installation and boot sequence. Display scanout, wireless coexistence and watchdog recovery require the physical device.
