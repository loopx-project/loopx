"""POSIX child reaping and zombie detection for detached Effect runtime daemons."""

from __future__ import annotations

import errno
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from threading import Lock

_spawned_runtime_pids: set[int] = set()
_spawned_runtime_pids_lock = Lock()


def _reset_spawned_runtime_pids_after_fork() -> None:
    global _spawned_runtime_pids_lock
    _spawned_runtime_pids_lock = Lock()
    _spawned_runtime_pids.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_spawned_runtime_pids_after_fork)


def _try_reap_child_pid(pid: int) -> bool:
    """Non-blockingly reap ``pid`` if it is an exited direct child.

    Returns True when ``pid`` is no longer a live direct child (reaped now or
    ``ECHILD``), and False while it is still running.
    """
    try:
        reaped_pid, _status = os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        return True
    except OSError as exc:
        return exc.errno == errno.ECHILD
    return reaped_pid != 0


def track_spawned_runtime_pid(process: object) -> None:
    """Record a detached runtime child PID spawned by ``_start_runtime``."""
    if os.name == "nt":
        return
    pid = getattr(process, "pid", None)
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return
    with _spawned_runtime_pids_lock:
        finished = [
            tracked for tracked in _spawned_runtime_pids
            if tracked != pid and _try_reap_child_pid(tracked)
        ]
        if finished:
            _spawned_runtime_pids.difference_update(finished)
        _spawned_runtime_pids.add(pid)


def reap_tracked_runtime_pid(pid: int) -> None:
    """Reap a daemon previously spawned by ``_start_runtime`` if it exited.

    Only tracks PIDs launched by this runtime manager so liveness probes never
    steal exit status from unrelated ``subprocess.Popen`` children owned elsewhere.
    """
    if os.name == "nt":
        return
    with _spawned_runtime_pids_lock:
        if pid not in _spawned_runtime_pids:
            return
        if _try_reap_child_pid(pid):
            _spawned_runtime_pids.discard(pid)


def reap_exited_runtime_child(info: Mapping[str, object] | None) -> bool:
    """Let a dead directly spawned child fail the next non-signaling probe.

    A stopped child can remain a zombie until its Python parent reaps it;
    ``kill(pid, 0)`` still reports that zombie as present. Returns ``True``
    only when POSIX ``waitpid`` confirms ``ECHILD`` (the target is not a child
    of this process), and ``False`` otherwise.
    """
    if os.name == "nt" or not isinstance(info, Mapping):
        return False
    pid = info.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    try:
        reaped_pid, _status = os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        with _spawned_runtime_pids_lock:
            _spawned_runtime_pids.discard(pid)
        return True
    except OSError as exc:
        if exc.errno == errno.ECHILD:
            with _spawned_runtime_pids_lock:
                _spawned_runtime_pids.discard(pid)
            return True
        return False
    if reaped_pid != 0:
        with _spawned_runtime_pids_lock:
            _spawned_runtime_pids.discard(pid)
    return False


def linux_thread_group_is_zombie(pid: int) -> bool:
    """Return True only when every Linux thread in ``pid`` has exited to ``Z``.

    Detached runtimes spawned by short-lived CLI subprocesses reparent to
    container PID 1 or a subreaper that may not reap orphans while running.
    A zombie thread-group leader with any live worker thread returns False.
    """
    if sys.platform != "linux":
        return False
    task_dir = Path("/proc") / str(pid) / "task"
    try:
        tids = os.listdir(task_dir)
        if not tids:
            return False
        for tid in tids:
            stat_text = (task_dir / tid / "stat").read_text(encoding="utf-8")
            if stat_text.rsplit(")", 1)[1].split()[0] != "Z":
                return False
        return set(os.listdir(task_dir)) <= set(tids)
    except (OSError, IndexError, ValueError):
        return False
