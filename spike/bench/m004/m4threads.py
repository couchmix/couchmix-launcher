#!/usr/bin/env python3
"""Which threads of a unit wake up, and how much CPU each uses.

  m4threads.py UNIT [SECONDS]

Reads /proc/<pid>/task/<tid>/{stat,status,comm} for every process in the
unit's cgroup at the start and end of the window and prints the threads
by wakeups (voluntary context switches) per second.
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import m4lib  # noqa: E402


def threads(unit):
    out = {}
    for pid in m4lib.unit_pids(unit):
        pcomm = m4lib.comm(pid)
        try:
            tids = os.listdir(f"/proc/{pid}/task")
        except OSError:
            continue
        for tid in tids:
            base = f"/proc/{pid}/task/{tid}"
            stat = m4lib.read(base + "/stat")
            status = m4lib.read(base + "/status")
            name = m4lib.read(base + "/comm")
            if not (stat and status and name):
                continue
            f = stat[stat.rindex(")") + 2:].split()
            v = next(int(x.split()[1]) for x in status.splitlines() if x.startswith("voluntary_ctxt_switches"))
            out[(pid, int(tid))] = (pcomm, name.strip(), int(f[11]) + int(f[12]), v)
    return out


def main():
    unit = sys.argv[1]
    secs = float(sys.argv[2]) if len(sys.argv) > 2 else 10
    a = threads(unit)
    t0 = time.monotonic()
    time.sleep(secs)
    b = threads(unit)
    dt = time.monotonic() - t0
    rows = []
    for key, (pcomm, name, ticks, v) in b.items():
        _, _, t0_ticks, v0 = a.get(key, (None, None, 0, 0))
        rows.append((round((v - v0) / dt, 1), round(100 * (ticks - t0_ticks) / m4lib.TICK / dt, 2),
                     pcomm, name, key[0], key[1]))
    rows.sort(reverse=True)
    print(f"{unit}, {dt:.1f} s: {sum(r[0] for r in rows):.1f} wakeups/s, "
          f"{sum(r[1] for r in rows):.2f}% of a core, {len(rows)} threads")
    print("wakeups/s  %core  process/thread")
    for r in rows:
        if r[0] or r[1]:
            print(f"{r[0]:9.1f} {r[1]:6.2f}  {r[2]}/{r[3]} ({r[4]}/{r[5]})")


if __name__ == "__main__":
    main()
