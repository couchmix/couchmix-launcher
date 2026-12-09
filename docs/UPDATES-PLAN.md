# Implementation Brief: Unified A/B OS Software Updates (OTA)

## Implementation and release status

The updater is opt-in. The owner deferred physical testing on both boards. The first A/B install on an existing single-root card is a fresh flash. The published v0.1.0 files remain available.

- Build an experimental factory image with `COUCHMIX_AB_UPDATES=1 image/build.sh --board pi5` or `--board rock5c`. The build writes a flashable image and its slot payloads. `image/ota.py pack` produces the per-board archive and manifest. A single slot image plus a signed archive’s block differences reproduce the B-specific filesystem and boot configuration on any supported repair host.
- Use the **Couchmix SD card images** workflow’s `ab_candidate` input to build both boards with ephemeral keys. PR image jobs use the same mode. Each board’s candidate artifact includes its factory image, signed OTA and public `candidate-update-signers` file for offline repair. The weekly image publisher omits OTA artifacts.
- To enable signed A/B tag releases, install the release and offline-recovery public keys in `image/update-keys/update-signers`, configure protected version tags and the protected `release` environment with its signing secret, then set the repository variable `COUCHMIX_AB_UPDATES` to `1`. The signing job checks the repository, protected tag, keyring, bundle hash, board, version and source revision. Leave the variable unset until the owner is ready to distribute A/B.
- The physical trial, watchdog, mid-confirm power-cut and both-slots-broken repair checks remain pending on both boards. Follow the [hardware procedure](../image/spike/README.md) on spare media. The ROCK inspected during development was booting an older single-root Armbian image from SD; that inspection does not establish fallback on the new build.

## 1. Objective & Scope

Implement a single unified, signed **A/B OS image update** mechanism for both `pi5` and `rock5c` consoles, starting with a bootloader and persistent `/data` partition spike on both boards. See the [spike build and hardware procedure](../image/spike/README.md).

Players can reboot between games, so one updater covers the OS and Couchmix runtime (kernel, Mesa, Debian security fixes, root helpers, udev/polkit rules, `labwc`, `couchmix-console`, `couchmix-launcher`, `couchmix-system`, and native runner helpers) atomically through one mechanism.

