"""Content-free hints for existing local readers of the durable Turn journal."""
from collections.abc import Callable, Iterator
from functools import wraps
from typing import Any, ParamSpec, TypeVar
from contextlib import ExitStack, contextmanager
from hashlib import sha256
from pathlib import Path
from queue import SimpleQueue
import threading


class SteeringWrites:
    """Join local native sends before publishing the same Turn's final answer."""

    def __init__(self) -> None:
        self._pending: dict[tuple[str, str], int] = {}
        self._condition = threading.Condition()

    @contextmanager
    def track(self, session_id: str, turn_id: str) -> Iterator[None]:
        key = (session_id, turn_id)
        with self._condition:
            self._pending[key] = self._pending.get(key, 0) + 1
        try:
            yield
        finally:
            with self._condition:
                remaining = self._pending[key] - 1
                if remaining > 0:
                    self._pending[key] = remaining
                else:
                    self._pending.pop(key, None)
                self._condition.notify_all()

    def wait(self, session_id: str, turn_id: str) -> None:
        # A caller timeout cannot settle a native write. The sender releases
        # its slot in finally on both delivery and rejection.
        with self._condition:
            self._condition.wait_for(lambda: (session_id, turn_id) not in self._pending)


class TurnReleaseWakeup:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: set[threading.Event] = set()

    @contextmanager
    def __call__(self, event: threading.Event) -> Iterator[None]:
        with self._lock:
            if event in self._events:
                raise ValueError("turn release wakeup is already registered")
            self._events.add(event)
        try:
            yield
        finally:
            with self._lock:
                self._events.discard(event)

    def notify(self) -> None:
        # Events do no IO and carry no Session, text or completion authority.
        # Never invoke transport code from a model worker or under its lock.
        with self._lock:
            events = tuple(self._events)
        for event in events:
            event.set()


class QueueClaimGate:
    """Let a worker finish its admitted Turns without claiming another batch.

    A supervisor must keep ingress and control routing alive during retirement.
    Closing this gate does not stop an adapter or authorize replacing a host.
    """

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._successor: SimpleQueue[str] | None = None
        self._claims = 0
        self._local = threading.local()
        self._sessions: dict[str, tuple[ExitStack, int]] = {}
        self._release: Callable[[str], None] | None = None
        self._closing: set[str] = set()

    @contextmanager
    def session(self, root: Path, sid: str) -> Iterator[bool]:
        # Pin from admission through worker exit. A queue reader, a direct
        # submission and its worker can overlap within the same controller.
        from ...file_lock import try_exclusive_file_lock

        with self._condition:
            if sid not in self._sessions and sid not in self._closing:
                path = root / "queue-workers" / sha256(sid.encode()).hexdigest()
                with ExitStack() as stack:
                    held = stack.enter_context(try_exclusive_file_lock(
                        path, operation="chat_session_worker", preserve_holder=True))
                    if held is not None:
                        self._sessions[sid] = (stack.pop_all(), 0)
            acquired = sid in self._sessions
            if acquired:
                lock, count = self._sessions[sid]
                self._sessions[sid] = lock, count + 1
        try:
            yield acquired
        finally:
            if acquired:
                with self._condition:
                    lock, count = self._sessions[sid]
                    if count == 1:
                        del self._sessions[sid]
                        release = self._release
                        if release is None:
                            lock.close()
                        else:
                            self._closing.add(sid)
                    else:
                        self._sessions[sid] = lock, count - 1
                        release = None
                if release is not None:
                    # Keep this session's process fence through native writer
                    # shutdown. Other sessions must still admit controls.
                    try:
                        release(sid)
                    finally:
                        with self._condition:
                            self._closing.remove(sid)
                            lock.close()

    @contextmanager
    def claim(self) -> Iterator[bool]:
        # A creation request can submit on the same admission stack.
        if getattr(self._local, "admitted", False):
            yield True
            return
        with self._condition:
            allowed = self._successor is None
            if allowed:
                self._claims += 1
                self._local.admitted = True
        try:
            yield allowed
        finally:
            if allowed:
                with self._condition:
                    self._local.admitted = False
                    self._claims -= 1
                    if not self._claims:
                        self._condition.notify_all()

    def retire(self, release: Callable[[str], None] | None = None) -> SimpleQueue[str]:
        # No transport callback runs on the model worker. Return the same
        # mailbox on retry so an acknowledgement loss cannot orphan hints.
        with self._condition:
            if self._successor is None:
                self._successor = SimpleQueue()
                self._release = release
            self._condition.wait_for(lambda: not self._claims)
            return self._successor

    @property
    def draining(self) -> bool:
        with self._condition:
            return self._successor is not None and bool(self._sessions or self._closing)

    def drain_cached(self, root: Path, sessions: tuple[str, ...]) -> None:
        # Pin idle adapters before the successor starts. Active sessions
        # already invoke the same release on their last worker's way out.
        for sid in sessions:
            with self._condition:
                if sid in self._sessions or sid in self._closing:
                    continue
                lease = ExitStack()
                acquired = lease.enter_context(self.session(root, sid))
            if not acquired:
                lease.close()
                continue
            try:
                threading.Thread(target=lease.close, daemon=True).start()
            except RuntimeError:
                lease.close()

    @property
    def successor(self) -> SimpleQueue[str] | None:
        with self._condition:
            return self._successor


@contextmanager
def session_owner(controller: Any, sid: str) -> Iterator[None]:
    gate = getattr(controller, "queue_claims", None)
    if gate is None:
        yield
        return
    with gate.session(controller.store.root, sid) as acquired:
        if not acquired:
            from ...chat.runtime import ChatTurnAcceptanceUnavailableError
            raise ChatTurnAcceptanceUnavailableError("Another Chat worker owns this Session.")
        yield


_P = ParamSpec("_P")
_T = TypeVar("_T")


def leased_worker(lease: ExitStack, run: Callable[_P, None]) -> Callable[_P, None]:
    """Transfer an admitted Session lease to its worker, preserving the callback signature."""
    def execute(*args: _P.args, **kwargs: _P.kwargs) -> None:
        with lease:
            run(*args, **kwargs)
    return execute


def guard_control(control: Callable[_P, _T]) -> Callable[_P, _T]:
    """A retiring worker still owns controls until its last live Turn exits."""
    @wraps(control)
    def guarded(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        with session_owner(args[0], str(kwargs["session_id"])):
            return control(*args, **kwargs)
    return guarded


def guard_submission(submit: Callable[_P, _T]) -> Callable[_P, _T]:
    """Keep host acceptance through worker registration on one generation."""
    @wraps(submit)
    def guarded(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        owner: Any = args[0]
        controller = getattr(owner, "controller", owner)
        gate = getattr(controller, "queue_claims", None)
        if gate is None:
            return submit(*args, **kwargs)
        with gate.claim() as allowed:
            if not allowed:
                from ...chat.runtime import ChatTurnAcceptanceUnavailableError
                raise ChatTurnAcceptanceUnavailableError("Chat worker retired before admission.")
            return submit(*args, **kwargs)
    return guarded
