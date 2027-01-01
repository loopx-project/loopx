"""Platform permissions for caller-owned private local IO; no authority decisions."""
from __future__ import annotations

import json
import ntpath
import os
from pathlib import Path
import stat
import sys
from typing import Any, Callable

_WIN_ERROR_HANDLE_EOF = 38
_WIN_ERROR_MORE_DATA = 234
_WIN_MAX_ENUMERATED_LINKS = 64
_WIN_MAX_PATH_CHARS = 65536


def _format_windows_file_identity(
    volume_serial: int, file_index_low: int, file_index_high: int,
) -> dict[str, str]:
    """Encode Windows handle identity as lossless fixed-width lowercase hex."""
    return {
        "volume_serial_number": f"{volume_serial & 0xFFFFFFFF:08x}",
        "file_index": f"{file_index_low & 0xFFFFFFFFFFFFFFFF:016x}",
        "file_index_high": f"{file_index_high & 0xFFFFFFFFFFFFFFFF:016x}",
    }


def _qualify_windows_link_name(name: str, volume_root: str) -> str:
    """Resolve a FindFirstFileNameW volume-relative name against its verified volume root."""
    if not name or "\x00" in name:
        raise OSError("private IO path is not a regular owned leaf")
    normalized = name.replace("/", "\\")
    if normalized.startswith("\\\\") or (
        len(normalized) >= 3 and normalized[1] == ":" and normalized[2] == "\\"
    ):
        return normalized
    if not normalized.startswith("\\"):
        raise OSError("private IO path is not a regular owned leaf")
    root = volume_root.replace("/", "\\").rstrip("\\")
    if not root:
        raise OSError("private IO path is not a regular owned leaf")
    return f"{root}{normalized}"


def _normalize_windows_comparable_path(path_text: str) -> str:
    if not path_text or "\x00" in path_text:
        raise OSError("private IO path is not a regular owned leaf")
    normalized = path_text.replace("/", "\\")
    while len(normalized) > 1 and normalized.endswith("\\"):
        if len(normalized) == 3 and normalized[1] == ":":
            break
        normalized = normalized[:-1]
    # Compare expanded on-disk names, preserving case-sensitive directory entries.
    return normalized


def _require_windows_exclusive_leaf_names(
    names: list[str],
    *,
    allowed_parent: str,
    volume_root: str,
    expected_leaf: str | None = None,
    resolve_long_path: Callable[[str], str] = lambda value: value,
) -> None:
    """Ensure every hard-link name of a Windows leaf stays directly inside allowed_parent."""
    if not names or len(names) > _WIN_MAX_ENUMERATED_LINKS:
        raise OSError("private IO path is not a regular owned leaf")
    expected_parent = _normalize_windows_comparable_path(resolve_long_path(allowed_parent))
    seen_targets: set[str] = set()
    for raw_name in names:
        expanded = resolve_long_path(_qualify_windows_link_name(raw_name, volume_root))
        candidate_parent, candidate_leaf = ntpath.split(expanded)
        if (not candidate_leaf or candidate_leaf in {".", ".."}
                or _normalize_windows_comparable_path(candidate_parent) != expected_parent):
            raise OSError("private IO path is not a regular owned leaf")
        seen_targets.add(_normalize_windows_comparable_path(expanded))
    if expected_leaf is not None:
        canonical_leaf = _normalize_windows_comparable_path(resolve_long_path(expected_leaf))
        if canonical_leaf not in seen_targets:
            raise OSError("private IO path is not a regular owned leaf")


