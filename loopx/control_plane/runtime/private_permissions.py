"""Platform permissions for caller-owned private local IO; no authority decisions."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import sys
from typing import NamedTuple

_ERROR_MORE_DATA = 234
_ERROR_NO_MORE_FILES = 18
_ERROR_FILE_NOT_FOUND = 2
_ERROR_PATH_NOT_FOUND = 3
_FILE_ATTRIBUTE_DIRECTORY = 0x10
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


class _WindowsLeafFacts(NamedTuple):
    """Handle-read leaf facts shaped like the os.stat fields the admission reads."""

    st_mode: int
    st_file_attributes: int
    st_dev: int
    st_ino: int


def prepare_private_snapshot_file(path: Path, data: bytes | None = None) -> None:
    """Exclusively create a caller-owned snapshot and apply native permissions."""
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    if data is None:
        try:
            protect_private_path(path)
        finally:
            os.close(descriptor)
        return
    with os.fdopen(descriptor, "wb") as file:
        protect_private_path(path)
        file.write(data)


def protect_private_path(path: Path, *, directory: bool = False) -> None:
    """Restrict an existing private leaf to its current account and OS admins.

    The caller owns the namespace/locking. Reparse points are never repaired.
    Windows uses a protected DACL, not chmod's emulated POSIX write flag.
    """
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & 0x400
            or (not stat.S_ISDIR(info.st_mode) if directory else not stat.S_ISREG(info.st_mode))):
        raise OSError("private IO path is not a regular owned leaf")
    if os.name != "nt":
        os.chmod(path, 0o700 if directory else 0o600)
        return
    _protect_windows_path(path, directory=directory)


def _protect_windows_path(path: Path, *, directory: bool) -> None:
    # Native APIs are loaded only on Windows. No subprocess, external package,
    # ambient inherited ACE or caller-supplied principal is trusted here.
    if sys.platform != "win32":
        raise OSError("Windows private IO requires a Windows host")
    import ctypes as ct
    from ctypes import wintypes as w

    adv = ct.WinDLL("advapi32", use_last_error=True)
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    pointer = ct.c_void_p
    kernel.GetCurrentProcess.restype = w.HANDLE
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.LocalFree.argtypes = [pointer]
    kernel.LocalFree.restype = pointer
    adv.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ct.POINTER(w.HANDLE)]
    adv.GetTokenInformation.argtypes = [w.HANDLE, ct.c_int, pointer, w.DWORD, ct.POINTER(w.DWORD)]
    adv.ConvertSidToStringSidW.argtypes = [pointer, ct.POINTER(w.LPWSTR)]
    adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [w.LPCWSTR, w.DWORD, ct.POINTER(pointer), ct.POINTER(w.DWORD)]
    adv.GetSecurityDescriptorDacl.argtypes = [pointer, ct.POINTER(w.BOOL), ct.POINTER(pointer), ct.POINTER(w.BOOL)]
    adv.SetNamedSecurityInfoW.argtypes = [w.LPWSTR, ct.c_int, w.DWORD, pointer, pointer, pointer, pointer]
    adv.SetNamedSecurityInfoW.restype = w.DWORD
    token = w.HANDLE()
    sd = pointer()
    sid_text = w.LPWSTR()
    try:
        if not adv.OpenProcessToken(kernel.GetCurrentProcess(), 0x8, ct.byref(token)):
            raise ct.WinError(ct.get_last_error())
        size = w.DWORD()
        adv.GetTokenInformation(token, 1, None, 0, ct.byref(size))  # TokenUser
        if not size.value:
            raise ct.WinError(ct.get_last_error())
        user = ct.create_string_buffer(size.value)
        if not adv.GetTokenInformation(token, 1, user, size, ct.byref(size)):
            raise ct.WinError(ct.get_last_error())
        sid = ct.cast(user, ct.POINTER(pointer))[0]
        if not adv.ConvertSidToStringSidW(sid, ct.byref(sid_text)):
            raise ct.WinError(ct.get_last_error())
        flags = "OICI" if directory else ""
        descriptor = f"D:P(A;{flags};FA;;;{sid_text.value})(A;{flags};FA;;;SY)(A;{flags};FA;;;BA)"
        if not adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(descriptor, 1, ct.byref(sd), None):
            raise ct.WinError(ct.get_last_error())
        present, defaulted = w.BOOL(), w.BOOL()
        dacl = pointer()
        if not adv.GetSecurityDescriptorDacl(sd, ct.byref(present), ct.byref(dacl), ct.byref(defaulted)) or not present.value or not dacl.value:
            raise OSError("private IO DACL unavailable")
        # SE_FILE_OBJECT; DACL_SECURITY_INFORMATION | PROTECTED_DACL_SECURITY_INFORMATION.
        error = adv.SetNamedSecurityInfoW(str(path), 1, 0x80000004, None, None, dacl, None)
        if error:
            raise ct.WinError(error)
    finally:
        if sid_text:
            kernel.LocalFree(ct.cast(sid_text, pointer))
        if sd:
            kernel.LocalFree(sd)
        if token:
            kernel.CloseHandle(token)


def _private_leaf_info(path: Path) -> "os.stat_result | _WindowsLeafFacts":
    """Read leaf facts; on Windows a fresh leaf's by-name stat can lie.

    Profile and filter drivers can answer the by-name stat query with a
    spurious FileNotFoundError for a leaf that exists and opens normally
    (python/cpython#133965). A real handle open is the existence truth.
    """
    try:
        return path.lstat()
    except FileNotFoundError:
        if os.name != "nt":
            raise
        return _windows_handle_leaf_facts(path)


def _windows_handle_leaf_facts(path: Path) -> _WindowsLeafFacts:
    """Read leaf facts through a real handle when the by-name stat lied."""
    import ctypes as ct
    from ctypes import wintypes as w

    class BY_HANDLE_FILE_INFORMATION(ct.Structure):
        _fields_ = [
            ("dwFileAttributes", w.DWORD),
            ("ftCreationTime", w.FILETIME),
            ("ftLastAccessTime", w.FILETIME),
            ("ftLastWriteTime", w.FILETIME),
            ("dwVolumeSerialNumber", w.DWORD),
            ("nFileSizeHigh", w.DWORD),
            ("nFileSizeLow", w.DWORD),
            ("nNumberOfLinks", w.DWORD),
            ("nFileIndexHigh", w.DWORD),
            ("nFileIndexLow", w.DWORD),
        ]

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [
        w.LPCWSTR, w.DWORD, w.DWORD, ct.c_void_p, w.DWORD, w.DWORD, ct.c_void_p,
    ]
    kernel.CreateFileW.restype = ct.c_void_p
    kernel.GetFileInformationByHandle.argtypes = [
        ct.c_void_p, ct.POINTER(BY_HANDLE_FILE_INFORMATION),
    ]
    kernel.GetFileInformationByHandle.restype = w.BOOL
    kernel.CloseHandle.argtypes = [ct.c_void_p]
    invalid_handle = ct.c_void_p(-1).value
    # GENERIC_READ with full sharing plus backup semantics reads directories
    # and leaves without disturbing any concurrent writer.
    handle = kernel.CreateFileW(
        str(path), 0x80000000, 0x7, None, 3, 0x02000000, None,
    )
    if not handle or handle == invalid_handle:
        error = ct.get_last_error()
        if error in (_ERROR_FILE_NOT_FOUND, _ERROR_PATH_NOT_FOUND):
            raise FileNotFoundError(
                _ERROR_FILE_NOT_FOUND, "private IO leaf is absent", str(path),
            )
        raise OSError(f"private IO leaf facts are unavailable (winerror {error})")
    try:
        info = BY_HANDLE_FILE_INFORMATION()
        if not kernel.GetFileInformationByHandle(handle, ct.byref(info)):
            raise OSError(
                f"private IO leaf facts are unavailable (winerror {ct.get_last_error()})"
            )
        attributes = info.dwFileAttributes
        if attributes & _FILE_ATTRIBUTE_DIRECTORY:
            mode = stat.S_IFDIR
        elif attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
            mode = stat.S_IFLNK
        else:
            mode = stat.S_IFREG
        return _WindowsLeafFacts(
            st_mode=mode,
            st_file_attributes=attributes,
            st_dev=info.dwVolumeSerialNumber,
            st_ino=(info.nFileIndexHigh << 32) | info.nFileIndexLow,
        )
    finally:
        kernel.CloseHandle(handle)


def windows_snapshot_identity_receipt(st_dev: int, st_ino: int) -> dict[str, str]:
    """Format the verified inode identity as fixed-width hex strings.

    JSON numbers cannot carry the full width: NTFS file references carry
    sequence bits in their high orders, so a legal 64-bit ID exceeds the
    2^53 exact-Number range, and CPython reports the full MS-FSCC
    FILE_ID_INFO.FileId (FILE_ID_128) recombined into st_ino. The receipt
    keeps every half lossless: ``volume_serial_number`` is the 32-bit
    volume serial as 8 hex digits, ``file_index`` is the low 64 bits of
    the file ID as 16 hex digits, and ``file_index_high`` is the high 64
    bits as 16 hex digits.
    """
    mask_64 = (1 << 64) - 1
    return {
        "volume_serial_number": format(st_dev & 0xFFFFFFFF, "08x"),
        "file_index": format(st_ino & mask_64, "016x"),
        "file_index_high": format(st_ino >> 64, "016x"),
    }


def _windows_long_form(path_text: str) -> str | None:
    """Resolve a Windows path to its long form, or None when unavailable."""
    import ctypes as ct
    from ctypes import wintypes as w

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.GetLongPathNameW.argtypes = [w.LPCWSTR, w.LPWSTR, w.DWORD]
    kernel.GetLongPathNameW.restype = w.DWORD
    size = kernel.GetLongPathNameW(path_text, None, 0)
    if not size:
        return None
    buffer = ct.create_unicode_buffer(size)
    if kernel.GetLongPathNameW(path_text, buffer, size) >= size:
        return None
    return buffer.value or None


def _windows_strip_device_prefix(path_text: str) -> str:
    """Map a \\\\?\\-prefixed name back to the ordinary spelling."""
    if path_text.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path_text[len("\\\\?\\UNC\\"):]
    if path_text.startswith("\\\\?\\"):
        return path_text[len("\\\\?\\"):]
    return path_text


def _windows_leaf_name_contained(name_long: str, parent_long: str) -> bool:
    """Pure verdict: one enumerated inode name stays inside the private parent."""
    name_parent, separator, leaf_name = _windows_strip_device_prefix(name_long).rpartition("\\")
    if not separator or not leaf_name:
        return False
    return name_parent.casefold() == parent_long.casefold()


def _require_windows_exclusive_leaf_names(path: Path) -> None:
    """Require every name of this inode to live inside the leaf's private parent.

    By-name link counts are unreliable on Windows (profile/filter drivers), and
    an NTFS 8.3 alias is a second link, so exclusivity is the leaf's full name
    set: a hard link to any name outside the private parent fails closed.
    """
    parent = _windows_long_form(str(path.parent))
    if not parent:
        raise OSError("private IO parent long name is unavailable")
    import ctypes as ct
    from ctypes import wintypes as w

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.FindFirstFileNameW.argtypes = [w.LPCWSTR, w.DWORD, ct.POINTER(w.DWORD), w.LPWSTR]
    kernel.FindFirstFileNameW.restype = ct.c_void_p
    kernel.FindNextFileNameW.argtypes = [ct.c_void_p, ct.POINTER(w.DWORD), w.LPWSTR]
    kernel.FindNextFileNameW.restype = w.BOOL
    kernel.FindClose.argtypes = [ct.c_void_p]
    invalid_handle = ct.c_void_p(-1).value
    names: list[str] = []
    # A NULL buffer only sizes the first link (ERROR_MORE_DATA); the sized
    # second call returns the enumeration handle.
    length = w.DWORD(0)
    handle = kernel.FindFirstFileNameW(str(path), 0, ct.byref(length), None)
    if not handle or handle == invalid_handle:
        if ct.get_last_error() != _ERROR_MORE_DATA:
            raise OSError(
                "private IO leaf name enumeration is unavailable "
                f"(winerror {ct.get_last_error()})"
            )
        buffer = ct.create_unicode_buffer(length.value)
        length = w.DWORD(length.value)
        handle = kernel.FindFirstFileNameW(str(path), 0, ct.byref(length), buffer)
        if not handle or handle == invalid_handle:
            raise OSError(
                "private IO leaf name enumeration is unavailable "
                f"(winerror {ct.get_last_error()})"
            )
        names.append(buffer.value)
    try:
        while True:
            length = w.DWORD(length.value)
            buffer = ct.create_unicode_buffer(length.value)
            if kernel.FindNextFileNameW(handle, ct.byref(length), buffer):
                names.append(buffer.value)
                continue
            error = ct.get_last_error()
            if error == _ERROR_NO_MORE_FILES:
                break
            if error != _ERROR_MORE_DATA:
                raise OSError(
                    "private IO leaf name enumeration is unavailable "
                    f"(winerror {error})"
                )
            buffer = ct.create_unicode_buffer(length.value)
            if not kernel.FindNextFileNameW(handle, ct.byref(length), buffer):
                raise OSError(
                    "private IO leaf name enumeration is unavailable "
                    f"(winerror {ct.get_last_error()})"
                )
            names.append(buffer.value)
    finally:
        kernel.FindClose(handle)
    for name in names:
        long_name = _windows_long_form(name)
        if not long_name or not _windows_leaf_name_contained(long_name, parent):
            raise OSError("private IO path is not a regular owned leaf")


def require_private_path(path: Path, *, directory: bool = False, descriptor: int | None = None) -> None:
    """Read OS access facts without repairing an untrusted caller's file."""
    info = _private_leaf_info(path)
    # A symlink or reparse point is never a private leaf; directories keep
    # their ordinary link count.
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & 0x400
            or (not stat.S_ISDIR(info.st_mode) if directory else not stat.S_ISREG(info.st_mode))):
        raise OSError("private IO path is not a regular owned leaf")
    if descriptor is not None:
        opened = os.fstat(descriptor)
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            raise OSError("private IO path changed after open")
        if not directory and not stat.S_ISREG(opened.st_mode):
            raise OSError("private IO path is not a regular owned leaf")
        info = opened
    if sys.platform != "win32":
        # On POSIX a regular file's st_nlink is its complete name count, so
        # nlink === 1 is this inode's only name.
        if not directory and info.st_nlink != 1:
            raise OSError("private IO path is not a regular owned leaf")
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise OSError("private IO permissions are invalid")
        return
    if not directory:
        _require_windows_exclusive_leaf_names(path)
    _require_windows_private_path(path, descriptor=descriptor)


