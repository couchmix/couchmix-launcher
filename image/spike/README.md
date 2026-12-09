# A/B bootloader hardware spike

Build a disposable A/B test card from a released Couchmix image. Both slots contain a bootable copy of that release so a trial and fallback can be tested in either direction. The shared FAT holds the provisioning marker and boot selector. These are lab images. The published v0.1.0 images have a single root and need separate media for this procedure.

The v0.1.0 ext4 filesystems occupy 2,681,020,416 bytes on Pi 5 and 2,900,217,856 bytes on ROCK 5C, including filesystem metadata. Both fit 4 GiB root slots under the brief’s 2.8 GiB cutoff. The builder measures its input and selects 5 GiB slots when usage exceeds that threshold. Use a card of at least 16 GB.

## Build the test card image

Use Linux with Python 3, xz-utils, coreutils, fdisk, e2fsprogs, dosfstools, mtools and u-boot-tools. Work on regular files with sufficient space for the expanded source, two slots and the output. The builder runs as an ordinary user.

From the repo root, select `board=pi5` or `board=rock5c`. These commands use the published v0.1.0 release as input. Set `work` to a directory with enough disk space.

```sh
board=pi5
work=$(mktemp -d)
name="couchmix-launcher-$board-20261208-v0.1.0.img.xz"
gh release download v0.1.0 -R couchmix/couchmix-launcher -D "$work" \
  -p "$name" -p "$name.sha256"
(cd "$work" && sha256sum -c "$name.sha256")
xz -dk "$work/$name"
python3 image/spike/build.py "$board" "$work/${name%.xz}" "$work/spike-$board.img"
python3 image/check/check_spike.py "$board" "$work/${name%.xz}" "$work/spike-$board.img"
```

The independent verifier opens the finished image read-only. Keep its output with the physical test results. Use the dev kit from **this checkout** to flash the resulting file to disposable media. Inspect the target in the interactive device picker. `--system` provisions the lab computer's key and sudo access for the slot that first consumes the provisioning files.

```sh
dev/couchmix-dev flash --board "$board" --image "$work/spike-$board.img" --system
```

Use wired Ethernet for testing. The two slots have independent SSH host keys and developer permissions. In step 2 below, on A, after logging in with the provisioned key, re-arm the same lab public key and system access for B immediately before its first trial:

```sh
sudo cp /boot/couchmix-card/couchmix-dev.pub{.used,}
sudo cp /boot/couchmix-card/couchmix-system-dev{.used,}
sudo /usr/local/libexec/couchmix-spike-slot trial
```

These commands use Bash brace expansion. B consumes the files on boot. Verify each slot’s SSH host fingerprint through the physical console or the existing pairing flow and keep separate SSH host aliases for A and B. The persistent-state migration belongs to the next milestone.

## Physical acceptance procedure

Use a separate test card per board, a serial console or equivalent source of boot logs, and a way to cut board power. If using the shared Pi, take the [hardware claim](../../CLAUDE.md) first. Capture the tested image's SHA-256, storage medium, firmware build/revision, board model and power source with the results. On the Pi, record `vcgencmd bootloader_version` and `vcgencmd bootloader_config`. On the ROCK, save the U-Boot banner and first-stage slot selection from the serial console.

The Pi’s EEPROM reads `autoboot.txt` from the shared FAT and exposes the resulting selection in the device tree. Check the EEPROM’s `BOOT_WATCHDOG_TIMEOUT` when interpreting a hang before kernel handoff. [Raspberry Pi A/B boot configuration](https://www.raspberrypi.com/documentation/computers/config_txt.html#autoboot-txt) · [EEPROM watchdog settings](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#BOOT_WATCHDOG_TIMEOUT)

1. Boot A. Record `sudo /usr/local/libexec/couchmix-spike-slot status`, `lsblk -o NAME,PARTLABEL,PARTUUID,SIZE,MOUNTPOINTS`, `findmnt -M /data` and `cat /proc/sys/kernel/random/boot_id`. Verify the card marker is on COUCHMIX. Create a file under the mounted DATA partition and save its checksum.
2. Run `sudo /usr/local/libexec/couchmix-spike-slot trial`. After reboot, confirm that the running root is ROOT_B, the default is A and the DATA checksum matches. On the Pi, also check that /boot/firmware is BOOT_B.
3. Reboot normally **without confirming**. Verify A returns. Repeat the trial, pull power during the candidate boot, restore it, and verify A and the checksum again.
4. Boot a fresh trial and run `sudo /usr/local/libexec/couchmix-spike-slot confirm`. Power-cycle and verify B remains the default. Repeat steps 2–4 with the roles of A and B reversed.
5. On the spare card, make only the inactive slot unbootable. Exercise one case before kernel handoff (e.g. temporarily rename the candidate kernel on the offline filesystem) and one after handoff (e.g. configure an invalid candidate init with a bounded panic timeout). Make a trial and measure the time until the previous good slot returns **without operator intervention**. A fallback that requires someone to cycle power fails this case. Restore the inactive slot between cases. Pi firmware's pre-kernel boot watchdog and the kernel/userspace watchdog cover different parts of startup.
6. Cut power **during** publication of the new default. Use a serial trace and a controllable switch, repeat at different offsets around the write, then restore power. The board must boot a known-good slot, accept another trial, retain the DATA checksum, and keep its shared FAT readable. A normal reboot after the write only tests a completed commit. Keep transcripts, including any hang or unreadable FAT.

Record a separate result for each board, boot direction, failure point and storage medium tested. At the end of PR 0, the evidence needed to adopt the layout is a successful real trial, unassisted fallback and a recoverable interrupted confirm on **both** boards. File inspections and emulators exercise earlier stages of this test.
