# Building the x86_64 mini PC image

Run `image/build.sh` from a Debian amd64 development machine. The builder uses mmdebstrap with amd64 and i386 Debian packages, then creates a GPT with a 512 MiB FAT32 ESP and ext4 root. It needs mmdebstrap, uidmap, util-linux, dosfstools, mtools, e2fsprogs, fdisk, rsync, curl, gcc, libc6-dev, unzip, xz-utils, Python 3 and the Debian archive keyring. The native unprivileged path needs a subordinate UID/GID range. Use `CONTAINER_ENGINE=podman image/build.sh` for the rootless container builder. Package and Godot downloads need network access.

Output, checksum and image information go to `image/out/`. Use `--out DIR` and `--cache DIR` to move those locations. A completed package rootfs is cached. Remove that cache when refreshing Debian package versions. Verify the sha256 file with `sha256sum -c` in the output directory. Run `image/check-rootfs.sh /path/to/image.img.xz` to inspect both EFI loader paths and the filesystem without mounting either partition. The offline audit uses `unmkinitramfs` from `initramfs-tools-core` to verify the early microcode archives.

Flash the image to an identified USB stick, for example with GNOME Disks’ Restore Disk Image. Boot the PC using its firmware’s USB boot entry or Windows Settings → System → Recovery → Advanced startup → Use a device. On the TV, select the destination and confirm the wipe, or try the console on USB. Installation restores the factory configuration and preserves explicit USB preparation files. Remove the USB before restarting the installed disk.

Run `image/test-install.sh /path/to/image.img.xz` on a KVM host with qemu-system-x86, qemu-utils and OVMF to boot the signed USB copy, install it, remove the USB and check the new NVMe machine identity, services and controller permissions. Set `COUCHMIX_CHECK_GAMES=1` to also launch games on the installed system and exercise per-game internet access, shared downloads, and Home and Resume with a virtual controller.

The signed Debian shim, GRUB and kernel support Secure Boot with the Microsoft third-party UEFI CA enabled in firmware. After pairing, run the hardware diagnostic from your laptop to inspect graphics, inputs, Bluetooth, Wi-Fi, audio and Steam. With the default CLI pairing key, use this command on macOS or Linux.

```sh
ssh -i "${XDG_CONFIG_HOME:-$HOME/.config}/couchmix-dev/id_ed25519" couchmix@couchmix-h7.local couchmix-hw-check
```

Add `--json` after `couchmix-hw-check` to capture a structured report. The default hostname on both AMD and Intel images is `couchmix-h7`. Use the address shown in Settings → About if it differs. If SSH already uses your paired key, run `ssh couchmix@couchmix-h7.local couchmix-hw-check`. To test an idle development console from a checkout, run `image/check-games.py user@host` with your SSH identity configured for that host. It launches the built-in game, watches a source edit, checks logs and scope stats, and exercises Home and Resume through the input service.

## AMD and Intel checks on the TV

Use the wo-we H7 for the AMD regression run and an Intel mini PC for i915 or xe, HDMI audio and Proton. Record the machine, image and measurements in the [hardware validation matrix](../docs/HARDWARE.md#physical-validation).

- Boot the USB with Secure Boot enabled. Pair a Bluetooth controller, skip Steam and play Star Haul offline. Check HDMI audio, directional input and one action per button press. With a Nintendo Switch Pro Controller or compatible 8BitDo controller in Switch mode, open Settings → Controller test and pull ZL/ZR to confirm rumble works via hidraw while `couchmix-hw-check` reports non-Switch `/dev/hidraw*` nodes root-only.
- Connect Wi-Fi and visit Settings → Steam. Accept the download notice. Keep using Couchmix while the client downloads. Use Valve's QR sign-in and check that focus returns to Couchmix. Check recent games, playtime, controller badges and the Library filters against the account.
- Link an account with a private Steam profile and private Game details. Add a free game to that account on your phone. Choose a title this account has never installed or played. If Steam has shut down while the console was idle, select **Refresh library**. Check that the client updates `userdata/<AccountID32>/config/licensecache` and the game appears in the Couchmix **Library** with **Install now**. Select it, approve Steam’s prompt with the pad, and check that Couchmix shows download progress followed by **Play**.
- Queue two owned games and start the batch. Confirm each with the pad and check the progress rings. Pause a download and an update, then resume each from the game's Couchmix screen. Choose **Uninstall** during a transfer, confirm, and check that **Install now** returns for the owned game. Also test Home during a confirmation, uninstalling a finished game, and a store QR on a phone.
- Start a native Steam game and a Windows game using Proton. Check 1080p60 output on the GPU driving the TV. Verify the first game frame, Home, Resume and game exit on the TV. Listen for hidden client audio. Exercise a game with a first-run prompt and one with a pending update.
- Leave a download running on Home. Launch Star Haul alongside Steam and check that the local game receives a single input per press. With a large library, navigate and press Home while missing covers arrive. Check that the current selection stays put as covers fill in.
- Sign out through Valve’s screen with the account remembered. Check that Couchmix regains focus and the account’s uninstalled games and Steam play history disappear. Switch to a second account with different games. During initial sync, check that only its own uninstalled games and play history appear, and that installed games remain accessible.

Modern clients use the license cache for the signed-in account’s numeric 32-bit account ID. When that file is absent, Couchmix checks the same account’s `userdata/<AccountID32>/config/localconfig.vdf` for its legacy `Licenses` list. If Steam is rewriting an incomplete cache, Couchmix keeps the last good snapshot for that account and retries.

For the live Steam acceptance check, use a freshly linked account with a controller-supported game and a Steam Deck-rated game in its visible library. Leave Steam's global and per-game compatibility settings at their defaults. While a Windows-only Steam game is running on the TV, run this from the checkout on a paired laptop. It compares Couchmix's badges with the client’s local product cache and checks which runtime launched the game. The account data stays on the console.

```sh
ssh couchmix@couchmix-h7.local 'python3 - --live' < image/check-steam-setup.py
```
