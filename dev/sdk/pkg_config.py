"""Run the host pkg-config against Couchmix's already-relocated .pc files."""
import os
from pathlib import Path
import re
import subprocess
import sys


def main(args):
    env = os.environ.copy()
    program = env["COUCHMIX_HOST_PKG_CONFIG"]
    root = Path(env["COUCHMIX_SYSROOT"])
    if env.get("PKG_CONFIG_SYSROOT_DIR") == str(root):
        # Our pcfiledir-based prefixes already include the absolute SDK root.
        # freedesktop pkg-config 0.29 unconditionally prepends its sysroot to
        # every -I/-L. Only clear it for this subprocess, inside the build.
        del env["PKG_CONFIG_SYSROOT_DIR"]
        args = ["--dont-define-prefix", *args]
        prefix = (root / "usr").as_posix()
        # Old pkg-config also splits an unquoted pcfiledir containing spaces
        # when reading Cflags/Libs. Override only the shipped packages' prefix;
        # --variable queries return the literal path. pkgconf handles pcfiledir
        # itself. Use forward slashes for Windows GLib's shell-word parser.
        escaped = re.sub(r"([^a-zA-Z0-9_/:.+=-])", r"\\\1", prefix)
        if prefix != escaped:
            querying_variable = any(arg == "--variable" or arg.startswith("--variable=") for arg in args)
            value = prefix if querying_variable else escaped
            for directory in [root / "usr/lib/aarch64-linux-gnu/pkgconfig", root / "usr/share/pkgconfig"]:
                for pc in directory.glob("*.pc"):
                    key = "PKG_CONFIG_" + re.sub("[^A-Z0-9]", "_", pc.stem.upper()) + "_PREFIX"
                    env.setdefault(key, value)
    return subprocess.call([program, *args], env=env)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
