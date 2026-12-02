# Windows Hypervisor Platform verification

Recorded on Halo on 2026-12-01 Pacific. Microsandbox v0.8.4 is the release under test.

| Environment | Host virtualization | Couchmix bind and loopback on 5901 | InitHandoff / Managed shutdown receipts |
| --- | --- | --- | --- |
| Halo x64, QEMU with a Debian x64 guest | **Pass.** The guest booted with Secure Boot, saw AMD SVM and nested paging, and ran a second guest through KVM. | Requires Windows WHP | Requires Windows WHP |
| Windows x64 | An installed Windows guest with WHP is required. | Unverified | Unverified / unverified |
| Windows ARM64 | Requires a Windows ARM64 host exposing WHP. Halo has an AMD CPU. | Unverified | Unverified / unverified |

## Reproduce the Halo preflight

Run from the repository root on Halo. The script uses rootless Podman, curl and the passed-through `/dev/kvm`. It verifies the Debian disk against the pinned SHA-512 and runs QEMU from the immutable AMD64 manifest of `dockurr/windows:6.06`. The Windows installer is never launched by this preflight. [Windows VM image release](https://github.com/dockur/windows/releases/tag/v6.06) · [Debian disk checksums](https://cloud.debian.org/images/cloud/trixie/20261130-2678/SHA512SUMS)

```sh
dev/spikes/whp-host.sh
```

The Ryzen AI MAX+ 395 host reported KVM API 12. `KVM_CREATE_VM` succeeded. `KVM_GET_SUPPORTED_CPUID` reported SVM and nested paging, and `/sys/module/kvm_amd/parameters/nested` was `1`. Inside the OCI container, QEMU reported `11.1.1 (qemu-windows 11.2.23)`. It used a Q35 machine, host CPU with Hyper-V enlightenments, SMM, Microsoft-keyed OVMF, emulated TPM 2.0 and a virtio-SCSI disk. The guest had 4 GiB RAM and two vCPUs.

The first guest opened its own `/dev/kvm`, created a VM and a vCPU, installed a page at the x86 reset vector and ran that vCPU. The nested vCPU wrote the expected byte to an I/O port. The serial console reported:

```text
secureboot: Secure boot enabled
Guest: 6.12.118+deb13-cloud-amd64 #1 SMP PREEMPT_DYNAMIC Debian 6.12.118-1 (2026-11-20) x86_64
SVM=True NPT=True
WHP-PREFLIGHT-L2-PASS KVM_EXIT_IO port=0xe9 byte=42
```

The first Podman pull in the normal store failed to represent GID 65534 on `/run/dnsmasq`. The reproduction uses a private VFS store with `vfs.ignore_chown_errors=true`. Allow about 7 GiB under `~/.cache/couchmix-whp-preflight`, including the 328 MiB Debian disk. Each run gets a separate copy-on-write guest disk, TPM state, UEFI variables and serial log. The tested run used 18 MiB beyond the shared cache. Podman runs with `--network none`; QEMU offers isolated guest DHCP with `restrict=on`. The command publishes zero host ports.

## Windows verification still needed

The connected development environment identified itself as Linux x64. Inspection of the available VM disks, install media, running guests and Podman images found Debian and Couchmix Linux images. A provisioned Windows guest or registered Windows evaluation with terms already accepted by its owner was unavailable here. Microsoft's Windows developer VM download URL currently redirects to its developer tools page. Its deployment lab kit provides evaluation VMs; its Windows 11 Enterprise evaluation calls for registration and Windows Setup requires the owner’s license acceptance. The local run therefore stops at the host preflight. [Microsoft developer VM page](https://developer.microsoft.com/en-us/windows/downloads/virtual-machines/) · [Microsoft deployment lab kit](https://learn.microsoft.com/en-us/microsoft-365/enterprise/modern-desktop-deployment-and-management-lab?view=o365-worldwide) · [Microsoft Evaluation Center](https://www.microsoft.com/en-us/evalcenter/evaluate-windows-11-enterprise) · [Windows Setup EULA option](https://learn.microsoft.com/en-us/windows-hardware/manufacture/desktop/windows-setup-command-line-options?view=windows-11#eula)

A provisioned Windows x64 disk can use the tested Halo CPU and device configuration. For an owner-operated manual install, use a separate persistent Windows disk (the dockurr default is 64 GB) and bind any setup viewer to host loopback, e.g. `127.0.0.1:8006:8006`. Port 5901 belongs to the simulator inside Windows. Check its listener from that same Windows guest. For native ARM64 evidence, the probe needs an ARM64 Windows system with hardware virtualization. The upstream release includes both Windows host binaries. [Windows 11 Arm64 media](https://www.microsoft.com/en-us/software-download/windows11arm64) · [Microsandbox v0.8.4 release](https://github.com/superradcompany/microsandbox/releases/tag/v0.8.4)

On each provisioned Windows system, use the pinned installation and WHP enablement commands in the [M0 report](M0.md#windows-verification). Run the probe in Windows PowerShell:

```powershell
msb doctor
.\dev\tests\m0-windows.ps1 -Mode Both
```

Record the two `M0-WHP-RESULT` lines from each architecture. Each must contain the Windows build and host architecture, the bind-mount token returned through the loopback listener, and the delayed, fsynced save receipt after shutdown. The Managed case also checks the receipt before stopping the sandbox. The Halo Linux result supplies none of these Windows receipts.
