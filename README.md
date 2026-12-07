# Couchmix Launcher

Couchmix turns an x86_64 UEFI PC into a controller-driven TV console. The wo-we H7 image includes the four-player Star Haul game, a Steam Big Picture launcher, and runtimes for LÖVE, Godot 4 and HTML games. Steam downloads its client the first time you open it online.

## Start on the TV

1. Build the Debian Trixie USB image with `image/build.sh`. Verify its SHA-256 before writing it to a USB stick.
2. Boot the H7 from the stick. From Windows, choose **Settings → System → Recovery → Advanced startup → Restart now → Use a device** and select the UEFI USB device.
3. Try Couchmix from USB, or choose an internal drive and confirm **Erase and install**. Installation erases the selected drive. When prompted, unplug the USB stick and restart.
4. Pair a controller, set up the network and choose a profile. Open Steam to sign in or play Star Haul offline. Press Home to return to Couchmix.

The console advertises `couchmix-h7.local`. Developer mode in Settings lets a paired computer run a game on the TV. See [Making games](docs/DEVELOPING.md), the [CLI](dev/README.md), and the [image builder](image/README.md).

## Development

The [launcher](launcher/) owns the RoomGlass UI. The [console](console/) contains the library, supervisor, input and Bluetooth services. The [system service](system/) manages networking, display, sound, power and installation.

Run `./test` from the repository root. `./test --list` lists individual suites. The image and QEMU checks use disposable disks.

## License

MIT. See [LICENSE](LICENSE).
