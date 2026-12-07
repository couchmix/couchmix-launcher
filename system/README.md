# Couchmix system service

The system service runs in the console user's session and exposes newline-delimited JSON over a Unix socket. The launcher uses it for display modes, volume, controller setup, networking, device information, developer pairing and power. NetworkManager, PipeWire, BlueZ and labwc provide the corresponding OS services.

On a live USB, `install_status` lists eligible internal drives. The launcher names the drive and asks for confirmation before requesting `install_start`. A root-owned helper checks disk identity, mount state and the live boot device before partitioning. Installation progress is included in system state broadcasts.

Development mode pairs a laptop's SSH key with the console after approval on the TV. The EFI partition supports Wi-Fi and developer preseeding with `couchmix prepare-usb`. Settings shows the console name and address; the H7 defaults to `couchmix-h7.local`.

Run `./test system` from the repository root. For an on-device report, run `couchmix-hw-check` on the console.
