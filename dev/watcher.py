"""Native OS filesystem watcher with automatic polling fallback (stdlib only).

Backends:
  - macOS:   CoreServices FSEvents (via ctypes + GCD dispatch queue)
  - Linux:   kernel inotify (via ctypes libc, recursive with dynamic subdir watches)
  - Windows: ReadDirectoryChangesW (via ctypes kernel32, overlapped subtree watch)
  - Any OS:  polling fallback (or forced via COUCHMIX_WATCHER=poll)
"""

import ctypes
import errno
import os
import select
import struct
import sys
import threading
import time

FSEVENTS_LATENCY = 0.02


class _PollBackend:
    name = "poll"

    def close(self):
        pass


class _InotifyBackend:
    """Recursive Linux inotify watcher using libc through ctypes."""

    name = "inotify"
    _IN_NONBLOCK = 0x800
    _IN_CLOEXEC = 0x80000
    _IN_MODIFY = 0x00000002
    _IN_ATTRIB = 0x00000004
    _IN_CLOSE_WRITE = 0x00000008
    _IN_MOVED_FROM = 0x00000040
    _IN_MOVED_TO = 0x00000080
    _IN_CREATE = 0x00000100
    _IN_DELETE = 0x00000200
    _IN_DELETE_SELF = 0x00000400
    _IN_MOVE_SELF = 0x00000800
    _IN_Q_OVERFLOW = 0x00004000
    _IN_IGNORED = 0x00008000
    _IN_ISDIR = 0x40000000
    _MASK = (
        _IN_MODIFY | _IN_ATTRIB | _IN_CLOSE_WRITE | _IN_MOVED_FROM | _IN_MOVED_TO
        | _IN_CREATE | _IN_DELETE | _IN_DELETE_SELF | _IN_MOVE_SELF
    )
    _HEADER = struct.Struct("iIII")
    # Skip high-churn git internals that hold thousands of object directories.
    _SKIP_GIT_SUBDIRS = frozenset(("objects", "logs", "refs", "worktrees"))

    def __init__(self, root, on_change, on_overflow_fallback):
        libc = ctypes.CDLL(None, use_errno=True)
        libc.inotify_init1.argtypes = [ctypes.c_int]
        libc.inotify_init1.restype = ctypes.c_int
        libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        libc.inotify_add_watch.restype = ctypes.c_int
        self._libc = libc
        self._root = os.path.abspath(root)
        self._on_change = on_change
        self._on_overflow_fallback = on_overflow_fallback
        self._wd_to_path = {}
        self._path_to_wd = {}
        self._closed = False
        fd = libc.inotify_init1(self._IN_NONBLOCK | self._IN_CLOEXEC)
        if fd < 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
        self._fd = fd
        self._wake_r, self._wake_w = os.pipe()
        try:
            os.set_blocking(self._wake_r, False)
            os.set_blocking(self._wake_w, False)
            self._add_tree(self._root)
        except BaseException:
            self._close_fds()
            raise
        self._thread = threading.Thread(target=self._run, name="couchmix-inotify", daemon=True)
        self._thread.start()

    def _add_dir(self, path):
        if path in self._path_to_wd:
            return
        wd = self._libc.inotify_add_watch(self._fd, os.fsencode(path), self._MASK)
        if wd < 0:
            err = ctypes.get_errno()
            if err in (errno.ENOENT, errno.ENOTDIR, errno.EACCES):
                return
            raise OSError(err, os.strerror(err))
        old = self._wd_to_path.get(wd)
        if old is not None and old != path:
            self._path_to_wd.pop(old, None)
        self._wd_to_path[wd] = path
        self._path_to_wd[path] = wd

    def _add_tree(self, top):
        self._add_dir(top)
        for dirpath, dirnames, _ in os.walk(top, followlinks=False):
            if os.path.basename(dirpath) == ".git":
                dirnames[:] = [d for d in dirnames if d not in self._SKIP_GIT_SUBDIRS]
            for d in list(dirnames):
                full = os.path.join(dirpath, d)
                if os.path.islink(full):
                    dirnames.remove(d)
                    continue
                self._add_dir(full)

    def _run(self):
        while not self._closed:
            try:
                readable, _, _ = select.select([self._fd, self._wake_r], [], [])
            except (OSError, ValueError):
                break
            if self._wake_r in readable:
                break
            if self._fd not in readable:
                continue
            try:
                data = os.read(self._fd, 65536)
            except BlockingIOError:
                continue
            except OSError:
                break
            if not data:
                break
            self._on_change()
            pos = 0
            limit = len(data)
            while pos + self._HEADER.size <= limit:
                wd, mask, _cookie, length = self._HEADER.unpack_from(data, pos)
                pos += self._HEADER.size
                raw_name = data[pos:pos + length]
                pos += length
                if mask & self._IN_Q_OVERFLOW:
                    try:
                        self._add_tree(self._root)
                    except OSError:
                        self._on_overflow_fallback()
                        return
                    self._on_change()
                    continue
                if mask & self._IN_IGNORED:
                    gone = self._wd_to_path.pop(wd, None)
                    if gone is not None and self._path_to_wd.get(gone) == wd:
                        del self._path_to_wd[gone]
                    continue
                if (mask & self._IN_ISDIR) and (mask & (self._IN_CREATE | self._IN_MOVED_TO)):
                    name = os.fsdecode(raw_name.rstrip(b"\0"))
                    parent = self._wd_to_path.get(wd)
                    if parent and name:
                        sub = os.path.join(parent, name)
                        if not os.path.islink(sub):
                            try:
                                self._add_tree(sub)
                            except OSError:
                                self._on_overflow_fallback()
                                return
                            self._on_change()

    def _close_fds(self):
        for attr in ("_fd", "_wake_r", "_wake_w"):
            fd = getattr(self, attr, -1)
            if fd >= 0:
                setattr(self, attr, -1)
                try:
                    os.close(fd)
                except OSError:
                    pass

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._wake_w >= 0:
            try:
                os.write(self._wake_w, b"x")
            except OSError:
                pass
        if hasattr(self, "_thread"):
            self._thread.join(timeout=2.0)
        self._close_fds()


