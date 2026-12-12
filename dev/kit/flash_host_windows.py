"""Windows storage discovery, volume locking, and a UAC-scoped writer."""
import contextlib
import ctypes
from ctypes import wintypes as wt
import json
import os
import re
import subprocess
import sys
import time

from cli_common import Fail, clean_text, say
from kit.flash_host import BLOCK, BOOT_IDS, GADGET, Disk, DiscoveryPending, Recovery, best_effort_eject, command, _same_disk


def _powershell(script):
    prefix = ("$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
              "function prop($id,$key) { (Get-PnpDeviceProperty -InstanceId $id -KeyName $key "
              "-ErrorAction SilentlyContinue).Data }; ")
    executable = os.path.join(os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    data = command(executable, "-NoProfile", "-NonInteractive", "-Command",
                   prefix + "$rows=@(& { " + script + " }); ConvertTo-Json -Depth 5 -Compress -InputObject $rows")
    return json.loads(data.decode("utf-8-sig"))


def recovery():
    rows = _powershell(r"""
    Get-PnpDevice -PresentOnly | Where-Object {
        $_.InstanceId -match '^USB\\VID_(0A5C&PID_2712|2207&PID_350B|18D1&PID_D00D)\\'
    } | ForEach-Object {
        $loc = @(prop $_.InstanceId DEVPKEY_Device_LocationPaths)
        [pscustomobject]@{id=$_.InstanceId; location=$loc[0];
            problem=(prop $_.InstanceId DEVPKEY_Device_ProblemCode);
            service=(prop $_.InstanceId DEVPKEY_Device_Service)}
    }""")
    found = []
    for row in rows:
        ids = re.match(r"USB\\VID_(\w{4})&PID_(\w{4})\\", row["id"], re.I)
        board = BOOT_IDS[tuple(s.lower() for s in ids.groups())]
        service = str(row["service"] or "").casefold()
        problem = row["problem"]
        if problem == 1:
            raise DiscoveryPending("Waiting for Windows to configure the recovery device")
        if problem == 14:
            raise Fail(f"Windows requires a restart before using the {board} recovery device. "
                       "Restart Windows, reconnect the board in recovery mode and retry.")
        if problem not in (None, 0, 28):
            raise Fail(f"The {board} recovery device reports Windows problem {problem}. "
                       "Resolve it in Device Manager and reconnect the board.")
        if problem is None and not service:
            raise DiscoveryPending("Waiting for Windows to identify the recovery device's driver")
        missing = problem == 28 or not service
        if service and service not in {"winusb", "libusbk", "libusb0"}:
            raise Fail(f"Windows has {clean_text(service)} bound to the {board} recovery device "
                       f"(problem {row['problem']}). Select a working WinUSB driver in Device Manager.")
        if not row["location"]:
            raise DiscoveryPending("Waiting for Windows to identify the recovery device's USB port")
        found.append(Recovery(board, row["location"], not missing, missing))
    return found


def disks():
    rows = _powershell(r"""
    $hardware = @(Get-CimInstance Win32_DiskDrive)
    $storage = @{}
    $admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
             ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if ($admin) {
        # Authoritative safety/volume inventory before the privileged write.
        Get-Disk | ForEach-Object { $storage[[int]$_.Number] = $_ }
    } else {
        # The Storage provider can deny Get-Disk to a standard account.
        # Win32_DiskDrive and its partition associations support discovery
        # before UAC. The helper repeats discovery with Get-Disk after UAC.
        $os = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='$env:SystemDrive'"
        $osParts = @(Get-CimAssociatedInstance -InputObject $os -Association Win32_LogicalDiskToPartition)
        if (!$osParts.Count) { throw 'Cannot identify the Windows system drive' }
        $boot = @($osParts.DiskIndex)
        # BootPartition can mean an active MBR partition on a USB stick.
        # The elevated writer independently checks the system/boot disk flags.
    }
    $hardware | ForEach-Object {
        $hw = $_; $number = [int]$hw.Index
        if (!$hw.PNPDeviceID -or $null -eq $hw.Index) { return }
        $parts = @()
        if ($admin) {
            $d = $storage[$number]
            if (!$d -or $d.BusType -notin ('USB','SD','MMC') -or $d.IsBoot -or $d.IsSystem -or
                $d.IsReadOnly -or $d.IsOffline -or $d.IsClustered -or !$d.Size) { return }
            if ($d.NumberOfPartitions -gt 0) {
                try { $parts = @(Get-Partition -DiskNumber $number) }
                catch {
                    if ($_.CategoryInfo.Category -eq 'ObjectNotFound') { return }
                    throw
                }
                if ($parts.Count -ne $d.NumberOfPartitions) { return }
            }
            if ($parts | Where-Object { $_.IsBoot -or $_.IsSystem -or $_.DriveLetter -eq $env:SystemDrive[0] }) {
                return
            }
            if ($d.BusType -eq 'MMC' -and $hw.MediaType -notlike '*Removable*') { return }
            $size=$d.Size; $sector=$d.LogicalSectorSize
        } else {
            if ($boot -contains $number -or !$hw.Size) { return }
            $size=$hw.Size; $sector=$hw.BytesPerSector
        }
        $id = $hw.PNPDeviceID; $usb = ''; $loc = ''
        for ($i=0; $id -and $i -lt 16; $i++) {
            if ($id -match '^USB\\VID_[0-9A-F]{4}&PID_[0-9A-F]{4}\\') {
                $usb = $id; $loc = @(prop $id DEVPKEY_Device_LocationPaths)[0]; break
            }
            $id = prop $id DEVPKEY_Device_Parent
        }
        if (!$admin -and !$usb -and $hw.PNPDeviceID -notlike 'SD\*') { return }
        $vols = @($parts | ForEach-Object { $_.AccessPaths } |
                  Where-Object { $_ -and $_.StartsWith('\\?\Volume{') } | Sort-Object -Unique)
        foreach ($p in $parts) {
            if ($p.DriveLetter -and !@($p.AccessPaths | Where-Object {
                $_ -and $_.StartsWith('\\?\Volume{')
            }).Count) { throw 'Cannot identify a mounted volume to lock' }
        }
        $arrival = prop $hw.PNPDeviceID DEVPKEY_Device_LastArrivalDate
        [pscustomobject]@{number=$number; size=$size; model=$hw.Model; instance=$hw.PNPDeviceID; sector=$sector;
            serial=$hw.SerialNumber; arrival=[string]$arrival.Ticks; usb=$usb; location=$loc; volumes=$vols}
    }""")
    found = []
    for row in rows:
        if (not row.get("size") or not row.get("sector") or row.get("number") is None
                or not row.get("instance") or not row.get("arrival") or not isinstance(row.get("volumes"), list)
                or (row.get("usb") and not row.get("location"))):
            continue
        usb = re.match(r"USB\\VID_(\w{4})&PID_(\w{4})\\", row.get("usb") or "", re.I)
        gadget = usb is not None and tuple(s.lower() for s in usb.groups()) == GADGET
        identity = json.dumps([row["instance"], row["serial"], row["arrival"]], separators=(",", ":"))
        found.append(Disk(r"\\.\PhysicalDrive" + str(int(row["number"])), int(row["size"]),
                          clean_text(row["model"], 100), identity, row["location"] or "", gadget,
                          tuple(row["volumes"]), int(row["sector"])))
    return found


def _api(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.argtypes = args
    fn.restype = result
    return fn


def _kernel():
    return ctypes.WinDLL("kernel32", use_last_error=True)


def _checked(ok):
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    return ok


def _close(handle):
    _checked(_api(_kernel(), "CloseHandle", wt.BOOL, wt.HANDLE)(handle))


def _control(handle, code):
    returned = wt.DWORD()
    fn = _api(_kernel(), "DeviceIoControl", wt.BOOL, wt.HANDLE, wt.DWORD, wt.LPVOID, wt.DWORD,
              wt.LPVOID, wt.DWORD, ctypes.POINTER(wt.DWORD), wt.LPVOID)
    _checked(fn(handle, code, None, 0, None, 0, ctypes.byref(returned), None))


def _open_device(path):
    create = _api(_kernel(), "CreateFileW", wt.HANDLE, wt.LPCWSTR, wt.DWORD, wt.DWORD,
                  wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE)
    handle = create(path, 0xc0000000, 3, None, 3, 0, None)  # read/write, shared, OPEN_EXISTING
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return handle


def _lock_volume(path):
    # Explorer and antivirus can briefly hold a new volume during automount.
    # Retry only busy/access failures and keep the successfully locked handle.
    deadline = time.monotonic() + 5
    while True:
        try:
            handle = _open_device(path)
            try:
                _control(handle, 0x00090018)  # FSCTL_LOCK_VOLUME
            except BaseException:
                _close(handle)
                raise
            return handle
        except OSError as exc:
            if exc.winerror not in (5, 32, 33):
                raise
            if time.monotonic() >= deadline:
                raise Fail("Windows couldn't lock a volume on the target. Close File Explorer windows "
                           "and any applications using the drive, then retry.") from exc
            time.sleep(0.25)


@contextlib.contextmanager
def target(disk):
    current = _same_disk(disk)
    locked = set(current.mounts)
    with contextlib.ExitStack() as stack:
        for volume in current.mounts:
            if not re.fullmatch(r"\\\\\?\\Volume\{[0-9a-fA-F-]{36}\}\\", volume):
                raise Fail("Windows returned an unrecognized volume path")
            handle = _lock_volume(volume.rstrip("\\"))
            stack.callback(_close, handle)
            _control(handle, 0x00090020)  # FSCTL_DISMOUNT_VOLUME
        raw = _open_device(disk.path)
        stack.callback(_close, raw)
        current = _same_disk(disk)
        if set(current.mounts) - locked:
            raise Fail("A new volume appeared while locking the selected disk")
        # Windows can treat a raw DASD handle as noncached even without
        # FILE_FLAG_NO_BUFFERING. Give WriteFile sector-aligned buffers.
        k = _kernel()
        allocate = _api(k, "VirtualAlloc", wt.LPVOID, wt.LPVOID, ctypes.c_size_t, wt.DWORD, wt.DWORD)
        buffer = _checked(allocate(None, BLOCK, 0x3000, 0x04))
        release = _api(k, "VirtualFree", wt.BOOL, wt.LPVOID, ctypes.c_size_t, wt.DWORD)
        stack.callback(release, buffer, 0, 0x8000)
        write = _api(k, "WriteFile", wt.BOOL, wt.HANDLE, wt.LPCVOID, wt.DWORD,
                     ctypes.POINTER(wt.DWORD), wt.LPVOID)
        read = _api(k, "ReadFile", wt.BOOL, wt.HANDLE, wt.LPVOID, wt.DWORD,
                    ctypes.POINTER(wt.DWORD), wt.LPVOID)
        seek = _api(k, "SetFilePointerEx", wt.BOOL, wt.HANDLE, ctypes.c_longlong,
                    ctypes.POINTER(ctypes.c_longlong), wt.DWORD)

        class RawWriter:
            def seek(self, offset):
                if offset < 0 or offset % disk.sector or offset > disk.size:
                    raise Fail("Invalid repair sector offset")
                _checked(seek(raw, offset, None, 0))

            def read(self, size):
                if size % disk.sector or size < 0:
                    raise Fail("Unaligned raw disk read")
                result = bytearray()
                while len(result) < size:
                    count = min(size - len(result), BLOCK)
                    actual = wt.DWORD()
                    _checked(read(raw, buffer, count, ctypes.byref(actual), None))
                    if actual.value != count:
                        raise Fail("Short raw disk read")
                    result.extend(ctypes.string_at(buffer, count))
                return bytes(result)

            def flush(self):
                _checked(_api(k, "FlushFileBuffers", wt.BOOL, wt.HANDLE)(raw))

            def write(self, data):
                count = min(len(data), BLOCK)
                if count % disk.sector:
                    raise Fail("Short or unaligned image stream")
                ctypes.memmove(buffer, bytes(data[:count]), count)
                written = wt.DWORD()
                _checked(write(raw, buffer, count, ctypes.byref(written), None))
                return written.value

        yield RawWriter()
        _checked(_api(_kernel(), "FlushFileBuffers", wt.BOOL, wt.HANDLE)(raw))
        with best_effort_eject():
            _control(raw, 0x002d4808)  # IOCTL_STORAGE_EJECT_MEDIA


class _ShellExecuteInfo(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("fMask", wt.ULONG), ("hwnd", wt.HWND),
                ("lpVerb", wt.LPCWSTR), ("lpFile", wt.LPCWSTR), ("lpParameters", wt.LPCWSTR),
                ("lpDirectory", wt.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wt.HINSTANCE),
                ("lpIDList", wt.LPVOID), ("lpClass", wt.LPCWSTR), ("hkeyClass", wt.HKEY),
                ("dwHotKey", wt.DWORD), ("hIcon", wt.HANDLE), ("hProcess", wt.HANDLE)]


class _Trustee(ctypes.Structure):
    _fields_ = [("multiple", wt.LPVOID), ("operation", wt.DWORD), ("form", wt.DWORD),
                ("kind", wt.DWORD), ("sid", wt.LPVOID)]


class _Access(ctypes.Structure):
    _fields_ = [("permissions", wt.DWORD), ("mode", wt.DWORD), ("inheritance", wt.DWORD),
                ("trustee", _Trustee)]


@contextlib.contextmanager
def _allow_admin_pipe_handoff():
    """Allow the UAC-approved administrator to duplicate our pipe handles,
    including when UAC uses another account. Restore our process DACL as
    soon as the helper acknowledges. No machine-wide privilege is needed.
    """
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    ptr = ctypes.POINTER(wt.LPVOID)
    get = _api(advapi, "GetSecurityInfo", wt.DWORD, wt.HANDLE, wt.DWORD, wt.DWORD,
               ptr, ptr, ptr, ptr, ptr)
    add = _api(advapi, "SetEntriesInAclW", wt.DWORD, wt.ULONG, ctypes.POINTER(_Access), wt.LPVOID, ptr)
    set_acl = _api(advapi, "SetSecurityInfo", wt.DWORD, wt.HANDLE, wt.DWORD, wt.DWORD,
                   wt.LPVOID, wt.LPVOID, wt.LPVOID, wt.LPVOID)
    free = _api(_kernel(), "LocalFree", wt.HANDLE, wt.HANDLE)
    proc = wt.HANDLE(-1)  # GetCurrentProcess()
    old, descriptor, updated = wt.LPVOID(), wt.LPVOID(), wt.LPVOID()

    def success(error):
        if error:
            raise ctypes.WinError(error)

    with contextlib.ExitStack() as stack:
        # SE_KERNEL_OBJECT, DACL_SECURITY_INFORMATION
        success(get(proc, 6, 4, None, None, ctypes.byref(old), None, ctypes.byref(descriptor)))
        stack.callback(free, descriptor)
        if old:  # A NULL DACL already allows access.
            sid = ctypes.create_string_buffer(68)  # SECURITY_MAX_SID_SIZE
            size = wt.DWORD(ctypes.sizeof(sid))
            create = _api(advapi, "CreateWellKnownSid", wt.BOOL, wt.DWORD, wt.LPVOID,
                          wt.LPVOID, ctypes.POINTER(wt.DWORD))
            _checked(create(26, None, sid, ctypes.byref(size)))  # WinBuiltinAdministratorsSid
            trustee = _Trustee(None, 0, 0, 5, ctypes.cast(sid, wt.LPVOID))
            grant = _Access(0x0040, 1, 0, trustee)  # GRANT_ACCESS: PROCESS_DUP_HANDLE only
            success(add(1, ctypes.byref(grant), old, ctypes.byref(updated)))
            stack.callback(free, updated)
            success(set_acl(proc, 6, 4, None, None, updated, None))
            stack.callback(lambda: success(set_acl(proc, 6, 4, None, None, old, None)))
        yield


@contextlib.contextmanager
def elevated_pipe(argv):
    """UAC cannot inherit stdin. Give only the selected helper access to the
    anonymous read handle. No named endpoint, disk image, or secret in argv.
    """
    import msvcrt
    k = _kernel()
    create_event = _api(k, "CreateEventW", wt.HANDLE, wt.LPVOID, wt.BOOL, wt.BOOL, wt.LPCWSTR)
    event = _checked(create_event(None, True, False, None))
    with contextlib.ExitStack() as stack:
        stack.callback(_close, event)
        rfd, wfd = os.pipe()
        reader = stack.enter_context(os.fdopen(rfd, "rb", buffering=0))
        writer = stack.enter_context(os.fdopen(wfd, "wb", buffering=0))
        # Diagnostics also return over an anonymous pipe, including pre-write failures.
        err_r, err_w = os.pipe()
        diagnostics = stack.enter_context(os.fdopen(err_r, "rb", buffering=0))
        err = stack.enter_context(os.fdopen(err_w, "wb", buffering=0))
        handles = [os.getpid(), msvcrt.get_osfhandle(rfd), event, msvcrt.get_osfhandle(err_w)]
        info = _ShellExecuteInfo()
        info.cbSize, info.fMask = ctypes.sizeof(info), 0x40  # SEE_MASK_NOCLOSEPROCESS
        info.lpVerb, info.lpFile = "runas", argv[0]
        info.lpParameters = subprocess.list2cmdline([*argv[1:], *map(str, handles)])
        info.nShow = 0
        execute = _api(ctypes.WinDLL("shell32", use_last_error=True), "ShellExecuteExW", wt.BOOL,
                       ctypes.POINTER(_ShellExecuteInfo))
        with _allow_admin_pipe_handoff():
            _checked(execute(ctypes.byref(info)))
            process = _checked(info.hProcess)
            stack.callback(_close, process)
            # Prefer the acknowledgement if a short-lived helper has already exited.
            objects = (wt.HANDLE * 2)(event, process)
            wait_many = _api(k, "WaitForMultipleObjects", wt.DWORD, wt.DWORD, ctypes.POINTER(wt.HANDLE),
                             wt.BOOL, wt.DWORD)
            if wait_many(2, objects, False, 60_000) != 0:
                raise Fail("The elevated disk writer couldn't open the calling process's pipe handles")
        reader.close()
        err.close()
        try:
            yield writer
        except BrokenPipeError:
            pass
        finally:
            writer.close()
            wait = _api(k, "WaitForSingleObject", wt.DWORD, wt.HANDLE, wt.DWORD)
            if wait(process, 0xffffffff) != 0:
                raise Fail("Couldn't wait for the elevated disk writer")
        code = wt.DWORD()
        get_exit = _api(k, "GetExitCodeProcess", wt.BOOL, wt.HANDLE, ctypes.POINTER(wt.DWORD))
        _checked(get_exit(process, ctypes.byref(code)))
        detail = clean_text(diagnostics.read(2048).decode("utf8", "replace"), 800)
        if code.value:
            raise Fail(f"The elevated disk writer failed: {detail or code.value}")
        if detail:  # Eject warning after a successful flush in the hidden UAC helper.
            say(detail, stream=sys.stderr)


@contextlib.contextmanager
def worker_pipe(parent_pid, pipe, event, err):
    import msvcrt
    k = _kernel()
    parent = _checked(_api(k, "OpenProcess", wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)(
        0x0040, False, parent_pid))  # PROCESS_DUP_HANDLE
    with contextlib.ExitStack() as stack:
        stack.callback(_close, parent)

        def duplicate(handle):
            dest = wt.HANDLE()
            copy = _api(k, "DuplicateHandle", wt.BOOL, wt.HANDLE, wt.HANDLE, wt.HANDLE,
                        ctypes.POINTER(wt.HANDLE), wt.DWORD, wt.BOOL, wt.DWORD)
            _checked(copy(parent, handle, wt.HANDLE(-1), ctypes.byref(dest), 0, False, 2))
            return dest.value

        ready = duplicate(event)
        stack.callback(_close, ready)
        source = stack.enter_context(os.fdopen(msvcrt.open_osfhandle(duplicate(pipe), os.O_RDONLY | os.O_BINARY), "rb"))
        errors = stack.enter_context(os.fdopen(msvcrt.open_osfhandle(duplicate(err), os.O_WRONLY | os.O_BINARY),
                                               "w", encoding="utf-8"))
        _checked(_api(k, "SetEvent", wt.BOOL, wt.HANDLE)(ready))
        try:
            with contextlib.redirect_stderr(errors):
                yield source
        except Exception as exc:
            errors.write(clean_text(exc, 400))
            raise
