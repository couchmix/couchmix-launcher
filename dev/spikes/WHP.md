# Windows Hypervisor Platform verification on x64

Windows x64 is the supported Windows host for Couchmix. The following results were recorded with microsandbox v0.8.4 on December 1–2, 2026. The ARM64 rows document exploratory checks from the earlier development matrix.

| Environment | Host virtualization | Couchmix bind and loopback on 5901 | InitHandoff / Managed shutdown receipts |
| --- | --- | --- | --- |
| Halo x64, QEMU with a Debian x64 guest | **Pass.** The guest booted with Secure Boot, saw AMD SVM and nested paging, and ran a second guest through KVM. | Requires Windows WHP | Requires Windows WHP |
| Historical ROCK 5C ARM64 nested-Windows preflight | Linux KVM created a VM. The kernel lacked guest EL2 for nested WHP. | No Windows guest ran | No Windows guest ran |
| Halo, Windows 11 Enterprise Evaluation x64 | WHP enabled, native API created a partition, doctor ready | Passed ordinary detached creation | Passed in 3.380 s / 0.240 s |
| Windows Server 2025 x64 hosted runner | WHP enabled, API present, pinned installer and doctor passed | Passed using a foreground sandbox owner | Passed in 3.459 s / 0.290 s |
| Historical Windows 11 Enterprise ARM64 hosted runner | Cobalt 100, firmware virtualization disabled. WHP API reported absent and doctor failed. | No guest ran | No guest ran |

## Cold launch with the release kit

On Windows 11 x64 build 26300, the installed CLI waited for the launcher's first mapped Wayland frame on three independent boots. Each boot created a new simulator and empty ext4 volume. Immediately after `couchmix up --target sim --no-open` returned, `couchmix check --target sim --json` ran the same unmodified Windows-generated SDL3 starter. Each cart reached its first frame within 15 seconds, stayed alive past three seconds, paused and resumed on Home, and exited on SIGTERM. The renderer and deadline used their release settings.

| Fresh volume | Console boot to ready | First frame, client | First frame, supervisor | Game exit after SIGTERM |
| --- | ---: | ---: | ---: | ---: |
| 1 | 32.258 s | 7.2535 s | 7.1724 s | 0.308 s |
| 2 | 29.061 s | 7.2360 s | 7.1404 s | 0.384 s |
| 3 | 30.269 s | 7.3370 s | 7.3005 s | 0.436 s |

Edge rendered the live probe cart at 1920×1080 and scheduled 33,120 stereo WebAudio frames. The 440 Hz test tone measured 434.78 Hz. With the cart running, `couchmix down` took 3.253 seconds. After restart the same volume contained the 149-frame save with SHA-256 `812024241f0802912981024bef13e77e8590541df9e0fb476ceb154d28c66876`. The supervisor recorded a normal quit and completed save sync. All three test simulators and volumes were removed. The retained Windows disk passed its offline integrity check.

