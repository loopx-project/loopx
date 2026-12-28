"""LoopX project configuration for the repository-neutral duplicate-kernel engine."""

from __future__ import annotations

from .duplicate_kernel import KernelSpec

LOOPX_CANONICAL_KERNELS: tuple[KernelSpec, ...] = (
    ("private-regular-file", "loopx/control_plane/runtime/private_permissions.py", (("S_ISREG", "lstat", "O_NOFOLLOW"), ("S_ISREG", "O_NOFOLLOW", "st_nlink"), ("S_ISREG", "st_uid", "st_mode"))),
    ("windows-reparse-0x400", "loopx/control_plane/runtime/private_permissions.py", (("0x400", "st_file_attributes"), ("0x400", "reparse"), ("FILE_ATTRIBUTE_REPARSE_POINT",))),
    ("atomic-json-write", "loopx/file_lock.py", (("os", "replace", "fsync"), ("mkstemp", "os", "replace"), ("json", "dump", "os", "replace"))),
    ("bounded-regular-read", "loopx/capabilities/decision_context/profile.py", (("S_ISREG", "st_size", "read"), ("S_ISREG", "O_NONBLOCK", "read"), ("fstat", "S_ISREG", "read"))),
    ("posix-open-flags", "loopx/control_plane/runtime/file_paths.py", (("getattr", "os", "O_NOFOLLOW"), ("O_RDONLY", "O_NOFOLLOW"), ("os", "open", "O_DIRECTORY"))),
)