def _require_windows_private_path(path: Path, *, descriptor: int | None) -> None:
    if sys.platform != "win32":
        raise OSError("Windows private IO requires a Windows host")
    import ctypes as ct
    from ctypes import wintypes as w
    import msvcrt

    adv = ct.WinDLL("advapi32", use_last_error=True)
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    pointer = ct.c_void_p
    out = ct.POINTER(pointer)
    kernel.GetCurrentProcess.restype = w.HANDLE
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.LocalFree.argtypes = [pointer]
    kernel.LocalFree.restype = pointer
    adv.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ct.POINTER(w.HANDLE)]
    adv.GetTokenInformation.argtypes = [w.HANDLE, ct.c_int, pointer, w.DWORD, ct.POINTER(w.DWORD)]
    adv.ConvertSidToStringSidW.argtypes = [pointer, ct.POINTER(w.LPWSTR)]
    adv.GetNamedSecurityInfoW.argtypes = [w.LPCWSTR, ct.c_int, w.DWORD, out, out, out, out, out]
    adv.GetNamedSecurityInfoW.restype = w.DWORD
    adv.GetSecurityInfo.argtypes = [w.HANDLE, ct.c_int, w.DWORD, out, out, out, out, out]
    adv.GetSecurityInfo.restype = w.DWORD
    adv.GetSecurityDescriptorControl.argtypes = [pointer, ct.POINTER(w.WORD), ct.POINTER(w.DWORD)]
    adv.GetAclInformation.argtypes = [pointer, pointer, w.DWORD, ct.c_int]
    adv.GetAce.argtypes = [pointer, w.DWORD, out]
    token, sd, owner, dacl = w.HANDLE(), pointer(), pointer(), pointer()

    def sid_text(sid: ct.c_void_p | int | None) -> str:
        value = w.LPWSTR()
        if not sid or not adv.ConvertSidToStringSidW(sid, ct.byref(value)):
            raise OSError("private IO SID unavailable")
        try:
            return str(value.value)
        finally:
            kernel.LocalFree(ct.cast(value, pointer))

    try:
        if not adv.OpenProcessToken(kernel.GetCurrentProcess(), 0x8, ct.byref(token)):
            raise ct.WinError(ct.get_last_error())
        size = w.DWORD()
        adv.GetTokenInformation(token, 1, None, 0, ct.byref(size))
        if not size.value:
            raise OSError("private IO account unavailable")
        user = ct.create_string_buffer(size.value)
        if not adv.GetTokenInformation(token, 1, user, size, ct.byref(size)):
            raise ct.WinError(ct.get_last_error())
        allowed = {sid_text(ct.cast(user, ct.POINTER(pointer))[0]), "S-1-5-18", "S-1-5-32-544"}
        args = (1, 0x5, ct.byref(owner), None, ct.byref(dacl), None, ct.byref(sd))
        error = (adv.GetNamedSecurityInfoW(str(path), *args) if descriptor is None else
                 adv.GetSecurityInfo(w.HANDLE(msvcrt.get_osfhandle(descriptor)), *args))
        if error:
            raise ct.WinError(error)
        control, revision = w.WORD(), w.DWORD()
        if (not sd or not dacl or sid_text(owner) not in allowed
                or not adv.GetSecurityDescriptorControl(sd, ct.byref(control), ct.byref(revision))
                or not control.value & 0x1000):  # SE_DACL_PROTECTED
            raise OSError("private IO owner or protected DACL is invalid")
        info = (w.DWORD * 3)()
        if not adv.GetAclInformation(dacl, info, ct.sizeof(info), 2) or info[0] != 3:
            raise OSError("private IO ACE set is invalid")
        seen = set()
        for index in range(info[0]):
            ace = pointer()
            if not adv.GetAce(dacl, index, ct.byref(ace)) or not ace.value:
                raise OSError("private IO ACE unavailable")
            header = (ct.c_ubyte * 4).from_address(ace.value)
            # Only explicit ACCESS_ALLOWED_ACE, full control, current account/OS admins.
            if header[0] != 0 or header[1] & 0x10 or ct.c_uint32.from_address(ace.value + 4).value != 0x1F01FF:
                raise OSError("private IO ACE grants unexpected access")
            principal = sid_text(pointer(ace.value + 8))
            if principal not in allowed:
                raise OSError("private IO principal is invalid")
            seen.add(principal)
        if seen != allowed:
            raise OSError("private IO account access is incomplete")
    finally:
        if sd:
            kernel.LocalFree(sd)
        if token:
            kernel.CloseHandle(token)


