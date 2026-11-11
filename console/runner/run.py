"""couchmix-run: a cart in the jail, from a shell (docs/MILESTONE_021.md).

  python3 -m runner.run CART [--save-dir DIR] [--cache-dir DIR] [--fullscreen] [--print]
      [--allow-network HOST:PORT/PROTO]...                           (from console/)

CART is a cart's tree (manifest.json and its program) or a .cmx, which is
unpacked to a temporary directory first. The game's heartbeat goes to
COUCHMIX_HEARTBEAT_FD when that's set (a fd this process inherited), as the
supervisor's does. SIGUSR1 pauses the game and SIGUSR2 resumes it, through
the shim; SIGTERM and SIGINT quit it (SIGTERM to the game, which saves).
Exits with the game's exit code, or dies of the signal that killed it.

The supervisor doesn't use this: it builds the same jail (jail.Jail) and
runs bwrap itself. This is for tests, tools and developers.
Networking is off unless every manifest endpoint is explicitly granted
for this invocation. Games use normal sockets; there are no proxy settings.
"""

import argparse
import os
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import zipfile

try:
    from runner import jail, manifest, network_grant, network_policy
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from runner import jail, manifest, network_grant, network_policy


def unpack(cmx, dest):
    """A .cmx into dest: regular files and directories, inside the tree."""
    with zipfile.ZipFile(cmx) as z:
        for zi in z.infolist():
            name = zi.filename.rstrip("/")
            if not manifest.path_inside(name):
                raise manifest.Refused("bad_tree", f"{zi.filename!r} isn't a path inside the cart")
            mode = zi.external_attr >> 16
            if mode and (mode & 0o170000) not in (0, 0o100000, 0o040000):
                raise manifest.Refused("bad_tree", f"{name} isn't a regular file")
            path = os.path.join(dest, *name.split("/"))
            if zi.is_dir():
                os.makedirs(path, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with z.open(zi) as src, open(path, "xb") as out:
                shutil.copyfileobj(src, out)
            os.chmod(path, 0o755 if mode & 0o111 else 0o644)


def grant_endpoint(value):
    try:
        return network_grant.endpoint(value)
    except network_policy.PolicyError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def kill_jail(proc, j):
    """Kill this launch's namespace init and private process group.

    Killing only the outer bwrap process can leave its namespace init
    behind, including while it is waiting on the network startup barrier.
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
    p.add_argument("cart", help="a cart tree or a .cmx")
    p.add_argument("--save-dir", help="the game's saves (default: a temporary directory)")
    p.add_argument("--cache-dir", help="the game's shader cache, kept between runs (default: none, Mesa's "
                                       "cache is in the jail's /tmp)")
    p.add_argument("--fullscreen", action="store_true")
    p.add_argument("--print", action="store_true", help="print the bwrap command and exit")
    p.add_argument("--allow-network", action="append", type=grant_endpoint, default=[], metavar="HOST:PORT/PROTO",
                   help="grant one declared endpoint for this run; repeat for all endpoints (default: offline)")
    a = p.parse_args(argv)

    tmp = tempfile.mkdtemp(prefix="couchmix-run-")
    j = proc = session = None
    ctl_r = ctl_w = None
    handlers = {}
    try:
        root = a.cart
        if os.path.isfile(root):
            root = os.path.join(tmp, "root")
            os.mkdir(root)
            unpack(a.cart, root)
        with open(os.path.join(root, "manifest.json"), "rb") as f:
            man = manifest.Manifest(manifest.loads(f.read()))
        enabled = network_grant.matches_manifest(a.allow_network, man.endpoints)
        jail.check_program(root, man)
        save = a.save_dir or os.path.join(tmp, "save")
        os.makedirs(save, exist_ok=True)
        hb = os.environ.get("COUCHMIX_HEARTBEAT_FD")
        ctl_r, ctl_w = os.pipe()
        if a.cache_dir:
            os.makedirs(a.cache_dir, exist_ok=True)
        j = jail.Jail(root, save, man, heartbeat_fd=int(hb) if hb else None, control_fd=ctl_r,
                      fullscreen=a.fullscreen, cache_dir=a.cache_dir, network=enabled)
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
                    else:  # still behind the startup barrier
                        kill_jail(proc, j)
            except OSError:
                pass

        proc = subprocess.Popen(args, pass_fds=fds, start_new_session=True)
        j.close()
        os.close(ctl_r)
        ctl_r = None
        for s in (signal.SIGUSR1, signal.SIGUSR2, signal.SIGTERM, signal.SIGINT):
            handlers[s] = signal.signal(s, relay)
        if enabled:
            try:
                from runner.network import NetworkSession
                child = j.read_info(timeout=2)
                if child is None:
                    raise RuntimeError("the jail didn't report its network namespace")
                session = NetworkSession(child, man.endpoints, namespace_ids=j.namespace_ids)
                session.start(timeout=10)
                if proc.poll() is not None:
                    raise RuntimeError("the jail exited during network setup")
                j.release_network()
            except Exception as error:
                print(f"couchmix-run: refused network_setup_failed: {error}", file=sys.stderr)
                return 64
        while True:
            try:
                rc = proc.wait()
                break
            except InterruptedError:
                continue
    except (manifest.Refused, network_policy.PolicyError, OSError, RuntimeError) as error:
        reason = getattr(error, "reason", "network_grant_mismatch" if isinstance(error, network_policy.PolicyError)
                         else "jail_failed" if j is not None else "bad_tree")
        print(f"couchmix-run: refused {reason}: {getattr(error, 'detail', error)}", file=sys.stderr)
        return 64
    finally:
        # bwrap treats EOF on its barrier as permission to run. Kill and
        # reap a failed launch before releasing any of the jail's fds.
        # Even a normal outer exit can leave descendants in its group.
        try:
            if proc is not None:
                kill_jail(proc, j)
                proc.wait()
        finally:
            try:
                if session is not None:
                    session.close()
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
    so the supervisor sees a crash or a kill as the game's own."""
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
