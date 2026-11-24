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
import stat
import string
import struct
import subprocess
import sys
import tempfile
import zipfile
import zlib

try:
    from runner import jail, manifest, network_grant, network_policy
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from runner import jail, manifest, network_grant, network_policy

MiB = 1 << 20
GiB = 1 << 30
CART_MAX_BYTES = 16 * GiB
ENTRY_MAX_BYTES = 512 * MiB
TOTAL_MAX_BYTES = 64 * GiB
DIRECTORY_MAX_BYTES = 64 * MiB
MAX_ENTRIES = 100_000
NAME_PART_MAX = 255
NAME_MAX = 4000
ZIP_MAGIC = b"PK\x03\x04"
_ZIP32_MAX = 0xFFFFFFFF
_LOCAL_HEADER = 30
_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


def _check_central_directory(cmx, archive_size, *, max_entries, max_directory_bytes):
    with open(cmx, "rb") as f:
        if f.read(4) != ZIP_MAGIC:
            raise manifest.Refused("not_a_zip", "this isn't a cartridge (it isn't a zip archive)")
        try:
            end = zipfile._EndRecData(f)
        except OSError:
            end = None
        if not end:
            raise manifest.Refused("zip_damaged", "the cartridge's archive is damaged (no central directory)")
        size_cd, offset_cd = end[zipfile._ECD_SIZE], end[zipfile._ECD_OFFSET]
        if size_cd > max_directory_bytes:
            raise manifest.Refused("too_large", f"the cartridge's directory is over {max_directory_bytes} bytes")
        if end[zipfile._ECD_SIGNATURE] == zipfile.stringEndArchive64:
            start = offset_cd
            f.seek(start)
            if size_cd and f.read(4) != b"PK\x01\x02":
                raise manifest.Refused("zip_ambiguous", "the cartridge has data in front of its archive")
        else:
            start = end[zipfile._ECD_LOCATION] - size_cd
        if start < 0:
            raise manifest.Refused("zip_damaged", "the cartridge's archive is damaged (bad central directory)")
        f.seek(start)
        n = pos = 0
        while pos < size_cd:
            hdr = f.read(46)
            if len(hdr) < 46 or hdr[:4] != b"PK\x01\x02":
                raise manifest.Refused("zip_damaged", "the cartridge's archive is damaged (bad central directory)")
            name_len, extra_len, comment_len = struct.unpack_from("<HHH", hdr, 28)
            comp, = struct.unpack_from("<I", hdr, 20)
            local, = struct.unpack_from("<I", hdr, 42)
            if comp != _ZIP32_MAX and local != _ZIP32_MAX and local + _LOCAL_HEADER + comp > archive_size:
                nm = f.read(name_len).decode("utf-8", "replace")
                raise manifest.Refused("zip_damaged", f"the cartridge's archive is damaged ({nm!r} is past its end)")
            f.seek(name_len + extra_len + comment_len, os.SEEK_CUR)
            pos += 46 + name_len + extra_len + comment_len
            n += 1
            if n > max_entries:
                raise manifest.Refused("too_large", f"the cartridge has more than {max_entries} files")


def read_manifest(root, *, allow_internal_runtime=False):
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
    return manifest.Manifest(manifest.loads(raw), allow_internal_runtime=allow_internal_runtime)


