#!/usr/bin/env python3
"""Rewrite qcs8550-ayn-odin2portal.dtb panel@0 node for Visionox VTDR6130."""
import re
import subprocess
import sys
import tempfile
from pathlib import Path


def main():
    if len(sys.argv) != 3:
        sys.exit("usage: patch-dtb-vtdr6130.py INPUT.dtb OUTPUT.dtb")
    src, dst = Path(sys.argv[1]), Path(sys.argv[2])
    with tempfile.TemporaryDirectory() as tmp:
        dts_in = Path(tmp) / "in.dts"
        dts_out = Path(tmp) / "out.dts"
        subprocess.run(["dtc", "-q", "-I", "dtb", "-O", "dts", "-o", str(dts_in), str(src)], check=True)
        text = dts_in.read_text()

        pattern = re.compile(
            r'(panel@0\s*\{[^{}]*?compatible\s*=\s*)"chipone,icna3512"(;[^{}]*?\n\s*port\s*\{)',
            re.S,
        )
        m = pattern.search(text)
        if not m:
            sys.exit("could not find chipone,icna3512 panel@0 node in DTB")

        body = m.group(2)
        disp = re.search(r'disp-supply\s*=\s*(<[^>]+>);', body)
        blvdd = re.search(r'blvdd-supply\s*=\s*(<[^>]+>);', body)
        if not disp or not blvdd:
            sys.exit("panel@0 is missing disp-supply or blvdd-supply")

        # VTDR6130 uses vdd_disp_2v8 as vdd-supply and vdd_bl_5v0 as vdd28-supply.
        body = re.sub(r'vdd-supply\s*=\s*<[^>]+>;', f'vdd-supply = {disp.group(1)};', body, count=1)
        body = re.sub(r'\n[ \t]*disp-supply\s*=\s*<[^>]+>;', '', body, count=1)
        body = re.sub(r'blvdd-supply\s*=\s*<[^>]+>;', f'vdd28-supply = {blvdd.group(1)};', body, count=1)

        patched = text[:m.start()] + m.group(1) + '"vtdr6130,odin2portal"' + body + text[m.end():]
        dts_out.write_text(patched)
        subprocess.run(["dtc", "-q", "-I", "dts", "-O", "dtb", "-o", str(dst), str(dts_out)], check=True)


if __name__ == "__main__":
    main()
