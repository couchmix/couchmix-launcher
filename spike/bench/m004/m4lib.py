"""Readings for milestone 004's measurements, from /proc and cgroupfs.

Everything here reads a systemd user unit's whole cgroup, so a launcher
that forks (Electron: zygote, GPU, renderer, utility processes) is counted
in full. Times are CLOCK_MONOTONIC, the clock the supervisor, launchers and
runner log with.
"""

import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))  # couchmix_bench
import couchmix_bench as bench  # noqa: E402

CG_ROOT = "/sys/fs/cgroup"
TICK = os.sysconf("SC_CLK_TCK")


def sh(*cmd, check=False):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if check and r.returncode:
        raise RuntimeError(f"{cmd}: {r.stderr.strip()}")
    return r.stdout.strip()


def unit_prop(unit, prop):
    return sh("systemctl", "--user", "show", "-p", prop, "--value", unit)


def unit_cgroup(unit):
    cg = unit_prop(unit, "ControlGroup")
    return os.path.join(CG_ROOT, cg.lstrip("/")) if cg else None


def cgroup_pids(cg):
    pids = []
    if not cg or not os.path.isdir(cg):
        return pids
    for d, _subdirs, files in os.walk(cg):
        if "cgroup.procs" in files:
            try:
                with open(os.path.join(d, "cgroup.procs")) as f:
                    pids += [int(x) for x in f.read().split()]
            except OSError:
                pass
    return sorted(set(pids))


def unit_pids(unit):
    return cgroup_pids(unit_cgroup(unit))


def read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return None


def comm(pid):
    c = read(f"/proc/{pid}/comm")
    return c.strip() if c else None


def cmdline(pid):
    c = read(f"/proc/{pid}/cmdline")
    return c.replace("\0", " ").strip() if c else ""


# ─── memory ───────────────────────────────────────────────────────────────

ROLLUP_KEYS = ("Rss", "Pss", "Pss_Anon", "Pss_File", "Pss_Shmem", "Private_Clean", "Private_Dirty",
               "Shared_Clean", "Shared_Dirty", "Anonymous", "Swap", "SwapPss")


def smaps_rollup(pid):
    """kB per field, or None if the process is gone."""
    text = read(f"/proc/{pid}/smaps_rollup")
    if text is None:
        return None
    out = {}
    for line in text.splitlines():
        p = line.split()
        if len(p) >= 2 and p[0].endswith(":") and p[0][:-1] in ROLLUP_KEYS:
            out[p[0][:-1]] = int(p[1])
    return out


def drm_clients(pid):
    """{(driver, client id): {field: value}} for the DRM fds the process
    holds that report fdinfo (v3d's render node does; vc4's card doesn't).
    Memory fields are in KiB, engine fields in ns."""
    out = {}
    fd_dir = f"/proc/{pid}/fd"
    try:
        fds = os.listdir(fd_dir)
    except OSError:
        return out
    for fd in fds:
        try:
            target = os.readlink(os.path.join(fd_dir, fd))
        except OSError:
            continue
        if not target.startswith("/dev/dri/"):
            continue
        text = read(f"/proc/{pid}/fdinfo/{fd}")
        if not text or "drm-client-id" not in text:
            continue
        rec = {"node": target}
        for line in text.splitlines():
            if ":" not in line:
                continue
            k, v = line.split(":", 1)
            k, v = k.strip(), v.split()
            if not v:
                continue
            if k in ("drm-driver", "drm-client-id"):
                rec[k] = v[0]
            elif k.startswith("drm-") and v[0].isdigit():
                n = int(v[0])
                unit = v[1] if len(v) > 1 else ""
                if unit == "MiB":
                    n *= 1024
                elif unit == "GiB":
                    n *= 1024 * 1024
                elif unit == "B" or (unit == "" and "memory" in k):
                    n //= 1024
                rec[k] = n
        out[(rec.get("drm-driver"), rec.get("drm-client-id"))] = rec
    return out