def _enumerate_windows_file_names_contract(
    path_text: str,
    *,
    find_first: Callable[[str, int], tuple[int | None, str | None, int, int]],
    find_next: Callable[[int, int], tuple[bool, str | None, int, int]],
    find_close: Callable[[int], Any],
) -> list[str]:
    """Drive FindFirstFileNameW/FindNextFileNameW with ERROR_MORE_DATA sizing and ERROR_HANDLE_EOF."""
    cap, handle, first_name = 260, None, ""
    for _ in range(4):
        handle, candidate, required, err = find_first(path_text, cap)
        if handle is not None and candidate is not None:
            first_name = candidate
            break
        if err != _WIN_ERROR_MORE_DATA or required <= 0 or required > _WIN_MAX_PATH_CHARS:
            raise OSError("private IO path is not a regular owned leaf")
        cap = required
    if handle is None:
        raise OSError("private IO path is not a regular owned leaf")

    names = [first_name]
    try:
        while True:
            cap, found = 260, False
            for _ in range(4):
                ok, candidate, required, err = find_next(handle, cap)
                if ok and candidate is not None:
                    names.append(candidate)
                    found = True
                    break
                if err == _WIN_ERROR_HANDLE_EOF:
                    return names
                if err != _WIN_ERROR_MORE_DATA or required <= 0 or required > _WIN_MAX_PATH_CHARS:
                    raise OSError("private IO path is not a regular owned leaf")
                cap = required
            if not found or len(names) > _WIN_MAX_ENUMERATED_LINKS:
                raise OSError("private IO path is not a regular owned leaf")
    finally:
        find_close(handle)


def _win_extended_path(path: Path) -> str:
    raw = str(path)
    if (len(raw) >= 248 and not raw.startswith("\\\\?\\")
            and len(raw) >= 3 and raw[1] == ":" and raw[2] in {"\\", "/"}):
        cleaned = raw.replace("/", "\\")
        if "\\.\\" not in cleaned and "\\..\\" not in cleaned and not cleaned.endswith(("\\.", "\\..")):
            return f"\\\\?\\{cleaned}"
    return raw


def _win_kernel32() -> Any:
    if sys.platform != "win32":
        raise OSError("Windows private IO requires a Windows host")
    import ctypes as ct
    from ctypes import wintypes as w

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = w.HANDLE
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.LocalFree.argtypes = [ct.c_void_p]
    kernel.LocalFree.restype = ct.c_void_p
    kernel.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ct.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
    kernel.CreateFileW.restype = w.HANDLE
    kernel.GetFileType.argtypes = [w.HANDLE]
    kernel.GetFileType.restype = w.DWORD
    kernel.GetFileInformationByHandle.argtypes = [w.HANDLE, ct.c_void_p]
    kernel.GetFileInformationByHandle.restype = w.BOOL
    kernel.GetFileInformationByHandleEx.argtypes = [w.HANDLE, ct.c_int, ct.c_void_p, w.DWORD]
    kernel.GetFileInformationByHandleEx.restype = w.BOOL
    kernel.GetFinalPathNameByHandleW.argtypes = [w.HANDLE, w.LPWSTR, w.DWORD, w.DWORD]
    kernel.GetFinalPathNameByHandleW.restype = w.DWORD
    kernel.GetLongPathNameW.argtypes = [w.LPCWSTR, w.LPWSTR, w.DWORD]
    kernel.GetLongPathNameW.restype = w.DWORD
    kernel.FindFirstFileNameW.argtypes = [w.LPCWSTR, w.DWORD, ct.POINTER(w.DWORD), w.LPWSTR]
    kernel.FindFirstFileNameW.restype = w.HANDLE
    kernel.FindNextFileNameW.argtypes = [w.HANDLE, ct.POINTER(w.DWORD), w.LPWSTR]
    kernel.FindNextFileNameW.restype = w.BOOL
    kernel.FindClose.argtypes = [w.HANDLE]
    kernel.FindClose.restype = w.BOOL
    return kernel


def _win_open_no_reparse_handle(kernel: Any, path: Path, desired_access: int) -> int:
    if sys.platform != "win32":
        raise OSError("Windows private IO requires a Windows host")
    import ctypes as ct

    invalid = ct.c_void_p(-1).value
    # Request FILE_READ_ATTRIBUTES for handle metadata alongside the caller's ACL access.
    # FILE_SHARE_READ|WRITE|DELETE, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT|FILE_FLAG_BACKUP_SEMANTICS.
    handle = kernel.CreateFileW(
        _win_extended_path(path), desired_access | 0x80, 0x7, None, 3, 0x02200000, None,
    )
    if handle == invalid:
        raise OSError("private IO path is not a regular owned leaf")
    return int(handle)


