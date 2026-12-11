"""POSIX child reaping and zombie detection for detached Effect runtime daemons."""

from __future__ import annotations

import errno
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from threading import Lock

_spawned_runtime_children: dict[int, object] = {}
_spawned_runtime_children_lock = Lock()


def _reset_spawned_runtime_children_after_fork() -> None:
    global _spawned_runtime_children_lock
    _spawned_runtime_children_lock = Lock()
    _spawned_runtime_children.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_spawned_runtime_children_after_fork)


def _poll_tracked_child(process: object) -> bool:
    """Non-blockingly reap a tracked ``Popen`` handle via its own ownership.

    Returns True when ``process`` has already exited (``returncode`` is set),
    is reaped now by ``process.poll()``, or is no longer a valid pollable
    handle. Never issues raw ``os.waitpid(pid, ...)`` directly, so a PID
    reused by an unrelated child after the daemon was reaped cannot have its
    exit status stolen.
    """
    if getattr(process, "returncode", None) is not None:
        return True
    poll = getattr(process, "poll", None)
    if not callable(poll):
        return True
    try:
        return poll() is not None
    except ChildProcessError:
        return True
    except OSError as exc:
        return exc.errno == errno.ECHILD


def track_spawned_runtime_pid(process: object) -> None:
    """Record a detached runtime child handle spawned by ``_start_runtime``."""
    if os.name == "nt":
        return
    pid = getattr(process, "pid", None)
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return
    if (
        getattr(process, "returncode", None) is not None
        or not callable(getattr(process, "poll", None))
    ):
        return
    with _spawned_runtime_children_lock:
        finished = [
            tracked_pid
            for tracked_pid, tracked_process in _spawned_runtime_children.items()
            if tracked_process is not process and _poll_tracked_child(tracked_process)
        ]
        for tracked_pid in finished:
            _spawned_runtime_children.pop(tracked_pid, None)
        _spawned_runtime_children[pid] = process


def reap_tracked_runtime_pid(pid: int) -> None:
    """Reap a daemon previously spawned by ``_start_runtime`` if it exited.

    Only consumes exit status through the originally tracked ``Popen`` handle
    so liveness probes never steal exit status from unrelated ``subprocess.Popen``
    children owned elsewhere, even after a daemon is reaped and its PID is reused.
    """
    if os.name == "nt":
        return
    with _spawned_runtime_children_lock:
        tracked = _spawned_runtime_children.get(pid)
        if tracked is None:
            return
        if _poll_tracked_child(tracked):
            _spawned_runtime_children.pop(pid, None)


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
    with _spawned_runtime_children_lock:
        tracked = _spawned_runtime_children.get(pid)
        if tracked is not None:
            already_reaped = getattr(tracked, "returncode", None) is not None
            if _poll_tracked_child(tracked):
                _spawned_runtime_children.pop(pid, None)
                return already_reaped
            return False
    try:
        _reaped_pid, _status = os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        return True
    except OSError as exc:
        return exc.errno == errno.ECHILD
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
