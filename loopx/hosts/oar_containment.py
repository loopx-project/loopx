"""Cross-platform process-tree containment for the spawned OarSessionHost daemon."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
import os
import signal
import subprocess
import threading
from typing import Protocol, TypedDict


class _WindowsJobHandle(Protocol):
    name: str

    def assign(self, process: subprocess.Popen[bytes]) -> None: ...

    def transfer_lifetime_to(self, process: subprocess.Popen[bytes]) -> None: ...

    def __exit__(self, *exc: object) -> None: ...


class _DaemonPopenOptions(TypedDict, total=False):
    start_new_session: bool
    creationflags: int


class _OarDaemonContainment:
    """Cross-platform process-tree containment for the spawned OarSessionHost daemon.

    - On Windows (``nt``): assigns the Node daemon process to a non-inherited,
      non-breakaway ``WindowsHostJob`` (``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE``)
      immediately after spawn. The daemon keeps the Job alive across client exits;
      the kernel disposes its remaining children when the daemon exits.
    - On POSIX: starts the daemon in its own process group (``start_new_session``)
      and retains the ``Popen`` handle so exited children are reaped without PID
      reuse hazards and failed/timed-out shutdown falls back to ``SIGTERM`` ->
      ``SIGKILL`` on the verified live process group.
    """

    def __init__(
        self,
        *,
        platform_name: str | None = None,
        windows_job_factory: Callable[[], _WindowsJobHandle] | None = None,
    ) -> None:
        self._platform_name = os.name if platform_name is None else platform_name
        self._windows_job_factory = windows_job_factory
        self._lock = threading.Lock()
        self._daemon: subprocess.Popen[bytes] | None = None
        self._retired_daemons: list[subprocess.Popen[bytes]] = []

    @property
    def mode(self) -> str:
        return "windows_job_object" if self._platform_name == "nt" else "posix_process_group"

    def popen_kwargs(self) -> _DaemonPopenOptions:
        if self._platform_name == "nt":
            create_no_window = int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
            create_new_group = int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200))
            return {"creationflags": create_no_window | create_new_group}
        return {"start_new_session": True}

    def _create_windows_job(self) -> _WindowsJobHandle:
        if self._windows_job_factory is not None:
            return self._windows_job_factory()
        from ..control_plane.turn_driver.windows_host_job import WindowsHostJob

        return WindowsHostJob()  # type: ignore[no-untyped-call]

    def _reap_retired_locked(self) -> None:
        still_running: list[subprocess.Popen[bytes]] = []
        for proc in self._retired_daemons:
            try:
                if proc.poll() is None:
                    still_running.append(proc)
            except OSError:
                pass
        self._retired_daemons = still_running[-16:]

    def reap_exited(self) -> None:
        """Reap any directly spawned daemon child that has already exited."""
        with self._lock:
            self._reap_retired_locked()
            if self._daemon is not None:
                try:
                    if self._daemon.poll() is not None:
                        self._daemon = None
                except OSError:
                    self._daemon = None

    def attach(self, proc: subprocess.Popen[bytes]) -> None:
        with self._lock:
            self._release_locked(terminate=False)
            if self._platform_name == "nt":
                job = self._create_windows_job()
                try:
                    job.assign(proc)
                    job.transfer_lifetime_to(proc)
                except BaseException:
                    try:
                        job.__exit__(None, None, None)
                    except Exception:
                        pass
                    raise
            self._daemon = proc

    def terminate_and_close(self, *, graceful: bool = False) -> None:
        with self._lock:
            self._release_locked(terminate=True, graceful=graceful)

    @staticmethod
    def _signal_posix_process_group(proc: subprocess.Popen[bytes], sig: signal.Signals) -> None:
        # Only signal while the parent still holds an unreaped Popen handle so
        # the OS cannot have recycled proc.pid into an unrelated process group.
        if proc.poll() is not None:
            return
        try:
            pgid = os.getpgid(proc.pid)
        except (OSError, ProcessLookupError):
            return
        try:
            if pgid == proc.pid:
                os.killpg(pgid, sig)
            elif sig == signal.SIGKILL:
                proc.kill()
            else:
                proc.terminate()
        except (OSError, ProcessLookupError):
            pass

    @classmethod
    def _terminate_posix_daemon(cls, daemon: subprocess.Popen[bytes], *, graceful: bool) -> None:
        if daemon.poll() is not None:
            return
        if graceful:
            try:
                daemon.wait(timeout=5)
                return
            except subprocess.TimeoutExpired:
                pass
        cls._signal_posix_process_group(daemon, signal.SIGTERM)
        try:
            daemon.wait(timeout=5)
            return
        except subprocess.TimeoutExpired:
            pass
        cls._signal_posix_process_group(daemon, signal.SIGKILL)
        with suppress(OSError, subprocess.TimeoutExpired):
            daemon.wait(timeout=5)

    def _release_locked(self, *, terminate: bool, graceful: bool = False) -> None:
        self._reap_retired_locked()
        daemon = self._daemon
        self._daemon = None
        if daemon is None:
            return
        if not terminate:
            try:
                if daemon.poll() is None:
                    self._retired_daemons.append(daemon)
            except OSError:
                pass
            return
        if self._platform_name == "nt":
            if daemon.poll() is None:
                if graceful:
                    try:
                        daemon.wait(timeout=5)
                        return
                    except subprocess.TimeoutExpired:
                        pass
                daemon.kill()
                daemon.wait(timeout=5)
            return
        self._terminate_posix_daemon(daemon, graceful=graceful)
