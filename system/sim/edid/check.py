"""couchmix_system/edid.py against edid-decode, over edid-decode's corpus
of real EDIDs (see the Dockerfile here). For every EDID edid.py reads in
full, the progressive modes it finds at the sizes it judges must be the
ones edid-decode prints, rates rounded. Prints which EDIDs it leaves alone
and which lack 1080p60, and exits 1 on any difference.
"""

import os
import re
import subprocess
import sys

sys.path.insert(0, "/system")
from couchmix_system import edid  # noqa: E402

DATA = "/v4l-utils/utils/edid-decode/data"
TIMING = re.compile(r"(\d+)x(\d+)(i?)\s+([\d.]+) Hz")


def main():
    left_alone, judged, differ, no_1080p60 = [], 0, [], []
    for name in sorted(os.listdir(DATA)):
        path = os.path.join(DATA, name)
        with open(path, "rb") as f:
            raw = f.read()
        mine = edid.modes(raw)
        if mine is None:
            left_alone.append(name)
            continue
        judged += 1
        out = subprocess.run(["edid-decode", path], capture_output=True, text=True).stdout
        theirs = {(int(m[1]), int(m[2]), round(float(m[4]))) for m in TIMING.finditer(out)
                  if not m[3] and (int(m[1]), int(m[2])) in edid.SIZES}
        mine = {m for m in mine if m[:2] in edid.SIZES}
        if mine != theirs:
            differ.append(f"{name}: only edid.py {sorted(mine - theirs)}, only edid-decode {sorted(theirs - mine)}")
        if not edid.lists(raw, 1920, 1080, 60):
            no_1080p60.append(name)
    print(f"{judged} EDIDs read in full, {len(left_alone)} left alone")
    print("left alone:", " ".join(left_alone))
    print("without 1080p60:", " ".join(no_1080p60))
    print(f"differences: {len(differ)}")
    for d in differ:
        print(" ", d)
    return 1 if differ else 0


if __name__ == "__main__":
    sys.exit(main())