def mem_snapshot(unit):
    """Sum of smaps_rollup over the unit's processes, and GPU memory from
    each distinct DRM client's fdinfo."""
    pids = unit_pids(unit)
    total = {k: 0 for k in ROLLUP_KEYS}
    procs = []
    clients = {}
    for pid in pids:
        r = smaps_rollup(pid)
        if r is None:
            continue
        for k in ROLLUP_KEYS:
            total[k] += r.get(k, 0)
        procs.append({"pid": pid, "comm": comm(pid), "cmd": cmdline(pid)[:160],
                      "rss_kb": r.get("Rss", 0), "pss_kb": r.get("Pss", 0),
                      "pss_anon_kb": r.get("Pss_Anon", 0)})
        for key, rec in drm_clients(pid).items():
            rec = dict(rec, pid=pid)
            clients[key] = rec
    gpu = {"clients": len(clients)}
    for field in ("drm-total-memory", "drm-shared-memory", "drm-resident-memory",
                  "drm-purgeable-memory", "drm-active-memory"):
        vals = [c[field] for c in clients.values() if field in c]
        if vals:
            gpu[field.replace("drm-", "").replace("-", "_") + "_kb"] = sum(vals)
    gpu["per_client"] = [{k: v for k, v in c.items() if "engine" not in k and not k.startswith("v3d")}
                         for c in clients.values()]
    return {"t": time.monotonic(), "unit": unit, "processes": len(procs),
            "rss_kb": total["Rss"], "pss_kb": total["Pss"], "pss_anon_kb": total["Pss_Anon"],
            "pss_file_kb": total["Pss_File"], "pss_shmem_kb": total["Pss_Shmem"],
            "swap_kb": total["Swap"], "rollup": total, "gpu": gpu, "procs": procs}


# ─── CPU, wakeups and GPU time ────────────────────────────────────────────


def proc_stat_ticks(pid):
    """utime + stime of the whole process (all its threads), in ticks."""
    s = read(f"/proc/{pid}/stat")
    if not s:
        return None
    f = s[s.rindex(")") + 2:].split()
    return int(f[11]) + int(f[12])


def thread_switches(pid):
    """{tid: (voluntary, nonvoluntary)}. /proc/<pid>/status counts only the
    main thread, so every thread's status is read."""
    out = {}
    try:
        tids = os.listdir(f"/proc/{pid}/task")
    except OSError:
        return out
    for tid in tids:
        s = read(f"/proc/{pid}/task/{tid}/status")
        if not s:
            continue
        v = nv = 0
        for line in s.splitlines():
            if line.startswith("voluntary_ctxt_switches:"):
                v = int(line.split()[1])
            elif line.startswith("nonvoluntary_ctxt_switches:"):
                nv = int(line.split()[1])
        out[(pid, int(tid))] = (v, nv)
    return out


def cg_cpu_usec(cg):
    s = read(os.path.join(cg, "cpu.stat")) if cg else None
    if not s:
        return None
    for line in s.splitlines():
        if line.startswith("usage_usec"):
            return int(line.split()[1])
    return None


def system_busy():
    """(busy ticks, total ticks) over all cores, from /proc/stat."""
    f = [int(x) for x in read("/proc/stat").splitlines()[0].split()[1:]]
    idle = f[3] + f[4]
    return sum(f) - idle, sum(f)


def labwc_pid():
    out = sh("pgrep", "-x", "labwc")
    return int(out.split()[0]) if out else None


def cpu_snapshot(unit, extra_pids=None):
    """A reading to diff: the unit's cgroup CPU time, per-process stat
    ticks, per-thread context switches and DRM engine time; the same for
    extra_pids (e.g. labwc) under their own names."""
    cg = unit_cgroup(unit)
    pids = cgroup_pids(cg)
    snap = {"t": time.monotonic(), "cg_usec": cg_cpu_usec(cg), "ticks": {}, "sw": {}, "gpu_ns": {},
            "pids": pids, "extra": {}, "system": system_busy()}
    for pid in pids:
        t = proc_stat_ticks(pid)
        if t is not None:
            snap["ticks"][pid] = t
        snap["sw"].update(thread_switches(pid))
        for key, rec in drm_clients(pid).items():
            snap["gpu_ns"][key] = sum(v for k, v in rec.items() if k.startswith("drm-engine-"))
    for name, pid in (extra_pids or {}).items():
        if pid is None:
            continue
        e = {"ticks": proc_stat_ticks(pid), "sw": thread_switches(pid), "gpu_ns": {}}
        for key, rec in drm_clients(pid).items():
            e["gpu_ns"][key] = sum(v for k, v in rec.items() if k.startswith("drm-engine-"))
        snap["extra"][name] = e
    return snap


def _switch_delta(a, b):
    v = nv = 0
    for tid, (bv, bnv) in b.items():
        av, anv = a.get(tid, (0, 0))
        v += bv - av
        nv += bnv - anv
    return v, nv


def _gpu_delta(a, b):
    return sum(ns - a.get(k, 0) for k, ns in b.items())


