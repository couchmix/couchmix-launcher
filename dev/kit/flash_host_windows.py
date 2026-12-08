"""Windows storage discovery, volume locking, and a UAC-scoped writer."""
import contextlib
import ctypes
from ctypes import wintypes as wt
import json
import os
import re
import subprocess

from cli_common import Fail, clean_text
from kit.flash_host import BLOCK, BOOT_IDS, GADGET, Disk, Recovery, command, _same_disk


def _powershell(script):
    prefix = ("$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
              "function prop($id,$key) { (Get-PnpDeviceProperty -InstanceId $id -KeyName $key "
              "-ErrorAction SilentlyContinue).Data }; ")
    executable = os.path.join(os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    data = command(executable, "-NoProfile", "-NonInteractive", "-Command",
                   prefix + "$rows=@(& { " + script + " }); ConvertTo-Json -Compress -InputObject $rows")
    return json.loads(data.decode("utf-8-sig"))


def recovery():
    rows = _powershell(r"""
    Get-PnpDevice -PresentOnly | Where-Object {
        $_.InstanceId -match '^USB\\VID_(0A5C&PID_2712|2207&PID_350B)\\'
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
        missing = row["problem"] == 28 or not service
        if not missing and (service not in {"winusb", "libusbk", "libusb0"} or row["problem"] not in (0, None)):
            raise Fail(f"Windows has {clean_text(service)} bound to the {board} recovery device "
                       f"(problem {row['problem']}). Select a working WinUSB driver in Device Manager.")
        if not row["location"]:
            raise Fail("Windows couldn't identify the recovery device's USB port")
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
        $boot += @(Get-CimInstance Win32_DiskPartition -Filter 'BootPartition=TRUE' |
                   ForEach-Object { $_.DiskIndex })
    }
    $hardware | ForEach-Object {
        $hw = $_; $number = [int]$hw.Index
        if (!$hw.PNPDeviceID) { return }
        $parts = @()
        if ($admin) {
            $d = $storage[$number]
            if (!$d -or $d.BusType -notin ('USB','SD','MMC') -or $d.IsBoot -or $d.IsSystem -or
                $d.IsReadOnly -or $d.IsOffline -or $d.IsClustered -or !$d.Size) { return }
            if ($d.NumberOfPartitions -gt 0) { $parts = @(Get-Partition -DiskNumber $number) }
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
        usb = re.match(r"USB\\VID_(\w{4})&PID_(\w{4})\\", row["usb"], re.I)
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


@contextlib.contextmanager
def target(disk):
    current = _same_disk(disk)
    with contextlib.ExitStack() as stack:
        for volume in current.mounts:
            if not re.fullmatch(r"\\\\\?\\Volume\{[0-9a-fA-F-]{36}\}\\", volume):
                raise Fail("Windows returned an unrecognized volume path")
            handle = _open_device(volume.rstrip("\\"))
            stack.callback(_close, handle)
            _control(handle, 0x00090018)  # FSCTL_LOCK_VOLUME; hold until all disk writes finish.
            _control(handle, 0x00090020)  # FSCTL_DISMOUNT_VOLUME
        raw = _open_device(disk.path)
        stack.callback(_close, raw)
        current = _same_disk(disk)
        if set(current.mounts) - set(disk.mounts):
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

        class RawWriter:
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
        try:
            _control(raw, 0x002d4808)  # IOCTL_STORAGE_EJECT_MEDIA
        except OSError as exc:
            # Fixed-media USB enclosures commonly do not support tray eject.
            # The disk is flushed and its volumes are still locked here.
            if exc.winerror not in (1, 50):
                raise


class _ShellExecuteInfo(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("fMask", wt.ULONG), ("hwnd", wt.HWND),
                ("lpVerb", wt.LPCWSTR), ("lpFile", wt.LPCWSTR), ("lpParameters", wt.LPCWSTR),
                ("lpDirectory", wt.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wt.HINSTANCE),
                ("lpIDList", wt.LPVOID), ("lpClass", wt.LPCWSTR), ("hkeyClass", wt.HKEY),
                ("dwHotKey", wt.DWORD), ("hIcon", wt.HANDLE), ("hProcess", wt.HANDLE)]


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
        _checked(execute(ctypes.byref(info)))
        process = _checked(info.hProcess)
        stack.callback(_close, process)
        objects = (wt.HANDLE * 2)(process, event)
        wait_many = _api(k, "WaitForMultipleObjects", wt.DWORD, wt.DWORD, ctypes.POINTER(wt.HANDLE),
                         wt.BOOL, wt.DWORD)
        if wait_many(2, objects, False, 60_000) != 1:
            raise Fail("The elevated disk writer didn't start")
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
        if code.value:
            detail = clean_text(diagnostics.read(2048).decode("utf8", "replace"), 400)
            raise Fail(f"The elevated disk writer failed: {detail or code.value}")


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
        errors = stack.enter_context(os.fdopen(msvcrt.open_osfhandle(duplicate(err), os.O_WRONLY | os.O_BINARY), "wb"))
        _checked(_api(k, "SetEvent", wt.BOOL, wt.HANDLE)(ready))
        try:
            yield source
        except Exception as exc:
            errors.write(str(exc).encode("utf-8", "replace")[:2000])
            raise
