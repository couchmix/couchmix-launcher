# Couchmix Launcher

Couchmix turns an x86_64 UEFI PC into a controller-driven TV console. The Debian image targets AMD and Intel graphics, with the wo-we H7 as its reference PC. Check the [hardware matrix](docs/HARDWARE.md) for driver requirements and validation results. The image includes four-player Star Haul and runtimes for LÖVE, Godot 4 and HTML games. Linked Steam games appear alongside local games in the Couchmix library.

## Start on the TV

1. Build the Debian Trixie USB image with `image/build.sh`. Verify its SHA-256 before writing it to a USB stick.
2. Boot the PC from the stick in 64-bit UEFI mode. From Windows, choose **Settings → System → Recovery → Advanced startup → Restart now → Use a device** and select the UEFI USB device.
3. Try Couchmix from USB, or choose an internal drive and confirm **Erase and install**. Installation erases the selected drive. When prompted, unplug the USB stick and restart.
4. Pair a controller and set up the network. To link Steam, accept the download notice and sign in through Valve's screen. You can also skip Steam, choose a profile and play Star Haul offline. Steam linking is available later in Settings.
5. Select a game in Couchmix to install or play it. Valve handles confirmations. Press Home to return to Couchmix.

Library shows installed Steam games and games granted by the linked account’s active licenses, including titles you’ve never installed or played. You can keep your Steam profile and Game details private. Couchmix reads the account’s license cache on the console and matches its packages to games in Steam’s local product data. Older clients can supply the licenses in the account’s `localconfig.vdf`.

Home, Library and Search hide games known to require a mouse and keyboard by default. To include them, turn on **Settings → Steam → Show games that require a mouse and keyboard**. Games with partial or unknown controller support stay visible. **Library → Installed** always includes installed games.

Open a game in Couchmix to resume a paused download or update. To stop a transfer and remove its local files, choose **Uninstall** and confirm. When you sign out or switch Steam accounts, Couchmix clears the previous account’s uninstalled games and Steam play history from view.

For built-in and development games, Game info lets you block internet access or clear content the game downloaded. All profiles share those downloads. Each profile keeps its own saves.

After adding a game on your phone, let the signed-in Steam client update its local cache. Couchmix picks up the change automatically. If Steam has shut down while the console was idle, choose **Settings → Steam → Refresh library** to wake it in the background. If Steam has yet to supply a license list, Settings identifies the partial library. Previously played games can still appear in Most Played with playtime and a phone link to the store.

The console advertises `couchmix-h7.local`. Developer mode in Settings lets a paired computer run a game on the TV. See [Making games](docs/DEVELOPING.md), the [CLI](dev/README.md), and the [image builder](image/README.md).

## Development

The [launcher](launcher/) owns the RoomGlass UI. The [console](console/) contains the library, supervisor, input and Bluetooth services. The [system service](system/) manages networking, display, sound, power and installation.

Run `./test` from the repository root. `./test --list` lists individual suites. The image and QEMU checks use disposable disks.

## License

MIT. See [LICENSE](LICENSE).