def _win_read_handle_facts(kernel: Any, handle: int, *, directory: bool) -> tuple[int, int, int]:
    """Read (volume_serial_32, file_index_low_64, file_index_high_64) directly from handle."""
    if sys.platform != "win32":
        raise OSError("Windows private IO requires a Windows host")
    import ctypes as ct
    from ctypes import wintypes as w

    class _ByHandleFileInfo(ct.Structure):
        _fields_ = [
            ("dwFileAttributes", w.DWORD), ("ftCreationTime", w.FILETIME),
            ("ftLastAccessTime", w.FILETIME), ("ftLastWriteTime", w.FILETIME),
            ("dwVolumeSerialNumber", w.DWORD), ("nFileSizeHigh", w.DWORD),
            ("nFileSizeLow", w.DWORD), ("nNumberOfLinks", w.DWORD),
            ("nFileIndexHigh", w.DWORD), ("nFileIndexLow", w.DWORD),
        ]

    class _FileIdInfo(ct.Structure):
        _fields_ = [("VolumeSerialNumber", ct.c_uint64), ("FileId", ct.c_ubyte * 16)]

    raw_handle = w.HANDLE(handle)
    bh = _ByHandleFileInfo()
    if not kernel.GetFileInformationByHandle(raw_handle, ct.byref(bh)):
        raise OSError("private IO path is not a regular owned leaf")
    attrs = int(bh.dwFileAttributes)
    if attrs & 0x400 or bool(attrs & 0x10) != directory:
        raise OSError("private IO path is not a regular owned leaf")
    if not directory and int(kernel.GetFileType(raw_handle)) != 1:  # FILE_TYPE_DISK
        raise OSError("private IO path is not a regular owned leaf")

    vol_serial = int(bh.dwVolumeSerialNumber) & 0xFFFFFFFF
    # The legacy index does not establish that the upper half of FileId is zero.
    fid = _FileIdInfo()
    if not kernel.GetFileInformationByHandleEx(raw_handle, 0x12, ct.byref(fid), ct.sizeof(fid)):
        raise OSError("private IO file identity is unavailable")
    raw_id = bytes(fid.FileId)
    return vol_serial, int.from_bytes(raw_id[:8], "little"), int.from_bytes(raw_id[8:], "little")


def _win_growing_unicode_call(call: Callable[[Any, int], int], initial_cap: int = 512) -> str:
    if sys.platform != "win32":
        raise OSError("Windows private IO requires a Windows host")
    import ctypes as ct

    cap = initial_cap
    for _ in range(4):
        buf = ct.create_unicode_buffer(cap)
        written = int(call(buf, cap))
        if written == 0 or written >= _WIN_MAX_PATH_CHARS:
            raise OSError("private IO path is not a regular owned leaf")
        if written < cap:
            return buf.value
        cap = written + 1
    raise OSError("private IO path is not a regular owned leaf")


def _win_enumerate_file_names(kernel: Any, path_text: str) -> list[str]:
    if sys.platform != "win32":
        raise OSError("Windows private IO requires a Windows host")
    import ctypes as ct
    from ctypes import wintypes as w

    invalid = ct.c_void_p(-1).value

    def find_first(target: str, cap: int) -> tuple[int | None, str | None, int, int]:
        length, buf = w.DWORD(cap), ct.create_unicode_buffer(cap)
        handle = kernel.FindFirstFileNameW(target, 0, ct.byref(length), buf)
        if handle != invalid:
            return int(handle), buf.value, int(length.value), 0
        return None, None, int(length.value), int(ct.get_last_error())

    def find_next(handle: int, cap: int) -> tuple[bool, str | None, int, int]:
        length, buf = w.DWORD(cap), ct.create_unicode_buffer(cap)
        if kernel.FindNextFileNameW(w.HANDLE(handle), ct.byref(length), buf):
            return True, buf.value, int(length.value), 0
        return False, None, int(length.value), int(ct.get_last_error())

    return _enumerate_windows_file_names_contract(
        path_text,
        find_first=find_first,
        find_next=find_next,
        find_close=lambda handle: kernel.FindClose(w.HANDLE(handle)),
    )


