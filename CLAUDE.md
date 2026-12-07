# Couchmix development

Build and test from the repository root. The target is an x86_64 UEFI Debian Trixie PC with AMD or Intel graphics. The wo-we H7 is the reference machine. See the [hardware matrix and validation procedure](docs/HARDWARE.md). The graphical session is labwc, the UI is Qt Quick, and the session user is couchmix. Host-side tools run on Linux, macOS and Windows.

- Run `./test` for the image, system, dev, runner, console, Bluetooth, input and launcher suites. Use the distribution Python with PySide6 for the offscreen Qt tests.
- Build the flashable image with `image/build.sh`. Inspect it with `image/check-rootfs.sh image/out/<image>.img.xz`. Boot a disposable copy with Secure Boot enforcing and an enrolled Microsoft OVMF variable store. Test installation with a blank virtual NVMe disk and boot again after detaching USB.
- Use `couchmix new` or a plain game directory for a development game. The local runner reads standard `.itch.toml` actions and chooses a Linux target. Couchmix shows Steam titles in its library and uses one background Valve client for downloads, confirmations and play.
- Use `couchmix-h7.local` as the default hostname on both AMD and Intel machines. Run `couchmix-hw-check` on the physical console to inspect graphics, pads, networking, audio and Steam. Keep tests against physical disks separate from image builds.

See [the game development guide](docs/DEVELOPING.md) for runtime and save conventions.
