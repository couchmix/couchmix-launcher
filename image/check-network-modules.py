"""Verify isolated game networking in every kernel in an unpacked x86_64 console rootfs."""
from pathlib import Path
import sys


def check(root):
    required = {"tun", "nf_tables", "nf_conntrack", "nft_ct", "nf_conncount", "nft_connlimit"}
    configured = (root / "etc/modules-load.d/couchmix-network.conf").read_text().split()
    if set(configured) != required:
        raise ValueError("Incomplete list of game networking modules to load at boot")
    kernels = sorted((root / "usr/lib/modules").glob("*/kernel"))
    if not kernels:
        raise ValueError("Missing kernel module tree")
    for tree in kernels:
        kernel = tree.parent
        config = (root / "boot" / f"config-{kernel.name}").read_text().splitlines()
        if not {"CONFIG_NF_TABLES_INET=y", "CONFIG_NF_CONNTRACK_MARK=y"}.issubset(config):
            raise ValueError(f"Missing inet firewall or conntrack marks in kernel {kernel.name}")
        builtin = (kernel / "modules.builtin").read_text().splitlines()
        available = {Path(line).stem for line in builtin}
        available.update(p.name.partition(".ko")[0] for p in tree.rglob("*.ko*") if p.is_file())
        if missing := required - available:
            raise ValueError(f"Missing game networking modules in {kernel.name}: {', '.join(sorted(missing))}")


if __name__ == "__main__":
    check(Path(sys.argv[1]))
