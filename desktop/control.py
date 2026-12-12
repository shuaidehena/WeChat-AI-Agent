"""Poll control input without holding a Windows CRT read lock during imports."""
import os
import time


def control_lines(stream):
    try:
        descriptor = stream.fileno()
    except (AttributeError, OSError, ValueError):
        yield from stream
        return
    if os.name == "nt":
        import ctypes
        import msvcrt
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.PeekNamedPipe.argtypes = (wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                                         wintypes.LPVOID, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID)
        kernel.PeekNamedPipe.restype = wintypes.BOOL
        handle = msvcrt.get_osfhandle(descriptor)
        def available():
            count = wintypes.DWORD()
            if not kernel.PeekNamedPipe(handle, None, 0, None, ctypes.byref(count), None):
                error = ctypes.get_last_error()
                if error in (109, 232, 233):
                    return -1
                raise OSError(error, "控制管道读取失败")
            return count.value
    else:
        import select
        def available():
            return 4096 if select.select([descriptor], [], [], 0)[0] else 0
    pending = b""
    while True:
        count = available()
        if count < 0:
            return
        if not count:
            time.sleep(0.05)
            continue
        chunk = os.read(descriptor, min(count, 4096))
        if not chunk:
            return
        pending += chunk
        while b"\n" in pending:
            line, pending = pending.split(b"\n", 1)
            yield line.decode("utf-8").rstrip("\r")
