"""couchmix-run: a cart in the jail, from a shell.

  python3 -m runner.run CART [--save-dir DIR] [--cache-dir DIR] [--fullscreen] [--print]
                                                                     (from console/)

CART is a cart's tree: manifest.json and its program, as a .cmx unpacks
to. The game's heartbeat goes to COUCHMIX_HEARTBEAT_FD when that's set (a
fd this process inherited), as the supervisor's does. SIGUSR1 pauses the
game and SIGUSR2 resumes it, through the shim; SIGTERM and SIGINT quit it
(SIGTERM to the game, which saves). Exits with the game's exit code, or
dies of the signal that killed it. The jail is offline.

The supervisor doesn't use this: it builds the same jail (jail.Jail) and
runs bwrap itself. This is for tests, tools and developers.
"""

import argparse
import os
import resource
import shutil
import signal
import stat
import subprocess
import sys
import tempfile

try:
    from runner import jail, manifest
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from runner import jail, manifest


def read_manifest(root):
    """Read and parse root/manifest.json with MANIFEST_MAX enforced before full read."""
    mpath = os.path.join(root, "manifest.json")
    try:
        fd = os.open(mpath, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as e:
        raise manifest.Refused("manifest_damaged", f"can't read manifest.json ({e.strerror})") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise manifest.Refused("manifest_damaged", "manifest.json isn't a regular file")
        if st.st_size > manifest.MANIFEST_MAX:
            raise manifest.Refused("manifest_damaged", f"manifest.json is over {manifest.MANIFEST_MAX >> 10} KiB")
        with os.fdopen(fd, "rb") as f:
            fd = -1
            raw = f.read(manifest.MANIFEST_MAX + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    return manifest.Manifest(manifest.loads(raw))


def kill_jail(proc, j):
    """Kill this launch's namespace init and private process group.

    Killing only the outer bwrap process can leave its namespace init
    behind.
    The process group belongs to this launch because Popen creates a new
    session. The namespace init also takes descendants that changed groups.
    """
    child = j.child_pid
    if child is None:
        child = j.read_info(timeout=0.1)
    if child is not None:
        try:
            os.kill(child, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def main(argv=None):
    p = argparse.ArgumentParser(description="Run a cart in the jail.")
    p.add_argument("cart", help="a cart's tree")
    p.add_argument("--save-dir", help="the game's saves (default: a temporary directory)")
    p.add_argument("--cache-dir", help="the game's shader cache, kept between runs (default: none, Mesa's "
                                       "cache is in the jail's /tmp)")
    p.add_argument("--fullscreen", action="store_true")
    p.add_argument("--print", action="store_true", help="print the bwrap command and exit")
    a = p.parse_args(argv)

    tmp = tempfile.mkdtemp(prefix="couchmix-run-")
    j = proc = None
    ctl_r = ctl_w = None
    handlers = {}
    try:
        root = a.cart
        man = read_manifest(root)
        jail.check_program(root, man)
        save = a.save_dir or os.path.join(tmp, "save")
        os.makedirs(save, exist_ok=True)
        hb = os.environ.get("COUCHMIX_HEARTBEAT_FD")
        ctl_r, ctl_w = os.pipe()
        if a.cache_dir:
            os.makedirs(a.cache_dir, exist_ok=True)
        j = jail.Jail(root, save, man, heartbeat_fd=int(hb) if hb else None, control_fd=ctl_r,
                      fullscreen=a.fullscreen, cache_dir=a.cache_dir)
        args, fds = j.build()
        if a.print:
            print(" ".join(args))
            return 0

        game = {"pid": None}

        def pid():
            if game["pid"] is None:
                game["pid"] = j.game_pid(timeout=0.5)
            return game["pid"]

        def relay(signum, _frame):
            try:
                if signum == signal.SIGUSR1:
                    os.write(ctl_w, b"S")
                elif signum == signal.SIGUSR2:
                    os.write(ctl_w, b"R")
                else:
                    os.write(ctl_w, b"Q")
                    gp = pid()
                    if gp:
                        os.kill(gp, signal.SIGTERM)
                    else:
                        kill_jail(proc, j)
            except OSError:
                pass

        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, pass_fds=fds, start_new_session=True)
        j.close()
        os.close(ctl_r)
        ctl_r = None
        for s in (signal.SIGUSR1, signal.SIGUSR2, signal.SIGTERM, signal.SIGINT):
            handlers[s] = signal.signal(s, relay)
        while True:
            try:
                rc = proc.wait()
                break
            except InterruptedError:
                continue
    except (manifest.Refused, OSError, RuntimeError) as error:
        reason = getattr(error, "reason", "jail_failed" if j is not None else "bad_tree")
        print(f"couchmix-run: refused {reason}: {getattr(error, 'detail', error)}", file=sys.stderr)
        return 64
    finally:
        try:
            if proc is not None:
                kill_jail(proc, j)
                proc.wait()
        finally:
            if j is not None:
                j.release()
            for fd in (ctl_r, ctl_w):
                if fd is not None:
                    os.close(fd)
            for signum, previous in handlers.items():
                signal.signal(signum, previous)
            shutil.rmtree(tmp, ignore_errors=True)
    return exit_like(rc)


def exit_like(rc):
    """End the way the game did: with its exit code, or killed by its signal,
    so whatever ran couchmix-run (a shell, a test, a tool) sees a crash or a
    kill as the game's own."""
    sig, code = jail.exit_reason(rc)
    if sig:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        if sig not in (signal.SIGKILL, signal.SIGSTOP):  # can't be caught, so no handler to undo
            signal.signal(sig, signal.SIG_DFL)
        os.kill(os.getpid(), sig)
        return 128 + sig
    return code


if __name__ == "__main__":
    sys.exit(main())