class _FSEventsBackend:
    """macOS CoreServices FSEvents watcher via ctypes + GCD dispatch queue."""

    name = "fsevents"
    _kCFStringEncodingUTF8 = 0x08000100
    _kFSEventStreamEventIdSinceNow = 0xFFFFFFFFFFFFFFFF
    _kFSEventStreamCreateFlagFileEvents = 0x10
    _CALLBACK = ctypes.CFUNCTYPE(
        None,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_uint64),
    )

    def __init__(self, root, on_change):
        cs = ctypes.CDLL("/System/Library/Frameworks/CoreServices.framework/CoreServices")
        libsystem = ctypes.CDLL("/usr/lib/libSystem.B.dylib")

        cs.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        cs.CFStringCreateWithCString.restype = ctypes.c_void_p
        cs.CFArrayCreate.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), ctypes.c_long, ctypes.c_void_p]
        cs.CFArrayCreate.restype = ctypes.c_void_p
        cs.CFRelease.argtypes = [ctypes.c_void_p]
        cs.CFRelease.restype = None

        cs.FSEventStreamCreate.argtypes = [
            ctypes.c_void_p, self._CALLBACK, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_uint64, ctypes.c_double, ctypes.c_uint32,
        ]
        cs.FSEventStreamCreate.restype = ctypes.c_void_p
        cs.FSEventStreamSetDispatchQueue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        cs.FSEventStreamSetDispatchQueue.restype = None
        cs.FSEventStreamStart.argtypes = [ctypes.c_void_p]
        cs.FSEventStreamStart.restype = ctypes.c_bool
        cs.FSEventStreamStop.argtypes = [ctypes.c_void_p]
        cs.FSEventStreamStop.restype = None
        cs.FSEventStreamInvalidate.argtypes = [ctypes.c_void_p]
        cs.FSEventStreamInvalidate.restype = None
        cs.FSEventStreamRelease.argtypes = [ctypes.c_void_p]
        cs.FSEventStreamRelease.restype = None

        libsystem.dispatch_queue_create.argtypes = [ctypes.c_char_p, ctypes.c_void_p]
        libsystem.dispatch_queue_create.restype = ctypes.c_void_p
        libsystem.dispatch_release.argtypes = [ctypes.c_void_p]
        libsystem.dispatch_release.restype = None

        self._cs = cs
        self._libsystem = libsystem
        self._closed = False
        self._stream = None
        self._queue = None

        def callback(*_args):
            on_change()

        # Keep strong reference alive until after FSEventStreamInvalidate.
        self._cb = self._CALLBACK(callback)

        cf_path = cs.CFStringCreateWithCString(None, os.path.abspath(root).encode("utf-8"), self._kCFStringEncodingUTF8)
        if not cf_path:
            raise OSError("CFStringCreateWithCString failed")
        cf_array = None
        try:
            items = (ctypes.c_void_p * 1)(cf_path)
            cf_array = cs.CFArrayCreate(None, items, 1, None)
            if not cf_array:
                raise OSError("CFArrayCreate failed")
            stream = cs.FSEventStreamCreate(
                None,
                self._cb,
                None,
                cf_array,
                self._kFSEventStreamEventIdSinceNow,
                FSEVENTS_LATENCY,
                # Defer the first event as well so a save burst can arrive as a batch.
                self._kFSEventStreamCreateFlagFileEvents,
            )
            if not stream:
                raise OSError("FSEventStreamCreate failed")
            self._stream = stream
        finally:
            if cf_array:
                cs.CFRelease(cf_array)
            cs.CFRelease(cf_path)

        queue = libsystem.dispatch_queue_create(b"couchmix.fsevents", None)
        if not queue:
            cs.FSEventStreamRelease(self._stream)
            self._stream = None
            raise OSError("dispatch_queue_create failed")
        self._queue = queue
        cs.FSEventStreamSetDispatchQueue(self._stream, self._queue)
        if not cs.FSEventStreamStart(self._stream):
            self.close()
            raise OSError("FSEventStreamStart failed")

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._stream:
            self._cs.FSEventStreamStop(self._stream)
            self._cs.FSEventStreamInvalidate(self._stream)
            self._cs.FSEventStreamRelease(self._stream)
            self._stream = None
        if self._queue:
            self._libsystem.dispatch_release(self._queue)
            self._queue = None
        self._cb = None


