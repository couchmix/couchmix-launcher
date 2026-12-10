"""Audit the mounted root filesystem or the installed guest."""
from email.parser import Parser
from pathlib import Path
import re
import subprocess
import sys
import tempfile


# Representative files from each firmware package. In particular, the Wi-Fi
# and Bluetooth halves of a combo controller can come from different blobs.
FIRMWARE = {
    "firmware-amd-graphics": ["amdgpu/renoir_asd.bin"],
    "firmware-intel-graphics": ["i915/adlp_dmc.bin", "xe/lnl_guc_70.bin"],
    "firmware-intel-misc": ["e100/d101m_ucode.bin"],
    "firmware-misc-nonfree": ["3com/typhoon.bin"],
    "firmware-sof-signed": ["intel/sof/intel-signed/sof-adl-n.ri"],
    "firmware-intel-sound": ["intel/avs/apl/dsp_basefw.bin"],
    "firmware-atheros": ["ath10k/QCA6174/hw3.0/board-2.bin"],
    "firmware-brcm80211": ["brcm/brcmfmac43143-sdio.bin"],
    "firmware-iwlwifi": ["iwlwifi-cc-a0-77.ucode", "intel/ibt-0040-0041.sfi"],
    "firmware-mediatek": [
        "mediatek/WIFI_RAM_CODE_MT7922_1.bin",
        "mediatek/BT_RAM_CODE_MT7922_1_1_hdr.bin",
        "mediatek/WIFI_RAM_CODE_MT7902_1.bin",
        "mediatek/BT_RAM_CODE_MT7902_1_1_hdr.bin",
    ],
    "firmware-realtek": ["rtl_nic/rtl8168g-2.fw", "rtl_bt/rtl8761bu_fw.bin"],
}
REQUIRED = set(FIRMWARE) | {
    "amd64-microcode", "intel-microcode", "alsa-ucm-conf", "alsa-topology-conf",
    "mesa-va-drivers", "intel-media-va-driver", "mesa-vulkan-drivers:amd64",
    "libgl1-mesa-dri:amd64", "linux-image-amd64", "shim-signed", "grub-efi-amd64-signed", "efibootmgr", "pkexec",
}
BLOCKED = {"steam-devices", "dkms", "firmware-nvidia-graphics", "nvidia-driver"}
COMPONENTS = {"main", "contrib", "non-free-firmware"}


def paragraphs(text):
    parser = Parser()
    for block in re.split(r"\n[ \t]*\n", text.strip()):
        if block:
            yield parser.parsestr(block)


def check_packages(status):
    installed = set()
    for pkg in paragraphs(status):
        if pkg.get("Status", "").split()[-1:] != ["installed"]:
            continue
        name, section = pkg["Package"], pkg["Section"]
        if not name or not section:
            raise ValueError("Installed package has no Package or Section field")
        component = section.split("/")[0] if "/" in section else "main"
        if (pkg.get("Architecture") not in ("amd64", "all") or section == "non-free" or component not in COMPONENTS
                or name in BLOCKED or name.startswith(("steam", "nvidia-driver")) or name.endswith("-dkms")):
            raise ValueError(f"Unexpected installed package {name} ({section})")
        installed.update((name, f"{name}:{pkg['Architecture']}"))
    if missing := REQUIRED - installed:
        raise ValueError(f"Missing installed packages: {', '.join(sorted(missing))}")


def check_sources(apt):
    found = set()
    for path in [apt / "sources.list", *sorted((apt / "sources.list.d").glob("*.list")),
                 *sorted((apt / "sources.list.d").glob("*.sources"))]:
        if not path.exists():
            continue
        text = path.read_text()
        components = set()
        if path.suffix == ".sources":
            text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
            for source in paragraphs(text):
                if source.get("Enabled", "yes").strip().lower() not in ("no", "false", "0", "off"):
                    components.update(source.get("Components", "").split())
        else:
            for line in text.splitlines():
                line = line.partition("#")[0].strip()
                match = re.fullmatch(r"deb(?:-src)?\s+(?:\[[^\]]*\]\s+)?\S+\s+\S+(?:\s+(.*))?", line)
                if match:
                    components.update((match[1] or "").split())
        if unexpected := components - COMPONENTS:
            raise ValueError(f"Unexpected apt components {unexpected} in {path}")
        found.update(components)
    if COMPONENTS - found:
        raise ValueError(f"Incomplete apt components: {found}")


def check_microcode(initrd):
    # unmkinitramfs puts each uncompressed early cpio in early, early2, ...
    # A vendor file present only in the compressed 'main' archive cannot work.
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["unmkinitramfs", initrd, tmp], check=True)
        for vendor in ("AuthenticAMD", "GenuineIntel"):
            paths = Path(tmp).glob(f"early*/kernel/x86/microcode/{vendor}.bin")
            if not any(p.is_file() and p.stat().st_size for p in paths):
                raise ValueError(f"Missing early {vendor} microcode in {initrd.name}")


def firmware_files():
    return [Path("usr/lib/firmware") / name for blobs in FIRMWARE.values() for name in blobs]


def check(root):
    check_sources(root / "etc/apt")
    check_packages((root / "var/lib/dpkg/status").read_text())
    for relative in firmware_files():
        path = root / relative
        if not any(blob.is_file() and blob.stat().st_size for blob in (path, Path(str(path) + ".zst"), Path(str(path) + ".xz"))):
            raise ValueError(f"Missing firmware payload {relative}")
    initrds = sorted((root / "boot").glob("initrd.img-*"))
    if not initrds:
        raise ValueError("Missing boot initramfs")
    for initrd in initrds:
        check_microcode(initrd)
    trees = [p for p in (root / "usr/lib/modules").iterdir() if p.is_dir()]
    if not trees:
        raise ValueError("Missing kernel module trees")
    for watchdog in ("sp5100_tco", "iTCO_wdt"):
        if not all(any(tree.rglob(watchdog + ".ko*")) or any(watchdog + ".ko" in line for line in
                   (tree / "modules.builtin").read_text().splitlines()) for tree in trees):
            raise ValueError(f"Missing x86 watchdog {watchdog}")
        for directory in ("etc/modprobe.d", "usr/lib/modprobe.d"):
            for conf in (root / directory).glob("*.conf"):
                if re.search(rf"(?m)^\s*(?:blacklist|install)\s+{watchdog}\b", conf.read_text().replace("-", "_")):
                    raise ValueError(f"Watchdog {watchdog} disabled in {conf.name}")


if __name__ == "__main__":
    check(Path(sys.argv[1]))
