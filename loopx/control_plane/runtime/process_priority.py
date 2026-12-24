"""Process scheduling priority guards for shared managed runtimes.

A low-priority batch caller (POSIX ``nice > 0`` or Linux ``ionice -c 3`` /
``IOPRIO_CLASS_IDLE``) must not publish a shared loopback daemon that all
normal-priority callers inherit: unprivileged POSIX processes cannot lower
niceness back to ``0``, so a batch job that wins the first-start race would
permanently starve interactive and service callers under CPU or I/O contention.
"""

from __future__ import annotations

import ctypes
import os
import platform
import sys
from functools import lru_cache

_IOPRIO_WHO_PROCESS = 1
_IOPRIO_CLASS_BE = 2
_IOPRIO_CLASS_IDLE = 3
_IOPRIO_CLASS_SHIFT = 13
_IOPRIO_DEFAULT_BE_PRIO = 4

# Linux syscall numbers for ioprio_set / ioprio_get by platform.machine().
_LINUX_IOPRIO_SYSCALLS: dict[str, tuple[int, int]] = {
    "x86_64": (251, 252),
    "amd64": (251, 252),
    "aarch64": (30, 31),
    "arm64": (30, 31),
    "i386": (289, 290),
    "i686": (289, 290),
}


@lru_cache(maxsize=1)
def _linux_libc() -> ctypes.CDLL | None:
    if sys.platform != "linux":
        return None
    try:
        return ctypes.CDLL(None, use_errno=True)
    except OSError:
        return None


def _linux_ioprio_class(pid: int = 0) -> int | None:
    if sys.platform != "linux":
        return None
    syscalls = _LINUX_IOPRIO_SYSCALLS.get(platform.machine().lower())
    if syscalls is None:
        return None
    libc = _linux_libc()
    if libc is None:
        return None
    try:
        raw = int(libc.syscall(syscalls[1], _IOPRIO_WHO_PROCESS, int(pid)))
    except (OSError, AttributeError, ValueError):
        return None
    if raw < 0:
        return None
    return raw >> _IOPRIO_CLASS_SHIFT


def _caller_is_deprioritized() -> bool:
    if os.name != "posix":
        return False
    getpriority = getattr(os, "getpriority", None)
    prio_process = getattr(os, "PRIO_PROCESS", None)
    if callable(getpriority) and prio_process is not None:
        try:
            if int(getpriority(prio_process, 0)) > 0:
                return True
        except OSError:
            pass
    return _linux_ioprio_class(0) == _IOPRIO_CLASS_IDLE


def should_avoid_publishing_shared_runtime() -> bool:
    """Return True when publishing a shared TCP daemon would invert priority.

    Respects an explicit ``LOOPX_EFFECT_RUNTIME_TRANSPORT`` override so callers
    or tests that deliberately pin ``tcp`` keep exact requested transport.
    """
    if os.name != "posix":
        return False
    if "LOOPX_EFFECT_RUNTIME_TRANSPORT" in os.environ:
        return False
    return _caller_is_deprioritized()


def reset_child_idle_ioprio(pid: object) -> bool:
    """Promote a newly spawned Linux child out of IOPRIO_CLASS_IDLE if needed."""
    if sys.platform != "linux" or isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if _linux_ioprio_class(pid) != _IOPRIO_CLASS_IDLE:
        return False
    syscalls = _LINUX_IOPRIO_SYSCALLS.get(platform.machine().lower())
    if syscalls is None:
        return False
    libc = _linux_libc()
    if libc is None:
        return False
    target = (_IOPRIO_CLASS_BE << _IOPRIO_CLASS_SHIFT) | _IOPRIO_DEFAULT_BE_PRIO
    try:
        return int(libc.syscall(syscalls[0], _IOPRIO_WHO_PROCESS, int(pid), target)) == 0
    except (OSError, AttributeError, ValueError):
        return False