def _win_verify_leaf_exclusive_names(
    kernel: Any, leaf: Path, leaf_handle: int, leaf_volume_serial: int,
) -> None:
    if sys.platform != "win32":
        raise OSError("Windows private IO requires a Windows host")
    from ctypes import wintypes as w

    parent_handle = _win_open_no_reparse_handle(kernel, leaf.parent, 0x00020000)
    try:
        parent_vol, _, _ = _win_read_handle_facts(kernel, parent_handle, directory=True)
        if parent_vol != leaf_volume_serial:
            raise OSError("private IO path is not a regular owned leaf")
        # VOLUME_NAME_GUID (1) and VOLUME_NAME_NONE (4) resolve strictly on the
        # leaf's underlying volume, independent of process cwd drive or mounts.
        leaf_guid = _win_growing_unicode_call(
            lambda buf, cap: kernel.GetFinalPathNameByHandleW(w.HANDLE(leaf_handle), buf, cap, 1),
        )
        leaf_rel = _win_growing_unicode_call(
            lambda buf, cap: kernel.GetFinalPathNameByHandleW(w.HANDLE(leaf_handle), buf, cap, 4),
        )
        parent_guid = _win_growing_unicode_call(
            lambda buf, cap: kernel.GetFinalPathNameByHandleW(w.HANDLE(parent_handle), buf, cap, 1),
        )
    finally:
        kernel.CloseHandle(w.HANDLE(parent_handle))

    if not leaf_rel.startswith("\\") or not leaf_guid.endswith(leaf_rel):
        raise OSError("private IO path is not a regular owned leaf")
    volume_prefix = leaf_guid[:-len(leaf_rel)]
    if not volume_prefix or not parent_guid.casefold().startswith(f"{volume_prefix}\\".casefold()):
        raise OSError("private IO path is not a regular owned leaf")
    names = _win_enumerate_file_names(kernel, leaf_guid)
    _require_windows_exclusive_leaf_names(
        names,
        allowed_parent=parent_guid,
        volume_root=volume_prefix,
        expected_leaf=leaf_guid,
        resolve_long_path=lambda p: _win_growing_unicode_call(
            lambda buf, cap: kernel.GetLongPathNameW(p, buf, cap), max(len(p) + 32, 512),
        ),
    )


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
    if sys.platform == "win32":
        _protect_windows_path(path, directory=directory)
        return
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
    kernel = _win_kernel32()
    pointer = ct.c_void_p
    adv.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ct.POINTER(w.HANDLE)]
    adv.GetTokenInformation.argtypes = [w.HANDLE, ct.c_int, pointer, w.DWORD, ct.POINTER(w.DWORD)]
    adv.ConvertSidToStringSidW.argtypes = [pointer, ct.POINTER(w.LPWSTR)]
    adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [w.LPCWSTR, w.DWORD, ct.POINTER(pointer), ct.POINTER(w.DWORD)]
    adv.GetSecurityDescriptorDacl.argtypes = [pointer, ct.POINTER(w.BOOL), ct.POINTER(pointer), ct.POINTER(w.BOOL)]
    adv.SetSecurityInfo.argtypes = [w.HANDLE, ct.c_int, w.DWORD, pointer, pointer, pointer, pointer]
    adv.SetSecurityInfo.restype = w.DWORD
    token, sd, sid_text = w.HANDLE(), pointer(), w.LPWSTR()
    target_handle = _win_open_no_reparse_handle(kernel, path, 0x00060000)  # READ_CONTROL | WRITE_DAC
    try:
        _win_read_handle_facts(kernel, target_handle, directory=directory)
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
        error = adv.SetSecurityInfo(w.HANDLE(target_handle), 1, 0x80000004, None, None, dacl, None)
        if error:
            raise ct.WinError(error)
    finally:
        kernel.CloseHandle(w.HANDLE(target_handle))
        if sid_text:
            kernel.LocalFree(ct.cast(sid_text, pointer))
        if sd:
            kernel.LocalFree(sd)
        if token:
            kernel.CloseHandle(token)