The installed CLI matched SHA-256 `a1ef2aec53cd6b4a8eab61a7c1a097c36cbcdc09e9712146f22e73e5e9cde33c`. It selected Linux amd64 manifest `sha256:06580552a18f0067577a76c60bab642ec49c199d746fdeff27c4d7e7da90daf2` from OCI index `sha256:9050f0330315bc3debb0f75ae72137e41f9a39075f241420799174766e8acbc8`. [Downloadable release rehearsal](https://github.com/couchmix/couchmix-launcher/actions/runs/46934638970)

The final downloadable kit from source `fed7338a` passed a separate single cold trial on the same Windows 11 x64 VM. The installed zipapp matched SHA-256 `911942b7f8b0f8184cc79cec567e421529e1b73f0e26f44a04a93d0b3344e6cf` and selected amd64 manifest `sha256:0a584da8a6b972898fa8f6e1df18e038f44044f0f3c3e3648afa8ec88a399220` from index `sha256:6855bd7e69c567445a88c0062e51dad3820afe304e6f31b33a22341ab1f03f2f`. From an empty volume, `up` took 27.631 s. The unmodified SDL3 starter passed `check` in 13.848 s, with first frame at 8.9139 s on the client and 8.8086 s in the guest, working Home pause/resume and a 0.288 s SIGTERM exit. Edge displayed the 1920×1080 probe cart and scheduled 27,840 stereo WebAudio frames. Stopping the live probe took 3.014 s. After restart, the same volume held the 132-frame save with SHA-256 `ee3ad8718888d793ca7bf66f1409a8efbf4fa079734fa6725d61fa4bab19ad84` and the supervisor recorded a normal quit and completed save sync. Cleanup removed the simulator and volume, and the retained Windows disk passed its offline integrity check. [Final downloadable host-fix kit](https://github.com/couchmix/couchmix-launcher/actions/runs/46936243235)

## Windows SDK rebuild and distribution acceptance

On Windows 11 x64, the release installer installed a zipapp built locally from rehearsal source `fed7338a` with the previously verified SDK and console pins. Its SHA-256 was `b464701c4de3641beec2f8c0476cbbc7cd70c5514762f6f396a1f003119b3701`. Two ordinary `couchmix build --bundle-from` invocations read a regular `libextra.so.1` from `Données externes 依存`. Changing the external library implementation changed the bundled SHA-256 from `d4286015768397ecb083ef390896db40ad7405eb06ff6b4d708dfc7d7b06efdb` to `6543de446b0b41a0193ea2f345936abf15797c589d6ec5718aa9f1268169c5eb`. The game's executable retained both its digest and modification time. Static validation reported the same SONAME, and the shipping cart contained the new library bytes.

The manifest used `./Front%20cover.png?revision=2` and `./Caf%C3%A9%20chapters/./Two%20maps.pck#two`. `couchmix pack` copied the decoded cover beside the archive. A loopback client followed the live `couchmix serve` catalog and fetched byte-identical cover and content-pack files. After `couchmix push` of the prepacked cart, the simulator's cover matched the source SHA-256 `1880a47bab62b28c990e8ff013152274d20f530b6955363e09f107a9b5d7d805`. The test removed its listener, simulator and state volume. [Rehearsal source](https://github.com/couchmix/couchmix-launcher/commit/fed7338a2b78cea93d056c08f47212faeadd62da)

## Native Windows CI

The private runner matrix verified the official v0.8.4 installer checksum and the installed executable. Windows Server 2025 x64 build 26100 had the optional feature enabled and the WHP API reported a hypervisor. In the historical Windows 11 Enterprise ARM64 test, the build 26200 Cobalt 100 host reported firmware virtualization disabled. Enabling `HypervisorPlatform` succeeded with `RestartNeeded=True`. In that boot the WHP API still reported `present=0` and `msb doctor` reported an unavailable hypervisor. Each hosted job starts a fresh VM. GitHub describes nested virtualization on these runners as experimental. [x64 job](https://github.com/couchmix/couchmix-launcher/actions/runs/46914003038/job/143576827409) · [Historical ARM64 job](https://github.com/couchmix/couchmix-launcher/actions/runs/46914003038/job/143576828013) · [GitHub hosted-runner limitations](https://docs.github.com/en/actions/concepts/runners/github-hosted-runners#preinstalled-software-for-github-owned-images)

On x64, detached `msb create` returned Windows error 5 before guest startup in two jobs, including with the default user-profile storage. The trace showed the verified OCI image pull, database insertion and runtime path resolution. The v0.8.4 Windows detached launcher requests `CREATE_BREAKAWAY_FROM_JOB`. The foreground command keeps the VM in the CI job's process tree, and both probes passed there. The HTTP token came from the Windows bind and the Windows listener was restricted to 127.0.0.1:5901. Direct `msb stop -t 30` took 3.459 seconds and recovered both the immediate SIGTERM receipt and the save fsynced three seconds later. The managed job saved before `msb stop`, which took 0.290 seconds. Cleanup passed in both cases. [Detached create diagnostics](https://github.com/couchmix/couchmix-launcher/actions/runs/46913001825/job/143573255634) · [v0.8.4 process creation](https://github.com/superradcompany/microsandbox/blob/v0.8.4/sdk/rust/lib/runtime/spawn.rs#L673-L679)

Run `./dev/tests/m0-windows.ps1 -Mode Both -Attached` from PowerShell 7 on Windows x64 to reproduce the passing configuration. The test starts this command in the background as an ordinary child of PowerShell and keeps that owner alive through `msb stop`. Its bind directory contains the test's `init.py`, `probe.py` and token.

```powershell
$image = 'docker.io/library/python@sha256:9ef1a599f863231c3d91e941389bfdc4a2d6070557243d54df1a4e57015b960e'
msb run --name $name --mount-dir "${stateDir}:/probe" -p '127.0.0.1:5901:5901' `
  --init /usr/local/bin/python3 --init-arg /probe/init.py --entrypoint /bin/sh $image `
  -- -c 'echo ready > /probe/owner-ready; exec sleep 300'
```

## Reproduce the Halo preflight

Run from the repository root on Halo. The script uses rootless Podman, curl and the passed-through `/dev/kvm`. It verifies the Debian disk against the pinned SHA-512 and runs QEMU from the immutable AMD64 manifest of `dockurr/windows:6.06`. The Windows installer is never launched by this preflight. [Windows VM image release](https://github.com/dockur/windows/releases/tag/v6.06) · [Debian disk checksums](https://cloud.debian.org/images/cloud/trixie/20261130-2678/SHA512SUMS)

```sh
dev/spikes/whp-host.sh
```

The Ryzen AI MAX+ 395 host reported KVM API 12. `KVM_CREATE_VM` succeeded. `KVM_GET_SUPPORTED_CPUID` reported SVM and nested paging, and `/sys/module/kvm_amd/parameters/nested` was `1`. Inside the OCI container, QEMU reported `11.1.1 (qemu-windows 11.2.23)`. It used a Q35 machine, host CPU with AMD SVM, SMM, Microsoft-keyed OVMF, emulated TPM 2.0 and a virtio-SCSI disk. The Windows-tested configuration uses 8 GiB RAM and four vCPUs.

The first guest opened its own `/dev/kvm`, created a VM and a vCPU, installed a page at the x86 reset vector and ran that vCPU. The nested vCPU wrote the expected byte to an I/O port. The serial console recorded the following lines.

```text
secureboot: Secure boot enabled
Guest: 6.12.118+deb13-cloud-amd64 #1 SMP PREEMPT_DYNAMIC Debian 6.12.118-1 (2026-11-20) x86_64
SVM=True NPT=True
WHP-PREFLIGHT-L2-PASS KVM_EXIT_IO port=0xe9 byte=42
```

The first Podman pull in the normal store failed to represent GID 65534 on `/run/dnsmasq`. The reproduction uses a private VFS store with `vfs.ignore_chown_errors=true`. Allow about 7 GiB under `~/.cache/couchmix-whp-preflight`, including the 328 MiB Debian disk. Each run gets a separate copy-on-write guest disk, TPM state, UEFI variables and serial log. The tested run used 18 MiB beyond the shared cache. Podman runs with `--network none`. QEMU offers isolated guest DHCP with `restrict=on`. The command publishes zero host ports.

## Local Windows testing on Halo

The Microsoft Evaluation Center supplied the English x64 Windows 11 Enterprise Evaluation 26H2 ISO. All 8,225,329,152 bytes matched Microsoft's SHA-256, `bc3f24086ebadc94489066b5ad78089e2cf5c3491e90e790bb81a2b199c10e38`. Windows Setup installed build 26300 on a private 128 GiB sparse disk. Windows PowerShell enabled `HypervisorPlatform` and requested a reboot. The outer browser console listened only on Halo's loopback port 8006. [Microsoft evaluation download](https://www.microsoft.com/en-us/evalcenter/download-windows-11-enterprise) · [Official ISO checksums](https://support.microsoft.com/en-us/servicing/os/windows/docs/2026/09/verify-the-authenticity-of-a-windows-11-enterprise-evaluation-iso-file)

The initial `hv_passthrough` configuration stalled in Windows Boot Manager after WHP enablement. Cold-booting the installed disk with `-cpu host,kvm=off,hypervisor=off,migratable=no,+invtsc,+svm` reached the desktop. QEMU still used `accel=kvm`. Under the local user's non-elevated token, native `WHvGetCapability(WHvCapabilityCodeHypervisorPresent)` returned 1, `WHvCreatePartition` returned `S_OK` and `msb doctor` reported the host ready. The upstream Windows x64 release archive matched SHA-256 `97172418b06260fde15eb3e40fa1de20e89407af9f7d86ee7abc4ed548ecf376`. [Microsandbox release binaries](https://github.com/superradcompany/microsandbox/releases/tag/v0.8.4)

Windows PowerShell 5.1.26100.9444 ran `m0-windows.ps1 -Mode Both -Diagnostics` through the ordinary detached `msb create` path. Both sandboxes served their fresh Windows bind-mount token exclusively on `127.0.0.1:5901` and were removed successfully.

| Mode | SIGTERM receipt | Three-second fsync receipt | Save before stop | Stop time |
| --- | --- | --- | --- | --- |
| InitHandoff | Passed | Passed | During shutdown | 3.380 s |
| Managed | Passed | Passed | Passed | 0.240 s |


This same Windows installation had only the Microsoft Store Python aliases. The release installer fetched the official embedded AMD64 Python 3.13.17. With the local user's normal token, the CLI created a dedicated key across three concurrent first pairs, repaired an extra explicit access rule and recovered a missing public key. The protected DACL had exactly one rule giving the current user read access. `icacls /restore` had failed with Windows error 1300 under this token. The replacement uses Windows PowerShell's file-owner DACL operation. [Windows DACL access requirements](https://learn.microsoft.com/en-us/windows/win32/api/aclapi/nf-aclapi-setnamedsecurityinfow)

The installed hardware-path CLI at SHA-256 `2da464c1bf56419ea660fe7f93779a5e8ec9a9e313a3743cfd6972eb046986a9` cross-built the SDL3 C and C++ starters with Windows x64 Zig 0.15.2. Both passed the arm64 ELF interpreter and alignment audit and needed only `libSDL3.so.0` and `libc.so.6`. The executable digests were `5bb74b9c4d636dc154e74807dddf5e2b048f53da0c144e66589d6ac882aae175` (C) and `0b88ad3b9c9af87a61440b73c6d6440224f9f655380446d9e488fd0bb1c52737` (C++).

The simulator host bootstrap also fetched the v0.8.4 Windows archive from GitHub, verified its pinned digest and passed `msb doctor` from its private cache. The clean embedded Python initially rejected the GitHub HTTPS certificate chain. Windows' inbox Schannel client validated the certificate and downloaded the matching archive. The bootstrap also fetched and checked the Linux x86_64 bundle and passed `msb doctor` on Halo.

### Installed Windows simulator and browser

A clean installation of the release-candidate CLI embedded OCI index `sha256:a796e21d2fc8283492fc17b0f6be7507ce08da8882f0dd566f979b7be9731c7c`. Windows loaded the complete two-platform OCI archive from read-only local media and selected its Linux amd64 child `sha256:97dac44a9a48b38dfb8d1327140c767ce31f8dc22a1910636501fe2f404e4704`. `couchmix up --target sim --install-msb --no-open` fetched the pinned runtime and started the TV at `http://127.0.0.1:5901/`.

Windows' default directory-backed msb volume reported zero available bytes, so the cart installation correctly refused to use it. The production Windows mount uses `--mount-named NAME:/home/couch/couchmix:kind=disk,size=8G`. Its guest ext4 filesystem reported 8,361,705,472 available bytes, retained mode 0640 and supported hardlinks. [Upstream Windows directory-volume statfs implementation](https://github.com/superradcompany/microsandbox/blob/v0.8.4/crates/filesystem/lib/backends/passthroughfs/windows/ops.rs#L385-L403)

The first cold launch of the arm64 SDL2 QA cart hit the supervisor's 15-second first-frame deadline on this nested Windows VM with four vCPUs and 8 GiB RAM. The retry reached its first frame in 2.91 seconds. Microsoft Edge rendered the live 1920×1080 noVNC canvas. `couchmix screenshot` captured the same compositor dimensions. With the game running, `couchmix down` took 3.955 seconds. The next boot recovered the 252-frame save with SHA-256 `8ca85ea9e9a688ec69e28f3cd067918a2bb31e8cba695546f8b49cdb5fd56391`, and the supervisor recorded a normal quit and completed save sync.

The final `0.1.0-dev.2834ab0` kit had CLI SHA-256 `27fef40d2fe4f5811ad586b4e1759b329cc7bf8f46d581ea6b0b99971d264aee`. Native Windows selected Linux amd64 manifest `sha256:e32116c90ab21a9288e7fb733c5b60b908719e81160809d5fe9aec9696ca475a` from its two-architecture index `sha256:6fd05abde5f64bd97a56265c52f3b26ab3b96804dd800371577c56318e905b8f`. On this run the outer Windows guest had 8 vCPUs and 16 GiB RAM. The simulator ran on its default 4 vCPUs and 4 GiB.

* A fresh unmodified Windows-generated SDL3 starter passed `couchmix check --target sim --json` on the first attempt of the new console. Its first frame arrived in 8.2668 seconds. It stayed alive through the three-second check, cooperatively paused and resumed, and exited normally 0.468 seconds after SIGTERM. The complete smoke check took 13.672 seconds. Peak RSS was 263,901,184 bytes.
* The separate arm64 SDL2 probe cart installed in 0.17 seconds and reached its first frame in 5.10 seconds. The push command took 6.194 seconds end to end. Windows Edge rendered a live 1920×1080 canvas and scheduled 68 stereo WebAudio buffers holding 32,640 frames. The two channels peaked at 0.2000. The measured zero-crossing frequency was 436.76 Hz for the cart's 440 Hz test tone. [Edge screenshot from the final kit](https://github.com/couchmix/couchmix-launcher/blob/28c1406edc414902438c14736e5a8658779c5dcd/dev/spikes/whp-windows-viewer.png)
* With that cart running, `couchmix down` took 2.906 seconds. After restarting the console, the test read the 197-frame save, verified its magic and SHA-256 `e26482c076bf435a6ea09d7bc12a2cbaacd0c68c2ffdc3da9a5dad1472ea7f4c`, and found both the normal quit and completed save-sync events.

The private release rehearsal for commit `f5ff6ee` produced CLI SHA-256 `09a0b9c9a3cf7a721c6638cbbc2f5c0f8ddf2c5cf1155635bfb4afe50cc6d328` and OCI index `sha256:70ce5335737f69d51ad858da070f0a6699f08117097c4f948261e4566262df90`. Its PowerShell installer produced that exact CLI on the retained Windows 11 x64 evaluation VM. The guest loaded the downloaded two-platform archive, selected the pinned amd64 child `sha256:fd0beb7e5e9e916c5061fa79d8527c668d2505255d47970112480ab1116710ee` and reused the existing ext4 state disk. [Release rehearsal and downloadable artifacts](https://github.com/couchmix/couchmix-launcher/actions/runs/46925592058)

* A newly scaffolded SDL3 starter cross-built from the retained SDK and passed its first smoke check in 13.003 seconds. The first frame arrived in 7.7758 seconds. The game stayed alive past three seconds, paused and resumed cooperatively, and exited 0.384 seconds after SIGTERM. Its peak RSS was 263,671,808 bytes.
* Edge rendered the probe cart at 1920×1080 and scheduled 31,680 stereo WebAudio frames in 66 buffers. The measured frequency was 437.88 Hz for the 440 Hz test tone. `couchmix down` took 3.262 seconds. After restart, the same state disk held the updated 417-frame save with SHA-256 `27c6abd2921e48e74e71b823fcd04164cf6b9849116702b58b01f959d63ee58a`. The supervisor recorded a normal quit and save sync. The previous kit had written 197 frames to this disk.

The corrected rehearsal at `e84bae3` installed CLI SHA-256 `2a756891cbe7e68dcb36fc2bbf9ea99857e72aa04f1a5050f7118e78120aef2b` and booted OCI index `sha256:2865ff5acb96cd05e44caa42ba72c7774def0d5a5e77b410a210418da1188eff` on the same Windows x64 VM. The selected amd64 child was `sha256:ff24b7aec06a4ad8b253feba41ef3f696111081c24a91d29d7051f52fe5972aa`. Edge rendered 1920×1080 and scheduled 32,640 stereo frames at 438.24 Hz. With the probe running, `down` took 3.065 seconds. Restart recovered the new 635-frame save with SHA-256 `9a603338b3485b8a0c6a190d4971646a028d3ffdaafa5ced2ae9ff7dfcf61971`. [Corrected rehearsal artifacts](https://github.com/couchmix/couchmix-launcher/actions/runs/46927931669)

In the earlier `e84bae3` rehearsal, cold SDL3 startup on nested Windows WHP varied around the 15-second client deadline. The newly built starter missed it at 16.4518 seconds. Its warm retry passed at 1.2185 seconds. A second independent console with an empty ext4 volume passed its first attempt at 14.7720 seconds, paused and resumed, and exited 0.8081 seconds after SIGTERM. The supervisor measured 11.5367 and 12.4928 seconds from spawning the jail to the game's first frame on the two cold attempts. Installing the cart took 0.160 and 0.116 seconds respectively and finished before client launch timing began. The second trial ran with roughly 86% of the Halo host CPU capacity idle. The client measures Windows wall time through receipt of the running event. The game and client clocks alone do not identify the cause of the remaining difference. The disposable console and volume were removed, and the retained Windows disk passed its offline integrity check.

### Run Windows x64 on Halo from an ISO or installed disk

With an official x64 installation ISO for your license or evaluation, start Windows Setup on a new 80 GiB sparse disk. The VM opens on the loopback browser console. Select the 80 GiB drive in Setup. The separate 32 MiB drive labelled CMXRESULT collects test results. Finish Windows Setup and run the probe in this same session.

```sh
dev/spikes/whp-windows.sh iso /path/to/windows-x64.iso
```

On December 2, the retail x64 Windows 11 26H2 ISO booted through this helper. The Microsoft download form supplied `Windows11_Client_x64_en-us_26300_9457.iso` for English (United States). All 9,047,330,816 bytes matched Microsoft’s published SHA-256, `bd4307df32bc8af33b39ccecb1174aeb345386630f89a2b86c7a4e36b55ea650`. The ISO and checksum are staged on Halo under `~/.cache/couchmix-whp-preflight/retail.E2aHiD/`. [Microsoft Windows 11 download and checksums](https://www.microsoft.com/en-us/software-download/windows11)

Chromium displayed **Windows 11 Setup → Select language settings** through the loopback-only noVNC console. Both selectors showed English (United States). The test ended on that first screen. Exiting removed the disposable disk, guest and listener. [Screenshot of the first Windows Setup screen](https://github.com/couchmix/couchmix-launcher/blob/28c1406edc414902438c14736e5a8658779c5dcd/dev/spikes/whp-windows-setup.png)

To use an existing installation, supply a powered-off UEFI Windows x64 disk that can boot with its inbox AHCI driver and a fresh TPM. The helper accepts a standalone RAW, QCOW2 or VHDX file. It mounts the base read-only and gives QEMU a temporary writable overlay. An encrypted installation may need its owner's recovery key after the TPM changes.

```sh
dev/spikes/whp-windows.sh vhdx /path/to/windows-x64.vhdx
```

Open the noVNC console at `http://127.0.0.1:8006`. For a remote Halo, forward that loopback port through your existing SSH connection. The guest has outbound networking for microsandbox and its pinned OCI image. The simulator's `127.0.0.1:5901` stays inside Windows. Follow the pinned install and WHP enablement commands in the [M0 report](M0.md#windows-verification). A Windows restart preserves the current session's overlay.

In Windows PowerShell, run the copy of the probe on its read-only CD. The wrapper locates the matching FAT receipt disk using a per-run token and flushes each JSON result there.

```powershell
$letter = (Get-Volume -FileSystemLabel CMXPROBE).DriveLetter
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "${letter}:\whp-capture.ps1"
```

Shut down Windows. The helper checks both results and keeps `results.jsonl` and the serial log in the private evidence directory printed at startup. Exiting discards the Windows overlay, UEFI variables and TPM state. A Linux fixture booted through this same launcher, read the current probe from the CD and returned its SHA-256 through the receipt disk. The input disk hash stayed unchanged. The browser received an RFB 3.8 greeting and a cross-origin WebSocket request received HTTP 403. The fixture produced no Windows acceptance receipts.

### Historical ARM64 nested-Windows preflight

Microsandbox v0.8.4 supplied Windows x64 and ARM64 binaries for the original investigation. [Upstream release](https://github.com/superradcompany/microsandbox/releases/tag/v0.8.4)

On the claimed ROCK 5C running `6.1.115-vendor-rk35xx`, `/dev/kvm` returned API version 12 and `KVM_CREATE_VM` succeeded. The same device returned 0 for `KVM_CHECK_EXTENSION(KVM_CAP_ARM_EL2)` (capability 240). Ordinary ARM64 Linux guests can use first-level KVM. This kernel cannot expose EL2 to a Windows guest, which would need that privilege level to run its own hypervisor for WHP. [Linux KVM capability definitions](https://github.com/torvalds/linux/blob/master/include/uapi/linux/kvm.h) · [KVM ARM vCPU initialization](https://docs.kernel.org/virt/kvm/api.html#kvm-arm-vcpu-init)

### Run on Windows x64 hardware

On Windows x64, install the pinned runtime, enable WHP and run the probe in PowerShell. [Installation and enablement commands](M0.md#windows-verification)

```powershell
msb doctor
.\dev\tests\m0-windows.ps1 -Mode Both
```

Record the two `M0-WHP-RESULT` lines from the x64 host. Each reports the Windows build, host architecture and whether the loopback response matched the bind-mount token. Both cases must report `receivedTerm`, `saveComplete` and `passed` as true. Managed must also report `savedBeforeStop` as true.
