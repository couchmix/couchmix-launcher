"""Read one run's systemd scope and gamescope frame statistics."""
import math
from pathlib import Path


def scope_path(pid, unit, proc=Path("/proc"), cgroups=Path("/sys/fs/cgroup")):
    if not unit:
        return None
    try:
        for line in (proc / str(pid) / "cgroup").read_text().splitlines():
            if line.startswith("0::/"):
                path = Path(line[4:])
                if unit in path.parts and ".." not in path.parts:
                    return cgroups.joinpath(*path.parts[:path.parts.index(unit) + 1])
    except OSError:
        pass
    return None


def scope_pids(path):
    pids = set()
    if path:
        for entry in path.rglob("cgroup.procs"):
            try:
                pids.update(int(pid) for pid in entry.read_text().splitlines())
            except (OSError, ValueError):
                continue
    return sorted(pids)


def frame_stats(stats):
    try:
        with stats.open("rb") as stream:
            stream.seek(0, 2)
            stream.seek(max(0, stream.tell() - 8192))
            for line in reversed(stream.read().splitlines()):
                if line.startswith(b"fps="):
                    fps = float(line[4:])
                    if math.isfinite(fps) and fps > 0:
                        return fps, 1000 / fps
    except (OSError, ValueError):
        pass
    return None, None


def stats(pid, unit, stats_file):
    scope = scope_path(pid, unit)
    mem = cpu = None
    if scope:
        try:
            mem = int((scope / "memory.current").read_text())
            ticks = dict(row.split() for row in (scope / "cpu.stat").read_text().splitlines())
            cpu = int(ticks["usage_usec"])
        except (OSError, KeyError, ValueError):
            pass
    fps, frametime = frame_stats(stats_file)
    return {"memory_bytes": mem, "cpu_usec": cpu, "pids": scope_pids(scope) or ([pid] if pid else []),
            "fps": fps, "frametime_ms": frametime}
