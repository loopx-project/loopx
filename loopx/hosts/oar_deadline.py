"""Share one monotonic execution budget across OAR startup and prompt dispatch."""

from __future__ import annotations

import time

from .oar_client import OarHostError, OarSessionClient


class OarTurnDeadline:
    def __init__(self, seconds: float | None) -> None:
        self.expires_at = time.monotonic() + seconds if seconds is not None else None

    def remaining(self) -> float | None:
        if self.expires_at is None:
            return None
        seconds = self.expires_at - time.monotonic()
        if seconds <= 0:
            raise OarHostError("oar_prompt_timeout", "OAR execution deadline expired", failure_kind="executor_timeout")
        return seconds

    def open(self, client: OarSessionClient, params: dict[str, object], *, startup_timeout: float) -> dict[str, object]:
        remaining = self.remaining()
        if remaining is None:
            return client.open_session(params, timeout=startup_timeout)
        try:
            return client.open_session(
                {**params, "cancelOpenOnDisconnect": True}, timeout=min(remaining, startup_timeout)
            )
        except TimeoutError as exc:
            self.remaining()
            raise OarHostError("oar_open_timeout", "OAR session startup timed out", failure_kind="executor_timeout") from exc

    def prompt_params(self, params: dict[str, object]) -> dict[str, object]:
        remaining = self.remaining()
        if remaining is not None:
            return {**params, "timeoutMs": max(1, int(remaining * 1000))}
        return params
