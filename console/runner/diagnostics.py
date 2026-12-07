"""Read one run's systemd scope and gamescope frame statistics."""
import asyncio
from contextlib import ExitStack
import logging
import math
import os
from pathlib import Path
import time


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
            if time.time() - os.fstat(stream.fileno()).st_mtime > 2:
                return None, None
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


async def capture_steam_stats(process, fifo, stats):
    """Keep only the current FPS sample from the persistent Steam compositor."""
    # Gamescope opens --stats-path once, without O_APPEND. Truncating a file
    # underneath its writer would leave a progressively larger sparse hole.
    loop = asyncio.get_running_loop()
    pending = stats.with_name(stats.name + ".tmp")
    remainder = b""
    write_failed = False

    def drain():
        nonlocal remainder, write_failed
        try:
            data = os.read(fd, 65536)
        except BlockingIOError:
            return
        except OSError as exc:
            loop.remove_reader(fd)
            logging.warning("Reading Steam frame statistics failed: %s", exc)
            return
        lines = (remainder + data).split(b"\n")
        remainder = lines.pop()
        for line in reversed(lines):
            if line.startswith(b"fps="):
                try:
                    pending.write_bytes(line + b"\n")
                    pending.replace(stats)
                    write_failed = False
                except OSError as exc:
                    if not write_failed:
                        logging.warning("Writing Steam frame statistics failed: %s", exc)
                    write_failed = True
                break

    try:
        with ExitStack() as cleanup:
            cleanup.callback(fifo.unlink, missing_ok=True)
            cleanup.callback(pending.unlink, missing_ok=True)
            fd = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
            cleanup.callback(os.close, fd)
            loop.add_reader(fd, drain)
            cleanup.callback(loop.remove_reader, fd)
            await process.wait()
    except OSError as exc:
        logging.warning("Steam frame statistics unavailable: %s", exc)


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
