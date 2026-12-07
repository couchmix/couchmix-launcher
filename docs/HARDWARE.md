# x86 mini PC hardware

Couchmix targets a 64-bit UEFI PC connected to a TV over HDMI or DisplayPort. The wo-we H7 is the AMD reference machine. The tiers below describe what the image is built to run. The [physical validation record](#physical-validation) tracks which models have actually completed the TV and game tests.

## Graphics support

| Tier | Hardware | Image drivers and expected experience |
| --- | --- | --- |
| 1 · Supported target | AMD integrated or discrete GCN 3+, Vega and RDNA through RDNA 3.5, including Ryzen mini PCs | `amdgpu`, Mesa RADV, radeonsi and Mesa VA-API. Target is a 1080p60 console with labwc, nested gamescope, local games and Steam/Proton. |
| 1 · Supported target | Intel Gen11, Gen12, Xe and Xe2, including Ice Lake, Jasper Lake, Tiger Lake, Alder Lake-N (N95/N100/N305), Raptor Lake, Meteor Lake, Lunar Lake and Arc | `i915` or `xe`, Mesa ANV, iris and Intel iHD VA-API. Low-power N-series machines target lighter 2D and 3D games at 720p–1080p. Verify GPU and audio support on the actual model. |
| 2 · Limited | Intel Gen9–9.5, including Skylake, Gemini Lake and Comet Lake | `i915`, ANV and iris. Local games and lighter Proton games are the target. GPU headroom and Direct3D 12 features vary. |
| 2 · Degraded | Intel Gen7.5–8, including Haswell and Broadwell | `i915`, Mesa HasVK and crocus/iris. Try local OpenGL games. Read the measured Vulkan version in About. Nested gamescope and modern Proton are outside the support target for this tier. |
| 2 · Conditional | AMD or Intel integrated graphics plus an NVIDIA GPU | Use an output physically wired to the integrated GPU. Verify the DRM connector, renderer and nested game on that port. A second GPU or a working desktop alone does not establish game support. |
| Unsupported | NVIDIA (proprietary or nouveau/NVK), legacy AMD GCN 1–2 or older and the `radeon` driver, Intel Gen7 or older, software rendering, virtual GPUs | Use a supported physical GPU for play. KVM with software rendering is used for development and image acceptance. A machine that can start the graphical session can show diagnostics and run from USB. |

Couchmix checks hardware Vulkan 1.3 as the baseline for the Proton stack targeted here (including DXVK 2.x). An API version alone cannot establish that a particular game, DXVK release or VKD3D-Proton feature works. Capture the driver version, Proton version and title during validation. [DXVK driver requirements](https://github.com/doitsujin/dxvk/wiki/Driver-support) · [VKD3D-Proton requirements](https://github.com/HansKristian-Work/vkd3d-proton#drivers)

## Before installing

- Select the **64-bit UEFI** USB boot entry. Legacy BIOS, 32-bit UEFI and non-x86_64 CPUs cannot boot this image. For Secure Boot, enable the Microsoft third-party UEFI CA in firmware. Debian supplies signed shim, GRUB and kernel packages. The installer writes the Debian loader and the standard `EFI/BOOT/BOOTX64.EFI` fallback for firmware that cannot save a boot entry.
- Plan for **8 GiB or more of usable RAM** for Steam/Proton. The report uses Linux `MemTotal` after firmware and graphics reservations. Below 8192 MiB it warns of limited memory. Below 4096 MiB it reports the configuration as unsupported.
- Use an internal **NVMe or SATA/ATA SSD**. The test installation uses a 20 GiB disk. Actual minimum space comes from the image. Allow 128 GiB or more for a Steam library. Only an unmounted, writable internal disk is eligible when booted from USB. Internal eMMC, SD and external USB drives are excluded as installation targets.
- If the SSD is missing, check the firmware’s storage configuration. Standard NVMe/AHCI exposes the drive directly. Intel RST/RAID can hide it even on systems with the VMD driver. Preserve any existing OS’s storage configuration and data before changing firmware settings. **Try from USB** lets you check the graphics, TV audio and controller before erasing a disk.
- Plug the TV into the supported GPU, using HDMI, DP or a USB-C adapter that carries video and audio. Test 1080p at 60 Hz. At a 4K output mode Couchmix scales the interface 2×. Use Ethernet or supported Wi-Fi (Intel, MediaTek, Realtek, Qualcomm Atheros or Broadcom/Cypress). USB controllers work on Ethernet-only PCs without a Bluetooth adapter. Wireless pads require working Bluetooth.
- The default name is `couchmix-h7.local` on AMD and Intel. Use the name and address in **Settings → About** or run `couchmix find` if mDNS assigns a different name.

## Drivers, firmware and licensing

| Debian component | What the image uses |
| --- | --- |
| `main` | Linux, Mesa Vulkan and OpenGL for amd64 and i386, Mesa VA-API, the free Intel media VA driver, labwc, PipeWire, WirePlumber, ALSA UCM/topologies, BlueZ, NetworkManager and Qt 6/PySide6 modules. [Intel media driver](https://packages.debian.org/trixie/intel-media-va-driver) |
| `contrib` | Steam’s Debian bootstrapper and gamescope from Trixie backports. The player consents before the Steam client downloads. The build checks for client binaries, account files and branding before publishing the image. [Steam installer](https://packages.debian.org/trixie/steam-installer) · [gamescope](https://packages.debian.org/trixie-backports/gamescope) |
| `non-free-firmware` | AMD and Intel CPU microcode, GPU firmware, Intel signed SOF and older SST audio firmware, plus Wi-Fi/Bluetooth device firmware. The image carries firmware as Debian packages. Redistribution terms vary by file and are recorded in each package’s `/usr/share/doc/<package>/copyright`. [Intel SOF](https://packages.debian.org/trixie/firmware-sof-signed) |
| `non-free` | Disabled in the image’s APT sources. The image builds without this component. |

The image explicitly installs firmware and UCM/topology files because it omits APT recommendations. The Intel SST firmware adds about 4.3 MiB installed for older audio DSPs. Broadcom/Cypress firmware adds about 18 MiB for systems using brcmfmac. Mesa’s AMD and Intel Vulkan manifests are shared on Trixie. Each architecture needs its matching driver libraries.

The package audit for this build counted 737 installed packages from `main`, two from `contrib`, 13 from `non-free-firmware` and zero from `non-free`. Driver and firmware versions can be checked on a console with `dpkg-query -W linux-image-amd64 mesa-vulkan-drivers firmware-intel-graphics firmware-sof-signed`.

**NVIDIA is outside the image’s support policy.** Debian’s proprietary userspace comes from `non-free`, including 32-bit libraries required by Steam. Either DKMS module variant adds a kernel build and signing dependency. Secure Boot with locally signed modules requires trusting a machine-specific key, usually through an interactive MOK enrollment. Couchmix’s game sandbox exposes DRM devices. NVIDIA’s proprietary stack additionally requires NVIDIA device nodes. The Trixie 550 driver also predates NVIDIA’s later Wayland explicit-sync work, which matters for Xwayland and a nested compositor. [Debian NVIDIA driver](https://packages.debian.org/trixie/nvidia-driver) · [Debian Secure Boot](https://wiki.debian.org/SecureBoot)

Mesa can enumerate NVIDIA GPUs through NVK. Some generations have clock-management limitations, and newer GPUs need GSP firmware. The image omits the dedicated NVIDIA firmware package and the proprietary driver. Couchmix has no validated NVIDIA gamescope/Proton path. [Mesa NVK](https://docs.mesa3d.org/drivers/nvk.html) · [Debian nouveau firmware](https://packages.debian.org/trixie/firmware-nvidia-graphics)

## Troubleshooting

Open **Settings → About** for the graphics stack and the highest-priority warning from this boot. The live USB installer shows a warning before installation, with both install and trial choices available. From a paired computer, run the following on an idle console. The diagnostic opens a short gamescope test window. The JSON report includes the PCI GPUs, connected ports, kernel drivers, API versions, firmware messages and individual check results. A failed check returns exit status 1 and still produces the report.

```sh
ssh couchmix@couchmix-h7.local couchmix-hw-check
ssh couchmix@couchmix-h7.local couchmix-hw-check --json > hardware.json
```

| Diagnostic code | What to do |
| --- | --- |
| `nvidia_unsupported` | Move the TV cable to a port wired to AMD or Intel graphics and enable the iGPU in firmware. An NVIDIA-only PC needs a different GPU for supported play. |
| `hybrid_nvidia_ignored`, `hybrid_output_unknown` | With the TV on the iGPU the NVIDIA note is informational. If its port is unknown, turn the TV on, check the PC’s port wiring and rerun the diagnostic. |
| `legacy_amd_radeon` | Use a supported `amdgpu` or Intel GPU. |
| `no_hardware_gpu`, `software_gpu` | Inspect the render node, driver and missing firmware in the report. Check whether `nomodeset` is on the kernel command line or the iGPU is disabled in firmware. llvmpipe/lavapipe indicate CPU rendering. |
| `graphics_probe_unavailable` | The driver or helper could not return capabilities. Check the installed console runner and rerun the command in the console user’s session. PCI and firmware information remains available. |
| `hardware_info_unavailable`, `vulkan_unattributed` | Rerun the CLI to refresh hardware information. On a multi-GPU PC an older runner may see Vulkan without identifying which card supports it. Update the runner, system service and CLI together with `console/pi/deploy.sh user@host` on a development console. |
| `vulkan_unavailable`, `vulkan_too_old` | Verify the Mesa ICD for this GPU and its i386 library. Where only GL or Vulkan below 1.3 is available, try a local OpenGL game. Choose a newer GPU for the target Proton stack. |
| `low_memory` | Check usable RAM and the firmware’s reserved graphics memory. Use 8 GiB or more of usable RAM for Steam/Proton. |
| `not_uefi`, `unsupported_arch` | Select 64-bit UEFI boot on an x86_64 PC. If the signed USB never reaches the launcher, check the firmware boot menu and third-party CA setting directly. |

For missing TV sound, power on the TV, reconnect it, inspect `wpctl status` and save a `pw-dump` from that session. On Intel, check for SOF firmware, ALSA topology and UCM files. For a missing radio, compare the exact blob named in the kernel log to the firmware package in the report. A missing optional blob can coexist with working hardware. Ethernet is sufficient for a network pass.

## Physical validation

| Machine | Secure Boot, USB and SSD boot | Display and audio | Pads and network | Local games, Steam and Proton | FPS, frametime, memory, temperature |
| --- | --- | --- | --- | --- | --- |
| wo-we H7 (AMD reference) | Pending | Pending | Pending | Pending | Pending |
| Intel mini PC (N100/Alder Lake-N or Core/Ultra NUC) | Pending | Pending | Pending | Pending | Pending |
| NVIDIA or hybrid PC (diagnostic coverage) | Pending | Pending port and warning checks | — | Outside NVIDIA support target | — |

For each run, record date, image revision or SHA-256, exact model/CPU/GPU, kernel/Mesa, RAM, storage, TV model and port, controller and game versions. Attach the JSON diagnostic and mark each check pass, fail (with symptom), or untested. The automated image and KVM checks use virtual hardware. A physical result requires an on-device run.

1. **Boot and install.** Boot the USB with enforcement enabled and run `mokutil --sb-state`. Exercise **Try from USB**. On a spare internal SSD designated for erasure, select the identified disk, complete installation, remove the USB and reboot. Verify enforcement again.
2. **Display and audio.** Confirm the launcher selects 1080p60 where offered and scales 2× when running at 4K. Hotplug the TV, try a mode, and exercise screen off/on through Settings or wlopm. Check the physical scanout, HDMI and DP-to-HDMI audio, the volume tick and mute. On Intel record the SOF/UCM or HDA sink and which physical port produced sound. On hybrid hardware repeat the diagnostic with the display attached to each GPU.
3. **Input and network.** Pair a Bluetooth pad, test a USB pad and check physical pad/hidraw isolation in the CLI report. Check one action per press with Steam running, then Home and Resume. Test Ethernet and Wi-Fi individually, mDNS discovery and developer pairing from a laptop.
4. **Local games.** On an idle paired console run `image/check-games.py user@host` for Star Haul, LÖVE development, Godot PNG import, input, shared game data and scope stats. Also launch an HTML game in Cog/WPE and confirm it renders and accepts input. Run a local title with Steam closed (default nested Wayland backend), then with Steam open (gamescope SDL backend).
5. **Steam and Proton.** Follow the TV checklist for the consent download, QR sign-in, one native game and one Windows-only Proton game. Check focus on Home/Resume and listen for hidden-client audio. With the Windows game running, use `ssh user@host 'python3 - --live' < image/check-steam-setup.py`. [Full Steam verification procedure](../image/README.md#amd-and-intel-checks-on-the-tv)
6. **Performance.** Play the same scene for the same interval on each PC. Record title, resolution, settings, Steam/Proton version and elapsed play time. Sample `couchmix stats --once --json` during play for FPS, frametime and game-scope memory. Record CPU temperature in About. Where a frame metric is unavailable, record that explicitly. Include a lighter local title and a representative Proton title.

## Automated verification

The issue #19 verification run passed all eight repository suites, the rootfs audit, and the Secure Boot USB-to-NVMe install and game smoke test. A second KVM run successfully booted the signed fallback loader with firmware boot-entry writes disabled. The installed CLI reported unsupported virtual graphics and returned exit status 1 as expected.

Both images were built from the same Trixie package archive. The rootfs measurement includes the factory snapshot. The expanded disk fits the 16 GiB USB and 20 GiB NVMe used by the install test.

| Image | Uncompressed rootfs | GPT image | Compressed download |
| --- | ---: | ---: | ---: |
| H7 baseline at `8a0107c3f3de` | 2.18 GiB | 3.62 GiB | 745 MiB |
| AMD and Intel image | 2.42 GiB | 3.91 GiB | 830 MiB |

Run the following from a checkout. The image build checks the assembled rootfs, and the offline audit inspects the published artifact. The KVM run boots with enrolled OVMF keys, installs to disposable NVMe, detaches the USB and runs the game and controller smoke test. See the [image builder guide](../image/README.md) for dependencies and artifact paths.

```sh
./test
image/build.sh
image=path/to/couchmix-launcher-x86_64.img.xz   # use the path printed by the build
image/check-rootfs.sh "$image"
COUCHMIX_CHECK_GAMES=1 image/test-install.sh "$image"
```
