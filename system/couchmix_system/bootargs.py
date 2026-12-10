"""Read and update the kernel arguments in each supported slot boot format."""
from pathlib import Path
import re

# Paths relative to the Pi's firmware partition or the other backends' /boot.
CONFIG_FILES = {"pi-cmdline": "cmdline.txt", "armbian-env": "armbianEnv.txt",
                "grub": "couchmix-slot.cfg", "systemd-boot": "loader/entries/couchmix-slot.conf"}
_ARG_LINES = {
    "armbian-env": re.compile(r"^(\s*extraargs=)(.*)$"),
    "grub": re.compile(r"^(\s*(?:linux|linuxefi)\s+\S+\s*)(.*)$"),
    "systemd-boot": re.compile(r"^(\s*options\s+)(.*)$"),
}
_REGDOM = re.compile(r"(?<!\S)cfg80211\.ieee80211_regdom=(\S*)")


def config_path(backend):
    boot = Path("/boot/firmware" if backend == "pi-cmdline" else "/boot")
    return boot / CONFIG_FILES[backend]


def _matching_lines(backend, lines):
    if backend == "pi-cmdline":
        yield 0, "", lines[0]
        return
    for i, line in enumerate(lines):
        match = _ARG_LINES[backend].match(line)
        if match:
            yield i, *match.groups()


def country(backend, text):
    code = None
    for _, _, args in _matching_lines(backend, text.split("\n")):
        values = _REGDOM.findall(args)
        code = values[-1] if values else None
    return code if code and code != "00" else None


def set_country(backend, text, code):
    if not re.fullmatch("[A-Z]{2}", code):
        raise ValueError("invalid persisted Wi-Fi country")
    setting = f"cfg80211.ieee80211_regdom={code}"
    lines = text.split("\n")
    found = False
    for i, prefix, args in _matching_lines(backend, lines):
        found = True
        # Preserve the arguments themselves (including GRUB's variables) and
        # remove just the old regdom tokens with their separators.
        args = re.sub(r"(?:^|\s+)cfg80211\.ieee80211_regdom=\S*", "", args).strip()
        separator = " " if args else ""
        if backend == "grub" and not prefix[-1].isspace():
            prefix += " "
        lines[i] = f"{prefix}{args}{separator}{setting}"
    if found:
        return "\n".join(lines)
    if backend == "armbian-env":
        lines = text.splitlines()
        lines.append("extraargs=" + setting)
        return "\n".join(lines) + ("\n" if not text or text.endswith("\n") else "")
    raise ValueError(f"missing kernel argument line in {CONFIG_FILES[backend]}")


def root_targets(backend, text):
    if backend == "armbian-env":
        return re.findall(r"(?m)^\s*rootdev=(\S+)", text)
    return [value for _, _, args in _matching_lines(backend, text.split("\n"))
            for value in re.findall(r"(?:^|\s)root=(\S+)", args)]