class _Win32Backend:
    """Windows ReadDirectoryChangesW overlapped recursive subtree watcher."""

    name = "win32"
    _FILE_LIST_DIRECTORY = 0x0001
    _FILE_SHARE_ALL = 0x00000001 | 0x00000002 | 0x00000004
    _OPEN_EXISTING = 3
    _FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    _FILE_FLAG_OVERLAPPED = 0x40000000
    _NOTIFY_FILTER = 0x00000001 | 0x00000002 | 0x00000004 | 0x00000008 | 0x00000010
    _WAIT_OBJECT_0 = 0x00000000
    _INFINITE = 0xFFFFFFFF

    def __init__(self, root, on_change):
        from ctypes import wintypes

        class OVERLAPPED(ctypes.Structure):
            _fields_ = [
                ("Internal", ctypes.c_void_p),
                ("InternalHigh", ctypes.c_void_p),
                ("Offset", wintypes.DWORD),
                ("OffsetHigh", wintypes.DWORD),
                ("hEvent", wintypes.HANDLE),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        ]
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        k32.CreateEventW.restype = wintypes.HANDLE
        k32.ResetEvent.argtypes = [wintypes.HANDLE]
        k32.ResetEvent.restype = wintypes.BOOL
        k32.SetEvent.argtypes = [wintypes.HANDLE]
        k32.SetEvent.restype = wintypes.BOOL
        k32.ReadDirectoryChangesW.argtypes = [
            wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, wintypes.BOOL,
            wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(OVERLAPPED), ctypes.c_void_p,
        ]
        k32.ReadDirectoryChangesW.restype = wintypes.BOOL
        k32.WaitForMultipleObjects.argtypes = [
            wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD,
        ]
        k32.WaitForMultipleObjects.restype = wintypes.DWORD
        k32.GetOverlappedResult.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(OVERLAPPED), ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
        ]
        k32.GetOverlappedResult.restype = wintypes.BOOL
        k32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(OVERLAPPED)]
        k32.CancelIoEx.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL

        self._k32 = k32
        self._wintypes = wintypes
        self._OVERLAPPED = OVERLAPPED
        self._on_change = on_change
        self._closed = False
        invalid = wintypes.HANDLE(-1).value
        handle = k32.CreateFileW(
            os.path.abspath(root),
            self._FILE_LIST_DIRECTORY,
            self._FILE_SHARE_ALL,
            None,
            self._OPEN_EXISTING,
            self._FILE_FLAG_BACKUP_SEMANTICS | self._FILE_FLAG_OVERLAPPED,
            None,
        )
        if not handle or handle == invalid:
            raise ctypes.WinError(ctypes.get_last_error())
        self._handle = handle
        self._io_event = k32.CreateEventW(None, True, False, None)
        self._stop_event = k32.CreateEventW(None, True, False, None)
        if not self._io_event or not self._stop_event:
            self._close_handles()
            raise ctypes.WinError(ctypes.get_last_error())
        self._thread = threading.Thread(target=self._run, name="couchmix-win32-watch", daemon=True)
        self._thread.start()

    def _run(self):
        buf = ctypes.create_string_buffer(65536)
        handles = (self._wintypes.HANDLE * 2)(self._io_event, self._stop_event)
        nbytes = self._wintypes.DWORD()
        while not self._closed:
            self._k32.ResetEvent(self._io_event)
            overlapped = self._OVERLAPPED()
            overlapped.hEvent = self._io_event
            ok = self._k32.ReadDirectoryChangesW(
                self._handle, buf, len(buf), True, self._NOTIFY_FILTER,
                None, ctypes.byref(overlapped), None,
            )
            if not ok:
                break
            res = self._k32.WaitForMultipleObjects(2, handles, False, self._INFINITE)
            if res == self._WAIT_OBJECT_0:
                if self._k32.GetOverlappedResult(self._handle, ctypes.byref(overlapped), ctypes.byref(nbytes), False):
                    self._on_change()
                else:
                    break
            else:
                self._k32.CancelIoEx(self._handle, ctypes.byref(overlapped))
                self._k32.GetOverlappedResult(self._handle, ctypes.byref(overlapped), ctypes.byref(nbytes), True)
                break

    def _close_handles(self):
        for attr in ("_io_event", "_stop_event", "_handle"):
            h = getattr(self, attr, None)
            if h:
                setattr(self, attr, None)
                self._k32.CloseHandle(h)

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._stop_event:
            self._k32.SetEvent(self._stop_event)
        if hasattr(self, "_thread"):
            self._thread.join(timeout=2.0)
        self._close_handles()


