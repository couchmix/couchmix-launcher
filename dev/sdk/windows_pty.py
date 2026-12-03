"""Run a Windows console program under ConPTY and consume its UTF-8 display."""
from contextlib import ExitStack
import ctypes
from ctypes import wintypes
import msvcrt
import os
import subprocess
import threading
import time


class Unavailable(OSError):
    """No pseudoconsole could be opened. The requested process has not started."""


class _Coord(ctypes.Structure):
    _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]


class _StartupInfoEx(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
        ("lpAttributeList", ctypes.c_void_p),
    ]


class _ProcessInfo(ctypes.Structure):
    _fields_ = [("process", wintypes.HANDLE), ("thread", wintypes.HANDLE),
                ("process_id", wintypes.DWORD), ("thread_id", wintypes.DWORD)]


def _api():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    ptr, handle, size = ctypes.c_void_p, wintypes.HANDLE, ctypes.c_size_t
    dword, boolean = wintypes.DWORD, wintypes.BOOL
    prototypes = {
        "CreatePseudoConsole": (ctypes.c_long, [_Coord, handle, handle, dword, ctypes.POINTER(handle)]),
        "ClosePseudoConsole": (None, [handle]),
        "InitializeProcThreadAttributeList": (boolean, [ptr, dword, dword, ctypes.POINTER(size)]),
        "DeleteProcThreadAttributeList": (None, [ptr]),
        "UpdateProcThreadAttribute": (boolean, [ptr, dword, size, ptr, size, ptr, ptr]),
        "CreateProcessW": (boolean, [wintypes.LPCWSTR, wintypes.LPWSTR, ptr, ptr, boolean, dword,
                                     ptr, wintypes.LPCWSTR, ctypes.POINTER(_StartupInfoEx),
                                     ctypes.POINTER(_ProcessInfo)]),
        "CloseHandle": (boolean, [handle]),
        "WaitForSingleObject": (dword, [handle, dword]),
        "GetExitCodeProcess": (boolean, [handle, ctypes.POINTER(dword)]),
        "TerminateProcess": (boolean, [handle, wintypes.UINT]),
    }
    for name, (result, args) in prototypes.items():
        function = getattr(kernel, name)
        function.argtypes, function.restype = args, result
    return kernel


def run(command, timeout, consume, *, env=None):
    """Run a noninteractive command with its own console. Return its exit code.

    A dedicated reader drains even during ClosePseudoConsole, which can block
    on final output on Windows versions before 11 24H2.
    """
    try:
        kernel = _api()
    except AttributeError as error:
        raise Unavailable("Windows ConPTY is unavailable") from error
    with ExitStack() as stack:
        # Keep the input writer open for the lifetime of the session; closing it
        # is a signal to ConPTY that its host has disconnected.
        with ExitStack() as child_ends:
            input_read, input_write = os.pipe()
            stack.callback(os.close, input_write)
            child_ends.callback(os.close, input_read)
            output_read, output_write = os.pipe()
            stack.callback(os.close, output_read)
            child_ends.callback(os.close, output_write)
            console = wintypes.HANDLE()
            hr = kernel.CreatePseudoConsole(_Coord(180, 100), msvcrt.get_osfhandle(input_read),
                                            msvcrt.get_osfhandle(output_write), 0, ctypes.byref(console))
            if hr < 0:
                raise Unavailable(str(ctypes.WinError(hr)))

            failure = []

            def read():
                try:
                    while chunk := os.read(output_read, 16384):
                        if not failure:
                            try:
                                consume(chunk)
                            except Exception as error:
                                # Keep draining the console during its teardown.
                                failure.append(error)
                except OSError as error:
                    failure.append(error)

            reader = threading.Thread(target=read, name="msb console output")
            reader.start()
            stack.callback(reader.join)
            stack.callback(kernel.ClosePseudoConsole, console)

            size = ctypes.c_size_t()
            kernel.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
            attributes = ctypes.create_string_buffer(size.value)
            if not kernel.InitializeProcThreadAttributeList(attributes, 1, 0, ctypes.byref(size)):
                raise Unavailable(str(ctypes.WinError(ctypes.get_last_error())))
            child_ends.callback(kernel.DeleteProcThreadAttributeList, attributes)
            if not kernel.UpdateProcThreadAttribute(attributes, 0, 0x00020016, console,
                                                    ctypes.sizeof(console), None, None):
                raise Unavailable(str(ctypes.WinError(ctypes.get_last_error())))
            startup = _StartupInfoEx()
            startup.cb = ctypes.sizeof(startup)
            # Explicit NULLs make Windows connect all three streams to ConPTY
            # even if our parent redirected stdout/stderr to a pipe or file.
            startup.dwFlags = subprocess.STARTF_USESTDHANDLES
            startup.lpAttributeList = ctypes.addressof(attributes)
            process = _ProcessInfo()
            args = ctypes.create_unicode_buffer(subprocess.list2cmdline(command))
            environment = None
            flags = 0x00080000  # EXTENDED_STARTUPINFO_PRESENT
            if env is not None:
                block = "\0".join(f"{key}={value}" for key, value in sorted(env.items(), key=lambda pair: pair[0].upper()))
                environment = ctypes.create_unicode_buffer(block + "\0")
                flags |= 0x400  # CREATE_UNICODE_ENVIRONMENT
            if not kernel.CreateProcessW(None, args, None, None, False, flags,
                                         environment, None, ctypes.byref(startup), ctypes.byref(process)):
                raise ctypes.WinError(ctypes.get_last_error())
            stack.callback(kernel.CloseHandle, process.process)
            kernel.CloseHandle(process.thread)

        deadline = time.monotonic() + timeout
        try:
            while True:
                if failure:
                    raise failure[0]
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(command, timeout)
                # Wake for Python signals while the console process is busy.
                state = kernel.WaitForSingleObject(process.process, min(100, max(1, int(remaining * 1000))))
                if state == 0:  # WAIT_OBJECT_0
                    break
                if state != 258:  # WAIT_TIMEOUT
                    raise ctypes.WinError(ctypes.get_last_error())
            code = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(process.process, ctypes.byref(code)):
                raise ctypes.WinError(ctypes.get_last_error())
        except BaseException:
            # Ctrl-C in the CLI console does not reach msb's pseudoconsole.
            try:
                os.write(input_write, b"\x03")
            except OSError:
                pass
            if kernel.WaitForSingleObject(process.process, 5000) != 0:
                kernel.TerminateProcess(process.process, 1)
                kernel.WaitForSingleObject(process.process, 5000)
            raise
    if failure:
        raise failure[0]
    return code.value