def require_private_path(path: Path, *, directory: bool = False, descriptor: int | None = None) -> None:
    """Read OS access facts without repairing an untrusted caller's file."""
    if sys.platform == "win32":
        _require_windows_private_path(path, directory=directory, descriptor=descriptor)
        return
    info = path.lstat()
    # A hard link is a regular file. Directories keep their ordinary link
    # count; a leaf is private only when this entry is its only name.
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & 0x400
            or (not stat.S_ISDIR(info.st_mode) if directory else not stat.S_ISREG(info.st_mode))
            or (not directory and info.st_nlink != 1)):
        raise OSError("private IO path is not a regular owned leaf")
    if descriptor is not None:
        opened = os.fstat(descriptor)
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            raise OSError("private IO path changed after open")
        if not directory and (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1):
            raise OSError("private IO path is not a regular owned leaf")
        info = opened
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise OSError("private IO permissions are invalid")


def _require_windows_private_path(
    path: Path, *, directory: bool = False, descriptor: int | None = None,
) -> dict[str, str]:
    if sys.platform != "win32":
        raise OSError("Windows private IO requires a Windows host")
    import ctypes as ct
    from ctypes import wintypes as w
    import msvcrt

    adv = ct.WinDLL("advapi32", use_last_error=True)
    kernel = _win_kernel32()
    pointer = ct.c_void_p
    out = ct.POINTER(pointer)
    adv.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ct.POINTER(w.HANDLE)]
    adv.GetTokenInformation.argtypes = [w.HANDLE, ct.c_int, pointer, w.DWORD, ct.POINTER(w.DWORD)]
    adv.ConvertSidToStringSidW.argtypes = [pointer, ct.POINTER(w.LPWSTR)]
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

    path_handle = _win_open_no_reparse_handle(kernel, path, 0x00020000)  # READ_CONTROL
    try:
        path_facts = _win_read_handle_facts(kernel, path_handle, directory=directory)
        security_handle = path_handle
        if descriptor is not None:
            desc_handle = int(msvcrt.get_osfhandle(descriptor))
            desc_facts = _win_read_handle_facts(kernel, desc_handle, directory=directory)
            if desc_facts != path_facts:
                raise OSError("private IO path changed after open")
            security_handle = desc_handle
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
        error = adv.GetSecurityInfo(w.HANDLE(security_handle), *args)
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
        if not directory:
            _win_verify_leaf_exclusive_names(kernel, path, path_handle, path_facts[0])
        return _format_windows_file_identity(*path_facts)
    finally:
        kernel.CloseHandle(w.HANDLE(path_handle))
        if sd:
            kernel.LocalFree(sd)
        if token:
            kernel.CloseHandle(token)


if __name__ == "__main__":
    # Fixed, package-owned OS IO helper for Node on Windows; no Goal decisions.
    if len(sys.argv) != 3 or sys.argv[1] not in {"--verify-snapshot", "--protect-locator"}:
        raise SystemExit(2)
    try:
        leaf = Path(sys.argv[2])
        require_private_path(leaf.parent, directory=True)
        if sys.argv[1] == "--protect-locator":
            # The publisher exclusively created an empty temporary leaf inside
            # the verified private directory; protect it before writing a token.
            if sys.platform == "win32":
                from ctypes import wintypes as w

                kernel = _win_kernel32()
                probe_handle = _win_open_no_reparse_handle(kernel, leaf, 0x00020000)
                try:
                    probe_vol, _, _ = _win_read_handle_facts(kernel, probe_handle, directory=False)
                    _win_verify_leaf_exclusive_names(kernel, leaf, probe_handle, probe_vol)
                finally:
                    kernel.CloseHandle(w.HANDLE(probe_handle))
            elif leaf.lstat().st_nlink != 1:
                raise OSError("private locator must have exactly one link")
            protect_private_path(leaf)
        if sys.platform == "win32":
            identity = _require_windows_private_path(leaf, directory=False)
            if sys.argv[1] == "--verify-snapshot":
                sys.stdout.write(json.dumps(identity, separators=(",", ":")))
        else:
            with leaf.open("rb") as handle:
                require_private_path(leaf, descriptor=handle.fileno())
    except OSError:
        raise SystemExit(1) from None
