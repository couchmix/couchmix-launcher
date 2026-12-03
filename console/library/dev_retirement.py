"""Retire only prior installations named by durable source-update tickets."""

import json
import os
import shutil
import stat
import tempfile
import threading

from library import dev_archive

VERSION = 1
RECORD_LIMIT = 8192
_lock = threading.RLock()
_condition = threading.Condition(_lock)
_mutating = set()
_borrowers = {}
_epochs = {}
_jobs = {}
_running = set()
_again = set()
_recoveries = {}


def _base(path):
    return os.path.abspath(path)


def _digest(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _sync(path):
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _read(path, dir_fd=None):
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=dir_fd)
    with os.fdopen(fd, "rb") as source:
        st = os.fstat(source.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size > RECORD_LIMIT:
            raise ValueError("invalid developer retirement metadata")
        try:
            return json.loads(source.read(RECORD_LIMIT + 1))
        except RecursionError:
            raise ValueError("developer retirement metadata is nested too deeply") from None


def _source(path):
    record = _read(path)
    if record["version"] != VERSION or not _digest(record["sha256"]):
        raise ValueError("invalid developer source identity")
    return record


def set_retirement(base, guard, report):
    with _lock:
        _jobs[_base(base)] = guard, report


def ensure_retirement(base):
    with _lock:
        _jobs.setdefault(_base(base), (lambda target, operation: operation(), lambda **_: None))


class Borrower:
    """Protect selected installations through preparation and caller publication."""

    def __init__(self, base):
        self.base = _base(base)
        self.held = set()
        self.closed = False

    def hold(self, digest):
        if not _digest(digest):
            raise ValueError("invalid developer installation borrower")
        with _condition:
            while (self.base, digest) in _mutating:
                _condition.wait()
            if self.closed:
                raise ValueError("developer installation borrower is closed")
            if digest not in self.held:
                self.held.add(digest)
                key = self.base, digest
                _borrowers[key] = _borrowers.get(key, 0) + 1

    def close(self):
        with _lock:
            if self.closed:
                return
            self.closed = True
            for digest in self.held:
                key = self.base, digest
                _borrowers[key] -= 1
                if not _borrowers[key]:
                    del _borrowers[key]
        retire_pending(self.base)


def note_locator(base, operation):
    """Serialize locator publication with retirement's final reference check."""
    with _lock:
        result = operation()
        key = _base(base)
        _epochs[key] = _epochs.get(key, 0) + 1
        return result


def ticket(base, source_locator, replacement):
    try:
        prior = _source(source_locator)["sha256"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if prior == replacement:
        return None
    home = os.path.join(base, ".installed-v1")
    record = {"version": VERSION, "prior": prior, "replacement": replacement,
              "source": os.path.basename(source_locator)}
    fd, path = tempfile.mkstemp(prefix=".retire-", suffix=".pending", dir=home)
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(record, out, sort_keys=True)
            out.flush()
            os.fsync(out.fileno())
        _sync(home)
        return path
    except BaseException:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        raise


def candidate(base, digest):
    """Record ownership before a candidate can enter the shared SHA path."""
    home = os.path.join(base, ".installed-v1")
    fd, path = tempfile.mkstemp(prefix=".retire-", suffix=".ready", dir=home)
    try:
        with os.fdopen(fd, "w") as out:
            json.dump({"version": VERSION, "kind": "candidate", "candidate": digest}, out)
            out.flush()
            os.fsync(out.fileno())
        _sync(home)
        return path
    except BaseException:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        raise


def clean_previous_fd(owned):
    """Remove an obsolete repair tree only through its installed owner's FD."""
    try:
        previous = os.stat("previous", dir_fd=owned, follow_symlinks=False)
        if not stat.S_ISDIR(previous.st_mode):
            raise ValueError("invalid prior developer installation tree")
        shutil.rmtree("previous", dir_fd=owned)
        os.fsync(owned)
    except FileNotFoundError:
        pass


def ready(path):
    if path is not None:
        target = path.removesuffix(".pending") + ".ready"
        os.replace(path, target)
        _sync(os.path.dirname(path))


def _references(base, digest):
    """Read locators off the control loop; an epoch closes publication races."""
    with _lock:
        epoch = _epochs.get(base, 0)
    sources = os.path.join(base, ".installed-v1", "sources")
    try:
        for name in os.listdir(sources):
            if name.endswith(".json") and _source(os.path.join(sources, name))["sha256"] == digest:
                return epoch, True
    except (OSError, ValueError, KeyError, TypeError):
        return epoch, None
    return epoch, False


def _ticket(path):
    record = _read(path)
    if record.get("kind") == "candidate":
        if record["version"] != VERSION or not _digest(record["candidate"]):
            raise ValueError("invalid owned developer candidate ticket")
        return record
    source = record["source"]
    if (record["version"] != VERSION or not _digest(record["prior"])
            or not _digest(record["replacement"]) or record["prior"] == record["replacement"]
            or not isinstance(source, str) or not source.endswith(".json") or not _digest(source[:-5])):
        raise ValueError("invalid developer retirement ticket")
    return record


def _recover(base, path, record):
    sources = os.path.join(base, ".installed-v1", "sources")
    source = os.path.join(sources, record["source"])
    if _source(source)["sha256"] == record["prior"]:
        return None
    # Recovery finishes the interrupted locator commit before making its
    # prior installation eligible for retirement.
    _sync(sources)
    if _source(source)["sha256"] == record["prior"]:
        return None
    ready(path)
    return path.removesuffix(".pending") + ".ready"


def _keep_candidate(base, path, digest, epoch, guard, report):
    target = os.path.join(base, ".installed-v1", digest)
    key = base, digest

    def claim():
        with _lock:
            if _borrowers.get(key, 0) or _epochs.get(base, 0) != epoch:
                return None
            owned = os.open(target, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                            | getattr(os, "O_NOFOLLOW", 0))
            _mutating.add(key)
            return owned

    owned = guard(target, claim)
    if owned is None or owned is False:
        return
    try:
        committed = _read("published.json", dir_fd=owned)
        if committed != {"version": VERSION, "sha256": digest}:
            raise ValueError("owned developer candidate is not committed")
        clean_previous_fd(owned)
        # A visible source locator may belong to a cancelled publisher.
        # Finish its directory sync before discarding candidate ownership.
        _sync(os.path.join(base, ".installed-v1", "sources"))
        os.unlink(path)
        _sync(os.path.dirname(path))
        report(phase="candidate_retained", sha256=digest)
    finally:
        os.close(owned)
        with _condition:
            _mutating.discard(key)
            _condition.notify_all()


def _unlink_shared_verified(trash):
    """Unlink shared verified hardlinks under F_RDLCK so surviving trees skip rehashing."""
    try:
        receipt_fd = os.open(os.path.join(trash, "installed.json"),
                             os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return
    try:
        with os.fdopen(receipt_fd, "rb") as source:
            st = os.fstat(source.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_size > 16 * 1024 * 1024:
                return
            receipt = json.loads(source.read(16 * 1024 * 1024 + 1))
        hashes = receipt.get("content_sha256")
        required = receipt.get("required")
        if not isinstance(hashes, dict) or not isinstance(required, dict):
            return
        root_fd = os.open(os.path.join(trash, "root"), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except (OSError, ValueError, TypeError):
        return
    try:
        for name, digest in hashes.items():
            if not isinstance(name, str) or not _digest(digest):
                continue
            expected = required.get(name)
            if not isinstance(expected, list) or len(expected) != 4:
                continue
            parts = name.split("/")
            if any(not p or p in (".", "..") for p in parts):
                continue
            parent = os.dup(root_fd)
            try:
                for part in parts[:-1]:
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                    os.close(parent)
                    parent = child
                fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                try:
                    before = os.fstat(fd)
                    if not stat.S_ISREG(before.st_mode) or before.st_nlink <= 1:
                        continue
                    # Only carry forward a digest proven for this exact inode.
                    # Stat-only legacy receipts cannot seed the content cache.
                    if not dev_archive.is_verified_inode(dev_archive.inode_identity(before), digest):
                        continue
                    with dev_archive.hold_read_lease(fd) as intact:
                        if not intact() or dev_archive.inode_identity(os.fstat(fd)) != dev_archive.inode_identity(before):
                            continue
                        os.unlink(parts[-1], dir_fd=parent)
                        if not intact():
                            continue
                        after = os.fstat(fd)
                        if (after.st_nlink == before.st_nlink - 1
                                and (after.st_size, after.st_mode, after.st_mtime_ns) == (
                                    before.st_size, before.st_mode, before.st_mtime_ns)):
                            dev_archive.record_verified_inode(after, digest)
                finally:
                    os.close(fd)
            except OSError:
                pass
            finally:
                os.close(parent)
    finally:
        os.close(root_fd)


def _retire(base, path, record, guard, report):
    is_candidate = record.get("kind") == "candidate"
    digest = record["candidate"] if is_candidate else record["prior"]
    epoch, referenced = _references(base, digest)
    if referenced is None:
        return
    if referenced:
        if is_candidate:
            _keep_candidate(base, path, digest, epoch, guard, report)
        return
    home = os.path.join(base, ".installed-v1")
    target = os.path.join(home, digest)
    trash = tempfile.mkdtemp(prefix=".prepare-retired-", dir=base)
    os.rmdir(trash)

    def move():
        with _lock:
            if (_borrowers.get((base, digest), 0) or (base, digest) in _mutating
                    or _epochs.get(base, 0) != epoch):
                return False
            try:
                if not stat.S_ISDIR(os.stat(target, follow_symlinks=False).st_mode):
                    return False
                os.replace(target, trash)
            except FileNotFoundError:
                return "missing"
            return "moved"

    result = guard(target, move)
    if not result:
        return
    if result == "moved":
        _sync(home)
        _sync(base)
        _unlink_shared_verified(trash)
        shutil.rmtree(trash)
    os.unlink(path)
    _sync(home)
    report(phase="retired", sha256=digest)


def retirement_snapshot(base):
    home = os.path.join(base, ".installed-v1")
    if not os.path.isdir(home):
        return []
    return [os.path.join(home, name) for name in os.listdir(home)
            if name.startswith(".retire-") and name.endswith(".pending")]


def _run_ticket(base, home, name, recovery, guard, report):
    path = os.path.join(home, name)
    try:
        record = _ticket(path)
        if name.endswith(".pending"):
            if path not in recovery:
                return
            path = _recover(base, path, record)
            if path is None:
                return
        _retire(base, path, record, guard, report)
    except (OSError, ValueError, KeyError, TypeError) as error:
        report(phase="retirement_deferred", error=str(error))


def retire_pending(base, recover=False, recovery_paths=None):
    base = _base(base)
    recovery = set(retirement_snapshot(base) if recovery_paths is None else recovery_paths) if recover else set()
    with _lock:
        if recovery:
            _recoveries.setdefault(base, set()).update(recovery)
        if base not in _jobs:
            return
        if base in _running:
            _again.add(base)
            return
        _running.add(base)
    try:
        while True:
            with _lock:
                _again.discard(base)
                recovery = _recoveries.pop(base, set())
                guard, report = _jobs[base]
            home = os.path.join(base, ".installed-v1")
            if not os.path.isdir(home):
                return
            for name in os.listdir(home):
                if not name.startswith(".retire-") or not name.endswith((".ready", ".pending")):
                    continue
                _run_ticket(base, home, name, recovery, guard, report)
            with _lock:
                if base not in _again:
                    break
    finally:
        with _lock:
            _running.discard(base)