def check_bundled_libs(root, man):
    """Validate every bundled lib/*.so* in root with manifest.check_shared_lib."""
    lib_root = os.path.join(root, "lib")
    try:
        st_lib = os.lstat(lib_root)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(st_lib.st_mode) or not stat.S_ISDIR(st_lib.st_mode):
        raise manifest.Refused("bad_tree", "lib isn't a directory")
    for dirpath, dirnames, filenames in os.walk(lib_root, followlinks=False):
        for d in list(dirnames):
            full_d = os.path.join(dirpath, d)
            if os.path.islink(full_d):
                rel_d = os.path.relpath(full_d, root).replace(os.sep, "/")
                raise manifest.Refused("bad_tree", f"{rel_d} is a symlink")
        dirnames.sort()
        for fn in sorted(filenames):
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            st = os.lstat(full)
            if stat.S_ISLNK(st.st_mode):
                raise manifest.Refused("bad_tree", f"{rel} is a symlink")
            if not stat.S_ISREG(st.st_mode):
                raise manifest.Refused("bad_tree", f"{rel} isn't a regular file")
            if rel != man.exec[0] and manifest.is_bundled_lib(rel):
                fd = os.open(full, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
                try:
                    fstat = os.fstat(fd)
                    manifest.check_shared_lib(lambda off, n, _fd=fd: os.pread(_fd, n, off),
                                              fstat.st_size, f"the library {rel}")
                finally:
                    os.close(fd)


def unpack(cmx, dest, *, max_cart_bytes=CART_MAX_BYTES, max_entries=MAX_ENTRIES,
           max_entry_bytes=ENTRY_MAX_BYTES, max_total_bytes=TOTAL_MAX_BYTES,
           max_directory_bytes=DIRECTORY_MAX_BYTES):
    """A .cmx into dest: archive caps, manifest cap, and bundled shared libraries enforced."""
    archive_size = os.path.getsize(cmx)
    if archive_size > max_cart_bytes:
        raise manifest.Refused("too_large", f"the cartridge is over {max_cart_bytes} bytes")
    _check_central_directory(cmx, archive_size, max_entries=max_entries, max_directory_bytes=max_directory_bytes)
    try:
        z = zipfile.ZipFile(cmx)
    except (zipfile.BadZipFile, OSError, ValueError, EOFError) as e:
        raise manifest.Refused("zip_damaged", f"the cartridge's archive is damaged ({e})") from None
    with z:
        infos = z.infolist()
        if len(infos) > max_entries:
            raise manifest.Refused("too_large", f"the cartridge has {len(infos)} files; the limit is {max_entries}")
        names, folded, files, dirs = set(), set(), {}, set()
        declared_total = 0
        for zi in infos:
            if zi.filename in names:
                raise manifest.Refused("zip_ambiguous", f"the cartridge has two files named {zi.filename!r}")
            keys = {zi.filename.translate(_ASCII_LOWER), zi.filename.casefold()}
            if keys & folded:
                raise manifest.Refused("zip_ambiguous",
                                       f"the cartridge has two files whose names differ only in case ({zi.filename!r})")
            names.add(zi.filename)
            folded |= keys
            if zi.flag_bits & 0x1:
                raise manifest.Refused("zip_unsupported", f"{zi.filename!r} in the cartridge is encrypted")
            if zi.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise manifest.Refused("zip_unsupported",
                                       f"{zi.filename!r} uses unsupported compression method {zi.compress_type}")
            if zi.file_size > max_entry_bytes:
                raise manifest.Refused("file_too_large",
                                       f"{zi.filename!r} unpacks to {zi.file_size} bytes; the limit is {max_entry_bytes}")
            declared_total += zi.file_size
            if declared_total > max_total_bytes:
                raise manifest.Refused("too_large",
                                       f"the cartridge unpacks to over {max_total_bytes} bytes")
            is_dir = zi.filename.endswith("/")
            rel = zi.filename[:-1] if is_dir else zi.filename
            if not manifest.path_inside(rel):
                raise manifest.Refused("bad_tree", f"{zi.filename!r} isn't a path inside the cart")
            if len(rel.encode()) > NAME_MAX or any(len(p.encode()) > NAME_PART_MAX for p in rel.split("/")):
                raise manifest.Refused("bad_tree", f"{zi.filename[:200]!r} in the cartridge is too long")
            kind = stat.S_IFMT(zi.external_attr >> 16)
            if kind == stat.S_IFLNK:
                raise manifest.Refused("bad_tree", f"{rel} is a symlink")
            if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise manifest.Refused("bad_tree", f"{rel} isn't a regular file")
            if kind and (kind == stat.S_IFDIR) != is_dir:
                raise manifest.Refused("bad_tree", f"{rel} has a mismatched file type")
            if is_dir:
                if zi.file_size:
                    raise manifest.Refused("bad_tree", f"{zi.filename!r} is a directory with data in it")
                dirs.add(rel)
            else:
                files[rel] = zi
            parts = rel.split("/")
            dirs.update("/".join(parts[:k]) for k in range(1, len(parts)))
        if infos and min(i.header_offset for i in infos) != 0:
            raise manifest.Refused("zip_ambiguous", "the cartridge has data in front of its archive")
        both = dirs & files.keys()
        if both:
            raise manifest.Refused("bad_tree", f"{min(both)!r} is both a file and a directory")

        man_info = files.get("manifest.json")
        if man_info is None:
            raise manifest.Refused("manifest_damaged", "the cartridge has no manifest.json")
        if man_info.file_size > manifest.MANIFEST_MAX:
            raise manifest.Refused("manifest_damaged",
                                   f"manifest.json is over {manifest.MANIFEST_MAX >> 10} KiB")
        try:
            with z.open(man_info) as mf_stream:
                man_raw = mf_stream.read(manifest.MANIFEST_MAX + 1)
        except (zipfile.BadZipFile, OSError, EOFError, ValueError, zlib.error) as e:
            raise manifest.Refused("zip_damaged", f"manifest.json can't be read ({e})") from None
        man = manifest.Manifest(manifest.loads(man_raw))

        for d in sorted(dirs):
            os.makedirs(os.path.join(dest, *d.split("/")), mode=0o755, exist_ok=True)
        total_written = 0
        for zi in infos:
            if zi.filename.endswith("/"):
                continue
            rel = zi.filename
            mode = zi.external_attr >> 16
            fmode = 0o755 if (mode & 0o111) or rel == man.exec[0] else 0o644
            path = os.path.join(dest, *rel.split("/"))
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            with os.fdopen(fd, "wb") as out:
                entry_written = 0
                try:
                    with z.open(zi) as src:
                        while True:
                            step = min(
                                MiB,
                                zi.file_size - entry_written + 1,
                                max_entry_bytes - entry_written + 1,
                                max_total_bytes - total_written + 1,
                            )
                            chunk = src.read(max(1, step))
                            if not chunk:
                                break
                            entry_written += len(chunk)
                            total_written += len(chunk)
                            if entry_written > max_entry_bytes:
                                raise manifest.Refused("file_too_large",
                                                       f"{rel!r} unpacks to over {max_entry_bytes} bytes")
                            if total_written > max_total_bytes:
                                raise manifest.Refused("too_large",
                                                       f"the cartridge unpacks to over {max_total_bytes} bytes")
                            if entry_written > zi.file_size:
                                raise manifest.Refused("zip_damaged",
                                                       f"{rel!r} in the cartridge exceeds its declared size")
                            out.write(chunk)
                        if (zi.compress_type == zipfile.ZIP_DEFLATED
                                and hasattr(src, "_decompressor")
                                and not src._decompressor.eof):
                            raise manifest.Refused("zip_damaged",
                                                   f"{rel!r} in the cartridge exceeds its declared size")
                except (zipfile.BadZipFile, EOFError, ValueError, zlib.error) as e:
                    raise manifest.Refused("zip_damaged", f"{rel!r} in the cartridge is damaged ({e})") from None
                if entry_written != zi.file_size:
                    raise manifest.Refused("zip_damaged",
                                           f"{rel!r} in the cartridge is shorter than its declared size")
                out.flush()
                os.fchmod(out.fileno(), fmode)
        check_bundled_libs(dest, man)
        return man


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
            man = unpack(a.cart, root)
        else:
            man = read_manifest(root)
            check_bundled_libs(root, man)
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

        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, pass_fds=fds, start_new_session=True)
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
