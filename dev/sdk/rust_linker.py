"""Link Rust's aarch64 GNU target with the Couchmix Zig compiler driver."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


# rustc adds this GNU option to every aarch64-linux-gnu link. Zig 0.15.2
# rejects it. The target boards use Cortex-A55/A76 cores, outside this A53 erratum.
A53 = "-Wl,--fix-cortex-a53-843419"


def main(arguments):
    linker = json.loads(os.environ["COUCHMIX_CC_ARGV"])
    linker.extend(json.loads(os.environ["COUCHMIX_LDFLAGS_ARGV"]))
    with tempfile.TemporaryDirectory() as tmp:
        for index, arg in enumerate(arguments):
            if arg == A53:
                continue
            if arg.startswith("@"):
                # rustc's GNU response files are UTF-8 with one argument per
                # line. Preserve all escaping and keep large links in a file.
                original = Path(arg[1:]).read_bytes().splitlines(keepends=True)
                filtered = [line for line in original if line.rstrip(b"\r\n") != A53.encode("ascii")]
                if len(filtered) != len(original):
                    response = Path(tmp) / f"link-{index}.rsp"
                    response.write_bytes(b"".join(filtered))
                    arg = "@" + str(response)
            linker.append(arg)
        return subprocess.call(linker)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