class FileWatcher:
    """Native filesystem event watcher with seamless fallback to polling.

    Usage:
        with FileWatcher(project.dir, extra_paths=...) as watcher:
            watcher.clear()
            base = project.scan()
            while True:
                watcher.wait(poll_interval)
                if watcher.changed():
                    watcher.clear()
                    snap = project.scan()
    """

    def __init__(self, root, extra_paths=(), extra_interval=0.5, force_poll=False):
        self.root = os.path.abspath(root)
        self._dirty = threading.Event()
        self._fallback_poll = False
        self._force_poll = bool(force_poll)
        self._extra_paths = tuple(os.path.abspath(os.fspath(p)) for p in extra_paths)
        self._extra_interval = extra_interval
        self._extra_next = 0.0
        self._extra_stamps = self._stat_extra() if self._extra_paths else ()
        self._backend_obj = self._open_backend()

    def _open_backend(self):
        mode = os.environ.get("COUCHMIX_WATCHER", "native").strip().lower()
        if self._force_poll or mode == "poll" or not os.path.isdir(self.root):
            return _PollBackend()
        try:
            if sys.platform == "darwin":
                return _FSEventsBackend(self.root, self._dirty.set)
            if sys.platform.startswith("linux"):
                return _InotifyBackend(self.root, self._dirty.set, self._enter_poll_fallback)
            if sys.platform == "win32":
                return _Win32Backend(self.root, self._dirty.set)
        except (OSError, AttributeError, ValueError):
            pass
        return _PollBackend()

    def _enter_poll_fallback(self):
        self._fallback_poll = True
        self._dirty.set()

    def _stat_extra(self):
        stamps = []
        for path in self._extra_paths:
            try:
                st = os.stat(path)
                stamps.append((st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino))
            except OSError:
                stamps.append(None)
        return tuple(stamps)

    def _check_extra(self):
        if not self._extra_paths:
            return False
        now = time.monotonic()
        if now < self._extra_next:
            return False
        self._extra_next = now + self._extra_interval
        stamps = self._stat_extra()
        if stamps != self._extra_stamps:
            self._extra_stamps = stamps
            self._dirty.set()
            return True
        return False

    @property
    def backend(self):
        return "poll" if self._fallback_poll else self._backend_obj.name

    def mark_dirty(self):
        self._dirty.set()

    def clear(self):
        self._dirty.clear()
        if self._extra_paths:
            self._extra_stamps = self._stat_extra()
            self._extra_next = time.monotonic() + self._extra_interval

    def changed(self):
        if self.backend == "poll":
            return True
        if self._dirty.is_set():
            return True
        return self._check_extra()

    def wait(self, timeout):
        if self.backend == "poll":
            if timeout > 0:
                time.sleep(timeout)
            return True
        if self._dirty.wait(timeout):
            return True
        return self._check_extra()

    def close(self):
        self._backend_obj.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