### Design Invariants
1. **Native systemd services, no launcher container**: Keep `couchmix-launcher` and console daemons as native systemd units inside the OS image; games continue running under Bubblewrap as today.
2. **Existing consoles**: The published [v0.1.0 images](https://github.com/couchmix/couchmix-launcher/releases/tag/v0.1.0) have a single root filesystem that expands on first boot. The first A/B release requires a fresh flash on those systems. Users with existing data need a backup and restore path before moving. The A/B updater and partition repair apply only to media provisioned with the new layout.
3. **Couchmix runtime lives in the immutable A/B rootfs, NOT `/home/couchmix`**: Move Couchmix's code and unit files out of `/home/couchmix` (which becomes persistent on `/data`) into `/opt/couchmix/` and `/usr/lib/systemd/user/` so switching A/B slots updates the entire launcher/console/system stack atomically.
4. **Root-enforced signature verification**: Replacing Tier 1's zero-root boundary, a narrow polkit-gated root helper (`couchmix-updater-root`) verifies the OpenSSH Ed25519 signature against root-owned `/etc/couchmix/update-keys/update-signers` on the active rootfs slot *before* writing any raw block device or boot config. An unprivileged `couchmix` process can neither alter the trust root nor write raw partitions.
5. **Rotatable signing keys**: `/etc/couchmix/update-keys/update-signers` ships with two OpenSSH Ed25519 keys from day 1 (active release key + cold offline recovery key) so each signed OS image names the trusted keys for the next update and keys can rotate without reflashing consoles.
6. **Automatic hardware-level fallback**: If a newly flashed slot panics, loses power mid-boot, or fails the post-boot health soak, the bootloader (`tryboot` on Pi 5; U-Boot one-shot `try.env` / `BOOTCTRL` fallback on ROCK 5C) + hardware watchdog (`RuntimeWatchdogSec=15s`) automatically boots back into the previous good slot.
7. **Two public channels (`Stable` and `Beta`)**: Matching games' 2-channel model; weekly `images-*` snapshots from `main` never leak into `Beta`.

### Explicit Non-Goals (Out of Scope for v1)
- **Pi 5 EEPROM firmware** and **ROCK 5C raw U-Boot (`idbloader.img` / `u-boot.itb`)** updates via OTA.
- **Steam Deck–style TV-side physical recovery triggers** (hold power button / 3 rapid unclean reboots); deferred post-v1 unless eMMC/NVMe-only users need them.

---

## 2. Owner Actions (Manual Steps Outside Agent Scope)

These steps require credentials or physical hardware and must be completed by the repo owner before the first A/B release:
1. **Generate the two signing keys** (one active release signing key, one cold offline recovery key kept outside GitHub Actions) and commit **only the public halves** into `image/update-keys/`. Until then, Astra commits clearly marked placeholder keys plus a release-build guard that **refuses** to build or publish any real `v*` release while placeholders remain.
2. **Create the protected GitHub Actions `release` environment** in repository settings (restricted strictly to `v*` tags on `couchmix/couchmix-launcher`) and store the active private signing key in secret `COUCHMIX_UPDATE_SIGNING_KEY`.
3. **Run physical hardware fallback tests on both `pi5` and `rock5c`**:
   - Milestone 1 (PR 0) bootloader fallback proof on both boards (including power cut during the **confirm** write on FAT `autoboot.txt` / `default.env`, not just during flash and boot).
   - Pre-release pulled-power tests (mid-flash, mid-boot, mid-confirm) and deliberately broken-slot fallback tests on both boards.
   - Pre-release repair test on both boards: break **both** slots, run `couchmix flash --repair` from a computer, and confirm the console boots with games, saves, Wi-Fi and paired controllers intact.

---

## 3. Milestone 1 (PR 0): Pi 5 & ROCK 5C Bootloader & Partition Spike

**Front-load this spike on real `pi5` and `rock5c` hardware before building the full updater.** Its deliverable is a verified GPT A/B + `/data` partition table (`PARTLABEL`), working Pi 5 `tryboot` and ROCK 5C vendor U-Boot automatic fallback, FAT confirm power-cut safety, and confirmed fixed slot sizing on both boards.

### 3.1 Partition Layouts (GPT + `PARTLABEL` Addressing on Both Boards)
Current images use 2-partition MBR on `pi5` and 2-partition GPT on `rock5c` (`COUCHMIX` FAT + single rootfs). Five or six partitions exceed MBR's 4-primary limit, so **both boards move to GPT**, keeping `couchmix prepare-card` (`couchmix-boot.txt`, `MARKER_LINE = b"couchmix-boot 1"` in `dev/kit/card.py`) working on macOS, Windows, and Linux.

**Device-path rule**: Address all slots, boot partitions, and `/data` by **`PARTLABEL`** (`/dev/disk/by-partlabel/COUCHMIX`, `BOOT_A`, `BOOT_B`, `ROOT_A`, `ROOT_B`, `DATA` — and `root=PARTLABEL=ROOT_A` / `ROOT_B` or matching `PARTUUID` in boot configs), **never** hardcoded `/dev/mmcblk0pX`, so SD, eMMC, and NVMe storage work identically on both boards.

#### Raspberry Pi 5 (`pi5`, GPT, `MIN_FIRST_SECTOR=2048`)
| Part | `PARTLABEL` | FS | Size | Purpose |
| --- | --- | --- | --- | --- |
| p1 | `COUCHMIX` | FAT32/FAT16 | 32 MiB | Shared Pi EEPROM `autoboot.txt` (`tryboot_a_b=1`) + `couchmix-boot.txt` + `prepare-card` drop-ins (mounted at `/boot/couchmix-card`, **never overwritten by A/B updates**) |
| p2 | `BOOT_A` | FAT32 | 256 MiB | Slot A Pi firmware, kernel, initramfs, DTBs, `config.txt`, `cmdline.txt` (`root=PARTLABEL=ROOT_A`) |
| p3 | `BOOT_B` | FAT32 | 256 MiB | Slot B Pi boot partition (`root=PARTLABEL=ROOT_B`) |
| p4 | `ROOT_A` | ext4 | 4 GiB (fixed) | Slot A OS + `/opt/couchmix` |
| p5 | `ROOT_B` | ext4 | 4 GiB (fixed) | Slot B OS (zero-filled in initial `.img.xz` so compression stays small) |
| p6 | `DATA` | ext4 | Remainder | Persistent `/data`, grown to fill the card on first boot by `couchmix-firstboot` |

- **Bootloader mechanism**: Pi 5 EEPROM `autoboot.txt` on p1 with `tryboot_a_b=1` (`[all] boot_partition=2`, `[tryboot] boot_partition=3`, swapped on confirm). Rebooting with `reboot "0 tryboot"` (or `systemctl reboot --boot-loader-entry` / Pi mailbox `tryboot` flag) performs a one-shot boot into the inactive slot; any reboot, watchdog reset, or power pull *before* confirming `autoboot.txt` automatically falls back to the active slot! Because FAT rewrites are not journaled/atomic across power loss, the PR 0 spike must write via temp file + `fsync` + `rename` + dir `fsync` and explicitly test a power cut during the confirm step.
- **Disable stock `rpi-resize`**: Remove `resize` / `init=.../firstboot` from Pi `cmdline.txt` (which assumes a 2-partition MBR layout and grows p2) and let `couchmix-firstboot` expand the last partition (`DATA`, p6) identically on both boards.
- **Keep `couchmix-boot.txt` ONLY on p1 (`COUCHMIX`)** (not `BOOT_A`/`BOOT_B`) so `couchmix prepare-card` unambiguously finds the card.

#### Radxa ROCK 5C (`rock5c`, GPT, `MIN_FIRST_SECTOR=32768`, raw U-Boot sectors 64..32767 preserved)
| Part | `PARTLABEL` | FS | Size | Purpose |
| --- | --- | --- | --- | --- |
| *(raw)* | — | raw | 16 MiB | Preserved Rockchip `idbloader.img` (sector 64) + Armbian `u-boot.itb` (sector 16384) |
| p1 | `COUCHMIX` | FAT32/FAT16 (`0700`) | 64 MiB | `couchmix-boot.txt` + `prepare-card` files + shared `boot.scr` + slot-selection state (`default.env` / `try.env`, mounted at `/boot/couchmix-card`) |
| p2 | `ROOT_A` | ext4 | 4 GiB (fixed) | Slot A OS + `/boot` (Armbian kernel, DTBs, `armbianEnv.txt`, `panthor-gpu`, `couchmix-no-hdmi-cec.dtbo`) + `/opt/couchmix` |
| p3 | `ROOT_B` | ext4 | 4 GiB (fixed) | Slot B OS (zero-filled in initial `.img.xz`) |
| p4 | `DATA` | ext4 | Remainder | Persistent `/data`, grown to fill SD/eMMC/NVMe on first boot by `couchmix-firstboot` |

- **CRITICAL SPIKE QUESTION FOR ROCK 5C**: Armbian RK3588 vendor `u-boot.itb` (`Armbian_26.11.3_Rock-5c_trixie_vendor_6.1.172_minimal`) commonly ships with `CONFIG_ENV_IS_NOWHERE=y` (no `saveenv`). Verify reliable persistent fallback *without* a custom U-Boot fork if possible:
  1. Inspect vendor `u-boot.itb` for `fatrm` / `fatwrite`, `CONFIG_BOOTCOUNT_LIMIT`, `mmc write`, and `boot.scr` load order across partitions.
  2. **Preferred zero-fork pattern (if `fatrm` or `fatwrite` is present)**: Emulate Pi 5 `tryboot` directly on p1 (`COUCHMIX`) using `default.env` (active slot) + a one-shot `try.env` (candidate slot): `boot.scr` loads `try.env` if present, **deletes (`fatrm`) or clears (`fatwrite`) `try.env` before calling `booti`**, and boots the candidate slot once; if the candidate fails to confirm and update `default.env`, the next boot automatically loads `default.env` (previous good slot).
  3. **Alternative zero-fork pattern (if FAT write is absent)**: Use `mmc write` in `boot.scr` against a tiny dedicated raw `BOOTCTRL` partition (1 MiB) holding the slot-selection / attempt counter.
  4. **Last resort**: Only if vendor `u-boot.itb` lacks all persistent write primitives (`saveenv`, `fatrm`/`fatwrite`, and `mmc write`), stop at the end of PR 0 and decide on shipping a minimal pinned U-Boot rebuild (SHA-256 pinned in `image/boards/rock5c.conf`). Do **not** ship ROCK 5C A/B without verified automatic boot-failure fallback.

### 3.2 Slot Sizing & Card Space
- Measure actual used bytes of customized `pi5` and `rock5c` rootfs in PR 0 (currently ~2.0–2.5 GiB).
- Default fixed slot size: **4 GiB per root slot** (or **5 GiB** if PR 0 shows >2.8 GiB used), giving ~1.5–2 GiB of headroom per slot for Debian/Mesa/Qt growth over multiple years.
- Total OS footprint: ~8.6 GiB on Pi 5 (~8.1 GiB on ROCK 5C), leaving ~6–7 GiB on a 16 GB card and ~22+ GiB on a 32 GB card (document **32 GB recommended**, 16 GB minimum).
- Because `BOOT_B` and `ROOT_B` are zero-filled before `xz` compression in `image/inside.sh`, the downloadable `.img.xz` stays roughly the same size as today.

### 3.3 Apply Backend: Narrow Polkit-Gated Root Helper (`couchmix-updater-root`)
Lock in a narrow root helper `/usr/local/libexec/couchmix-updater-root` following the exact `system/devmode/` + `system/root/` pattern (`python3 -I`, zero imports from user directories, invoked only through tightly scoped polkit-authorized systemd oneshot units):
- **Actions**:
  - `status`: reports active slot (`A`/`B`), inactive slot validity/version, and whether the current boot is an unconfirmed trial boot.
  - `install`, in this order:
    1. Verifies `manifest.json` + `.sig` via `ssh-keygen -Y verify` against `/etc/couchmix/update-keys/update-signers` (`root:root 0644`).
    2. **Enforces policy itself, not trusting the supervisor**: the signed manifest's `board` must equal this console's `BOARD`, and its `version` must be strictly newer than the running slot's (`rollback` is the only way to an older release).
    3. **Opens the staged bundle once and hashes the bytes as it writes them.** The bundle sits in `/data/updater/staging/`, which the `couchmix` user can write, so a separate "check the hash, then open again to write" lets the file be swapped in between. The helper reads from the one file descriptor, streams the decompressed slot image(s) into the inactive block device(s) (`/dev/disk/by-partlabel/ROOT_A|ROOT_B` and `BOOT_A|BOOT_B` on `pi5`) and computes SHA-256 and size over the same bytes.
    4. **If the hash or size differs from the signed manifest**: marks the inactive slot invalid, sets no trial flag, and fails. (The inactive slot's previous release is lost in that case; the running slot is untouched.)
    5. **Rewrites the per-slot root pointer.** The bundle is slot-agnostic (the same `rootfs.img` / `boot.img` goes to either slot), so after writing the helper mounts the new slot and points it at itself: `root=PARTLABEL=ROOT_<slot>` in `cmdline.txt` on `pi5`; `armbianEnv.txt` and `/etc/fstab` on `rock5c`; and any other per-slot `fstab` entry (the `BOOT_<slot>` mount on `pi5`). Without this, slot B boots slot A's root and the health check passes on the wrong system.
    6. Syncs `/data/system/wifi-country` into the new slot's boot config.
    7. Only then sets the one-shot trial boot flag (`tryboot` on Pi 5; `try.env` / `BOOTCTRL` on ROCK 5C).
  - `confirm`: permanently switches the active boot slot (`autoboot.txt` on Pi 5; `default.env` / `BOOTCTRL` on ROCK 5C), clears trial state, and cancels `couchmix-update-deadline.service`.
  - `mark-bad` / `fallback`: records the failure reason, copies the failed slot's journal for this boot to `/data/updater/failed-boot.journal` (a slot's logs live on that slot, so after the fallback nothing else says why it failed), ensures the trial flag is cleared so the next reboot returns to the previous slot, and reboots. `couchmix-update-deadline.service` copies the journal the same way before its forced reboot when `/data` is mounted.
  - `rollback`: verifies the inactive slot holds a valid previous release, switches the active boot pointer back to it, and reboots.

### 3.4 Bundle Format & Download Strategy on GitHub Releases
- **Per-board bundle format**: Compressed slot archive `couchmix-ota-<board>-<tag>.tar.zst` (containing `rootfs.img`—plus `boot.img` on `pi5`—with `zstd` added to `PKGS_CONSOLE` for fast decompression on SBCs) published alongside `couchmix-ota-<board>-<tag>-manifest.json` and detached OpenSSH signature `couchmix-ota-<board>-<tag>-manifest.json.sig`.
- **v1 delivery: Staged download to `/data/updater/staging/` with HTTP Range resume.**
  - Compressed A/B update bundles are ~500–700 MB per board.
  - **Why not HTTP streaming / casync on GitHub Releases in v1**: GitHub Releases redirects (`github.com/.../releases/download/...` → `release-assets.githubusercontent.com` / `objects.githubusercontent.com`) issue short-lived signed SAS URLs (~5 minutes) that break long-lived range streaming on slow home connections unless fronted by a CDN/R2 or re-resolved on every 403/410.
  - Staged download to `/data` with Range resume works reliably against GitHub Releases today, allows full cryptographic verification before touching any block device, and the staged file is **deleted immediately** once flashed into the inactive slot (so zero persistent `/data` bloat remains).
  - Keep the manifest format extensible so optional chunked/delta streaming (e.g., `desync`/`casync` on R2/CDN) can be added later without changing the partition layout.

---

## 4. Persistent `/data` State Split & `/opt/couchmix` Layout

### 4.1 Move Couchmix Runtime Out of `/home/couchmix`
Because `/home/couchmix` moves onto persistent `/data`, Couchmix's own code and runtime files **must** live inside the A/B rootfs slot:
- Code & native helpers:
  - `/opt/couchmix/console` (was `~/couchmix-console`)
  - `/opt/couchmix/launcher` (was `~/couchmix-launcher`)
  - `/opt/couchmix/system` (was `~/couchmix-system`)
  - `/opt/couchmix/lib/{couchmix-wlproxy,couchmix-audio-fader,libVkLayer_couchmix_vram.so,VkLayer_couchmix_vram.json,couchmix-shim.so,couchmix-shim.stamp}` (was `~/couchmix/lib`)
- Systemd user units: install system-wide in `/usr/lib/systemd/user/` (instead of `~/.config/systemd/user/`), updating `ExecStart=` / `PYTHONPATH=` to `/opt/couchmix/...`.
- `labwc` config: install in `/etc/xdg/labwc/` (or `/opt/couchmix/labwc` passed via `labwc -C /opt/couchmix/labwc` from `/etc/profile.d/couchmix-session.sh` instead of `~/.bash_profile` and `~/.config/labwc/`).
- Update `console/runner/jail.py`, `console/runner/audio_fader.py`, `system/couchmix_system/service.py`, `system/couchmix_system/info.py`, and `image/check/check_rootfs.py` to default to `/opt/couchmix/...` on image consoles while keeping `~/couchmix-*` fallback working for `setup.sh` dev consoles and `sim/`.
- **Developer deploy parity (`deploy.sh`)**: Because `/opt/couchmix` is root-owned and wiped by the next A/B update, add a **developer-mode-only override** backed by `/data/dev-override/` (activated only when developer mode with `--system` access is enabled—e.g. via a bind-mount over `/opt/couchmix` or systemd override drop-in—and cleanly unmounted/reverted when developer mode turns off). That lets `deploy.sh` test directly against the exact A/B layout without modifying immutable slots or diverging from the shipped layout, while preserving `~/couchmix-*` compatibility on legacy `setup.sh` dev Pis.
  - **Updates are disabled while the override is active.** `/data/dev-override/` survives a slot switch and masks the new release's code, so the health check would see the wrong revision and roll back on every update. While it is active the updater reports `eligible: false, reason: "dev_override"`, neither downloads nor installs, and Settings says why; turning developer mode's system access off removes the override and updates resume.

### 4.2 Complete Persistent `/data` Inventory
Every piece of per-console mutable state currently living under `/` must survive A/B slot swaps **and** rollbacks. Mount `/data` early in boot (`fstab` by `PARTLABEL=DATA`, `nofail` excluded for `/data` since boot requires it, with `x-systemd.before=` early targets) and wire every path via bind mounts, symlinks, or early-boot materialization:

| Console State | Persistent Path on `/data` | Mechanism / Notes |
| --- | --- | --- |
| User home (games, saves, profiles, `library.sqlite3`, `settings.json`, `first-setup`, `time-zone-auto`, `time-zone.json`, `~/.ssh/authorized_keys`, `~/.config/couchmix/*`) | `/data/home/couchmix` | Bind-mounted to `/home/couchmix` before `systemd-user-sessions` / `getty@tty1` |
| Console identity (`console_id`) | `/data/system/console-id` | **Do NOT bind-mount `/etc/machine-id`** (systemd reads it before `fstab` mounts). Generate a persistent seed once on first boot at `/data/system/console-id` and have `system/couchmix_system/info.py` derive `console_id` from it (falling back to `/etc/machine-id` on dev consoles). Each slot keeps its own normal `/etc/machine-id`. |
| SSH host keys (`/etc/ssh/ssh_host_*`, pinned by `couchmix pair`) | `/data/system/ssh/` | Stored in `/data/system/ssh/` (referenced via sshd `HostKey` drop-in or bind-mount), generated once by `couchmix-firstboot` if absent |
| Bluetooth paired controllers | `/data/system/bluetooth` | Bind-mounted to `/var/lib/bluetooth` before `bluetooth.service` |
| Wi-Fi credentials & NetworkManager state | `/data/system/nm/system-connections`, `/data/system/nm/netplan`, `/data/system/nm/state` | Bind-mounted to `/etc/NetworkManager/system-connections`, `/etc/netplan` (for `90-NM-*.yaml`), and `/var/lib/NetworkManager` before `NetworkManager.service` |
| Developer mode & system access (`state.json`, sshd drop-in, sudoers, `systemd-journal` group) | `/data/system/couchmix-devmode/` (`state.json`) & `/data/system/couchmix-etc/` | Bind-mount `/var/lib/couchmix-devmode` to `/data/system/couchmix-devmode`. Have `couchmix-devmode-boot.service` **re-materialize** `/etc/ssh/sshd_config.d/00-couchmix-dev.conf`, `/etc/sudoers.d/couchmix-dev`, `ssh.service` enabled state, and `systemd-journal` membership from `/var/lib/couchmix-devmode/state.json` on every boot—preserving developer mode and `--system` access across A/B swaps without bind-mounting `/etc/group` or `/etc/sudoers.d`! |
| Timezone (`/etc/localtime`) | `/data/system/timezone` + `/data/system/localtime` | Bind-mount or sync `/etc/localtime` from `/data/system/localtime` before `couchmix-system` so `timedatectl` writes persist across slot switches |
| Saved clock (`systemd-timesyncd`) | `/data/system/timesync` | Bind-mounted to `/var/lib/systemd/timesync` so consoles without a battery-backed RTC keep monotonic clock progress across reboots and slot swaps |
| `rfkill` saved unblock state | `/data/system/rfkill` | Bind-mounted to `/var/lib/systemd/rfkill` before `systemd-rfkill.service` |
| Systemd linger (`couchmix`) | Pre-enabled in rootfs image (`/var/lib/systemd/linger/couchmix`) or `/data/system/linger` | Shipping `/var/lib/systemd/linger/couchmix` directly in every rootfs slot guarantees linger is always active on both A and B |
| Wi-Fi regulatory domain (`regdom`) | `/data/system/wifi-country` | Update `system/root/couchmix-wifi-country` to persist `XX` in `/data/system/wifi-country` in addition to boot config; apply `iw reg set XX` via an early-boot oneshot unit before `NetworkManager` AND inject `cfg80211.ieee80211_regdom=XX` into the newly flashed inactive slot's `cmdline.txt` / `armbianEnv.txt` during OTA apply |
| OTA staging & rollback state | `/data/updater/` | `staging/`, `state.json` (tracks attempted version, previous version, pre-boot hardware baseline, rollback reason, `seen` flag) |

- **Empirical state-write audit (PR 1 acceptance test)**: Do not rely solely on the table above as a guess. In PR 1's container/image test, boot the image, run first-time setup, Wi-Fi join, Bluetooth state, timezone, Wi-Fi country, and developer mode, then diff all created/modified files outside `/data`, `/run`, `/tmp`, `/proc`, `/sys` against a strict allowlist—any unexpected mutable file written to `/` fails the test until persisted on `/data` or explicitly justified.

- **Rootfs mount mode**: Start with disposable **read-write** ext4 rootfs slots in v1 (replaced wholesale on every A/B update, with all mutable state redirected to `/data` above) to avoid chasing obscure Debian `/etc`/`/var` write edge cases while retaining full atomic A/B + `/data` guarantees. Enforce zero state loss via an automated slot-switch test in CI/firstboot checks.
- **Backward-compatible `/data` schema invariant**: Every schema change to persistent state on `/data` (notably `~/couchmix/meta/library.sqlite3`, `settings.json`, `devmode/state.json`, `updater/state.json`) **must remain backward-compatible with at least the immediately preceding release** (additive columns/tables only, ignore unknown JSON keys, never drop/rename in-use columns in one release) so automatic A/B rollback to Slot A never crashes on state touched by Slot B.

---

## 5. Versioning, Channels, Signing & Manifest Format

### 5.1 Two Public Channels (`Stable` and `Beta`)
- Console update channel setting (`update_channel`: `"stable"` default, or `"beta"`, displayed as `"Stable"` / `"Beta (Pre-releases)"` in Settings) is stored in `~/couchmix/meta/library.sqlite3` (`library_settings`), **separate** from game `default_channel`.
- **No 3rd public `Alpha` channel for v1.** Unreleased `main`/nightly builds are tested via local SSH/CLI staging (or an optional dev-mode-only override later).
- **Both `Stable` and `Beta` come exclusively from protected `v*` tags** signed in the protected GitHub Actions `release` environment:
  - `vX.Y.Z` → `channel: "stable"`
  - `vX.Y.Z-beta.N` / `vX.Y.Z-rc.N` → `channel: "beta"`
- **Strict guard against weekly `images-*` snapshots**: `images.yml` / `image/publish.py` publishes weekly `images-<run_id>-<attempt>` GitHub prereleases from `main` for `couchmix flash`. Those prereleases do **not** carry signed OTA manifests. The updater **requires** a verified signed OTA manifest matching the console's `BOARD` (`pi5` or `rock5c`) with `channel` in `{"stable"}` (when on Stable) or `{"stable", "beta"}` (when on Beta)—so `images-*` snapshots never leak into `Beta`.
- **Switching `Beta → Stable`**: Stay on the installed beta (e.g., `0.2.0-beta.1`) until the next strictly newer SemVer stable (`0.2.0` or higher) ships—never auto-downgrade across persistent `/data`.
- **Untagged `main` / snapshot images**: Give untagged image builds a SemVer prerelease derived from `git describe` (`<next-patch>-dev.<commits>`, or `0.0.0-dev.<commit-count>` before `v0.1.0`) stored in `/etc/couchmix-release` (`VERSION=`), so a console flashed from a snapshot upgrades cleanly forward to the next release rather than backwards.

### 5.2 Per-Board OTA Manifest (`couchmix-ota-<board>-<tag>-manifest.json`)
Published per board (`pi5`, `rock5c`) alongside its detached OpenSSH signature (`.sig`) and OTA bundle (`couchmix-ota-<board>-<tag>.tar.zst`):
```json
{
  "schema": 1,
  "board": "pi5",
  "version": "0.2.0",
  "tag": "v0.2.0",
  "revision": "15d62608abcd",
  "channel": "stable",
  "min_from_version": null,
  "asset": "couchmix-ota-pi5-v0.2.0.tar.zst",
  "size": 584210432,
  "sha256": "<64-hex>",
  "published_at": "2026-12-08T00:00:00Z",
  "notes": "Short plain-text release summary shown in Settings."
}
```
- **Release selection walk (newest → oldest)**:
  - Verify manifest signature against the active slot's root-owned `/etc/couchmix/update-keys/update-signers` first; ignore releases without a valid signed manifest for this `BOARD`.
  - Compare strictly against the **signed manifest's `version`** via `semver_key` (`manifest["version"] > installed_version`).
  - Skip `schema > 1`, mismatched `channel`, `min_from_version > installed_version` (enabling stepping-stone releases if ever needed), and `state.json["failed_version"]` on automatic checks.
  - First matching release is the target update.

### 5.3 Signing & Key Rotation (OpenSSH Ed25519 `ssh-keygen -Y`)
Use **OpenSSH Ed25519 (`ssh-keygen -Y`)** as the sole signing system for all OTA artifacts (`openssh-server` / `ssh-keygen` is already installed on every image; inherently clock-independent, no X.509 certificates or expiry pitfalls):
- **Sign (CI)**:
  ```sh
  ssh-keygen -Y sign -f "$KEY_FILE" -n couchmix-ota-v1 couchmix-ota-$BOARD-$TAG-manifest.json
  ```
- **Verify (on console, inside `couchmix-updater-root` and pre-download check)**:
  ```sh
  ssh-keygen -Y verify -f /etc/couchmix/update-keys/update-signers -I release@couchmix \
    -n couchmix-ota-v1 -s manifest.json.sig < manifest.json
  ```
  (The signed manifest binds `board`, `version`, `channel`, `asset`, `size`, and `sha256` of the `.tar.zst` bundle; `couchmix-updater-root` re-verifies both the manifest signature and bundle SHA-256 before writing any block device.)
- Commit `image/update-keys/update-signers` in OpenSSH `allowed_signers` format and install to `/etc/couchmix/update-keys/update-signers` (`root:root 0644`) containing **two keys from day 1**: active release key + cold offline recovery key. Because `update-signers` lives in the rootfs slot, each signed OS image carries the trusted keys for the *next* OS update; rotating a lost or leaked active key is a single release signed by the offline recovery key.
- Production key lives only in the protected GitHub Actions `release` environment (`v*` tags on `couchmix/couchmix-launcher`). Candidate, PR, and manual builds sign with an ephemeral per-run test key, and any real `v*` release build fails if placeholder keys remain in `image/update-keys/update-signers`.

---

## 6. Post-Boot Health Check, Boot Deadline, Confirmation & Rollback

### 6.1 Boot-Confirm Flow & Early-Boot Deadline
**Auto-commit policy**: Commit the new slot **automatically** once the hardware-aware health soak passes—do **not** require a user "OK" button press on the TV (players frequently walk away during a reboot, and wireless controllers sleep after reboot, which would cause false rollbacks).

1. **Before flashing & rebooting**: Record a **pre-boot hardware baseline** in `/data/updater/state.json` (`pre_boot_hw`: `{"bt_adapter": bool, "wifi_iface": bool, "drm_connected": bool, "hdmi_audio_sink": bool}`) alongside `{"state": "pending_boot", "target_version": "0.2.0", "target_slot": "B", "previous_version": "0.1.0", "previous_slot": "A"}`.
2. **Early-boot failure safety net (covers boots that never reach `couchmix.target`)**:
   - Kernel cmdline on both boards includes `panic=10` and `systemd.crash_reboot=1`.
   - Override `emergency.service` so `emergency.target` (e.g., if `/data` fails to mount) **immediately reboots** instead of waiting at a root shell while systemd keeps petting the hardware watchdog.
   - Add a **root system unit (`couchmix-update-deadline.service`)** started early in `basic.target` (independent of `/data` and `couchmix.target`): it checks bootloader/trial state directly via `couchmix-updater-root status` (e.g., Pi 5 `/proc/device-tree/chosen/bootloader/tryboot` or ROCK 5C slot vs `default.env`), and if booted into an unconfirmed trial slot, waits a hard deadline (e.g., **180 seconds**) and executes `systemctl reboot -f` if the slot has not been confirmed good—catching broken autologin, stuck `labwc`, or broken `/data` mounts that would otherwise sit on a black TV screen forever.
3. **Once Slot B reaches `couchmix.target`**:
   - `couchmix-supervisor` reads `/data/updater/state.json` and sees `state == "pending_boot"` on the target slot → reports `state="verifying"` to RoomGlass (displaying the blocking `"Finishing update..."` overlay and blocking game launches during the short soak).
   - **Real GPU frame presentation gate**: `couchmix-launcher` removes any stale `$XDG_RUNTIME_DIR/couchmix-launcher.ready` on startup and writes it atomically (`{"pid": ..., "revision": ..., "version": ..., "frames_swapped": ...}`) only **after `frameSwapped >= 1`** via the existing `view.frameSwapped` hook in `launcher/couchmix_launcher/app.py` (proving Wayland + GPU/Mesa swapchain presentation works, not just QML parse/load, while keeping `couchmix-launcher.service` as `Type=simple`).
   - `couchmix-update-confirm.service` runs `/opt/couchmix/console/updater/healthcheck.py`: waits up to 30s for `couchmix.target` services to come up, then runs a **15-second soak** polling every 1s asserting:
     1. All `couchmix.target` services (`couchmix-system`, `couchmix-supervisor`, `couchmix-bt`, `couchmix-input`, `couchmix-launcher`) are `ActiveState=active`, `SubState=running`, `NRestarts == 0`.
     2. `$XDG_RUNTIME_DIR/couchmix.sock` answers `{"cmd": "status"}`.
     3. `$XDG_RUNTIME_DIR/couchmix-system.sock` answers `{"cmd": "info"}` with expected revision.
     4. **Hardware regression checks (compared against `pre_boot_hw`—fail ONLY if a capability present on the old slot is now missing, avoiding false rollbacks on speakerless monitors or unplugged TVs)**:
        - `bt_adapter`: `couchmix-bt` still sees a live BlueZ HCI adapter (catches broken Pi BT or ROCK 5C `aic8800` firmware/DKMS modules).
        - `wifi_iface`: `couchmix-system` still sees a Wi-Fi interface.
        - `drm_connected`: `couchmix-system` still sees an active DRM output AND `$XDG_RUNTIME_DIR/couchmix-launcher.ready` matches `MainPID`, expected revision, and `frames_swapped >= 1`.
        - `hdmi_audio_sink`: `couchmix-system` still sees an HDMI audio sink.
   - **On soak pass (auto-commit)**: invokes `couchmix-updater-root confirm` via polkit, which permanently switches the active boot slot to Slot B, cancels `couchmix-update-deadline.service`, records Slot A as a valid manual-rollback target in `/data/updater/state.json`, sets `state="idle"`, and clears `verifying` so RoomGlass dismisses the overlay.
   - **On soak failure or timeout**: writes `reason` to `/data/updater/state.json`, invokes `couchmix-updater-root mark-bad` via polkit (ensuring the trial flag is cleared), and calls `systemctl reboot` → bootloader automatically boots back into Slot A!
4. **Detecting fallback back on Slot A**:
   - When Slot A boots and sees `/data/updater/state.json` has `state == "pending_boot"` with `target_slot != current_slot` (meaning Slot B failed to confirm—whether due to kernel panic, pulled power, emergency reboot, deadline timeout, or health soak failure), the updater transitions `state.json` to:
     `{"state": "rolled_back", "failed_version": "0.2.0", "rolled_back_to": "0.1.0", "reason": "...", "seen": false}`
     and surfaces the rollback notice in Settings + a one-time toast!
5. **Update `couchmix-reboot@.service`**: If `/data/updater/state.json` says `state == "pending_boot"` on the target slot and a service hits its start-limit burst (even within the first 5 minutes of boot, where `couchmix-reboot@` normally stays up!), trigger immediate fallback reboot back to the previous slot instead of waiting for the 180s deadline.

### 6.2 Post-Commit Manual Rollback Escape Hatches
Even after a new slot passes automated health checks and commits, the previous good release remains intact on the inactive slot until the *next* update overwrites it. Expose two v1 escape hatches. The first is the offline, no-computer path for "the update works but I don't like it"; the second is for a console that can't boot or can't be used:
1. **In-UI (`Settings → Updates`)**: Whenever the inactive slot holds a valid, previously confirmed release (`previous_version` != null and inactive slot status is good), show a `"Roll back to vX.Y.Z"` action. Confirming flips the boot pointer back to the inactive slot and reboots—instant, offline, zero download.
2. **Out-of-band repair from a computer (`couchmix flash --repair`)**: The single recovery path when the console can't help itself (broken display, Bluetooth or Linux boot, one slot or both). It replaces any card-side rollback switch: there is no `prepare-card --rollback` and no trigger file on p1.
   - Run from a computer with the card attached, or the board over USB, as `couchmix flash` already supports.
   - Rewrites **only the system slots** (`ROOT_A`/`ROOT_B`, plus `BOOT_A`/`BOOT_B` on `pi5`) and resets the boot pointer (`autoboot.txt` on Pi 5; `default.env` / `BOOTCTRL` on ROCK 5C) to a known-good slot, clearing any trial state.
   - **Never touches `DATA`**, so games, saves, Wi-Fi and paired controllers survive. It finds partitions by `PARTLABEL` and refuses to run if the card doesn't have the expected A/B layout, telling the user a full flash is needed instead.
   - Reuses the signed per-board OTA bundle (`couchmix-ota-<board>-<tag>.tar.zst` + manifest + `.sig`), verifying the signature and SHA-256 before writing anything. Takes an optional version to repair to a specific release; defaults to the latest stable.
   - Rewrites the per-slot root pointer after writing, as the on-console root helper does (§3.3).
   - **Open point, to confirm early in the PR**: the existing USB flashing code writes whole cards on macOS, Windows and Linux. Writing individual partitions from all three has not been checked yet.
3. **Deferred post-v1**: Steam Deck–style TV-side physical triggers (holding the power button or 3 rapid unclean reboots) are explicitly deferred past v1 unless eMMC/NVMe-only users need them.

---

## 7. Supervisor Update Service (`console/updater/`) & RoomGlass UX

### 7.1 Supervisor-Hosted Update Service (`console/updater/`)
Keep all update discovery, background download/staging, state reporting, and reboot orchestration inside `console/updater/` hosted by `couchmix-supervisor` (`couchmix.sock`):
- Reuses `console/library/github.py` (`GitHub` client, `GitHubRedirect`, `RESOURCE_HOSTS`, TTL cache + shared SQLite `backoff` table, `semver_key`/`newer`) so game polling and OS update polling share **one anonymous GitHub rate-limit budget**.
- Directly sees running/suspended games, active game installs (`self.library.installing`), and active dev pushes (`~/couchmix/meta/dev-locks`).
- **Eligibility**: Enabled on A/B image consoles (`/etc/couchmix-release` has `BOARD=` and `LAYOUT=ab`, `/etc/couchmix/devmode-setup-sh` is absent, and root updater reports valid A/B slots). Disabled cleanly on `setup.sh` dev consoles (`reason: "dev_console"`) and while `/data/dev-override/` is active (`reason: "dev_override"`, §4.1).
- **Idle background download & verification (flash ONLY on user confirm)**:
  - Check ~90s after boot, then every 24h (sharing poller spacing/backoff), plus manual `update_check` (rate-limited to once per 30s).
  - Stage a compatible update when the console is **idle** (no game running/launching, game install or dev push). Reserve space on `/data` for the staged archive, the root verifier’s private copy, and an additional 1 GiB.
    1. Stream bundle to `/data/updater/staging/` with HTTP Range resume (cancelling cleanly if a game launches or `/data` free space drops low).
    2. Verify bundle signature + SHA-256 on disk without touching the inactive slot (**preserving the previous release in the inactive slot so `"Roll back to vX.Y.Z"` stays intact until the user explicitly chooses to install the new update**).
    3. Transition to `state="ready"` and notify RoomGlass.
- **Apply trigger (`update_apply` on `couchmix.sock`)**:
  - Refuse if busy with a game install or dev push (`error: "install_in_progress"`).
  - If a game is running or suspended: cleanly quit it via supervisor's quit-with-save path and wait for exit first.
  - Record `pre_boot_hw` baseline, invoke the root updater to verify and flash the staged bundle into the inactive slot (streaming install progress to RoomGlass while showing `"Installing update — don't unplug..."`, ~1–2 min), sync `/data/system/wifi-country` into the inactive slot's boot config, delete the staged bundle from `/data/updater/staging/`, set the one-shot boot flag, and call `systemctl reboot`.
- **Socket protocol (`couchmix.sock`)**:
  - Broadcast event `{"event": "system_update", "update": { ... }}` with `eligible`, `reason`, `board`, `active_slot`, `channel`, `current_version`, `state` (`idle|checking|up_to_date|downloading|installing|ready|rebooting|verifying|error`), `available`, `progress`, `error`, `last_checked`, `rollback`, `rollback_target` (`null | {"version": "0.1.0", "slot": "A"}` when the inactive slot holds a valid previous release).
  - Commands: `update_status`, `update_check`, `update_apply`, `update_cancel`, `update_set_channel`, `update_ack_rollback`, `update_rollback`.

### 7.2 RoomGlass UX (`Settings → Updates`)
Carry over the Settings UX from `Settings.qml`, `Dialog.qml`, `Picker.qml`, and `Toast.qml`:
1. **New Settings section: `Updates`** (placed in `SECTIONS` right above `About`):
   - Left rail detail text: `"Ready to install"` when `state == "ready"`.
   - Primary group:
     - `idle` / `up_to_date` → `"Check for updates"` (`"Up to date · v0.1.0"` + last-checked time).
     - `downloading` / `installing` → progress `bar` row (`"Downloading v0.2.0..."` / `"Preparing v0.2.0..."`) + `"Cancel"`.
     - `ready` → `"Update to v0.2.0 & Reboot"` action (pressing A opens confirmation dialog) + release notes in group note.
     - `!eligible` → muted note (`"Updates are managed externally on this development console."` for `dev_console`; `"Updates are off while this console runs code deployed from a computer. Turn off system access in Developer mode to get updates again."` for `dev_override`).
   - Channel group: `"Update channel"` picker (`"Stable"` / `"Beta"`), separate from Storage's game Pre-releases picker.
   - Rollback group (when `rollback_target` is present): `"Roll back to v0.1.0"` action (opens confirmation dialog, flips boot slot back and reboots offline with zero download).
   - Rollback banner (when `rollback` is present and `!seen`): coral warning note (`"Update to v0.2.0 failed and was rolled back to v0.1.0."`) + one-time startup toast; dismissed via `update_ack_rollback`.
2. **Blocking overlay**: Non-dismissable `"Installing update — don't unplug..."` (with progress bar) during `installing`, `"Rebooting to update..."` during `rebooting`, and `"Finishing update..."` during the post-boot 15s `verifying` soak.
3. **Confirmation Dialog before Reboot**:
   - No game open: `"Update to v0.2.0? Your console will reboot."` (`Update & Reboot` / `Cancel`).
   - Game open/suspended: `"Update to v0.2.0? <Game Name> will close and save before rebooting."` (`Close game & Update` / `Cancel`).
   - Game install/dev push active: toast `"Wait for game downloads to finish before updating."`
4. **Subtle notification**: When background staging finishes (`state` enters `"ready"`), show a single non-intrusive toast (`"Couchmix v0.2.0 is ready to install in Settings."`) once per version while in the launcher—never over a running game.
5. **About section**: Display `"Version"` (`v0.2.0`) and `"System slot"` (`Slot A` / `Slot B`) alongside existing facts.

---

## 8. CI Pipeline, Verification & Testing

### 8.1 Image & OTA Build Pipeline (`.github/workflows/images.yml`, `release.yml`, `dev/build-release.py`)
1. `image/build.sh --board <pi5|rock5c>` outputs both:
   - Full flashable A/B SD/eMMC image (`couchmix-launcher-<board>-<date>-<rev>.img.xz` + `.sha256`), and
   - Board OTA slot bundle (`couchmix-ota-<board>-<version>.tar.zst` + `manifest.json` + `.sig`).
2. **Weekly `images.yml` snapshots (`images-*` prereleases)** continue publishing `.img.xz` + `.sha256` for `couchmix flash` and do **not** publish signed OTA manifests (ensuring they never leak into `Beta`).
3. **Protected `v*` tag releases (`release.yml`)**:
   - Sign per-board OTA manifests/bundles using `COUCHMIX_UPDATE_SIGNING_KEY` from the protected `release` environment (failing if placeholder keys exist in `image/update-keys/`).
   - Candidate/PR runs sign with an ephemeral test key.
   - `dev/build-release.py --publish` publishes dev kit + `.img.xz` + signed per-board OTA bundles/manifests and verifies all SHA-256 digests via `verify_downloads()`.

### 8.2 Automated Tests (`./test`, `image/check/check_rootfs.py`, `image/test-firstboot.sh`)
- **`image/check/check_rootfs.py`**:
  - Verify GPT partition table (6 partitions on `pi5`, 4 partitions + intact raw U-Boot sectors 64..32767 on `rock5c`), `couchmix-boot.txt` ONLY on `COUCHMIX` (p1), zeroed inactive slot(s), `LAYOUT=ab` + `VERSION=` in `/etc/couchmix-release`, `/opt/couchmix/` code + `/usr/lib/systemd/user/` units + root-owned `/etc/couchmix/update-keys/`, per-board `ldd` checks on `/opt/couchmix/lib/*`, and all `/data` bind-mount / fstab wiring.
- **`image/test-firstboot.sh` & slot-switch container test**:
  - Verify first-boot `/data` partition expansion, persistent `/data/system/console-id` + SSH host keys + Wi-Fi/BT/devmode/timezone/timesync/regdom state creation, and the **empirical state-write audit** (no unexpected writes outside `/data`).
  - Simulate a full slot switch (`ROOT_A` → `ROOT_B` sharing `/data`) and assert **zero loss** of `console_id`, SSH host keys, paired controllers, Wi-Fi configs, timezone, clock, Wi-Fi country, developer mode / system access, profiles, games, and saves.
  - Verify `/data` backward-compatibility (Slot B touches DB/settings, rolls back to Slot A → Slot A boots and runs cleanly).
  - *Scope note*: Container CI verifies updater logic, signature checks, state preservation, and fake/loopback slot switching, **not** real Pi EEPROM / ROCK 5C U-Boot bootloader fallback. Real slot-switching fallback must be verified on physical `pi5` and `rock5c` hardware for each release (manually by the owner before tagging, or automated later on the shared hardware).
- **`console/tests/test_update_apply.py`**:
  - Signature verification inside `couchmix-updater-root` (OpenSSH `ssh-keygen -Y verify`; active key, recovery key, tampered manifest/bundle, wrong namespace, untrusted key, placeholder-key release blocker, wrong board).
  - Root helper policy and write path: refuses a wrong-board or not-strictly-newer manifest even when asked directly; a bundle swapped or altered after staging leaves the slot marked invalid with no trial flag set; the root pointer (`cmdline.txt` on `pi5`; `armbianEnv.txt` and `fstab` on `rock5c`) names the slot that was written, for both A and B.
  - A failed trial boot leaves its journal at `/data/updater/failed-boot.journal`.
  - Post-boot `healthcheck.py` auto-commit soak pass → `couchmix-updater-root confirm` + cancel deadline + `state="idle"` + `rollback_target` recorded; soak fail (non-zero exit, timeout, service restart, `frames_swapped == 0` when `drm_connected` was true, or regression vs `pre_boot_hw` on BT HCI / Wi-Fi / DRM / HDMI audio) → `couchmix-updater-root mark-bad` + fallback reboot; no false rollback when `pre_boot_hw` lacked HDMI audio (speakerless monitor); fallback detection on Slot A → `state="rolled_back"`.
  - Early-boot deadline unit (`couchmix-update-deadline.service`), `emergency.service` reboot override, and `couchmix-reboot@` pending-boot reboot trigger.
  - Manual rollback via `update_rollback` (flips boot pointer to valid inactive slot and reboots).
- **`dev/tests/` (`couchmix flash --repair`)**: writes only the system slots and resets the boot pointer; leaves `DATA` byte-identical; refuses a card without the A/B layout; rejects a bad signature and a wrong-board bundle; rewrites the per-slot root pointer; repairs to a named version and to the latest stable by default.
- **`console/tests/test_updater.py`**:
  - Newest-to-oldest release walk against signed manifest `version`, `Stable` vs `Beta`, strict rejection of weekly `images-*` prereleases without signed `stable`/`beta` manifests, `Beta → Stable` non-downgrade behavior, untagged `-dev.N` forward sorting, `min_from_version`, unknown `schema`, `failed_version` skip.
  - Eligibility guards (`devmode-setup-sh`, non-A/B install, active `/data/dev-override/`) and busy guards (no background download/flash while game running or `library.installing` / `dev-locks` active; blocks game launch during `verifying`).
- **`launcher/tests/test_updates_ui.py`**: Headless Qt tests for `Settings → Updates` across all states, `Stable`/`Beta` picker, `"Update & Reboot"` and `"Roll back to vX.Y.Z"` dialogs, `"Finishing update..."` overlay, rollback banner/toast, and `About` version + active slot.

---

## 9. Milestone / PR Order

1. **Milestone 1 (PR 0) — Pi 5 & ROCK 5C Bootloader & Partition Spike**:
   - Prove GPT A/B + `/data` layouts using `PARTLABEL` addressing (`COUCHMIX`, `BOOT_A`, `BOOT_B`, `ROOT_A`, `ROOT_B`, `DATA`), `couchmix prepare-card` on p1, Pi 5 EEPROM `tryboot` automatic fallback (including FAT confirm power-cut test), and ROCK 5C Armbian vendor `u-boot.itb` (`fatrm`/`fatwrite` `default.env` + `try.env` or raw `BOOTCTRL` `mmc write`) automatic fallback on real `pi5` and `rock5c` hardware (claim the Pi per `CLAUDE.md`). Confirm fixed slot size (4 GiB vs. 5 GiB).
2. **Milestone 2 (PR 1) — A/B Image Builder, `/opt/couchmix` Move & Persistent `/data` Split**:
   - Move Couchmix runtime to `/opt/couchmix/` and `/usr/lib/systemd/user/`, add `/data/dev-override/` developer-mode deploy parity (updates off while it is active), add `zstd` to `PKGS_CONSOLE`, wire full `/data` persistent state split (including `/data/system/console-id`, `timesync`, `devhelper.py` boot re-materialization, and `couchmix-wifi-country` persistence), update `image/inside.sh`, `image/customize.sh`, `image/firstboot/couchmix-firstboot`, `deploy.sh`, `image/check/check_rootfs.py`, and `image/test-firstboot.sh` (including the empirical `/` write audit and slot-switch state-preservation test).
3. **Milestone 3 (PR 2) — Root Helper (`couchmix-updater-root`), Local CLI, Boot Deadline, Health Check & Card Rollback**:
   - Build `/usr/local/libexec/couchmix-updater-root` + polkit rules + `image/update-keys/update-signers` (OpenSSH Ed25519 placeholders + release blocker), `.tar.zst` bundle builder + local SSH install CLI, `panic=10` + `emergency.service` reboot + `couchmix-update-deadline.service`, `couchmix-launcher.ready` (gated on `frameSwapped >= 1`), hardware-baseline `console/updater/healthcheck.py` (auto-commit on pass; regression check against `pre_boot_hw`), `couchmix-update-confirm.service`, `couchmix-reboot@.service` pending-boot hook, `couchmix flash --repair` (confirming per-partition writes on macOS, Windows and Linux first), and `test_update_apply.py`. The root helper hashes while writing, enforces board and strictly-newer version, rewrites the per-slot root pointer, and saves a failed boot's journal to `/data`. Verify real broken-slot fallback, repair with both slots broken, and owner pulled-power tests (mid-flash, mid-boot, mid-confirm) on both `pi5` and `rock5c`.
4. **Milestone 4 (PR 3) — CI Release Pipeline & Signed OTA Publishing**:
   - Update `.github/workflows/release.yml`, `images.yml`, and `dev/build-release.py` to produce and publish signed per-board OTA bundles/manifests on `v*` tags (using the protected `release` environment, keeping weekly `images-*` snapshots separate), with container upgrade/rollback logic checks plus documented per-release hardware verification on `pi5` and `rock5c`.
5. **Milestone 5 (PR 4) — Supervisor Update Service (`console/updater/`), Background Download & RoomGlass UI**:
   - Wire `UpdateService` into `couchmix-supervisor` reusing `console/library/github.py`, implement `Stable`/`Beta` release walk, idle background download + verification (flashing inactive slot only on user confirm so `rollback_target` stays intact), and `update_rollback`, add `Settings → Updates` UI (including `"Roll back to vX.Y.Z"`), confirmation dialogs, `"Installing update — don't unplug..."` / `"Finishing update..."` overlays, rollback banner/toast, `About` version + active slot, `test_updater.py`, and `test_updates_ui.py`.