def cpu_delta(a, b):
    dt = b["t"] - a["t"]
    ticks = sum(t - a["ticks"].get(pid, 0) for pid, t in b["ticks"].items())
    v, nv = _switch_delta(a["sw"], b["sw"])
    gpu = _gpu_delta(a["gpu_ns"], b["gpu_ns"])
    out = {
        "seconds": round(dt, 2),
        "cpu_pct_of_core": round(100 * (b["cg_usec"] - a["cg_usec"]) / 1e6 / dt, 3)
        if a["cg_usec"] is not None and b["cg_usec"] is not None else None,
        "cpu_pct_of_core_proc_stat": round(100 * ticks / TICK / dt, 3),
        "wakeups_per_s": round(v / dt, 1),
        "nonvoluntary_per_s": round(nv / dt, 1),
        "gpu_busy_pct": round(100 * gpu / 1e9 / dt, 3),
        "processes": len(b["pids"]),
        "threads": len(b["sw"]),
        "pids_changed": a["pids"] != b["pids"],
    }
    busy = b["system"][0] - a["system"][0]
    total = b["system"][1] - a["system"][1]
    out["system_busy_pct_of_all_cores"] = round(100 * busy / total, 2) if total else None
    for name, eb in b["extra"].items():
        ea = a["extra"].get(name)
        if not ea or ea["ticks"] is None or eb["ticks"] is None:
            continue
        ev, env = _switch_delta(ea["sw"], eb["sw"])
        out[name] = {"cpu_pct_of_core": round(100 * (eb["ticks"] - ea["ticks"]) / TICK / dt, 3),
                     "wakeups_per_s": round(ev / dt, 1),
                     "gpu_busy_pct": round(100 * _gpu_delta(ea["gpu_ns"], eb["gpu_ns"]) / 1e9 / dt, 3)}
    return out


def measure_cpu(unit, seconds, during=None):
    """Sample over `seconds`; `during(deadline)` runs in between (input)."""
    extra = {"labwc": labwc_pid()}
    a = cpu_snapshot(unit, extra)
    deadline = a["t"] + seconds
    if during:
        during(deadline)
    left = deadline - time.monotonic()
    if left > 0:
        time.sleep(left)
    b = cpu_snapshot(unit, extra)
    return cpu_delta(a, b)


# ─── logs ─────────────────────────────────────────────────────────────────


class Tail:
    """New JSON lines appended to a file since this was made."""

    def __init__(self, path):
        self.path = path
        self.f = open(path) if os.path.exists(path) else None
        if self.f:
            self.f.seek(0, os.SEEK_END)
        self.buf = ""
        self.seen = []

    def poll(self):
        if self.f is None:
            if not os.path.exists(self.path):
                return []
            self.f = open(self.path)
        data = self.f.read()
        try:
            rotated = os.stat(self.path).st_ino != os.fstat(self.f.fileno()).st_ino
        except OSError:
            rotated = False
        if rotated:
            # The service's log passed 8 MB and became <path>.1 (its JsonLog):
            # what's left of the old file, then the new one from its start.
            # Milestone 015's measurement lost every launch record to this.
            self.f.close()
            self.f = open(self.path)
            data += self.f.read()
        if not data:
            return []
        self.buf += data
        lines = self.buf.split("\n")
        self.buf = lines.pop()
        out = []
        for line in lines:
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
        self.seen += out
        return out

    def wait(self, pred, timeout):
        """The first record (seen before or arriving) matching pred."""
        deadline = time.monotonic() + timeout
        for r in self.seen:
            if pred(r):
                return r
        while True:
            for r in self.poll():
                if pred(r):
                    return r
            if time.monotonic() > deadline:
                return None
            time.sleep(0.01)

    def last(self, pred):
        self.poll()
        for r in reversed(self.seen):
            if pred(r):
                return r
        return None


# ─── the pad ──────────────────────────────────────────────────────────────


class Pad(bench.Pad):
    """The bench's uinput Xbox 360 pad, with left/right on the hat and the
    shoulder buttons."""

    def __init__(self, phys="couchmix-m4m/pad0", settle=2.0):
        super().__init__(phys=phys, settle=settle)
        self.keys.update(lb=self.e.BTN_TL, rb=self.e.BTN_TR)

    def set(self, name, value):
        e = self.e
        if name in ("left", "right"):
            self.ui.write(e.EV_ABS, e.ABS_HAT0X, (-1 if name == "left" else 1) if value else 0)
            self.ui.syn()
        elif name == "confirm":
            super().set("a", value)
        elif name == "back":
            super().set("b", value)
        else:
            super().set(name, value)


def pi_temp():
    out = sh("vcgencmd", "measure_temp")
    try:
        return float(out.split("=")[1].split("'")[0])
    except (IndexError, ValueError):
        return None


def pi_throttled():
    out = sh("vcgencmd", "get_throttled")
    return out.split("=")[-1] if out else None
