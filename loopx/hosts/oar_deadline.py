"""Share one monotonic execution budget across OAR startup and prompt dispatch."""

from __future__ import annotations

from contextlib import suppress
import time
import uuid

from .oar_client import OAR_PROMPT_SOCKET_GRACE_SECONDS, OarHostError, OarSessionClient


def oar_timeout_ms(seconds: float) -> int:
    return max(1, int(seconds * 1000))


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

    def stream_timeout(self, *, grace_seconds: float = OAR_PROMPT_SOCKET_GRACE_SECONDS) -> float | None:
        """Return client socket timeout with a grace margin over the server prompt deadline."""
        remaining = self.remaining()
        if remaining is None:
            return None
        return remaining + max(0.0, grace_seconds)

    def open(self, client: OarSessionClient, params: dict[str, object], *, startup_timeout: float) -> dict[str, object]:
        remaining = self.remaining()
        if remaining is None:
            return client.open_session(params, timeout=startup_timeout)
        # The caller can release a newly allocated session even if it loses the
        # opening acknowledgement after the native handshake finishes.
        allocated_key = None if "sessionKey" in params or "session_key" in params else f"oar_{uuid.uuid4().hex}"
        options = {**params, "cancelOpenOnDisconnect": True}
        if allocated_key is not None:
            options["sessionKey"] = allocated_key
        try:
            return client.open_session(options, timeout=min(remaining, startup_timeout))
        except (OSError, OarHostError) as exc:
            if allocated_key is not None and (isinstance(exc, OSError) or exc.failure_kind == "transport_lost"):
                with suppress(Exception):
                    client.close_session(allocated_key, timeout=0.25)
            if not isinstance(exc, TimeoutError):
                raise
            self.remaining()
            raise OarHostError("oar_open_timeout", "OAR session startup timed out", failure_kind="executor_timeout") from exc

    def prompt_params(self, params: dict[str, object]) -> dict[str, object]:
        remaining = self.remaining()
        if remaining is not None:
            return {**params, "timeoutMs": oar_timeout_ms(remaining)}
        return params

    def close(self, client: OarSessionClient, session_key: str) -> None:
        if self.expires_at is None:
            client.close_session(session_key)
            return
        # The host keeps disposing the session if its reply misses this window.
        client.close_session(session_key, timeout=max(0.25, min(30.0, self.expires_at - time.monotonic())))
