"""Bind a Chat stop request to the specific OAR prompt it was issued for."""

from __future__ import annotations

import inspect
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager

from ..chat_agent import CodexChatAgentError
from ..hosts.oar_client import (
    OarSessionClient,
    StreamEventCallback,
    abort_streaming_oar_turn,
)


def _accepts_kwarg(fn: object, name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return True
    return name in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


class OarChatTurn:
    def __init__(self) -> None:
        self.id = uuid.uuid4().hex
        self._lock = threading.Lock()
        self._stopped = False
        self._dispatch: tuple[OarSessionClient, str, threading.Event] | None = None

    def prompt(
        self, client: OarSessionClient, key: str, params: Callable[[], dict[str, object]],
        *, on_event: StreamEventCallback, timeout: float | None = None,
        idle_timeout: float | None = None,
        launch_guard: Callable[[], AbstractContextManager[object]] | None = None,
    ) -> dict[str, object]:
        done = threading.Event()

        def prepare() -> dict[str, object]:
            # prompt_stream calls this after connecting, immediately before send.
            with self._lock:
                if self._stopped:
                    raise CodexChatAgentError("The Chat turn was interrupted.", error_code="interrupted", gate=None)
                payload = params()
                self._dispatch = (client, key, done)
                return {**payload, "turn_id": self.id}

        try:
            kwargs: dict[str, object] = {"on_event": on_event, "timeout": timeout}
            if idle_timeout is not None and _accepts_kwarg(client.prompt_stream, "idle_timeout"):
                kwargs["idle_timeout"] = idle_timeout
            if launch_guard is not None:
                kwargs["launch_guard"] = launch_guard
            return client.prompt_stream(prepare, **kwargs)
        finally:
            with self._lock:
                self._dispatch = None
                done.set()

    def interrupt(self) -> None:
        with self._lock:
            self._stopped = True
            dispatch = self._dispatch
        if dispatch is not None:
            client, key, done = dispatch
            abort_streaming_oar_turn(client, key, self.id, done)


class OarChatTurns:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._current: OarChatTurn | None = None

    @contextmanager
    def start(self) -> Iterator[OarChatTurn]:
        turn = OarChatTurn()
        with self._lock:
            if self._current is not None:
                raise CodexChatAgentError("Another Chat turn is active.", error_code="oar_session_busy", gate=None)
            self._current = turn
        try:
            yield turn
        finally:
            with self._lock:
                self._current = None

    def current_id(self) -> str | None:
        with self._lock:
            return self._current.id if self._current is not None else None

    def interrupt(self, turn_id: str | None) -> None:
        with self._lock:
            turn = self._current
        if turn is not None and (turn_id is None or turn.id == turn_id):
            turn.interrupt()