if __name__ == "__main__":
    # Fixed, package-owned OS IO helper for Node on Windows; no Goal decisions.
    import sys
    if len(sys.argv) != 3 or sys.argv[1] not in {"--verify-snapshot", "--protect-locator"}:
        raise SystemExit(2)
    try:
        leaf = Path(sys.argv[2])
        require_private_path(leaf.parent, directory=True)
        if sys.argv[1] == "--protect-locator":
            # The publisher exclusively created an empty temporary leaf inside
            # the verified private directory; protect it before writing a token.
            if leaf.lstat().st_nlink != 1:
                raise OSError("private locator must have exactly one link")
            protect_private_path(leaf)
        with leaf.open("rb") as handle:
            require_private_path(leaf, descriptor=handle.fileno())
            if sys.argv[1] == "--verify-snapshot" and os.name == "nt":
                # The verified inode identity pins the caller's later open to
                # the leaf whose name set and DACL were just admitted. Both
                # sources are handle-based, so a path swap after admission is
                # rejected by the identity match. Fixed-width hex keeps the
                # full legal ID width lossless across the JSON boundary.
                opened = os.fstat(handle.fileno())
                sys.stdout.write(json.dumps(
                    windows_snapshot_identity_receipt(opened.st_dev, opened.st_ino)
                ))
    except OSError:
        raise SystemExit(1) from None
