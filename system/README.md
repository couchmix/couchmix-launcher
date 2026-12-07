# Couchmix system service

The system service runs in the console user's session and exposes newline-delimited JSON over a Unix socket. The launcher uses it for display modes, volume, controller setup, networking, device information, developer pairing and power. NetworkManager, PipeWire, BlueZ and labwc provide the corresponding OS services.

On a live USB, `install_status` lists eligible internal drives. The launcher names the drive and asks for confirmation before requesting `install_start`. A root-owned helper checks disk identity, mount state and the live boot device before partitioning. Installation progress and the highest-priority hardware warning are included in system state broadcasts. At startup the service reads PCI and DRM sysfs and runs the console’s Vulkan/EGL probe in a short-lived process. The `info` reply carries the full hardware report. Settings → About shows the graphics stack and suggested remedy, and the installer shows the warning before drive selection is confirmed.

Development mode pairs a laptop's SSH key with the console after approval on the TV. The EFI partition supports Wi-Fi and developer preseeding with `couchmix prepare-usb`. Settings shows the console name and address; the x86_64 image defaults to `couchmix-h7.local`.

Run `./test system` from the repository root. For an on-device report, run `couchmix-hw-check` on the console. Use `couchmix-hw-check --json` to capture a fresh report after changing display ports. See the [hardware troubleshooting table](../docs/HARDWARE.md#troubleshooting).

To update an existing development console for these diagnostics, run `console/pi/deploy.sh user@host` with developer system access. It installs the CLI wrapper and updates the system service and runner together. `system/deploy.sh` updates the user service alone.
