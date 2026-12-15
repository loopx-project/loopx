"""Native filesystem addresses without Goal discovery or routing dependencies."""

from __future__ import annotations

import os
from pathlib import Path
import sys
from typing import BinaryIO


def windows_extended_path(path: Path) -> Path:
    """Address the same Windows file beyond MAX_PATH; leave other hosts alone."""
    if os.name != "nt":
        return path
    address = os.path.abspath(path)
    if address.startswith("\\\\?\\"):
        return Path(address)
    if address.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + address[2:])
    return Path("\\\\?\\" + address)


def open_binary_read_sharing_delete(path: Path) -> BinaryIO:
    """Open a read-only handle that permits concurrent replacement or rotation."""
    if sys.platform != "win32":
        return path.open("rb")

    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    create_file.restype = wintypes.HANDLE
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = (wintypes.HANDLE,)
    close_handle.restype = wintypes.BOOL
    # GENERIC_READ, FILE_SHARE_READ|WRITE|DELETE, OPEN_EXISTING. Sharing delete
    # permits the host's rename/replace; it grants this reader no write access.
    handle = create_file(str(windows_extended_path(path)), 0x80000000, 0x7, None, 3, 0, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY | os.O_NOINHERIT)
    except BaseException:
        close_handle(handle)
        raise
    # open_osfhandle transfers handle ownership to the descriptor, and fdopen
    # transfers it to the returned stream. Release it if stream creation fails.
    try:
        return os.fdopen(descriptor, "rb")
    except BaseException:
        os.close(descriptor)
        raise
